"""What a company does, in its own filing's words, for the stocks the page shows.

The page listed a name and a code. The user asked on 2026-10-15 to see the industry and what the
company does before deciding to buy. The industry is already on the instrument; the business line is
the 「主要經營業務」 field of the company's basic data on MOPS (公開資訊觀測站), which every listed
company files itself.

Fetched only for what the accounts hold and the first of the ranking, one request a second and MAX_FETCH a run
(the rest at the next one), and kept as the fact `profile` for ninety days, since a company's line of
business does not change week to week. A failed fetch leaves
the previous text, or none; it never blocks the night's work. A run in which every fetch failed is an error, and is said.
"""
import argparse
import html
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from .domain import TW
from .store import Store

URL = 'https://mopsov.twse.com.tw/mops/web/ajax_t05st03'
KEEP_DAYS = 90
PAUSE = 1.0
MAX_FETCH = 60   # a run is cut off at 300 seconds, and a first list can be 80 names
FIELD = re.compile(r'主要經營業務\s*</th>\s*<td[^>]*>(.*?)</td>', re.S)


def parse(page):
    """The main-business text from a t05st03 page, tidied to one line, or None."""
    match = FIELD.search(page)
    if not match:
        return None
    text = html.unescape(re.sub(r'<[^>]+>', ' ', match.group(1)))
    text = re.sub(r'\s+', ' ', text).strip(' 　')
    return text[:200] or None


def fetch(symbol, http=None):
    # requests, not urllib: from 2026-10-15 to 12-25 the system's certificate store refused this host and every fetch
    # failed, while requests brings the certificates that accept it.
    if http is None:
        import requests as http
    reply = http.post(URL, timeout=20, headers={'User-Agent': 'Mozilla/5.0 (StockRadar)'},
                      data={'encodeURIComponent': '1', 'step': '1', 'firstin': '1', 'off': '1', 'queryName': 'co_id',
                            'inpuType': 'co_id', 'TYPEK': 'all', 'co_id': symbol})
    reply.raise_for_status()
    return parse(reply.content.decode('utf-8', 'replace'))


def wanted(store):
    """Every name the accounts hold or are about to buy, then the rest of what the page calls worth buying."""
    from . import revenue_book
    symbols = []
    for account in revenue_book.ACCOUNTS:
        book = revenue_book.load_book(store, account)
        symbols += [p['symbol'] for p in (revenue_book.orders(store, account) or {}).get('buys', [])]
        symbols += list(book.positions) if book else []
    for account in revenue_book.ACCOUNTS:
        symbols += [r['symbol'] for r in (store.meta(account.meta('ranking')) or {}).get('rows', [])[:revenue_book.TOP]]
    return list(dict.fromkeys(symbols))


def refresh(store, now, fetcher=None, pause=None):
    fetcher, pause = fetcher or fetch, PAUSE if pause is None else pause
    done, failed, kept = [], [], 0
    for symbol in wanted(store):
        known = store.fact(symbol, 'profile') or {}
        at = known.get('fetched_at')
        if at and datetime.fromisoformat(at) > now - timedelta(days=KEEP_DAYS):
            kept += 1
            continue
        if len(done) + len(failed) >= MAX_FETCH:
            break
        try:
            business = fetcher(symbol)
        except Exception as error:
            failed.append(f'{symbol}:{type(error).__name__}')
            continue
        finally:
            time.sleep(pause)
        if business:
            store.set_fact(symbol, 'profile', {'business': business, 'fetched_at': now.isoformat(),
                                               'source': URL})
            done.append(symbol)
        else:
            failed.append(f'{symbol}:no_field')
    return {'status': 'ok', 'fetched': done, 'kept': kept, 'failed': failed}


def business(store, symbol):
    return (store.fact(symbol, 'profile') or {}).get('business')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db', type=Path, required=True)
    a = p.parse_args(argv)
    s = Store(a.db)
    try:
        result = refresh(s, datetime.now(TW))
        print(json.dumps(result, ensure_ascii=False))
        if result['failed'] and not result['fetched']:
            raise RuntimeError('no company profile could be fetched')
    finally:
        s.close()


if __name__ == '__main__':
    main()
