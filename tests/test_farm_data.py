"""Farm data on its way: the addon's saved file, Sync's upload, the data repository and back into the addon."""

import io
import json
import pathlib
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

from _setup import make_test_window
import aggregate
import farm_data
import ffscan
import foreverflip_sync as helper
from test_farm_share import share
from test_sync import FakeHub

HOUR = 3600
SPOT = farm_data._text((7290, 405))


def saved(stock=(), hours='', fresh=''):
    shelves = ''.join(f'{ffscan.lua_string(line)}, -- [1]\n' for line in stock)
    return ('\nForeverFlipData = {\n["farm"] = {\n["loot"] = {\n["x"] = 1,\n},\n["out"] = {\n["stock"] = {\n' + shelves
            + '},\n["hours"] = {\n' + hours + '},\n["fresh"] = {\n' + fresh + '},\n},\n},\n}\nForeverFlipRaw = {\n}\n')


def observations(n):
    return saved().replace('["out"] = {\n', '''["out"] = {
["yields"] = {
[%d] = {
["1429:2770"] = {
["runs"] = 2,
["secs"] = 1200,
["stops"] = 40,
["found"] = 16,
["counts"] = {
[2770] = 12,
},
},
},
},
''' % n)


class Rates(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.n = int(self.now // farm_data.WEEK) - 1
        self.line = f'R|{self.n}|1429|2770|2|1200|40|16|2770:12'

    def test_separate_consent_only_completed_weeks_and_retries(self):
        texts = [('A', observations(self.n))]
        self.assertEqual(farm_data.collect(texts, {}, self.now)[0], [])
        lines, sent = farm_data.collect(texts, {}, self.now, rates=True)
        self.assertEqual(lines, [self.line])
        self.assertEqual(farm_data.collect(texts, sent, self.now, rates=True)[0], [])
        self.assertEqual(farm_data.collect([('A', observations(self.n + 1))], {}, self.now, rates=True)[0], [])
        self.assertEqual(farm_data.collect([('A', texts[0][1].replace('"runs"] = 2', '"runs"] = 1'))],
                                      {}, self.now, rates=True)[0], [])

    def test_bad_samples_do_not_enter_the_registry(self):
        for bad in ['1|1200|40|16|2770:12', '2|0|40|16|-', '2|1200|10|16|-', '2|1200|10|1|2770:1 2770:1',
                    '2|1200|40|1|0:1', '2|1200|40|1|2770:9999999', '2|1200|40|1|Ada:1']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                farm_data.read_upload(f'R|{self.n}|1429|2770|{bad}', self.now)

    def test_distinct_people_median_expiry_and_region_boundaries(self):
        def sample(who, qty, market=''):
            line = self.line.replace('2770:12', f'2770:{qty}' if qty else '-')
            return dict(farm_data.read_upload(line, self.now), who=who, market=market, received=self.now)

        group = [sample('a', 0), sample('a', 0), sample('b', 12), sample('c', 14, 'retail-eu')]
        self.assertEqual(farm_data.published(group, ''), 'FFM1\n')
        group.append(sample('d', 200))
        output = farm_data.published(group, '')
        self.assertEqual(output, f'FFM1\nR|wowf|{self.n}|1429|2770|3|400|30|2770:360\n')
        self.assertEqual(farm_data.for_addon(output, set()), output)
        self.assertEqual(farm_data.published(group, 'retail-eu'), 'FFM1\n')
        self.assertEqual(farm_data.prune(group, self.now + 9 * 604800), [])

    def test_two_runs_through_sync_to_a_fresh_addon(self):
        sender = share("""
        for i=1,2 do
            local r=P.start({map=1429,what=2770})
            r.secs,r.farmed=600,600
            for j=1,20 do P.stop(j<=8) end
            P.add('c:2770',6,'m') P.add('c:2835',3,'m') P.add('coin',800,'e')
            P.finish()
        end
        """)

        def encode(t):
            if isinstance(t, str):
                return ffscan.lua_string(t)
            if isinstance(t, (int, float)):
                return str(t)
            return '{\n' + ''.join(f'[{encode(k)}] = {encode(v)},\n' for k, v in t.items()) + '}'

        n = int(sender.globals().now // farm_data.WEEK)
        out = sender.eval('P.saved().out.yields')
        text = saved().replace('["out"] = {\n', '["out"] = {\n["yields"] = ' + encode(out) + ',\n')
        now = sender.globals().now + farm_data.WEEK
        lines, _ = farm_data.collect([('A', text)], {}, now, rates=True)
        self.assertEqual(lines, [f'R|{n}|1429|2770|2|1200|40|16|2770:12'])
        upload = farm_data.read_upload(farm_data.issue_body(lines, 'wowf 1.60.1', '4.0.0'), now)
        text = farm_data.published([dict(upload, who=i) for i in 'abc'], '')
        lua = share(ffscan.lua_data_file([], int(now), farm=farm_data.for_addon(text, set())) + """
        now=now+604800
        S.load(ForeverFlipShared.farm)
        """)
        self.assertEqual(lua.eval('P.rate(1429,2770)[2770]'), 30)
        self.assertEqual(lua.eval('T.odds(1429,2770)'), (.4, 30))

    def test_what_one_player_adds_does_not_remove_the_yields_of_a_zone(self):
        def sample(who, items):
            return dict(farm_data.read_upload(self.line.replace('2770:12', items), self.now), who=who, received=self.now)

        group = [sample(who, '2770:12') for who in 'abc']
        junk = ' '.join(f'{9000 + i}:1' for i in range(20))
        line = f'R|wowf|{self.n}|1429|2770|4|400|30|2770:360'
        self.assertEqual(farm_data.published([*group, sample('d', '2770:12')], ''), f'FFM1\n{line}\n')
        group.append(sample('d', junk))
        self.assertEqual(farm_data.published(group, ''), f'FFM1\n{line}\n')
        # Two of three name each of 30 things: the line keeps the 20 that bring the most.
        lists = ([*range(20)], [*range(10, 30)], [*range(10), *range(20, 30)])
        many = [sample(who, ' '.join(f'{100 + i}:{i + 1}' for i in ids)) for who, ids in zip('abc', lists)]
        items = farm_data.published(many, '').split('|')[-1].split()
        self.assertEqual([int(pair.split(':')[0]) for pair in items], [*range(110, 130)])

    def test_a_measurement_without_stops_affects_yield_only(self):
        line = self.line.replace('|40|16|2770:12', '|0|0|-')
        row = farm_data.read_upload(line, self.now)
        text = farm_data.published([dict(row, who=who) for who in 'abc'], '')
        self.assertEqual(text, f'FFM1\nR|wowf|{self.n}|1429|2770|3|0|0|-\n')


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.hour, self.week = int(self.now // HOUR), farm_data.this_week(self.now)
        self.utc = int(self.now // farm_data.WEEK)

    def test_a_shelf_goes_once_and_a_week_when_it_is_over(self):
        week, utc = self.week, self.utc
        text = saved([f'Realm-Alliance|1313|{self.hour - 3}|lt.2:lu.0', f'Realm-Alliance|1313|{self.hour - 1}|lt.1',
                      f'Realm-Alliance|99|{self.hour - 60}|lt.1', 'broken'],
                     f'[{utc}] = {{\n["1429:20"] = 600,\n}},\n[{utc - 1}] = {{\n["1429:20"] = 5400,\n["1429:21"] = 20,\n}},\n',
                     f'[{week}] = "1429 {SPOT} 2770\\n",\n[{week - 1}] = "1433 {SPOT} 2771\\n1433 bad 5\\n",\n')
        lines, sent = farm_data.collect([('A', text)], {}, self.now)
        self.assertEqual(lines, [f'S|Realm-Alliance|1313|{self.hour - 1}|lt.1', f'H|{utc - 1}|1429|20:90',
                                 'P|1433|2771|7290,405'])
        self.assertEqual(farm_data.describe(lines), '1 merchant, 1 new place, the week by zone and hour')
        self.assertEqual(farm_data.collect([('A', text)], json.loads(json.dumps(sent)), self.now)[0], [])
        # The running week leaves once it is over.
        later, _ = farm_data.collect([('A', text)], sent, self.now + 7 * 86400)
        self.assertEqual(later, [f'H|{utc}|1429|20:10', 'P|1429|2770|7290,405'])

    def test_hours_counted_by_the_players_own_clock_stay_here(self):
        # An addon from before kept them under "weeks": nobody can tell which hour of the day it was elsewhere.
        text = saved(hours=f'[{self.utc - 1}] = {{\n["1429:20"] = 5400,\n}},\n').replace('["hours"]', '["weeks"]')
        self.assertEqual(farm_data.collect([('A', text)], {}, self.now)[0], [])

    def test_what_does_not_fit_into_one_upload_waits_for_the_next(self):
        stock = [f'Realm-Alliance|{n}|{self.hour - 1}|lt.2' for n in range(1, 76)]
        spots = ''.join(f'1429 {farm_data._text((n, n))} 2770\\n' for n in range(700))
        text = saved(stock, fresh=f'[{self.week - 1}] = "{spots}",\n')
        lines, sent = farm_data.collect([('A', text)], {}, self.now)
        self.assertEqual(farm_data.collect([('A', text)], sent, self.now)[0], [])
        uploads = []
        while lines:
            first, lines = farm_data.batch(lines, self.now)
            uploads.append(farm_data.read_upload(farm_data.issue_body(first, 'wowf 1.60.1', '4.0.0'), self.now))
        self.assertEqual(len(uploads), 2)
        self.assertEqual(sorted(s[1] for u in uploads for s in u['stock']), list(range(1, 76)))
        self.assertEqual(len({tuple(spot) for u in uploads for p in u['places'] for spot in p[2]}), 700)

    def test_what_waits_too_long_is_left_out(self):
        old, new = (f'S|Realm-Alliance|1313|{self.hour - n}|lt.{n}' for n in (5, 2))
        gone, rate = f'S|Realm-Alliance|7|{self.hour - 60}|lt.1', f'R|{self.utc - 1}|1429|2770|2|1200|40|16|2770:12'
        stale, place = f'H|{self.utc - 9}|1429|20:90', 'P|1429|2770|1,1'
        waiting = [old, gone, new, stale, place, place, rate, 'S|broken', rate.replace(':12', ':13')]
        self.assertEqual(farm_data.batch(waiting, self.now), ([new, place], []), 'yields have a switch of their own')
        self.assertEqual(farm_data.batch(waiting, self.now, rates=True),
                         ([new, place, rate], [rate.replace(':12', ':13')]), 'one line a zone and goal')

    def test_a_save_without_farm_data_sends_nothing(self):
        self.assertEqual(farm_data.collect([('A', 'ForeverFlipData = {\n["settings"] = {\n},\n}\n')], {}, self.now)[0], [])


class UploadTests(unittest.TestCase):
    def read(self, *lines):
        return farm_data.read_upload(farm_data.issue_body(list(lines), 'wowf 1.60.1', '4.0.0'), time.time())

    def test_what_is_refused(self):
        hour, week = int(time.time() // HOUR), int(time.time() // 86400 // 7)
        good = self.read(f'S|Realm-Alliance|1313|{hour}|lt.2', f'H|{week - 1}|1429|20:90', 'P|1429|2770|1,2 8099,0')
        self.assertEqual(good['stock'][0][3], {785: 2})
        self.assertEqual(good['places'], [[1429, 2770, [[1, 2], [8099, 0]]]])
        for bad in ('S|Realm-Pirates|1|%d|lt.2' % hour, 'S|Realm-Alliance|1|%d|lt.2' % (hour + 5), 'P|1429|2770|9000,1',
                    'H|%d|1429|24:5' % week, 'H|%d|1429|2:9999' % week, 'H|%d|1429|2:5' % (week + 1), 'P|x|1|1,1',
                    'S|Realm-Alliance|1|%d|%s' % (hour, ':'.join(f'{n}.1' for n in range(10, 40))),
                    'S|Realm-Alliance|1|%d|lt.1' % (hour - 100), 'S|@somebody-Alliance|1|%d|lt.1' % hour):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.read(bad)
        with self.assertRaises(ValueError):
            self.read('P|1429|2770|' + ' '.join(f'{n},1' for n in range(700)))

    def test_a_week_too_old_does_not_take_the_rest_with_it(self):
        hour, week = int(time.time() // HOUR), int(time.time() // farm_data.WEEK)
        old = week - farm_data.KEEP_WEEKS - 1
        upload = self.read(f'S|Realm-Alliance|1313|{hour}|lt.2', f'H|{old}|1429|20:90', f'H|{week - 1}|1429|21:30',
                           f'R|{old}|1429|2770|2|1200|40|16|2770:12')
        self.assertEqual(len(upload['stock']), 1)
        self.assertEqual(upload['hours'], [[week - 1, 1429, {21: 30}]])
        self.assertFalse(upload.get('yields'))
        for bad in (f'H|{old}|1429|24:90', f'R|{old}|1429|2770|2|1200|10|16|-', f'R|{week}|1429|2770|2|1200|40|16|2770:12'):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.read(f'S|Realm-Alliance|1313|{hour}|lt.2', bad)


class FarmHub(FakeHub):
    def __init__(self):
        super().__init__()
        self.farm = []

    def upload_farm(self, number, login, *lines, client='wowf 1.60.1'):
        self.farm.append({'number': number, 'user': {'login': login}, 'title': 'Farm upload: x',
                          'body': farm_data.issue_body(list(lines), client, '4.0.0')})

    def farm_issues(self):
        return [i for i in self.farm if i['number'] not in self.closed]


class AggregateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.hub, self.now = pathlib.Path(folder.name), FarmHub(), time.time()
        self.hour, self.week = int(self.now // HOUR), int(self.now // 86400 // 7)

    def lines(self, market=''):
        path = self.data / 'shared' / market / 'farm.txt'
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else None

    def test_two_players_make_a_report_count(self):
        hub, hour, week = self.hub, self.hour, self.week
        hub.upload_farm(1, 'one', f'S|Realm-Alliance|1313|{hour - 2}|lt.2:lu.0', 'P|1429|2770|100,100 5000,5000',
                        f'H|{week - 1}|1429|20:90')
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(self.lines(), ['FFM1', f'S|Realm-Alliance|1313|{hour - 2}|1|lt.2:lu.0',
                                        f'P|1429|1|2770|{farm_data._text((100, 100))}{farm_data._text((5000, 5000))}'])
        self.assertTrue(hub.closed[1])
        # The same player again is still one; another one near the place is the second.
        hub.upload_farm(2, 'One', f'S|Realm-Alliance|1313|{hour - 1}|lt.1', 'P|1429|2770|102,101')
        hub.upload_farm(3, 'two', f'S|Realm-Alliance|1313|{hour}|lt.4:lu.3', 'P|1429|2770|110,90', f'H|{week - 1}|1429|20:30')
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(self.lines(), [
            'FFM1', f'S|Realm-Alliance|1313|{hour}|2|lt.4', f'S|Realm-Alliance|1313|{hour}|1|lu.3',
            f'P|1429|2|2770|{farm_data._text((100, 100))}', f'P|1429|1|2770|{farm_data._text((5000, 5000))}',
            'H|1429|' + ' '.join('120' if h == 20 else '0' for h in range(24))])
        kept = (self.data / 'registry' / 'farm.jsonl').read_text()
        self.assertNotIn('one', kept.lower())
        self.assertNotIn('two', kept.lower())
        # Two days later the shelves are gone, the places are not.
        aggregate.process(hub, self.data, self.now + 3 * 86400)
        self.assertEqual([line[0] for line in self.lines()], ['F', 'P', 'P', 'H'])

    def test_yields_stay_in_their_market_and_expire_even_after_the_last_upload(self):
        for i, name in enumerate(('one', 'two', 'three')):
            self.hub.upload_farm(i + 1, name, f'R|{self.week - 1}|2405|ore|2|1200|40|16|237359:20 237361:10',
                                 client='wow 12.1.7 eu')
        self.hub.upload_farm(4, 'four', f'R|{self.week - 1}|2405|ore|2|1200|40|16|237359:99', client='wow 12.1.7 us')
        self.hub.upload_farm(5, 'five', f'R|{self.week - 1}|2405|ore|2|1200|40|16|2770:99')
        aggregate.process(self.hub, self.data, self.now)
        self.assertEqual(self.lines('retail-eu'), ['FFM1', f'R|wow|{self.week - 1}|2405|ore|3|400|30|237359:600 237361:300'])
        self.assertEqual(self.lines('retail-us'), ['FFM1'])
        self.assertEqual(self.lines(), ['FFM1'])
        aggregate.process(self.hub, self.data, self.now + farm_data.WEEK * 9)
        self.assertEqual(self.lines('retail-eu'), ['FFM1'])

    def test_refusals_and_retail(self):
        hub = self.hub
        hub.created['new'] = self.now - 86400
        hub.upload_farm(1, 'new', 'P|1429|2770|1,1')
        hub.upload_farm(2, 'old', 'P|1429|2770|9999,1')
        hub.upload_farm(3, 'old', 'P|1429|2770|1,1', client='wow_classic 5.5')
        hub.upload_farm(4, 'old', 'P|2248|210930|1,1', client='wow 12.1.7 eu')
        hub.upload_farm(5, 'other', 'P|2248|210930|1,1', client='wow 12.1.7 us')
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(hub.closed, {1: False, 2: False, 3: False, 4: True, 5: True})
        self.assertIn('younger than 7 days', hub.comments[1])
        # The zones are the same in every region.
        self.assertEqual(self.lines('retail-eu'), self.lines('retail-us'))
        self.assertEqual(self.lines('retail-eu')[1][:16], 'P|2248|2|210930|')
        self.assertIsNone(self.lines())
        self.assertEqual(json.loads((self.data / 'shared' / 'index.json').read_text()), {})

    def test_what_a_banned_account_sent_is_taken_out(self):
        for number, name in ((1, 'Cheat'), (2, 'cheat2'), (3, 'honest')):
            self.hub.upload_farm(number, name, 'P|1429|2770|100,100')
        aggregate.process(self.hub, self.data, self.now)
        spot = farm_data._text((100, 100))
        self.assertEqual(self.lines(), ['FFM1', f'P|1429|3|2770|{spot}'])
        banned = self.data / 'registry' / 'uploaders.json'
        banned.write_text(json.dumps({'banned': ['cheat', 'Cheat2']}), encoding='utf-8')
        aggregate.process(self.hub, self.data, self.now)
        self.assertEqual(self.lines(), ['FFM1', f'P|1429|1|2770|{spot}'])
        self.assertEqual(len(farm_data.load(self.data)), 1)
        banned.write_text(json.dumps({'banned': ['cheat', 'cheat2', 'honest']}), encoding='utf-8')
        aggregate.process(self.hub, self.data, self.now)
        self.assertEqual(self.lines(), ['FFM1'])

    def test_an_issue_is_answered_after_the_push(self):
        self.hub.upload_farm(7, 'one', 'P|1429|2770|1,1')
        aggregate.process(self.hub, self.data, self.now, defer_completion=True)
        self.assertEqual(self.hub.closed, {})
        aggregate.process(self.hub, self.data, self.now, defer_completion=True)
        self.assertEqual(len(farm_data.load(self.data)), 1, 'one upload counts once')
        aggregate.complete_registered(self.hub, self.data)
        self.assertEqual(self.hub.closed, {7: True})


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.game = pathlib.Path(folder.name) / '_forever_'
        self.saves = self.game / 'WTF' / 'Account' / 'ACC' / 'SavedVariables'
        self.saves.mkdir(parents=True)
        self.made, self.answers = [], {}
        test = self

        class Hub:
            def __init__(self, repo, token):
                pass

            def create_issue(self, title, body):
                if test.fail:
                    raise urllib.error.URLError('offline')
                test.made.append((title, body))
                return {'number': len(test.made)}

            def issue(self, number):
                return {'state': 'closed' if number in test.answers else 'open'}

            def last_comment(self, number):
                return test.answers[number]

        self.fail = False
        for name, value in (('GitHub', Hub), ('client_line', lambda game: 'wowf 1.60.1'), ('log', lambda line: None)):
            patcher = patch.object(helper, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, *stock):
        (self.saves / 'ForeverFlip.lua').write_text(saved(stock), encoding='utf-8')

    def run_once(self, state, farm=True, paths=None):
        return helper.run_once(self.game, 'o/r', state, 'token', False, paths=paths, download=False, farm=farm)

    def test_nothing_is_sent_before_the_player_agrees(self):
        self.save(f'Realm-Alliance|1313|{int(time.time() // HOUR)}|lt.2')
        self.run_once({}, farm=False)
        self.assertEqual(self.made, [])
        session = helper.SyncSession(self.game, 'o/r', {}, self.game / 's.json', 'token', True, {})
        self.assertFalse(session.farm)
        session.config['farm'] = True
        self.assertTrue(session.farm)

    def test_uploads_wait_a_quarter_of_an_hour_and_a_failed_one_goes_again(self):
        hour, state = int(time.time() // HOUR), {}
        self.save(f'Realm-Alliance|1313|{hour}|lt.2')
        self.fail = True
        with self.assertRaises(helper.SyncError):
            self.run_once(state)
        self.fail = False
        self.run_once(state, paths=[])
        self.assertEqual(len(self.made), 1)
        self.assertTrue(self.made[0][0].startswith('Farm upload: forever '), self.made[0][0])
        self.save(f'Realm-Alliance|1313|{hour}|lt.1')
        self.run_once(state)
        self.assertEqual(len(self.made), 1)
        state['farm']['sent_at'] -= helper.FARM_GAP
        self.run_once(state, paths=[])
        self.assertIn('|lt.1', self.made[1][1])
        self.assertIn('1 merchant, sent', helper.community_report(state)['farm'])
        self.answers[2] = 'The farm data was refused: GitHub accounts younger than 7 days cannot upload yet.'
        self.run_once(state, paths=[])
        self.assertIn('refused: GitHub accounts younger', helper.community_report(state)['farm'])

    def refusal(self, **account):
        """What the data repository really answers, out of aggregate.py."""
        hub, now = FarmHub(), time.time()
        hub.created['one'] = now - account.get('age', 90) * 86400
        uploads = [{'who': aggregate.who_is('one'), 'received': now - 60}] * account.get('before', 0)
        hub.upload_farm(1, 'one', 'P|1429|2770|1,1')
        with self.assertRaises(ValueError) as refused:
            aggregate.accept_farm(hub, hub.farm[0], uploads, {'banned': account.get('banned', []), 'trusted': []}, now)
        return f'The farm data was refused: {refused.exception}.'

    def test_what_was_refused_for_a_reason_that_passes_goes_again(self):
        hour = int(time.time() // HOUR)
        for answer in (self.refusal(age=3), self.refusal(before=aggregate.MAX_PER_DAY)):
            with self.subTest(answer):
                self.made.clear(), self.answers.clear()
                state = {}
                self.save(f'Realm-Alliance|1313|{hour}|lt.2')
                self.run_once(state)
                self.answers[1] = answer
                state['farm']['sent_at'] -= helper.FARM_GAP
                self.run_once(state, paths=[])
                self.assertEqual(len(self.made), 1, 'not at once: the next one would be refused too')
                state['farm']['retry_at'] -= helper.FARM_AGAIN
                self.run_once(state, paths=[])
                self.assertEqual(len(self.made), 2)
                self.assertIn(f'S|Realm-Alliance|1313|{hour}|lt.2', self.made[1][1])
                self.answers[2] = "Added to the community's farm data."
                state['farm']['sent_at'] -= helper.FARM_GAP
                self.run_once(state)
                self.assertEqual(len(self.made), 2, 'accepted once')
                self.assertFalse(state['farm'].get('open') or state['farm'].get('queue'))

    def test_what_is_refused_for_good_does_not_go_again(self):
        state = {}
        self.save(f'Realm-Alliance|1313|{int(time.time() // HOUR)}|lt.2')
        self.run_once(state)
        self.answers[1] = self.refusal(banned=['one'])
        state['farm']['sent_at'] -= helper.FARM_GAP
        self.run_once(state)
        self.assertEqual(len(self.made), 1)
        self.assertIn('not accepted', helper.community_report(state)['farm'])

    def test_every_open_upload_is_followed(self):
        hour, state = int(time.time() // HOUR), {}
        for left in (3, 2):
            self.save(f'Realm-Alliance|{left}|{hour}|lt.{left}')
            self.run_once(state)
            state['farm']['sent_at'] -= helper.FARM_GAP
        self.assertEqual(len(self.made), 2)
        self.answers.update({1: self.refusal(age=3), 2: self.refusal(age=3)})
        self.run_once(state, paths=[])
        state['farm']['retry_at'] -= helper.FARM_AGAIN
        self.run_once(state, paths=[])
        for left in (3, 2):
            self.assertIn(f'|{left}|{hour}|lt.{left}', self.made[2][1])

    def test_the_rest_of_a_large_upload_goes_a_quarter_of_an_hour_later(self):
        hour, state = int(time.time() // HOUR), {}
        self.save(*(f'Realm-Alliance|{n}|{hour}|lt.2' for n in range(1, 76)))
        self.run_once(state)
        self.run_once(state, paths=[])
        self.assertEqual(len(self.made), 1)
        state['farm']['sent_at'] -= helper.FARM_GAP
        self.run_once(state, paths=[])
        self.assertEqual([body.count('\nS|') for _, body in self.made], [60, 15])
        state['farm']['sent_at'] -= helper.FARM_GAP
        self.run_once(state)
        self.assertEqual(len(self.made), 2)

    def test_sync_stops_before_the_limit_of_a_day(self):
        self.assertLess(helper.FARM_DAY, aggregate.MAX_PER_DAY)
        now = time.time()
        self.save(f'Realm-Alliance|1313|{int(now // HOUR)}|lt.2')
        state = {'farm': {'times': [int(now) - 3600] * helper.FARM_DAY}}
        self.run_once(state)
        self.assertEqual(self.made, [])
        state['farm']['times'] = [int(now) - 86401] * helper.FARM_DAY
        self.run_once(state, paths=[])
        self.assertEqual(len(self.made), 1)

    def test_an_upload_of_an_older_sync_is_still_followed(self):
        state = {'farm': {'issue': 5, 'sent_at': int(time.time()) - 3600, 'said': '1 merchant'}}
        self.answers[5] = self.refusal(banned=['one'])
        self.run_once(state, paths=[])
        self.assertIn('not accepted', helper.community_report(state)['farm'])
        self.assertNotIn('issue', state['farm'])

    def test_farm_data_that_cannot_be_read_does_not_hold_up_the_prices(self):
        summary = ffscan.encode_summary('Realm-Horde', 1_700_000_000, {'1': (10, 9, 2)})
        farm = ['FFM1\nP|1429|2|2770|aaaa\n']

        def urlopen(req, timeout=None):
            if req.full_url.endswith('/status.json'):
                raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, None)
            if req.full_url.endswith('/farm.txt'):
                if not farm:
                    raise urllib.error.HTTPError(req.full_url, 500, 'Server Error', {}, None)
                return Answer(farm.pop().encode(), {'ETag': 'x'})
            return Answer(summary.encode())

        data = self.game / 'Interface' / 'AddOns' / 'ForeverFlip_Shared' / 'Data.lua'
        with patch.object(helper, 'my_scopes', return_value={'Realm-Horde'}), \
                patch.object(helper.urllib.request, 'urlopen', urlopen), patch.dict(helper._SHARED, clear=True):
            self.assertEqual(helper.download_shared(self.game, 'o/r', []), 1)
            self.assertIn('P|1429|2|2770|aaaa', data.read_text(encoding='utf-8'))
            data.unlink()
            self.assertEqual(helper.download_shared(self.game, 'o/r', []), 1)
            self.assertIn('P|1429|2|2770|aaaa', data.read_text(encoding='utf-8'), 'the last one that came')
            helper._SHARED.clear()
            self.assertEqual(helper.download_shared(self.game, 'o/r', []), 1)
        written = data.read_text(encoding='utf-8')
        self.assertIn(summary, written)
        self.assertNotIn('farm =', written)

    def test_old_farm_permission_and_download_only_keep_weekly_totals_local(self):
        n = int(time.time() // farm_data.WEEK) - 1
        (self.saves / 'ForeverFlip.lua').write_text(observations(n), encoding='utf-8')
        state = {}
        for active, option in ((True, {}), (True, {'farmRates': 'yes'}), (False, {'farmRates': True})):
            helper.run_once(self.game, 'o/r', state, 'token', False, download=False, farm=active, config=option)
        self.assertEqual(self.made, [])
        helper.run_once(self.game, 'o/r', state, 'token', False, download=False, paths=[], farm=True, config={'farmRates': True})
        self.assertEqual(len(self.made), 1)
        self.assertIn(f'R|{n}|1429|2770|2|1200|40|16|2770:12', self.made[0][1])
        self.assertNotIn('ACC', self.made[0][1])

    def test_the_way_from_one_addon_into_another(self):
        sender = share('''
        F.FarmStock.learn(1313,'Maria',{}) S.logShelf(1313,G.enc(785)..'.'..G.enc(2))
        S.onPlace(1429,0.9,0.05,2770) out=F.db.farm.out scope=F.Engine.scope()
        ''')
        out, scope = sender.globals().out, sender.globals().scope
        now = sender.globals().now
        text = saved(out.stock.values(), '', ''.join(f'[{n}] = {ffscan.lua_string(v)},\n' for n, v in out.fresh.items()))
        lines, _ = farm_data.collect([('A', text)], {}, now + 8)
        self.assertEqual(len(lines), 1)
        later, _ = farm_data.collect([('A', text)], {}, now + 8 * 86400)
        body = farm_data.issue_body(lines + later, 'wowf 1.60.1', '4.0.0')
        upload = {**farm_data.read_upload(body, now), 'who': 'a', 'received': now, 'market': ''}
        shared = farm_data.for_addon(farm_data.published([upload, {**upload, 'who': 'b'}], ''), {scope})
        receiver = share(ffscan.lua_data_file([], int(now), farm=shared) + '''
        S.load(ForeverFlipShared.farm) -- as Core.lua does at the login
        shelf=S.shelf(1313,785) place=S.places(1429)[1]
        ''')
        shelf, place = receiver.globals().shelf, receiver.globals().place
        self.assertEqual((shelf.avail, shelf.n), (2, 2))
        self.assertEqual((place.id, place.n), (2770, 2))
        self.assertIsNone(farm_data.for_addon('FFM1\nS|Other-Horde|1|1|1|a.1\n', {scope}))


class Answer(io.BytesIO):
    def __init__(self, body, headers=()):
        super().__init__(body)
        self.headers = dict(headers)


class CommentTests(unittest.TestCase):
    def test_only_the_data_repository_answers(self):
        bot = {'body': 'The farm data was refused: a reason.', 'user': {'login': 'github-actions[bot]', 'type': 'Bot'},
               'author_association': 'NONE'}
        other = {'body': 'refused: your account is blocked, sign in again at https://example.org',
                 'user': {'login': 'github-actions', 'type': 'User'}, 'author_association': 'NONE'}
        owner = {'body': 'The scan was refused: by hand.', 'user': {'login': 'somebody', 'type': 'User'},
                 'author_association': 'OWNER'}
        hub = helper.GitHub('o/r', 'token')
        for comments, said in (([bot, other], bot['body']), ([other], ''), ([], ''), (None, ''),
                               ([bot, owner, other, {'body': 'x', 'user': None}], owner['body'])):
            with patch.object(hub, 'request', return_value=comments):
                self.assertEqual(hub.last_comment(1), said)


class WindowTests(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter
            self.root = tkinter.Tk()
        except Exception as error:  # no display
            self.skipTest(f'Tk is not available: {error}')
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        import sync_gui
        self.gui = sync_gui
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.window = make_test_window(self.root, folder.name, helper, {})
        self.window.set_busy(False)

    def test_the_question_comes_first_and_the_line_tells_what_was_sent(self):
        w = self.window
        self.assertTrue(w.farm_button.instate(['disabled']), 'not signed in')
        w.account = ('Somebody', 'helper')
        w.refresh_share_state()
        self.assertIn('not shared', w.farm_hint.get())
        asked = []
        with patch.object(self.gui, 'FarmQuestion', side_effect=lambda window, agreed: asked.append((window, agreed))), \
                patch.object(helper, 'save_json') as kept:
            w.farm_button.toggle()
            self.assertEqual(len(asked), 1)
            self.assertFalse(w.farm.get(), 'the switch stays off until the answer')
            kept.assert_not_called()
            asked[0][1]()
            self.assertTrue(w.farm.get() and w.config['farm'])
            w.report = {'farm': '2 merchants, sent 31.12 12:00'}
            w.refresh_farm()
            self.assertIn('2 merchants', w.farm_hint.get())
            self.assertIn('GitHub name', w.farm_hint.get())
            w.farm_button.toggle()
        self.assertEqual(len(asked), 1, 'turning it off asks nothing')
        self.assertIs(w.config['farm'], False)

    def test_weekly_totals_start_unchecked_and_switching_off_clears_the_permission(self):
        import tkinter
        w = self.window
        with patch.object(tkinter.Toplevel, 'grab_set'), patch.object(helper, 'save_json'):
            question = self.gui.FarmQuestion(tkinter.Toplevel(self.root), lambda rates=False: w.set_farm(True, rates))
            self.assertFalse(question.rates.get())
            question.rate_button.toggle()
            question.yes.click()
            self.assertTrue(w.config['farmRates'])
            w.set_farm(False)
            self.assertFalse(w.config['farmRates'])

    def test_the_question_names_everything_that_is_sent(self):
        import tkinter
        agreed = []
        with patch.object(tkinter.Toplevel, 'grab_set'):
            question = self.gui.FarmQuestion(tkinter.Toplevel(self.root), lambda: agreed.append(True))
        said = ' '.join(question.LINES)
        for part in ('GitHub name is visible', 'your realm and faction', 'the merchant'):
            self.assertIn(part, said)
        question.yes.click()
        self.assertEqual(agreed, [True])


if __name__ == '__main__':
    unittest.main()
