"""Vòng rà soát 98 — tiền/hóa đơn sâu lần năm.

CZ1 Phiếu thu/hoàn đời cũ mã liên kết dạng BLOB/toàn giác (invoice_id,
    received_by, member_id, created_by) không được chuẩn hóa như FK
    gói/hóa đơn vòng 96: paid_vnd suy lại thành 0 mất khoản đã thu,
    JSON API vỡ vì bytes, doanh thu theo gói thành "Không rõ gói",
    xóa phiếu không tính lại hóa đơn.
CZ2 Khoản thu/hoàn ghi giờ tương lai xa vẫn trừ công nợ và hoàn tiền
    mặt khi hủy gói ngay, trong khi doanh thu (vòng 90) chưa tính;
    last_paid_at tương lai lên biên nhận/hồ sơ.
CZ3 Hóa đơn/phiếu thu cột TEXT affinity đời cũ trả cancel_wipe_vnd,
    mã liên kết, số tiền dạng chữ: JS so sánh id nghiêm ngặt trượt
    hóa đơn chuỗi đổi gói/biên nhận.
CZ4 Phương thức thu biến thể hoa/toàn giác/zero-width bị từ chối khi
    thu tay và tách dòng báo cáo đời cũ; ghi chú/lý do tiền chứa ký
    tự vô hình/bidi vẫn lưu, giả được ghi chú SePay.
CZ5 Snapshot tên gói chỉ ký tự vô hình thắng tên gói thật ở danh
    sách hóa đơn/biên nhận thành dòng trống.
"""

from __future__ import annotations

import json
import sqlite3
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
        self.db_path = Path(self.tmp.name) / "audit98.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member98 {self.seq}",
            "phone": f"09000098{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def subscribe(self, member, plan):
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None, "start_date": TODAY.isoformat()})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return sub, invoice

    def reopen(self):
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)


class BlobMoneyRefsTest(_Base):
    def test_blob_payment_refund_refs_keep_paid_and_json(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method,"
            " received_by, note) VALUES (CAST(? AS BLOB), 100000,"
            " 'cash', CAST('1' AS BLOB), 'x')", (str(invoice["id"]),))
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_by) VALUES (CAST(? AS BLOB),"
            " CAST(? AS BLOB), 20000, 'r', CAST('1' AS BLOB))",
            (str(invoice["id"]), str(member["id"])))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["paid_vnd"], 80000)
        self.assertEqual(listed["debt_vnd"], 220000)
        payments = services.list_payments(self.conn)
        self.assertEqual(payments[0]["invoice_id"], invoice["id"])
        self.assertEqual(payments[0]["member_id"], member["id"])
        self.assertEqual(payments[0]["received_by"], 1)
        json.dumps(payments)
        by_plan = services.report_summary(self.conn)["by_plan"]
        self.assertEqual(
            {row["plan_name"]: row["revenue_vnd"] for row in by_plan},
            {"1 tháng": 80000})

    def test_fullwidth_payment_ref_delete_recalculates_invoice(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 100000, 'cash')",
            ("".join(chr(0xFF10 + int(d)) for d in str(invoice["id"])),))
        self.reopen()
        self.assertEqual(
            services.list_invoices(self.conn, member["id"])[0]["paid_vnd"],
            100000)
        payment = services.list_payments(self.conn)[0]
        services.delete_payment(self.conn, payment["id"], 1)
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["paid_vnd"], 0)
        self.assertEqual(listed["debt_vnd"], 300000)
        self.assertEqual(listed["status"], "unpaid")


class FutureMoneyTest(_Base):
    def future_text(self, days=30):
        return (TODAY + timedelta(days=days)).isoformat() + " 10:00:00"

    def test_future_payment_not_yet_debt_or_receipt_date(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan())
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 300000, 'cash', ?)",
            (invoice["id"], self.future_text()))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["paid_vnd"], 0)
        self.assertEqual(listed["debt_vnd"], 300000)
        self.assertEqual(listed["status"], "unpaid")
        self.assertIsNone(listed["last_paid_at"])
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 300000)
        # Chưa nhận tiền thật thì hủy gói không hoàn tiền mặt.
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "x"}, 1)
        self.assertEqual(result["refund_vnd"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0],
            0)

    def test_future_refund_not_yet_subtracted_from_paid(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000})
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_at) VALUES (?, ?, 100000, 'r', ?)",
            (invoice["id"], member["id"], self.future_text()))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["paid_vnd"], 300000)
        self.assertEqual(listed["debt_vnd"], 0)
        self.assertEqual(listed["status"], "paid")


class TextAffinityMoneyTest(unittest.TestCase):
    def test_text_affinity_invoice_payment_values_are_ints(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy98.db"
            raw = sqlite3.connect(db_path)
            raw.executescript(
                """
                CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                    full_name TEXT, phone TEXT);
                INSERT INTO members VALUES(1,'HV1','A','0901');
                CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                    price_vnd INTEGER, duration_months INTEGER);
                INSERT INTO plans VALUES(1,'1 tháng',300000,1);
                CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                    member_id TEXT, plan_id TEXT, status TEXT,
                    start_date TEXT, end_date TEXT,
                    plan_name_snapshot TEXT);
                INSERT INTO subscriptions VALUES(1,'1','1','active',
                    '2026-01-01','2026-01-31','1 tháng');
                CREATE TABLE invoices(id INTEGER PRIMARY KEY,
                    member_id TEXT, subscription_id TEXT,
                    promotion_id TEXT, total_vnd TEXT,
                    discount_vnd TEXT, credit_vnd TEXT,
                    cancel_wipe_vnd TEXT, paid_vnd TEXT, status TEXT,
                    code TEXT, due_date TEXT);
                INSERT INTO invoices VALUES(1,'1','1',NULL,'300000',
                    '50000','20000','10000','100000','partial',
                    'HD000001','2026-01-08');
                CREATE TABLE payments(id INTEGER PRIMARY KEY,
                    invoice_id TEXT, amount_vnd TEXT, method TEXT,
                    received_by TEXT, paid_at TEXT, note TEXT);
                INSERT INTO payments VALUES(1,'1','100000','cash','1',
                    '2026-01-01 00:00:00','');
                """)
            raw.commit()
            raw.close()
            conn = init_db(db_path)
            try:
                listed = services.list_invoices(conn)[0]
                for key in ("member_id", "subscription_id", "total_vnd",
                            "discount_vnd", "credit_vnd",
                            "cancel_wipe_vnd", "paid_vnd", "debt_vnd"):
                    self.assertIsInstance(listed[key], int, key)
                self.assertEqual(listed["cancel_wipe_vnd"], 10000)
                self.assertEqual(listed["debt_vnd"], 150000)
                payment = services.list_payments(conn)[0]
                for key in ("invoice_id", "amount_vnd", "received_by",
                            "member_id"):
                    self.assertIsInstance(payment[key], int, key)
                got = services.get_invoice(conn, 1)
                self.assertIsInstance(got["cancel_wipe_vnd"], int)
                self.assertIsInstance(got["subscription_id"], int)
            finally:
                conn.close()


class MethodAndNoteTest(_Base):
    def test_record_payment_method_variants_normalized(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        for method in (" Cash ", "CASH", "ＣＡＳＨ", "cash\u200b",
                       " Transfer ", "ＴＲＡＮＳＦＥＲ"):
            with self.subTest(method=method):
                row = services.record_payment(self.conn, {
                    "invoice_id": invoice["id"], "amount_vnd": 1000,
                    "method": method}, received_by=1)
                self.assertIn(row["method"], {"cash", "transfer"})

    def test_legacy_method_variants_grouped_in_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy-method.db"
            raw = sqlite3.connect(db_path)
            raw.executescript(
                """
                CREATE TABLE payments(id INTEGER PRIMARY KEY,
                    invoice_id INTEGER, amount_vnd INTEGER, method TEXT,
                    paid_at TEXT, note TEXT);
                INSERT INTO payments VALUES
                    (1, 999, 1000, 'ＣＡＳＨ', CURRENT_TIMESTAMP, ''),
                    (2, 999, 2000, 'cash\u200b', CURRENT_TIMESTAMP, ''),
                    (3, 999, 4000, ' Transfer ', CURRENT_TIMESTAMP, '');
                """)
            raw.commit()
            raw.close()
            conn = init_db(db_path)
            try:
                by_method = {
                    row["method"]: row["total_vnd"]
                    for row in services.report_summary(conn)["by_method"]}
                self.assertEqual(
                    by_method, {"cash": 3000, "transfer": 4000})
            finally:
                conn.close()

    def test_money_note_and_reason_reject_invisible_bidi(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan())
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 1000,
                "method": "cash", "note": "SePay\u200b #abc\u202e"},
                received_by=1)
        with self.assertRaises(services.GymError):
            services.cancel_subscription(
                self.conn, sub["id"], {"reason": "hủy\u202e"}, 1)


class InvisiblePlanSnapshotTest(_Base):
    def test_invisible_plan_snapshot_falls_back_to_plan_name(self):
        member = self.member()
        sub, _invoice = self.subscribe(member, self.plan())
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot = ? WHERE id = ?",
            ("\u200b\u202e", sub["id"]))
        self.reopen()
        listed = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(listed["plan_name"], "1 tháng")


if __name__ == "__main__":
    unittest.main()
