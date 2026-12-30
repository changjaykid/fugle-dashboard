"""The stock rules: buy the companies whose revenue has just surprised and whose price is near its high.
Two simulated accounts trade them, one in listed (TWSE) and one in over-the-counter (TPEx) stocks; ACCOUNTS holds what
differs. Since 2026-12-25 they are the only stock rules: the swing rule (buy a pullback in an uptrend) lost 0.78% a
trade over 1,368 trades of 2012-2021, years it was not chosen on, and its money was divided between these two.

Taiwan makes every company publish last month's revenue by the 10th, and prices drift with the surprise (Chen & Yu,
Review of Quantitative Finance and Accounting, 2022). They also drift when the price is close to its 52-week high
(George & Hwang 2004; Hao, Chu, Ho & Ko 2016 for Taiwan). `ranking` orders the most traded stocks by the two together:

  surprise  this month's revenue over the same month last year, minus the mean of that ratio over the previous twelve
            months, over their standard deviation
  high      the last close over the highest close of the last 245 sessions, splits removed
  the place in one ranking plus the place in the other; the lowest sums come first, equal ones the more traded first

The first TOP are the target. A name already held is kept while it is still among the first `Account.keep`, so that the
fees are paid for a change of opinion and not for a change of three places.

When: the listed account looks every trading day, the one over the counter on the first trading day after the 10th; either
one also on any trading day it holds nothing, rather than waiting for that day with all its money idle. (2026-12-31: until
then both were monthly, and had stood empty since the 25th.) A year / deepest fall on any evening, 2013-04..2021-09 and
2021-10..2026-12, everything else the same:
                      listed                          over the counter
  monthly, keep 80    +25% / 28%   +29% / 38%         +33% / 31%   +30% / 40%
  daily, keep 120     +23% / 32%   +32% / 35%         +31% / 31%   +23% / 49%
  daily, keep 80      +19% / 31%   +26% / 38%         +31% / 33%   +27% / 43%
  daily, keep 60      +12% / 31%   +17% / 38%         +27% / 32%   +23% / 43%
Listed loses nothing by looking daily when it keeps to 120; over the counter it does, so that one stays monthly.

Replayed with this module's own `plan` and `advance`, 0.3% lost on every fill, fees and tax paid, prices only
(kidaiagent tools/stock_replay/live_accounts.py; the equal-weight universe made 6-7% a year in the same years; both
monthly, falls between one rebalance and another):

                      listed                     over the counter
  2013-04..2021-09    +27% a year, fall 21%      +35% a year, fall 22%
  2021-10..2026-12    +25% a year, fall 31%      +28% a year, fall 29%

The surprise alone (until 2026-12-25) made +10% / +25% and +20% / +21%. 2022 lost money in both. About 45 variants were
looked at with all years in view, so expect less than the table.

The timing is part of the rule: half of the drift is on the first day after the 10th, when the 06:30 refresh has fetched
last month's table from MOPS. The refresh ranks (`look`) and, on a day the account may change, writes the list (`plan`);
the close job of that day sells what fell out and buys what came in at that day's open (`run`). A plan written after 09:00
is not traded: it could have seen the open. The order of every ranked company is kept each time, for the page.

Prices on each name:
  entry  a limit at the previous close +6%, for that day only: it fills at the open on 99% of names and only
         refuses a gap of more than 6%. Waiting for a pullback was worse in both halves: the names that never pull back
         are the ones that rise most.
  stop   40% under the fill, tested every session; its cash waits for the next list. These stocks
         swing past 15% and come back, so the stop is only for a collapse. Listed used 15% until 2026-12-25; 40% earned
         more there before 2021-10 and as much after.
  exit   a name that falls out of the ranking is sold at the open of the next day the account changes.
A split or capital reduction while held restates the position in the new shares (apply_actions), so a 1:4 split is
neither a 75% fall through the stop nor a loss booked at the next rebalance.

Each account is a `paper.Book` kept in metadata. A sale's cash is usable the same day: Taiwan settles buys and sells of
the same day net at T+2, and a change of holdings is exactly that. Long only: it falls with the market.
"""
import argparse
import json
import re
import statistics
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .calendar import is_trading_day, last_completed_day
from .domain import TW
from .store import Store, atomic_json
from . import market, paper

URL = 'https://mopsov.twse.com.tw/nas/t21/{board}/t21sc03_{roc}_{month}_0.html'
TOP = 40
HIGH_SESSIONS = 245        # the year whose highest close the price is set against
MIN_CLOSES = 21            # fewer closes than this say nothing about a high
LIQUIDITY_SESSIONS = 20
HISTORY = 12
STARTING_CASH = 100000.0
KEEP_MONTHS = 15
DEADLINE_MINUTE = 9 * 60   # a plan must exist before the open it trades at
SYMBOL = re.compile(r'[1-9]\d{3}')
ENTRY_CAP = 0.06           # buy limit: the previous close +6%
STOP = 0.40                # sell when this far under the fill
THROUGH = 0.999            # a limit not at the open fills only when the low trades 0.1% through it


@dataclass(frozen=True)
class Account:
    key: str       # on the scoreboard, and the prefix of what it keeps in metadata
    name: str
    version: str
    board: str     # MOPS's name for the market
    prices: str    # the kind of market_days it trades on
    liquid: int    # its universe: this many of the most traded
    daily: bool    # it may change its holdings every trading day, else on the first one after the 10th
    keep: int      # a name held is kept while it is among the first this many

    def meta(self, what):
        return f'{self.key}_{what}'


LISTED = Account('revenue', '上市營收帳戶', 'revenue-strength-v2', 'sii', 'prices', 500, True, 120)
OTC = Account('otc_revenue', '上櫃營收帳戶', 'revenue-strength-otc-v1', 'otc', 'otc', 300, False, 80)
ACCOUNTS = (LISTED, OTC)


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


def fetch(account, year, month, http=None, timeout=60):
    if http is None:
        import requests as http
    resp = http.get(URL.format(board=account.board, roc=year - 1911, month=month), timeout=timeout,
                    headers={'User-Agent': 'Mozilla/5.0'})
    resp.raise_for_status()
    table = parse(resp.content)
    if len(table) < 500:
        raise ValueError(f'MOPS {account.board} revenue table {year}-{month:02d} has only {len(table)} companies')
    return table


def back(year, month, n):
    month -= n
    while month <= 0:
        year, month = year - 1, month + 12
    return year, month


def key(year, month):
    return f'{year}-{month:02d}'


def filed(day):
    """The latest month every company has reported by `day`: they have until the 10th."""
    return back(day.year, day.month, 1 if day.day > 10 else 2)


def sync(store, now, account, http=None, pause=2.0):
    """Hold the last fourteen months of tables. Last month's is fetched only after the 10th, when every
    company has filed, and fetched again until a copy taken after the deadline is held."""
    state = store.meta(account.meta('months')) or {'months': {}, 'fetched': {}}
    months, fetched = state.setdefault('months', {}), state.setdefault('fetched', {})
    latest = filed(now)
    wanted = [back(*latest, n) for n in range(HISTORY + 2)]
    got = []
    for y, m in wanted:
        k = key(y, m)
        complete = k in months and fetched.get(k, '') >= f'{key(*back(y, m, -1))}-11'
        if complete:
            continue
        months[k] = fetch(account, y, m, http)
        fetched[k] = now.date().isoformat()
        got.append(k)
        if pause:
            time.sleep(pause)
    for k in sorted(months)[:-KEEP_MONTHS]:
        months.pop(k, None)
        fetched.pop(k, None)
    store.set_meta(account.meta('months'), state)
    return {'status': 'ok', 'fetched': got, 'latest': key(*latest)}


def growth(months, year, month, symbol):
    """That month's revenue over the same month a year before, minus one, or None."""
    row = months.get(key(year, month), {}).get(symbol)
    return row[0] / row[1] - 1 if row and row[0] > 0 and row[1] > 0 else None


def surprise(months, year, month, symbol):
    """Standardised unexpected revenue for one report, or None without twelve clean months before it."""
    now = growth(months, year, month, symbol)
    hist = [growth(months, *back(year, month, n), symbol) for n in range(1, HISTORY + 1)]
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


def due(account, book, day, schedule):
    """Whether the account may change its holdings on `day`."""
    return is_trading_day(day, schedule) and (account.daily or not (book and book.positions) or rebalance_day(day, schedule))


def coming(day, schedule, wanted=is_trading_day):
    """The first day after `day` that is `wanted`, or None past the end of the calendar."""
    for n in range(1, 63):
        try:
            if wanted(day + timedelta(days=n), schedule):
                return day + timedelta(days=n)
        except ValueError:
            return None
    return None


def next_change(account, book, day, schedule):
    found = coming(date.fromisoformat(day), schedule, lambda d, s: due(account, book, d, s))
    return found and str(found)


def universe(prices, size):
    """The `size` most traded ordinary shares by value over the last sessions in `prices`."""
    value = {}
    for _, table in prices[-LIQUIDITY_SESSIONS:]:
        for sym, bar in table.items():
            if SYMBOL.fullmatch(sym) and bar and bar[3]:
                value.setdefault(sym, []).append(bar[3] * (bar[4] or 0))
    ranked = sorted((s for s, v in value.items() if len(v) >= 15), key=lambda s: sum(value[s]), reverse=True)
    return ranked[:size]


def ranking(prices, months, year, month, size):
    """The universe in the order it is wanted: [{'symbol', 'sur', 'high', 'sur_place', 'high_place'}]. `prices` as
    filed, up to the evening before. A company without twelve clean months of revenue is not ranked."""
    pool = universe(prices, size)
    adjusted = market.split_adjust(prices[-HIGH_SESSIONS:])
    rows = []
    for symbol in pool:
        value = surprise(months, year, month, symbol)
        closes = [bar[3] for bar in (table.get(symbol) for _, table in adjusted) if bar and bar[3]]
        if value is not None and len(closes) >= MIN_CLOSES:
            rows.append({'symbol': symbol, 'sur': value, 'high': closes[-1] / max(closes)})
    for field in ('sur', 'high'):
        for place, row in enumerate(sorted(rows, key=lambda x: -x[field]), 1):
            row[f'{field}_place'] = place
    return sorted(rows, key=lambda x: x['sur_place'] + x['high_place'])


def choose(ranked, held, keep):
    """The target: the names held that are still among the first `keep`, then the best of the rest."""
    kept = [r for r in ranked[:keep] if r['symbol'] in held][:TOP]
    return kept + [r for r in ranked if r['symbol'] not in held][:TOP - len(kept)]


def look(store, account, day, today):
    """Every ranked company in the order wanted at `day`'s open, from what is known `today`; kept for the page."""
    prices = [p for p in market.load(store, account.prices, HIGH_SESSIONS + 1) if p[0] < str(day)]
    if len(prices) < HIGH_SESSIONS:
        raise RuntimeError(f'{account.prices} holds only {len(prices)} sessions')
    year, month = filed(today)
    months = (store.meta(account.meta('months')) or {}).get('months', {})
    if key(year, month) not in months:
        raise RuntimeError(f'revenue for {key(year, month)} not synced')
    ranked = ranking(prices, months, year, month, account.liquid)
    if len(ranked) < account.keep:
        raise RuntimeError(f'only {len(ranked)} ranked companies')
    names = {i['symbol']: i.get('name', i['symbol']) for i in store.instruments()}
    last = {s: bar[3] for _, table in prices[-LIQUIDITY_SESSIONS:] for s, bar in table.items() if bar and bar[3]}
    out = {'day': str(day), 'closed': prices[-1][0], 'month': key(year, month), 'rows': [
        {'symbol': r['symbol'], 'name': names.get(r['symbol'], r['symbol']), 'close': last[r['symbol']],
         'cap': tick(last[r['symbol']] * (1 + ENTRY_CAP)), 'sur': round(r['sur'], 3), 'high': round(r['high'], 4),
         'growth': round(growth(months, year, month, r['symbol']), 4), 'sur_place': r['sur_place'],
         'high_place': r['high_place']} for r in ranked]}
    store.set_meta(account.meta('ranking'), out)
    return out


def plan(store, now, account):
    """Rank for the next open. When the account may change its holdings at it and it is still ahead today, write the list."""
    schedule = store.meta('trading_calendar')
    today = now.date()
    if (store.meta(account.meta('plan')) or {}).get('day') == str(today) and now.hour * 60 + now.minute < DEADLINE_MINUTE:
        return {'status': 'already_planned', 'day': str(today)}
    book = load_book(store, account)
    ahead = is_trading_day(today, schedule) and now.hour * 60 + now.minute < DEADLINE_MINUTE
    day = today if ahead else coming(today, schedule)
    if day is None:
        return {'status': 'calendar_ends', 'day': str(today)}
    found = look(store, account, day, today)
    if not (ahead and due(account, book, day, schedule)):
        return {'status': 'ranked', 'day': str(day)}
    held = book.positions if book else {}
    picks = [{**{k: r[k] for k in ('symbol', 'name', 'close', 'cap', 'sur', 'high', 'growth')}, 'held': r['symbol'] in held}
             for r in choose(found['rows'], held, account.keep)]
    wanted = {p['symbol'] for p in picks}
    out = {'day': str(today), 'month': found['month'], 'planned_at': now.isoformat(), 'version': account.version,
           'budget': round((book.equity() if book else STARTING_CASH) / TOP), 'picks': picks,
           'sells': [{'symbol': s, 'name': p['name']} for s, p in held.items() if s not in wanted]}
    store.set_meta(account.meta('plan'), out)
    return {'status': 'planned', **out}


# The exchanges' price grid (the same on both): under each bound, the step.
TICKS = ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1), (float('inf'), 5))


def tick(price):
    """Down to a price the exchange accepts."""
    step = next(size for bound, size in TICKS if price < bound)
    return round(int(price / step + 1e-9) * step, 2)


def entry_fill(bar, cap):
    """The buy at limit `cap`: the open if it is at or under the cap, the cap if the low
    traded through it, else None."""
    open_, low = bar[0], bar[2]
    if open_ <= cap:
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
def load_book(store, account):
    meta = store.meta(account.meta('account'))
    if not meta:
        return None
    return paper.Book(meta['cash'], starting_cash=meta['starting_cash'], positions=meta['positions'],
                      trades=meta['trades'], closed=meta['closed'], started_day=meta['started_day'])


def save_book(store, book, account):
    store.set_meta(account.meta('account'), {
        'cash': book.cash, 'starting_cash': book.starting_cash, 'positions': book.positions,
        'trades': book.trades, 'closed': book.closed, 'started_day': book.started_day, 'version': account.version})


def tradable(plan_, day):
    """The plan for `day`, if it was written before that day's open."""
    if not plan_ or plan_.get('day') != day:
        return None
    at = datetime.fromisoformat(plan_['planned_at']).astimezone(TW)
    return plan_ if str(at.date()) == day and at.hour * 60 + at.minute < DEADLINE_MINUTE else None


# What a day did, each a list: `missing` had no open, `refused` opened past the limit, one share of `too_dear` costs
# more than there was for the name.
OUTCOMES = ('sold', 'bought', 'kept', 'missing', 'stopped', 'refused', 'too_dear')


def stops(book, day, bars, symbols, out):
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


def advance(book, day, bars, plan_, actions=None):
    actions = actions or {}
    out = {'day': day, **{k: [] for k in OUTCOMES}}
    apply_actions(book, day, actions)
    at = f'{day}T09:00:00+08:00'
    if plan_:
        target = [p['symbol'] for p in plan_['picks']]
        for symbol in [s for s in book.positions if s not in target]:
            bar = bars.get(symbol)
            if not (bar and bar[0]):
                out['missing'].append({'symbol': symbol, 'name': book.positions[symbol]['name']})   # held until the next change
                continue
            record = book.sell(symbol, bar[0], day, at, 'rebalance')
            out['sold'].append({'symbol': symbol, 'name': record['name'], 'profit': record['profit'],
                                'return_pct': record['return_pct']})
        out['kept'] = [s for s in target if s in book.positions]
        held_before = list(book.positions)
        stops(book, day, bars, held_before, out)
        budget = book.equity() / TOP
        for pick in [p for p in plan_['picks'] if p['symbol'] not in book.positions and p['symbol'] not in held_before]:
            symbol, name = pick['symbol'], pick['name']
            bar = bars.get(symbol)
            if not (bar and bar[0]):
                out['missing'].append({'symbol': symbol, 'name': name})
                continue
            price = entry_fill(bar, pick['cap'])
            if price is None:
                out['refused'].append({'symbol': symbol, 'name': name, 'open': bar[0], 'cap': pick['cap']})
                continue
            # The fee is 0.1425% with a NT$1 floor on an odd-lot order: leave room for both.
            shares = int((min(budget, book.available()) - 25) / (price * 1.0015))
            if shares <= 0:
                out['too_dear'].append({'symbol': symbol, 'name': name, 'price': price})
                continue
            stop = tick(price * (1 - STOP))
            book.buy(symbol, name, 'stock', shares, price, day, at,
                     plan={'version': plan_['version'], 'month': plan_['month'], 'stop': stop, 'cap': pick['cap'],
                           'sur': pick['sur'], 'high': pick['high'], 'growth': pick['growth']})
            out['bought'].append({'symbol': symbol, 'name': name, 'shares': shares, 'price': price, 'stop': stop})
        # Bought today: a low under the stop the same day sells it (when it came first cannot be known).
        stops(book, day, bars, [b['symbol'] for b in out['bought']], out)
    else:
        stops(book, day, bars, list(book.positions), out)
    out['stale'] = book.mark(bars, day)
    return out


def run(store, now, account):
    """Advance the account through every stored session it has not processed. Idempotent per day."""
    schedule = store.meta('trading_calendar')
    today = str(last_completed_day(now, schedule))
    state = store.meta(account.meta('runner')) or {}
    last = state.get('last_day')
    if last and last >= today:
        return {'status': 'already_done', 'day': today}
    # As filed: fills and stops are prices the exchange printed; apply_actions restates holdings.
    prices = market.load(store, account.prices, market.SCAN_DAYS)
    actions = market.corporate_actions(prices)
    pending = [(d, t) for d, t in prices if (not last or d > last) and d <= today]
    if not last:
        pending = pending[-1:]   # a new account starts on its first evening, not in the stored past
    if today not in {d for d, _ in pending} and any(today in market.stored(store, a.prices) for a in ACCOUNTS):
        # The other market traded today, so this one's report is missing (on a typhoon day both are): nothing is
        # advanced, it is said tonight, and the next evening settles both days.
        raise RuntimeError(f'{account.prices} has no bars for {today}')
    if not pending:
        return {'status': 'no_bars', 'day': today}
    book = load_book(store, account) or paper.Book(STARTING_CASH, started_day=pending[0][0])
    plan_ = store.meta(account.meta('plan')) or {}
    steps, curve = [], store.meta(account.meta('curve')) or []
    # A company that moves to the other exchange while held goes on being priced, stopped and sold there.
    elsewhere = {d: t for a in ACCOUNTS if a is not account for d, t in market.load(store, a.prices, len(pending) + 1)}
    for day, bars in pending:
        bars = {**{s: elsewhere[day][s] for s in book.positions if s in elsewhere.get(day, {})}, **bars}
        p = tradable(plan_, day)
        # No list written before the open: nothing is changed that day, never late. A new account has none yet.
        late = bool(last) and not p and due(account, book, date.fromisoformat(day), schedule)
        steps.append({**advance(book, day, bars, p, actions), 'late_plan': late})
        # Each evening's worth, and the version that chose its holdings on the day it did.
        curve.append([day, book.net_equity(), account.version if p else None])
    save_book(store, book, account)
    store.set_meta(account.meta('curve'), curve)
    store.set_meta(account.meta('runner'), {'at': now.isoformat(), 'last_day': pending[-1][0], 'version': account.version})
    return {'status': 'ok', 'day': pending[-1][0], 'steps': steps, 'performance': paper.performance(book),
            'next_change': next_change(account, book, pending[-1][0], schedule)}


def orders(store, account):
    """The plan whose session has not been settled yet, or None: what is bought and sold at the coming open."""
    plan_ = store.meta(account.meta('plan')) or {}
    if not tradable(plan_, plan_.get('day')) or plan_['day'] <= (store.meta(account.meta('runner')) or {}).get('last_day', ''):
        return None
    return {**plan_, 'buys': [p for p in plan_['picks'] if not p['held']]}


def months_made(curve, version):
    """What the account made each month under `version`, in percent, oldest first: from the evening before the first list
    of one calendar month to the evening before the first of the next."""
    worth, seen = {}, set()
    for n, (day, _, v) in enumerate(curve):
        if v and n and day[:7] not in seen:
            seen.add(day[:7])
            worth[n] = curve[n - 1][1]
    marks = sorted(worth)
    return [round((worth[b] / worth[a] - 1) * 100, 2) for a, b in zip(marks, marks[1:]) if curve[a][2] == version]


def listing(items, room):
    """As many of `items` as fit in `room` characters, and how many there were when they do not."""
    out, used = [], 12
    for item in items:
        if used + len(item) + 1 > room:
            return '、'.join(out) + f'…共 {len(items)} 檔，見網站'
        out.append(item)
        used += len(item) + 1
    return '、'.join(out)


def morning_lines(account, order, room):
    """An account's block of the pre-open message, within `room` characters: what to buy, up to what price, what to sell."""
    lines = [f"{account.name}今天換股：買進 {len(order['buys'])} 檔、賣出 {len(order['sells'])} 檔、"
             f"續抱 {len(order['picks']) - len(order['buys'])} 檔"]
    if order['sells']:
        lines.append('開盤賣出：' + listing([p['name'] for p in order['sells']], room // 3))
    if order['buys']:
        lines.append(f"買進（每檔約 {order['budget']:,} 元，開盤不超過這個價才買，停損設成交價 −{STOP:.0%}）：")
        lines.append(listing([f"{p['name']} {p['cap']:g}" for p in order['buys']], room - len('\n'.join(lines))))
    return lines


def text(result, account):
    if result['status'] != 'ok':
        return None
    p = result['performance']
    lines = [f"{account.name} {p['net_equity']:,.0f} 元（累計 {p['total_return_pct']:+.1f}%）"]
    if p['open_positions']:
        lines[0] += f"，持股 {p['open_positions']} 檔"
    elif result.get('next_change'):
        lines[0] += f"，{result['next_change'][5:]} 開盤開始買進"
    for step in result['steps']:
        if step.get('late_plan'):
            lines.append(f"⚠️ {step['day'][5:]} 沒有換股：買賣名單沒有在開盤前產生，或那天沒有結算到")
        if step['bought'] or step['sold'] or step['refused'] or step['too_dear']:
            lines.append(f"{step['day'][5:]} 換股：賣出 {len(step['sold'])} 檔、買進 {len(step['bought'])} 檔、續抱 {len(step['kept'])} 檔")
            if step['bought']:
                lines.append('買進（成交價／停損）：' + '、'.join(
                    f"{b['name']} {b['price']:g}／{b['stop']:g}" for b in step['bought']))
            for field, words in (('refused', '開盤漲太多沒買'), ('too_dear', '錢不夠買一股'), ('missing', '今天沒有成交，買賣都沒做')):
                if step[field]:
                    lines.append(f"{words}：" + '、'.join(r['name'] for r in step[field]))
        for x in step['stopped']:
            lines.append(f"・停損賣出 {x['name']} {x['price']:g}（{x['return_pct']:+.1f}%）")
    return '\n'.join(lines)


def write(path, now, results):
    """The evening's words and figures by account, for close_review; a second run the same evening keeps the first's."""
    done = {a.key: r for a, r in results if r['status'] == 'ok'}
    if not done:
        return
    day = max(r['day'] for r in done.values())
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        held = {}
    accounts = held.get('accounts', {}) if held.get('day') == day else {}
    accounts.update({a.key: {'text': text(r, a), 'performance': r['performance']}
                     for a, r in results if r['status'] == 'ok' and r['day'] == day})
    atomic_json(path, {'generated_at': now.isoformat(), 'day': day, 'accounts': accounts})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=['sync', 'plan', 'run'])
    ap.add_argument('--db', type=Path, required=True)
    ap.add_argument('--out', type=Path)
    a = ap.parse_args(argv)
    s = Store(a.db)
    results, failed = [], None
    try:
        now = datetime.now(TW)
        for account in ACCOUNTS:
            try:   # one market's trouble does not stop the other's account
                out = {'sync': sync, 'plan': plan, 'run': run}[a.action](s, now, account)
            except Exception as exc:
                failed = failed or exc
                print(json.dumps({'account': account.key, 'status': 'failed', 'error_type': type(exc).__name__}))
                continue
            results.append((account, out))
            print(json.dumps({'account': account.key, **{k: v for k, v in out.items() if k not in ('steps', 'picks')}},
                             ensure_ascii=False))
        if a.out:
            write(a.out, now, results)
    finally:
        s.close()
    if failed:
        raise failed


if __name__ == '__main__':
    main()
