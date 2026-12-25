"""The 18:00 message: each account's day, in the words revenue_book has already written for it."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from .calendar import last_completed_day
from .discord import MESSAGE_CHAR_LIMIT
from .domain import TW
from .revenue_book import ACCOUNTS
from .store import Store


def account_texts(day, folder=None):
    """What each account has to say for `day`; one that has not been settled for that day is said to be so."""
    folder = folder or (Path.home() / 'kid-agent-data/stock-radar')
    try:
        body = json.loads((folder / 'revenue-latest.json').read_text())
    except (ValueError, OSError):
        body = {}
    done = body.get('accounts', {}) if body.get('day') == day else {}
    return [done[a.key]['text'] if a.key in done else f'⚠️ {a.name}今天還沒結算完成' for a in ACCOUNTS]


def messages(day, texts):
    """The day in as few messages as fit: on a rebalance day each account lists what it bought."""
    out = [f'【股票 模擬】{day[5:]}']
    for part in texts:
        if len(out[-1]) + 1 + len(part) <= MESSAGE_CHAR_LIMIT:
            out[-1] += '\n' + part
        else:
            out.append(part[:MESSAGE_CHAR_LIMIT])
    return out


def run(s, now, send=False, folder=None):
    day = str(last_completed_day(now, s.meta('trading_calendar')))
    bodies = messages(day, account_texts(day, folder))
    s.set_meta('close_review', {'at': now.isoformat(), 'day': day})
    if send:
        from .cli import _bot_token, _send_with_outbox
        from .discord import channel_for
        status = [_send_with_outbox(s, _bot_token(), b, channel=channel_for('review'), now=now, max_attempts=1)
                  .get('status') for b in bodies]
        return {'status': status[0] if len(status) == 1 else status, 'day': day}
    return {'status': 'built', 'day': day, 'messages': bodies}


def main():
    p = argparse.ArgumentParser(); p.add_argument('--db', type=Path, required=True); p.add_argument('--send', action='store_true')
    a = p.parse_args(); s = Store(a.db)
    try:
        out = run(s, datetime.now(TW), a.send)
        print('\n\n'.join(out['messages']) if out['status'] == 'built' else json.dumps(out, ensure_ascii=False))
    finally:
        s.close()


if __name__ == '__main__':
    main()
