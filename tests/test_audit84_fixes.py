"""Vòng 84 — POS/chi phí sâu lần bốn.

CL1 Giá/tồn/số lượng bán đời cũ dạng chữ/số thực lẻ làm bán/hủy/sửa
    vỡ ValueError thô hoặc tồn thành số lẻ.
CL2 Tên sản phẩm/danh mục chi chỉ dấu tổ hợp; tên toàn giác trùng tên
    thường; danh mục chi khoảng trắng thừa không gộp.
CL3 Sửa sản phẩm từng phần bị trường cũ rác chặn / null xóa trường.
CL4 Sản phẩm deleted_at rỗng thành ma không hiện; snapshot tên toàn
    khoảng trắng hiện dòng trống trong lịch sử bán.
CL5 Ghi chú chi phí vô hình/bidi lưu nguyên.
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
        self.db_path = Path(self.tmp.name) / "audit84.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(self.conn, {
            "name": name, "price_vnd": price, "stock": stock, **extra})

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class LegacyNumericTest(_Base):
    def test_legacy_text_price_stock_normalized_on_reopen(self):
        self.conn.execute(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES ('Hàng cũ', 'abc', 'xyz', 1)")
        self.conn.execute(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES ('Hàng lẻ', 10000.9, 5.9, 1)")
        self.conn.commit()
        self.reopen()
        rows = {p["name"]: p for p in services.list_products(self.conn)}
        self.assertEqual(
            (rows["Hàng cũ"]["price_vnd"], rows["Hàng cũ"]["stock"]), (0, 0))
        self.assertEqual(
            (rows["Hàng lẻ"]["price_vnd"], rows["Hàng lẻ"]["stock"]), (0, 0))
        # Giá rác về 0 thì bán bị chặn thân thiện, không vỡ thô/trừ kho.
        with self.assertRaises(GymError):
            services.create_sale(
                self.conn, {"product_id": rows["Hàng cũ"]["id"]})

    def test_legacy_sale_quantity_text_cancel_does_not_crash(self):
        product = self.product(stock=5)
        self.conn.execute(
            "INSERT INTO sales(product_id, quantity, total_vnd, method)"
            " VALUES (?, 'abc', 10000, 'cash')", (product["id"],))
        self.conn.commit()
        sale_id = self.conn.execute("SELECT MAX(id) FROM sales").fetchone()[0]
        self.reopen()
        result = services.cancel_sale(self.conn, sale_id)
        self.assertTrue(result["deleted"])
        # Số lượng rác chuẩn hóa về 1 (CHECK > 0): hủy hoàn đúng 1.
        self.assertEqual(
            services.get_product(self.conn, product["id"])["stock"], 6)

    def test_sale_and_cancel_with_legacy_values_without_reopen(self):
        product = self.product(stock=5)
        self.conn.execute(
            "UPDATE products SET price_vnd = 'abc', stock = 'xyz'"
            " WHERE id = ?", (product["id"],))
        self.conn.commit()
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {"product_id": product["id"]})


class VisibleNameTest(_Base):
    def test_combining_only_names_rejected(self):
        with self.assertRaises(GymError):
            self.product(name="́̀")
        with self.assertRaises(GymError):
            services.create_expense(self.conn, {
                "category": "́", "amount_vnd": 1000,
                "spent_on": TODAY.isoformat()})
        self.assertEqual(services.list_products(self.conn), [])
        self.assertEqual(services.list_expenses(self.conn), [])

    def test_fullwidth_product_name_duplicates_ascii(self):
        self.product(name="Water")
        with self.assertRaises(GymError):
            self.product(name="Ｗａｔｅｒ")
        created = self.product(name="Ｋｈａｎ")
        self.assertEqual(created["name"], "Khan")

    def test_expense_category_whitespace_collapsed(self):
        expense = services.create_expense(self.conn, {
            "category": "Điện   nước", "amount_vnd": 1000,
            "spent_on": TODAY.isoformat()})
        self.assertEqual(expense["category"], "Điện nước")

    def test_expense_note_invisible_rejected(self):
        for note in ("\u200b", "Điện\u202eabc"):
            with self.subTest(note=repr(note)):
                with self.assertRaises(GymError):
                    services.create_expense(self.conn, {
                        "category": "Điện", "amount_vnd": 1000,
                        "note": note, "spent_on": TODAY.isoformat()})


class PartialUpdateTest(_Base):
    def test_update_name_only_with_legacy_garbage_fields(self):
        product = self.product(stock=5)
        self.conn.execute(
            "UPDATE products SET price_vnd = 'abc', stock = 'xyz'"
            " WHERE id = ?", (product["id"],))
        self.conn.commit()
        updated = services.update_product(
            self.conn, product["id"], {"name": "Nước khoáng"})
        self.assertEqual(updated["name"], "Nước khoáng")
        # Vòng 99: API chuẩn hóa giá rác về 0 như migration mở DB,
        # vẫn không lặng lẽ thành giá hợp lệ bán được.
        self.assertEqual(updated["price_vnd"], 0)

    def test_update_null_fields_keep_current(self):
        product = self.product(price=10000, stock=5)
        updated = services.update_product(self.conn, product["id"], {
            "name": None, "price_vnd": None, "stock": None,
            "is_active": None})
        self.assertEqual(updated["name"], "Nước suối")
        self.assertEqual(updated["price_vnd"], 10000)
        self.assertEqual(updated["stock"], 5)
        self.assertEqual(updated["is_active"], 1)


class GhostAndSnapshotTest(_Base):
    def test_empty_deleted_at_product_visible_after_reopen(self):
        self.conn.execute(
            "INSERT INTO products(name, price_vnd, stock, is_active,"
            " deleted_at) VALUES ('Hàng ma', 10000, 5, 1, '  ')")
        self.conn.commit()
        self.reopen()
        self.assertEqual(
            [p["name"] for p in services.list_products(self.conn)],
            ["Hàng ma"])

    def test_whitespace_snapshot_falls_back_to_product_name(self):
        product = self.product(stock=5)
        self.conn.execute(
            "INSERT INTO sales(product_id, quantity,"
            " product_name_snapshot, total_vnd, method)"
            " VALUES (?, 1, '   ', 10000, 'cash')", (product["id"],))
        self.conn.commit()
        self.assertEqual(
            services.list_sales(self.conn)[0]["product_name"], "Nước suối")


if __name__ == "__main__":
    unittest.main()
