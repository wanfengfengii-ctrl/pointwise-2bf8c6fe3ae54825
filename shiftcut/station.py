import sqlite3

from shiftcut.cuts import require_nonempty_string, require_positive_int


class StationShiftCutConflict(Exception):
    """A station-side cut number was reused with different parameters (HTTP 409)."""


def init_station_shift_cuts(db: sqlite3.Connection) -> None:
    db.execute('''CREATE TABLE IF NOT EXISTS station_shift_cuts (
        request TEXT PRIMARY KEY,
        edition INTEGER NOT NULL,
        through_sequence INTEGER NOT NULL
    )''')


def record_station_shift_cut(db: sqlite3.Connection, data: dict) -> dict:
    """Persist the station's first cut point for a handover number.

    The boundary is the greatest impression sequence committed in the same
    write transaction as the cut row.  A repeated call with the same number
    and parameters returns the original boundary, so a lost reply can be
    recovered without moving the cut.
    """
    edition = require_positive_int(data.get('edition'), 'edition')
    request = require_nonempty_string(data.get('request'), 'request')

    with db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            'SELECT edition, through_sequence FROM station_shift_cuts WHERE request = ?',
            (request,),
        ).fetchone()
        if row is not None:
            if row[0] != edition:
                raise StationShiftCutConflict(
                    f'shift cut request {request} is bound to another edition')
            through_sequence = row[1]
        else:
            through_sequence = db.execute(
                'SELECT COALESCE(MAX(sequence), 0) FROM back_impressions'
            ).fetchone()[0]
            db.execute(
                'INSERT INTO station_shift_cuts(request, edition, through_sequence) '
                'VALUES (?, ?, ?)',
                (request, edition, through_sequence),
            )
    return {'edition': edition, 'request': request, 'through_sequence': through_sequence}
