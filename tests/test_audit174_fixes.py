"""Vong ra soat 174 - POS/chi phi sau lan muoi mot.

K1 Huy don gop ton vao san pham cung ten CHI NGUNG BAN khi khong con
    dong nao dang ban: san pham cu da xoa, san pham moi cung ten chi
    ngung ban (ton 1) thi huy don gop 2 cai vao dong ngung ban, ton
    nam trong san pham khong ban duoc (dropdown chi san pham dang ban
    con ton, nut Ban bi khoa), nhat ky lai ghi "(gop ton vao san pham
    cung ten dang dung)" trong khi dong do khong dang dung. Test vong
    99 da khoa "khong gop vao dong ngung ban" khi co dong dang ban;
    nhanh chi co dong ngung ban chua duoc xu ly: phai khoi phuc dong
    cu nhu khi khong co ung vien nao.
K2 Bao cao theo phuong thuc chi dem tien thu hoi vien, bo qua doanh
    thu POS: ban 2 x 50.000d chuyen khoan thi tong doanh thu 400.000d
    (300.000d tien goi + 100.000d POS) nhung by_method chi co cash
    300.000d, cong cac dong by_method khong ra tong doanh thu (tru
    hoan tien). Nay by_method gom ca tien POS theo phuong thuc da
    chuan hoa, tong by_method = doanh thu + hoan tien.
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
        self.db_path = Path(self.tmp.name) / "audit174.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name, price=10000, stock=5, **extra):
        self.seq += 1
        payload = {"name": name, "price_vnd": price, "stock": stock}
        payload.update(extra)
        return services.create_product(self.conn, payload)

    def raw(self, sql, params=()):
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def member_invoice(self, price=300000):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member174 {self.seq}",
            "phone": f"09000174{self.seq:02d}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": self.seq})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0), "promotion_id": None})
        rows = services.list_invoices(self.conn, member["id"])
        self.assertEqual(len(rows), 1)
        return member, rows[0]

    def by_method(self, date_from="", date_to=""):
        report = services.report_summary(self.conn, date_from, date_to)
        return report, {row["method"]: row
                        for row in report["by_method"]}


class CancelMergeInactiveTest(_Base):
    def test_cancel_does_not_merge_into_inactive_only_candidate(self):
        old = self.product("Huy gop", price=8000, stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        stopped = self.product(
            "Huy gop", price=9000, stock=1, is_active=False)
        services.cancel_sale(self.conn, sale["id"])
        # Ton khong nam trong dong ngung ban: khong ban lai duoc.
        self.assertEqual(
            services.get_product(self.conn, stopped["id"])["stock"], 1)
        self.assertEqual(
            services.get_product(self.conn, stopped["id"])["is_active"], 0)
        # Khoi phuc dong cu nhu khi khong co ung vien nao.
        restored = services.get_product(self.conn, old["id"])
        self.assertIsNone(restored["deleted_at"])
        self.assertEqual(restored["is_active"], 1)
        self.assertEqual(restored["stock"], 5)

    def test_cancel_merges_into_active_when_both_exist(self):
        old = self.product("Water", price=10000, stock=5)
        sale = services.create_sale(self.conn, {
            "product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        stopped = self.product(
            "Water", price=9000, stock=1, is_active=False)
        # Dong dang ban cung ten chi chen duoc bang SQL tho (API chan
        # trung ten nhu vong 99).
        self.raw(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES ('Water', 10000, 4, 1)")
        active_id = int(self.conn.execute(
            "SELECT MAX(id) AS id FROM products").fetchone()["id"])
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, active_id)["stock"], 6)
        self.assertEqual(
            services.get_product(self.conn, stopped["id"])["stock"], 1)
        with self.assertRaises(GymError):
            services.get_product(self.conn, old["id"])

    def test_cancel_restores_deleted_when_no_candidate(self):
        old = self.product("Huy khoi phuc", price=7000, stock=3)
        sale = services.create_sale(self.conn, {
            "product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        services.cancel_sale(self.conn, sale["id"])
        restored = services.get_product(self.conn, old["id"])
        self.assertIsNone(restored["deleted_at"])
        self.assertEqual(restored["stock"], 3)


class ReportByMethodPosTest(_Base):
    def test_by_method_includes_pos_sales(self):
        _, invoice = self.member_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"}, 1)
        product = self.product("Bao cao POS", price=50000, stock=10)
        services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 2,
            "method": "transfer"})
        report, by_method = self.by_method(day(-1), day(1))
        self.assertEqual(report["revenue_vnd"], 400000)
        self.assertEqual(report["membership_revenue_vnd"], 300000)
        self.assertEqual(report["pos_revenue_vnd"], 100000)
        self.assertEqual(by_method["cash"]["total_vnd"], 300000)
        self.assertEqual(by_method["cash"]["total_count"], 1)
        self.assertEqual(by_method["transfer"]["total_vnd"], 100000)
        self.assertEqual(by_method["transfer"]["total_count"], 1)
        # Tong theo phuong thuc = tong doanh thu + hoan tien.
        self.assertEqual(
            sum(row["total_vnd"] for row in report["by_method"]),
            report["revenue_vnd"] + report["refunds_vnd"])

    def test_by_method_pos_variant_methods_grouped(self):
        product = self.product("POS bien the", price=10000, stock=10)
        services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 1,
            "method": "VietQR"})
        services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 1,
            "method": "Tiền mặt"})
        # Neo hom qua thay vi 10:00 hom nay (vong 184): suite chay sang
        # som (00:xx) thi 10:00 hom nay con o tuong lai so voi cutoff
        # nen ban ghi bi loai dung luat vong 90, test do chu khong phai
        # code do — cung bay nhu vong 174/175 tung sua.
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, 'Cu', 7000, 'ＣＡＳＨ', ?)",
            (product["id"], day(-1) + " 10:00:00"))
        _, by_method = self.by_method(day(-1), day(1))
        self.assertEqual(by_method["transfer"]["total_vnd"], 10000)
        self.assertEqual(by_method["transfer"]["total_count"], 1)
        self.assertEqual(by_method["cash"]["total_vnd"], 17000)
        self.assertEqual(by_method["cash"]["total_count"], 2)

    def test_by_method_pos_legacy_month_name_date(self):
        product = self.product("POS thang", price=30000, stock=5)
        # 00:00 hôm nay (không dùng 10:00 như bản đầu): giờ naive
        # được đọc theo giờ địa phương/UTC thì ở New York 10:00 hôm
        # nay vẫn ở tương lai so với cutoff nên bị loại đúng luật
        # vòng 90, test đỏ chứ không phải code đỏ.
        stamp = TODAY.strftime("%d %b %Y 00:00:00")
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, 'Cu', 30000, 'cash', ?)",
            (product["id"], stamp))
        report, by_method = self.by_method(day(-1), day(1))
        self.assertEqual(report["pos_revenue_vnd"], 30000)
        self.assertEqual(by_method["cash"]["total_vnd"], 30000)

    def test_by_method_pos_future_sale_excluded(self):
        product = self.product("POS tuong lai", price=40000, stock=5)
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?, NULL, 1, 'Cu', 40000, 'cash', ?)",
            (product["id"], day(1) + " 10:00:00"))
        report, by_method = self.by_method(day(-1), day(0))
        self.assertEqual(report["pos_revenue_vnd"], 0)
        self.assertEqual(by_method, {})

    def test_by_method_stays_gross_after_refund(self):
        member, invoice = self.member_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"}, 1)
        product = self.product("POS hoan", price=50000, stock=10)
        services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 2,
            "method": "transfer"})
        # Neo hom qua thay vi 10:00 hom nay (vong 184): xem ghi chu o
        # test_by_method_pos_variant_methods_grouped.
        self.raw(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " created_at) VALUES (?, ?, 50000, ?)",
            (invoice["id"], member["id"], day(-1) + " 10:00:00"))
        report, by_method = self.by_method(day(-1), day(1))
        self.assertEqual(report["revenue_vnd"], 350000)
        self.assertEqual(report["refunds_vnd"], 50000)
        self.assertEqual(by_method["cash"]["total_vnd"], 300000)
        self.assertEqual(by_method["transfer"]["total_vnd"], 100000)
        self.assertEqual(
            sum(row["total_vnd"] for row in report["by_method"]),
            report["revenue_vnd"] + report["refunds_vnd"])


if __name__ == "__main__":
    unittest.main()
