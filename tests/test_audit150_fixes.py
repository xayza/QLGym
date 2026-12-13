"""Vòng 150: báo cáo/dashboard/chuông sâu lần chín.

Kỳ báo cáo dạng Việt/tên tháng bị từ chối; mốc ngày thuần tên tháng
mất khỏi doanh thu/hội viên mới/lượt vào và đuôi giờ rác vẫn tính
hội viên mới ở tổng quan; lịch sử bảo lưu tên tháng không trừ vắng
at-risk; mã mặt chèn ký tự vô hình bị chuông đếm mặt lạ/trùng;
cột thừa đời cũ lọt qua dashboard/báo cáo.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit150Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test150.db")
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

    def plan(self):
        self._n += 1
        return services.create_plan(self.conn, {
            "name": f"Gói {self._n}", "price_vnd": 300000,
            "duration_months": 1,
        })

    def subscribe(self, member, plan):
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })

    @staticmethod
    def day(offset):
        return (date.today() + timedelta(days=offset)).isoformat()

    @staticmethod
    def month_name_day(offset):
        return (date.today() + timedelta(days=offset)).strftime("%d %b %Y")


class ReportDashboardBell150Test(Audit150Base):
    def test_report_period_variant_dates(self):
        today = date.today()
        for raw in (today.strftime("%d/%m/%Y"),
                    today.strftime("%d %b %Y"),
                    today.strftime("%B %d, %Y"),
                    self.day(0) + " 10:00:00"):
            report = services.report_summary(self.conn, raw, raw)
            self.assertEqual(report["from"], self.day(0), raw)
            self.assertEqual(report["to"], self.day(0), raw)
        with self.assertRaises(services.GymError):
            services.report_summary(
                self.conn, self.day(0) + " 25:99:99", self.day(0))

    def test_month_name_pure_date_moments_counted(self):
        member = self.member()
        sub = self.subscribe(member, self.plan())
        invoice = services.list_invoices(self.conn, member["id"])[0]
        raw = self.month_name_day(0)
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 123000, 'cash', ?)", (invoice["id"], raw))
        self.conn.execute(
            "UPDATE invoices SET issued_at = ? WHERE id = ?",
            (raw, invoice["id"]))
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (raw, member["id"]))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result, source)"
            " VALUES (?, ?, ?, ?, 'accepted', 'face')",
            (member["id"], sub["id"], raw, raw))
        self.conn.commit()
        report = services.report_summary(self.conn)
        dashboard = services.dashboard(self.conn)
        self.assertEqual(report["membership_revenue_vnd"], 123000)
        self.assertEqual(report["new_members"], 1)
        self.assertEqual(report["checkins"], 1)
        self.assertEqual(
            [(row["plan_name"], row["revenue_vnd"])
             for row in report["by_plan"]],
            [(report["by_plan"][0]["plan_name"], 123000)])
        self.assertEqual(dashboard["revenue_today_vnd"], 123000)
        self.assertEqual(dashboard["new_members_month"], 1)
        self.assertEqual(dashboard["checkins_today"], 1)

    def test_garbage_tail_created_not_new_member(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (self.day(0) + " 25:99:99", member["id"]))
        self.conn.commit()
        self.assertEqual(
            services.dashboard(self.conn)["new_members_month"], 0)
        self.assertEqual(services.report_summary(self.conn)["new_members"], 0)

    def test_at_risk_freeze_history_month_name_dates(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?", (self.day(-60), self.day(30), sub["id"]))
        self.conn.execute(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?, ?, ?, ?)",
            (sub["id"], member["id"],
             self.month_name_day(-40), self.month_name_day(10)))
        self.conn.commit()
        self.assertEqual(
            services.list_members(self.conn)[0]["status"], "frozen")
        self.assertEqual(services.report_summary(self.conn)["at_risk"], [])

    def test_bell_face_invisible_code_known_and_deduped(self):
        member = self.member()
        code = member["code"]
        for raw in (code[:2] + "\u200b" + code[2:],
                    "ABC\u200b123", "ABC123", "ＡＢＣ１２３"):
            self.conn.execute(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result, occurred_at)"
                " VALUES (NULL, ?, 'rejected', CURRENT_TIMESTAMP)",
                (raw,))
        self.conn.commit()
        face = [item for item in services.get_notifications(self.conn)
                if item["kind"] == "face"]
        self.assertEqual(
            [item["title"] for item in face],
            ["1 mặt mới chưa gắn hội viên"])

    def test_extra_legacy_columns_not_in_dashboard_report(self):
        member = self.member()
        sub = self.subscribe(member, self.plan())
        for table in ("subscriptions", "checkins", "expenses"):
            self.conn.execute(
                f"ALTER TABLE {table} ADD COLUMN legacy_secret TEXT"
                " DEFAULT 'SECRET150'")
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?", (self.day(-20), self.day(5), sub["id"]))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, CURRENT_TIMESTAMP,"
            " 'accepted', 'face')", (member["id"], sub["id"]))
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd, note)"
            " VALUES (?, 'Điện', 50000, '')", (self.day(0),))
        self.conn.commit()
        dashboard = services.dashboard(self.conn)
        report = services.report_summary(self.conn)
        self.assertNotIn("legacy_secret", dashboard["expiring_soon"][0])
        self.assertNotIn("legacy_secret", dashboard["inside_list"][0])
        self.assertNotIn("legacy_secret", report["expenses"][0])
        self.assertNotIn(
            "legacy_secret", services.list_subscriptions(self.conn)[0])
        self.assertNotIn(
            "legacy_secret", services.list_checkins(self.conn)[0])
        self.assertNotIn(
            "legacy_secret", services.list_expenses(self.conn)[0])


if __name__ == "__main__":
    unittest.main()
