"""The pre-open message, system alerts, and the public closing prices the page shows. No LLM."""
import argparse,csv,io,json,math
from datetime import datetime,date
from pathlib import Path
from .domain import TW,positive,stamp
from .store import Store,atomic_json
URL='https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=open_data'
LIMIT=1900   # stock_radar.discord.MESSAGE_CHAR_LIMIT

def parse_closes(text,now):
    out={}
    for row in csv.DictReader(io.StringIO(text.lstrip('\ufeff'))):
        try:
            raw=row['日期'];d=date(int(raw[:3])+1911,int(raw[3:5]),int(raw[5:7]))
            n=float(row['收盤價'].replace(',',''))
            if d>now.date() or (d==now.date() and now.hour<14) or not math.isfinite(n) or n<=0:continue
            out[row['證券代號']]={'close':n,'trade_date':str(d),'source_url':URL,'dataset_url':'https://data.gov.tw/dataset/11549','fetched_at':now.isoformat()}
        except (KeyError,ValueError,TypeError):continue
    if not out:raise ValueError('No valid dated public closing prices')
    return out

def sync_close(s,now):
    import requests
    r=requests.get(URL,timeout=25);r.raise_for_status();rows=parse_closes(r.text,now)
    for i in s.instruments():
        if i['symbol'] in rows:s.set_fact(i['symbol'],'public_close',rows[i['symbol']])
    s.set_meta('public_close_sync',{'at':now.isoformat(),'count':len(rows)})

MAX_STOCKS=10

def todays_quote(s,symbol,now):
    """This morning's quote for symbol, or None: yesterday's price must not read as today's trial."""
    q=s.quote(symbol) or {}
    at=stamp(q.get('as_of'))
    return q if at and at.astimezone(TW).date()==now.date() else None

def scan_morning(s,now):
    """The pre-open message: today's orders from swing.py and the revenue accounts' rebalance; None on a
    morning with none. The levels come from last night's close. 08:55's trial price, synced by the 08:50
    run, says whether the limit is still below the market.

    It was sent every morning until 2026-12-24, saying at length that there was nothing to buy; the 18:00
    message says whether the market lets the rules buy, and stock_service still notices a run that never came."""
    from .daily_scan import annotate
    from .revenue_book import ACCOUNTS,morning_lines
    payload=annotate(s,s.meta('daily_scan')) or {}
    if not payload:return '【股票 模擬】⚠️ 昨晚的掃描沒有產生結果，今天沒有買點可看，請勿依此下單'
    picks=(payload.get('candidates') or []) if payload.get('market_open') else []
    lines=[f"【股票 模擬】{now:%m-%d} 今天掛單 {len(picks)} 檔（跌到掛價才買）"] if picks else [f"【股票 模擬】{now:%m-%d}"]
    for c in picks[:MAX_STOCKS]:
        size=f"，約 {c['suggested_shares']} 股 {c['suggested_amount']:,} 元" if c.get('suggested_shares') else ''
        lines.append(f"・{c['name']} {c['symbol']}：掛 {c['limit']:g}，停損 {c['stop']:g}，先看 {c['target']:g}{size}")
        q=todays_quote(s,c['symbol'],now)
        trial=positive((q or {}).get('trial_price') if (q or {}).get('is_trial') else (q or {}).get('price'))
        if trial and trial<=c['stop']:lines.append(f"　⚠️ 試撮 {trial:g} 已在停損之下，今天不買")
    if len(picks)>MAX_STOCKS:lines.append(f"另有 {len(picks)-MAX_STOCKS} 檔見網站")
    for a in ACCOUNTS:lines+=morning_lines(a,s.meta(a.meta('plan')),str(now.date()),LIMIT-len('\n'.join(lines))-1)
    return '\n'.join(lines) if len(lines)>1 else None

def main():
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,required=True);p.add_argument('--sync-close',action='store_true');p.add_argument('--send',action='store_true');p.add_argument('--scan-morning',action='store_true');p.add_argument('--out',type=Path);p.add_argument('--alert');p.add_argument('--edit-id');a=p.parse_args();now=datetime.now(TW);s=Store(a.db)
    try:
        if a.sync_close:sync_close(s,now)
        if a.alert:text=a.alert
        elif a.scan_morning:
            text=scan_morning(s,now)
            if text is None:print(json.dumps({'status':'quiet'}));return
        else:return
        if a.out:atomic_json(a.out,{'generated_at':now.isoformat(),'text':text})
        if a.send:
            from .cli import _bot_token,_send_with_outbox
            from .discord import channel_for,edit_message
            if a.edit_id:
                # One message per morning: replace it rather than posting a second, contradictory one.
                try:
                    edit_message(_bot_token(),a.edit_id,text,channel_id=channel_for('daily'))
                    print(json.dumps({'status':'edited','message_id':a.edit_id}));return
                except Exception as exc:
                    print(json.dumps({'status':'edit_failed','error_type':type(exc).__name__}))
            # The pre-open message is sent once a day by the 08:55 run and nothing else retries it,
            # so a transient Discord failure must be retried here rather than losing the whole day.
            r=_send_with_outbox(s,_bot_token(),text,channel=channel_for('alert' if a.alert else 'daily'),now=now,
                                max_attempts=1 if a.alert else 3)
            print(json.dumps(r))
        else:print(text)
    finally:s.close()
if __name__=='__main__':main()
