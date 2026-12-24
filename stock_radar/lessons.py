"""What the week has to teach: the risers it missed, the profit it gave back, a rule that stopped working.

Three lines of Saturday's report (user request 2026-12-24). Read-only: it changes no rule and places no order.
A riser picked afterwards always looks like it should have been bought, so a miss is not evidence against a rule; and
a losing run is ordinary, so only results the rule's own history could not plausibly give are a warning. The lines in
floors.json are drawn in the kidaiagent repository (tools/diagnosis_floors.py stock, the arithmetic and its accuracy in
domains/trading/diagnosis.py) from every pick since 2022-08 followed by this service's own code. Run it again when
swing.VERSION changes: tests/test_lessons.py fails until then.
"""
import json
import statistics
from pathlib import Path

from . import market, swing

FLOORS = Path(__file__).with_name('floors.json')
RISERS = 3
GATE = '大盤轉弱不買進'
# judge()'s first failed test, by how many it passed, in the reader's words.
WHY = {1: '上市太短', 2: '成交量太小', 3: '股價太低', 5: '當時還不在上升趨勢',
       6: '當時沒有明顯強過大盤', 7: '當時沒有回檔到買點', 8: '當時離月線太遠', 9: '回檔時量沒有縮', 10: '法人沒有買超',
       11: '歷史資料不足'}


# ---- a rule that stopped working ------------------------------------------------------------------------------------

def against(results, line):
    """The latest total against the line at that count, or None while there are too few to say."""
    results = results[-len(line):]
    limit = line[len(results) - 1] if results else None
    if limit is None:
        return None
    total = sum(results)
    return {'trades': len(results), 'each': round(total / len(results), 2), 'line': round(limit / len(results), 2),
            'failing': total < limit}


def outcomes(store, held_back):
    """The present rule's closed picks in percent, in the order they closed."""
    rows = [json.loads(p) for (p,) in store.db.execute('SELECT payload FROM scan_journal')]
    done = [(r['outcome']['exit_day'], r['day'], r['symbol'], r['outcome']['net_pct']) for r in rows
            if r.get('version') == swing.VERSION and bool(r.get('held_back')) == held_back
            and (r.get('outcome') or {}).get('status') == 'closed']
    return [net for *_, net in sorted(done)]


def alarms(store, path=FLOORS):
    floors, out = json.loads(path.read_text(encoding='utf-8')), []
    rule = against(outcomes(store, False), floors['rules'][swing.VERSION]['floor'])
    if rule and rule['failing']:
        out.append(f"⚠️ 波段規則可能失效：{rule['trades']} 筆平均每筆 {rule['each']:+.1f}%，比歷史測試最差的範圍（{rule['line']:+.1f}%）還差，要檢討")
    gate = against([-r for r in outcomes(store, True)], floors['refused'][GATE]['floor'])
    if gate and gate['failing']:
        out.append(f"⚠️ 「{GATE}」可能擋太嚴：擋下 {gate['trades']} 筆，買進平均每筆會賺 {-gate['each']:.1f}%，超過歷史測試的正常範圍（{-gate['line']:.1f}%），值得檢討")
    return out


# ---- the profit given back ------------------------------------------------------------------------------------------

def kept(sold):
    """What the week's sales were worth at the best price seen while held (the account keeps it), beside what they made."""
    best = sum((max(c['entry'], c.get('peak') or 0, c['exit']) - c['entry']) * c['shares'] for c in sold)
    return [f"賣出的股票最多曾賺 {best:,.0f} 元，實拿 {sum(c['profit'] for c in sold):+,.0f} 元"] if sold else []


# ---- the risers missed ----------------------------------------------------------------------------------------------

def risers(store, book, monday, prices, flows, instruments):
    """The week's biggest risers among the shares the rule may trade, and what the account did with each. The rule is
    asked on the last session before the week, when a limit for it would have been placed."""
    before = [k for k, (day, _) in enumerate(prices) if day < monday]
    if not before or prices[-1][0] < monday:
        return []
    k = before[-1]
    s, by_day = swing.SETTINGS, dict(flows)
    window = prices[max(0, k - s['min_history'] - 5):k + 1]
    read = {}
    for symbol in instruments:
        f = swing.features([t.get(symbol) for _, t in window], [by_day.get(d, {}).get(symbol) for d, _ in window])
        if f and f['dollar_volume_20'] >= s['min_dollar_volume']:
            read[symbol] = f
    if not read:
        return []
    market_60 = statistics.fmean(f['return_60'] for f in read.values())
    open_, _ = swing.market_state(window, instruments)
    last = {}
    for _, table in prices[k + 1:]:
        last.update({symbol: bar[3] for symbol, bar in table.items() if symbol in read and bar and bar[3]})
    out = []
    for symbol in sorted(last, key=lambda x: -(last[x] / read[x]['close']))[:RISERS]:
        f, rose = read[symbol], last[symbol] / read[symbol]['close'] - 1
        if rose <= 0:
            continue
        ok, _, reached = swing.judge(f, market_60)
        if symbol in book.positions or any(c['symbol'] == symbol and c['exit_day'] >= monday for c in book.closed):
            did = '有買到'
        elif ok and not open_:
            did = '符合買點，但大盤轉弱沒有買'
        elif ok:
            did = '符合買點，' + ('有掛單沒買到' if swing.follow(prices, k, symbol, swing.plan(f)['limit'])['status']
                             in ('unfilled', 'pending') else '名額給了其他股票')
        else:
            did = '沒買，' + WHY[reached]
        out.append({'symbol': symbol, 'name': instruments[symbol].get('name') or symbol, 'rose': round(rose, 4), 'did': did})
    return out


def lines(store, book, monday, sold):
    """Saturday's lines. A failure here must cost these lines, never the account's report."""
    try:
        prices = market.split_adjust(market.load(store, 'prices', market.SCAN_DAYS))
        instruments = {i['symbol']: i for i in store.instruments() if i['kind'] == 'stock'}
        found = risers(store, book, monday, prices, market.load(store, 'flows', 15), instruments) if prices else []
        return ((['這週漲最多的股票'] + [f"・{r['name']} {r['symbol']} 漲 {r['rose']:.0%}：{r['did']}" for r in found] if found else [])
                + kept(sold) + alarms(store))
    except Exception as error:
        return [f'⚠️ 這週的檢討沒有算出來（{type(error).__name__}）']
