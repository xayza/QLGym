"""Vòng rà soát 2: nhật ký thao tác ghi lại hành động hằng ngày + PT không xem được công nợ."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db


def audit_actions(conn):
    rows = conn.execute("SELECT action, detail FROM audit_logs ORDER BY id").fetchall()
    return [(row["action"], row["detail"]) for row in rows]


class Audit2Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
    def test_audit_records_daily_staff_actions(self):
        member = services.create_member(self.conn, {"full_name": "Ghi Nhật Ký", "phone": "0900000901"}, created_by=1)
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}, created_by=1
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000}, received_by=1)
        product = services.create_product(self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5})
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1, "member_id": member["id"]}, user_id=1)
        visit = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"}, user_id=1)
        services.check_out(self.conn, visit["id"], user_id=1)
        actions = [a for a, _ in audit_actions(self.conn)]
        for expected in ("create_member", "create_subscription", "record_payment", "create_sale", "check_in", "check_out"):
            self.assertIn(expected, actions, f"thiếu nhật ký {expected}: {actions}")

    def test_audit_skips_automatic_face_scans(self):
        member = services.create_member(self.conn, {"full_name": "Quét Mặt", "phone": "0900000902"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        before = len(audit_actions(self.conn))
        services.face_scan(self.conn, {"external_member_id": member["code"]})
        after = [a for a, _ in audit_actions(self.conn)]
        self.assertEqual(len(after), before, f"quét mặt tự động không được ghi nhật ký: {after}")

    def test_trainer_member_list_hides_debt(self):
        member = services.create_member(self.conn, {"full_name": "Nợ Nần", "phone": "0900000903"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        rows = services.list_members(self.conn, "")
        target = next((m for m in rows if m["id"] == member["id"]), None)
        self.assertIsNotNone(target)
        self.assertEqual(target["debt_vnd"], 300000)
        stripped = services.strip_member_list_financials(rows, "trainer")
        hidden = next((m for m in stripped if m["id"] == member["id"]), None)
        self.assertEqual(hidden["debt_vnd"], 0)
        kept = services.strip_member_list_financials(rows, "admin")
        self.assertEqual(next((m for m in kept if m["id"] == member["id"]), None)["debt_vnd"], 300000)

    def test_trainer_member_detail_hides_money(self):
        member = services.create_member(self.conn, {"full_name": "Chi Tiết", "phone": "0900000904"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000}, received_by=1)
        detail = services.member_detail(self.conn, member["id"])
        self.assertTrue(detail["invoices"])
        self.assertTrue(detail["payments"])
        stripped = services.strip_member_detail_financials(detail, "trainer")
        self.assertEqual(stripped["invoices"], [])
        self.assertEqual(stripped["payments"], [])
        self.assertEqual(stripped["sales"], [])
        self.assertTrue(stripped["checkins"] is not None)
        kept = services.strip_member_detail_financials(detail, "staff")
        self.assertTrue(kept["invoices"])
