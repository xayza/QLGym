"""Vòng 34: biên thời gian/ngày tháng sâu.

Mọi mốc giờ trong test đều tương đối với hiện tại/quá khứ (không ghi cứng
giờ hôm nay ở tương lai — sáng 09/12 có 4 test rớt vì vậy).
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from app import services
from app.db import init_db


class Audit34Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_sub(self, start_days_ago=10, months=12):
        self.seq += 1
        member = services.create_member(
            self.conn, {"full_name": "Biên Ngày", "phone": f"09000034{self.seq:02d}"}
        )
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": months}
        )
        start = (date.today() - timedelta(days=start_days_ago)).isoformat()
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "promotion_id": None, "start_date": start},
        )
        return member, plan, sub


class FreezeOverflowTest(Audit34Base):
    def test_freeze_huge_days_friendly_error(self):
        _member, _plan, sub = self.member_sub()
        with self.assertRaises(services.GymError):
            services.freeze_subscription(self.conn, sub["id"], {"days": 10**12})


class CheckinTimeValidationTest(Audit34Base):
    def test_checkin_future_time_today_rejected(self):
        member, _plan, _sub = self.member_sub()
        future = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"], "occurred_at": future})

    def test_checkin_invalid_time_rejected(self):
        member, _plan, _sub = self.member_sub()
        bad = f"{date.today().isoformat()} 99:99:99"
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"], "occurred_at": bad})

    def test_checkout_before_checkin_and_future_rejected(self):
        member, _plan, _sub = self.member_sub()
        past = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        visit = services.check_in(self.conn, {"member_id": member["id"], "occurred_at": past})
        before = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
        with self.assertRaises(services.GymError):
            services.check_out(self.conn, visit["id"], before)
        future = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        with self.assertRaises(services.GymError):
            services.check_out(self.conn, visit["id"], future)


class ExpiringQueuedGapTest(Audit34Base):
    def test_queued_far_future_does_not_suppress_reminder(self):
        member, plan, sub = self.member_sub(start_days_ago=20, months=1)
        far = (date.today() + timedelta(days=180)).isoformat()
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "promotion_id": None, "start_date": far},
        )
        ids = [x["member_id"] for x in services.dashboard(self.conn)["expiring_soon"]]
        self.assertIn(member["id"], ids)

    def test_queued_contiguous_suppresses_reminder(self):
        member, plan, sub = self.member_sub(start_days_ago=20, months=1)
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        ids = [x["member_id"] for x in services.dashboard(self.conn)["expiring_soon"]]
        self.assertNotIn(member["id"], ids)


class SecondFreezeStreakTest(Audit34Base):
    def test_second_freeze_keeps_first_window_for_streak(self):
        member, _plan, sub = self.member_sub(start_days_ago=30)
        for days_ago in (0, 12):
            moment = (datetime.now() - timedelta(days=days_ago)).replace(
                hour=10, minute=0, second=0
            )
            if moment > datetime.now():
                moment = datetime.now() - timedelta(minutes=30)
            visit = services.check_in(
                self.conn,
                {"member_id": member["id"],
                 "occurred_at": moment.strftime("%Y-%m-%d %H:%M:%S")},
            )
            out = moment + timedelta(minutes=30)
            if out > datetime.now():
                out = datetime.now()
            services.check_out(
                self.conn, visit["id"], out.strftime("%Y-%m-%d %H:%M:%S")
            )
        # Cửa sổ bảo lưu lần một: 11 ngày trước đến hôm qua (nghỉ có phép).
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE id = ?",
            ((date.today() - timedelta(days=11)).isoformat(),
             (date.today() - timedelta(days=1)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)
        services.freeze_subscription(self.conn, sub["id"], {"days": 1})
        services.resume_subscription(self.conn, sub["id"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)


class FaceDelayedEventTest(Audit34Base):
    def test_delayed_in_out_yesterday_uses_event_time(self):
        member, _plan, _sub = self.member_sub()
        yesterday = datetime.now() - timedelta(days=1)
        in_at = yesterday.replace(hour=18, minute=0, second=0)
        out_at = yesterday.replace(hour=19, minute=0, second=0)
        first = services.face_scan(
            self.conn,
            {"external_member_id": member["code"],
             "occurred_at": in_at.strftime("%Y-%m-%d %H:%M:%S"), "direction": "in"},
        )
        self.assertEqual(first["action"], "checkin")
        self.assertEqual(
            first["checkin"]["checkin_at"], in_at.strftime("%Y-%m-%d %H:%M:%S")
        )
        second = services.face_scan(
            self.conn,
            {"external_member_id": member["code"],
             "occurred_at": out_at.strftime("%Y-%m-%d %H:%M:%S"), "direction": "out"},
        )
        self.assertEqual(second["action"], "checkout")
        self.assertEqual(
            second["checkin"]["checkout_at"], out_at.strftime("%Y-%m-%d %H:%M:%S")
        )

    def test_cross_midnight_grace_uses_event_time(self):
        member, _plan, _sub = self.member_sub()
        in_at = (datetime.now() - timedelta(days=1)).replace(hour=23, minute=58, second=0)
        out_at = datetime.now().replace(hour=0, minute=1, second=0)
        first = services.face_scan(
            self.conn,
            {"external_member_id": member["code"],
             "occurred_at": in_at.strftime("%Y-%m-%d %H:%M:%S"), "direction": "in"},
        )
        self.assertEqual(first["action"], "checkin")
        second = services.face_scan(
            self.conn,
            {"external_member_id": member["code"],
             "occurred_at": out_at.strftime("%Y-%m-%d %H:%M:%S"), "direction": "out"},
        )
        self.assertEqual(second["action"], "checkout")


class YearBoundaryCorrectTest(Audit34Base):
    def test_subscription_end_month_year_leap(self):
        self.assertEqual(services.subscription_end(date(2026, 1, 31), 1), date(2026, 2, 27))
        self.assertEqual(services.subscription_end(date(2028, 2, 29), 12), date(2029, 2, 27))
        self.assertEqual(services.subscription_end(date(2026, 12, 15), 1), date(2027, 1, 14))
        self.assertEqual(services.subscription_end(date(2026, 12, 31), 1), date(2027, 1, 30))

    def test_promotion_across_year(self):
        promo = {"start_date": "2026-12-20", "end_date": "2027-01-05",
                 "is_active": 1, "deleted_at": None}
        self.assertEqual(services.promotion_status(promo, date(2026, 12, 31)), "active")
        self.assertEqual(services.promotion_status(promo, date(2027, 1, 1)), "active")
        self.assertEqual(services.promotion_status(promo, date(2027, 1, 6)), "expired")

    def test_report_payment_0030_jan1_counts_in_january(self):
        member, _plan, sub = self.member_sub()
        invoice = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?", (sub["id"],)
        ).fetchone()
        paid_utc = services._to_utc_text("2025-01-01 00:30:00")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at) VALUES (?, 100000, 'cash', ?)",
            (invoice["id"], paid_utc),
        )
        self.conn.commit()
        jan = services.report_summary(self.conn, "2025-01-01", "2025-01-31")
        dec = services.report_summary(self.conn, "2024-12-01", "2024-12-31")
        self.assertEqual(jan["membership_revenue_vnd"], 100000)
        self.assertEqual(dec["membership_revenue_vnd"], 0)

    def test_birthday_feb29_non_leap_year(self):
        member = services.create_member(
            self.conn,
            {"full_name": "Sinh Nhuận", "phone": "0900003499", "birth_date": "2000-02-29"},
        )
        with mock.patch.object(services, "today", return_value=date(2027, 2, 28)):
            birthdays = services.dashboard(self.conn)["birthdays"]
        mine = [b for b in birthdays if b["id"] == member["id"]]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["in_days"], 0)
        self.assertEqual(mine[0]["birthday"], "2027-02-28")


if __name__ == "__main__":
    unittest.main()
