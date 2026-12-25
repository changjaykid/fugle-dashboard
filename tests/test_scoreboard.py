import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from stock_radar import paper, revenue_book, scoreboard
from stock_radar.store import Store


class Scoreboard(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def crypto_db(self, trades):
        path = self.dir / 'crypto.sqlite3'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE execution_events (id TEXT PRIMARY KEY, kind TEXT, at_ms INTEGER, payload TEXT)')
        for k, (at_ms, payload) in enumerate(trades):
            db.execute('INSERT INTO execution_events VALUES (?,?,?,?)', (f'settled:{k}', 'settled', at_ms, json.dumps(payload)))
        db.execute("INSERT INTO execution_events VALUES ('opened:x','opened',1,'{}')")
        db.commit(); db.close()
        return path

    def forex_db(self):
        path = self.dir / 'forex.sqlite3'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE immutable_events (id TEXT PRIMARY KEY, aggregate TEXT, kind TEXT, payload TEXT)')
        db.execute('CREATE TABLE forex_demo_intents (signal_id TEXT PRIMARY KEY, digest TEXT, request TEXT, state TEXT, result TEXT)')
        deals = [('1', 'p1', 'DEAL_ENTRY_IN', 0), ('2', 'p1', 'DEAL_ENTRY_OUT', 30.0), ('3', 'p2', 'DEAL_ENTRY_OUT', -10.0)]
        for deal, position, entry, profit in deals:
            db.execute('INSERT INTO immutable_events VALUES (?,?,?,?)', (
                'forex-settlement:' + deal, position, 'forex_settlement',
                json.dumps({'deal_id': deal, 'position_id': position, 'entry': entry, 'profit': profit,
                            'commission': -1.0, 'swap': 0, 'time_broker': 1796000000})))
        for sid, position, symbol, side in (('a', 'p1', 'XAUUSD.s', 'LONG'), ('b', 'p2', 'EURUSD.s', 'SHORT'),
                                            ('c', None, 'GBPUSD.s', 'LONG')):
            db.execute('INSERT INTO forex_demo_intents VALUES (?,?,?,?,?)', (
                sid, 'd', json.dumps({'estimated_loss': 10.0, 'plan': {'symbol': symbol, 'side': side,
                                                                        'playbook_id': 'PB_EMA_CROSS_V1'}}),
                'CLOSED', json.dumps({'position_id': position}) if position else None))
        db.commit(); db.close()
        return path

    def test_crypto_reads_every_settled_trade_with_its_r_and_chinese_name(self):
        path = self.crypto_db([
            (1795171215140, {'symbol': 'ETHUSDT', 'entry': 1745.48, 'stop': 1759.45, 'quantity': 0.062, 'net_pnl': -1.0044}),
            (1795209916805, {'symbol': 'SOLUSDT', 'entry': 71.0, 'stop': 69.0, 'quantity': 1.0, 'net_pnl': 5.0, 'strategy': 'breakout-d1-v2'}),
            (1795209916806, {'symbol': 'BTCUSDT', 'entry': 1, 'stop': 1, 'quantity': 1, 'net_pnl': None}),
        ])
        trades = scoreboard.crypto_trades(path)
        self.assertEqual([(t['symbol'], t['side'], t['r']) for t in trades], [('以太幣', '空', -1.16), ('索拉納', '多', 2.5)])
        self.assertEqual([t['kind'] for t in trades], ['主規則', '日線突破'])
        self.assertEqual([scoreboard._crypto_rule(v) for v in ('breakout-h4-v1', 'bounce-short-v1', 'bounce-h4-v1', 'new-v1')],
                         ['4 小時突破', '反彈放空', '4 小時反彈放空', '其他規則'])
        s = scoreboard.summarise(trades)
        self.assertEqual((s['trades'], s['wins'], s['losses'], s['win_pct']), (2, 1, 1, 50.0))
        self.assertEqual(s['profit_factor'], round(5.0 / 1.0044, 2))
        self.assertEqual(s['avg_r'], 0.67)
        self.assertEqual(s['max_drawdown'], 1.0)
        self.assertEqual(s['recent'][0]['symbol'], '索拉納')

    def test_forex_counts_closed_agent_orders_with_commission(self):
        trades = scoreboard.forex_trades(self.forex_db())
        self.assertEqual([(t['symbol'], t['side'], t['net'], t['r'], t['kind']) for t in trades],
                         [('黃金', '多', 29.0, 2.9, '均線交叉'), ('歐元', '空', -11.0, -1.1, '均線交叉')])

    def test_a_result_read_again_replaces_the_first_one(self):
        first = {'client_id': 'x:1', 'symbol': 'ETHUSDT', 'entry': 1395.15, 'stop': 1411.81, 'quantity': 0.08, 'net_pnl': -1.44}
        trades = scoreboard.crypto_trades(self.crypto_db([(1796466900000, first), (1796466900000, {**first, 'net_pnl': -1.4628})]))
        self.assertEqual([t['net'] for t in trades], [-1.4628])

    def test_a_forex_close_is_dated_in_taipei_not_by_the_brokers_clock(self):
        for wall, taipei in (((2026, 12, 23, 18, 38), '2026-12-24 00:38'), ((2026, 12, 23, 17, 59), '2026-12-23 23:59'),
                             ((2026, 7, 1, 19, 0), '2026-07-02 00:00')):
            stamp = datetime(*wall, tzinfo=timezone.utc).timestamp()
            self.assertEqual(scoreboard._broker_time(stamp).strftime('%Y-%m-%d %H:%M'), taipei)

    def test_the_other_agents_databases_are_never_written(self):
        path = self.crypto_db([])
        before = path.stat().st_mtime_ns, path.read_bytes()
        scoreboard.crypto_trades(path)
        self.assertEqual((path.stat().st_mtime_ns, path.read_bytes()), before)
        with self.assertRaises(sqlite3.OperationalError):
            scoreboard._read_only(path).execute('CREATE TABLE x (y)')

    def test_a_missing_record_is_said_not_shown_as_no_trades(self):
        store = Store(self.dir / 'p.db')
        self.addCleanup(store.close)
        rows = {a['key']: a for a in scoreboard.build(store, self.dir / 'none.sqlite3', self.forex_db())}
        self.assertEqual(rows['crypto']['status'], 'error')
        self.assertEqual(rows['crypto']['detail'], '找不到這個交易助理的紀錄檔')
        self.assertEqual(rows['forex']['trades'], 2)
        self.assertEqual([k for k in rows], ['crypto', 'forex', 'revenue', 'otc_revenue'])
        self.assertEqual(rows['revenue']['status'], 'not_started')

    def test_a_paper_account_reports_its_worth_every_evening(self):
        store = Store(self.dir / 'p.db')
        self.addCleanup(store.close)
        book = paper.Book(100000, started_day='2026-11-02')
        book.buy('2330', '台積電', 'stock', 100, 500, '2026-11-02', '2026-11-02T13:30:00+08:00', plan={'stop': 300})
        book.sell('2330', 550, '2026-11-10', '2026-11-10T13:30:00+08:00', 'rebalance')
        revenue_book.save_book(store, book, revenue_book.LISTED)
        store.set_meta('revenue_curve', [['2026-11-02', 100000, None], ['2026-11-03', 103000, None], ['2026-11-04', 99000, None],
                                         ['2026-11-10', 104700, None]])
        row = {a['key']: a for a in scoreboard.build(store, self.dir / 'x', self.dir / 'y')}['revenue']
        self.assertEqual((row['status'], row['name'], row['trades'], row['wins']), ('ok', '台股上市營收', 1, 1))
        self.assertGreater(row['avg_pct'], 9)
        self.assertEqual((row['recent'][0]['symbol'], row['recent'][0]['kind']), ('台積電 2330', '換股'))
        self.assertGreater(row['equity'], 100000)
        self.assertEqual((row['curve'][-1], row['max_drawdown'], row['max_drawdown_pct']), (['2026-11-10', 4700], 4000, 4.0))


if __name__ == '__main__':
    unittest.main()
