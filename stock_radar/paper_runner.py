"""One trading day through the simulated account, run by the close job. No LLM, no network.

This is the live driver of the same `paper.Book` the replay uses, so the record the user reads forward
and the record the replay produced are the same kind of object, produced by the same arithmetic. The
only difference is that this one advances a day at a time and cannot see the future.

The day's sequence, which mirrors the replay exactly:

  settle     credit sale proceeds whose T+2 has arrived.
  fill       resting limit orders, against today's real bar, only at prices the day reached. An order
             rests `order_days` sessions and is then withdrawn.
  exit       swing.exit_today against the upper band as of the previous close; the stop is tested first.
  mark       value what is still held at today's close.
  queue      add tonight's scan candidates as new limit orders for the next session.

Why the account acts at the close rather than at 08:55. The orders are decided from closing bars and
filled against the next day's bar, which is exactly what the replay did -- so a live week and a replayed
week are comparable. Driving it from the pre-open trial price would make the live record incomparable
with the only evidence base this strategy has.

It is idempotent per trading day: a second run on the same day does nothing, so a retried close job
cannot trade twice.
"""
import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .calendar import is_trading_day
from .domain import TW
from .store import Store
from . import calendar, market, paper, strategy, swing

# 'trail' is how the rule before the swing rules named its trailing exit; its trades are still in the book.
EXITS = {'stop': '停損', 'target': '移動停利', 'trail': '移動停利', 'time': '時間到'}


def trading_days_between(start, end, schedule):
    """Sessions from `start` (exclusive) to `end` (inclusive). The live account outlives the price cache."""
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if b <= a:
        return 0
    count, cursor = 0, a + timedelta(days=1)
    while cursor <= b:
        if is_trading_day(cursor, schedule):
            count += 1
        cursor += timedelta(days=1)
    return count


def next_trading_day(day, schedule, skip=1):
    cursor = date.fromisoformat(day)
    while skip:
        cursor += timedelta(days=1)
        if is_trading_day(cursor, schedule):
            skip -= 1
    return str(cursor)


def benchmark(store, since):
    """What an equal-weight basket of the whole tradable universe did over the same period.

    An absolute return means nothing on its own. The replay returned +34.17% while this benchmark
    returned +27.92% over the same days, and the 108-cell sweep's median returned +5.71% against the
    same +27.92% -- the comparison is the only thing that distinguishes a strategy from a rising market,
    so it travels with every number this account reports."""
    prices = market.split_adjust(market.load(store, 'prices', since=since))
    start = next((k for k, (d, _) in enumerate(prices) if d >= since), None)
    if start is None or start >= len(prices) - 1:
        return None
    liquid = market.liquidity(prices[:start + 1])
    first, last = prices[start][1], prices[-1][1]
    moves = [last[sym][3] / first[sym][3] - 1 for sym, lots in liquid.items()
             if lots >= market.LIQUIDITY_LOTS and sym in first and sym in last
             and first[sym][3] and last[sym][3]]
    if not moves:
        return None
    moves.sort()
    return {'from': prices[start][0], 'to': prices[-1][0], 'symbols': len(moves),
            'equal_weight_pct': round(sum(moves) / len(moves) * 100, 2),
            'median_pct': round(moves[len(moves) // 2] * 100, 2)}


def advance(book, day, k, prices, orders, settings, source, schedule, scan):
    """One trading day against one day's real bars. Returns what happened and the orders still resting."""
    bars = prices[k][1]
    at = f'{day}T13:30:00+08:00'
    out = {'day': day, 'settled': [], 'bought': [], 'sold': [], 'stale_marks': [], 'queued': [],
           'withdrawn': [], 'skipped': []}
    out['settled'] = [p['symbol'] for p in book.settle(day)]

    # 1. Orders placed on earlier evenings, against today's real bar.
    resting = []
    for order in orders:
        if order['symbol'] in book.positions:
            continue
        price = swing.fill(bars.get(order['symbol']), order['limit'])
        if price is None or len(book.positions) >= settings['max_positions']:
            order['left'] -= 1
            (resting if order['left'] > 0 else out['withdrawn']).append(order)
            continue
        stop = swing.tick(price * (1 - settings['stop_fraction']))
        shares, why = strategy.size_for(book.equity(), book.available(), price, stop, settings,
                                        order.get('kind', 'stock'))
        if not shares:
            out['skipped'].append({'symbol': order['symbol'], 'name': order['name'], 'why': why})
            continue
        position = book.buy(order['symbol'], order['name'], order.get('kind', 'stock'), shares, price,
                            day, at, plan={'stop': stop, 'target': order['target'], 'limit': order['limit'],
                                           'placed': order['placed'], 'why': order.get('why'),
                                           'version': swing.VERSION})
        position['peak'], position['armed'], position['source'] = price, False, source
        book.trades[-1]['source'] = source
        out['bought'].append({'symbol': order['symbol'], 'name': order['name'], 'shares': shares,
                              'price': price, 'value': round(shares * price, 2),
                              'order_type': position['order_type'], 'stop': stop,
                              'target': order['target']})

    # 2. Exits. The band a position aims at is the one the market could see at the previous close.
    for symbol in list(book.positions):
        bar = bars.get(symbol)
        if not bar:
            continue
        position = book.positions[symbol]
        held = trading_days_between(position['entry_day'], day, schedule) + 1
        target = swing.target_for([prices[x][1].get(symbol) for x in range(max(0, k - 25), k)], settings)
        position['target'] = target
        leave = swing.exit_today(position, bar, held, target, settings)
        if not leave:
            continue
        reason, price, why = leave
        record = book.sell(symbol, price, day, at, reason,
                           release_day=next_trading_day(day, schedule, paper.SETTLEMENT_DAYS))
        record['held_days'] = held
        record['source'] = source
        book.trades[-1]['source'] = source
        out['sold'].append({'symbol': symbol, 'name': record['name'], 'shares': record['shares'],
                            'price': price, 'reason': reason, 'why': why,
                            'profit': record['profit'], 'return_pct': record['return_pct'],
                            'held_days': held})

    # 3. Mark, then add tonight's candidates. Only the scan built for THIS day: on a caught-up day there
    # is none, and orders invented from a later day's scan would read the future into the record.
    out['stale_marks'] = book.mark(bars, day)
    if scan and scan.get('day') == day:
        taken = set(book.positions) | {o['symbol'] for o in resting}
        for c in scan.get('candidates') or []:
            if c['symbol'] in taken:
                continue
            resting.append({'symbol': c['symbol'], 'name': c['name'], 'kind': 'stock',
                            'limit': c['limit'], 'target': c['target'], 'stop': c['stop'],
                            'placed': day, 'left': settings['order_days'], 'why': c['why']})
    out['queued'] = [{'symbol': o['symbol'], 'name': o['name'], 'limit': o['limit'],
                      'target': o['target'], 'left': o['left']} for o in resting]
    return out, resting


def restate(book, orders, actions, last):
    """Carry the book and resting orders across splits and capital reductions since `last`.

    The bars this account reads are split-adjusted to the newest scale, but a position and an order keep
    the prices of the day they were written. A 1:4 split after that day would leave a stop four times
    above the market (a false stop and a fake 75% loss) and a buy limit four times above it (a fill at
    any price). Every event after the last processed day is applied once, before any day is run."""
    out = []
    for symbol, events in actions.items():
        for when, ratio in events:
            if last and when <= last:
                continue
            if symbol in book.positions:
                book.restate(symbol, when, ratio)
                out.append({'symbol': symbol, 'name': book.positions[symbol]['name'], 'day': when,
                            'ratio': ratio})
            for o in orders:
                if o['symbol'] == symbol:
                    for field in ('limit', 'target', 'stop'):
                        if o.get(field) is not None:
                            o[field] = swing.tick(o[field] * ratio, down=field != 'target')
    return out


def session(store, now, settings=None, source='live'):
    """Advance the account through every cached trading day it has not processed yet.

    Not just the newest one. On 2026-10-01 the close job died on its first step and never fetched that
    day's bars; the next close would have found two unprocessed days and silently acted on only the
    later one. A simulation that skips days is not simulating anything, so missed days are caught up in
    order, each against its own bars."""
    settings = {**strategy.SETTINGS, **swing.SETTINGS, **(settings or {})}
    schedule = store.meta('trading_calendar')
    today = str(calendar.last_completed_day(now, schedule))
    state = store.meta('paper_runner') or {}
    last = state.get('last_day')
    if last and last >= today:
        return {'status': 'already_done', 'day': today, 'last_day': last}

    raw = market.load(store, 'prices', market.SCAN_DAYS)
    prices = market.split_adjust(raw)
    days = [d for d, _ in prices]
    pending = [d for d in days if (not last or d > last) and d <= today]
    if not pending:
        return {'status': 'no_bars', 'day': today, 'have': days[-1] if days else None,
                'last_day': last}

    book = paper.Book.load(store) or paper.Book(settings['starting_cash'], started_day=pending[0])
    scan = store.meta('daily_scan') or {}
    # Orders written by an earlier rule set have no `limit`; they were that rule's decisions, not this
    # one's, and are withdrawn rather than translated.
    orders = [o for o in (state.get('orders') or []) if 'limit' in o]
    retired = [o['symbol'] for o in (state.get('orders') or []) if 'limit' not in o]
    restated = restate(book, orders, market.corporate_actions(raw), last)
    steps = []
    for day in pending:
        result, orders = advance(book, day, days.index(day), prices, orders, settings, source,
                                 schedule, scan)
        steps.append(result)

    merge = lambda key: [item for step in steps for item in step[key]]
    out = {'status': 'ok', 'day': pending[-1], 'source': source, 'days': pending,
           'caught_up': pending[:-1], 'settled': merge('settled'), 'bought': merge('bought'),
           'sold': merge('sold'), 'withdrawn': merge('withdrawn'), 'skipped': merge('skipped'),
           'retired_orders': retired, 'restated': restated, 'stale_marks': steps[-1]['stale_marks'],
           'queued': steps[-1]['queued'],
           'behind': None if pending[-1] == today else today}

    book.save(store)
    store.set_meta('paper_runner', {'at': now.isoformat(), 'last_day': pending[-1], 'orders': orders,
                                    'source': source, 'strategy_version': swing.VERSION,
                                    'settings': settings})
    out['performance'] = paper.performance(book)
    out['benchmark'] = benchmark(store, book.started_day)
    store.set_meta('paper_performance', {'at': now.isoformat(), 'day': pending[-1], **out['performance'],
                                         'benchmark': out['benchmark'],
                                         'started_day': book.started_day})
    return out


def text(result):
    """What the account is worth, then what it did today; the usual state of everything else is not said."""
    if result['status'] != 'ok':
        reason = {'already_done': '今天已經結算過', 'no_bars': '今天的收盤行情還沒進來，帳戶不動'}
        return f"波段帳戶：{reason.get(result['status'], '結算沒有完成')}"
    p = result['performance']
    lines = [f"波段帳戶 {p['net_equity']:,.0f} 元（累計 {p['total_return_pct']:+.1f}%）"]
    for x in result['sold']:
        lines.append(f"・賣出 {x['name']} {x['symbol']} {x['price']:g}，{x['profit']:+,.0f} 元（{x['return_pct']:+.1f}%），"
                     f"{EXITS.get(x['reason'], x['why'])}")
    for x in result['bought']:
        lines.append(f"・買進 {x['name']} {x['symbol']} {x['shares']} 股，{x['price']:g}，停損 {x['stop']:g}")
    if result['queued']:
        names = [f"{q['name']} {q['limit']:g}" for q in result['queued']]
        lines.append(f'掛單 {len(names)} 筆：' + '、'.join(names[:8]) + ('…' if len(names) > 8 else ''))
    if p['open_positions']:
        lines.append(f"持股 {p['open_positions']} 檔")
    elif not result['sold'] and not result['bought'] and not result['queued']:
        lines.append('今天沒有買賣，也沒有持股')
    if result.get('caught_up'):
        lines.append(f"（補算了 {len(result['caught_up']) + 1} 個交易日）")
    for x in result.get('restated') or []:
        lines.append(f"{x['name']} 股票分割或減資，股數與停損已換算，不是虧損")
    if result.get('retired_orders'):
        lines.append('換規則，取消舊掛單：' + '、'.join(result['retired_orders']))
    if result['stale_marks']:
        lines.append('⚠️ 沒有當日行情，沿用前一天價格：' + '、'.join(result['stale_marks']))
    if result.get('behind'):
        lines.append(f"⚠️ {result['behind']} 的收盤行情還沒進來，先算到 {result['day']}")
    return '\n'.join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--json', action='store_true')
    p.add_argument('--out', type=Path, help='把今天的帳戶摘要寫成 JSON，供收盤檢討與網站讀取')
    a = p.parse_args(argv)
    s = Store(a.db)
    try:
        now = datetime.now(TW)
        result = session(s, now)
        body = text(result)
        if a.out:
            from .store import atomic_json
            atomic_json(a.out, {'generated_at': now.isoformat(), 'day': result['day'],
                                'status': result['status'], 'text': body,
                                'performance': result.get('performance'),
                                'benchmark': result.get('benchmark'),
                                'bought': result.get('bought'), 'sold': result.get('sold')})
        print(json.dumps(result, ensure_ascii=False) if a.json else body)
    finally:
        s.close()


if __name__ == '__main__':
    main()
