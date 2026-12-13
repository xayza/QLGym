"""Vòng rà soát 189 — POS/chi phí sâu lần mười hai (56/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- G1 Hủy đơn khi dòng sản phẩm mất hẳn (xóa cứng lúc tắt FK) mà còn
  sản phẩm cùng tên đang bán: cancel_sale chỉ tìm ứng viên gộp tồn
  khi dòng sản phẩm còn đó với deleted_at đã đặt, nên dòng mất hẳn
  thì tồn hoàn biến mất (đơn bị xóa, dòng cùng tên đang bán không
  được cộng tồn). Nay khi dòng sản phẩm không còn, lấy tên từ
  snapshot lúc bán để tìm ứng viên gộp như nhánh xóa mềm; không có
  dòng cùng tên đang bán thì chỉ xóa đơn như cũ.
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


def stamp_yesterday_10h() -> str:
    # 10:00 naive (UTC) ngày hôm qua: ở cả 3 múi giờ vẫn là ngày hôm qua.
    return day(-1) + " 10:00:00"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit189.db"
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

    def sell(self, product, qty=2, **kw):
        payload = {"product_id": product["id"], "quantity": qty,
                   "method": "cash"}
        payload.update(kw)
        return services.create_sale(self.conn, payload)

    def raw(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        return cur

    def get_product(self, pid):
        return services.get_product(self.conn, pid)

    def stock(self, pid):
        return self.get_product(pid)["stock"]


class CancelHardDeletedMergeTest(_Base):
    def test_cancel_merges_into_active_same_name_after_hard_delete(self):
        a = self.product(name="Nuoc suoi gop", stock=10)
        sale = self.sell(a, qty=2)
        self.assertEqual(self.stock(a["id"]), 8)
        self.raw("DELETE FROM products WHERE id = ?", (a["id"],))
        b = self.product(name="Nuoc suoi gop", stock=5)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(self.stock(b["id"]), 7)

    def test_cancel_merges_only_into_active_after_hard_delete(self):
        a = self.product(name="Nuoc suoi gop 2", stock=10)
        sale = self.sell(a, qty=2)
        self.raw("DELETE FROM products WHERE id = ?", (a["id"],))
        # Chi con dong cung ten ngung ban: khong gop, chi xoa don.
        b = self.product(name="Nuoc suoi gop 2", stock=5,
                         is_active=False)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(self.stock(b["id"]), 5)

    def test_cancel_hard_deleted_no_replacement_deletes_cleanly(self):
        a = self.product(name="Nuoc suoi mat", stock=10)
        sale = self.sell(a, qty=2)
        self.raw("DELETE FROM products WHERE id = ?", (a["id"],))
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM sales WHERE id = ?",
                (sale["id"],)).fetchone()[0], 0)

    def test_cancel_hard_deleted_invisible_snapshot_no_merge(self):
        a = self.product(name="Nuoc suoi vo hinh", stock=10)
        sale = self.sell(a, qty=2)
        self.raw("DELETE FROM products WHERE id = ?", (a["id"],))
        # Snapshot chi ky tu vo hinh: khong dung nhan du phong lam khoa
        # gop, chi xoa don (nhu vong 129).
        self.raw("UPDATE sales SET product_name_snapshot = ? WHERE id = ?",
                 ("\u200b", sale["id"]))
        b = self.product(name="Sản phẩm không tên", stock=5)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(self.stock(b["id"]), 5)


class ByMethodJunkTest(_Base):
    def test_by_method_junk_method_reconciles(self):
        # Phuong thuc rac doi cu ("momo") giu nguyen van nhu thiet ke
        # _canonical_method, nhung tong cac dong van bang doanh thu +
        # hoan tien.
        p = self.product(name="Keo ngam", stock=10)
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, ?, 40000, 'momo', ?)",
            (p["id"], "Keo ngam", stamp_yesterday_10h()))
        rep = services.report_summary(self.conn, day(-1), day(-1))
        methods = {row["method"]: row["total_vnd"]
                   for row in rep["by_method"]}
        self.assertEqual(rep["pos_revenue_vnd"], 40000)
        self.assertEqual(rep["revenue_vnd"], 40000)
        self.assertEqual(sum(methods.values()),
                         rep["revenue_vnd"] + rep["refunds_vnd"])


class ExpenseDateTest(_Base):
    def test_spent_on_vietnamese_with_time(self):
        ex = services.create_expense(self.conn, {
            "category": "Dien nuoc", "amount_vnd": 100000,
            "spent_on": "11/12/2026 15:30"})
        self.assertEqual(ex["spent_on"], "2026-12-11")

    def test_spent_on_english_month_comma(self):
        ex = services.create_expense(self.conn, {
            "category": "Dien nuoc", "amount_vnd": 100000,
            "spent_on": "Dec 11, 2026"})
        self.assertEqual(ex["spent_on"], "2026-12-11")

    def test_spent_on_iso_with_offset(self):
        ex = services.create_expense(self.conn, {
            "category": "Dien nuoc", "amount_vnd": 100000,
            "spent_on": "2026-12-11T15:30:00+07:00"})
        self.assertEqual(ex["spent_on"], "2026-12-11")


class ExpectedPriceVersionTest(_Base):
    def test_expected_price_float_string_rejected(self):
        p = self.product()
        with self.assertRaises(GymError):
            self.sell(p, qty=1, expected_price_vnd="50000.0")

    def test_expected_version_decimal_zero_string_ok(self):
        p = self.product()
        services.update_product(self.conn, p["id"], {"stock": 9})
        services.update_product(self.conn, p["id"], {"stock": 8})
        self.assertEqual(self.get_product(p["id"])["version"], 2)
        out = services.update_product(
            self.conn, p["id"], {"stock": 7, "expected_version": "2.0"})
        self.assertEqual(out["stock"], 7)


class CancelMergeOverCapTest(_Base):
    def test_cancel_merge_over_million_cap(self):
        # Gop ton vuot tran nhap 10^6 duoc, nhu giu gia tri vuot tran
        # doi cu khi sua san pham (vong 129).
        a = self.product(name="Nuoc gop tran", stock=10)
        sale = self.sell(a, qty=2)
        self.raw("UPDATE products SET deleted_at = CURRENT_TIMESTAMP"
                 " WHERE id = ?", (a["id"],))
        b = self.product(name="Nuoc gop tran", stock=999999)
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(self.stock(b["id"]), 1000001)


class FallbackNameGuardTest(_Base):
    def test_create_product_with_fallback_label_name(self):
        # Ten dung nhan du phong van tao duoc; san pham doi cu ten chi
        # ky tu vo hinh hien cung nhan nay (ghi nhan thiet ke, khong
        # dung nhan du phong lam khoa gop/doi chieu).
        p = self.product(name="Sản phẩm không tên")
        self.assertEqual(p["name"], "Sản phẩm không tên")
        self.raw("INSERT INTO products(name, price_vnd, stock, is_active)"
                 " VALUES (?, 10000, 3, 1)", ("\u200b",))
        names = [item["name"] for item in services.list_products(self.conn)]
        self.assertEqual(names.count("Sản phẩm không tên"), 2)


class SaleVariantGuardTest(_Base):
    def test_product_id_true_rejected(self):
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {
                "product_id": True, "quantity": 1, "method": "cash"})

    def test_cancel_legacy_quantity_2_5_restores_1(self):
        p = self.product(stock=10)
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, '2.5', ?, 125000, 'cash', ?)",
            (p["id"], p["name"], stamp_yesterday_10h()))
        sale_id = self.conn.execute(
            "SELECT id FROM sales ORDER BY id DESC LIMIT 1").fetchone()[0]
        services.cancel_sale(self.conn, sale_id)
        self.assertEqual(self.stock(p["id"]), 11)

    def test_cancel_restores_into_inactive_product(self):
        p = self.product(stock=10)
        sale = self.sell(p, qty=2)
        self.assertEqual(self.stock(p["id"]), 8)
        services.update_product(self.conn, p["id"], {"is_active": False})
        services.cancel_sale(self.conn, sale["id"])
        got = self.get_product(p["id"])
        self.assertEqual(got["stock"], 10)
        self.assertEqual(got["is_active"], 0)


class ReportLegacyGuardTest(_Base):
    def test_future_legacy_expense_excluded_from_report(self):
        self.raw(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, 'Tuong lai', 999000, '')",
            (day(1),))
        rep = services.report_summary(self.conn, day(-1), day(1))
        self.assertEqual(rep["expenses_vnd"], 0)

    def test_date_only_sale_counts_pos_revenue(self):
        p = self.product(name="Banh date-only", stock=10)
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, ?, 30000, 'cash', ?)",
            (p["id"], "Banh date-only", day(-1)))
        rep = services.report_summary(self.conn, day(-1), day(-1))
        self.assertEqual(rep["pos_revenue_vnd"], 30000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
