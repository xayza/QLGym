"""Vòng rà soát 68 — tiền/hóa đơn sâu lần ba.

BW1 Chuyển nhượng gói đã đổi: hóa đơn chuỗi gói cũ vẫn ở người bán nên
    người mua hủy gói thì giảm nợ/hoàn tiền chạm hóa đơn người bán.
BW2 Phần giảm công nợ khi hủy gói gộp vào discount_vnd nên biên nhận/
    bảng hóa đơn báo là giảm giá khuyến mại.
BW3 Ghi chú thu tiền/danh mục chi phí/lý do hủy nhận ký tự điều khiển,
    chèn dòng nhật ký giả.
BW4 list_invoices(member_id=0) trả toàn bộ hóa đơn thay vì báo lỗi.
BW5 Xóa phiếu thu nhật ký không giữ hóa đơn/hội viên của khoản đã xóa.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit68.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member68 {self.seq}",
            "phone": f"09000068{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def subscribe(self, member, plan, start=None, pay=0):
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
            "start_date": (start or TODAY).isoformat()})
        if pay:
            invoice = self.invoice_of(sub["id"])
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": pay})
        return sub

    def invoice_of(self, subscription_id):
        return dict(self.conn.execute(
            "SELECT * FROM invoices WHERE subscription_id = ?"
            " ORDER BY id DESC LIMIT 1", (subscription_id,)).fetchone())


class TransferChainInvoiceTest(_Base):
    def test_transfer_moves_changed_chain_invoices_to_recipient(self):
        seller, buyer = self.member(), self.member()
        old = self.subscribe(seller, self.plan(1, 300000),
                             start=TODAY - timedelta(days=9))
        changed = services.change_subscription(
            self.conn, old["id"],
            {"plan_id": self.plan(3, 800000)["id"], "promotion_id": None})
        seller_debt_before = services.get_member(
            self.conn, seller["id"])["debt_vnd"]
        self.assertGreater(seller_debt_before, 0)

        services.transfer_subscription(
            self.conn, changed["id"], {"to_member_id": buyer["id"]})

        # Toàn bộ công nợ chuỗi đổi gói đi theo gói sang người nhận:
        # người bán không còn nợ của gói đã chuyển, người mua gánh đủ.
        self.assertEqual(
            services.get_member(self.conn, seller["id"])["debt_vnd"], 0)
        self.assertEqual(
            services.get_member(self.conn, buyer["id"])["debt_vnd"],
            seller_debt_before)
        for invoice in services.list_invoices(self.conn):
            self.assertEqual(invoice["member_id"], buyer["id"])

        # Người mua hủy gói: giảm nợ chỉ chạm hóa đơn của người mua,
        # người bán vẫn 0 nợ, tổng nợ còn lại đúng giá trị đã dùng.
        services.cancel_subscription(self.conn, changed["id"], {})
        self.assertEqual(
            services.get_member(self.conn, seller["id"])["debt_vnd"], 0)
        self.assertGreater(
            services.get_member(self.conn, buyer["id"])["debt_vnd"], 0)


class CancelWipeComponentTest(_Base):
    def test_cancel_wipe_is_separate_discount_component(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(), pay=50000,
                             start=TODAY - timedelta(days=9))
        services.cancel_subscription(self.conn, sub["id"], {})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertGreater(invoice["discount_vnd"], 0)
        self.assertEqual(invoice.get("cancel_wipe_vnd"),
                         invoice["discount_vnd"])
        total_days = (
            services.parse_date(sub["end_date"])
            - services.parse_date(sub["start_date"])).days + 1
        used_value = (300000 * 10 * 2 + total_days) // (2 * total_days)
        self.assertEqual(invoice["debt_vnd"], used_value - 50000)

    def test_legacy_cancel_wipe_backfilled_from_note(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(),
                             start=TODAY - timedelta(days=9))
        services.cancel_subscription(self.conn, sub["id"], {})
        invoice = self.invoice_of(sub["id"])
        self.assertIn("giảm công nợ", invoice["note"])
        # Mô phỏng DB đời trước vòng 68: chưa có cột cancel_wipe_vnd.
        self.conn.execute(
            "ALTER TABLE invoices DROP COLUMN cancel_wipe_vnd")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        migrated = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(migrated.get("cancel_wipe_vnd"),
                         migrated["discount_vnd"])
        self.assertGreater(migrated["discount_vnd"], 0)


class MoneyTextControlTest(_Base):
    def test_money_text_fields_reject_control_chars(self):
        member = self.member()
        sub = self.subscribe(member, self.plan())
        invoice = self.invoice_of(sub["id"])
        cases = [
            ("ghi chú thu tiền", lambda: services.record_payment(
                self.conn, {"invoice_id": invoice["id"], "amount_vnd": 1000,
                            "note": "x\x00y\nfake"})),
            ("danh mục chi phí", lambda: services.create_expense(
                self.conn, {"category": "Điện\nfake audit",
                            "amount_vnd": 1000,
                            "spent_on": TODAY.isoformat()})),
            ("ghi chú chi phí", lambda: services.create_expense(
                self.conn, {"category": "Điện", "amount_vnd": 1000,
                            "spent_on": TODAY.isoformat(),
                            "note": "x\x00y"})),
            ("lý do hủy gói", lambda: services.cancel_subscription(
                self.conn, sub["id"], {"reason": "x\nfake audit"})),
        ]
        for label, fn in cases:
            with self.subTest(label=label):
                with self.assertRaises(services.GymError):
                    fn()
        # Không ghi một phần: chưa thu tiền, chưa chi, gói còn nguyên.
        self.assertEqual(self.invoice_of(sub["id"])["paid_vnd"], 0)
        self.assertEqual(services.list_expenses(self.conn), [])
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"],
            "active")
        for row in self.conn.execute(
                "SELECT detail FROM audit_logs").fetchall():
            self.assertNotIn("\n", row["detail"])
            self.assertNotIn("\x00", row["detail"])


class InvoiceFilterTest(_Base):
    def test_list_invoices_rejects_non_positive_member_id(self):
        member = self.member()
        self.subscribe(member, self.plan())
        self.assertEqual(len(services.list_invoices(self.conn)), 1)
        self.assertEqual(
            len(services.list_invoices(self.conn, member["id"])), 1)
        for bad in (0, -1, True):
            with self.subTest(member_id=bad):
                with self.assertRaises(services.GymError):
                    services.list_invoices(self.conn, bad)


class DeletePaymentAuditTest(_Base):
    def test_delete_payment_audit_keeps_invoice_and_member(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(), pay=120000)
        invoice = self.invoice_of(sub["id"])
        payment = dict(self.conn.execute(
            "SELECT * FROM payments").fetchone())
        services.delete_payment(self.conn, payment["id"], user_id=None)
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs"
            " WHERE action = 'delete_payment' ORDER BY id DESC LIMIT 1"
        ).fetchone()["detail"]
        self.assertIn(invoice["code"], detail)
        self.assertIn(member["full_name"], detail)
        self.assertIn("120.000", detail)


if __name__ == "__main__":
    unittest.main()
