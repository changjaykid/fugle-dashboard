"""What the page shows: whether the simulated accounts are working and what they did, which stocks may be bought and why the
others not, the three agents' records, and the health of the data they were built from. Nothing else leaves the host.

Never private Fugle quotes: the accounts are built from public closing data. The payload is still encrypted before it is
published (tools/encrypt_payload.py) -- GitHub Pages answers 200 to anyone with the URL.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import market, paper, profile, revenue_book, scoreboard
from .calendar import is_trading_day, last_completed_day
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


def _verdict(account, place, row, count, events):
    """(yes | hold | no, why) for one ranked company, in the reader's words."""
    if any('停牌' in e for e in events):
        return 'no', '停牌中，買不到'
    if place <= revenue_book.TOP:
        return 'yes', f'營收成長第 {row["sur_place"]} 名、股價強度第 {row["high_place"]} 名'
    if place <= account.keep:
        return 'hold', f'總排名第 {place}，已經有的續抱，沒有的先不買'
    if row['sur_place'] > row['high_place']:
        return 'no', f'月營收沒有比自己過去一年突出（第 {row["sur_place"]} 名，共 {count} 檔）'
    return 'no', f'股價離一年最高點還有 {(1 - row["high"]) * 100:.0f}%（強度第 {row["high_place"]} 名，共 {count} 檔）'


def _ranked(store, account, book, order, of, schedule):
    """Every company the account chooses from, in order, and whether it may be bought at the coming open."""
    seen = store.meta(account.meta('ranking'))
    if not seen:
        return None
    if order:
        wanted = {p['symbol'] for p in order['picks']}
    elif revenue_book.due(account, book, date.fromisoformat(seen['day']), schedule):
        wanted = {r['symbol'] for r in revenue_book.choose(seen['rows'], book.positions, account.keep)}
    else:
        wanted = set()
    rows = []
    for place, r in enumerate(seen['rows'], 1):
        facts = of(r['symbol'])
        can, why = _verdict(account, place, r, len(seen['rows']), facts['events'])
        rows.append({**{k: r[k] for k in ('symbol', 'name', 'close', 'cap', 'growth', 'high')}, 'place': place, 'can': can,
                     'why': why, 'events': facts['events'], 'industry': facts['industry'],
                     'account': 'held' if r['symbol'] in book.positions else 'buy' if r['symbol'] in wanted else None,
                     **({k: facts[k] for k in ('business', 'pe', 'dividend_yield')} if place <= revenue_book.TOP else {})})
    return {'day': seen['day'], 'closed': seen['closed'], 'month': seen['month'], 'rows': rows}


def _paper(store, now):
    """Every account in one block. `positions` and `orders` run across them, each row naming its account."""
    of, schedule = _facts(store), store.meta('trading_calendar')
    try:   # the evening's settlement starts at 18:00; before it is done the page is not behind
        settled = str(last_completed_day(now - timedelta(hours=4, minutes=30), schedule))
    except ValueError:
        settled = None
    opened = now.hour * 60 + now.minute >= revenue_book.DEADLINE_MINUTE
    since = str(now.date() - timedelta(days=0 if opened else 1))
    out = {'accounts': [], 'positions': [], 'orders': [], 'sells': [], 'retired': store.meta('swing_retired'),
           'rule': {'top': revenue_book.TOP, 'stop_pct': revenue_book.STOP * 100,
                    'cap_pct': revenue_book.ENTRY_CAP * 100}}
    for account in revenue_book.ACCOUNTS:
        book = revenue_book.load_book(store, account)
        if not book:
            continue
        order = revenue_book.orders(store, account) or {}
        last = (store.meta(account.meta('runner')) or {}).get('last_day') or book.started_day
        out['accounts'].append({
            'key': account.key, 'name': account.name, 'version': account.version, 'started_day': book.started_day,
            'performance': paper.performance(book), 'day': last, 'current': settled and last >= settled, 'closed': book.closed[-60:],
            'budget': order.get('budget') or round(book.equity() / revenue_book.TOP), 'daily': account.daily,
            'keep': account.keep, 'listed': bool(order),
            'rebalance': order.get('day') or revenue_book.next_change(account, book, since, schedule),
            'activity': [{k: t.get(k) for k in ('day', 'side', 'symbol', 'name', 'shares', 'price', 'profit', 'reason')}
                         for t in book.trades[:-13:-1]],
            'market': _ranked(store, account, book, order, of, schedule)})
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
