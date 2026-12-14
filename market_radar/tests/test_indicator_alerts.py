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

    def test_failed_notification_is_persisted_and_retried(self):
        store = AuditStore()
        attempts = []
        def flaky(alert):
            attempts.append(alert.signal_id)
            if len(attempts) == 1:
                raise TimeoutError("simulated Telegram timeout")
        service = IndicatorAlertService(store, flaky)
        with self.assertRaises(TimeoutError):
            service.publish(signal(), 100.0)
        record = store.get_signal(signal().signal_id)
        self.assertEqual(record["status"].value, "CLAIMED")
        self.assertEqual(record["result"]["notification"], "PENDING")
        alert = service.publish(signal(), 100.0)
        self.assertIsNotNone(alert)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(store.get_signal(alert.signal_id)["status"].value, "ALERTED")
        store.close()

    def test_retry_pending_delivers_without_duplicate_signal_callback(self):
        store = AuditStore()
        attempts = []
        def flaky(alert):
            attempts.append(alert.signal_id)
            if len(attempts) == 1:
                raise TimeoutError("simulated Telegram timeout")
        service = IndicatorAlertService(store, flaky)
        with self.assertRaises(TimeoutError):
            service.publish(signal(), 100.0)
        self.assertEqual(service.retry_pending(), 1)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(store.get_signal(signal().signal_id)["status"].value, "ALERTED")
        self.assertEqual(service.retry_pending(), 0)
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
