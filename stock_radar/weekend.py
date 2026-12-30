"""Weekend reports for the accounts the agent trades: what the week did, and what is waiting for next week.

Saturday, one message: each account's value, what was sold and bought, its best and worst holdings, and what the week
had to teach (lessons.py). Sunday only when the coming week has a monthly change or a holding is close to its stop. Neither
repeats the rules or the backtest (2026-12-24: 廢話太多); those are on the site.
"""
import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from .domain import TW
from .store import Store, atomic_json
from .cli import _bot_token, _send_with_outbox
from .discord import MESSAGE_CHAR_LIMIT, channel_for
from . import lessons, paper, revenue_book

SHOWN = 3
NEAR_STOP = 0.10   # a holding this close above its stop is worth knowing about before the week


def _move(p):
    return (p['mark'] / p['entry'] - 1) * 100


def _named(rows):
    return '、'.join(f"{p['name']} {_move(p):+.1f}%" for p in rows)


def account_lines(store, account, monday):
    book = revenue_book.load_book(store, account)
    if not book:
        return [f'{account.name}還沒開始']
    perf = paper.performance(book)
    curve = store.meta(account.meta('curve')) or []
    before = [worth for day, worth, _ in curve if day < monday]
    week = f"這週 {(perf['net_equity'] / before[-1] - 1) * 100:+.1f}%，" if before else ''
    lines = [f"{account.name} {perf['net_equity']:,.0f} 元（{week}累計 {perf['total_return_pct']:+.1f}%），持股 {perf['open_positions']} 檔"]
    sold = [c for c in book.closed if c['exit_day'] >= monday]
    for c in [c for c in sold if c['exit_reason'] == 'stop']:
        lines.append(f"・停損賣出 {c['name']} {c['symbol']} {c['exit']:g}，{c['profit']:+,.0f} 元（{c['return_pct']:+.1f}%）")
    swapped = [c for c in sold if c['exit_reason'] == 'rebalance']
    bought = [t for t in book.trades if t['day'] >= monday and t['side'] == 'buy']
    if swapped or bought:
        lines.append(f"・換股：賣出 {len(swapped)} 檔（合計 {sum(c['profit'] for c in swapped):+,.0f} 元）、買進 {len(bought)} 檔")
    held = sorted(book.positions.values(), key=_move, reverse=True)
    if held:
        lines.append(f'・持股最好：{_named(held[:SHOWN])}')
        lines.append(f'・持股最差：{_named(held[::-1][:SHOWN])}')
    return lines + lessons.lines(store, account, book, monday, sold)


def weekly(store, now):
    monday = (now.date() - timedelta(days=now.weekday())).isoformat()
    parts = [account_lines(store, account, monday) for account in revenue_book.ACCOUNTS]
    lines = [f'【股票 模擬 週報】{monday[5:]}～{now:%m-%d}', *(line for part in parts for line in part)]
    if not any((revenue_book.load_book(store, a) or paper.Book(0)).positions for a in revenue_book.ACCOUNTS):
        day = revenue_book.coming(now.date(), store.meta('trading_calendar'))
        if day:
            lines.append(f'{day:%m-%d} 開盤開始買進')
    return '\n'.join(lines)[:MESSAGE_CHAR_LIMIT]


def outlook(store, now):
    """What the coming week holds, or None when nothing is waiting."""
    lines = []
    day = revenue_book.coming(now.date(), store.meta('trading_calendar'), revenue_book.rebalance_day)
    if day and day <= now.date() + timedelta(days=7):
        lines += [f'{day:%m-%d} {a.name}換股，買賣名單當天開盤前送出' for a in revenue_book.ACCOUNTS if not a.daily]
    for account in revenue_book.ACCOUNTS:
        book = revenue_book.load_book(store, account)
        for p in (book.positions.values() if book else ()):
            if p['mark'] <= p['stop'] * (1 + NEAR_STOP):
                lines.append(f"・{p['name']} {p['symbol']} 接近停損：現價 {p['mark']:g}，停損 {p['stop']:g}")
    return '\n'.join(['【股票 模擬】下週', *lines])[:MESSAGE_CHAR_LIMIT] if lines else None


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
