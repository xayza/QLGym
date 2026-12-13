"""Vòng rà soát 219 — POS/chi phí sâu lần mười lăm (86/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Sản phẩm đời cũ tên chỉ ký hiệu (⭐) hiện đúng ở danh sách nhưng
  form sửa gửi lại nguyên tên bị chặn "không hợp lệ", bán hàng ghi
  snapshot rỗng, danh sách bán hiện "Sản phẩm đã xóa" dù sản phẩm còn
  đó, nhật ký hủy đơn cũng ghi đã xóa, và hủy đơn không gộp tồn sang
  dòng cùng tên ký hiệu đang bán mà khôi phục dòng cũ thành trùng tên.
- B Ký tự filler vô hình (Hangul filler U+3164/U+FFA0/U+115F/U+1160,
  braille blank U+2800) không bị lược như Cf/Mn vòng 204: tạo được
  sản phẩm trùng dòng trông giống hệt, danh mục chi phí/phương thức
  lạ đời cũ chèn filler hiện/tách dòng giống hệt.
- C Phương thức nhãn thường gặp 'CK' (chữ giao diện tự dùng cho
  chuyển khoản), 'thanh toán tiền mặt/chuyển khoản', 'quét mã QR',
  'chuyển khoản qua ngân hàng', 'internet banking' bị bán hàng từ
  chối và tách dòng báo cáo; 'momo'/'card' vẫn giữ nguyên văn.
- D is_active sản phẩm ghi chữ 'còn bán'/'đang kinh doanh' bị đọc
  thành ngưng bán (kể cả mở lại DB), nhập mới 'tạm ngưng'/'dừng bán'/
  'không bán' bị từ chối thay vì ngưng bán.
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
        self.db_path = Path(self.tmp.name) / "audit219.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self) -> None:
        self.conn.close()
        self.conn = init_db(self.db_path)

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

    def symbol_product(self, stock=10):
        self.raw(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES ('⭐', 50000, ?, 1)", (stock,))
        return int(self.conn.execute(
            "SELECT MAX(id) FROM products").fetchone()[0])


class SymbolProductNameTest(_Base):
    def test_update_keeping_symbol_name(self):
        pid = self.symbol_product()
        result = services.update_product(self.conn, pid, {
            "name": "⭐", "price_vnd": 50000, "stock": 9,
            "is_active": True})
        self.assertEqual(result["name"], "⭐")
        self.assertEqual(result["stock"], 9)

    def test_sale_snapshot_and_list_keep_symbol(self):
        pid = self.symbol_product()
        sale = services.create_sale(self.conn, {
            "product_id": pid, "quantity": 2, "method": "cash"})
        snapshot = self.conn.execute(
            "SELECT product_name_snapshot FROM sales WHERE id = ?",
            (sale["id"],)).fetchone()[0]
        self.assertEqual(snapshot, "⭐")
        rows = services.list_sales(self.conn)
        self.assertEqual(rows[0]["product_name"], "⭐")
        self.assertEqual(rows[0]["product_name_snapshot"], "⭐")
        self.assertEqual(rows[0]["product_current_name"], "⭐")

    def test_cancel_audit_keeps_symbol(self):
        pid = self.symbol_product()
        sale = services.create_sale(self.conn, {
            "product_id": pid, "quantity": 2, "method": "cash"})
        services.cancel_sale(self.conn, sale["id"])
        self.assertIn("⭐", self.audit_detail("cancel_sale"))
        self.assertEqual(services.get_product(self.conn, pid)["stock"], 10)

    def test_cancel_merges_into_same_symbol_active(self):
        old = self.symbol_product()
        sale = services.create_sale(self.conn, {
            "product_id": old, "quantity": 2, "method": "cash"})
        services.delete_product(self.conn, old)
        new = self.symbol_product(stock=5)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(services.get_product(self.conn, new)["stock"], 7)
        with self.assertRaises(GymError):
            services.get_product(self.conn, old)

    def test_create_or_rename_to_symbol_still_blocked(self):
        with self.assertRaises(GymError):
            self.product(name="⭐")
        plain = self.product(name="Trà đá")
        with self.assertRaises(GymError):
            services.update_product(
                self.conn, plain["id"], {"name": "⭐⭐"})


class InvisibleFillerTest(_Base):
    def test_filler_variant_names_are_duplicates(self):
        self.product(name="Nước suối", price=10000)
        for mark in ("\u3164", "\uffa0", "\u115f", "\u1160", "\u2800"):
            with self.subTest(mark=repr(mark)):
                with self.assertRaises(GymError):
                    self.product(name=f"Nước{mark} suối", price=20000)
        self.assertEqual(len(services.list_products(self.conn)), 1)

    def test_first_filler_name_stored_clean(self):
        made = self.product(name="Trà\u3164 đá", price=5000)
        self.assertEqual(made["name"], "Trà đá")
        with self.assertRaises(GymError):
            self.product(name="Trà đá", price=6000)

    def test_expense_category_filler_stripped(self):
        made = services.create_expense(self.conn, {
            "category": "Điện\u3164 nước", "amount_vnd": 1000,
            "spent_on": day(-1)})
        self.assertEqual(made["category"], "Điện nước")
        self.raw(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, 'Nước\u2800sinh hoạt', 2000, '')", (day(-1),))
        cats = [e["category"] for e in services.list_expenses(self.conn)]
        self.assertIn("Nước sinh hoạt", cats)

    def test_by_method_filler_variants_one_row(self):
        prod = self.product()
        for method in ("Momo", "Momo\u3164", "Momo\u2800"):
            self.raw(
                "INSERT INTO sales(product_id, quantity,"
                " product_name_snapshot, total_vnd, method, created_at)"
                " VALUES (?, 1, 'Nuoc', 10000, ?, ?)",
                (prod["id"], method, day(-1) + " 10:00:00"))
        report = services.report_summary(self.conn, day(-1), day(-1))
        self.assertEqual(report["by_method"], [{
            "method": "Momo", "total_count": 3, "total_vnd": 30000}])


class MethodLabelTest(_Base):
    def test_common_labels_sell_and_report(self):
        prod = self.product(stock=20)
        cases = [("CK", "transfer"), ("Thanh toán tiền mặt", "cash"),
                 ("Tiền mặt tại quầy", "cash"),
                 ("Thanh toán chuyển khoản", "transfer"),
                 ("Chuyển khoản qua ngân hàng", "transfer"),
                 ("Quét mã QR", "transfer"), ("Mã QR", "transfer"),
                 ("Chuyển khoản QR", "transfer"),
                 ("Thanh toán QR", "transfer"),
                 ("Internet Banking", "transfer")]
        for raw_method, want in cases:
            with self.subTest(method=raw_method):
                sale = services.create_sale(self.conn, {
                    "product_id": prod["id"], "quantity": 1,
                    "method": raw_method})
                self.assertEqual(sale["method"], want)

    def test_legacy_ck_sale_reopen_and_report(self):
        prod = self.product()
        self.raw(
            "INSERT INTO sales(product_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, 1, 'Nuoc', 40000, 'CK', ?)",
            (prod["id"], day(-1) + " 10:00:00"))
        rows = services.list_sales(self.conn)
        self.assertEqual(rows[0]["method"], "transfer")
        self.reopen()
        stored = self.conn.execute(
            "SELECT method FROM sales").fetchone()[0]
        self.assertEqual(stored, "transfer")
        report = services.report_summary(self.conn, day(-1), day(-1))
        self.assertEqual(report["by_method"], [{
            "method": "transfer", "total_count": 1, "total_vnd": 40000}])

    def test_unknown_method_still_rejected_and_kept(self):
        prod = self.product()
        for raw_method in ("momo", "card"):
            with self.subTest(method=raw_method):
                with self.assertRaises(GymError):
                    services.create_sale(self.conn, {
                        "product_id": prod["id"], "quantity": 1,
                        "method": raw_method})
                self.assertEqual(
                    services._canonical_method(raw_method), raw_method)


class ActiveLabelTest(_Base):
    def test_create_with_vietnamese_active_labels(self):
        for label in ("còn bán", "đang kinh doanh"):
            with self.subTest(label=label):
                made = self.product(is_active=label)
                self.assertEqual(made["is_active"], 1)
        for label in ("tạm ngưng", "tạm ngưng bán", "dừng bán",
                      "không bán", "ngưng kinh doanh"):
            with self.subTest(label=label):
                made = self.product(is_active=label)
                self.assertEqual(made["is_active"], 0)

    def test_legacy_active_label_sells_and_reopens(self):
        prod = self.product(stock=5)
        self.raw("UPDATE products SET is_active = 'còn bán' WHERE id = ?",
                 (prod["id"],))
        self.assertEqual(
            services.get_product(self.conn, prod["id"])["is_active"], 1)
        sale = services.create_sale(self.conn, {
            "product_id": prod["id"], "quantity": 1, "method": "cash"})
        self.assertEqual(sale["total_vnd"], 50000)
        self.raw(
            "UPDATE products SET is_active = 'đang kinh doanh'"
            " WHERE id = ?", (prod["id"],))
        self.reopen()
        stored = self.conn.execute(
            "SELECT is_active FROM products WHERE id = ?",
            (prod["id"],)).fetchone()[0]
        self.assertEqual(stored, 1)

    def test_legacy_stopped_label_stays_stopped(self):
        prod = self.product(stock=5)
        self.raw("UPDATE products SET is_active = 'tạm ngưng' WHERE id = ?",
                 (prod["id"],))
        self.assertEqual(
            services.get_product(self.conn, prod["id"])["is_active"], 0)
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {
                "product_id": prod["id"], "quantity": 1, "method": "cash"})


if __name__ == "__main__":
    unittest.main()
