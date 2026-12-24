import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from stock_radar.domain import TW
from stock_radar.store import Store
from stock_radar import close_review, revenue_book as rb

# 2027-01: the 9th and 10th are a weekend, so the 11th (Monday) is the rebalance day.
SCHEDULE = {'closed_dates': {}, 'roc_years': [115, 116]}

ROW = '<tr><td>{s}</td><td>X</td><td>{a:,}</td><td>1</td><td>{b:,}</td><td>0</td><td>0</td></tr>'


def table(rows):
    return ('<table>' + ''.join(ROW.format(s=s, a=a, b=b) for s, a, b in rows) + '</table>').encode('big5')


def months_for(symbols, yoy_now, base=0.05, n=13):
    """Report month 2026-12 and twelve months before it: a steady `base` growth, then `yoy_now`."""
    out = {}
    for i in range(n):
        y, m = rb.back(2026, 12, i)
        out[rb.key(y, m)] = {s: [100 * (1 + (yoy_now[s] if i == 0 else base + 0.001 * i)), 100]
                             for s in symbols}
    return out


class Fixture(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.store = Store(self.folder / 'r.db')
        self.addCleanup(shutil.rmtree, self.folder)
        self.addCleanup(self.store.close)
        self.store.set_meta('trading_calendar', SCHEDULE)

    def prices(self, days, symbols, price=100.0, volume=1000):
        with self.store.transaction():
            for d in days:
                self.store.db.execute('INSERT OR REPLACE INTO market_days VALUES(?,?,?)', (
                    d, 'prices', json.dumps({s: [price, price, price, price, volume] for s in symbols})))


class ParseAndSurprise(unittest.TestCase):
    def test_parses_codes_and_skips_rows_that_are_not_companies(self):
        body = table([('2330', 300, 200), ('1101', 50, 60)]) + '<tr><td>合計</td><td>9</td></tr>'.encode('big5')
        self.assertEqual(rb.parse(body), {'2330': [300.0, 200.0], '1101': [50.0, 60.0]})

    def test_surprise_is_against_the_companys_own_year(self):
        months = months_for(['A', 'B'], {'A': 0.40, 'B': 0.06})
        a, b = rb.surprise(months, 2026, 12, 'A'), rb.surprise(months, 2026, 12, 'B')
        self.assertGreater(a, b)
        self.assertGreater(b, 0)

    def test_no_surprise_without_twelve_clean_months(self):
        months = months_for(['A'], {'A': 0.4})
        months.pop('2026-05')
        self.assertIsNone(rb.surprise(months, 2026, 12, 'A'))


class Calendar(unittest.TestCase):
    def test_first_trading_day_after_the_tenth(self):
        self.assertTrue(rb.rebalance_day(date(2027, 1, 11), SCHEDULE))
        self.assertFalse(rb.rebalance_day(date(2027, 1, 12), SCHEDULE))
        self.assertFalse(rb.rebalance_day(date(2027, 1, 8), SCHEDULE))
        holiday = {'closed_dates': {'2027-01-11': 'x'}, 'roc_years': [116]}
        self.assertTrue(rb.rebalance_day(date(2027, 1, 12), holiday))


class Sync(Fixture):
    def test_last_month_waits_for_the_deadline_and_history_is_not_refetched(self):
        asked = []

        class Http:
            def get(self, url, timeout, headers):
                asked.append(url)
                r = type('R', (), {})()
                r.content = table([(str(1000 + i), 10, 9) for i in range(600)])
                r.raise_for_status = lambda: None
                return r

        rb.sync(self.store, datetime(2027, 1, 9, 6, 30, tzinfo=TW), rb.LISTED, Http(), pause=0)
        self.assertNotIn('2026-12', self.store.meta('revenue_months')['months'])
        first = len(asked)
        rb.sync(self.store, datetime(2027, 1, 11, 6, 30, tzinfo=TW), rb.LISTED, Http(), pause=0)
        self.assertIn('2026-12', self.store.meta('revenue_months')['months'])
        # Only December is new; November was fetched in January, after its own deadline.
        self.assertEqual(len(asked) - first, 1)
        self.assertTrue(asked[-1].endswith('t21sc03_115_12_0.html'))


class Account(Fixture):
    def setup_month(self, n=45):
        symbols = [str(2000 + i) for i in range(n)]
        days = [f'2026-12-{d:02d}' for d in (14, 15, 16, 17, 18, 21, 22, 23, 24, 25, 28, 29, 30, 31)] + \
               ['2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07', '2027-01-08']
        self.prices(days, symbols)
        self.store.set_meta('revenue_months', {'months': months_for(
            symbols, {s: 0.01 * i for i, s in enumerate(symbols)}), 'fetched': {}})
        self.store.upsert_instruments([{'symbol': s, 'name': f'名{s}', 'kind': 'stock'} for s in symbols])
        return symbols, days

    def test_plans_the_highest_surprises_before_the_open_and_buys_them_at_that_open(self):
        symbols, _ = self.setup_month()
        out = rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW), rb.LISTED)
        self.assertEqual(out['status'], 'planned')
        picks = [p['symbol'] for p in out['picks']]
        self.assertEqual(len(picks), rb.TOP)
        self.assertEqual(picks[0], symbols[-1])
        self.assertNotIn(symbols[0], picks)
        # The first evening opens the account; the rebalance evening trades at the open.
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), rb.LISTED)
        with self.store.transaction():
            self.store.db.execute('INSERT INTO market_days VALUES(?,?,?)', ('2027-01-11', 'prices', json.dumps(
                {s: [110.0, 120.0, 100.0, 115.0, 1000] for s in symbols})))
        result = rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.LISTED)
        step = result['steps'][-1]
        self.assertEqual(len(step['bought']), rb.TOP)
        # Opened at 110, over the cap of 106 (the 100 close +6%); the low of 100 traded through it.
        self.assertTrue(all(b['price'] == 106.0 and b['stop'] == 90.1 for b in step['bought']))
        book = rb.load_book(self.store, rb.LISTED)
        self.assertLessEqual(sum(p['shares'] * p['entry'] for p in book.positions.values()), rb.STARTING_CASH)
        self.assertIn('換股', rb.text(result, rb.LISTED))
        # A second run the same evening trades nothing.
        self.assertEqual(rb.run(self.store, datetime(2027, 1, 11, 18, 5, tzinfo=TW), rb.LISTED)['status'], 'already_done')

    def test_a_list_written_after_the_open_is_not_traded(self):
        symbols, _ = self.setup_month()
        self.assertEqual(rb.plan(self.store, datetime(2027, 1, 11, 9, 5, tzinfo=TW), rb.LISTED)['status'], 'too_late')
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), rb.LISTED)
        self.prices(['2027-01-11'], symbols)
        result = rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.LISTED)
        self.assertTrue(result['steps'][-1].get('late_plan'))
        self.assertEqual(rb.load_book(self.store, rb.LISTED).positions, {})
        self.assertIn('不換股', rb.text(result, rb.LISTED))

    def test_names_that_fall_out_are_sold_at_the_open(self):
        symbols, _ = self.setup_month()
        rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW), rb.LISTED)
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), rb.LISTED)
        self.prices(['2027-01-11'], symbols)
        rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.LISTED)
        plan = self.store.meta('revenue_plan')
        dropped = plan['picks'][0]['symbol']
        plan['picks'] = [p for p in plan['picks'] if p['symbol'] != dropped] + [{'symbol': symbols[0], 'sur': 0}]
        plan['day'], plan['planned_at'] = '2027-02-11', '2027-02-11T06:31:00+08:00'
        self.store.set_meta('revenue_plan', plan)
        self.prices(['2027-02-11'], symbols, price=90.0)
        result = rb.run(self.store, datetime(2027, 2, 11, 18, 0, tzinfo=TW), rb.LISTED)
        step = result['steps'][-1]
        self.assertEqual([s['symbol'] for s in step['sold']], [dropped])
        self.assertEqual([b['symbol'] for b in step['bought']], [symbols[0]])


class Prices(Fixture):
    """The entry cap and the stop (revenue-surprise-v2)."""
    def opened(self, bar):
        symbols, _ = Account.setup_month(self)
        rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW), rb.LISTED)
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), rb.LISTED)
        self.day('2027-01-11', symbols, bar)
        return symbols, rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.LISTED)

    def day(self, d, symbols, bar):
        with self.store.transaction():
            self.store.db.execute('INSERT OR REPLACE INTO market_days VALUES(?,?,?)', (
                d, 'prices', json.dumps({s: list(bar) for s in symbols})))

    def test_the_plan_carries_each_names_buy_limit_and_the_morning_message_shows_it(self):
        symbols, _ = Account.setup_month(self)
        plan = rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW), rb.LISTED)
        self.assertTrue(all(p['close'] == 100.0 and p['cap'] == 106.0 for p in plan['picks']))
        lines = rb.morning_lines(rb.LISTED, self.store.meta('revenue_plan'), '2027-01-11', 1500)
        self.assertIn('上市營收帳戶今天換股', lines[0])
        self.assertIn(f"名{symbols[-1]} 106", lines[1])
        self.assertEqual(rb.morning_lines(rb.LISTED, self.store.meta('revenue_plan'), '2027-01-12', 1500), [])
        short = rb.morning_lines(rb.LISTED, self.store.meta('revenue_plan'), '2027-01-11', 300)
        self.assertIn('全部見收盤報告', short[1])

    def test_an_open_under_the_cap_buys_at_the_open_with_the_stop_15_percent_under(self):
        _, result = self.opened([104.0, 108.0, 101.0, 107.0, 1000])
        bought = result['steps'][-1]['bought']
        self.assertTrue(all(b['price'] == 104.0 and b['stop'] == 88.4 for b in bought))
        self.assertIn('104／88.4', rb.text(result, rb.LISTED))

    def test_a_gap_past_the_cap_that_never_comes_back_is_not_bought(self):
        _, result = self.opened([108.0, 110.0, 107.0, 109.0, 1000])
        step = result['steps'][-1]
        self.assertEqual(step['bought'], [])
        self.assertEqual(len(step['refused']), rb.TOP)
        self.assertEqual(rb.load_book(self.store, rb.LISTED).positions, {})
        self.assertIn('開盤漲太多沒買', rb.text(result, rb.LISTED))

    def test_the_stop_sells_and_the_name_waits_for_the_next_rebalance(self):
        symbols, _ = self.opened([100.0, 101.0, 99.0, 100.0, 1000])
        # Stop 85.0. Touched on the 12th: sold at the stop. Opened through it on the 13th: sold at the open.
        held = sorted(rb.load_book(self.store, rb.LISTED).positions)
        first, second = held[0], held[1]
        with self.store.transaction():
            bars = {s: [100.0, 101.0, 99.0, 100.0, 1000] for s in symbols}
            bars[first] = [95.0, 96.0, 84.0, 86.0, 1000]
            self.store.db.execute('INSERT INTO market_days VALUES(?,?,?)', ('2027-01-12', 'prices', json.dumps(bars)))
            bars = dict(bars, **{first: [86.0, 87.0, 85.5, 86.0, 1000], second: [80.0, 82.0, 79.0, 81.0, 1000]})
            self.store.db.execute('INSERT INTO market_days VALUES(?,?,?)', ('2027-01-13', 'prices', json.dumps(bars)))
        result = rb.run(self.store, datetime(2027, 1, 13, 18, 0, tzinfo=TW), rb.LISTED)
        stopped = {x['symbol']: x['price'] for step in result['steps'] for x in step['stopped']}
        self.assertEqual(stopped, {first: 85.0, second: 80.0})
        book = rb.load_book(self.store, rb.LISTED)
        self.assertNotIn(first, book.positions)
        self.assertEqual(len(book.positions), rb.TOP - 2)
        self.assertEqual({c['exit_reason'] for c in book.closed}, {'stop'})
        self.assertIn('停損賣出', rb.text(result, rb.LISTED))

    def test_a_low_under_the_stop_on_the_buying_day_sells_it_that_day(self):
        _, result = self.opened([100.0, 101.0, 84.0, 90.0, 1000])
        step = result['steps'][-1]
        self.assertEqual(len(step['bought']), rb.TOP)
        self.assertEqual(len(step['stopped']), rb.TOP)
        self.assertEqual(rb.load_book(self.store, rb.LISTED).positions, {})

    def test_a_split_while_held_is_not_a_fall_through_the_stop(self):
        symbols, _ = self.opened([100.0, 101.0, 99.0, 100.0, 1000])
        target = sorted(rb.load_book(self.store, rb.LISTED).positions)[0]
        before = rb.load_book(self.store, rb.LISTED).positions[target]
        with self.store.transaction():
            bars = {s: [100.0, 101.0, 99.0, 100.0, 1000] for s in symbols}
            bars[target] = [25.0, 25.5, 24.5, 25.0, 4000]     # 1:4
            self.store.db.execute('INSERT INTO market_days VALUES(?,?,?)', ('2027-01-12', 'prices', json.dumps(bars)))
        result = rb.run(self.store, datetime(2027, 1, 12, 18, 0, tzinfo=TW), rb.LISTED)
        self.assertEqual(result['steps'][-1]['stopped'], [])
        after = rb.load_book(self.store, rb.LISTED).positions[target]
        self.assertEqual(after['shares'], before['shares'] * 4)
        self.assertAlmostEqual(after['stop'], before['stop'] / 4)
        self.assertAlmostEqual(after['entry'], before['entry'] / 4)


class OverTheCounter(Fixture):
    """The second account: the same rules on the other market's tables, prices and universe, and its own book."""
    def setUp(self):
        super().setUp()
        self.listed, days = Account.setup_month(self)
        self.symbols = [str(6000 + i) for i in range(45)]
        self.otc(days, self.symbols, 50.0)
        self.store.set_meta('otc_revenue_months', {'months': months_for(
            self.symbols, {s: 0.01 * i for i, s in enumerate(self.symbols)}), 'fetched': {}})

    def otc(self, days, symbols, price):
        with self.store.transaction():
            for d in days:
                self.store.db.execute('INSERT OR REPLACE INTO market_days VALUES(?,?,?)', (
                    d, 'otc', json.dumps({s: [price, price, price, price, 1000] for s in symbols})))

    def test_each_account_buys_its_own_market_with_its_own_cash(self):
        for a in rb.ACCOUNTS:
            self.assertEqual(rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW), a)['status'], 'planned')
            rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), a)
        self.prices(['2027-01-11'], self.listed)
        self.otc(['2027-01-11'], self.symbols, 50.0)
        for a, held in zip(rb.ACCOUNTS, (self.listed, self.symbols)):
            result = rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), a)
            book = rb.load_book(self.store, a)
            self.assertEqual(len(book.positions), rb.TOP)
            self.assertLessEqual(set(book.positions), set(held))
            self.assertEqual({p['plan']['version'] for p in book.positions.values()}, {a.version})
            # Each market its own stop: 100 -> 85, 50 -> 30.
            self.assertEqual({p['stop'] for p in book.positions.values()}, {85.0 if a is rb.LISTED else 30.0})
            self.assertTrue(rb.text(result, a).startswith(a.name))
        lines = [x for a in rb.ACCOUNTS for x in rb.morning_lines(a, self.store.meta(a.meta('plan')), '2027-01-11', 1500)]
        self.assertEqual([x[:6] for x in lines[::2]], ['上市營收帳戶', '上櫃營收帳戶'])
        self.assertEqual([x[-4:] for x in lines[::2]], ['−15%', '−40%'])

    def test_a_missing_report_is_a_failure_and_a_day_neither_market_traded_is_not(self):
        self.assertEqual(rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW), rb.OTC)['status'], 'ok')
        self.assertEqual(rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.OTC)['status'], 'no_bars')
        self.prices(['2027-01-11'], self.listed)
        with self.assertRaises(RuntimeError):
            rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.OTC)
        self.otc(['2027-01-11'], self.symbols, 50.0)
        self.assertEqual(rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), rb.OTC)['status'], 'ok')

    def test_the_tables_come_from_the_accounts_own_market(self):
        asked = []

        class Http:
            def get(self, url, timeout, headers):
                asked.append(url)
                r = type('R', (), {})()
                r.content = table([(str(5000 + i), 10, 9) for i in range(600)])
                r.raise_for_status = lambda: None
                return r

        self.store.set_meta('otc_revenue_months', None)
        rb.sync(self.store, datetime(2027, 1, 11, 6, 30, tzinfo=TW), rb.OTC, Http(), pause=0)
        self.assertTrue(asked and all('/otc/' in u for u in asked))

    def test_one_account_failing_is_said_and_does_not_stop_the_other(self):
        out = self.folder / 'revenue-latest.json'
        with self.store.transaction():
            self.store.db.execute("DELETE FROM market_days WHERE kind='prices' AND day='2027-01-08'")
        now = datetime(2027, 1, 8, 18, 0, tzinfo=TW)
        with mock.patch.object(rb, 'datetime', mock.Mock(wraps=datetime, now=lambda tz: now)), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            rb.main(['run', '--db', str(self.folder / 'r.db'), '--out', str(out)])
        self.assertEqual(list(json.loads(out.read_text())['accounts']), ['otc_revenue'])
        self.prices(['2027-01-08'], self.listed)
        with mock.patch.object(rb, 'datetime', mock.Mock(wraps=datetime, now=lambda tz: now)), \
                contextlib.redirect_stdout(io.StringIO()):
            rb.main(['run', '--db', str(self.folder / 'r.db'), '--out', str(out)])
        # The second run finds the over-the-counter account done, and keeps what it had said.
        self.assertEqual(len(close_review.revenue_texts('2027-01-08', self.folder)), 2)


class CloseMessage(Fixture):
    def written(self, *texts, day='2027-01-11'):
        (self.folder / 'paper-latest.json').write_text(json.dumps({'day': '2027-01-11', 'status': 'ok', 'text': '帳' * 1200}))
        (self.folder / 'revenue-latest.json').write_text(json.dumps(
            {'day': day, 'accounts': {str(k): {'text': x} for k, x in enumerate(texts)}}))
        return close_review.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW), folder=self.folder)['messages']

    def test_the_close_message_carries_the_revenue_accounts_for_that_day_only(self):
        self.assertIn('上市測試\n上櫃測試', self.written('上市測試', '上櫃測試')[0])
        self.assertNotIn('上市測試', self.written('上市測試', day='2027-01-08')[0])

    def test_what_does_not_fit_one_message_goes_on_in_the_next(self):
        self.assertEqual(len(self.written('營' * 100, '櫃' * 100)), 1)
        for texts, n in ((('營' * 1000, '櫃' * 100), 2), (('營' * 1000, '櫃' * 1000), 3)):
            got = self.written(*texts)
            self.assertEqual(len(got), n)
            self.assertTrue(all(len(m) <= close_review.LIMIT for m in got))


if __name__ == '__main__':
    unittest.main()
