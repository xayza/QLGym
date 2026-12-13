"""Vòng 135: báo cáo/tổng quan/chuông sâu lần tám.

Doanh thu mồ côi cộng sau khi đã sắp xếp làm dòng Không rõ gói xếp
sai thứ tự; gói hết buổi vẫn nhắc sắp hết hạn (và gói nối tiếp hết
buổi dập nhắc); gói phổ biến đếm trạng thái lạ; báo cáo đếm lượt
vào/giờ cao điểm của hội viên đã xóa/không tồn tại lệch tổng quan;
at-risk hiện hạn của gói bảo lưu thay vì gói đang tập được.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit135Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test135.db")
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
            "phone": f"090901{self._n:04d}",
        })

    def plan(self, name=None):
        self._n += 1
        return services.create_plan(self.conn, {
            "name": name or f"Gói {self._n}",
            "price_vnd": 300000,
            "duration_months": 1,
            "session_limit": self._n,
        })

    def subscribe(self, member, plan):
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })

    @staticmethod
    def day(offset):
        return (date.today() + timedelta(days=offset)).isoformat()


class ReportDashboardBell135Test(Audit135Base):
    def test_by_plan_orphan_revenue_resorted(self):
        member = self.member()
        sub = self.subscribe(member, self.plan())
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"})
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (99999, 500000, 'cash', CURRENT_TIMESTAMP)")
        self.conn.commit()
        by_plan = services.report_summary(self.conn)["by_plan"]
        self.assertEqual(
            [(row["plan_name"], row["revenue_vnd"]) for row in by_plan],
            [("Không rõ gói", 500000), (by_plan[1]["plan_name"], 100000)])
        self.assertNotEqual(by_plan[1]["plan_name"], "Không rõ gói")

    def test_expiring_excludes_exhausted_and_next_exhausted(self):
        exhausted = self.member("Hết buổi")
        sub = self.subscribe(exhausted, self.plan())
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " sessions_total = 2, sessions_used = 2 WHERE id = ?",
            (self.day(-20), self.day(5), sub["id"]))
        normal = self.member("Bình thường")
        plan = self.plan()
        sub2 = self.subscribe(normal, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?", (self.day(-20), self.day(5), sub2["id"]))
        # Gói nối tiếp đã hết buổi không dập nhắc gói hiện tại.
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, sessions_total, sessions_used)"
            " VALUES (?, ?, ?, ?, 'active', 2, 2)",
            (normal["id"], plan["id"], self.day(6), self.day(36)))
        self.conn.commit()
        expiring = services.dashboard(self.conn)["expiring_soon"]
        self.assertEqual(
            [item["member_id"] for item in expiring], [normal["id"]])
        bell = services.get_notifications(self.conn)
        self.assertEqual(
            [item["member_id"] for item in bell
             if item["kind"] == "expiring"], [normal["id"]])

    def test_popular_plans_only_active_or_expired(self):
        member = self.member()
        plan = self.plan("Gói lạ")
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET status = 'pending' WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        popular = {
            row["name"]: row["total"]
            for row in services.dashboard(self.conn)["popular_plans"]}
        self.assertEqual(popular.get("Gói lạ"), 0)

    def test_report_checkins_exclude_deleted_and_orphan(self):
        member = self.member()
        sub = self.subscribe(member, self.plan())
        moment = (datetime.now(timezone.utc)
                  - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        for member_id, sub_id in ((member["id"], sub["id"]), (99999, None)):
            self.conn.execute(
                "INSERT INTO checkins(member_id, subscription_id,"
                " checkin_at, checkout_at, result, source)"
                " VALUES (?, ?, ?, ?, 'accepted', 'face')",
                (member_id, sub_id, moment, moment))
        self.conn.execute(
            "UPDATE members SET deleted_at = CURRENT_TIMESTAMP"
            " WHERE id = ?", (member["id"],))
        self.conn.commit()
        report = services.report_summary(self.conn)
        dashboard = services.dashboard(self.conn)
        self.assertEqual(report["checkins"], 0)
        self.assertEqual(report["peak_hours"], [])
        self.assertEqual(report["checkins"], dashboard["checkins_today"])

    def test_at_risk_end_date_from_usable_subscription(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?", (self.day(-60), self.day(10), sub["id"]))
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (member["id"], plan["id"], self.day(-60), self.day(90),
             self.day(-1), self.day(30)))
        self.conn.commit()
        at_risk = services.report_summary(self.conn)["at_risk"]
        self.assertEqual(len(at_risk), 1)
        self.assertEqual(at_risk[0]["end_date"], self.day(10))


if __name__ == "__main__":
    unittest.main()
