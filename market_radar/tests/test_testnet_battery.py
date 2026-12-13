import os
import unittest
from decimal import Decimal as D
from unittest import mock

from market_radar.integration import testnet_battery as tb
from market_radar.paper.sim_exchange import SimExchange
from market_radar.tests.test_execution import INST, NOW


def _sim():
    ex = SimExchange(10_000.0, start_ms=NOW)
    ex.set_price("BTCUSDT", 30_000.0)
    return ex


class BatteryTests(unittest.TestCase):
    def test_no_credentials_everything_not_executed(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("BINANCE_")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("builtins.print"):
            self.assertEqual(tb.main([]), 4)

    def test_report_never_passed_by_default(self):
        r = tb._Report()
        self.assertTrue(all(v["status"] == tb.NOT_EXECUTED for v in r.rows.values()))
        self.assertEqual(r.exit_code(), 4)

    def test_environment_failure_stays_not_executed(self):
        def boom():
            raise ConnectionError("sin red")
        r = tb.run_battery(boom, lambda: [INST], mark_price=lambda s: D(30000))
        self.assertTrue(all(v["status"] == tb.NOT_EXECUTED for v in r.rows.values()))
        self.assertEqual(r.exit_code(), 4)

    def test_exchange_rejection_is_failed_not_passed(self):
        class Bad(SimExchange):
            def get_balance(self):
                raise RuntimeError("401")
        r = tb.run_battery(lambda: Bad(1.0, start_ms=NOW), lambda: [INST], mark_price=lambda s: D(30000))
        self.assertEqual(r.rows[tb.CHECKS[0]]["status"], tb.FAILED)
        self.assertEqual(r.rows[tb.CHECKS[4]]["status"], tb.NOT_EXECUTED)
        self.assertEqual(r.exit_code(), 1)

    def test_position_not_confirmed_is_not_assumed(self):
        class Ghost(SimExchange):
            def get_positions(self):
                return []
        ex = Ghost(10_000.0, start_ms=NOW); ex.set_price("BTCUSDT", 30000.0)
        r = tb.run_battery(lambda: ex, lambda: [INST], mark_price=lambda s: D(30000), sleep=lambda s: None)
        self.assertEqual(r.rows[tb.CHECKS[4]]["status"], tb.FAILED)
        self.assertEqual(r.rows[tb.CHECKS[5]]["status"], tb.NOT_EXECUTED)

    def test_logic_against_simulator_cleans_up(self):
        ex = _sim()
        r = tb.run_battery(lambda: ex, lambda: [INST], mark_price=lambda s: D(30000), sleep=lambda s: None)
        bad = {k: v for k, v in r.rows.items() if v["status"] != tb.PASSED}
        self.assertEqual(bad, {})
        self.assertEqual([p for p in ex.get_positions() if p.qty != 0], [])
        self.assertEqual(ex.get_open_orders(), [])


if __name__ == "__main__":
    unittest.main()
