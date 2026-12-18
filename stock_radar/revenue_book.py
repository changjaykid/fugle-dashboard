"""A second simulated account: the monthly revenue surprise, run beside the swing account (user, 2026-12-16).

Taiwan makes every listed company publish last month's revenue by the 10th. Chen & Yu (Review of
Quantitative Finance and Accounting, 2022) find that prices drift with the revenue surprise. Measured on
TWSE-listed stocks 2021-10..2026-12 (kidaiagent tools/stock_replay/monthly_revenue.py), net of 1% for each
name changed, against the equal-weight return of the same liquid universe:

  the surprise, top 40 of the 500 most traded   +0.85% a month before 2024-04, +1.87% after
  every calendar year ahead; 8 of 9 portfolio and universe sizes ahead in both halves
  bought one session later than the rebalance open   +0.45% / +1.06%: half of it is on the first day

So the timing is the rule. On the first trading day after the 10th the 06:30 refresh fetches last
month's table from MOPS and ranks the liquid universe (`plan`); the close job of that day sells what fell
out and buys what came in at that day's open (`run`). A plan written after 09:00 is not traded: it
could have seen the open, and the month is then sat out rather than entered late.

The surprise: this month's revenue over the same month last year, minus the mean of that ratio over the
previous twelve months, over their standard deviation (standardised unexpected revenue).

Prices on each name (user, 2026-12-17; kidaiagent tools/stock_replay/revenue_levels.py, same data):
  entry  a limit at the previous close +6%, for the rebalance day only: it fills at the open on 99% of
         names and only refuses a gap of more than 6%. A pullback limit (1-3% under the close, 1-5 days)
         was worse in both halves: the names that never pull back are the ones that rise most.
  stop   15% under the fill, tested every session; a name stopped stays in cash until the next rebalance.
         Measured with the cap: growth x1.59 / x2.10 against x1.63 / x1.99 held, the worst month -17.2%
         against -24.7%, the largest drawdown 27.5% against 33%. Fixed targets and trailing exits were worse.
  exit   a name that falls out of the list is sold at the next rebalance open, as before.
A split or capital reduction while held restates the position in the new shares (apply_actions), so a
1:4 split is neither a 75% fall through the stop nor a loss booked at the next rebalance.

The account is `paper.Book` -- the same fees, tax and odd-lot arithmetic as the swing account -- with
NT$100,000 of its own, kept in metadata so the swing account's tables are not shared. A sale's cash is
usable the same day: Taiwan settles buys and sells of the same day net at T+2, and a monthly rebalance
is exactly that. Long only: it falls with the market and is judged against it.
"""
import argparse
import json
import re
import statistics
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .calendar import is_trading_day, last_completed_day
from .domain import TW
from .store import Store, atomic_json
from . import market, paper

VERSION = 'revenue-surprise-v2'
URL = 'https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_{roc}_{month}_0.html'
TOP = 40
LIQUID = 500
LIQUIDITY_SESSIONS = 20
HISTORY = 12
STARTING_CASH = 100000.0
KEEP_MONTHS = 15
DEADLINE_MINUTE = 9 * 60   # a plan must exist before the open it trades at
SYMBOL = re.compile(r'[1-9]\d{3}')
ENTRY_CAP = 0.06           # buy limit: the previous close +6%
STOP = 0.15                # sell when 15% under the fill
THROUGH = 0.999            # a limit not at the open fills only when the low trades 0.1% through it


# --- revenue ------------------------------------------------------------------------------------------
def parse(body):
    """{symbol: [this month, same month last year]} in NT$ thousands, from one MOPS t21sc03 table."""
    text = body.decode('big5', 'replace') if isinstance(body, bytes) else body
    out = {}
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.S | re.I):
        cells = [re.sub(r'<[^>]+>', '', x).replace('&nbsp;', '').replace(',', '').strip()
                 for x in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)]
        if len(cells) >= 5 and SYMBOL.fullmatch(cells[0]):
            try:
                out[cells[0]] = [float(cells[2]), float(cells[4])]
            except ValueError:
                continue
    return out


def fetch(year, month, http=None, timeout=60):
    if http is None:
        import requests as http
    resp = http.get(URL.format(roc=year - 1911, month=month), timeout=timeout,
                    headers={'User-Agent': 'Mozilla/5.0'})
    resp.raise_for_status()
    table = parse(resp.content)
    if len(table) < 500:
        raise ValueError(f'MOPS revenue table {year}-{month:02d} has only {len(table)} companies')
    return table


def back(year, month, n):
    month -= n
    while month <= 0:
        year, month = year - 1, month + 12
    return year, month


def key(year, month):
    return f'{year}-{month:02d}'


def sync(store, now, http=None, pause=2.0):
    """Hold the last fourteen months of tables. Last month's is fetched only after the 10th, when every
    company has filed, and fetched again until a copy taken after the deadline is held."""
    state = store.meta('monthly_revenue') or {'months': {}, 'fetched': {}}
    months, fetched = state.setdefault('months', {}), state.setdefault('fetched', {})
    latest = back(now.year, now.month, 1 if now.day > 10 else 2)
    wanted = [back(*latest, n) for n in range(HISTORY + 2)]
    got = []
    for y, m in wanted:
        k = key(y, m)
        complete = k in months and fetched.get(k, '') >= f'{key(*back(y, m, -1))}-11'
        if complete:
            continue
        months[k] = fetch(y, m, http)
        fetched[k] = now.date().isoformat()
        got.append(k)
        if pause:
            time.sleep(pause)
    for k in sorted(months)[:-KEEP_MONTHS]:
        months.pop(k, None)
        fetched.pop(k, None)
    store.set_meta('monthly_revenue', state)
    return {'status': 'ok', 'fetched': got, 'latest': key(*latest)}


def surprise(months, year, month, symbol):
    """Standardised unexpected revenue for one report, or None without twelve clean months before it."""
    def yoy(y, m):
        row = months.get(key(y, m), {}).get(symbol)
        return row[0] / row[1] - 1 if row and row[0] > 0 and row[1] > 0 else None
    now = yoy(year, month)
    hist = [yoy(*back(year, month, n)) for n in range(1, HISTORY + 1)]
    if now is None or any(h is None for h in hist):
        return None
    sd = statistics.pstdev(hist)
    return (now - statistics.mean(hist)) / sd if sd > 0 else None


# --- the rebalance ------------------------------------------------------------------------------------
def rebalance_day(day, schedule):
    """True on the first trading day of its month after the 10th."""
    if day.day <= 10 or not is_trading_day(day, schedule):
        return False
    return not any(is_trading_day(day.replace(day=d), schedule) for d in range(11, day.day))


def universe(prices):
    """The LIQUID most traded ordinary shares by value over the last sessions in `prices`."""
    value = {}
    for _, table in prices[-LIQUIDITY_SESSIONS:]:
        for sym, bar in table.items():
            if SYMBOL.fullmatch(sym) and bar and bar[3]:
                value.setdefault(sym, []).append(bar[3] * (bar[4] or 0))
    ranked = sorted((s for s, v in value.items() if len(v) >= 15), key=lambda s: sum(value[s]), reverse=True)
    return ranked[:LIQUID]


def plan(store, now):
    """On a rebalance day before the open: rank and store tonight's target portfolio."""
    schedule = store.meta('trading_calendar')
    today = now.date()
    if not rebalance_day(today, schedule):
        return {'status': 'not_rebalance_day', 'day': str(today)}
    done = store.meta('revenue_plan') or {}
    if done.get('day') == str(today):
        return {'status': 'already_planned', 'day': str(today)}
    if now.hour * 60 + now.minute >= DEADLINE_MINUTE:
        return {'status': 'too_late', 'day': str(today)}
    since = str(today - timedelta(days=45))
    prices = [p for p in market.load(store, 'prices', since=since) if p[0] < str(today)]
    year, month = back(today.year, today.month, 1)
    months = (store.meta('monthly_revenue') or {}).get('months', {})
    if key(year, month) not in months:
        raise RuntimeError(f'revenue for {key(year, month)} not synced')
    scored = sorted(((surprise(months, year, month, s), s) for s in universe(prices)),
                    key=lambda x: (x[0] is not None, x[0] or 0), reverse=True)
    last = {}
    for _, table in prices:
        for sym, bar in table.items():
            if bar and bar[3]:
                last[sym] = bar[3]
    picks = [{'symbol': s, 'sur': round(v, 3), 'close': last[s], 'cap': tick(last[s] * (1 + ENTRY_CAP))}
             for v, s in scored[:TOP] if v is not None]
    if len(picks) < TOP:
        raise RuntimeError(f'only {len(picks)} ranked companies')
    names = {i['symbol']: i.get('name', i['symbol']) for i in store.instruments()}
    out = {'day': str(today), 'month': key(year, month), 'planned_at': now.isoformat(),
           'version': VERSION, 'picks': picks, 'names': {p['symbol']: names.get(p['symbol'], p['symbol']) for p in picks}}
    store.set_meta('revenue_plan', out)
    return {'status': 'planned', **out}


def tick(price):
    """Down to a price the exchange accepts (stock_radar.swing.tick, kept here so the module stands alone)."""
    from .swing import tick as swing_tick
    return swing_tick(price)


def entry_fill(bar, cap):
    """The rebalance-day buy at limit `cap`: the open if it is at or under the cap, the cap if the low
    traded through it, else None. A plan without a cap (revenue-surprise-v1) buys at the open."""
    open_, low = bar[0], bar[2]
    if cap is None or open_ <= cap:
        return open_
    return cap if low is not None and low <= cap * THROUGH else None


def stop_hit(bar, stop):
    """The price a stop sells at today, or None: the open when it opened through it, else the stop."""
    open_, low = bar[0], bar[2]
    if open_ <= stop:
        return open_
    return stop if low is not None and low <= stop else None


def apply_actions(book, day, actions):
    """Restate every position held into a split or capital reduction on `day` (paper.Book.restate)."""
    for symbol, position in list(book.positions.items()):
        for when, ratio in actions.get(symbol, []):
            if when == day and position['entry_day'] < day:
                book.restate(symbol, when, ratio)


# --- the account --------------------------------------------------------------------------------------
def load_book(store):
    meta = store.meta('revenue_account')
    if not meta:
        return None
    return paper.Book(meta['cash'], starting_cash=meta['starting_cash'], positions=meta['positions'],
                      pending=meta.get('pending'), trades=meta.get('trades'), closed=meta.get('closed'),
                      started_day=meta['started_day'])


def save_book(store, book):
    store.set_meta('revenue_account', {'cash': book.cash, 'starting_cash': book.starting_cash,
                                       'positions': book.positions, 'pending': book.pending,
                                       'trades': book.trades, 'closed': book.closed,
                                       'started_day': book.started_day, 'version': VERSION})


def tradable(plan_, day):
    """The plan for `day`, if it was written before that day's open."""
    if not plan_ or plan_.get('day') != day:
        return None
    at = datetime.fromisoformat(plan_['planned_at']).astimezone(TW)
    return plan_ if str(at.date()) == day and at.hour * 60 + at.minute < DEADLINE_MINUTE else None


def stops(book, day, bars, actions, symbols, out):
    for symbol in symbols:
        position = book.positions.get(symbol)
        bar = bars.get(symbol)
        stop = position and position.get('stop')
        if stop is None or not (bar and bar[0]):
            continue
        price = stop_hit(bar, stop)
        if price is None:
            continue
        record = book.sell(symbol, price, day, f'{day}T13:30:00+08:00', 'stop')
        out['stopped'].append({'symbol': symbol, 'name': record['name'], 'price': price,
                               'profit': record['profit'], 'return_pct': record['return_pct']})


def advance(book, day, bars, plan_, names, actions=None):
    actions = actions or {}
    out = {'day': day, 'sold': [], 'bought': [], 'kept': [], 'missing': [], 'stopped': [], 'refused': []}
    book.settle(day)
    apply_actions(book, day, actions)
    at = f'{day}T09:00:00+08:00'
    held_before = None
    if plan_:
        target = [p['symbol'] for p in plan_['picks']]
        for symbol in [s for s in book.positions if s not in target]:
            bar = bars.get(symbol)
            if not (bar and bar[0]):
                out['missing'].append(symbol)   # no open today: held, sold at the next rebalance
                continue
            record = book.sell(symbol, bar[0], day, at, 'rebalance')
            out['sold'].append({'symbol': symbol, 'name': record['name'], 'profit': record['profit'],
                                'return_pct': record['return_pct']})
        out['kept'] = [s for s in target if s in book.positions]
        held_before = list(book.positions)
        stops(book, day, bars, actions, held_before, out)
        budget = book.equity() / TOP
        caps = {p['symbol']: p.get('cap') for p in plan_['picks']}
        for symbol in [s for s in target if s not in book.positions and s not in held_before]:
            bar = bars.get(symbol)
            if not (bar and bar[0]):
                out['missing'].append(symbol)
                continue
            price = entry_fill(bar, caps.get(symbol))
            if price is None:
                out['refused'].append({'symbol': symbol, 'name': names.get(symbol, symbol),
                                       'open': bar[0], 'cap': caps.get(symbol)})
                continue
            # The fee is 0.1425% with a NT$1 floor on an odd-lot order: leave room for both.
            shares = int((min(budget, book.available()) - 25) / (price * 1.0015))
            if shares <= 0:
                out['missing'].append(symbol)
                continue
            stop = tick(price * (1 - STOP))
            book.buy(symbol, names.get(symbol, symbol), 'stock', shares, price, day, at,
                     plan={'version': VERSION, 'month': plan_['month'], 'stop': stop, 'cap': caps.get(symbol),
                           'sur': next(p['sur'] for p in plan_['picks'] if p['symbol'] == symbol)})
            out['bought'].append({'symbol': symbol, 'name': names.get(symbol, symbol), 'shares': shares,
                                  'price': price, 'stop': stop})
        # Bought today: a low under the stop the same day sells it (when it came first cannot be known).
        stops(book, day, bars, actions, [b['symbol'] for b in out['bought']], out)
    else:
        stops(book, day, bars, actions, list(book.positions), out)
    out['stale'] = book.mark(bars, day)
    return out


def run(store, now):
    """Advance the account through every stored session it has not processed. Idempotent per day."""
    schedule = store.meta('trading_calendar')
    today = str(last_completed_day(now, schedule))
    state = store.meta('revenue_runner') or {}
    last = state.get('last_day')
    if last and last >= today:
        return {'status': 'already_done', 'day': today}
    raw = market.load(store, 'prices', market.SCAN_DAYS)
    actions = market.corporate_actions(raw)
    prices = raw   # as filed: fills and stops are prices the exchange printed; apply_actions restates holdings
    pending = [(d, t) for d, t in prices if (not last or d > last) and d <= today]
    if not last:
        pending = pending[-1:]   # a new account starts on its first evening, not in the stored past
    if not pending:
        return {'status': 'no_bars', 'day': today}
    book = load_book(store) or paper.Book(STARTING_CASH, started_day=pending[0][0])
    names = {i['symbol']: i.get('name', i['symbol']) for i in store.instruments()}
    plan_ = store.meta('revenue_plan') or {}
    steps = []
    for day, bars in pending:
        p = tradable(plan_, day)
        if not p and rebalance_day(date.fromisoformat(day), schedule):
            # No list written before the open: the month is sat out, never entered late.
            book.settle(day)
            apply_actions(book, day, actions)
            step = {'day': day, 'sold': [], 'bought': [], 'kept': [], 'missing': [], 'stale': [],
                    'stopped': [], 'refused': [], 'late_plan': True}
            stops(book, day, bars, actions, list(book.positions), step)
            book.mark(bars, day)
            steps.append(step)
            continue
        steps.append(advance(book, day, bars, p, names, actions))
    save_book(store, book)
    store.set_meta('revenue_runner', {'at': now.isoformat(), 'last_day': pending[-1][0], 'version': VERSION})
    swing = store.meta('paper_performance') or {}
    holdings = [{'symbol': s, 'name': p['name'], 'stop': p.get('stop'), 'entry': p['entry']}
                for s, p in sorted(book.positions.items())]
    return {'status': 'ok', 'day': pending[-1][0], 'steps': steps, 'performance': paper.performance(book),
            'holdings': holdings,
            'swing_return_pct': swing.get('total_return_pct') if swing.get('day') == pending[-1][0] else None,
            'next_rebalance': next_rebalance(pending[-1][0], schedule)}


def next_rebalance(day, schedule):
    cursor = date.fromisoformat(day) + timedelta(days=1)
    for _ in range(62):
        try:
            if rebalance_day(cursor, schedule):
                return str(cursor)
        except ValueError:
            return None
        cursor += timedelta(days=1)
    return None


def morning_lines(plan_, day, room):
    """The rebalance-morning block of the pre-open message: each name's buy limit, within `room` characters."""
    p = tradable(plan_, day)
    if not p or not all(x.get('cap') for x in p['picks']):
        return []
    head = (f"📊 營收驚喜帳戶今天換股（{p['month']} 營收）：{len(p['picks'])} 檔各掛「昨收 +6%」限價買，"
            f"開盤價在掛價以下就以開盤價成交；成交後停損設在成交價 −15%，下月換股日掉出名單就賣。")
    names = p.get('names') or {}
    items, used = [], len(head) + 10
    for x in p['picks']:
        item = f"{names.get(x['symbol'], x['symbol'])} {x['cap']:g}"
        if used + len(item) + 1 > room:
            items.append(f"等 {len(p['picks'])} 檔（全名單見收盤報告）")
            break
        items.append(item)
        used += len(item) + 1
    return ['', head, '掛價：' + '、'.join(items)]


def text(result):
    if result['status'] != 'ok':
        return None
    p = result['performance']
    lines = [f"營收驚喜帳戶（並行測試，起始 {p['starting_cash']:,.0f} 元）：淨值 {p['net_equity']:,.0f} 元"
             f"（{p['total_return_pct']:+.2f}%），持股 {p['open_positions']} 檔"]
    if result.get('swing_return_pct') is not None:
        lines[-1] += f"；同期波段帳戶 {result['swing_return_pct']:+.2f}%"
    for step in result['steps']:
        if step.get('late_plan'):
            lines.append(f"{step['day']} 是換股日，但選股名單沒有在開盤前產生，本月不換股（不追價）。")
        if step['bought'] or step['sold'] or step.get('refused'):
            lines.append(f"{step['day']} 換股：賣出 {len(step['sold'])} 檔、買進 {len(step['bought'])} 檔、"
                         f"續抱 {len(step['kept'])} 檔（限價昨收 +6%，開盤價在其下即以開盤價成交）")
            if step['bought']:
                lines.append('新買進（成交價／停損）：' + '、'.join(
                    f"{b['name']} {b['price']:g}／{b['stop']:g}" if b.get('stop') else b['name'] for b in step['bought']))
            if step.get('refused'):
                lines.append('開盤跳空超過 6% 沒買：' + '、'.join(
                    f"{r['name']}（開 {r['open']:g}＞掛 {r['cap']:g}）" for r in step['refused']) + '，該檔本月空著。')
        for x in step.get('stopped') or []:
            lines.append(f"{step['day']} 停損賣出 {x['name']} {x['price']:g}（{x['return_pct']:+.1f}%），"
                         f"本月空著到下次換股。")
    held = result.get('holdings') or []
    if held and not any(step['bought'] for step in result['steps']):   # a buying day lists them above
        lines.append('持股停損價：' + '、'.join(f"{h['name']} {h['stop']:g}" for h in held if h.get('stop')))
    if p['open_positions'] == 0 and result.get('next_rebalance'):
        lines.append(f"第一次建倉：{result['next_rebalance']} 開盤（每月 10 日營收公布完後的第一個交易日）。")
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=['sync', 'plan', 'run'])
    ap.add_argument('--db', type=Path, required=True)
    ap.add_argument('--out', type=Path)
    a = ap.parse_args(argv)
    s = Store(a.db)
    try:
        now = datetime.now(TW)
        if a.action == 'sync':
            out = sync(s, now)
        elif a.action == 'plan':
            out = plan(s, now)
        else:
            out = run(s, now)
            if a.out:
                atomic_json(a.out, {'generated_at': now.isoformat(), 'day': out['day'], 'status': out['status'],
                                    'text': text(out), 'performance': out.get('performance')})
        print(json.dumps({k: v for k, v in out.items() if k not in ('steps', 'picks')}, ensure_ascii=False))
    finally:
        s.close()


if __name__ == '__main__':
    main()
