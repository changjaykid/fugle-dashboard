"""The 18:00 message: the simulated account's day under the one rule set it trades (swing.VERSION).

It used to lead with "今天建議 N 檔／今天沒有發出可掛價建議", graded from the valuation system's
recommendation ledger -- the method the swing rule replaced on 2026-10-13. On days the swing rule had
twenty resting orders it told the user nothing had been suggested. The account's day is the answer now,
in the words paper_runner already writes for it.
"""
import argparse,json
from datetime import datetime
from pathlib import Path
from .domain import TW
from .store import Store
from .calendar import last_completed_day


def paper_text(day, folder=None):
    """The account's own summary for `day`, or None when it has not been written for that day."""
    folder = folder or (Path.home() / 'kid-agent-data/stock-radar')
    path = folder / 'paper-latest.json'
    try:
        body = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    if body.get('day') != day or body.get('status') != 'ok' or not body.get('text'):
        return None
    return body['text']


LIMIT = 1900   # stock_radar.discord.MESSAGE_CHAR_LIMIT


def revenue_text(day, folder=None):
    """The parallel revenue-surprise account's line for `day` (revenue_book), or None."""
    folder = folder or (Path.home() / 'kid-agent-data/stock-radar')
    try:
        body = json.loads((folder / 'revenue-latest.json').read_text())
    except (ValueError, OSError):
        return None
    return body['text'] if body.get('day') == day and body.get('status') == 'ok' and body.get('text') else None


def market_line(scan):
    """Whether the rules may buy at all, when they may not: on such a day an idle account is not a fault."""
    return ['大盤還弱，波段先不買進'] if scan and scan.get('market_open') is False else []


def text(day, account, revenue=None, scan=None):
    return '\n'.join([f'【股票 模擬】{day[5:]}', account or '⚠️ 波段帳戶今天還沒結算完成',
                      *market_line(scan), *([revenue] if revenue else [])])


def run(s, now, send=False, folder=None):
    day = str(last_completed_day(now, s.meta('trading_calendar')))
    account = paper_text(day, folder)
    revenue = revenue_text(day, folder)
    body = text(day, account, revenue, s.meta('daily_scan'))
    # Discord takes one message of at most 1900 characters: the revenue account's price list goes in a
    # message of its own when both do not fit, rather than failing the day's review.
    bodies = [body] if len(body) <= LIMIT or not revenue else [text(day, account, scan=s.meta('daily_scan')), revenue[:LIMIT]]
    s.set_meta('close_review', {'at': now.isoformat(), 'day': day, 'account': account is not None})
    if send:
        from .cli import _bot_token, _send_with_outbox
        from .discord import channel_for
        status = [_send_with_outbox(s, _bot_token(), b, channel=channel_for('review'), now=now, max_attempts=1)
                  .get('status') for b in bodies]
        return {'status': status[0] if len(status) == 1 else status, 'day': day}
    return {'status': 'built', 'day': day, 'text': body, 'messages': bodies}


def main():
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,required=True);p.add_argument('--send',action='store_true')
    a=p.parse_args();s=Store(a.db)
    try:
        out=run(s,datetime.now(TW),a.send)
        print(out.get('text') or json.dumps(out,ensure_ascii=False))
    finally:s.close()
if __name__=='__main__':main()
