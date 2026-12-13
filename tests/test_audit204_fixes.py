"""Vòng rà soát 204 — POS/chi phí sâu lần mười bốn (71/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A1 Tên sản phẩm chèn ký tự vô hình Cf (soft hyphen U+00AD, Arabic
  letter mark U+061C, function application U+2061) hoặc dấu Mn vô hình
  (variation selector U+FE0F, combining grapheme joiner U+034F) tạo
  được sản phẩm trùng dòng trông giống hệt khác giá/tồn, vì
  _validate_visible_label chỉ chặn một tập vô hình hẹp và khóa trùng
  tên không lược các dấu này; danh mục chi phí/phương thức lạ đời cũ
  chèn Mn cũng hiện/tách dòng giống hệt.
- A2 Nhãn dự phòng "Sản phẩm không tên" bị dùng như tên thật: bán sản
  phẩm tên vô hình đời cũ thì snapshot ghi nhãn dự phòng, xóa cứng
  dòng cũ rồi hủy đơn thì tồn gộp sang sản phẩm thật mang đúng nhãn
  đó; sửa tồn qua form (form gửi nhãn dự phòng) bị chặn trùng tên khi
  đã có sản phẩm thật mang nhãn, sửa từng phần không gửi tên cũng ghi
  đè nhãn dự phòng lên tên vô hình gốc.
- A3 Hủy đơn khi dòng sản phẩm mất hẳn và không có dòng cùng tên đang
  bán: không hoàn kho được nhưng nhật ký vẫn ghi "hoàn N vào kho".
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
from app.services import GymError

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit204.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name=None, price=50000, stock=10, **kw):
        self.seq += 1
        payload = {"name": name or f"Nuoc suoi {self.seq}",
                   "price_vnd": price, "stock": stock}
        payload.update(kw)
        return services.create_product(self.conn, payload)

    def raw(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        return cur

    def audit_detail(self, action):
        row = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = ?"
            " ORDER BY id DESC LIMIT 1", (action,)).fetchone()
        return row[0] if row else ""


class InvisibleMarkNameTest(_Base):
    def test_cf_mn_variant_names_are_duplicates(self):
        self.product(name="Nước suối", price=10000)
        for mark in ("\u00ad", "\u061c", "\u2061", "\ufe0f", "\u034f"):
            with self.subTest(mark=repr(mark)):
                with self.assertRaises(GymError):
                    self.product(name=f"Nước{mark} suối", price=20000)
        self.assertEqual(len(services.list_products(self.conn)), 1)

    def test_first_cf_name_stored_clean(self):
        made = self.product(name="Trà\u00ad đá", price=5000)
        self.assertEqual(made["name"], "Trà đá")
        with self.assertRaises(GymError):
            self.product(name="Trà đá", price=6000)

    def test_legacy_mn_name_blocks_plain_duplicate(self):
        old = self.product(name="Sữa tươi")
        self.raw("UPDATE products SET name = ? WHERE id = ?",
                 ("Sữa\ufe0f tươi", old["id"]))
        with self.assertRaises(GymError):
            self.product(name="Sữa tươi", price=6000)

    def test_rename_to_mn_variant_of_other_blocked(self):
        self.product(name="Nước suối")
        other = self.product(name="Trà đá")
        with self.assertRaises(GymError):
            services.update_product(
                self.conn, other["id"], {"name": "Nước\u034f suối"})

    def test_expense_category_mn_marks_stripped(self):
        made = services.create_expense(self.conn, {
            "category": "Điện\ufe0f nước\u034f", "amount_vnd": 1000,
            "spent_on": day(-1)})
        self.assertEqual(made["category"], "Điện nước")

    def test_by_method_mn_variants_one_row(self):
        prod = self.product()
        for method in ("Momo", "Momo\ufe0f", "Momo\u034f", "Momo\u00ad"):
            self.raw(
                "INSERT INTO sales(product_id, quantity,"
                " product_name_snapshot, total_vnd, method, created_at)"
                " VALUES (?, 1, 'Nuoc', 10000, ?, ?)",
                (prod["id"], method, day(-1) + " 10:00:00"))
        report = services.report_summary(self.conn, day(-1), day(-1))
        self.assertEqual(report["by_method"], [{
            "method": "Momo", "total_count": 4, "total_vnd": 40000}])
        self.assertEqual(report["pos_revenue_vnd"], 40000)


class FallbackLabelTest(_Base):
    def _invisible_product(self):
        prod = self.product(name="Sữa", stock=5)
        self.raw("UPDATE products SET name = ? WHERE id = ?",
                 ("\u200b", prod["id"]))
        return prod

    def test_snapshot_empty_and_no_merge_into_literal_fallback(self):
        prod = self._invisible_product()
        sale = services.create_sale(self.conn, {
            "product_id": prod["id"], "quantity": 2, "method": "cash"})
        snapshot = self.conn.execute(
            "SELECT product_name_snapshot FROM sales WHERE id = ?",
            (sale["id"],)).fetchone()[0]
        self.assertEqual(snapshot, "")
        listed = services.list_sales(self.conn)[0]
        self.assertEqual(listed["product_name"], "Sản phẩm không tên")
        self.raw("DELETE FROM products WHERE id = ?", (prod["id"],))
        literal = self.product(
            name="Sản phẩm không tên", price=99999, stock=7)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, literal["id"])["stock"], 7)
        self.assertIn("không còn sản phẩm để hoàn kho",
                      self.audit_detail("cancel_sale"))

    def test_edit_stock_via_form_fallback_name_not_blocked(self):
        self.product(name="Sản phẩm không tên", stock=5)
        prod = self._invisible_product()
        updated = services.update_product(self.conn, prod["id"], {
            "name": "Sản phẩm không tên", "price_vnd": 50000,
            "stock": 9, "is_active": True})
        self.assertEqual(updated["stock"], 9)
        self.assertEqual(updated["name"], "Sản phẩm không tên")
        raw_name = self.conn.execute(
            "SELECT name FROM products WHERE id = ?",
            (prod["id"],)).fetchone()[0]
        self.assertEqual(raw_name, "\u200b")

    def test_partial_update_keeps_invisible_raw_name(self):
        prod = self._invisible_product()
        services.update_product(self.conn, prod["id"], {"stock": 8})
        raw_name = self.conn.execute(
            "SELECT name FROM products WHERE id = ?",
            (prod["id"],)).fetchone()[0]
        self.assertEqual(raw_name, "\u200b")
        # Đổi tên thật vẫn được.
        renamed = services.update_product(
            self.conn, prod["id"], {"name": "Sữa tươi"})
        self.assertEqual(renamed["name"], "Sữa tươi")

    def test_literal_fallback_product_sells_and_cancels_normally(self):
        prod = self.product(name="Sản phẩm không tên", stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": prod["id"], "quantity": 2, "method": "cash"})
        snapshot = self.conn.execute(
            "SELECT product_name_snapshot FROM sales WHERE id = ?",
            (sale["id"],)).fetchone()[0]
        self.assertEqual(snapshot, "Sản phẩm không tên")
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, prod["id"])["stock"], 5)
        self.assertIn("hoàn 2 vào kho", self.audit_detail("cancel_sale"))


class CancelAuditTest(_Base):
    def test_cancel_without_product_audit_says_no_restore(self):
        prod = self.product(name="Bánh", stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": prod["id"], "quantity": 2, "method": "cash"})
        self.raw("DELETE FROM products WHERE id = ?", (prod["id"],))
        services.cancel_sale(self.conn, sale["id"])
        detail = self.audit_detail("cancel_sale")
        self.assertIn("không còn sản phẩm để hoàn kho", detail)
        self.assertNotIn("hoàn 2 vào kho", detail)

    def test_cancel_normal_audit_still_says_restored(self):
        prod = self.product(name="Bánh", stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": prod["id"], "quantity": 2, "method": "cash"})
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, prod["id"])["stock"], 5)
        self.assertIn("hoàn 2 vào kho", self.audit_detail("cancel_sale"))


class GuardTest(_Base):
    def test_emoji_name_still_allowed(self):
        made = self.product(name="Nước 💵", price=1000, stock=1)
        self.assertEqual(made["name"], "Nước 💵")

    def test_expense_cf_category_still_rejected(self):
        with self.assertRaises(GymError):
            services.create_expense(self.conn, {
                "category": "Điện\u00ad nước", "amount_vnd": 1000,
                "spent_on": day(-1)})

    def test_sale_method_variants_still_canonical(self):
        prod = self.product(stock=10)
        for method, want in (("tiền mặt", "cash"), ("VietQR", "transfer")):
            sale = services.create_sale(self.conn, {
                "product_id": prod["id"], "quantity": 1, "method": method})
            self.assertEqual(sale["method"], want)


if __name__ == "__main__":
    unittest.main()
