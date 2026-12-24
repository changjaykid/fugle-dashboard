"""Replay stock_radar.swing over the stored history, trade by trade, with the production arithmetic.

Every signal day is scanned with `swing.scan` on the history up to that close and each pick is followed
with `swing.follow` -- the journal's arithmetic. One trade per (day, symbol), the way the study counted, so
the two can be compared: if this does not reproduce the study's figure, the production code is not the
rule that was measured. swing-v1 to 2026-07-07: +2.00% a trade, 62.3% won, 18.7 sessions, 1,283 trades.
swing-v2, --end 2026-11-09: +2.28%, 62.4%, 18.2, 865 trades. swing-v3: --end 2026-12-15: +3.27%,
64.8%, 17.2, 548 trades.
The days are split over eight processes: about two minutes.
"""
import argparse, json, statistics, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_radar import market, swing
from stock_radar.store import Store

PARTS = 8


def part(job):
    number, db, start, end = job
    store = Store(db)
    prices = market.split_adjust(market.load(store, 'prices'))
    flows = market.load(store, 'flows')
    insts = {i['symbol']: i for i in store.instruments() if i['kind'] == 'stock'}
    signal_days = [k for k, (day, _) in enumerate(prices) if start <= day <= end and k >= 130]
    trades = []
    for k in signal_days[len(signal_days) * number // PARTS:len(signal_days) * (number + 1) // PARTS]:
        lo = k - 125
        for c in swing.scan(prices[lo:k + 1], flows[max(0, lo - 1):k + 1], insts)['candidates']:
            r = swing.follow(prices, k, c['symbol'], c['limit'])
            if r['status'] == 'closed':
                trades.append({'day': prices[k][0], 'symbol': c['symbol'], 'net': r['net_pct'] / 100,
                               'held': r['held'], 'how': r['how']})
    return trades


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--db', default=str(Path.home() / 'kid-agent-data/stock-radar/prod.db'))
    p.add_argument('--start', default='2022-08-04')
    p.add_argument('--end', default='2026-07-07')
    a = p.parse_args()
    began = time.time()
    with ProcessPoolExecutor(PARTS) as pool:
        trades = [t for got in pool.map(part, [(n, a.db, a.start, a.end) for n in range(PARTS)]) for t in got]
    returns = [t['net'] for t in trades]
    by_year = {}
    for t in trades:
        by_year.setdefault(t['day'][:4], []).append(t['net'])
    print(json.dumps({'trades': len(trades), 'mean_pct': round(statistics.fmean(returns) * 100, 2),
                      'win_pct': round(sum(r > 0 for r in returns) / len(returns) * 100, 1),
                      'held': round(statistics.fmean(t['held'] for t in trades), 1),
                      'exits': {h: sum(t['how'] == h for t in trades) for h in ('target', 'stop', 'time')},
                      'by_year': {y: [round(statistics.fmean(v) * 100, 2), round(sum(x > 0 for x in v) / len(v) * 100), len(v)]
                                  for y, v in sorted(by_year.items())},
                      'seconds': round(time.time() - began)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
