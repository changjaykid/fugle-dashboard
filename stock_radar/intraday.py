"""Intraday re-check of the stops the accounts hold. No LLM.

During the session TWSE's free feed carries real traded prices, so this runs on mis.twse.com.tw and never
spends Fugle quota or tokens. It watches one thing: a held name falling through its stop (revenue_book.STOP).
Each is said once a day, and counts as said only when the message went out.
"""
import argparse,json
from datetime import datetime
from pathlib import Path
from .domain import TW,positive
from .store import Store
from . import revenue_book

def watched(s):
    """{symbol: (stop, name)}: every holding that is not already being sold at today's open."""
    out={}
    for account in revenue_book.ACCOUNTS:
        book=revenue_book.load_book(s,account)
        leaving={x['symbol'] for x in (revenue_book.orders(s,account) or {}).get('sells',[])}
        for sym,p in (book.positions if book else {}).items():
            if sym not in leaving:out[sym]=(p['stop'],p['name'])
    return out

def quoted(s):
    """What the pre-open quotes are fetched for: today's buys first, then the holdings."""
    buys=[p['symbol'] for a in revenue_book.ACCOUNTS for p in (revenue_book.orders(s,a) or {}).get('buys',[])]
    return list(dict.fromkeys(buys+list(watched(s))))

def state(s,quotes):
    events=[]
    for sym,(stop,name) in watched(s).items():
        price=positive((quotes.get(sym) or {}).get('price'))
        if price and price<=stop:events.append({'symbol':sym,'name':name,'price':price,'stop':stop})
    return events

def told(s,now):
    return (s.meta('intraday_seen') or {}).get(str(now.date()),[])

def tell(s,events,now):
    s.set_meta('intraday_seen',{str(now.date()):sorted({*told(s,now),*(e['symbol'] for e in events)})})

def text(events,now):
    return '\n'.join([f"【股票 模擬】盤中 {now:%H:%M}"]+[
        f"・{e['name']} {e['symbol']} 跌破停損（現價 {e['price']:g}，停損 {e['stop']:g}）" for e in events])

def run(s,now,send=False,fetch=None):
    from .calendar import is_trading_day
    if not is_trading_day(now.date(),s.meta('trading_calendar') or {}):return {'status':'closed'}
    symbols=list(watched(s))
    if not symbols:return {'status':'nothing_held'}
    if fetch is None:
        from .quotes import fetch_quotes
        by_symbol={i['symbol']:i for i in s.instruments()}
        fetch=lambda: fetch_quotes([by_symbol[x] for x in symbols if x in by_symbol])
    quotes=fetch()
    seen=told(s,now);events=[e for e in state(s,quotes) if e['symbol'] not in seen]
    if not events:return {'status':'quiet','checked':len(quotes)}
    body=text(events,now)
    if send:
        from .cli import _bot_token,_send_with_outbox
        from .discord import channel_for
        result=_send_with_outbox(s,_bot_token(),body,channel=channel_for('alert'),now=now,max_attempts=1)
        tell(s,events,now)      # a send that failed has raised, and the next round says it again
        return {'status':result.get('status'),'events':len(events)}
    return {'status':'built','events':len(events),'text':body}

def main():
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,required=True);p.add_argument('--send',action='store_true')
    a=p.parse_args();s=Store(a.db)
    try:
        out=run(s,datetime.now(TW),a.send)
        print(out.get('text') or json.dumps(out,ensure_ascii=False))
    finally:s.close()
if __name__=='__main__':main()
