import contextlib
import io
import json
import unittest
from datetime import date, datetime
from unittest import mock

from stock_radar import close_review, revenue_book as rb
from tests.fixture import LISTED, OTC, SCHEDULE, Fixture, at, months_for, sessions

ROW = '<tr><td>{s}</td><td>X</td><td>{a:,}</td><td>1</td><td>{b:,}</td><td>0</td><td>0</td></tr>'


def table(rows):
    return ('<table>' + ''.join(ROW.format(s=s, a=a, b=b) for s, a, b in rows) + '</table>').encode('big5')


def fetcher(asked):
    class Http:
        def get(self, url, timeout, headers):
            asked.append(url)
            r = type('R', (), {})()
            r.content = table([(str(1000 + i), 10, 9) for i in range(600)])
            r.raise_for_status = lambda: None
            return r
    return Http()


class ParseAndSurprise(unittest.TestCase):
    def test_parses_codes_and_skips_rows_that_are_not_companies(self):
        body = table([('2330', 300, 200), ('1101', 50, 60)]) + '<tr><td>合計</td><td>9</td></tr>'.encode('big5')
        self.assertEqual(rb.parse(body), {'2330': [300.0, 200.0], '1101': [50.0, 60.0]})

    def test_surprise_is_against_the_companys_own_year(self):
        months = months_for({'A': 0.40, 'B': 0.06})
        a, b = rb.surprise(months, 2026, 12, 'A'), rb.surprise(months, 2026, 12, 'B')
        self.assertGreater(a, b)
        self.assertGreater(b, 0)

    def test_no_surprise_without_twelve_clean_months(self):
        months = months_for({'A': 0.4})
        months.pop('2026-05')
        self.assertIsNone(rb.surprise(months, 2026, 12, 'A'))

    def test_prices_fall_on_the_exchanges_grid(self):
        self.assertEqual([rb.tick(x) for x in (9.999, 23.47, 99.99, 106.0, 777.7, 1234.0)], [9.99, 23.45, 99.9, 106.0, 777, 1230])


class Calendar(unittest.TestCase):
    def test_first_trading_day_after_the_tenth(self):
        self.assertTrue(rb.rebalance_day(date(2027, 1, 11), SCHEDULE))
        self.assertFalse(rb.rebalance_day(date(2027, 1, 12), SCHEDULE))
        self.assertFalse(rb.rebalance_day(date(2027, 1, 8), SCHEDULE))
        self.assertTrue(rb.rebalance_day(date(2027, 1, 12), {'closed_dates': {'2027-01-11': 'x'}, 'roc_years': [116]}))


class Ranking(unittest.TestCase):
    """The place by revenue surprise plus the place by closeness to the 52-week high."""
    def ranked(self, growth, close, days=250, high=None):
        prices = [(d, {s: [100.0] * 4 + [1000] for s in growth}) for d in sessions('2027-01-08', days)]
        if high:
            for s, (n, value) in high.items():
                prices[n][1][s] = [value] * 4 + [1000]
        prices[-1] = (prices[-1][0], {s: [c] * 4 + [1000] for s, c in close.items()})
        return rb.ranking(prices, months_for(growth), 2026, 12, 500)

    def test_a_company_needs_both(self):
        # A: the best revenue at the worst price. B: second in both. C: the best price, the worst revenue.
        got = self.ranked({'2001': .5, '2002': .4, '2003': .1, '2004': .3}, {'2001': 60., '2002': 95., '2003': 100., '2004': 70.})
        # Equal sums go to the more traded.
        self.assertEqual([r['symbol'] for r in got], ['2002', '2003', '2001', '2004'])
        self.assertEqual([(r['sur_place'], r['high_place']) for r in got], [(2, 2), (4, 1), (1, 4), (3, 3)])

    def test_the_high_is_the_years_and_not_older(self):
        got = {r['symbol']: r['high'] for r in self.ranked({'2001': .2, '2002': .2}, {'2001': 100., '2002': 100.},
                                                          high={'2001': (4, 130.), '2002': (6, 125.)})}
        self.assertEqual(got, {'2001': 1.0, '2002': 0.8})

    def test_a_split_is_not_a_fall_from_the_high(self):
        growth = {'2001': .2, '2002': .1}
        prices = [(d, {'2001': [400.0 if n < 100 else 100.0] * 4 + [1000], '2002': [100.0] * 4 + [1000]})
                  for n, d in enumerate(sessions('2027-01-08', 250))]
        self.assertEqual([r['high'] for r in rb.ranking(prices, months_for(growth), 2026, 12, 500)], [1.0, 1.0])

    def test_a_name_held_stays_until_it_leaves_the_accounts_first_so_many(self):
        ranked = [{'symbol': str(n)} for n in range(1, 101)]
        got = [r['symbol'] for r in rb.choose(ranked, {'79', '80', '81', '5'}, 80)]
        self.assertEqual(len(got), rb.TOP)
        self.assertEqual(got[:3], ['5', '79', '80'])
        self.assertNotIn('81', got)
        self.assertEqual(got[3:7], ['1', '2', '3', '4'])


class Sync(Fixture):
    def test_last_month_waits_for_the_deadline_and_history_is_not_refetched(self):
        asked = []
        rb.sync(self.store, at('2027-01-09', 6, 30), rb.LISTED, fetcher(asked), pause=0)
        self.assertNotIn('2026-12', self.store.meta('revenue_months')['months'])
        first = len(asked)
        rb.sync(self.store, at('2027-01-11', 6, 30), rb.LISTED, fetcher(asked), pause=0)
        self.assertIn('2026-12', self.store.meta('revenue_months')['months'])
        # Only December is new; November was fetched in January, after its own deadline.
        self.assertEqual(len(asked) - first, 1)
        self.assertTrue(asked[-1].endswith('t21sc03_115_12_0.html'))

    def test_the_tables_come_from_the_accounts_own_market(self):
        asked = []
        rb.sync(self.store, at('2027-01-11', 6, 30), rb.OTC, fetcher(asked), pause=0)
        self.assertTrue(asked and all('/otc/' in u for u in asked))


class Account(Fixture):
    def test_the_first_list_is_bought_at_that_open(self):
        self.ready()
        out = rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)
        self.assertEqual(out['status'], 'planned')
        self.assertEqual([p['symbol'] for p in out['picks']], LISTED[:-rb.TOP - 1:-1])
        self.assertTrue(all((p['close'], p['cap'], p['held']) == (100.0, 106.0, False) for p in out['picks']))
        ranked = self.store.meta('revenue_ranking')
        self.assertEqual((out['budget'], out['sells'], len(ranked['rows']), ranked['closed']), (2500, [], 160, '2027-01-08'))
        first = ranked['rows'][0]
        self.assertEqual((out['picks'][0]['growth'], out['picks'][0]['high'], first['symbol'], first['sur_place'], first['high_place']), (1.59, 1.0, '2099', 1, 1))
        # Opened at 110, over the cap of 106; the low of 100 traded through it.
        self.bars('2027-01-11', {s: [110.0, 120.0, 100.0, 115.0, 1000] for s in LISTED})
        result = rb.run(self.store, at('2027-01-11', 18), rb.LISTED)
        step = result['steps'][-1]
        self.assertEqual(len(step['bought']), rb.TOP)
        self.assertTrue(all((b['price'], b['stop']) == (106.0, 63.6) for b in step['bought']))
        book = rb.load_book(self.store, rb.LISTED)
        self.assertLessEqual(sum(p['shares'] * p['entry'] for p in book.positions.values()), rb.STARTING_CASH)
        self.assertEqual({p['plan']['version'] for p in book.positions.values()}, {rb.LISTED.version})
        self.assertIn('換股', rb.text(result, rb.LISTED))
        # A second run the same evening trades nothing.
        self.assertEqual(rb.run(self.store, at('2027-01-11', 18, 5), rb.LISTED)['status'], 'already_done')

    def test_a_list_written_after_the_open_is_not_traded(self):
        self.ready()
        self.assertEqual(rb.plan(self.store, at('2027-01-11', 9, 5), rb.LISTED), {'status': 'ranked', 'day': '2027-01-12'})
        self.flat('2027-01-11')
        result = rb.run(self.store, at('2027-01-11', 18), rb.LISTED)
        self.assertTrue(result['steps'][-1].get('late_plan'))
        self.assertEqual(rb.load_book(self.store, rb.LISTED).positions, {})
        self.assertIn('沒有換股', rb.text(result, rb.LISTED))

    def test_a_short_history_is_not_ranked(self):
        self.ready()
        with self.store.transaction():
            self.store.db.execute("DELETE FROM market_days WHERE day<'2026-06-01'")
        with self.assertRaisesRegex(RuntimeError, 'sessions'):
            rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)

    def test_the_next_month_keeps_what_is_near_the_top_and_sells_the_rest(self):
        self.bought()
        # January's revenue: ten new names lead, thirty held come next; ten held fall to the end, in revenue and in price.
        held, new = LISTED[:-rb.TOP - 1:-1], LISTED[110:120]
        growth = {s: .10 + n * .001 for n, s in enumerate(LISTED)}
        growth.update({s: .95 for s in new})
        growth.update({s: .80 - n * .001 for n, s in enumerate(held[:30])})
        growth.update({s: .06 - n * .001 for n, s in enumerate(held[30:])})
        self.store.set_meta('revenue_months', {'months': months_for(growth, 2027, 1), 'fetched': {}})
        for day, price in (('2027-02-08', 91.0), ('2027-02-09', 83.0), ('2027-02-10', 75.0)):
            self.flat(day, **{'s' + s: [price] * 4 + [1000] for s in held[30:]})
        rb.run(self.store, at('2027-02-10', 18), rb.LISTED)
        plan = rb.plan(self.store, at('2027-02-11', 6, 31), rb.LISTED)
        self.assertEqual([p['symbol'] for p in plan['picks'] if p['held']], held[:30])
        self.assertEqual({p['symbol'] for p in plan['picks'] if not p['held']}, set(new))
        self.assertEqual({p['symbol'] for p in plan['sells']}, set(held[30:]))
        order = rb.orders(self.store, rb.LISTED)
        self.assertEqual([len(order[k]) for k in ('buys', 'sells', 'picks')], [10, 10, 40])
        self.flat('2027-02-11', price=90.0)
        step = rb.run(self.store, at('2027-02-11', 18), rb.LISTED)['steps'][-1]
        self.assertEqual({s['symbol'] for s in step['sold']}, set(held[30:]))
        self.assertEqual({b['symbol'] for b in step['bought']}, set(new))
        self.assertEqual(len(step['kept']), 30)
        self.assertIsNone(rb.orders(self.store, rb.LISTED))      # settled: nothing waits

    def test_each_evening_and_each_month_is_on_the_curve(self):
        self.bought()
        self.flat('2027-01-12', price=110.0)
        rb.run(self.store, at('2027-01-12', 18), rb.LISTED)
        curve = self.store.meta('revenue_curve')
        self.assertEqual([(d, v) for d, _, v in curve], [('2027-01-08', None), ('2027-01-11', rb.LISTED.version), ('2027-01-12', None)])
        self.assertGreater(curve[-1][1], curve[-2][1] * 1.08)
        made = rb.months_made([['a', 100, None], ['b', 101, 'x'], ['c', 110, None], ['d', 112, 'x'], ['e', 99, None], ['f', 98, 'y']], 'x')
        self.assertEqual(made, [10.0, -10.0])                    # from the evening before each rebalance


class WhenItChanges(Fixture):
    """The listed account any trading day, the other once a month, either one as soon as it holds nothing."""
    def setUp(self):
        super().setUp()
        self.ready()
        self.ready(rb.OTC, OTC, 50.0)

    def day(self, day, own=()):
        got = {}
        for a, symbols, price in ((rb.LISTED, LISTED, 100.0), (rb.OTC, OTC, 50.0)):
            got[a.key] = rb.plan(self.store, at(day, 6, 31), a)['status']
            self.flat(day, symbols, price, a.prices, **dict(own))
        steps = {a.key: rb.run(self.store, at(day, 18), a)['steps'][-1] for a in rb.ACCOUNTS}
        return got, steps

    def test_an_empty_account_buys_at_the_next_open_and_only_the_listed_one_looks_again_the_day_after(self):
        got, steps = self.day('2027-01-13')                    # a Wednesday, two days past the monthly change
        self.assertEqual(got, {'revenue': 'planned', 'otc_revenue': 'planned'})
        self.assertEqual([len(s['bought']) for s in steps.values()], [rb.TOP] * 2)
        got, steps = self.day('2027-01-14')
        self.assertEqual(got, {'revenue': 'planned', 'otc_revenue': 'ranked'})
        self.assertEqual([len(s['bought']) + len(s['sold']) + s['late_plan'] for s in steps.values()], [0, 0])

    def test_a_name_stopped_is_replaced_the_next_morning_by_the_listed_account_only(self):
        self.day('2027-01-13')
        for day, price in (('2027-01-14', 85.0), ('2027-01-15', 72.0), ('2027-01-18', 55.0)):
            _, steps = self.day(day, {'s2099': [price] * 4 + [1000]})
        self.assertEqual([x['symbol'] for x in steps['revenue']['stopped']], ['2099'])
        _, steps = self.day('2027-01-19', {'s2099': [55.0] * 4 + [1000]})
        self.assertEqual([len(steps['revenue']['bought']), len(steps['otc_revenue']['bought'])], [1, 0])

    def test_the_next_change_and_the_evenings_order(self):
        self.day('2027-01-13')
        books = {a.key: rb.load_book(self.store, a) for a in rb.ACCOUNTS}
        self.assertEqual([rb.next_change(a, books[a.key], '2027-01-13', SCHEDULE) for a in rb.ACCOUNTS], ['2027-01-14', '2027-02-11'])
        self.assertEqual(rb.plan(self.store, at('2027-01-13', 18, 5), rb.OTC), {'status': 'ranked', 'day': '2027-01-14'})
        seen = self.store.meta('otc_revenue_ranking')
        self.assertEqual((seen['day'], seen['closed'], len(seen['rows'])), ('2027-01-14', '2027-01-13', 100))
        self.assertEqual(self.store.meta('otc_revenue_plan')['day'], '2027-01-13')      # the list traded is not touched


class Prices(Fixture):
    """The entry cap and the stop."""
    def test_an_open_under_the_cap_buys_at_the_open_with_the_stop_40_percent_under(self):
        result = self.bought((104.0, 108.0, 101.0, 107.0, 1000))
        self.assertTrue(all((b['price'], b['stop']) == (104.0, 62.4) for b in result['steps'][-1]['bought']))
        self.assertIn('104／62.4', rb.text(result, rb.LISTED))

    def test_a_gap_past_the_cap_that_never_comes_back_is_not_bought(self):
        result = self.bought((108.0, 110.0, 107.0, 109.0, 1000))
        self.assertEqual((result['steps'][-1]['bought'], len(result['steps'][-1]['refused'])), ([], rb.TOP))
        self.assertIn('開盤漲太多沒買', rb.text(result, rb.LISTED))

    def test_a_share_dearer_than_a_names_part_is_said(self):
        self.ready(price=3000.0)
        rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)
        self.flat('2027-01-11', price=3000.0)
        result = rb.run(self.store, at('2027-01-11', 18), rb.LISTED)
        self.assertEqual(len(result['steps'][-1]['too_dear']), rb.TOP)
        self.assertIn('錢不夠買一股', rb.text(result, rb.LISTED))

    def test_the_stop_sells_at_the_stop_or_at_an_open_under_it(self):
        self.bought()
        first, second = sorted(rb.load_book(self.store, rb.LISTED).positions)[:2]
        # Stop 60. Touched on the 12th: sold at the stop. Opened through it on the 13th: sold at the open.
        self.flat('2027-01-12', **{'s' + first: [75.0, 76.0, 59.0, 61.0, 1000], 's' + second: [70.0, 71.0, 65.0, 66.0, 1000]})
        self.flat('2027-01-13', **{'s' + first: [61.0, 62.0, 60.5, 61.0, 1000], 's' + second: [55.0, 58.0, 54.0, 57.0, 1000]})
        result = rb.run(self.store, at('2027-01-13', 18), rb.LISTED)
        self.assertEqual({x['symbol']: x['price'] for step in result['steps'] for x in step['stopped']}, {first: 60.0, second: 55.0})
        book = rb.load_book(self.store, rb.LISTED)
        self.assertEqual(len(book.positions), rb.TOP - 2)
        self.assertEqual({c['exit_reason'] for c in book.closed}, {'stop'})
        self.assertIn('停損賣出', rb.text(result, rb.LISTED))

    def test_a_low_under_the_stop_on_the_buying_day_sells_it_that_day(self):
        step = self.bought((100.0, 101.0, 59.0, 70.0, 1000))['steps'][-1]
        self.assertEqual((len(step['bought']), len(step['stopped'])), (rb.TOP, rb.TOP))
        self.assertEqual(rb.load_book(self.store, rb.LISTED).positions, {})

    def test_a_split_while_held_is_not_a_fall_through_the_stop(self):
        self.bought()
        target = sorted(rb.load_book(self.store, rb.LISTED).positions)[0]
        before = rb.load_book(self.store, rb.LISTED).positions[target]
        self.flat('2027-01-12', **{'s' + target: [25.0, 25.5, 24.5, 25.0, 4000]})     # 1:4
        self.assertEqual(rb.run(self.store, at('2027-01-12', 18), rb.LISTED)['steps'][-1]['stopped'], [])
        after = rb.load_book(self.store, rb.LISTED).positions[target]
        self.assertEqual(after['shares'], before['shares'] * 4)
        self.assertEqual((after['stop'], after['entry'], after['peak']), (15.0, 25.0, 25.0))


class TwoAccounts(Fixture):
    def setUp(self):
        super().setUp()
        self.ready()
        self.ready(rb.OTC, OTC, 50.0)

    def test_each_account_buys_its_own_market_with_its_own_cash(self):
        for a, symbols, price in ((rb.LISTED, LISTED, 100.0), (rb.OTC, OTC, 50.0)):
            self.assertEqual(rb.plan(self.store, at('2027-01-11', 6, 31), a)['status'], 'planned')
            self.flat('2027-01-11', symbols, price, a.prices)
        for a, symbols, stop in ((rb.LISTED, LISTED, 60.0), (rb.OTC, OTC, 30.0)):
            result = rb.run(self.store, at('2027-01-11', 18), a)
            book = rb.load_book(self.store, a)
            self.assertEqual(len(book.positions), rb.TOP)
            self.assertLessEqual(set(book.positions), set(symbols))
            self.assertEqual({p['stop'] for p in book.positions.values()}, {stop})
            self.assertTrue(rb.text(result, a).startswith(a.name))

    def test_a_missing_report_is_a_failure_and_a_day_neither_market_traded_is_not(self):
        self.assertEqual(rb.run(self.store, at('2027-01-11', 18), rb.OTC)['status'], 'no_bars')
        self.flat('2027-01-11')
        with self.assertRaises(RuntimeError):
            rb.run(self.store, at('2027-01-11', 18), rb.OTC)
        self.flat('2027-01-11', OTC, 50.0, 'otc')
        self.assertEqual(rb.run(self.store, at('2027-01-11', 18), rb.OTC)['status'], 'ok')

    def test_a_company_that_moves_to_the_other_exchange_is_still_priced_and_stopped(self):
        rb.plan(self.store, at('2027-01-11', 6, 31), rb.OTC)
        for day, close in (('2027-01-11', 50.0), ('2027-01-12', 47.0), ('2027-01-13', 29.0)):
            self.flat(day)
            self.flat(day, OTC, 50.0, 'otc')
            if day > '2027-01-11':                          # 6099 now trades on the listed board
                self.flat(day, OTC[:-1], 50.0, 'otc')
                self.flat(day, LISTED + ['6099'], s6099=[close] * 4 + [1000])
            result = rb.run(self.store, at(day, 18), rb.OTC)
            book = rb.load_book(self.store, rb.OTC)
            if day == '2027-01-12':
                self.assertEqual((book.positions['6099']['mark'], book.positions['6099']['mark_day']), (47.0, day))
        self.assertEqual([x['symbol'] for x in result['steps'][-1]['stopped']], ['6099'])

    def test_one_account_failing_is_said_and_does_not_stop_the_other(self):
        out, now = self.folder / 'revenue-latest.json', at('2027-01-12', 18)
        self.flat('2027-01-12', OTC, 50.0, 'otc')
        def go():
            with mock.patch.object(rb, 'datetime', mock.Mock(wraps=datetime, now=lambda tz: now)), \
                    contextlib.redirect_stdout(io.StringIO()):
                rb.main(['run', '--db', str(self.folder / 'r.db'), '--out', str(out)])
        with self.assertRaises(RuntimeError):
            go()
        self.assertEqual(list(json.loads(out.read_text())['accounts']), ['otc_revenue'])
        said = close_review.account_texts('2027-01-12', self.folder)
        self.assertEqual(said[0], '⚠️ 上市營收帳戶今天還沒結算完成')
        self.flat('2027-01-12')
        go()
        # The second run finds the over-the-counter account done, and keeps what it had said.
        self.assertFalse(any('還沒結算' in x for x in close_review.account_texts('2027-01-12', self.folder)))
        self.assertEqual(len(json.loads(out.read_text())['accounts']), 2)


if __name__ == '__main__':
    unittest.main()
