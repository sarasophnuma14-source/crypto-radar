import unittest

from market_radar.alerts.indicator import IndicatorAlertService
from market_radar.persistence.store import AuditStore
from market_radar.strategies.ema20_retest import Signal


def signal(direction="LONG", stop=98.0):
    return Signal("BTCUSDT:" + direction + ":123", "BTCUSDT", direction, 100.0, 2.0,
                  101.0, 123, 99.0, 456, 102.0, 456, stop, "retest_ema20_rejection")


class IndicatorAlertTests(unittest.TestCase):
    def test_publishes_read_only_plan_and_2r_target(self):
        store = AuditStore()
        sent = []
        service = IndicatorAlertService(store, sent.append, rr=2.0)
        alert = service.publish(signal(), 100.0)
        self.assertEqual(alert.target, 104.0)
        self.assertEqual(alert.rr, 2.0)
        self.assertEqual(store.get_signal(alert.signal_id)["status"].value, "ALERTED")
        self.assertEqual(len(sent), 1)
        events = store.events(alert.signal_id)
        self.assertTrue(any(e["type"] == "INDICATOR_ALERT_PUBLISHED" and
                            e["payload"]["orders_sent"] is False for e in events))
        store.close()

    def test_duplicate_signal_is_not_notified_twice(self):
        store = AuditStore()
        sent = []
        service = IndicatorAlertService(store, sent.append)
        service.publish(signal(), 100.0)
        self.assertIsNone(service.publish(signal(), 100.0))
        self.assertEqual(len(sent), 1)
        store.close()

    def test_wrong_side_stop_is_rejected(self):
        store = AuditStore()
        sent = []
        service = IndicatorAlertService(store, sent.append)
        self.assertIsNone(service.publish(signal(stop=102.0), 100.0))
        self.assertEqual(sent, [])
        store.close()

    def test_short_target_is_two_r_below_entry(self):
        store = AuditStore()
        alert = IndicatorAlertService(store).publish(signal("SHORT", 102.0), 100.0)
        self.assertEqual(alert.target, 96.0)
        store.close()


if __name__ == "__main__":
    unittest.main()
