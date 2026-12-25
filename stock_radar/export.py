"""What the page shows: the simulated accounts, what they buy and sell next, the three agents' records, and the health of
the data they were built from. Nothing else leaves the host.

Never private Fugle quotes: the accounts are built from public closing data. The payload is still encrypted before it is
published (tools/encrypt_payload.py) -- GitHub Pages answers 200 to anyone with the URL.
"""
from __future__ import annotations

from . import market, paper, profile, revenue_book, scoreboard
from .calendar import is_trading_day
from .domain import TW


def _facts(store):
    """symbol -> what a person wants to know about the company before following the account into it."""
    ratios = (market.load(store, 'ratios', 1) or [(None, {})])[-1][1]
    industry = {i['symbol']: i.get('industry_code') for i in store.instruments()}

    def of(symbol):
        pe, _, dividend = ratios.get(symbol) or (None, None, None)
        # Halted or under disposition today; TSE only, the exchange over the counter publishes no such list we read.
        risk = store.fact(symbol, 'risk') or {}
        return {'industry': industry.get(symbol), 'business': profile.business(store, symbol), 'pe': pe,
                'dividend_yield': dividend, 'events': risk.get('events', []) if risk.get('cleared') else []}
    return of


def _paper(store, now):
    """Every account in one block. `positions` and `orders` run across them, each row naming its account."""
    of = _facts(store)
    out = {'accounts': [], 'positions': [], 'orders': [], 'sells': [], 'retired': store.meta('swing_retired'),
           'rule': {'top': revenue_book.TOP, 'keep_rank': revenue_book.KEEP_RANK, 'stop_pct': revenue_book.STOP * 100,
                    'cap_pct': revenue_book.ENTRY_CAP * 100}}
    for account in revenue_book.ACCOUNTS:
        book = revenue_book.load_book(store, account)
        if not book:
            continue
        order = revenue_book.orders(store, account) or {}
        last = (store.meta(account.meta('runner')) or {}).get('last_day') or book.started_day
        out['accounts'].append({
            'key': account.key, 'name': account.name, 'version': account.version, 'started_day': book.started_day,
            'performance': paper.performance(book), 'day': last, 'closed': book.closed[-60:], 'budget': order.get('budget'),
            'rebalance': order.get('day') or revenue_book.next_rebalance(str(now.date()), store.meta('trading_calendar'))})
        unrealised = book.unrealised()
        out['positions'] += [{**{k: v for k, v in p.items() if k != 'plan'}, 'account': account.key, **unrealised[s], **of(s),
                              'growth': p['plan'].get('growth')} for s, p in book.positions.items()]
        out['orders'] += [{'account': account.key, 'symbol': p['symbol'], 'name': p['name'], 'limit': p['cap'],
                           'close': p['close'], 'placed': order['day'], 'growth': p['growth'], 'high': p['high'],
                           **of(p['symbol'])} for p in order.get('buys', [])]
        out['sells'] += [{**p, 'account': account.key} for p in order.get('sells', [])]
    return out if out['accounts'] else None


def _health(store, now):
    out = []
    try:
        is_trading_day(now.date(), store.meta('trading_calendar') or {})
    except ValueError as exc:
        out.append({'name': '交易日曆', 'status': 'blocked', 'detail': f'{exc} (run sync-calendar)', 'as_of': None})
    for account in revenue_book.ACCOUNTS:
        days = market.stored(store, account.prices)
        out.append({'name': account.name[:2] + '收盤價', 'status': 'ok' if days else 'blocked',
                    'detail': f'交易所公開資料，最新一天是 {max(days)}' if days else '還沒有資料', 'as_of': None})
    return out


def build(store, now, mode='live', crypto_db=scoreboard.CRYPTO_DB, forex_db=scoreboard.FOREX_DB):
    now = now.astimezone(TW)
    return {
        'schema_version': 2,
        'mode': mode,
        'generated_at': now.isoformat(),
        'market_date': now.date().isoformat(),
        'health': _health(store, now),
        # The three agents' records side by side (scoreboard.py); the other agents' databases read-only.
        'agents': scoreboard.build(store, crypto_db, forex_db),
        # The simulated accounts. None when none has been started.
        'paper': _paper(store, now),
    }
