"""The pre-open message and system alerts. No LLM."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from . import revenue_book
from .calendar import is_trading_day
from .discord import MESSAGE_CHAR_LIMIT
from .domain import TW, positive, stamp
from .store import Store, atomic_json


def trial(s, symbol, now):
    """This morning's price for `symbol` before the open, or None: yesterday's must not read as today's."""
    q = s.quote(symbol) or {}
    at = stamp(q.get('as_of'))
    if not at or at.astimezone(TW).date() != now.date():
        return None
    return positive(q.get('trial_price') if q.get('is_trial') else q.get('price'))


def morning(s, now):
    """The pre-open message: what each account buys and sells at this open, a list that should be there and is not, and a
    holding about to open through its stop. None when there is nothing to do; stock_service still notices a run that never came."""
    day, lines = str(now.date()), []
    accounts = revenue_book.ACCOUNTS
    for n, account in enumerate(accounts):
        order, book = revenue_book.orders(s, account), revenue_book.load_book(s, account)
        order = order if order and order['day'] == day else None
        if order and (order['buys'] or order['sells']):
            room = (MESSAGE_CHAR_LIMIT - 40 - len('\n'.join(lines))) // (len(accounts) - n) - 1
            high = [p['name'] for p in order['buys'] if (trial(s, p['symbol'], now) or 0) > p['cap']]
            warned = ['⚠️ 試撮高於上限，先不買：' + revenue_book.listing(high, 200)] if high else []
            lines += revenue_book.morning_lines(account, order, room - len('\n'.join(warned))) + warned
        elif not order and revenue_book.due(account, book, now.date(), s.meta('trading_calendar')):
            lines.append(f'⚠️ {account.name}今天的買賣名單沒有產生，請勿自行下單')
        leaving = {x['symbol'] for x in order['sells']} if order else set()
        for p in (book.positions.values() if book else ()):
            price = trial(s, p['symbol'], now)
            if price and price <= p['stop'] and p['symbol'] not in leaving:
                lines.append(f"・{p['name']} {p['symbol']} 試撮 {price:g} 已跌破停損 {p['stop']:g}，開盤賣出")
    return '\n'.join([f'【股票 模擬】{now:%m-%d}', *lines])[:MESSAGE_CHAR_LIMIT] if lines else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--send', action='store_true')
    p.add_argument('--out', type=Path)
    p.add_argument('--edit-id')
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument('--morning', action='store_true')
    what.add_argument('--alert')
    a = p.parse_args()
    now = datetime.now(TW)
    s = Store(a.db)
    try:
        text = a.alert or (morning(s, now) if is_trading_day(now.date(), s.meta('trading_calendar')) else None)
        if text is None:
            print(json.dumps({'status': 'quiet'}))
            return
        if a.out:
            atomic_json(a.out, {'generated_at': now.isoformat(), 'text': text})
        if not a.send:
            print(text)
            return
        from .cli import _bot_token, _send_with_outbox
        from .discord import channel_for, edit_message
        if a.edit_id:
            # One message per morning: replace it rather than posting a second, contradictory one.
            try:
                edit_message(_bot_token(), a.edit_id, text, channel_id=channel_for('daily'))
                print(json.dumps({'status': 'edited', 'message_id': a.edit_id}))
                return
            except Exception as exc:
                print(json.dumps({'status': 'edit_failed', 'error_type': type(exc).__name__}))
        # The pre-open message is sent once a day by the 08:55 run and nothing else retries it, so a transient
        # Discord failure must be retried here rather than losing the whole day.
        print(json.dumps(_send_with_outbox(s, _bot_token(), text, channel=channel_for('alert' if a.alert else 'daily'),
                                           now=now, max_attempts=1 if a.alert else 3)))
    finally:
        s.close()


if __name__ == '__main__':
    main()
