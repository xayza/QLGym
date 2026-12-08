"""Vòng rà soát 3: bảo lưu / hủy / chuyển nhượng / đổi gói / khuyến mại /
công nợ / tập thử / ngày biên / dữ liệu sai kiểu.

Mỗi test tái hiện một kịch bản biên; test được viết TRƯỚC rồi mới sửa code.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import services
from app.db import init_db


class Audit3Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    def member(self, phone: str, name: str = "Hội viên Test") -> dict:
        return services.create_member(self.conn, {"full_name": name, "phone": phone})

    def plan(self, price: int = 300000, months: int = 1, sessions: int | None = None, name: str = "1 tháng") -> dict:
        payload: dict = {"name": name, "price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member_id: int, plan_id: int, **kw) -> dict:
        payload: dict = {"member_id": member_id, "plan_id": plan_id, "promotion_id": None}
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def promo(self, name: str, benefit_type: str = "discount_percent", **kw) -> dict:
        payload: dict = {
            "name": name,
            "start_date": "2020-01-01",
            "end_date": "2999-12-31",
            "benefit_type": benefit_type,
            "discount_value": 10,
            "applies_to": "all",
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    # -- B13: hủy gói xếp hàng không được đá hội viên đang tập ra khỏi phòng
    def test_cancel_queued_subscription_keeps_open_checkin(self) -> None:
        member = self.member("0900000101")
        plan_a = self.plan(300000, 1, name="Gói A")
        plan_b = self.plan(600000, 3, name="Gói B")
        sub_a = self.subscribe(member["id"], plan_a["id"])
        queued = self.subscribe(
            member["id"], plan_b["id"],
            start_date=services.parse_date(sub_a["end_date"]).isoformat(),
        )
        self.assertGreater(queued["start_date"], sub_a["end_date"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        services.cancel_subscription(self.conn, queued["id"], {"reason": "hủy gói xếp hàng"})
        still_open = self.conn.execute(
            "SELECT id FROM checkins WHERE id = ? AND checkout_at IS NULL", (checkin["id"],)
        ).fetchone()
        self.assertIsNotNone(still_open, "Hủy gói xếp hàng không được check-out lượt đang tập của gói đang chạy")
        services.check_out(self.conn, checkin["id"])

    def test_cancel_active_subscription_checks_out_its_own_checkin(self) -> None:
        member = self.member("0900000102")
        plan = self.plan()
        sub = self.subscribe(member["id"], plan["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        services.cancel_subscription(self.conn, sub["id"], {"reason": "hủy gói đang tập"})
        row = self.conn.execute("SELECT checkout_at FROM checkins WHERE id = ?", (checkin["id"],)).fetchone()
        self.assertIsNotNone(row["checkout_at"])

    # -- B14: tập thử chỉ được một lần, không cho tập thử khi đã có gói xếp hàng
    def test_trial_only_once(self) -> None:
        member = self.member("0900000103")
        services.start_trial(self.conn, member["id"], 7)
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 7)

    def test_trial_blocked_with_future_subscription(self) -> None:
        member = self.member("0900000104")
        plan = self.plan()
        future = (date.today().replace(day=1) if date.today().day > 1 else date.today())
        start = services.add_months(date.today(), 1).isoformat()
        self.subscribe(member["id"], plan["id"], start_date=start)
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 7)

    def test_trial_expired_mid_session_checkout_still_works(self) -> None:
        member = self.member("0900000105")
        services.start_trial(self.conn, member["id"], 1)
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        # Giả lập tập thử hết hạn giữa lúc đang trong phòng (sang ngày khác).
        yesterday = (services.today() - services.timedelta(days=1)).isoformat()
        self.conn.execute("UPDATE members SET trial_until = ? WHERE id = ?", (yesterday, member["id"]))
        self.conn.commit()
        out = services.check_out(self.conn, checkin["id"])
        self.assertIsNotNone(out["checkout_at"])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})

    # -- B15: chuyển nhượng gói hết buổi / hết hạn
    def test_transfer_exhausted_sessions_blocked(self) -> None:
        member = self.member("0900000106")
        target = self.member("0900000107")
        plan = self.plan(500000, 1, sessions=2, name="2 buổi")
        sub = self.subscribe(member["id"], plan["id"])
        for _ in range(2):
            checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
            services.check_out(self.conn, checkin["id"])
        with self.assertRaises(services.GymError):
            services.transfer_subscription(self.conn, sub["id"], {"to_member_id": target["id"]})

    def test_transfer_expired_package_blocked(self) -> None:
        member = self.member("0900000108")
        target = self.member("0900000109")
        plan = self.plan()
        sub = self.subscribe(member["id"], plan["id"])
        yesterday = (services.today() - services.timedelta(days=1)).isoformat()
        self.conn.execute("UPDATE subscriptions SET end_date = ? WHERE id = ?", (yesterday, sub["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.transfer_subscription(self.conn, sub["id"], {"to_member_id": target["id"]})

    def test_transfer_frozen_package_keeps_freeze(self) -> None:
        member = self.member("0900000110")
        target = self.member("0900000111")
        plan = self.plan()
        sub = self.subscribe(member["id"], plan["id"])
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 5, "reason": "đi công tác"})
        moved = services.transfer_subscription(self.conn, sub["id"], {"to_member_id": target["id"]})
        self.assertEqual(moved["member_id"], target["id"])
        self.assertEqual(moved["frozen_until"], frozen["frozen_until"])

    # -- B16: usage_limit chỉ tính gói còn hiệu lực, hủy gói thì nhả suất
    def test_promotion_usage_limit_frees_slot_on_cancel(self) -> None:
        promo = self.promo("Chỉ 1 suất", usage_limit=1)
        first = self.member("0900000112")
        plan = self.plan()
        sub = self.subscribe(first["id"], plan["id"], promotion_id=promo["id"])
        services.cancel_subscription(self.conn, sub["id"], {"reason": "hủy"})
        second = self.member("0900000113")
        ok = self.subscribe(second["id"], plan["id"], promotion_id=promo["id"])
        self.assertEqual(ok["promotion_id"], promo["id"])

    def test_promotion_usage_limit_still_blocks_when_active(self) -> None:
        promo = self.promo("Chỉ 1 suất", usage_limit=1)
        first = self.member("0900000114")
        plan = self.plan()
        self.subscribe(first["id"], plan["id"], promotion_id=promo["id"])
        second = self.member("0900000115")
        with self.assertRaises(services.GymError):
            self.subscribe(second["id"], plan["id"], promotion_id=promo["id"])

    # -- B17: tìm kiếm lịch sử ra vào phải thoát ký tự đại diện
    def test_checkins_search_escapes_wildcards(self) -> None:
        member = self.member("0900000116", "Nguyễn Văn Test")
        plan = self.plan()
        self.subscribe(member["id"], plan["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        services.check_out(self.conn, checkin["id"])
        self.assertEqual(services.list_checkins(self.conn, "%"), [])
        self.assertEqual(services.list_checkins(self.conn, "_"), [])
        self.assertEqual(len(services.list_checkins(self.conn, "Test")), 1)

    # -- B12: dữ liệu sai kiểu / null phải báo lỗi rõ, không lỗi 500
    def test_payment_null_values_raise_gym_error(self) -> None:
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": None, "amount_vnd": 1000, "method": "cash"})
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": 1, "amount_vnd": None, "method": "cash"})

    def test_checkin_null_member_raises_gym_error(self) -> None:
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": None, "source": "manual"})

    def test_transfer_null_target_raises_gym_error(self) -> None:
        member = self.member("0900000117")
        sub = self.subscribe(member["id"], self.plan()["id"])
        with self.assertRaises(services.GymError):
            services.transfer_subscription(self.conn, sub["id"], {"to_member_id": None})

    def test_freeze_invalid_days_raises_gym_error(self) -> None:
        member = self.member("0900000118")
        sub = self.subscribe(member["id"], self.plan()["id"])
        with self.assertRaises(services.GymError):
            services.freeze_subscription(self.conn, sub["id"], {"days": "abc"})

    def test_checkin_future_occurred_at_blocked(self) -> None:
        member = self.member("0900000119")
        self.subscribe(member["id"], self.plan()["id"])
        future = services.add_months(date.today(), 1).isoformat() + " 10:00:00"
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"], "source": "manual", "occurred_at": future})

    # -- Bảo lưu: toán ngày, bảo lưu 2 lần, mở sớm / đúng hạn
    def test_freeze_resume_math(self) -> None:
        member = self.member("0900000120")
        sub = self.subscribe(member["id"], self.plan()["id"])
        original_end = sub["end_date"]
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 7, "reason": "đi xa"})
        self.assertEqual(
            frozen["end_date"],
            (services.parse_date(original_end) + services.timedelta(days=7)).isoformat(),
        )
        resumed = services.resume_subscription(self.conn, sub["id"])
        self.assertEqual(resumed["end_date"], original_end)
        # Vòng 14: mở bảo lưu giữ lại cửa sổ đã bảo lưu (frozen_until về hôm
        # qua thay vì xóa trắng) để streak Ngày đi tập không đứt vì nghỉ
        # có phép — gói vẫn không còn đang bảo lưu (frozen_until < hôm nay).
        self.assertEqual(resumed["frozen_until"], (date.today() - services.timedelta(days=1)).isoformat())
        self.assertEqual(resumed["frozen_from"], date.today().isoformat())

    def test_freeze_twice_blocked(self) -> None:
        member = self.member("0900000121")
        sub = self.subscribe(member["id"], self.plan()["id"])
        services.freeze_subscription(self.conn, sub["id"], {"days": 3})
        with self.assertRaises(services.GymError):
            services.freeze_subscription(self.conn, sub["id"], {"days": 3})

    def test_freeze_while_in_room_blocked(self) -> None:
        member = self.member("0900000122")
        sub = self.subscribe(member["id"], self.plan()["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        with self.assertRaises(services.GymError):
            services.freeze_subscription(self.conn, sub["id"], {"days": 3})
        services.check_out(self.conn, checkin["id"])

    # -- Đổi gói 2 lần liên tiếp, đổi gói có ngày tặng khuyến mại
    def test_change_subscription_twice(self) -> None:
        member = self.member("0900000123")
        p1 = self.plan(300000, 1, name="Gói 1")
        p2 = self.plan(600000, 3, name="Gói 2")
        p3 = self.plan(1200000, 6, name="Gói 3")
        sub = self.subscribe(member["id"], p1["id"])
        second = services.change_subscription(self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None})
        third = services.change_subscription(self.conn, second["id"], {"plan_id": p3["id"], "promotion_id": None})
        self.assertEqual(third["plan_id"], p3["id"])
        old = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(old["status"], "changed")

    def test_change_subscription_with_bonus_days_credits_full_remaining(self) -> None:
        member = self.member("0900000124")
        promo = self.promo("Tặng 7 ngày", benefit_type="bonus_days", bonus_days=7, applies_to="new_member")
        p1 = self.plan(300000, 1, name="Gói 1")
        p2 = self.plan(600000, 3, name="Gói 2")
        sub = self.subscribe(member["id"], p1["id"], promotion_id=promo["id"])
        self.assertEqual(sub["bonus_days_applied"], 7)
        changed = services.change_subscription(self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # Gói cũ chưa dùng ngày nào: toàn bộ giá trị (300k) phải được trừ.
        self.assertEqual(invoice["discount_vnd"], 300000)

    # -- Khuyến mại: ngày cuối, 2 chương trình, giảm tiền vượt giá gói
    def test_promotion_last_day_applies(self) -> None:
        today = date.today().isoformat()
        promo = self.promo("Hôm nay cuối", start_date="2020-01-01", end_date=today)
        member = self.member("0900000125")
        sub = self.subscribe(member["id"], self.plan()["id"], promotion_id=promo["id"])
        self.assertEqual(sub["promotion_id"], promo["id"])

    def test_two_promotions_only_best_applies(self) -> None:
        small = self.promo("Giảm 10%", discount_value=10)
        big = self.promo("Giảm 50%", discount_value=50)
        member = self.member("0900000126")
        plan = self.plan(1000000, 1, name="Gói 1tr")
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], big["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["discount_vnd"], 500000)

    def test_discount_fixed_larger_than_price_clamped(self) -> None:
        promo = self.promo("Giảm 1 triệu", benefit_type="discount_fixed", discount_value=1000000)
        member = self.member("0900000127")
        sub = self.subscribe(member["id"], self.plan(300000, 1)["id"], promotion_id=promo["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["discount_vnd"], 300000)
        self.assertEqual(invoice["status"], "paid")

    # -- Công nợ: trả 1 phần rồi hủy gói, trả tiền hóa đơn đã hủy
    def test_partial_payment_then_cancel_blocks_further_payment(self) -> None:
        member = self.member("0900000128")
        sub = self.subscribe(member["id"], self.plan()["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"})
        services.cancel_subscription(self.conn, sub["id"], {"reason": "hủy"})
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"})
        self.assertEqual(services.get_member(self.conn, member["id"])["debt_vnd"], 0)

    # -- Ngày biên: 29/02 năm nhuận, 31/01 cộng tháng
    def test_leap_and_month_end_dates(self) -> None:
        self.assertEqual(services.subscription_end(date(2028, 2, 29), 12), date(2029, 2, 27))
        self.assertEqual(services.subscription_end(date(2026, 1, 31), 1), date(2026, 2, 27))
        self.assertEqual(services.subscription_end(date(2026, 12, 31), 1), date(2027, 1, 30))
        member = self.member("0900000129")
        sub = self.subscribe(member["id"], self.plan()["id"], start_date="2028-02-29")
        self.assertEqual(sub["end_date"], "2028-03-28")

    # -- B19: PT không thấy doanh thu trên tổng quan
    def test_strip_dashboard_financials_for_trainer(self) -> None:
        data = {"revenue_today_vnd": 1000000, "revenue_month_vnd": 5000000,
                "revenue_year_vnd": 50000000, "active_members": 3}
        stripped = services.strip_dashboard_financials(dict(data), "trainer")
        self.assertEqual(stripped["revenue_today_vnd"], 0)
        self.assertEqual(stripped["revenue_month_vnd"], 0)
        self.assertEqual(stripped["revenue_year_vnd"], 0)
        self.assertEqual(stripped["active_members"], 3)
        kept = services.strip_dashboard_financials(dict(data), "admin")
        self.assertEqual(kept["revenue_today_vnd"], 1000000)

    # -- B20: token hết hạn sau 24h thì không dùng được nữa
    def test_token_expires_after_24h(self) -> None:
        import os
        import time

        from app import server

        os.environ["QLGYM_DB"] = str(self.db_path)
        try:
            server.TOKENS["fresh"] = {"user_id": 1, "session_version": 0, "created_at": time.time()}
            self.assertIsNotNone(server.get_token_user("fresh"))
            server.TOKENS["old"] = {"user_id": 1, "session_version": 0, "created_at": time.time() - 25 * 3600}
            self.assertIsNone(server.get_token_user("old"))
            self.assertNotIn("old", server.TOKENS)
            del server.TOKENS["fresh"]
        finally:
            os.environ.pop("QLGYM_DB", None)


if __name__ == "__main__":
    unittest.main()
