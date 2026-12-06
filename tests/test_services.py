from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_member_plan_subscription_payment_checkin_flow(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0900000001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng 12 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 12})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(subscription["sessions_total"], 12)

        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["debt_vnd"], 500000)
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 200000, "method": "cash"}, received_by=1)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["debt_vnd"], 300000)
        self.assertEqual(invoice["status"], "partial")

        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        self.assertEqual(checkin["result"], "accepted")
        updated = services.active_subscription(self.conn, member["id"])
        self.assertEqual(updated["sessions_used"], 1)
        services.check_out(self.conn, checkin["id"])

        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["active_members"], 1)
        self.assertEqual(dashboard["revenue_today_vnd"], 200000)

    def test_checkin_rejects_member_without_valid_plan(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Trần Thị B", "phone": "0900000002"})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})


if __name__ == "__main__":
    unittest.main()
