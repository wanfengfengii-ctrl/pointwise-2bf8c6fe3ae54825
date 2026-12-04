import json
import sqlite3
from dataclasses import dataclass

from edition.snapshots import fetch_snapshot
from tray.orders import find_tray_order


class ShiftCutConflict(Exception):
    """The registered handover number or edition state conflicts (HTTP 409)."""


class ShiftCutPending(Exception):
    """The cut result cannot yet be verified; the registration stays pending (HTTP 202)."""

    def __init__(self, payload: dict):
        super().__init__('shift cut result is not verifiable yet')
        self.payload = payload


@dataclass(frozen=True)
class ShiftCutRecord:
    request: str
    edition: int
    status: str
    tray_watermark: int
    result: dict | None


def require_positive_int(value, field: str) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError(f'{field} must be a positive integer')
    return value


def require_nonempty_string(value, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{field} must be a nonempty string')
    return value


def init_shift_cuts(db: sqlite3.Connection) -> None:
    db.execute('''CREATE TABLE IF NOT EXISTS shift_cuts (
        request TEXT PRIMARY KEY,
        edition INTEGER NOT NULL REFERENCES editions(id),
        status TEXT NOT NULL CHECK(status IN ('pending', 'done')),
        tray_watermark INTEGER NOT NULL,
        result TEXT
    )''')


def _read_record(db: sqlite3.Connection, request: str) -> ShiftCutRecord | None:
    row = db.execute(
        'SELECT request, edition, status, tray_watermark, result FROM shift_cuts WHERE request = ?',
        (request,),
    ).fetchone()
    if row is None:
        return None
    number, edition, status, watermark, payload = row
    return ShiftCutRecord(number, edition, status, watermark,
                         json.loads(payload) if payload is not None else None)


def _edition_cut_request(db: sqlite3.Connection, edition: int) -> str | None:
    row = db.execute('SELECT request FROM shift_cuts WHERE edition = ? ORDER BY rowid LIMIT 1',
                     (edition,)).fetchone()
    return None if row is None else row[0]


def _effective_orders(db: sqlite3.Connection, edition: int, watermark: int):
    """Dispatched orders whose seal committed no later than the frozen desk watermark.

    ``tray_orders.id`` is the monotonic order number assigned at dispatch commit,
    so the watermark captured when the handover was first registered freezes the
    tray set for the original cut even when the result is assembled on retry.
    """
    rows = db.execute(
        'SELECT id FROM tray_orders WHERE edition = ? AND id <= ? ORDER BY id',
        (edition, watermark),
    ).fetchall()
    return tuple(row[0] for row in rows)


def _build_tray_list(db, edition: int, watermark: int, through_sequence: int,
                      impressions) -> list[dict]:
    facts_by_order: dict[int, dict[int, object]] = {}
    for fact in impressions:
        facts_by_order.setdefault(fact.order, {})[fact.slot] = fact

    trays = []
    for order_id in _effective_orders(db, edition, watermark):
        order = find_tray_order(db, order=order_id)
        slots = []
        for item in order.slots:
            fact = facts_by_order.get(order_id, {}).get(item.slot)
            # The station cut persists a global impression-sequence boundary.
            # Only first impressions committed at or before the cut belong to
            # this handover sheet; later printing stays for the next shift/book.
            if fact is not None and fact.sequence <= through_sequence:
                impression = fact.as_dict()
            else:
                impression = None
            slots.append({
                'slot': item.slot,
                'sheet': item.sheet,
                'fold': item.pages.fold,
                'impression': impression,
            })
        trays.append({'tray': order.tray, 'order': order.order, 'slots': slots})
    return trays


def create_shift_cut(db: sqlite3.Connection, data: dict, cut_station, fetch_impressions) -> dict:
    edition = require_positive_int(data.get('edition'), 'edition')
    request = require_nonempty_string(data.get('request'), 'request')

    snapshot = fetch_snapshot(db, edition)
    if snapshot is None:
        raise LookupError(f'unknown edition {edition}')
    if not snapshot.shift_mode:
        raise ShiftCutConflict(f'edition {edition} is not a shift-mode edition')

    # Register (or resume) the single handover sheet for this number/edition.
    with db:
        db.execute('BEGIN IMMEDIATE')
        existing = _read_record(db, request)
        if existing is not None:
            if existing.edition != edition:
                raise ShiftCutConflict(
                    f'shift cut request {request} is already registered for edition {existing.edition}')
            if existing.status == 'done':
                return existing.result
            watermark = existing.tray_watermark
        else:
            other = _edition_cut_request(db, edition)
            if other is not None:
                raise ShiftCutConflict(
                    f'edition {edition} already has shift cut request {other}')
            watermark = db.execute(
                'SELECT COALESCE(MAX(id), 0) FROM tray_orders WHERE edition = ?',
                (edition,),
            ).fetchone()[0]
            db.execute(
                'INSERT INTO shift_cuts(request, edition, status, tray_watermark, result) '
                'VALUES (?, ?, ?, ?, NULL)',
                (request, edition, 'pending', watermark),
            )

    # The station owns the first durable cut point and its impression boundary.
    anchor = cut_station(edition, request)
    through_sequence = anchor['through_sequence']
    order_ids = _effective_orders(db, edition, watermark)
    impressions = fetch_impressions(order_ids) if order_ids else ()

    trays = _build_tray_list(db, edition, watermark, through_sequence, impressions)
    result = {'edition': edition, 'request': request, 'trays': trays}

    with db:
        db.execute('BEGIN IMMEDIATE')
        current = _read_record(db, request)
        if current is not None and current.status == 'done' and current.result is not None:
            # A concurrent resume already issued the original sheet.
            return current.result
        db.execute(
            'UPDATE shift_cuts SET status = ?, result = ? WHERE request = ?',
            ('done', json.dumps(result, ensure_ascii=False), request),
        )
    return result


def read_shift_cut(db: sqlite3.Connection, request: str) -> dict:
    record = _read_record(db, request)
    if record is None:
        raise LookupError(f'unknown shift cut request {request}')
    if record.status == 'pending' or record.result is None:
        raise ShiftCutPending({'edition': record.edition, 'request': record.request})
    return record.result
