"""Weekend reports for the accounts the agent trades: what the week did, and what is waiting for next week.

Saturday, one short message: each account's value, what was bought and sold and why, what is held, and what
the week had to teach (lessons.py). Sunday
only when an order or a holding is waiting: each with its levels. Neither repeats the rules, the backtest or
the market filter's wording (2026-12-24: 廢話太多); those are on the site.
"""
import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from .domain import TW
from .store import Store, atomic_json
from .cli import _bot_token, _send_with_outbox
from .discord import channel_for
from . import lessons, paper, revenue_book, swing
from .close_review import market_line
from .paper_runner import EXITS


def _holding(p):
    move = (p['mark'] / p['entry'] - 1) * 100
    if p.get('armed'):
        exit_rule = f"收盤跌破 {p['peak'] * (1 - swing.SETTINGS['give_back']):.2f} 就賣"
    else:
        exit_rule = f"停損 {p.get('stop_now') or p.get('stop'):g}"
    return f"・{p['name']} {p['symbol']} 成本 {p['entry']:g} → {p['mark']:g}（{move:+.1f}%），{exit_rule}"


def weekly(store, now):
    book = paper.Book.load(store)
    if not book:
        return '【股票 模擬 週報】帳戶還沒開始'
    monday = (now.date() - timedelta(days=now.weekday())).isoformat()
    perf = paper.performance(book)
    lines = [f'【股票 模擬 週報】{monday[5:]}～{now:%m-%d}',
             f"波段帳戶 {perf['net_equity']:,.0f} 元（累計 {perf['total_return_pct']:+.1f}%）"]
    bought = [t for t in book.trades if t['day'] >= monday and t['side'] == 'buy']
    sold = [c for c in book.closed if c['exit_day'] >= monday]
    for c in sold:
        lines.append(f"・賣出 {c['name']} {c['symbol']} {c['exit']:g}，{c['profit']:+,.0f} 元（{c['return_pct']:+.1f}%），"
                     f"{EXITS.get(c['exit_reason'], c['exit_reason'])}")
    for t in bought:
        lines.append(f"・買進 {t['name']} {t['symbol']} {t['shares']} 股，{t['price']:g}")
    if not sold and not bought:
        lines.append('這週沒有買賣' + ('' if book.positions else '，也沒有持股'))
    if book.positions:
        lines += [f'持股 {len(book.positions)} 檔', *map(_holding, book.positions.values())]
    lines += market_line(store.meta('daily_scan'))
    lines += lessons.lines(store, book, monday, sold)
    if perf['closed_trades']:
        lines.append(f"開始至今平倉 {perf['closed_trades']} 筆，勝率 {perf['win_rate_pct']:.0f}%")
    for account in revenue_book.ACCOUNTS:
        other = revenue_book.load_book(store, account)
        if not other:
            continue
        perf = paper.performance(other)
        lines.append(f"{account.name} {perf['net_equity']:,.0f} 元（累計 {perf['total_return_pct']:+.1f}%），持股 {perf['open_positions']} 檔")
    return '\n'.join(lines)


def outlook(store, now):
    """Next week's levels, or None when nothing is waiting."""
    book = paper.Book.load(store)
    orders = (store.meta('paper_runner') or {}).get('orders') or []
    held = list(book.positions.values()) if book else []
    if not orders and not held:
        return None
    lines = ['【股票 模擬】下週計畫']
    if orders:
        lines.append(f'掛單 {len(orders)} 筆')
        for o in sorted(orders, key=lambda o: o['placed'])[:15]:
            lines.append(f"・{o['name']} {o['symbol']}：掛 {o['limit']:g}，停損 {o['stop']:g}，先看 {o['target']:g}，剩 {o['left']} 天")
        if len(orders) > 15:
            lines.append(f'・其餘 {len(orders) - 15} 筆見網站')
    if held:
        lines += [f'持股 {len(held)} 檔', *map(_holding, held)]
    return '\n'.join(lines)[:1900]


def build(kind, now, store):
    return weekly(store, now) if kind == 'weekly' else outlook(store, now)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('kind', choices=['weekly', 'outlook'])
    p.add_argument('--send', action='store_true')
    a = p.parse_args()
    d = Path.home() / 'kid-agent-data/stock-radar'
    s = Store(d / 'prod.db')
    now = datetime.now(TW)
    try:
        text = build(a.kind, now, s)
        atomic_json(d / (a.kind + '-latest.json'), {'generated_at': now.isoformat(), 'text': text})
        if text is None:
            print(json.dumps({'status': 'quiet'}))
        elif a.send:
            print(json.dumps(_send_with_outbox(s, _bot_token(), text, channel=channel_for('review'), now=now,
                                               max_attempts=1)))
        else:
            print(text)
    finally:
        s.close()


if __name__ == '__main__':
    main()
