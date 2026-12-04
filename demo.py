import json
from urllib.parse import urlsplit

from tests.fixture import DAY_PAGES, PAPER, PressLine, back_payload
from tests.test_peer_transport import relay_peer


def call(line, role, method, path, data=None, expected_status=200):
    status, body = line.call(role, method, path, data)
    if status != expected_status:
        raise AssertionError((role, path, expected_status, status, body))
    return body


def run_shift_demo(line):
    """Five-page shift handover with a dropped station reply and later printing."""
    source = {'pages': list(DAY_PAGES), 'paper': PAPER}
    proof = call(line, 'desk', 'POST', '/drafts', source)
    edition = call(line, 'desk', 'POST', '/editions',
                   {'draft': proof['draft'], 'shift_mode': True})
    if edition.get('shift_mode') is not True:
        raise AssertionError(edition)
    eid = edition['edition']

    a_main = call(line, 'desk', 'POST', '/front', {
        'edition': eid, 'fold': 'A', 'paper': PAPER, 'request': 'demo-shift-main-front-a'})
    b_main = call(line, 'desk', 'POST', '/front', {
        'edition': eid, 'fold': 'B', 'paper': PAPER, 'request': 'demo-shift-main-front-b'})
    call(line, 'desk', 'POST', '/trays/demo-main/load',
         {'slot': 1, 'sheet': a_main['sheet'], 'direction': 'head'})
    call(line, 'desk', 'POST', '/trays/demo-main/load',
         {'slot': 2, 'sheet': b_main['sheet'], 'direction': 'foot'})
    main_order = call(line, 'desk', 'POST', '/trays/demo-main/dispatch', {})

    a_second = call(line, 'desk', 'POST', '/front', {
        'edition': eid, 'fold': 'A', 'paper': PAPER, 'request': 'demo-shift-second-front-a'})
    call(line, 'desk', 'POST', '/trays/demo-second/load',
         {'slot': 1, 'sheet': a_second['sheet'], 'direction': 'head'})
    second_order = call(line, 'desk', 'POST', '/trays/demo-second/dispatch', {})

    # Only fold A of the main tray has actually been printed before the cut.
    back_a = call(line, 'station', 'POST', '/back',
                  back_payload(main_order['order'], 1, 'demo-shift-back-a'))

    payload = {'edition': eid, 'request': 'demo-handover-1'}

    def drop_cut(method, path, status):
        return (method == 'POST' and urlsplit(path).path == '/shift-cuts' and status == 200)

    # The station durably fixes the cut, but the desk never receives its reply.
    with relay_peer(line, 'desk', drop_cut) as discarded:
        pending = call(line, 'desk', 'POST', '/shift-cuts', payload, expected_status=202)
    if pending != {'edition': eid, 'request': 'demo-handover-1'}:
        raise AssertionError(pending)
    if discarded != [('POST', '/shift-cuts', 200)]:
        raise AssertionError(discarded)

    # The next shift prints B after the cut and seals a third tray afterwards.
    back_b = call(line, 'station', 'POST', '/back',
                  back_payload(main_order['order'], 2, 'demo-shift-back-b', 'foot'))
    a_third = call(line, 'desk', 'POST', '/front', {
        'edition': eid, 'fold': 'A', 'paper': PAPER, 'request': 'demo-shift-third-front-a'})
    call(line, 'desk', 'POST', '/trays/demo-third/load',
         {'slot': 1, 'sheet': a_third['sheet'], 'direction': 'head'})
    third_order = call(line, 'desk', 'POST', '/trays/demo-third/dispatch', {})

    # Resume with the original number; the original sheet is returned unchanged.
    cut = call(line, 'desk', 'POST', '/shift-cuts', payload)
    if call(line, 'desk', 'GET', '/shift-cuts/demo-handover-1') != cut:
        raise AssertionError('GET did not return the original shift sheet')

    by_tray = {item['tray']: item for item in cut['trays']}
    if sorted(by_tray) != ['demo-main', 'demo-second']:
        raise AssertionError([item['tray'] for item in cut['trays']])
    main_slots = {slot['slot']: slot for slot in by_tray['demo-main']['slots']}
    if main_slots[1]['impression'] != back_a:
        raise AssertionError(main_slots[1]['impression'])
    if main_slots[2]['impression'] is not None:
        raise AssertionError('B printed after the cut must stay欠印 in the old sheet')
    if by_tray['demo-second']['slots'][0]['impression'] is not None:
        raise AssertionError('the wholly unprinted second tray must show null impressions')
    if 'demo-third' in by_tray:
        raise AssertionError('tray sealed after the cut must not enter the old sheet')

    # Reopen both ends and re-fetch by the registered number.
    line.restart('desk')
    line.restart('station')
    if call(line, 'desk', 'GET', '/shift-cuts/demo-handover-1') != cut:
        raise AssertionError('shift sheet did not survive restart')

    # The main tray still completes the book from the real A and B receipts.
    book = call(line, 'desk', 'POST', '/books/finish', {'edition': eid, 'trays': ['demo-main']})
    if [fold['fold'] for fold in book['folds']] != ['A', 'B']:
        raise AssertionError(book)
    back_sources = {fold['fold']: fold['back_source'] for fold in book['folds']}
    if back_sources['A'] != back_a or back_sources['B'] != back_b:
        raise AssertionError(book)

    scenario = {
        'case_id': 'N9.shift_cut_handover',
        'input': source,
        'cut_request': payload['request'],
        'cut_trays': [tray['tray'] for tray in cut['trays']],
        'main_a_first_sequence': main_slots[1]['impression']['sequence'],
        'main_b_impression_in_cut': main_slots[2]['impression'],
        'second_slot_impression': by_tray['demo-second']['slots'][0]['impression'],
        'third_tray_excluded': 'demo-third' not in by_tray,
        'pending_202': pending,
        'discarded_peer_replies': discarded,
        'third_order': third_order['order'],
        'book_folds': [fold['fold'] for fold in book['folds']],
        'code_paths': ['edition/snapshots.py', 'shiftcut/cuts.py', 'shiftcut/station.py',
                       'tray/desk_http.py', 'back/station_http.py', 'back/printing.py',
                       'acceptance/reconcile.py'],
        'oracle': '以工位首次持久截点为准：截点前主盘 A 带首次实印原执，截点后的 B 与截点后封单的第三盘不进旧单；原号同参复领返回原清单，主盘仍以 A、B 实际原执成册',
    }
    return {'scenario': scenario, 'result': {'cut': cut, 'book': book}}


def main():
    source = {'pages': list(DAY_PAGES), 'paper': PAPER}
    expected = [
        {'fold': 'A', 'front': [None, '1'], 'back': ['2', None]},
        {'fold': 'B', 'front': [None, '3'], 'back': ['4', '5']},
    ]
    with PressLine() as line:
        proof = call(line, 'desk', 'POST', '/drafts', source)
        version = call(line, 'desk', 'POST', '/editions', {'draft': proof['draft']})
        sheets = []
        for slot, fold, direction in ((1, 'A', 'head'), (2, 'B', 'foot')):
            sheet = call(line, 'desk', 'POST', '/front', {
                'edition': version['edition'], 'fold': fold, 'paper': PAPER, 'request': f'day-front-{fold}',
            })
            sheets.append(sheet)
            call(line, 'desk', 'POST', '/trays/day/load', {
                'slot': slot, 'sheet': sheet['sheet'], 'direction': direction,
            })
        order = call(line, 'desk', 'POST', '/trays/day/dispatch', {})
        finish = {'edition': version['edition'], 'trays': ['day']}
        back_a = call(line, 'station', 'POST', '/back', back_payload(order['order'], 1, 'day-back-a'))
        pending = call(line, 'desk', 'POST', '/books/finish', finish, expected_status=409)
        if pending['missing'] != ['B'] or pending['conflicts'] or 'book' in pending:
            raise AssertionError(pending)
        back_b = call(line, 'station', 'POST', '/back', back_payload(order['order'], 2, 'day-back-b', 'foot'))
        issued = call(line, 'desk', 'POST', '/books/finish', finish)
        line.restart('desk')
        readback = call(line, 'desk', 'GET', f'/books/{issued["book"]}')
        downstream = [{key: item[key] for key in ('fold', 'front', 'back')} for item in readback['folds']]
        if proof['folds'] != expected or version['folds'] != expected or downstream != expected:
            raise AssertionError((proof, version, readback))
        if readback != issued or [item['front_source'] for item in readback['folds']] != sheets:
            raise AssertionError(readback)
        if [item['back_source'] for item in readback['folds']] != [back_a, back_b]:
            raise AssertionError(readback)
        if back_a['sequence'] >= back_b['sequence']:
            raise AssertionError((back_a, back_b))
        print('POINTWISE_SCENARIO ' + json.dumps({
            'case_id': 'N1.multi_signature',
            'input': source,
            'expected': expected,
            'actual': version['folds'],
            'downstream_expected': expected,
            'downstream_actual': downstream,
            'code_paths': ['edition/imposition.py', 'edition/releases.py', 'front/printing.py',
                           'tray/orders.py', 'back/printing.py', 'acceptance/inspection.py',
                           'acceptance/reconcile.py', 'acceptance/readback.py'],
            'oracle': '手写八个页位的五页样例，核对已签存清单的两面和按实物、工位序号关联的 HTTP 原回包',
        }, ensure_ascii=False))
        print(json.dumps({'pending': pending, 'book': readback}, ensure_ascii=False, indent=2))

        shift = run_shift_demo(line)
        print('POINTWISE_SCENARIO ' + json.dumps(shift['scenario'], ensure_ascii=False))
        print(json.dumps(shift['result'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
