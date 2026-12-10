"""Vòng 69 — POS/chi phí sâu lần ba.

BX1 Hủy đơn cũ sau khi tạo lại sản phẩm cùng tên làm hai dòng trùng tên.
BX2 Tên sản phẩm/danh mục chi vô hình hoặc chứa ký tự điều khiển/bidi.
BX3 Bool/0 bị ép thành tồn 0/khách lẻ; sản phẩm cũ giá 0/is_active=2.
BX4 Đơn bán mồ côi mất khỏi lịch sử; hội viên đã xóa vẫn hiện nút hồ sơ.
BX5 Ngày chi cũ dạng compact/slash biến mất; ngày không tồn tại vào báo cáo.
BX6 Giá đổi giữa lúc mở form bán vẫn bán theo giá mới không cảnh báo.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit69.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(self.conn, {
            "name": name, "price_vnd": price, "stock": stock, **extra})

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member69 {self.seq}",
            "phone": f"09000069{self.seq:02d}",
        })

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class CancelSaleDuplicateNameTest(_Base):
    def test_cancel_old_sale_merges_into_recreated_same_name_product(self):
        old = self.product(stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        recreated = self.product(name="nước suối", price=12000, stock=7)

        services.cancel_sale(self.conn, sale["id"])

        products = services.list_products(self.conn)
        self.assertEqual([p["id"] for p in products], [recreated["id"]])
        self.assertEqual(products[0]["stock"], 9)
        self.assertEqual(products[0]["price_vnd"], 12000)
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'cancel_sale'"
        ).fetchone()["detail"]
        self.assertIn("gộp", detail)


class InvisibleTextTest(_Base):
    def test_product_name_rejects_control_and_invisible(self):
        for name in ("Nước\x00suối", "\u200b", "Khăn\u202eabc"):
            with self.subTest(name=repr(name)):
                with self.assertRaises(GymError):
                    self.product(name=name)
        self.assertEqual(services.list_products(self.conn), [])

    def test_expense_category_rejects_invisible(self):
        for category in ("\u200b", "Điện\u202e"):
            with self.subTest(category=repr(category)):
                with self.assertRaises(GymError):
                    services.create_expense(self.conn, {
                        "category": category, "amount_vnd": 1000,
                        "spent_on": TODAY.isoformat()})
        self.assertEqual(services.list_expenses(self.conn), [])


class FalsyAndLegacyProductTest(_Base):
    def test_false_stock_and_member_are_not_silently_coerced(self):
        with self.assertRaises(GymError):
            self.product(name="StockFalse", stock=False)
        product = self.product(stock=3)
        for member_id in (False, 0):
            with self.subTest(member_id=member_id):
                with self.assertRaises(GymError):
                    services.create_sale(self.conn, {
                        "product_id": product["id"], "member_id": member_id})
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 3)
        self.assertEqual(services.list_sales(self.conn), [])

    def test_legacy_zero_price_cannot_sell_for_free(self):
        product = self.product(stock=3)
        self.conn.execute(
            "UPDATE products SET price_vnd = 0 WHERE id = ?", (product["id"],))
        self.conn.commit()
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {"product_id": product["id"]})
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 3)

    def test_legacy_is_active_normalized_on_reopen(self):
        product = self.product(stock=3)
        self.conn.execute(
            "UPDATE products SET is_active = 2 WHERE id = ?", (product["id"],))
        self.conn.commit()
        self.reopen()
        self.assertEqual(
            services.get_product(self.conn, product["id"])["is_active"], 1)
        self.assertEqual(
            [p["id"] for p in services.dashboard(self.conn)["low_stock_products"]],
            [product["id"]])
        self.assertTrue(any(
            item["kind"] == "stock"
            for item in services.get_notifications(self.conn)))


class SaleHistoryTest(_Base):
    def test_orphan_sale_still_in_history_and_member_detail(self):
        member = self.member()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method)"
            " VALUES (99999, ?, 1, 'Hàng cũ', 7777, 'cash')",
            (member["id"],))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")

        sales = services.list_sales(self.conn)
        self.assertEqual([s["product_name"] for s in sales], ["Hàng cũ"])
        detail_sales = services.member_detail(self.conn, member["id"])["sales"]
        self.assertEqual([s["product_name"] for s in detail_sales], ["Hàng cũ"])
        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat())
        self.assertEqual(report["pos_revenue_vnd"], 7777)

    def test_deleted_member_sale_is_flagged(self):
        member = self.member()
        product = self.product(stock=3)
        services.create_sale(self.conn, {
            "product_id": product["id"], "member_id": member["id"]})
        services.delete_member(self.conn, member["id"])
        sale = services.list_sales(self.conn)[0]
        self.assertEqual(sale["member_name"], member["full_name"])
        self.assertEqual(sale["member_deleted"], 1)


class LegacyExpenseDateTest(_Base):
    def test_legacy_expense_date_formats_normalized_on_reopen(self):
        for spent_on, amount in (
                (TODAY.strftime("%Y%m%d"), 1000),
                (TODAY.strftime("%d/%m/%Y"), 2000),
                (f"{TODAY.isoformat()}T10:00:00", 4000)):
            self.conn.execute(
                "INSERT INTO expenses(spent_on, category, amount_vnd)"
                " VALUES (?, 'Legacy', ?)", (spent_on, amount))
        self.conn.commit()
        self.reopen()
        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat())
        self.assertEqual(report["expenses_vnd"], 7000)
        self.assertEqual(report["profit_vnd"], -7000)
        self.assertEqual(
            {e["spent_on"] for e in report["expenses"]}, {TODAY.isoformat()})

    def test_impossible_expense_date_not_counted_in_period(self):
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES ('2026-02-30', 'Ngày hỏng', 5000)")
        self.conn.commit()
        report = services.report_summary(self.conn, "2026-02-01", "2026-03-31")
        self.assertEqual(report["expenses_vnd"], 0)
        self.assertEqual(report["expenses"], [])
        # Không lọc kỳ vẫn thấy để quản trị viên xóa/sửa dữ liệu hỏng.
        self.assertEqual(len(services.list_expenses(self.conn)), 1)


class SalePriceRaceTest(_Base):
    def test_expected_price_mismatch_blocks_sale(self):
        product = self.product(price=10000, stock=3)
        services.update_product(
            self.conn, product["id"], {"price_vnd": 12000})
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {
                "product_id": product["id"], "expected_price_vnd": 10000})
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 3)
        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "expected_price_vnd": 12000})
        self.assertEqual(sale["total_vnd"], 12000)


if __name__ == "__main__":
    unittest.main()
