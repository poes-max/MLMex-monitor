import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import app


class PendingOrdersTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_path_patch = patch.object(app, "DB_PATH", self.db_path)
        self.db_path_patch.start()
        self.tokens_patch = patch.object(app, "TOKENS_PATH", Path(self.temp_dir.name) / "tokens.json")
        self.tokens_patch.start()
        self.remind_patch = patch.object(app, "REMIND_HOURS", 24)
        self.remind_patch.start()
        self.orders = []
        self.shipments = {}
        self.api_patch = patch("app.api_get", side_effect=self.api_response)
        self.api_patch.start()
        self.alert_patch = patch("app.send_alert")
        self.send_alert = self.alert_patch.start()

    def tearDown(self):
        self.alert_patch.stop()
        self.api_patch.stop()
        self.remind_patch.stop()
        self.tokens_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def api_response(self, path):
        if path == "/users/me":
            return {"id": 42}
        if path.startswith("/shipments/"):
            return {"status": self.shipments.get(path.rsplit("/", 1)[-1], "ready_to_ship")}
        return {"results": list(self.orders)}

    def add_order(self, order_id, status="paid", shipment_status="ready_to_ship", title="Producto"):
        self.orders.append({
            "id": order_id,
            "status": status,
            "shipping": {"id": f"S{order_id}"},
            "order_items": [{"item": {"title": title}, "quantity": 1}],
        })
        self.shipments[f"S{order_id}"] = shipment_status

    def test_baseline_does_not_alert(self):
        self.add_order(100)
        result = app.check_pending_orders()
        self.assertTrue(result["baseline"])
        self.assertEqual(result["alerts"], 0)
        self.assertEqual(result["pending"], 1)
        self.send_alert.assert_not_called()

    def test_new_pending_order_alerts_once(self):
        app.check_pending_orders()
        self.add_order(101, title="Producto nuevo")

        result = app.check_pending_orders()
        self.assertEqual(result["alerts"], 1)
        self.assertIn("Producto nuevo", self.send_alert.call_args.args[1])

        app.check_pending_orders()
        self.assertEqual(self.send_alert.call_count, 1)

    def test_shipped_order_does_not_alert(self):
        app.check_pending_orders()
        self.add_order(102, shipment_status="shipped")

        result = app.check_pending_orders()
        self.assertEqual(result["alerts"], 0)
        self.send_alert.assert_not_called()

    def test_pending_orders_are_grouped_in_one_alert(self):
        app.check_pending_orders()
        self.add_order(103, title="Producto A")
        self.add_order(104, title="Producto B")

        result = app.check_pending_orders()
        self.assertEqual(result["alerts"], 2)
        self.assertEqual(self.send_alert.call_count, 1)
        body = self.send_alert.call_args.args[1]
        self.assertIn("Producto A", body)
        self.assertIn("Producto B", body)

    def test_reminder_is_sent_when_order_is_still_pending(self):
        app.check_pending_orders()
        self.add_order(105)
        app.check_pending_orders()
        self.assertEqual(self.send_alert.call_count, 1)

        old = (datetime.now(timezone.utc) - timedelta(hours=25)).replace(microsecond=0).isoformat()
        connection = sqlite3.connect(self.db_path)
        connection.execute("UPDATE sales SET last_alert_at = ?", (old,))
        connection.commit()
        connection.close()

        app.check_pending_orders()
        self.assertEqual(self.send_alert.call_count, 2)

    def test_credentials_persist_between_runs(self):
        self.assertIsNone(app.load_credentials())
        app.save_credentials({"access_token": "a", "refresh_token": "r", "expires_at": 0})
        self.assertEqual(app.load_credentials()["refresh_token"], "r")


if __name__ == "__main__":
    unittest.main()
