"""Every message the accounts send, from the store as the jobs leave it."""
import contextlib
import io
import json
import unittest
from unittest import mock

from stock_radar import close_review, intraday, lessons, profile, research_brief, revenue_book as rb, weekend
from stock_radar.discord import MESSAGE_CHAR_LIMIT
from tests.fixture import LISTED, OTC, Fixture, at


class Morning(Fixture):
    def test_a_rebalance_morning_says_what_to_buy_up_to_what_price(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        for a in rb.ACCOUNTS:
            rb.plan(self.store, at('2027-01-11', 6, 31), a)
        text = research_brief.morning(self.store, at('2027-01-11', 8, 55))
        self.assertTrue(text.startswith('【股票 模擬】01-11\n上市營收帳戶今天換股：買進 40 檔、賣出 0 檔、續抱 0 檔\n買進（每檔約 2,500 元'))
        self.assertIn('名2099 106', text); self.assertIn('名6099 53', text)
        self.assertIn('−40%', text)
        self.assertLessEqual(len(text), MESSAGE_CHAR_LIMIT)

    def test_long_names_are_cut_and_still_leave_room_for_the_other_account(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        self.store.upsert_instruments([{'symbol': s, 'name': '很長很長很長的公司名稱真的很長很長' + s, 'kind': 'stock', 'market': 'TSE'} for s in LISTED + OTC])
        for a in rb.ACCOUNTS:
            rb.plan(self.store, at('2027-01-11', 6, 31), a)
        text = research_brief.morning(self.store, at('2027-01-11', 8, 55))
        self.assertLessEqual(len(text), MESSAGE_CHAR_LIMIT)
        self.assertEqual(text.count('…共 40 檔，見網站'), 2)

    def test_a_trial_price_over_the_limit_is_a_warning_and_yesterdays_is_not(self):
        self.ready(); rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)
        quote = {'symbol': '2099', 'is_trial': True, 'trial_price': 107.0}
        self.store.observe({**quote, 'as_of': at('2027-01-08', 8, 50).isoformat()})
        self.assertNotIn('試撮', research_brief.morning(self.store, at('2027-01-11', 8, 55)))
        self.store.observe({**quote, 'as_of': at('2027-01-11', 8, 50).isoformat()})
        self.assertIn('試撮高於上限，先不買：名2099', research_brief.morning(self.store, at('2027-01-11', 8, 55)))

    def test_a_missing_list_is_said_and_a_morning_without_changes_is_quiet(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        self.assertEqual(research_brief.morning(self.store, at('2027-01-11', 8, 55)).count('買賣名單沒有產生'), 2)
        self.settle_both()
        # The day after, only the listed account may change; its list is missing, then there and empty.
        self.assertEqual(research_brief.morning(self.store, at('2027-01-12', 8, 55)), '【股票 模擬】01-12\n⚠️ 上市營收帳戶今天的買賣名單沒有產生，請勿自行下單')
        self.assertEqual(rb.plan(self.store, at('2027-01-12', 6, 31), rb.LISTED)['status'], 'planned')
        self.assertIsNone(research_brief.morning(self.store, at('2027-01-12', 8, 55)))

    def settle_both(self):
        for a, symbols, price in ((rb.LISTED, LISTED, 100.0), (rb.OTC, OTC, 50.0)):
            rb.plan(self.store, at('2027-01-11', 6, 31), a)
            self.flat('2027-01-11', symbols, price, a.prices)
        for a in rb.ACCOUNTS:
            rb.run(self.store, at('2027-01-11', 18), a)

    def test_a_holding_about_to_open_through_its_stop_is_said(self):
        self.bought()
        self.store.observe({'symbol': '2099', 'is_trial': True, 'trial_price': 58.0, 'as_of': at('2027-01-12', 8, 50).isoformat()})
        self.assertIn('名2099 2099 試撮 58 已跌破停損 60', research_brief.morning(self.store, at('2027-01-12', 8, 55)))


class Session(Fixture):
    def prices(self, **own):
        return lambda: {s: {'symbol': s, 'price': own.get('s' + s, 100.0)} for s in LISTED}

    def round(self, hour, send, **own):
        with mock.patch('stock_radar.cli._bot_token'), mock.patch('stock_radar.cli._send_with_outbox', send):
            return intraday.run(self.store, at('2027-01-12', hour), True, self.prices(**own))['status']

    def test_a_stop_breaking_is_said_once_a_day_and_another_one_still_is(self):
        self.bought()
        send = mock.Mock(return_value={'status': 'sent'})
        self.assertEqual(self.round(10, send), 'quiet')
        self.assertEqual(self.round(10, send, s2099=59.5), 'sent')
        self.assertIn('名2099 2099 跌破停損（現價 59.5，停損 60）', send.call_args.args[2])
        self.assertEqual(self.round(11, send, s2099=59.0), 'quiet')
        self.assertEqual(self.round(12, send, s2099=59.0, s2098=59.0), 'sent')
        self.assertNotIn('2099', send.call_args.args[2])

    def test_a_stop_whose_message_failed_is_said_the_next_round(self):
        self.bought()
        with self.assertRaises(OSError):
            self.round(10, mock.Mock(side_effect=OSError('no network')), s2099=59.5)
        self.assertEqual(self.round(11, mock.Mock(return_value={'status': 'sent'}), s2099=59.5), 'sent')

    def test_nothing_held_and_a_closed_day_ask_for_nothing(self):
        self.ready()
        self.assertEqual(intraday.run(self.store, at('2027-01-12', 10))['status'], 'nothing_held')
        self.assertEqual(intraday.run(self.store, at('2027-01-16', 10))['status'], 'closed')

    def test_quotes_are_for_the_buys_on_a_rebalance_morning_and_the_holdings_after(self):
        self.ready(); rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)
        self.assertEqual(len(intraday.quoted(self.store)), rb.TOP)
        self.flat('2027-01-11'); rb.run(self.store, at('2027-01-11', 18), rb.LISTED)
        self.assertEqual(set(intraday.quoted(self.store)), set(rb.load_book(self.store, rb.LISTED).positions))


class Close(Fixture):
    def written(self, *texts, day='2027-01-11'):
        (self.folder / 'revenue-latest.json').write_text(json.dumps(
            {'day': day, 'accounts': {a.key: {'text': x} for a, x in zip(rb.ACCOUNTS, texts)}}))
        return close_review.run(self.store, at('2027-01-11', 18), folder=self.folder)['messages']

    def test_the_message_is_each_accounts_day(self):
        self.assertEqual(self.written('上市', '上櫃'), ['【股票 模擬】01-11\n上市\n上櫃'])

    def test_an_account_not_settled_for_the_day_is_said_not_invented(self):
        self.assertEqual(self.written('上市', '上櫃', day='2027-01-08')[0].count('還沒結算完成'), 2)

    def test_what_does_not_fit_one_message_goes_on_in_the_next(self):
        got = self.written('營' * 1500, '櫃' * 1500)
        self.assertEqual(len(got), 2)
        self.assertTrue(all(len(m) <= MESSAGE_CHAR_LIMIT for m in got))


class Weekend(Fixture):
    def test_before_the_first_rebalance_it_says_when_buying_starts(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        self.assertEqual(weekend.weekly(self.store, at('2027-01-09', 10)).split('\n'),
                         ['【股票 模擬 週報】01-04～01-09', '上市營收帳戶 100,000 元（累計 +0.0%），持股 0 檔',
                          '上櫃營收帳戶 100,000 元（累計 +0.0%），持股 0 檔', '01-11 開盤開始買進'])

    def test_the_week_is_its_trades_its_best_and_worst_and_what_it_missed(self):
        self.bought()
        # Up or down by no more than a day's limit allows: a larger step is a split, not a loss.
        for day, low, good, best in (('2027-01-12', 85.0, 110.0, 110.0), ('2027-01-13', 72.0, 120.0, 130.0), ('2027-01-15', 55.0, 130.0, 160.0)):
            self.flat(day, s2099=[low] * 4 + [1000], s2098=[good] * 4 + [1000], s2001=[best] * 4 + [1000])
        rb.run(self.store, at('2027-01-15', 18), rb.LISTED)
        text = weekend.weekly(self.store, at('2027-01-16', 10))
        self.assertRegex(text, r'上市營收帳戶 [\d,]+ 元（這週 (-\d\.\d%)，累計 \1），持股 39 檔')
        self.assertIn('・停損賣出 名2099 2099 55', text)
        self.assertIn('・換股：賣出 0 檔（合計 +0 元）、買進 40 檔', text)
        self.assertIn('持股最好：名2098 +30.0%', text)
        self.assertIn('・名2001 2001 漲 60%：沒買，營收排第 99、股價強度排第', text)
        self.assertIn('・名2098 2098 漲 30%：有持有', text)
        self.assertIn('賣出的股票最多曾賺 0 元，實拿 -', text)
        self.assertIn('上櫃營收帳戶還沒開始', text)

    def test_the_outlook_speaks_only_before_a_rebalance_or_near_a_stop(self):
        self.bought()
        self.assertIsNone(weekend.outlook(self.store, at('2027-01-17', 20)))
        self.assertIn('02-11 上櫃營收帳戶換股', weekend.outlook(self.store, at('2027-02-07', 20)))
        self.flat('2027-01-18', s2099=[64.0] * 4 + [1000])
        rb.run(self.store, at('2027-01-18', 18), rb.LISTED)
        self.assertEqual(weekend.outlook(self.store, at('2027-01-24', 20)), '【股票 模擬】下週\n・名2099 2099 接近停損：現價 64，停損 60')


class Lessons(Fixture):
    def curve(self, month):
        worth, out = 100.0, [['a', 100.0, None]]
        for n in range(20):
            out += [[f'm{n:06}', worth, rb.LISTED.version], [f'm{n:06}e', worth * (1 + month / 100), None]]
            worth *= 1 + month / 100
        self.store.set_meta('revenue_curve', out)
        return lessons.alarm(self.store, rb.LISTED)

    def test_every_account_has_its_line(self):
        self.assertEqual(set(json.loads(lessons.FLOORS.read_text())['rules']), {a.version for a in rb.ACCOUNTS},
                         'run tools/diagnosis_floors.py stock in kidaiagent')

    def test_only_a_run_history_could_not_give_is_an_alarm(self):
        self.assertEqual(self.curve(0.5), [])
        self.assertIn('⚠️ 上市營收帳戶的選股可能失效：19 個月平均每月 -5.0%', self.curve(-5.0)[0])

    def test_a_failure_costs_its_lines_and_not_the_report(self):
        self.bought()
        self.store.set_meta('revenue_ranking', {'rows': 5})
        self.assertIn('沒有算出來', weekend.weekly(self.store, at('2027-01-16', 10)))


PAGE = ('<table><tr><th class="dColor">主要經營業務</th>\n<td class="lColor" colspan="3">'
        '研究開發生產、製造、銷售各種積體電路&nbsp;</td></tr><tr><th>公司成立日期</th><td>76/10/21</td></tr></table>')


class Profile(Fixture):
    def test_the_business_line_is_read_from_the_filing(self):
        self.assertEqual(profile.parse(PAGE), '研究開發生產、製造、銷售各種積體電路')
        self.assertIsNone(profile.parse('<html>nothing here</html>'))

    def test_a_long_list_is_fetched_over_two_runs_and_kept(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        for a in rb.ACCOUNTS:
            rb.plan(self.store, at('2027-01-11', 6, 31), a)
        run = lambda day: profile.refresh(self.store, at(day, 6, 40), fetcher=lambda s: '業務' + s, pause=0)
        self.assertEqual(len(run('2027-01-11')['fetched']), profile.MAX_FETCH)
        self.assertEqual(len(run('2027-01-11')['fetched']), 80 - profile.MAX_FETCH)
        self.assertEqual(run('2027-02-11'), {'status': 'ok', 'fetched': [], 'kept': 80, 'failed': []})
        self.assertEqual(profile.business(self.store, '2099'), '業務2099')

    def test_a_run_that_fetched_nothing_is_an_error(self):
        self.bought()
        with mock.patch.object(profile, 'fetch', side_effect=OSError()), mock.patch.object(profile, 'PAUSE', 0), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            profile.main(['--db', str(self.folder / 'r.db')])

    def test_a_failed_fetch_keeps_what_was_there(self):
        self.bought()
        self.store.set_fact('2099', 'profile', {'business': '舊', 'fetched_at': at('2026-01-05', 6).isoformat()})
        def broken(symbol):
            raise TimeoutError()
        out = profile.refresh(self.store, at('2027-01-12', 6, 30), fetcher=broken, pause=0)
        self.assertIn('2099:TimeoutError', out['failed'])
        self.assertEqual(profile.business(self.store, '2099'), '舊')


if __name__ == '__main__':
    unittest.main()
