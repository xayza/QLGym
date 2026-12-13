"""Vòng 165: báo cáo/dashboard/chuông sâu lần mười.

Báo cáo theo gói tách thành hai dòng khi snapshot tên gói của cùng
một gói chỉ khác hoa/thường (dữ liệu đời cũ chèn lúc app đang chạy):
doanh thu một gói hiện thành hai dòng, tổng từng dòng sai lệch.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit165Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test165.db")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self._n = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội viên"):
        self._n += 1
        return services.create_member(self.conn, {
            "full_name": f"{name} {self._n}",
            "phone": f"090904{self._n:04d}",
        })

    def plan(self, name="Gói 6 tháng", price=1500000, months=6):
        return services.create_plan(self.conn, {
            "name": name, "price_vnd": price, "duration_months": months,
        })

    def subscribe(self, member, plan):
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })

    def pay_in_full(self, member):
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"],
            "amount_vnd": invoice["total_vnd"],
            "method": "cash",
        })

    @staticmethod
    def day(offset):
        return (date.today() + timedelta(days=offset)).isoformat()

    def report(self):
        return services.report_summary(
            self.conn, self.day(-30), self.day(0))


class ReportByPlan165Test(Audit165Base):
    def test_by_plan_merges_snapshot_case_variant(self):
        plan = self.plan()
        first = self.member("Một")
        second = self.member("Hai")
        self.subscribe(first, plan)
        other = self.subscribe(second, plan)
        # Snapshot đời cũ chỉ khác hoa/thường với tên gói.
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot=?"
            " WHERE id=?", ("gói 6 tháng", other["id"]))
        self.conn.commit()
        self.pay_in_full(first)
        self.pay_in_full(second)
        rows = self.report()["by_plan"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plan_name"], "Gói 6 tháng")
        self.assertEqual(rows[0]["invoices"], 2)
        self.assertEqual(rows[0]["revenue_vnd"], 3000000)

    def test_by_plan_keeps_renamed_plan_history(self):
        # Gói đã đổi tên: snapshot cũ và mới là hai dòng lịch sử
        # (vòng 45: sửa tên gói không viết lại doanh thu theo gói).
        plan = self.plan()
        first = self.member("Một")
        second = self.member("Hai")
        self.subscribe(first, plan)
        other = self.subscribe(second, plan)
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot=?"
            " WHERE id=?", ("Gói VIP", other["id"]))
        self.conn.commit()
        self.pay_in_full(first)
        self.pay_in_full(second)
        rows = self.report()["by_plan"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            sorted(row["plan_name"] for row in rows),
            ["Gói 6 tháng", "Gói VIP"])

    def test_by_plan_different_plans_case_variant_merge(self):
        # Hai gói khác nhau mà tên chỉ khác hoa/thường cũng gộp một
        # dòng như hai gói khác nhau cùng tên snapshot (vòng 60).
        plan_a = self.plan("Gói VIP", 1500000, 6)
        plan_b = self.plan("gói vip", 800000, 3)
        first = self.member("Một")
        second = self.member("Hai")
        self.subscribe(first, plan_a)
        self.subscribe(second, plan_b)
        self.pay_in_full(first)
        self.pay_in_full(second)
        rows = self.report()["by_plan"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["revenue_vnd"], 2300000)
        self.assertEqual(rows[0]["invoices"], 2)

    def test_by_plan_unknown_still_merged(self):
        # Hóa đơn mồ côi (không có đăng ký) vẫn một dòng Không rõ gói.
        plan = self.plan()
        member = self.member("Một")
        sub = self.subscribe(member, plan)
        self.pay_in_full(member)
        self.conn.execute(
            "INSERT INTO invoices (member_id, subscription_id, code,"
            " total_vnd, discount_vnd, paid_vnd, status, issued_at,"
            " due_date) VALUES (?, NULL, 'HD999991', 500000, 0, 0,"
            " 'unpaid', ?, ?)",
            (member["id"], self.day(0), self.day(7)))
        orphan_id = self.conn.execute(
            "SELECT id FROM invoices WHERE code='HD999991'").fetchone()[0]
        services.record_payment(self.conn, {
            "invoice_id": orphan_id, "amount_vnd": 500000,
            "method": "cash",
        })
        self.conn.commit()
        rows = self.report()["by_plan"]
        unknown = [row for row in rows
                   if row["plan_name"] == "Không rõ gói"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0]["revenue_vnd"], 500000)
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
