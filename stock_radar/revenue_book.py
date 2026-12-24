"""The monthly revenue surprise, traded by two simulated accounts beside the swing account: one in listed (TWSE)
stocks (user, 2026-12-16), one in over-the-counter (TPEx) stocks (user, 2026-12-25). One set of rules; ACCOUNTS holds
what differs.

Taiwan makes every listed company publish last month's revenue by the 10th. Chen & Yu (Review of
Quantitative Finance and Accounting, 2022) find that prices drift with the revenue surprise. Measured on
TWSE-listed stocks 2021-10..2026-12 (kidaiagent tools/stock_replay/monthly_revenue.py), net of 1% for each
name changed, against the equal-weight return of the same liquid universe:

  the surprise, top 40 of the 500 most traded   +0.85% a month before 2024-04, +1.87% after
  every calendar year ahead; 8 of 9 portfolio and universe sizes ahead in both halves
  bought one session later than the rebalance open   +0.45% / +1.06%: half of it is on the first day

The over-the-counter account, replayed by this module on 2012-11..2026-12 (tools/stock_replay/old_rules.py otc), top 40
of the 300 most traded, fees and tax paid, prices only:

  to 2021-09 (years the rule was not chosen on)  +26% a year against +6% for that universe, largest fall 29%
  from 2021-10                                   +26% a year against +6%, largest fall 27%
  behind that universe in one calendar year of fifteen (2018); lost money in 2018 and 2022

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
  stop   under the fill by the account's own `stop`, tested every session; a name stopped stays in cash until the
         next rebalance. Over the counter 40%: from 10% to none the wider stop earned more before 2021-10, and 40% on
         was best after it too -- those stocks swing past 15% and come back, so the stop is only for a collapse.
         Listed 15%, measured with the cap: growth x1.59 / x2.10 against x1.63 / x1.99 held, the worst month -17.2%
         against -24.7%, the largest drawdown 27.5% against 33%. Fixed targets and trailing exits were worse.
  exit   a name that falls out of the list is sold at the next rebalance open, as before.
A split or capital reduction while held restates the position in the new shares (apply_actions), so a
1:4 split is neither a 75% fall through the stop nor a loss booked at the next rebalance.

Each account is a `paper.Book` -- the same fees, tax and odd-lot arithmetic as the swing account -- with
NT$100,000 of its own, kept in metadata so the swing account's tables are not shared. A sale's cash is
usable the same day: Taiwan settles buys and sells of the same day net at T+2, and a monthly rebalance
is exactly that. Long only: it falls with the market and is judged against it.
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
LIQUIDITY_SESSIONS = 20
HISTORY = 12
STARTING_CASH = 100000.0
KEEP_MONTHS = 15
DEADLINE_MINUTE = 9 * 60   # a plan must exist before the open it trades at
SYMBOL = re.compile(r'[1-9]\d{3}')
ENTRY_CAP = 0.06           # buy limit: the previous close +6%
THROUGH = 0.999            # a limit not at the open fills only when the low trades 0.1% through it


@dataclass(frozen=True)
class Account:
    key: str       # on the scoreboard, and the prefix of what it keeps in metadata
    name: str
    version: str
    board: str     # MOPS's name for the market
    prices: str    # the kind of market_days it trades on
    liquid: int    # its universe: this many of the most traded
    stop: float    # sell when this far under the fill

    def meta(self, what):
        return f'{self.key}_{what}'


LISTED = Account('revenue', '上市營收帳戶', 'revenue-surprise-v2', 'sii', 'prices', 500, .15)
OTC = Account('otc_revenue', '上櫃營收帳戶', 'revenue-surprise-otc-v1', 'otc', 'otc', 300, .40)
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


def sync(store, now, account, http=None, pause=2.0):
    """Hold the last fourteen months of tables. Last month's is fetched only after the 10th, when every
    company has filed, and fetched again until a copy taken after the deadline is held."""
    state = store.meta(account.meta('months')) or {'months': {}, 'fetched': {}}
    months, fetched = state.setdefault('months', {}), state.setdefault('fetched', {})
    latest = back(now.year, now.month, 1 if now.day > 10 else 2)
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


def universe(prices, size):
    """The `size` most traded ordinary shares by value over the last sessions in `prices`."""
    value = {}
    for _, table in prices[-LIQUIDITY_SESSIONS:]:
        for sym, bar in table.items():
            if SYMBOL.fullmatch(sym) and bar and bar[3]:
                value.setdefault(sym, []).append(bar[3] * (bar[4] or 0))
    ranked = sorted((s for s, v in value.items() if len(v) >= 15), key=lambda s: sum(value[s]), reverse=True)
    return ranked[:size]


def plan(store, now, account):
    """On a rebalance day before the open: rank and store tonight's target portfolio."""
    schedule = store.meta('trading_calendar')
    today = now.date()
    if not rebalance_day(today, schedule):
        return {'status': 'not_rebalance_day', 'day': str(today)}
    done = store.meta(account.meta('plan')) or {}
    if done.get('day') == str(today):
        return {'status': 'already_planned', 'day': str(today)}
    if now.hour * 60 + now.minute >= DEADLINE_MINUTE:
        return {'status': 'too_late', 'day': str(today)}
    since = str(today - timedelta(days=45))
    prices = [p for p in market.load(store, account.prices, since=since) if p[0] < str(today)]
    year, month = back(today.year, today.month, 1)
    months = (store.meta(account.meta('months')) or {}).get('months', {})
    if key(year, month) not in months:
        raise RuntimeError(f'revenue for {key(year, month)} not synced')
    scored = sorted(((surprise(months, year, month, s), s) for s in universe(prices, account.liquid)),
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
           'version': account.version, 'picks': picks, 'names': {p['symbol']: names.get(p['symbol'], p['symbol']) for p in picks}}
    store.set_meta(account.meta('plan'), out)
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
def load_book(store, account):
    meta = store.meta(account.meta('account'))
    if not meta:
        return None
    return paper.Book(meta['cash'], starting_cash=meta['starting_cash'], positions=meta['positions'],
                      pending=meta.get('pending'), trades=meta.get('trades'), closed=meta.get('closed'),
                      started_day=meta['started_day'])


def save_book(store, book, account):
    store.set_meta(account.meta('account'), {
        'cash': book.cash, 'starting_cash': book.starting_cash, 'positions': book.positions, 'pending': book.pending,
        'trades': book.trades, 'closed': book.closed, 'started_day': book.started_day, 'version': account.version})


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


def advance(account, book, day, bars, plan_, names, actions=None):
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
            stop = tick(price * (1 - account.stop))
            book.buy(symbol, names.get(symbol, symbol), 'stock', shares, price, day, at,
                     plan={'version': plan_['version'], 'month': plan_['month'], 'stop': stop, 'cap': caps.get(symbol),
                           'sur': next(p['sur'] for p in plan_['picks'] if p['symbol'] == symbol)})
            out['bought'].append({'symbol': symbol, 'name': names.get(symbol, symbol), 'shares': shares,
                                  'price': price, 'stop': stop})
        # Bought today: a low under the stop the same day sells it (when it came first cannot be known).
        stops(book, day, bars, actions, [b['symbol'] for b in out['bought']], out)
    else:
        stops(book, day, bars, actions, list(book.positions), out)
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
    raw = market.load(store, account.prices, market.SCAN_DAYS)
    actions = market.corporate_actions(raw)
    prices = raw   # as filed: fills and stops are prices the exchange printed; apply_actions restates holdings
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
    names = {i['symbol']: i.get('name', i['symbol']) for i in store.instruments()}
    plan_ = store.meta(account.meta('plan')) or {}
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
        steps.append(advance(account, book, day, bars, p, names, actions))
    save_book(store, book, account)
    store.set_meta(account.meta('runner'), {'at': now.isoformat(), 'last_day': pending[-1][0], 'version': account.version})
    holdings = [{'symbol': s, 'name': p['name'], 'stop': p.get('stop'), 'entry': p['entry']}
                for s, p in sorted(book.positions.items())]
    return {'status': 'ok', 'day': pending[-1][0], 'steps': steps, 'performance': paper.performance(book),
            'holdings': holdings,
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


def morning_lines(account, plan_, day, room):
    """An account's rebalance-morning block of the pre-open message: each name's buy limit, within `room` characters."""
    p = tradable(plan_, day)
    if not p or not all(x.get('cap') for x in p['picks']):
        return []
    head = f"{account.name}今天換股：{len(p['picks'])} 檔，開盤不超過下面的價格就買，停損設在成交價 −{account.stop:.0%}"
    names = p.get('names') or {}
    items, used = [], len(head) + 10
    for x in p['picks']:
        item = f"{names.get(x['symbol'], x['symbol'])} {x['cap']:g}"
        if used + len(item) + 1 > room:
            items.append(f"等 {len(p['picks'])} 檔（全部見收盤報告）")
            break
        items.append(item)
        used += len(item) + 1
    return [head, '、'.join(items)]


def text(result, account):
    if result['status'] != 'ok':
        return None
    p = result['performance']
    lines = [f"{account.name} {p['net_equity']:,.0f} 元（累計 {p['total_return_pct']:+.1f}%）"]
    if p['open_positions']:
        lines[0] += f"，持股 {p['open_positions']} 檔"
    elif result.get('next_rebalance'):
        lines[0] += f"，{result['next_rebalance'][5:]} 開盤開始買進"
    for step in result['steps']:
        if step.get('late_plan'):
            lines.append(f"⚠️ {step['day'][5:]} 是換股日，但選股名單沒有在開盤前產生，本月不換股")
        if step['bought'] or step['sold'] or step.get('refused'):
            lines.append(f"{step['day'][5:]} 換股：賣出 {len(step['sold'])} 檔、買進 {len(step['bought'])} 檔、續抱 {len(step['kept'])} 檔")
            if step['bought']:
                lines.append('買進（成交價／停損）：' + '、'.join(
                    f"{b['name']} {b['price']:g}／{b['stop']:g}" if b.get('stop') else b['name'] for b in step['bought']))
            if step.get('refused'):
                lines.append('開盤漲太多沒買：' + '、'.join(r['name'] for r in step['refused']))
        for x in step.get('stopped') or []:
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
