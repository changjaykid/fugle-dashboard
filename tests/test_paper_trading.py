import unittest
from stock_radar import costs, paper

DAY, AT = '2026-04-01', '2026-04-01T13:30:00+08:00'


class CostTests(unittest.TestCase):
    def test_fee_floor_decides_small_orders(self):
        # The floor, not the rate, is what a small order pays, and it is why MIN_ORDER_VALUE exists.
        self.assertEqual(costs.fee(5000), 20.0)
        self.assertEqual(costs.fee(100000), float(int(100000 * 0.001425)))
        self.assertAlmostEqual(costs.rate_at(5000), (20 * 2 + 15) / 5000 * 100, places=3)
        self.assertGreater(costs.rate_at(5000), costs.rate_at(50000))
        self.assertAlmostEqual(costs.MIN_ORDER_VALUE, 20 / 0.001425, places=1)

    def test_a_position_above_one_lot_is_two_orders_and_pays_two_floors(self):
        # Round lots and odd lots trade in separate books, so 2,034 shares is 2,000 + 34.
        self.assertEqual(costs.order_split(2034), [2000, 34])
        self.assertEqual(costs.order_split(1000), [1000])
        self.assertEqual(costs.order_split(34), [34])
        self.assertEqual(costs.order_type(2034), 'mixed')
        self.assertEqual(costs.order_type(2000), 'lot')
        self.assertEqual(costs.order_type(34), 'odd_lot')
        # Fugle charges NT$20 a round-lot order and NT$1 an odd-lot order, so the 34-share tail costs
        # NT$1, not another NT$20. That difference is why the account can hold twenty names: the
        # fee-efficient minimum order falls from NT$14,035 to NT$702.
        self.assertEqual(costs.fee_for(2034, 10), costs.fee(20000, floor=costs.FEE_FLOOR) + 1.0)
        self.assertAlmostEqual(costs.MIN_ODD_ORDER_VALUE, 1 / 0.001425, places=1)
        # An odd-lot position of NT$5,000 pays its rate, not a floor.
        self.assertEqual(costs.fee_for(100, 50), float(int(5000 * 0.001425)))
        self.assertLess(costs.rate_at(5000, 'stock', shares=100), 0.7)

    def test_tax_is_sell_side_only_and_lower_for_etfs(self):
        self.assertEqual(costs.buy_cost(1000, 50)['tax'], 0.0)
        self.assertEqual(costs.sell_cost(1000, 50, 'stock')['tax'], float(int(50000 * 0.003)))
        self.assertEqual(costs.sell_cost(1000, 50, 'etf_equity')['tax'], float(int(50000 * 0.001)))
        with self.assertRaises(ValueError):
            costs.sell_cost(1000, 50, 'futures')

    def test_round_trip_return_is_on_cash_not_on_price(self):
        trip = costs.round_trip(1000, 50, 50, 'stock')
        self.assertEqual(trip['gross_pct'], 0.0)
        self.assertLess(trip['return_pct'], 0)        # flat price still loses the costs
        self.assertLess(trip['profit'], 0)
        up = costs.round_trip(1000, 50, 55, 'stock')
        self.assertLess(up['return_pct'], up['gross_pct'])


class BookTests(unittest.TestCase):
    def book(self):
        return paper.Book(100000, started_day=DAY)

    def test_cash_fees_and_the_odd_lot_label(self):
        b = self.book()
        b.buy('2330', '台積電', 'stock', 30, 600, DAY, AT)
        charge = costs.buy_cost(30, 600)
        self.assertAlmostEqual(b.available(), 100000 - charge['cash'])
        self.assertEqual(b.positions['2330']['order_type'], 'odd_lot')
        b.buy('1234', '整股', 'stock', 1000, 20, DAY, AT)
        self.assertEqual(b.positions['1234']['order_type'], 'lot')
        with self.assertRaises(ValueError):
            b.buy('2330', '台積電', 'stock', 10, 600, DAY, AT)

    def test_net_equity_subtracts_the_cost_of_getting_out(self):
        b = self.book()
        b.buy('2330', '台積電', 'stock', 30, 600, DAY, AT)
        b.mark({'2330': (600, 610, 595, 605)}, DAY)
        self.assertLess(b.net_equity(), b.equity())
        self.assertAlmostEqual(b.net_equity(),
                               round(b.available() + costs.sell_cost(30, 605, 'stock')['cash'], 2))

    def test_a_symbol_without_a_bar_keeps_its_mark_and_is_reported(self):
        b = self.book()
        b.buy('2330', '台積電', 'stock', 30, 600, DAY, AT)
        stale = b.mark({}, '2026-04-02')
        self.assertEqual(stale, ['2330'])
        self.assertEqual(b.positions['2330']['mark'], 600)
        self.assertEqual(b.positions['2330']['mark_day'], DAY)

    def test_the_best_close_seen_while_held_is_kept(self):
        b = self.book()
        b.buy('2330', '台積電', 'stock', 30, 600, DAY, AT)
        for close in (580, 660, 610):
            b.mark({'2330': (600, 700, 500, close)}, '2026-04-02')
        self.assertEqual(b.sell('2330', 610, '2026-04-03', AT, 'rebalance')['peak'], 660)

    def test_performance_counts_a_flat_round_trip_as_a_loss(self):
        b = self.book()
        b.buy('2330', '台積電', 'stock', 30, 600, DAY, AT)
        b.sell('2330', 600, DAY, AT, 'time')
        p = paper.performance(b)
        self.assertEqual(p['closed_trades'], 1)
        self.assertEqual(p['wins'], 0)
        self.assertLess(p['realised_profit'], 0)
        self.assertGreater(p['fees_and_tax'], 0)
        self.assertEqual(p['exit_reasons'], {'time': 1})
