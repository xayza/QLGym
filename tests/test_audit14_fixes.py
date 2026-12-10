"""Vòng rà soát 14: mã mặt toàn số trùng SĐT, nhật ký đổi cài đặt tiền,
doanh thu tổng quan chưa trừ hoàn tiền, streak đứt khi bảo lưu, race
khuyến mại giới hạn lượt, hiển thị người làm trong nhật ký."""
from __future__ import annotations

import os
import tempfile
import threading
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

    def _member(self, name="Nguyễn Văn An", phone=None):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": phone or f"0901000{self._phone:03d}"}
        )

    def _plan(self, price=300000, months=1, sessions=None):
        payload = {"name": f"{months} tháng", "price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def _promo(self, name, benefit="discount_percent", value=10, usage_limit=None):
        payload = {
            "name": name,
            "start_date": date(2020, 1, 1).isoformat(),
            "end_date": date(2999, 12, 31).isoformat(),
            "benefit_type": benefit,
            "discount_value": value,
            "bonus_days": 0,
            "applies_to": "all",
            "usage_limit": usage_limit,
        }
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
            moment_out = datetime.now()
            moment_in = min(moment_in, moment_out - timedelta(minutes=30))
            if moment_in.date() != day:
                moment_in = datetime.combine(day, datetime.min.time()).replace(minute=1)
                moment_out = max(moment_out, moment_in)
        checkin = services.check_in(
            self.conn,
            {"member_id": member_id, "source": "manual",
             "occurred_at": moment_in.strftime("%Y-%m-%d %H:%M:%S")},
        )
        services.check_out(
            self.conn, checkin["id"], moment_out.strftime("%Y-%m-%d %H:%M:%S")
        )
        return checkin

    # --- Mục 2: mã mặt toàn số trùng SĐT ---

    def test_enrolled_face_code_beats_phone_match(self):
        """Mã mặt '0900001303' đã gắn cho hội viên B, SĐT của A cũng là
        0900001303 — quét mã đó phải ra B, không được nhận nhầm sang A."""
        a = self._member("Nguyễn A", phone="0900001303")
        b = self._member("Trần B", phone="0900001304")
        services.set_member_face_code(self.conn, b["id"], {"external_member_id": "0900001303"})
        found = services.resolve_face_member(self.conn, {"code": "0900001303"})
        self.assertEqual(found["id"], b["id"], "mã mặt đã đăng ký phải thắng SĐT trùng")

    def test_phone_identifier_still_resolves_without_enrollment(self):
        member = self._member("Nguyễn A", phone="0900001303")
        found = services.resolve_face_member(self.conn, {"code": "0900001303"})
        self.assertEqual(found["id"], member["id"])

    # --- Mục 3: nhật ký đổi cài đặt tiền ---

    def test_vietqr_settings_change_is_audited(self):
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "0901000099", "account_name": "KIEM TRA"},
            user_id=1,
        )
        logs = services.list_audit_logs(self.conn)
        self.assertTrue(
            any(item["action"] == "update_vietqr_settings" and item["user_id"] == 1 for item in logs),
            "đổi tài khoản nhận tiền VietQR phải ghi nhật ký kèm người đổi",
        )

    def test_vietqr_settings_audit_hides_sepay_token(self):
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "0901000099", "sepay_token": "SECRET-TOKEN-123"},
            user_id=1,
        )
        logs = services.list_audit_logs(self.conn)
        details = " ".join(item.get("detail") or "" for item in logs)
        self.assertNotIn("SECRET-TOKEN-123", details, "nhật ký không được lộ mã SePay")

    def test_dahahi_settings_change_is_audited_without_secret(self):
        services.update_dahahi_settings(
            self.conn,
            {"domain": "demo.dahahi.local", "device_code": "DAH-1017",
             "secret_key": "DAH-SECRET-456"},
            user_id=1,
        )
        logs = services.list_audit_logs(self.conn)
        hits = [item for item in logs if item["action"] == "update_dahahi_settings"]
        self.assertTrue(hits and hits[0]["user_id"] == 1, "đổi cài đặt DAHAHI phải ghi nhật ký")
        self.assertNotIn("DAH-SECRET-456", " ".join(item.get("detail") or "" for item in hits))

    # --- Mục 5: khuyến mại giới hạn lượt dùng, đăng ký cùng lúc ---

    def test_promo_usage_limit_one_grants_exactly_one(self):
        plan = self._plan()
        best = self._promo("Chỉ 1 suất", value=50, usage_limit=1)
        second = self._promo("Giảm 20%", value=20)
        members = [self._member(f"Hội viên {i}") for i in range(2)]
        results, errors = [], []
        barrier = threading.Barrier(2)

        def worker(index):
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(services.create_subscription(
                    conn, {"member_id": members[index]["id"], "plan_id": plan["id"]}, created_by=1
                ))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [], f"đăng ký cùng lúc không được lỗi: {errors}")
        promo_ids = sorted(item.get("promotion_id") for item in results)
        self.assertEqual(promo_ids, sorted([best["id"], second["id"]]),
                         "khuyến mại giới hạn 1 suất chỉ 1 người được, người kia hưởng ưu đãi tốt thứ hai")

    # --- Mục 6: doanh thu tổng quan chưa trừ hoàn tiền ---

    def test_dashboard_revenue_subtracts_refunds(self):
        member = self._member()
        plan = self._plan(price=300000, months=1)
        sub = self._subscribe(member["id"], plan["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 300000, "method": "cash"},
            received_by=1,
        )
        services.cancel_subscription(self.conn, sub["id"], {"reason": "test"}, user_id=1)
        refund = self.conn.execute("SELECT COALESCE(SUM(amount_vnd), 0) AS t FROM refunds").fetchone()["t"]
        self.assertGreater(refund, 0, "hủy gói phải có khoản hoàn tiền")
        dash = services.dashboard(self.conn)
        expected = 300000 - int(refund)
        self.assertEqual(dash["revenue_today_vnd"], expected, "doanh thu hôm nay phải trừ khoản hoàn")
        self.assertEqual(dash["revenue_month_vnd"], expected, "doanh thu tháng phải trừ khoản hoàn")
        self.assertEqual(dash["revenue_year_vnd"], expected, "doanh thu năm phải trừ khoản hoàn")

    # --- Mục 9: streak và bảo lưu ---

    def test_freeze_records_frozen_from(self):
        member = self._member()
        plan = self._plan()
        sub = self._subscribe(member["id"], plan["id"])
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 7, "reason": "đi công tác"}, user_id=1)
        self.assertEqual(frozen.get("frozen_from"), date.today().isoformat())
        self.assertEqual(frozen.get("frozen_until"), (date.today() + timedelta(days=6)).isoformat())

    def test_resume_keeps_frozen_window(self):
        member = self._member()
        plan = self._plan()
        sub = self._subscribe(member["id"], plan["id"])
        services.freeze_subscription(self.conn, sub["id"], {"days": 7}, user_id=1)
        resumed = services.resume_subscription(self.conn, sub["id"], user_id=1)
        self.assertEqual(resumed.get("frozen_from"), date.today().isoformat())
        self.assertEqual(resumed.get("frozen_until"), (date.today() - timedelta(days=1)).isoformat(),
                         "mở bảo lưu giữ lại cửa sổ đã bảo lưu để tính streak")

    def test_streak_survives_freeze(self):
        """Tập d(-10), d(-9), d(-8), bảo lưu d(-7)..d(-1), tập lại hôm nay:
        streak phải là 4, không đứt vì nghỉ có phép."""
        member = self._member()
        plan = self._plan()
        sub = self._subscribe(member["id"], plan["id"], start=d(-10))
        for day in (d(-10), d(-9), d(-8)):
            self._checkin_out(member["id"], day)
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE id = ?",
            (d(-7).isoformat(), d(-1).isoformat(), sub["id"]),
        )
        self._checkin_out(member["id"], d(0))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 4)

    def test_streak_still_breaks_on_unexcused_gap(self):
        member = self._member()
        plan = self._plan()
        self._subscribe(member["id"], plan["id"], start=d(-10))
        self._checkin_out(member["id"], d(-3))
        self._checkin_out(member["id"], d(-1))
        self._checkin_out(member["id"], d(0))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)

    def test_trial_day_counts_toward_streak(self):
        member = self._member()
        services.start_trial(self.conn, member["id"], 3)
        self._checkin_out(member["id"], d(-1))
        self._checkin_out(member["id"], d(0))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)


if __name__ == "__main__":
    unittest.main()
