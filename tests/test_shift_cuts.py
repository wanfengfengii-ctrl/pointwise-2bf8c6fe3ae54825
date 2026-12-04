from urllib.parse import quote, urlsplit

from tests.fixture import DAY_PAGES, PAPER, LineCase, back_payload
from tests.test_peer_transport import relay_peer


def shift_edition(case: LineCase, pages=DAY_PAGES, paper=PAPER):
    draft = case.post('desk', '/drafts', {'pages': list(pages), 'paper': paper})
    return case.post('desk', '/editions', {'draft': draft['draft'], 'shift_mode': True})


def front_and_load(case, edition, tray, slot, fold, request, direction='head'):
    sheet = case.front(edition, fold, request)
    case.load(tray, slot, sheet['sheet'], direction)
    return sheet


class ShiftCutTests(LineCase):
    def test_shift_mode_flag(self):
        version = shift_edition(self)
        self.assertIs(version['shift_mode'], True)
        self.assertEqual(self.get('desk', f"/editions/{version['edition']}"), version)
        normal = self.publish(('普通册版',))
        self.assertIs(normal['shift_mode'], False)
        self.post('desk', '/editions',
                  {'draft': self.post('desk', '/drafts',
                                      {'pages': ['x'], 'paper': PAPER})['draft'],
                   'shift_mode': 1}, 400)

    def test_bad_shift_cut_fields(self):
        edition = shift_edition(self)['edition']
        self.post('desk', '/shift-cuts', {'edition': 0, 'request': 'r'}, 400)
        self.post('desk', '/shift-cuts', {'edition': -1, 'request': 'r'}, 400)
        self.post('desk', '/shift-cuts', {'edition': '1', 'request': 'r'}, 400)
        self.post('desk', '/shift-cuts', {'edition': edition, 'request': ''}, 400)
        self.post('desk', '/shift-cuts', {'edition': edition, 'request': 7}, 400)
        self.post('desk', '/shift-cuts', {'edition': edition}, 400)
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 0)

    def test_unknown_edition_and_unregistered_query(self):
        self.post('desk', '/shift-cuts', {'edition': 999, 'request': 'ghost'}, 404)
        self.get('desk', '/shift-cuts/ghost', 404)
        self.get('desk', '/shift-cuts/' + quote('missing/number', safe=''), 404)
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 0)

    def test_normal_edition_rejected(self):
        draft = self.post('desk', '/drafts', {'pages': ['普通册版正文'], 'paper': PAPER})
        edition = self.post('desk', '/editions', {'draft': draft['draft']})['edition']
        self.post('desk', '/shift-cuts', {'edition': edition, 'request': 'ordinary-cut'}, 409)
        self.get('desk', '/shift-cuts/ordinary-cut', 404)
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 0)
        # The ordinary daily chain keeps working on a normal edition.
        _, order, _ = self.loaded_order(('A',), tray='ordinary', edition=edition)
        self.back(order['order'], 1, 'ordinary-back')
        receipt = self.finish(edition, ['ordinary'])
        self.assertEqual([fold['fold'] for fold in receipt['folds']], ['A'])

    def test_one_cut_per_edition_and_number_binding(self):
        first = shift_edition(self)
        e1 = first['edition']
        second = shift_edition(self, ('另一交班版',))
        e2 = second['edition']

        cut = self.post('desk', '/shift-cuts', {'edition': e1, 'request': 'handover-1'})
        self.assertEqual(cut, {'edition': e1, 'request': 'handover-1', 'trays': []})
        # Same number + same parameters replays the original sheet.
        self.assertEqual(self.post('desk', '/shift-cuts',
                                  {'edition': e1, 'request': 'handover-1'}), cut)
        self.assertEqual(self.get('desk', '/shift-cuts/handover-1'), cut)
        # A new number for an already handled edition is a conflict.
        self.post('desk', '/shift-cuts', {'edition': e1, 'request': 'handover-2'}, 409)
        # Reusing the registered number against another edition is a conflict.
        self.post('desk', '/shift-cuts', {'edition': e2, 'request': 'handover-1'}, 409)
        # The other shift edition can still have its own first cut.
        self.assertEqual(self.post('desk', '/shift-cuts',
                                    {'edition': e2, 'request': 'handover-e2'})['edition'], e2)
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 2)
        self.assertEqual(self.line.count('station', 'station_shift_cuts'), 2)

    def test_url_encoded_request_number(self):
        edition = shift_edition(self)['edition']
        request = 'hand over/1'
        cut = self.post('desk', '/shift-cuts', {'edition': edition, 'request': request})
        self.assertEqual(cut['request'], request)
        readback = self.get('desk', '/shift-cuts/' + quote(request, safe=''))
        self.assertEqual(readback, cut)

    def _build_five_page_line(self):
        version = shift_edition(self)
        edition = version['edition']
        a_main = front_and_load(self, edition, 'main', 1, 'A', 'shift-main-front-a')
        b_main = front_and_load(self, edition, 'main', 2, 'B', 'shift-main-front-b', 'foot')
        a_second = front_and_load(self, edition, 'second', 1, 'A', 'shift-second-front-a')
        main_order = self.dispatch('main')
        second_order = self.dispatch('second')
        back_a = self.back(main_order['order'], 1, 'shift-main-back-a')
        return {
            'edition': edition, 'main_order': main_order, 'second_order': second_order,
            'a_main': a_main, 'b_main': b_main, 'a_second': a_second, 'back_a': back_a,
        }

    def _assert_five_page_cut(self, cut, setup):
        self.assertEqual(cut['edition'], setup['edition'])
        self.assertEqual(cut['request'], 'handover-1')
        self.assertEqual([tray['tray'] for tray in cut['trays']], ['main', 'second'])
        main, second = cut['trays']
        self.assertEqual(main['order'], setup['main_order']['order'])
        self.assertEqual(second['order'], setup['second_order']['order'])

        main_slots = {slot['slot']: slot for slot in main['slots']}
        self.assertEqual(set(main_slots), {1, 2})
        self.assertEqual(main_slots[1], {
            'slot': 1, 'sheet': setup['a_main']['sheet'], 'fold': 'A',
            'impression': setup['back_a'],
        })
        self.assertGreaterEqual(setup['back_a']['sequence'], 1)
        self.assertEqual(main_slots[2]['slot'], 2)
        self.assertEqual(main_slots[2]['sheet'], setup['b_main']['sheet'])
        self.assertEqual(main_slots[2]['fold'], 'B')
        self.assertIsNone(main_slots[2]['impression'])

        second_slots = {slot['slot']: slot for slot in second['slots']}
        self.assertEqual(set(second_slots), {1})
        self.assertEqual(second_slots[1]['sheet'], setup['a_second']['sheet'])
        self.assertEqual(second_slots[1]['fold'], 'A')
        self.assertIsNone(second_slots[1]['impression'])
        self.assertNotIn('third', [tray['tray'] for tray in cut['trays']])

    def test_five_page_client_reply_lost_then_replay(self):
        setup = self._build_five_page_line()
        payload = {'edition': setup['edition'], 'request': 'handover-1'}

        # The client never receives the first shift-cut reply, but the server
        # has already anchored the cut and frozen the whole sheet.
        pending = self.line.defer('desk', 'POST', '/shift-cuts', payload)
        self.assertIsNone(pending.release(discard_reply=True))

        # Next shift prints B after the cut and seals a third tray.
        back_b = self.back(setup['main_order']['order'], 2, 'shift-main-back-b', 'foot')
        third_a = front_and_load(self, setup['edition'], 'third', 1, 'A', 'shift-third-front-a')
        third_order = self.dispatch('third')

        cut = self.post('desk', '/shift-cuts', payload)
        self._assert_five_page_cut(cut, setup)
        # B's later receipt is real and newer, but must not enter the old sheet.
        self.assertEqual(back_b['order'], setup['main_order']['order'])
        self.assertGreater(back_b['sequence'], setup['back_a']['sequence'])
        stored = self.get('desk', '/shift-cuts/handover-1')
        self.assertEqual(stored, cut)

        # The main tray still completes the book from the actual A and B receipts.
        book = self.finish(setup['edition'], ['main'])
        self.assertEqual([fold['fold'] for fold in book['folds']], ['A', 'B'])
        by_fold = {fold['fold']: fold for fold in book['folds']}
        self.assertEqual(by_fold['A']['back_source'], setup['back_a'])
        self.assertEqual(by_fold['B']['back_source'], back_b)
        self.assertEqual(by_fold['B']['sheet'], setup['b_main']['sheet'])

        # Restart both ends and re-fetch the original sheet by number.
        self.line.restart('desk')
        self.line.restart('station')
        self.assertEqual(self.get('desk', '/shift-cuts/handover-1'), cut)
        self.assertEqual(self.get('desk', f"/books/{book['book']}"), book)
        self.assertEqual(third_order['tray'], 'third')
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 1)
        self.assertEqual(self.line.count('station', 'station_shift_cuts'), 1)
        self.assertEqual(third_a['fold'], 'A')

    def test_five_page_station_reply_dropped_returns_202_then_resumes(self):
        setup = self._build_five_page_line()
        payload = {'edition': setup['edition'], 'request': 'handover-1'}

        def drop_cut(method, path, status):
            return (method == 'POST' and urlsplit(path).path == '/shift-cuts'
                    and status == 200)

        with relay_peer(self.line, 'desk', drop_cut) as discarded:
            pending = self.post('desk', '/shift-cuts', payload, status=202)
        self.assertEqual(pending, {'edition': setup['edition'], 'request': 'handover-1'})
        self.assertEqual(discarded, [('POST', '/shift-cuts', 200)])
        # The registration is pending and a query reports the same state.
        self.assertEqual(self.get('desk', '/shift-cuts/handover-1', status=202), pending)

        # The station already fixed the cut; meanwhile B is printed and the
        # third tray is sealed after the cut point.
        back_b = self.back(setup['main_order']['order'], 2, 'shift-main-back-b', 'foot')
        front_and_load(self, setup['edition'], 'third', 1, 'A', 'shift-third-front-a')
        self.dispatch('third')

        # Same number + same parameters resumes; the station returns the same
        # first cut boundary and the desk reconstructs the original sheet.
        cut = self.post('desk', '/shift-cuts', payload)
        self._assert_five_page_cut(cut, setup)
        self.assertGreater(back_b['sequence'], setup['back_a']['sequence'])
        self.assertEqual(self.get('desk', '/shift-cuts/handover-1'), cut)

        # A second resume after completion never moves or rebuilds the sheet.
        self.assertEqual(self.post('desk', '/shift-cuts', payload), cut)
        self.assertEqual(self.line.count('desk', 'shift_cuts'), 1)
        self.assertEqual(self.line.count('station', 'station_shift_cuts'), 1)

        # Pending verification did not block back printing; book completion works.
        book = self.finish(setup['edition'], ['main'])
        self.assertEqual([fold['fold'] for fold in book['folds']], ['A', 'B'])

    def test_dropped_impressions_reply_returns_202_then_resumes(self):
        setup = self._build_five_page_line()
        payload = {'edition': setup['edition'], 'request': 'handover-evidence'}

        def drop_impressions(method, path, status):
            return (method == 'GET' and urlsplit(path).path == '/impressions'
                    and status == 200)

        with relay_peer(self.line, 'desk', drop_impressions) as discarded:
            pending = self.post('desk', '/shift-cuts', payload, status=202)
        self.assertEqual(pending, {'edition': setup['edition'],
                                  'request': 'handover-evidence'})
        self.assertTrue(any(path == '/impressions' or urlsplit(path).path == '/impressions'
                            for _, path, _ in discarded), discarded)

        cut = self.post('desk', '/shift-cuts', payload)
        self.assertEqual(cut['request'], 'handover-evidence')
        self.assertEqual([t['tray'] for t in cut['trays']], ['main', 'second'])
        main_a = {s['slot']: s for s in cut['trays'][0]['slots']}[1]
        self.assertEqual(main_a['impression'], setup['back_a'])
        self.assertIsNone({s['slot']: s for s in cut['trays'][0]['slots']}[2]['impression'])

    def test_pending_when_station_unavailable_then_recover(self):
        setup = self._build_five_page_line()
        payload = {'edition': setup['edition'], 'request': 'handover-recover'}
        self.line.stop('station')
        pending = self.post('desk', '/shift-cuts', payload, status=202)
        self.assertEqual(pending, {'edition': setup['edition'],
                                  'request': 'handover-recover'})
        self.get('desk', '/shift-cuts/handover-recover', status=202)
        self.line.restart('station')
        cut = self.post('desk', '/shift-cuts', payload)
        self.assertEqual(cut['request'], 'handover-recover')
        self.assertEqual([t['tray'] for t in cut['trays']], ['main', 'second'])
        main_a = {s['slot']: s for s in cut['trays'][0]['slots']}[1]
        self.assertEqual(main_a['impression'], setup['back_a'])
        self.assertIsNone({s['slot']: s for s in cut['trays'][0]['slots']}[2]['impression'])

    def test_empty_shift_edition_lists_no_trays(self):
        edition = shift_edition(self)['edition']
        cut = self.post('desk', '/shift-cuts',
                        {'edition': edition, 'request': 'empty-handover'})
        self.assertEqual(cut, {'edition': edition, 'request': 'empty-handover', 'trays': []})
        self.assertEqual(self.get('desk', '/shift-cuts/empty-handover'), cut)

    def test_undispatched_order_cannot_be_printed(self):
        edition = shift_edition(self)['edition']
        sheet = self.front(edition, 'A', 'shift-unsealed-front')
        self.load('pending-tray', 1, sheet['sheet'])
        # The tray is loaded but its sealing dispatch has not happened: there is
        # no effective work order and the station must refuse the first print.
        self.post('station', '/back',
                  back_payload(1, 1, 'shift-unsealed-back'), status=404)
        self.assertEqual(self.impressions(1), [])
        self.assertEqual(self.line.count('station', 'back_impressions'), 0)
        # After sealing along the original entry the order becomes effective.
        order = self.dispatch('pending-tray')
        printed = self.back(order['order'], 1, 'shift-unsealed-back')
        self.assertEqual(printed['sheet'], sheet['sheet'])
        self.assertEqual(self.impressions(order['order']), [printed])