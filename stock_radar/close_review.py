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


def revenue_texts(day, folder=None):
    """What each revenue account (revenue_book) has to say for `day`."""
    folder = folder or (Path.home() / 'kid-agent-data/stock-radar')
    try:
        body = json.loads((folder / 'revenue-latest.json').read_text())
    except (ValueError, OSError):
        return []
    return [a['text'] for a in body.get('accounts', {}).values()] if body.get('day') == day else []


def market_line(scan):
    """Whether the rules may buy at all, when they may not: on such a day an idle account is not a fault."""
    return ['大盤還弱，波段先不買進'] if scan and scan.get('market_open') is False else []


def messages(day, account, revenue=(), scan=None):
    """The day in as few messages as fit: Discord takes 1900 characters, and on a rebalance day each revenue
    account lists what it bought."""
    out = ['\n'.join([f'【股票 模擬】{day[5:]}', account or '⚠️ 波段帳戶今天還沒結算完成', *market_line(scan)])]
    for part in revenue:
        if len(out[-1]) + 1 + len(part) <= LIMIT:
            out[-1] += '\n' + part
        else:
            out.append(part[:LIMIT])
    return out


def run(s, now, send=False, folder=None):
    day = str(last_completed_day(now, s.meta('trading_calendar')))
    account = paper_text(day, folder)
    bodies = messages(day, account, revenue_texts(day, folder), s.meta('daily_scan'))
    s.set_meta('close_review', {'at': now.isoformat(), 'day': day, 'account': account is not None})
    if send:
        from .cli import _bot_token, _send_with_outbox
        from .discord import channel_for
        status = [_send_with_outbox(s, _bot_token(), b, channel=channel_for('review'), now=now, max_attempts=1)
                  .get('status') for b in bodies]
        return {'status': status[0] if len(status) == 1 else status, 'day': day}
    return {'status': 'built', 'day': day, 'messages': bodies}


def main():
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,required=True);p.add_argument('--send',action='store_true')
    a=p.parse_args();s=Store(a.db)
    try:
        out=run(s,datetime.now(TW),a.send)
        print('\n\n'.join(out['messages']) if out['status']=='built' else json.dumps(out,ensure_ascii=False))
    finally:s.close()
if __name__=='__main__':main()
