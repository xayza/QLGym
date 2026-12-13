"""Vòng rà soát 159 — POS/chi phí sâu lần chín.

GI1 Phương thức lạ kèm khoảng trắng bị migration xóa mất dòng:
    đơn bán/phiếu thu đời cũ có method ' momo ' (phương thức lạ mà
    _legacy_method_value chỉ cắt khoảng trắng, không về cash/
    transfer) thì _normalize_legacy_money đưa method 'momo' vào
    UPDATE, vỡ CHECK method IN ('cash','transfer'), rồi nhánh
    except IntegrityError xóa luôn cả dòng — tiền thật biến mất:
    đơn bán 5.000đ mất khỏi doanh thu POS, phiếu thu 300.000đ mất
    khỏi công nợ, hóa đơn về chưa trả. Trong khi cùng dòng đó lúc
    app đang chạy vẫn hiện đủ (runtime chỉ hiện method nguyên văn),
    và dòng method 'card'/'momo' không khoảng trắng thì sống sót
    vì không có gì để UPDATE. Lỗi chỉ lộ khi mở lại app.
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


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "qlgym.db"
        self.conn = init_db(self.path)
        self.seq = 0

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.path)
        return self.conn

    def raw_insert(self, sql, params=()):
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(sql, params)
        row_id = cur.lastrowid
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        return row_id

    def product(self, price=10000, stock=10):
        self.seq += 1
        return services.create_product(self.conn, {
            "name": f"SanPham159 {self.seq}",
            "price_vnd": price, "stock": stock})


class UnknownMethodMigrationTest(_Base):
    def test_sale_unknown_method_with_spaces_survives_reopen(self):
        product = self.product(price=5000, stock=5)
        sale_id = self.raw_insert(
            "INSERT INTO sales(product_id, quantity, total_vnd, method,"
            " created_at) VALUES (?, 1, 5000, ' momo ', ?)",
            (product["id"], f"{day(-1)} 10:00:00"))
        self.reopen()
        rows = self.conn.execute(
            "SELECT total_vnd, method FROM sales WHERE id = ?",
            (sale_id,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 5000)
        sales = [s for s in services.list_sales(self.conn)
                 if s["id"] == sale_id]
        self.assertEqual(len(sales), 1)
        self.assertEqual(sales[0]["total_vnd"], 5000)
        report = services.report_summary(
            self.conn, day(-1), day(-1))
        self.assertEqual(report["pos_revenue_vnd"], 5000)

    def test_payment_unknown_method_with_spaces_survives_reopen(self):
        member = services.create_member(self.conn, {
            "full_name": "Test159", "phone": "0901000159"})
        plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        invoice = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()
        self.raw_insert(
            "INSERT INTO payments(invoice_id, amount_vnd, method,"
            " paid_at) VALUES (?, 300000, ' momo ', ?)",
            (invoice["id"], f"{day(-1)} 10:00:00"))
        self.reopen()
        rows = self.conn.execute(
            "SELECT amount_vnd, method FROM payments"
            " WHERE invoice_id = ?", (invoice["id"],)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 300000)
        stored = self.conn.execute(
            "SELECT paid_vnd, status FROM invoices WHERE id = ?",
            (invoice["id"],)).fetchone()
        self.assertEqual(stored[0], 300000)
        self.assertEqual(stored[1], "paid")

    def test_unknown_method_without_spaces_still_survives(self):
        product = self.product(price=5000, stock=5)
        sale_id = self.raw_insert(
            "INSERT INTO sales(product_id, quantity, total_vnd, method,"
            " created_at) VALUES (?, 1, 5000, 'card', ?)",
            (product["id"], f"{day(-1)} 10:00:00"))
        self.reopen()
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM sales WHERE id = ?",
            (sale_id,)).fetchone()
        self.assertEqual(rows[0], 1)

    def test_known_method_variants_still_normalize_on_reopen(self):
        product = self.product(price=5000, stock=5)
        first = self.raw_insert(
            "INSERT INTO sales(product_id, quantity, total_vnd, method,"
            " created_at) VALUES (?, 1, 5000, ' Cash ', ?)",
            (product["id"], f"{day(-1)} 10:00:00"))
        second = self.raw_insert(
            "INSERT INTO sales(product_id, quantity, total_vnd, method,"
            " created_at) VALUES (?, 1, 5000, 'chuyển khoản', ?)",
            (product["id"], f"{day(-1)} 10:00:00"))
        self.reopen()
        methods = {
            row[0]: row[1] for row in self.conn.execute(
                "SELECT id, method FROM sales").fetchall()}
        self.assertEqual(methods[first], "cash")
        self.assertEqual(methods[second], "transfer")

    def test_garbage_amount_row_still_deleted_on_reopen(self):
        # Thiết kế cũ vòng 83 giữ nguyên: khoản tiền rác không giữ
        # được dưới CHECK amount > 0 thì xóa dòng rác.
        member = services.create_member(self.conn, {
            "full_name": "Test159b", "phone": "0901000160"})
        plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        invoice = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()
        self.raw_insert(
            "INSERT INTO payments(invoice_id, amount_vnd, method,"
            " paid_at) VALUES (?, 'abc', 'cash', ?)",
            (invoice["id"], f"{day(-1)} 10:00:00"))
        self.reopen()
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM payments WHERE invoice_id = ?",
            (invoice["id"],)).fetchone()
        self.assertEqual(rows[0], 0)


if __name__ == "__main__":
    unittest.main()
