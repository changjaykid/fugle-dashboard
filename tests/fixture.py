"""A stock store with a year of quiet sessions, so an account can be planned and settled without a network."""
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from stock_radar import revenue_book as rb
from stock_radar.domain import TW
from stock_radar.store import Store

# 2027-01: the 9th and 10th are a weekend, so the 11th (Monday) is the rebalance day.
SCHEDULE = {'closed_dates': {}, 'roc_years': [114, 115, 116]}
LISTED = [str(1940 + i) for i in range(160)]     # 2099 is the best of them, more than an account ever keeps
OTC = [str(6000 + i) for i in range(100)]


def at(day, hour, minute=0):
    return datetime.fromisoformat(f'{day}T{hour:02d}:{minute:02d}:00').replace(tzinfo=TW)


def sessions(last, count):
    out, d = [], date.fromisoformat(last)
    while len(out) < count:
        if d.weekday() < 5:
            out.append(str(d))
        d -= timedelta(days=1)
    return out[::-1]


def months_for(growth, year=2026, month=12, base=0.05, n=13):
    """That report month and twelve before it: a steady `base` growth, then each symbol's own `growth`."""
    out = {}
    for i in range(n):
        out[rb.key(*rb.back(year, month, i))] = {
            s: [100 * (1 + (g if i == 0 else base + 0.001 * i)), 100] for s, g in growth.items()}
    return out


class Fixture(unittest.TestCase):
    """Every close 100 (over the counter 50); the higher the code, the larger the revenue surprise and the nearer the
    price to its high of the year: one day last spring the lower codes stood higher."""
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.store = Store(self.folder / 'r.db')
        self.addCleanup(shutil.rmtree, self.folder)
        self.addCleanup(self.store.close)
        self.store.set_meta('trading_calendar', SCHEDULE)

    def bars(self, day, table, kind='prices'):
        with self.store.transaction():
            self.store.db.execute('INSERT OR REPLACE INTO market_days VALUES(?,?,?)', (day, kind, json.dumps(table)))

    def flat(self, day, symbols=LISTED, price=100.0, kind='prices', **own):
        self.bars(day, {s: own.get('s' + s, [price, price, price, price, 1000]) for s in symbols}, kind)

    def ready(self, account=rb.LISTED, symbols=LISTED, price=100.0, last='2027-01-08', settle=True):
        """The year of sessions before `last`, the revenue tables, and the account opened on `last`'s evening."""
        for day in sessions(last, rb.HIGH_SESSIONS + 5):
            self.flat(day, symbols, price, account.prices)
        self.bars(sessions(last, 200)[0], {s: [price * (1 + 0.002 * (len(symbols) - 1 - i))] * 4 + [1000] for i, s in enumerate(symbols)},
                  account.prices)
        self.store.set_meta(account.meta('months'), {'months': months_for({s: 0.01 * i for i, s in enumerate(symbols)}),
                                                     'fetched': {}})
        self.names = {**getattr(self, 'names', {}), **{s: f'名{s}' for s in symbols}}
        self.store.upsert_instruments([{'symbol': s, 'name': n, 'kind': 'stock', 'industry_code': '半導體業',
                                        'market': 'TSE' if s in LISTED else 'OTC'} for s, n in self.names.items()])
        if settle:
            rb.run(self.store, at(last, 18), account)

    def bought(self, bar=(100.0, 101.0, 99.0, 100.0, 1000)):
        """The listed account through its first rebalance, every name with `bar` that day."""
        self.ready()
        rb.plan(self.store, at('2027-01-11', 6, 31), rb.LISTED)
        self.bars('2027-01-11', {s: list(bar) for s in LISTED})
        return rb.run(self.store, at('2027-01-11', 18), rb.LISTED)
