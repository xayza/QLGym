"""Vòng 120: báo cáo/dashboard/chuông sâu lần sáu.

Biến thể chèn lúc app đang chạy (chưa qua migration mở DB) còn lọt
qua SQL nguyên văn ở doanh thu/báo cáo theo gói/phương thức/giờ cao
điểm/hội viên mới/at-risk, doanh thu/sắp hết hạn/gói phổ biến của
dashboard; chuông đếm mặt đã gắn mã + mặt ghi giờ tương lai là mặt lạ.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit120Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test120.db")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self._phone = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội viên"):
        self._phone += 1
        return services.create_member(self.conn, {
            "full_name": f"{name} {self._phone}",
            "phone": f"090900{self._phone:04d}",
        })

    def plan(self, months=1, name=None):
        return services.create_plan(self.conn, {
            "name": name or f"{months} tháng",
            "price_vnd": 300000 * months,
            "duration_months": months,
        })

    def subscribe(self, member, plan, **extra):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)

    @staticmethod
    def local_text(moment=None):
        moment = moment or (datetime.now() - timedelta(seconds=30))
        return moment.strftime("%d-%m-%Y %H:%M:%S")


class ReportRuntimeVariantTest(Audit120Base):
    def test_report_money_plan_method_peak_new_member_variants(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        local = self.local_text()
        epoch = str(int((datetime.now(timezone.utc)
                         - timedelta(seconds=20)).timestamp()))
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (local, member["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET member_id = ?, plan_id = ?,"
            " plan_name_snapshot = ? WHERE id = ?",
            (str(member["id"]).encode(), "１", "\u200b", sub["id"]))
        self.conn.execute(
            "UPDATE invoices SET subscription_id = ?, issued_at = ?"
            " WHERE id = ?", ("１", local, invoice["id"]))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, ?, ?, ?)",
            ("１", "３００.０００", "ＣＡＳＨ", local))
        # Tiền mồ côi biến thể vẫn vào Không rõ gói để khớp tổng.
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, ?, ?, ?)", (999, b"20.000", b"cash", local))
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " created_at) VALUES (?, ?, ?, ?)",
            (invoice["id"], member["id"], "５００００", epoch))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, ?, ?, 'face')",
            (str(member["id"]).encode(), sub["id"], local,
             "Ａｃｃｅｐｔｅｄ"))
        self.conn.commit()

        report = services.report_summary(self.conn)
        json.dumps(report)
        self.assertEqual(report["membership_revenue_vnd"], 320000)
        self.assertEqual(report["refunds_vnd"], 50000)
        self.assertEqual(report["revenue_vnd"], 270000)
        by_plan = {row["plan_name"]: row for row in report["by_plan"]}
        self.assertEqual(by_plan["1 tháng"]["invoices"], 1)
        self.assertEqual(by_plan["1 tháng"]["revenue_vnd"], 250000)
        self.assertEqual(by_plan["Không rõ gói"]["revenue_vnd"], 20000)
        by_method = {row["method"]: row for row in report["by_method"]}
        self.assertEqual(by_method["cash"]["total_count"], 2)
        self.assertEqual(by_method["cash"]["total_vnd"], 320000)
        self.assertEqual(report["new_members"], 1)
        self.assertEqual(report["checkins"], 1)
        self.assertEqual(sum(r["total"] for r in report["peak_hours"]), 1)
        self.assertEqual(report["inside_now"], 1)

    def test_date_only_and_negative_amount_variants(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        today = services.today()
        date_only = today.strftime("%d-%m-%Y")
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (date_only, member["id"]))
        self.conn.execute(
            "UPDATE invoices SET issued_at = ? WHERE id = ?",
            (date_only, invoice["id"]))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, ?, 'cash', ?)",
            (invoice["id"], "１００.０００", date_only))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, ?, 'cash', ?)",
            (invoice["id"], "-50000", date_only))
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " created_at) VALUES (?, ?, ?, ?)",
            (invoice["id"], member["id"], b"10.000", date_only))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, ?, 'accepted', 'manual')",
            (member["id"], sub["id"], date_only))
        self.conn.commit()

        report = services.report_summary(self.conn)
        self.assertEqual(report["membership_revenue_vnd"], 100000)
        self.assertEqual(report["refunds_vnd"], 10000)
        self.assertEqual(report["revenue_vnd"], 90000)
        self.assertEqual(report["new_members"], 1)
        self.assertEqual(report["checkins"], 1)
        self.assertEqual(report["peak_hours"], [{"hour": 0, "total": 1}])


class DashboardRuntimeVariantTest(Audit120Base):
    def test_dashboard_revenue_expiring_popular_and_bell(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        today = services.today()
        local = self.local_text()
        self.conn.execute(
            "UPDATE plans SET deleted_at = 'false' WHERE id = ?",
            (plan["id"],))
        self.conn.execute(
            "UPDATE subscriptions SET status = 'Ａｃｔｉｖｅ',"
            " member_id = ?, plan_id = '１', start_date = ?,"
            " end_date = ?, plan_name_snapshot = ? WHERE id = ?",
            (str(member["id"]).encode(),
             (today - timedelta(days=20)).strftime("%d-%m-%Y"),
             (today + timedelta(days=5)).strftime("%d-%m-%Y"),
             "\u200b", sub["id"]))
        # Gói đã hủy biến thể không tính lượt gói phổ biến.
        other = self.member()
        cancelled = self.subscribe(other, plan)
        self.conn.execute(
            "UPDATE subscriptions SET status = 'Ｃａｎｃｅｌｌｅｄ',"
            " plan_id = '１' WHERE id = ?", (cancelled["id"],))
        # Đã có gói nối tiếp biến thể thì không nhắc sắp hết hạn.
        renewed_member = self.member()
        renewed = self.subscribe(renewed_member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((today + timedelta(days=5)).isoformat(), renewed["id"]))
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status) VALUES (?, ?, ?, ?, 'Ａｃｔｉｖｅ')",
            (str(renewed_member["id"]).encode(), "１",
             (today + timedelta(days=6)).strftime("%d-%m-%Y"),
             (today + timedelta(days=36)).strftime("%d-%m-%Y")))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, ?, 'cash', ?)",
            (invoice["id"], "３００.０００", local))
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " created_at) VALUES (?, ?, ?, ?)",
            (invoice["id"], member["id"], "５００００", local))
        self.conn.commit()

        dash = services.dashboard(self.conn)
        json.dumps(dash)
        self.assertEqual(dash["revenue_today_vnd"], 250000)
        self.assertEqual(dash["revenue_month_vnd"], 250000)
        expiring_ids = {row["member_id"] for row in dash["expiring_soon"]}
        self.assertIn(member["id"], expiring_ids)
        self.assertNotIn(renewed_member["id"], expiring_ids)
        row = next(r for r in dash["expiring_soon"]
                   if r["member_id"] == member["id"])
        self.assertEqual(row["plan_name"], "1 tháng")
        self.assertEqual(row["end_date"],
                         (today + timedelta(days=5)).isoformat())
        self.assertEqual(row["days_remaining"], 5)
        popular = {row["id"]: row for row in dash["popular_plans"]}
        self.assertEqual(popular[plan["id"]]["total"], 3)
        bell = services.get_notifications(self.conn)
        self.assertTrue(any(
            item["kind"] == "expiring"
            and item["member_id"] == member["id"] for item in bell), bell)
        self.assertFalse(any(
            item["kind"] == "expiring"
            and item["member_id"] == renewed_member["id"]
            for item in bell), bell)


class AtRiskRuntimeVariantTest(Audit120Base):
    def test_at_risk_variants_frozen_and_exhausted(self):
        plan = self.plan()
        today = services.today()

        def make_risk(name):
            member = self.member(name)
            sub = self.subscribe(
                member, plan,
                start_date=(today - timedelta(days=20)).isoformat())
            self.conn.execute(
                "UPDATE subscriptions SET status = 'Ａｃｔｉｖｅ',"
                " member_id = ?, start_date = ?, end_date = ?,"
                " sessions_total = '１０', sessions_used = '９'"
                " WHERE id = ?",
                (str(member["id"]).encode(),
                 (today - timedelta(days=20)).strftime("%d-%m-%Y"),
                 (today + timedelta(days=10)).strftime("%d-%m-%Y"),
                 sub["id"]))
            return member, sub

        risk, risk_sub = make_risk("Risk")
        last = datetime.now() - timedelta(days=20)
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result, source) VALUES (?, ?, ?, ?, ?, 'face')",
            (str(risk["id"]).encode(), risk_sub["id"],
             self.local_text(last), self.local_text(last),
             "Ａｃｃｅｐｔｅｄ"))
        frozen, frozen_sub = make_risk("Frozen")
        self.conn.execute(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?, ?, ?, ?)",
            (str(frozen_sub["id"]).encode(),
             str(frozen["id"]).encode(),
             (today - timedelta(days=2)).strftime("%d-%m-%Y"),
             (today + timedelta(days=2)).strftime("%d-%m-%Y")))
        exhausted, exhausted_sub = make_risk("Exhausted")
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = '１０' WHERE id = ?",
            (exhausted_sub["id"],))
        recent, recent_sub = make_risk("Recent")
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result, source)"
            " VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,"
            " 'Ａｃｃｅｐｔｅｄ', 'face')",
            (str(recent["id"]).encode(), recent_sub["id"]))
        self.conn.commit()

        report = services.report_summary(self.conn)
        json.dumps(report)
        risk_ids = {row["id"] for row in report["at_risk"]}
        self.assertIn(risk["id"], risk_ids)
        self.assertNotIn(frozen["id"], risk_ids)
        self.assertNotIn(exhausted["id"], risk_ids)
        self.assertNotIn(recent["id"], risk_ids)
        row = next(r for r in report["at_risk"] if r["id"] == risk["id"])
        self.assertEqual(row["end_date"],
                         (today + timedelta(days=10)).isoformat())
        self.assertEqual(row["last_checkin"][:10],
                         (today - timedelta(days=20)).isoformat())


class UnknownFaceBellTest(Audit120Base):
    def test_known_and_future_faces_not_counted_unknown(self):
        member = self.member()
        services.upsert_face_enrollment(self.conn, member["id"], "FACEKNOWN")
        future = (datetime.now(timezone.utc)
                  + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        for code, occurred in (
                ("FACEKNOWN", None),
                (member["code"], None),
                ("FACEFUTURE", future),
                (b"FACEBLOB", None),
                ("ＦＡＣＥＢＬＯＢ", None)):
            if occurred is None:
                self.conn.execute(
                    "INSERT INTO face_events(member_id,"
                    " external_member_id, result, occurred_at)"
                    " VALUES (NULL, ?, 'rejected', CURRENT_TIMESTAMP)",
                    (code,))
            else:
                self.conn.execute(
                    "INSERT INTO face_events(member_id,"
                    " external_member_id, result, occurred_at)"
                    " VALUES (NULL, ?, 'rejected', ?)", (code, occurred))
        self.conn.commit()

        face = [n for n in services.get_notifications(self.conn)
                if n["kind"] == "face"]
        self.assertEqual(len(face), 1)
        self.assertTrue(face[0]["title"].startswith("1 "), face)


if __name__ == "__main__":
    unittest.main()
