"""What the week has to teach: the risers it missed, the profit it gave back, an account that stopped working.

Part of Saturday's report (user request 2026-12-24). Read-only: it changes no rule and places no order. A riser picked
afterwards always looks like it should have been bought, so a miss is not evidence against a rule; and a losing run is
ordinary, so only results the rule's own history could not plausibly give are a warning. The lines in floors.json are
drawn in the kidaiagent repository (tools/diagnosis_floors.py stock, the arithmetic in domains/trading/diagnosis.py)
from each account's monthly results since 2013 as this service's own code would have made them. Run it again when an
account's version changes: tests/test_messages.py fails until then.
"""
import json
from pathlib import Path

from . import market, revenue_book

FLOORS = Path(__file__).with_name('floors.json')
RISERS = 3


def against(results, line):
    """The latest total against the line at that count, or None while there are too few to say."""
    results = results[-len(line):]
    limit = line[len(results) - 1] if results else None
    if limit is None:
        return None
    total = sum(results)
    return {'months': len(results), 'each': round(total / len(results), 1), 'line': round(limit / len(results), 1),
            'failing': total < limit}


def alarm(store, account, path=FLOORS):
    line = json.loads(path.read_text(encoding='utf-8'))['rules'][account.version]['floor']
    found = against(revenue_book.months_made(store.meta(account.meta('curve')) or [], account.version), line)
    if not (found and found['failing']):
        return []
    return [f"⚠️ {account.name}的選股可能失效：{found['months']} 個月平均每月 {found['each']:+.1f}%，"
            f"比歷史測試最差的範圍（{found['line']:+.1f}%）還差，要檢討"]


def kept(sold):
    """What the week's sales were worth at the best close seen while held, beside what they made."""
    best = sum((max(c['entry'], c.get('peak') or 0, c['exit']) - c['entry']) * c['shares'] for c in sold)
    return [f"賣出的股票最多曾賺 {best:,.0f} 元，實拿 {sum(c['profit'] for c in sold):+,.0f} 元"] if sold else []


def risers(store, account, book, monday):
    """The week's biggest risers among the ranked stocks, and why each was or was not held."""
    ranked = (store.meta(account.meta('ranking')) or {}).get('rows', [])
    places = {r['symbol']: (r['sur_place'], r['high_place']) for r in ranked}
    prices = market.split_adjust(market.load(store, account.prices, 15))
    before = [table for day, table in prices if day < monday]
    if not places or not before or prices[-1][0] < monday:
        return []
    names = {i['symbol']: i.get('name', i['symbol']) for i in store.instruments()}
    rose = {s: prices[-1][1][s][3] / before[-1][s][3] - 1 for s in places if s in before[-1] and s in prices[-1][1]}
    out = []
    for symbol in sorted(rose, key=lambda s: -rose[s])[:RISERS]:
        if rose[symbol] <= 0:
            break
        revenue, high = places[symbol]
        if symbol in book.positions or any(c['symbol'] == symbol and c['exit_day'] >= monday for c in book.closed):
            did = '有持有'
        else:
            did = f'沒買，營收排第 {revenue}、股價強度排第 {high}（共 {len(places)} 檔）'
        out.append(f'・{names.get(symbol, symbol)} {symbol} 漲 {rose[symbol]:.0%}：{did}')
    return out


def lines(store, account, book, monday, sold):
    """An account's lines on Saturday. A failure here must cost these lines, never the account's report."""
    try:
        found = risers(store, account, book, monday)
        return kept(sold) + (['這週漲最多的股票', *found] if found else []) + alarm(store, account)
    except Exception as error:
        return [f'⚠️ {account.name}這週的檢討沒有算出來（{type(error).__name__}）']
