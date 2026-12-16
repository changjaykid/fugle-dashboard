import json
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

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

        rb.sync(self.store, datetime(2027, 1, 9, 6, 30, tzinfo=TW), Http(), pause=0)
        self.assertNotIn('2026-12', self.store.meta('monthly_revenue')['months'])
        first = len(asked)
        rb.sync(self.store, datetime(2027, 1, 11, 6, 30, tzinfo=TW), Http(), pause=0)
        self.assertIn('2026-12', self.store.meta('monthly_revenue')['months'])
        # Only December is new; November was fetched in January, after its own deadline.
        self.assertEqual(len(asked) - first, 1)
        self.assertTrue(asked[-1].endswith('t21sc03_115_12_0.html'))


class Account(Fixture):
    def setup_month(self, n=45):
        symbols = [str(2000 + i) for i in range(n)]
        days = [f'2026-12-{d:02d}' for d in (14, 15, 16, 17, 18, 21, 22, 23, 24, 25, 28, 29, 30, 31)] + \
               ['2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07', '2027-01-08']
        self.prices(days, symbols)
        self.store.set_meta('monthly_revenue', {'months': months_for(
            symbols, {s: 0.01 * i for i, s in enumerate(symbols)}), 'fetched': {}})
        self.store.upsert_instruments([{'symbol': s, 'name': f'名{s}', 'kind': 'stock'} for s in symbols])
        return symbols, days

    def test_plans_the_highest_surprises_before_the_open_and_buys_them_at_that_open(self):
        symbols, _ = self.setup_month()
        out = rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW))
        self.assertEqual(out['status'], 'planned')
        picks = [p['symbol'] for p in out['picks']]
        self.assertEqual(len(picks), rb.TOP)
        self.assertEqual(picks[0], symbols[-1])
        self.assertNotIn(symbols[0], picks)
        # The first evening opens the account; the rebalance evening trades at the open.
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW))
        with self.store.transaction():
            self.store.db.execute('INSERT INTO market_days VALUES(?,?,?)', ('2027-01-11', 'prices', json.dumps(
                {s: [110.0, 120.0, 100.0, 115.0, 1000] for s in symbols})))
        result = rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW))
        step = result['steps'][-1]
        self.assertEqual(len(step['bought']), rb.TOP)
        self.assertTrue(all(b['price'] == 110.0 for b in step['bought']))
        book = rb.load_book(self.store)
        self.assertLessEqual(sum(p['shares'] * p['entry'] for p in book.positions.values()), rb.STARTING_CASH)
        self.assertIn('換股', rb.text(result))
        # A second run the same evening trades nothing.
        self.assertEqual(rb.run(self.store, datetime(2027, 1, 11, 18, 5, tzinfo=TW))['status'], 'already_done')

    def test_a_list_written_after_the_open_is_not_traded(self):
        symbols, _ = self.setup_month()
        self.assertEqual(rb.plan(self.store, datetime(2027, 1, 11, 9, 5, tzinfo=TW))['status'], 'too_late')
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW))
        self.prices(['2027-01-11'], symbols)
        result = rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW))
        self.assertTrue(result['steps'][-1].get('late_plan'))
        self.assertEqual(rb.load_book(self.store).positions, {})
        self.assertIn('不換股', rb.text(result))

    def test_names_that_fall_out_are_sold_at_the_open(self):
        symbols, _ = self.setup_month()
        rb.plan(self.store, datetime(2027, 1, 11, 6, 31, tzinfo=TW))
        rb.run(self.store, datetime(2027, 1, 8, 18, 0, tzinfo=TW))
        self.prices(['2027-01-11'], symbols)
        rb.run(self.store, datetime(2027, 1, 11, 18, 0, tzinfo=TW))
        plan = self.store.meta('revenue_plan')
        dropped = plan['picks'][0]['symbol']
        plan['picks'] = [p for p in plan['picks'] if p['symbol'] != dropped] + [{'symbol': symbols[0], 'sur': 0}]
        plan['day'], plan['planned_at'] = '2027-02-11', '2027-02-11T06:31:00+08:00'
        self.store.set_meta('revenue_plan', plan)
        self.prices(['2027-02-11'], symbols, price=90.0)
        result = rb.run(self.store, datetime(2027, 2, 11, 18, 0, tzinfo=TW))
        step = result['steps'][-1]
        self.assertEqual([s['symbol'] for s in step['sold']], [dropped])
        self.assertEqual([b['symbol'] for b in step['bought']], [symbols[0]])


class CloseMessage(unittest.TestCase):
    def test_the_close_message_carries_the_revenue_account_line_for_that_day_only(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / 'revenue-latest.json').write_text(json.dumps({'day': '2027-01-11', 'status': 'ok',
                                                                 'text': '營收驚喜帳戶：測試'}))
        self.assertEqual(close_review.revenue_text('2027-01-11', folder), '營收驚喜帳戶：測試')
        self.assertIsNone(close_review.revenue_text('2027-01-12', folder))
        self.assertIn('營收驚喜帳戶', close_review.text('2027-01-11', 'A', '營收驚喜帳戶：測試'))


if __name__ == '__main__':
    unittest.main()
