"""A simulated account that keeps real money's constraints.

The user asked for no stories: "不要幻想、不要做假資料". So `Book` holds plain state and knows nothing about where it
came from: revenue_book loads it, advances it one day against real bars, and saves it back.

What it refuses to pretend:

  Cash is finite: a buy the account cannot pay for raises.

  Fees and transaction tax leave the account on every trade, through `costs`, and the reported return is return on cash
  deployed -- not the price move. A position's own fees are part of its result.

  Nothing is marked at a price that was not traded. Equity uses the last close on record; a symbol with no bar that day
  keeps its previous mark and is flagged, rather than being revalued by assumption.

Odd lots are first-class: `shares` is an exact count. A multiple of 1,000 is a lot order and anything else is an odd-lot
order, recorded as such on every trade so the record cannot later be mistaken for round-lot trading.
"""
import uuid

from . import costs

EXITS = {'stop': '停損', 'rebalance': '換股'}   # `reason` in the reader's words


class Book:
    def __init__(self, cash, starting_cash=None, positions=None, trades=None, closed=None,
                 started_day=None):
        self.cash = float(cash)
        self.starting_cash = float(starting_cash if starting_cash is not None else cash)
        self.positions = dict(positions or {})
        self.trades = list(trades or [])
        self.closed = list(closed or [])        # completed round trips
        self.started_day = started_day

    def available(self):
        return round(self.cash, 2)

    # --- trading -------------------------------------------------------------------------------
    def buy(self, symbol, name, kind, shares, price, day, at, plan=None):
        if symbol in self.positions:
            raise ValueError('已有持倉，不重複建立')
        charge = costs.buy_cost(shares, price)
        if charge['cash'] > self.cash:
            raise ValueError('現金不足')
        self.cash = round(self.cash - charge['cash'], 2)
        self.positions[symbol] = {
            'symbol': symbol, 'name': name, 'kind': kind, 'shares': shares, 'entry': price,
            'entry_day': day, 'entry_at': at,
            'cost_in': charge['cash'], 'entry_fee': charge['fee'],
            'stop': (plan or {}).get('stop'), 'mark': price, 'mark_day': day,
            'order_type': charge['order_type'], 'orders': charge['orders'], 'plan': plan or {}}
        self.trades.append({
            'id': uuid.uuid4().hex, 'at': at, 'day': day, 'symbol': symbol, 'name': name,
            'side': 'buy', 'shares': shares, 'price': price, 'value': charge['value'],
            'fee': charge['fee'], 'tax': 0.0, 'cash': -charge['cash'],
            'order_type': charge['order_type'], 'orders': charge['orders'],
            'stop': (plan or {}).get('stop'), 'cash_after': self.cash})
        return self.positions[symbol]

    def sell(self, symbol, price, day, at, reason):
        position = self.positions.pop(symbol)
        shares = position['shares']
        proceeds = costs.sell_cost(shares, price, position['kind'])
        trip = costs.round_trip(shares, position['entry'], price, position['kind'])
        self.cash = round(self.cash + proceeds['cash'], 2)
        record = {**position, 'exit': price, 'exit_day': day, 'exit_at': at, 'exit_reason': reason,
                  'exit_fee': proceeds['fee'], 'tax': proceeds['tax'], 'cash_out': proceeds['cash'],
                  'profit': trip['profit'], 'return_pct': trip['return_pct'],
                  'gross_pct': trip['gross_pct']}
        self.closed.append(record)
        self.trades.append({
            'id': uuid.uuid4().hex, 'at': at, 'day': day, 'symbol': symbol,
            'name': position['name'], 'side': 'sell', 'shares': shares, 'price': price,
            'value': proceeds['value'], 'fee': proceeds['fee'], 'tax': proceeds['tax'],
            'cash': proceeds['cash'], 'order_type': proceeds['order_type'],
            'orders': proceeds['orders'], 'reason': reason,
            'profit': trip['profit'], 'return_pct': trip['return_pct'],
            'cash_after': self.cash})
        return record

    def restate(self, symbol, day, ratio):
        """A split or capital reduction on `day`: the held position in the new shares. Prices (entry,
        stop, peak, mark) times the ratio, shares over it, cost unchanged. Left alone a 1:4 split
        reads as a 75% fall: it trips the stop and books a loss that never happened."""
        position = self.positions[symbol]
        position['shares'] = int(round(position['shares'] / ratio))
        for field in ('entry', 'stop', 'peak', 'mark'):
            if position.get(field) is not None:
                position[field] = round(position[field] * ratio, 4)
        position.setdefault('actions', []).append([day, ratio])

    # --- valuation -----------------------------------------------------------------------------
    def mark(self, bars, day):
        """Mark open positions to the day's close. A symbol without a bar keeps its last mark."""
        stale = []
        for symbol, position in self.positions.items():
            bar = bars.get(symbol)
            if bar and bar[3]:
                position['mark'], position['mark_day'] = bar[3], day
                position['peak'] = max(position.get('peak') or position['entry'], bar[3])
            else:
                stale.append(symbol)
        return stale

    def holdings_value(self):
        return round(sum(p['shares'] * p['mark'] for p in self.positions.values()), 2)

    def equity(self):
        """Cash and holdings at their last traded price. Before exit costs."""
        return round(self.cash + self.holdings_value(), 2)

    def net_equity(self):
        """Equity if every position were sold at its mark today, after the fees and tax that would cost.
        This is the number a person should compare against the NT$100,000 they put in."""
        after = self.cash
        for p in self.positions.values():
            after += costs.sell_cost(p['shares'], p['mark'], p['kind'])['cash']
        return round(after, 2)

    def unrealised(self):
        out = {}
        for symbol, p in self.positions.items():
            trip = costs.round_trip(p['shares'], p['entry'], p['mark'], p['kind'])
            out[symbol] = {'profit': trip['profit'], 'return_pct': trip['return_pct'],
                           'gross_pct': trip['gross_pct']}
        return out

    def realised(self):
        return round(sum(c['profit'] for c in self.closed), 2)

    def fees_paid(self):
        return round(sum(t['fee'] + t['tax'] for t in self.trades), 2)


def performance(book):
    """The numbers a person actually asks: did it make money, how often, and what did it cost."""
    closed = book.closed
    wins = [c for c in closed if c['profit'] > 0]
    losses = [c for c in closed if c['profit'] <= 0]
    equity = book.net_equity()
    out = {'starting_cash': book.starting_cash, 'net_equity': equity,
           'total_return_pct': round((equity / book.starting_cash - 1) * 100, 2),
           'realised_profit': book.realised(), 'fees_and_tax': book.fees_paid(),
           'open_positions': len(book.positions), 'closed_trades': len(closed),
           'wins': len(wins), 'losses': len(losses),
           'win_rate_pct': round(len(wins) / len(closed) * 100, 1) if closed else None,
           'cash': book.available(),
           'holdings_value': book.holdings_value()}
    if wins:
        out['average_win_pct'] = round(sum(c['return_pct'] for c in wins) / len(wins), 2)
    if losses:
        out['average_loss_pct'] = round(sum(c['return_pct'] for c in losses) / len(losses), 2)
    reasons = {}
    for c in closed:
        reasons[c['exit_reason']] = reasons.get(c['exit_reason'], 0) + 1
    out['exit_reasons'] = reasons
    return out
