"""Vòng rà soát 6: gói giới hạn buổi, ngày đi tập, nhắc hết hạn, khuyến mại
chưa áp dụng (theo ngày đăng ký), hóa đơn quá hạn, DAHAHI, sao lưu, chuông."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

OLD_TZ = os.environ.get("TZ")


def set_tz_bangkok() -> None:
    os.environ["TZ"] = "Asia/Bangkok"
    if hasattr(time, "tzset"):
        time.tzset()


def restore_tz() -> None:
    if OLD_TZ is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = OLD_TZ
    if hasattr(time, "tzset"):
        time.tzset()


def d(days: int) -> date:
    return date.today() + timedelta(days=days)


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        set_tz_bangkok()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
        restore_tz()

    def _member(self, name="Nguyễn Văn An"):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": f"0901000{self._phone:03d}"}
        )

    def _plan(self, price=300000, months=1, sessions=None):
        payload = {"name": f"{months} tháng", "price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def _promo(self, name, benefit="discount_percent", value=10, bonus=0,
               applies_to="all", start=None, end=None, plan_id=None):
        payload = {
            "name": name,
            "start_date": (start or date(2020, 1, 1)).isoformat(),
            "end_date": (end or date(2999, 12, 31)).isoformat(),
            "benefit_type": benefit,
            "discount_value": value,
            "bonus_days": bonus,
            "applies_to": applies_to,
        }
        if plan_id is not None:
            payload["plan_id"] = plan_id
        return services.create_promotion(self.conn, payload)

    def _subscribe(self, member_id, plan_id, start=None, promotion_id=None):
        payload = {"member_id": member_id, "plan_id": plan_id, "promotion_id": promotion_id}
        if start is not None:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def _checkin_out(self, member_id, day, hour_in=9, hour_out=10):
        # Hôm nay thì dùng giờ quá khứ tương đối: ghi cứng 9h/10h chạy
        # test lúc sáng sớm thành giờ tương lai bị chặn (vòng 34).
        from datetime import datetime

        moment_in = datetime.combine(day, datetime.min.time()).replace(hour=hour_in)
        moment_out = datetime.combine(day, datetime.min.time()).replace(hour=hour_out)
        if day == date.today() and moment_out > datetime.now():
            # Hai lượt cùng hôm nay (9h và 14h) chạy lúc 9-10h sáng
            # từng cùng bị kéo về now-30 phút -> trùng lượt. Chia
            # khoảng từ nửa đêm tới hiện tại thành các lượt nối tiếp
            # phân biệt theo số lượt đã ghi hôm nay.
            now = datetime.now()
            midnight = datetime.combine(day, datetime.min.time())
            window = max(int((now - midnight).total_seconds()), 120)
            duration = max(60, min(1800, window // 4))
            seq = self.conn.execute(
                "SELECT COUNT(*) FROM checkins WHERE member_id = ?"
                " AND date(checkin_at, 'localtime') = ?",
                (member_id, day.isoformat()),
            ).fetchone()[0]
            moment_in = midnight + timedelta(seconds=60 + seq * duration)
            moment_out = min(moment_in + timedelta(seconds=duration), now)
            moment_in = min(moment_in, moment_out - timedelta(seconds=60))
        checkin = services.check_in(
            self.conn,
            {"member_id": member_id, "source": "manual",
             "occurred_at": moment_in.strftime("%Y-%m-%d %H:%M:%S")},
        )
        services.check_out(
            self.conn, checkin["id"], moment_out.strftime("%Y-%m-%d %H:%M:%S")
        )
        return checkin

    # --- Gói giới hạn buổi ---

    def test_session_plan_decrements_and_blocks_when_exhausted(self):
        member = self._member()
        plan = self._plan(sessions=2)
        self._subscribe(member["id"], plan["id"])
        for _ in range(2):
            checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
            services.check_out(self.conn, checkin["id"])
        sub = services.active_subscription(self.conn, member["id"])
        self.assertIsNone(sub, "hết buổi thì gói không còn active")
        with self.assertRaises(services.GymError) as ctx:
            services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        self.assertIn("hết buổi", str(ctx.exception))

    def test_session_plan_checkout_works_on_last_session(self):
        member = self._member()
        plan = self._plan(sessions=1)
        self._subscribe(member["id"], plan["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        # Đã dùng hết buổi ngay khi check-in, nhưng check-out vẫn phải được.
        out = services.check_out(self.conn, checkin["id"])
        self.assertIsNotNone(out["checkout_at"])

    def test_two_visits_same_day_use_two_sessions_but_one_day(self):
        member = self._member()
        plan = self._plan(sessions=30)
        self._subscribe(member["id"], plan["id"], start=d(-10))
        self._checkin_out(member["id"], d(0), 9, 10)
        self._checkin_out(member["id"], d(0), 14, 15)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_visits"], 2)
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["visits_this_month"], 2)
        self.assertEqual(detail["attendance"]["days_this_month"], 1)
        sub = services.active_subscription(self.conn, member["id"])
        self.assertEqual(sub["sessions_used"], 2)

    def test_change_plan_credits_remaining_sessions(self):
        member = self._member()
        plan_a = self._plan(price=1000000, months=1, sessions=10)
        plan_b = self._plan(price=800000, months=1)
        sub = self._subscribe(member["id"], plan_a["id"])
        for _ in range(4):
            checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
            services.check_out(self.conn, checkin["id"])
        new_sub = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan_b["id"], "promotion_id": None}, user_id=1)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["subscription_id"], new_sub["id"])
        # Còn 6/10 buổi -> trừ 600.000đ.
        self.assertEqual(invoice["discount_vnd"], 600000)
        self.assertEqual(invoice["debt_vnd"], 200000)
        self.assertIn("600", invoice["note"])

    def test_renew_exhausted_plan_queues_after_old_end(self):
        # Hành vi đã chốt (chờ Sếp quyết có cho hiệu lực ngay không): gia hạn gói
        # hết buổi vẫn xếp hàng sau ngày hết hạn cũ.
        member = self._member()
        plan = self._plan(sessions=1)
        sub = self._subscribe(member["id"], plan["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        services.check_out(self.conn, checkin["id"])
        renewed = services.renew_subscription(self.conn, sub["id"], {"promotion_id": None}, user_id=1)
        self.assertEqual(renewed["start_date"], (date.fromisoformat(sub["end_date"]) + timedelta(days=1)).isoformat())

    # --- Ngày đi tập / streak ---

    def test_attendance_streak_breaks_on_gap_day(self):
        member = self._member()
        plan = self._plan()
        self._subscribe(member["id"], plan["id"], start=d(-10))
        self._checkin_out(member["id"], d(-3))
        self._checkin_out(member["id"], d(-1))
        self._checkin_out(member["id"], d(0))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 3)
        self.assertEqual(detail["attendance"]["total_visits"], 3)
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)

    def test_attendance_overnight_visit_counts_checkin_day_only(self):
        member = self._member()
        plan = self._plan()
        self._subscribe(member["id"], plan["id"], start=d(-10))
        # Vào 23:30 giờ địa phương ngày D-2 (= 16:30 UTC), ra 00:30 ngày D-1 (= 17:30 UTC).
        checkin = services.check_in(
            self.conn,
            {"member_id": member["id"], "source": "manual",
             "occurred_at": f"{d(-2).isoformat()} 16:30:00"},
        )
        services.check_out(self.conn, checkin["id"], f"{d(-1).isoformat()} 17:30:00")
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["total_visits"], 1)
        self.assertEqual(detail["attendance"]["dates"][0]["day"], d(-2).isoformat())

    # --- Nhắc hết hạn ---

    def test_expiry_reminder_tiers(self):
        plan = self._plan()
        tiers = {0: "Hết hạn hôm nay", 1: "Còn 1 ngày", 3: "Nhắc gấp",
                 7: "Nhắc trong tuần", 14: "Nhắc trước 2 tuần", 30: "Nhắc trước 1 tháng"}
        for days_left, tier in tiers.items():
            member = self._member(name=f"HV {days_left}")
            sub = self._subscribe(member["id"], plan["id"])
            self.conn.execute(
                "UPDATE subscriptions SET end_date = ? WHERE id = ?",
                (d(days_left).isoformat(), sub["id"]),
            )
        self.conn.commit()
        expiring = services.dashboard(self.conn)["expiring_soon"]
        by_days = {item["days_remaining"]: item["reminder_tier"] for item in expiring}
        for days_left, tier in tiers.items():
            self.assertEqual(by_days.get(days_left), tier, f"mốc {days_left} ngày sai tier")

    def test_expiry_reminder_excludes_beyond_30_days_and_queued(self):
        plan = self._plan()
        far = self._member(name="Xa")
        sub_far = self._subscribe(far["id"], plan["id"])
        self.conn.execute("UPDATE subscriptions SET end_date = ? WHERE id = ?",
                          (d(31).isoformat(), sub_far["id"]))
        queued = self._member(name="Xep hang")
        sub_q = self._subscribe(queued["id"], plan["id"])
        self.conn.execute("UPDATE subscriptions SET end_date = ? WHERE id = ?",
                          (d(5).isoformat(), sub_q["id"]))
        services.create_subscription(
            self.conn,
            {"member_id": queued["id"], "plan_id": plan["id"],
             "start_date": d(6).isoformat(), "promotion_id": None},
        )
        self.conn.commit()
        expiring = services.dashboard(self.conn)["expiring_soon"]
        names = {item["member_name"] for item in expiring}
        self.assertNotIn("Xa", names)
        self.assertNotIn("Xep hang", names)

    def test_expiry_notification_mentions_bonus_days(self):
        plan = self._plan()
        member = self._member()
        sub = self._subscribe(member["id"], plan["id"])
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ?, bonus_days_applied = 7 WHERE id = ?",
            (d(3).isoformat(), sub["id"]),
        )
        self.conn.commit()
        items = [i for i in services.get_notifications(self.conn) if i["kind"] == "expiring"]
        self.assertEqual(len(items), 1)
        self.assertIn("+7 ngày khuyến mại", items[0]["detail"])

    # --- Khuyến mại chưa áp dụng: tính theo NGÀY ĐĂNG KÝ ---

    def test_missed_promotions_lists_both_when_none_applied(self):
        plan = self._plan()
        self._promo("Giảm 10%", value=10)
        self._promo("Tặng 7 ngày", benefit="bonus_days", value=0, bonus=7)
        member = self._member()
        self._subscribe(member["id"], plan["id"])
        subs = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(set(subs[0]["missed_promotions"]), {"Giảm 10%", "Tặng 7 ngày"})

    def test_missed_promotions_uses_registration_date_not_start_date(self):
        # Gia hạn hôm nay (đang có khuyến mại), gói mới bắt đầu sau khi khuyến
        # mại đã hết -> vẫn phải báo là ngày đăng ký có khuyến mại.
        plan = self._plan()
        self._promo("Giảm 10%", end=d(3))
        member = self._member()
        sub1 = self._subscribe(member["id"], plan["id"])
        renewed = services.renew_subscription(self.conn, sub1["id"], {"promotion_id": None}, user_id=1)
        subs = services.list_subscriptions(self.conn, member["id"])
        new_sub = next(s for s in subs if s["id"] == renewed["id"])
        self.assertIn("Giảm 10%", new_sub["missed_promotions"])

    def test_missed_promotions_not_flagged_when_registered_before_promo(self):
        # Đăng ký hôm nay (chưa có khuyến mại), gói bắt đầu sau khi khuyến mại
        # đã chạy -> không được báo là bỏ lỡ.
        plan = self._plan()
        self._promo("Giảm 10%", start=d(5), end=d(30))
        member = self._member()
        self._subscribe(member["id"], plan["id"], start=d(10))
        subs = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(subs[0]["missed_promotions"], [])

    def test_missed_promotions_renewal_ignores_new_member_promo(self):
        plan = self._plan()
        self._promo("Chỉ thành viên mới", applies_to="new_member")
        member = self._member()
        sub1 = self._subscribe(member["id"], plan["id"])
        renewed = services.renew_subscription(self.conn, sub1["id"], {"promotion_id": None}, user_id=1)
        subs = services.list_subscriptions(self.conn, member["id"])
        new_sub = next(s for s in subs if s["id"] == renewed["id"])
        self.assertEqual(new_sub["missed_promotions"], [])

    def test_missed_promotions_ignores_upcoming_and_expired(self):
        plan = self._plan()
        self._promo("Sắp chạy", start=d(1), end=d(30))
        self._promo("Đã hết", start=d(-30), end=d(-1))
        member = self._member()
        self._subscribe(member["id"], plan["id"])
        subs = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(subs[0]["missed_promotions"], [])

    # --- Hóa đơn quá hạn (hạn thu 7 ngày) ---

    def _invoice_with_due(self, plan, due_day, pay=None, cancel=False):
        member = self._member()
        self._subscribe(member["id"], plan["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.conn.execute("UPDATE invoices SET due_date = ? WHERE id = ?",
                          (due_day.isoformat(), invoice["id"]))
        if pay:
            services.record_payment(
                self.conn,
                {"invoice_id": invoice["id"], "amount_vnd": pay, "method": "cash"},
                received_by=1,
            )
        if cancel:
            self.conn.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ?", (invoice["id"],))
        self.conn.commit()
        return services.list_invoices(self.conn, member["id"])[0]

    def test_invoice_overdue_boundaries(self):
        plan = self._plan()
        # Hạn thu 7 ngày: hóa đơn tạo 6 ngày trước (hạn ngày mai) chưa quá hạn.
        inv = self._invoice_with_due(plan, d(1))
        self.assertFalse(inv["overdue"])
        # Tạo 8 ngày trước (hạn hôm qua) -> quá hạn.
        inv = self._invoice_with_due(plan, d(-1))
        self.assertTrue(inv["overdue"])
        self.assertEqual(inv["debt_vnd"], 300000)

    def test_invoice_overdue_after_partial_payment(self):
        plan = self._plan()
        inv = self._invoice_with_due(plan, d(-1), pay=100000)
        self.assertTrue(inv["overdue"])
        self.assertEqual(inv["debt_vnd"], 200000)

    def test_invoice_not_overdue_when_paid_or_cancelled(self):
        plan = self._plan()
        inv = self._invoice_with_due(plan, d(-1), pay=300000)
        self.assertFalse(inv["overdue"])
        inv = self._invoice_with_due(plan, d(-1), cancel=True)
        self.assertFalse(inv["overdue"])

    # --- DAHAHI ---

    def test_dahahi_api_url_without_scheme_gets_https(self):
        seen = {}

        def fetcher(url, headers, params):
            seen["url"] = url
            return {"records": []}

        services.update_dahahi_settings(self.conn, {
            "domain": "", "api_url": "example.com/api/attendance",
            "app_key": "AK", "secret_key": "SK", "device_code": "D1",
        })
        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertTrue(result["ok"])
        self.assertEqual(seen["url"], "https://example.com/api/attendance")

    def test_dahahi_domain_without_scheme_gets_https(self):
        seen = []

        def fetcher(url, headers, params):
            seen.append(url)
            return {"records": []}

        services.update_dahahi_settings(self.conn, {
            "domain": "dahahi.example.com", "api_url": "",
            "app_key": "AK", "secret_key": "SK", "device_code": "D1",
        })
        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertTrue(result["ok"])
        # Đồng bộ thử lần lượt các endpoint đoán sẵn; mọi URL đều phải có scheme.
        self.assertTrue(seen)
        for url in seen:
            self.assertTrue(url.startswith("https://dahahi.example.com/api/"), url)

    # --- Sao lưu trong lúc đang ghi ---

    def test_backup_during_uncommitted_write(self):
        services.create_member(self.conn, {"full_name": "Đã lưu", "phone": "0901000999"})
        writer = sqlite3.connect(str(self.db_path))
        writer.execute(
            "INSERT INTO members(full_name, phone, code) VALUES ('Chưa commit', '0901999777', 'HV8888')"
        )
        # Không commit: sao lưu vẫn phải thành công, file mở được, không chứa
        # dòng chưa commit.
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            target = sqlite3.connect(tmp_path)
            self.conn.backup(target)
            target.close()
            check = sqlite3.connect(tmp_path)
            self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM members WHERE code = 'HV8888'").fetchone()[0], 0)
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM members WHERE phone = '0901000999'").fetchone()[0], 1)
            check.close()
            writer.commit()
            target = sqlite3.connect(tmp_path)
            self.conn.backup(target)
            target.close()
            check = sqlite3.connect(tmp_path)
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM members WHERE code = 'HV8888'").fetchone()[0], 1)
            check.close()
        finally:
            writer.close()
            Path(tmp_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
