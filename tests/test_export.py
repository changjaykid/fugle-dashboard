"""The page payload: what the accounts hold, buy and sell, and nothing a reader cannot use."""
import json
import unittest

from stock_radar import cli, export, revenue_book as rb
from tests.fixture import OTC, Fixture, at


class Export(Fixture):
    def build(self, day, hour):
        return export.build(self.store, at(day, hour), crypto_db=self.folder / 'none', forex_db=self.folder / 'none')

    def test_an_empty_database_says_the_data_is_missing(self):
        out = self.build('2027-01-11', 7)
        self.assertEqual(set(out), {'schema_version', 'mode', 'generated_at', 'market_date', 'health', 'agents', 'paper'})
        self.assertIsNone(out['paper'])
        self.assertEqual({h['name']: h['status'] for h in out['health']}, {'上市收盤價': 'blocked', '上櫃收盤價': 'blocked'})

    def test_a_rebalance_morning_shows_the_list_and_the_evening_shows_the_holdings(self):
        self.ready(); self.ready(rb.OTC, OTC, 50.0)
        self.store.set_fact('2099', 'risk', {'cleared': True, 'events': ['處置中']})
        self.store.set_fact('6099', 'risk', {'cleared': False, 'events': ['上櫃沒有停牌／處置資料']})
        self.store.set_fact('2099', 'profile', {'business': '積體電路'})
        self.bars('2027-01-08', {'2099': [28.2, 7.9, 3.2]}, 'ratios')
        before = self.build('2027-01-08', 19)['paper']
        self.assertEqual([(a['rebalance'], a['performance']['net_equity']) for a in before['accounts']], [('2027-01-11', 100000.0)] * 2)
        self.assertEqual((before['orders'], before['positions']), ([], []))
        for a in rb.ACCOUNTS:
            rb.plan(self.store, at('2027-01-11', 6, 31), a)
        morning = self.build('2027-01-11', 7)['paper']
        self.assertEqual(len(morning['orders']), 80)
        first = next(o for o in morning['orders'] if o['symbol'] == '2099')
        self.assertEqual({k: first[k] for k in ('account', 'limit', 'placed', 'business', 'pe', 'dividend_yield', 'events', 'industry', 'growth')},
                         {'account': 'revenue', 'limit': 106.0, 'placed': '2027-01-11', 'business': '積體電路', 'pe': 28.2,
                          'dividend_yield': 3.2, 'events': ['處置中'], 'industry': '半導體業', 'growth': 0.99})
        self.assertEqual(next(o for o in morning['orders'] if o['symbol'] == '6099')['events'], [])
        self.flat('2027-01-11'); self.flat('2027-01-11', OTC, 50.0, 'otc')
        for a in rb.ACCOUNTS:
            rb.run(self.store, at('2027-01-11', 18), a)
        evening = self.build('2027-01-11', 19)
        paper = evening['paper']
        self.assertEqual((len(paper['positions']), paper['orders'], paper['sells']), (80, [], []))
        held = next(p for p in paper['positions'] if p['symbol'] == '6099')
        self.assertEqual((held['account'], held['stop'], held['mark'], held['mark_day'], held['entry_day']),
                         ('otc_revenue', 30.0, 50.0, '2027-01-11', '2027-01-11'))
        self.assertLess(held['return_pct'], 0)
        self.assertEqual({a['rebalance'] for a in paper['accounts']}, {'2027-02-11'})
        json.dumps(evening, allow_nan=False)

    def test_the_command_writes_it(self):
        self.ready()
        out = self.folder / 'radar.json'
        cli.main(['--db', str(self.folder / 'r.db'), 'export', '--out', str(out), '--mode', 'simulation',
                  '--crypto-db', str(self.folder / 'none'), '--forex-db', str(self.folder / 'none')])
        self.assertEqual(json.loads(out.read_text())['paper']['accounts'][0]['key'], 'revenue')


if __name__ == '__main__':
    unittest.main()
