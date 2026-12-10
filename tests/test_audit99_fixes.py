"""Vòng rà soát 99 — POS/chi phí sâu lần năm.

DA1 Đơn bán đời cũ mã liên kết BLOB/toàn giác (product_id/member_id/
    created_by) không chuẩn hóa như phiếu thu vòng 98: JOIN mất sản
    phẩm/hội viên, JSON vỡ bytes, hủy đơn không hoàn kho.
DA2 is_active sản phẩm đời cũ 'false' vẫn bán được (truthy), 'yes'/2
    không lên chuông/dashboard sắp hết (lọc is_active = 1); giá/tồn/
    version dạng chữ nhóm nghìn trả nguyên qua API.
DA3 Tên sản phẩm/snapshot/danh mục chi chỉ ký tự vô hình hoặc bidi
    hiện dòng trống/đảo chữ; list_sales/list_expenses trả id/số tiền/
    phương thức đời cũ dạng chữ/BLOB làm JSON vỡ, JS so sánh trượt.
DA4 Phương thức bán biến thể hoa/toàn giác/zero-width bị từ chối như
    thu tiền vòng 98; hủy đơn gộp tồn không khớp tên toàn giác/vô
    hình và ưu tiên nhầm dòng 'false' ngưng bán.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit99.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member99 {self.seq}",
            "phone": f"09000099{self.seq:02d}",
        })

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(self.conn, {
            "name": name, "price_vnd": price, "stock": stock, **extra})

    def reopen(self):
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)


class BlobSaleRefsTest(_Base):
    def test_blob_sale_refs_join_cancel_and_json(self):
        member = self.member()
        product = self.product(stock=5)
        self.conn.execute("PRAGMA foreign_keys=OFF")
        cur = self.conn.execute(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_by)"
            " VALUES (?, ?, 2, 'Nước suối', 20000, 'cash', ?)",
            (str(product["id"]).encode(), f" {member['id']} ",
             "１".encode()))
        sale_id = int(cur.lastrowid)
        self.conn.commit()
        self.reopen()
        sales = services.list_sales(self.conn)
        self.assertEqual(sales[0]["product_id"], product["id"])
        self.assertEqual(sales[0]["member_id"], member["id"])
        self.assertEqual(sales[0]["member_name"], member["full_name"])
        self.assertEqual(sales[0]["created_by"], 1)
        json.dumps(sales)
        services.cancel_sale(self.conn, sale_id)
        self.assertEqual(
            services.get_product(self.conn, product["id"])["stock"], 7)


class LegacyProductActiveTest(_Base):
    def test_false_string_product_cannot_sell(self):
        product = self.product(stock=5)
        self.conn.execute(
            "UPDATE products SET is_active = 'false' WHERE id = ?",
            (product["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"]})
        self.assertEqual(
            services.get_product(self.conn, product["id"])["is_active"], 0)

    def test_yes_and_two_low_stock_on_dashboard_and_bell(self):
        first = self.product(name="Nước A", stock=3)
        second = self.product(name="Nước B", stock=2)
        self.conn.execute(
            "UPDATE products SET is_active = 'yes' WHERE id = ?",
            (first["id"],))
        self.conn.execute(
            "UPDATE products SET is_active = 2 WHERE id = ?",
            (second["id"],))
        self.conn.commit()
        dash_names = {
            item["name"]
            for item in services.dashboard(self.conn)["low_stock_products"]}
        self.assertTrue({"Nước A", "Nước B"} <= dash_names)
        bell_titles = {
            item["title"]
            for item in services.get_notifications(self.conn, role="admin")}
        self.assertIn("Nước A sắp hết hàng", bell_titles)
        self.assertIn("Nước B sắp hết hàng", bell_titles)
        listed = {p["name"]: p for p in services.list_products(self.conn)}
        self.assertEqual(listed["Nước A"]["is_active"], 1)
        self.assertEqual(listed["Nước B"]["is_active"], 1)

    def test_product_text_numbers_normalized_in_api(self):
        product = self.product(stock=5)
        self.conn.execute(
            "UPDATE products SET price_vnd = '３０００００', stock = '７',"
            " version = '3' WHERE id = ?", (product["id"],))
        self.conn.commit()
        got = services.get_product(self.conn, product["id"])
        self.assertEqual(got["price_vnd"], 300000)
        self.assertEqual(got["stock"], 7)
        self.assertEqual(got["version"], 3)
        json.dumps(services.list_products(self.conn))


class InvisibleLegacyNamesTest(_Base):
    def test_invisible_product_and_snapshot_names_fallback(self):
        product = self.product(name="Nước thật", stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1})
        self.conn.execute(
            "UPDATE sales SET product_name_snapshot = ? WHERE id = ?",
            ("\u200b\u202e", sale["id"]))
        self.conn.execute(
            "UPDATE products SET name = ? WHERE id = ?",
            ("\u0301\u200b", product["id"]))
        self.conn.commit()
        self.assertEqual(
            services.get_product(self.conn, product["id"])["name"],
            "Sản phẩm không tên")
        self.assertEqual(
            services.list_products(self.conn)[0]["name"],
            "Sản phẩm không tên")
        self.assertEqual(
            services.list_sales(self.conn)[0]["product_name"],
            "Sản phẩm không tên")

    def test_sale_snapshot_invisible_falls_back_to_product_name(self):
        member = self.member()
        product = self.product(name="Nước thật", stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "member_id": member["id"]})
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "UPDATE sales SET product_name_snapshot = ?, quantity = '２',"
            " total_vnd = '２００００',"
            " member_id = ? WHERE id = ?",
            ("\u200b", str(member["id"]).encode(), sale["id"]))
        self.conn.commit()
        listed = services.list_sales(self.conn)[0]
        self.assertEqual(listed["product_name"], "Nước thật")
        self.assertEqual(listed["quantity"], 2)
        self.assertEqual(listed["total_vnd"], 20000)
        self.assertEqual(listed["method"], "cash")
        self.assertEqual(listed["member_id"], member["id"])
        json.dumps(listed)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["sales"][0]["product_name"], "Nước thật")
        self.assertEqual(detail["sales"][0]["quantity"], 2)

    def test_invisible_expense_category_and_note_cleaned(self):
        services.create_expense(self.conn, {
            "spent_on": TODAY.isoformat(), "category": "Điện",
            "amount_vnd": 100000, "note": "tháng này"})
        self.conn.execute(
            "UPDATE expenses SET category = ?, note = ?,"
            " amount_vnd = '３０００００'",
            ("\u200b\u202e", "ghi\u202e chú\u200b"))
        self.conn.commit()
        listed = services.list_expenses(self.conn)[0]
        self.assertEqual(listed["category"], "Chi phí không tên")
        self.assertNotIn("\u202e", listed["note"])
        self.assertNotIn("\u200b", listed["note"])
        self.assertEqual(listed["amount_vnd"], 300000)
        json.dumps(listed)


class SaleMethodAndMergeTest(_Base):
    def test_sale_method_variants_accepted_canonical(self):
        product = self.product(stock=5)
        for raw, expected in ((" Cash ", "cash"), ("ＣＡＳＨ", "cash"),
                              ("transfer\u200b", "transfer")):
            sale = services.create_sale(self.conn, {
                "product_id": product["id"], "method": raw})
            self.assertEqual(sale["method"], expected)
        self.assertEqual(
            [s["method"] for s in services.list_sales(self.conn)],
            ["transfer", "cash", "cash"])
        # Dòng đời cũ bảng TEXT affinity không CHECK mới chứa được
        # phương thức toàn giác; helper hiển thị chuẩn hóa về cash.
        self.assertEqual(services._canonical_method("ＣＡＳＨ"), "cash")
        self.assertEqual(
            services._canonical_method("transfer\u200b"), "transfer")

    def test_cancel_merge_fullwidth_name_prefers_active(self):
        old = self.product(name="Ｗａｔｅｒ", stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        inactive = self.product(name="Water", stock=1, is_active=False)
        # Dòng ngưng bán đời cũ 'false' + dòng đang bán cùng tên chuẩn
        # hóa: tồn hoàn phải vào dòng đang bán, không khôi phục dòng cũ
        # thành trùng tên và không gộp vào dòng ngưng bán.
        self.conn.execute(
            "UPDATE products SET is_active = 'false' WHERE id = ?",
            (inactive["id"],))
        self.conn.execute(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES ('Water\u200b', 10000, 4, 1)")
        active_id = int(self.conn.execute(
            "SELECT MAX(id) AS id FROM products").fetchone()["id"])
        self.conn.commit()
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, active_id)["stock"], 6)
        self.assertEqual(
            services.get_product(self.conn, inactive["id"])["stock"], 1)
        names = [p["name"] for p in services.list_products(self.conn)]
        self.assertNotIn("Ｗａｔｅｒ", names)


if __name__ == "__main__":
    unittest.main()
