"""The three trading agents' records side by side: one row of numbers each, and a money curve.

The user asked on 2026-12-17 for the agents' results on one page, the way a trading journal shows them:
how many trades, how many won, what a trade makes on average, the worst fall from a high, and the
curve. Each agent keeps its own record and this only reads it:

  Crypto  real money on Binance futures. Every settled trade in the crypto runtime's execution ledger
          (`execution_events`, kind 'settled'), with the net the exchange reported after fees.
  Forex   the EBC MT5 Demo. Every agent order that closed: its closing deals (profit, commission,
          swap) joined to the order that opened it, as the weekly review counts them.
  Stock   the paper accounts in this database (revenue_book). Their curve is each evening's worth.

The other agents' databases are opened read-only (SQLite mode=ro) and never written. A database that is
missing or unreadable is reported as such on the page, never as an agent with no trades.

`r` is a trade's net over the most it was sized to lose (份): the stop distance times the quantity for
Crypto, the order's planned loss for Forex. The paper accounts have no fixed loss per trade, so theirs is
the trade's return on the money it used.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import TW
from . import paper, revenue_book

HOME = Path.home()
NEW_YORK = ZoneInfo('America/New_York')
CRYPTO_DB = HOME / 'kid-ai-agent-os/.runtime/kid-os.sqlite3'
FOREX_DB = HOME / 'kid-forex-observer-research-20260926/.forex-runtime/.runtime/kid-os.sqlite3'
RECENT = 8
# The user reads no English: every instrument and rule by its Chinese name.
NAMES = {'BTCUSDT': '比特幣', 'ETHUSDT': '以太幣', 'BNBUSDT': '幣安幣', 'SOLUSDT': '索拉納', 'XRPUSDT': '瑞波幣',
         'ADAUSDT': '艾達幣', 'DOGEUSDT': '狗狗幣', 'AVAXUSDT': '雪崩幣', 'LINKUSDT': '鏈結幣', 'LTCUSDT': '萊特幣',
         'XAUUSD.s': '黃金', 'XAGUSD.s': '白銀', 'EURUSD.s': '歐元', 'GBPUSD.s': '英鎊', 'AUDUSD.s': '澳幣',
         'NZDUSD.s': '紐幣', 'USDCAD.s': '加幣', 'USDCHF.s': '瑞郎', 'USDJPY.s': '日圓',
         'NASUSD.s': '那斯達克', 'U30USD.s': '道瓊', '225JPY.s': '日經 225', 'D30EUR.s': '德國 DAX'}
RULES = {'PB_EMA_CROSS_V1': '均線交叉', 'PB_BAND_DIP_V1': '布林下緣回檔', 'PB_UP_BREAKOUT_V1': '4 小時突破'}
# A Crypto result names its system by version (bounce-h4-v1); one with no name is the 5-minute rules'.
CRYPTO_RULES = {'breakout-d1': '日線突破', 'breakout-h4': '4 小時突破', 'bounce-short': '反彈放空', 'bounce-h4': '4 小時反彈放空'}


def _read_only(path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError('找不到這個交易助理的紀錄檔')
    return sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _broker_time(stamp):
    """When something happened, from the clock on the wall at EBC: seven hours ahead of New York all year. Read as
    UTC until 2026-12-25, it dated a third of the closes one day early."""
    wall = datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None) - timedelta(hours=7)
    return wall.replace(tzinfo=NEW_YORK).astimezone(TW)


def _crypto_rule(strategy):
    if not strategy:
        return '主規則'
    return next((name for system, name in CRYPTO_RULES.items() if strategy.startswith(system)), '其他規則')


# --- each agent's trades: [{'day', 'symbol', 'side', 'net', 'r'}] oldest first ---------------------------
def crypto_trades(path=CRYPTO_DB):
    db = _read_only(path)
    try:
        if 'execution_events' not in _tables(db):
            return []
        # A result read again is written beside the first one, at the same time: the newest about a trade counts.
        settled = {}
        for ident, at_ms, raw in db.execute(
                "SELECT id, at_ms, payload FROM execution_events WHERE kind='settled' ORDER BY at_ms, rowid"):
            t = json.loads(raw)
            settled[t.get('client_id') or ident] = at_ms, t
        out = []
        for at_ms, t in settled.values():
            if t.get('net_pnl') is None:
                continue
            entry, stop, qty = t.get('entry'), t.get('stop'), t.get('quantity')
            risk = abs(entry - stop) * qty if entry and stop and qty else None
            out.append({'day': datetime.fromtimestamp(at_ms / 1000, TW).date().isoformat(),
                        'symbol': NAMES.get(t.get('symbol'), t.get('symbol')),
                        'side': None if not (entry and stop) else ('空' if stop > entry else '多'),
                        'kind': _crypto_rule(t.get('strategy')),
                        'net': round(t['net_pnl'], 4),
                        'r': round(t['net_pnl'] / risk, 2) if risk else None})
        return out
    finally:
        db.close()


def forex_trades(path=FOREX_DB):
    db = _read_only(path)
    try:
        tables = _tables(db)
        if not {'immutable_events', 'forex_demo_intents'} <= tables:
            return []
        closing, closed_at = {}, {}
        for (raw,) in db.execute("SELECT payload FROM immutable_events WHERE kind='forex_settlement'"):
            deal = json.loads(raw)
            if deal.get('entry') != 'DEAL_ENTRY_OUT':
                continue
            position = deal.get('position_id')
            closing[position] = closing.get(position, 0.0) + sum(
                float(deal.get(k) or 0) for k in ('profit', 'commission', 'swap', 'fee'))
            closed_at[position] = max(closed_at.get(position, 0), int(deal.get('time_broker') or 0))
        out = []
        for request, result in db.execute('SELECT request, result FROM forex_demo_intents'):
            position = (json.loads(result) if result else {}).get('position_id')
            if position not in closing:
                continue
            intent = json.loads(request)
            plan = intent.get('plan') or {}
            loss = float(intent.get('estimated_loss') or 0)
            net = closing[position]
            out.append({'day': _broker_time(closed_at[position]).date().isoformat(), 'at': closed_at[position],
                        'symbol': NAMES.get(plan.get('symbol'), plan.get('symbol')),
                        'side': {'BUY': '多', 'SELL': '空', 'buy': '多', 'sell': '空',
                                 'LONG': '多', 'SHORT': '空'}.get(plan.get('side'), plan.get('side')),
                        'kind': RULES.get(plan.get('playbook_id'), '其他規則'),
                        'net': round(net, 2), 'r': round(net / loss, 2) if loss else None})
        out.sort(key=lambda t: t.pop('at'))
        return out
    finally:
        db.close()


def book_trades(book):
    return sorted(({'day': c.get('exit_day'), 'symbol': f"{c.get('name') or ''} {c['symbol']}".strip(),
                    'side': '多', 'kind': paper.EXITS.get(c['exit_reason'], c['exit_reason']),
                    'net': c.get('profit'), 'r': None, 'pct': c.get('return_pct')}
                   for c in book.closed if c.get('profit') is not None), key=lambda t: t['day'] or '')


# --- the row of numbers ------------------------------------------------------------------------------
def summarise(trades, capital=None):
    """Counts, win rate, profit factor (gross won over gross lost), the average trade, the deepest fall
    of the cumulative net from its high, and the curve by day."""
    n = len(trades)
    won = [t['net'] for t in trades if t['net'] > 0]
    lost = [-t['net'] for t in trades if t['net'] < 0]
    rs = [t['r'] for t in trades if t.get('r') is not None]
    pcts = [t['pct'] for t in trades if t.get('pct') is not None]
    total, peak, fall, curve = 0.0, 0.0, 0.0, []
    for t in trades:
        total += t['net']
        peak = max(peak, total)
        fall = max(fall, peak - total)
        if curve and curve[-1][0] == t['day']:
            curve[-1][1] = round(total, 2)
        else:
            curve.append([t['day'], round(total, 2)])
    return {
        'trades': n, 'wins': len(won), 'losses': len(lost),
        'win_pct': round(len(won) / n * 100, 1) if n else None,
        'net': round(total, 2),
        'profit_factor': round(sum(won) / sum(lost), 2) if lost else None,
        'avg_r': round(sum(rs) / len(rs), 2) if rs else None,
        'avg_pct': round(sum(pcts) / len(pcts), 2) if pcts else None,
        'max_drawdown': round(fall, 2),
        'max_drawdown_pct': round(fall / capital * 100, 1) if capital else None,
        'first_day': trades[0]['day'] if trades else None,
        'curve': curve,
        'recent': list(reversed(trades[-RECENT:])),
    }


def _agent(key, name, money, unit, read, capital=None, extra=None):
    row = {'key': key, 'name': name, 'money': money, 'unit': unit}
    try:
        trades = read()
    except Exception as exc:   # one agent's record unreadable must not take the page down
        said = str(exc) if isinstance(exc, FileNotFoundError) else '紀錄檔打不開或格式不符'
        return {**row, 'status': 'error', 'detail': said}
    return {**row, 'status': 'ok', **summarise(trades, capital), **(extra or {})}


def worth(curve, start):
    """An account's evenings as the page draws them: what it was ahead or behind by, and the deepest fall from a high."""
    peak, fall = start, 0.0
    for _, value, _ in curve:
        peak = max(peak, value)
        fall = max(fall, peak - value)
    return {'curve': [[day, round(value - start, 2)] for day, value, _ in curve], 'max_drawdown': round(fall, 2),
            'max_drawdown_pct': round(fall / start * 100, 1)}


def _paper(store, account):
    key, name = account.key, '台股' + account.name.removesuffix('帳戶')
    book = revenue_book.load_book(store, account)
    if not book:
        return {'key': key, 'name': name, 'money': '模擬', 'unit': '元', 'status': 'not_started'}
    f = paper.performance(book)
    return _agent(key, name, '模擬', '元', lambda: book_trades(book), f['starting_cash'],
                  {'equity': f['net_equity'], 'starting': f['starting_cash'],
                   'return_pct': f['total_return_pct'], 'open_positions': f['open_positions'],
                   'started_day': book.started_day,
                   **worth(store.meta(account.meta('curve')) or [], book.starting_cash)})


def build(store, crypto_db=CRYPTO_DB, forex_db=FOREX_DB):
    return [
        _agent('crypto', '幣安合約', '真錢', 'USDT', lambda: crypto_trades(crypto_db)),
        _agent('forex', '外匯', '模擬帳戶', '美元', lambda: forex_trades(forex_db)),
        *(_paper(store, account) for account in revenue_book.ACCOUNTS),
    ]
