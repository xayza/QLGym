"""Vòng rà soát 114 — POS/chi phí sâu lần sáu.

DP1 Sản phẩm biến thể chèn lúc app đang chạy (deleted_at 'false',
    giá/tồn/version BLOB/toàn giác/nhóm nghìn) biến mất khỏi danh
    sách/chuông, tạo trùng được, bán trừ kho sai và version reset.
DP2 Đơn bán biến thể runtime (mã liên kết, thành tiền, giờ epoch/
    legacy, hội viên deleted_at 'false') mất tên khách, doanh thu
    dashboard/báo cáo tính sai; hủy đơn không gộp vào sản phẩm
    cùng tên deleted_at 'false'.
DP3 Chi phí biến thể runtime (ngày dd-mm-yyyy/toàn giác, số tiền
    BLOB/toàn giác/nhóm nghìn/âm) mất khỏi lọc kỳ/báo cáo/lợi
    nhuận, nhật ký xóa ghi 0đ/nguyên văn.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


def fullwidth(value: object) -> str:
    return str(value).translate(
        str.maketrans("0123456789", "０１２３４５６７８９"))


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit114.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member114 {self.seq}",
            "phone": f"09000114{self.seq:02d}",
        })

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(self.conn, {
            "name": name, "price_vnd": price, "stock": stock, **extra})

    def raw_update(self, table, row_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE {table} SET {assignments} WHERE id = ?",
            (*fields.values(), row_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def raw_insert(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(sql, params)
        row_id = int(cur.lastrowid)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        return row_id


class ProductRuntimeVariantTest(_Base):
    def test_deleted_false_product_listed_sold_and_version_kept(self):
        product = self.product(name="Ｗａｔｅｒ", stock=5)
        self.raw_update(
            "products", product["id"],
            name="Ｗａｔｅｒ\u200b", price_vnd="１０.０００",
            stock="３", is_active="ｙｅｓ", version="３",
            deleted_at="false", created_at=b"2026-12-09 10:00:00",
            updated_at="２０２６-１２-０９ １１:００:００")

        listed = services.list_products(self.conn)
        self.assertEqual([item["id"] for item in listed], [product["id"]])
        got = services.get_product(self.conn, product["id"])
        json.dumps(got)
        self.assertEqual(got["name"], "Water")
        self.assertEqual(got["price_vnd"], 10000)
        self.assertEqual(got["stock"], 3)
        self.assertEqual(got["is_active"], 1)
        self.assertEqual(got["version"], 3)
        self.assertIsNone(got["deleted_at"])
        self.assertIn(
            "Water sắp hết hàng",
            {item["title"] for item in services.get_notifications(
                self.conn, role="admin")})
        with self.assertRaises(services.GymError):
            self.product(name="Water", stock=1)

        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 2,
            "expected_price_vnd": 10000})
        self.assertEqual(sale["total_vnd"], 20000)
        got = services.get_product(self.conn, product["id"])
        self.assertEqual(got["stock"], 1)
        self.assertEqual(got["version"], 4)

        updated = services.update_product(
            self.conn, product["id"],
            {"stock": 6, "expected_version": "４"})
        self.assertEqual(updated["stock"], 6)
        self.assertEqual(updated["version"], 5)
        deleted = services.delete_product(self.conn, product["id"])
        self.assertEqual(deleted, {"id": product["id"], "deleted": True})
        self.assertEqual(services.list_products(self.conn), [])
        raw_version = self.conn.execute(
            "SELECT version FROM products WHERE id = ?",
            (product["id"],)).fetchone()["version"]
        self.assertEqual(raw_version, 6)


class SaleRuntimeVariantTest(_Base):
    def test_variant_sale_names_and_revenue(self):
        member = self.member()
        product = self.product(name="Nước thật", stock=5)
        self.raw_update("members", member["id"], deleted_at="false")
        sale_id = self.raw_insert(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_by,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(product["id"]).encode(), fullwidth(member["id"]),
             "２", "\u200b\u202e", "２０.０００",
             "ＣＡＳＨ".encode(), fullwidth(1),
             str(int(time.time()) - 60)))
        # Thành tiền âm đời cũ không được trừ doanh thu POS.
        self.raw_insert(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, 'Âm', '-5000', 'cash',"
            " CURRENT_TIMESTAMP)",
            (product["id"],))

        listed = services.list_sales(self.conn)
        json.dumps(listed)
        sale = next(item for item in listed if item["id"] == sale_id)
        self.assertEqual(sale["product_id"], product["id"])
        self.assertEqual(sale["member_id"], member["id"])
        self.assertEqual(sale["member_name"], member["full_name"])
        self.assertFalse(sale["member_deleted"])
        self.assertEqual(sale["product_name"], "Nước thật")
        self.assertEqual(sale["quantity"], 2)
        self.assertEqual(sale["total_vnd"], 20000)
        self.assertEqual(sale["method"], "cash")
        self.assertEqual(sale["created_by"], 1)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual([item["id"] for item in detail["sales"]], [sale_id])
        self.assertEqual(
            services.dashboard(self.conn)["revenue_today_vnd"], 20000)
        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat())
        self.assertEqual(report["pos_revenue_vnd"], 20000)
        self.assertEqual(report["revenue_vnd"], 20000)

    def test_cancel_merges_into_deleted_false_same_name(self):
        old = self.product(name="Water", stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        candidate = self.product(name="Water", stock=4)
        self.raw_update(
            "products", candidate["id"], stock="４", version="３",
            deleted_at="\u200b")
        services.cancel_sale(self.conn, sale["id"])
        got = services.get_product(self.conn, candidate["id"])
        self.assertEqual(got["stock"], 6)
        self.assertEqual(got["version"], 4)
        self.assertEqual(
            [item["id"] for item in services.list_products(self.conn)],
            [candidate["id"]])


class ExpenseRuntimeVariantTest(_Base):
    def test_variant_expenses_in_period_report_and_delete_audit(self):
        first_id = self.raw_insert(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, ?, ?, ?)",
            (TODAY.strftime("%d-%m-%Y"), " Ｄｉｅｎ\u200b ",
             "１００.０００", "thang\u202e nay"))
        second_id = self.raw_insert(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, ?, ?, ?)",
            (fullwidth(TODAY.isoformat()), "Nuoc", b"50000", ""))
        negative_id = self.raw_insert(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, 'Âm', '-50000', '')",
            (TODAY.isoformat(),))
        invalid_id = self.raw_insert(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES ('2026-02-30', 'Hỏng ngày', 70000, '')")

        listed = services.list_expenses(
            self.conn, TODAY.isoformat(), TODAY.isoformat())
        json.dumps(listed)
        by_id = {item["id"]: item for item in listed}
        self.assertEqual(set(by_id), {first_id, second_id, negative_id})
        self.assertEqual(by_id[negative_id]["amount_vnd"], 0)
        self.assertEqual(by_id[first_id]["spent_on"], TODAY.isoformat())
        self.assertEqual(by_id[first_id]["category"], "Dien")
        self.assertEqual(by_id[first_id]["amount_vnd"], 100000)
        self.assertNotIn("\u202e", by_id[first_id]["note"])
        self.assertEqual(by_id[second_id]["spent_on"], TODAY.isoformat())
        self.assertEqual(by_id[second_id]["amount_vnd"], 50000)
        self.assertNotIn(invalid_id, by_id)
        self.assertIn(
            invalid_id,
            {item["id"] for item in services.list_expenses(self.conn)})

        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat())
        self.assertEqual(report["expenses_vnd"], 150000)
        self.assertEqual(report["profit_vnd"], -150000)
        self.assertEqual(
            {item["id"] for item in report["expenses"]},
            {first_id, second_id, negative_id})

        services.delete_expense(self.conn, first_id, 1)
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'delete_expense'"
            " ORDER BY id DESC LIMIT 1").fetchone()["detail"]
        self.assertIn("Dien", detail)
        self.assertIn("100.000đ", detail)
        self.assertIn(TODAY.isoformat(), detail)


if __name__ == "__main__":
    unittest.main()
