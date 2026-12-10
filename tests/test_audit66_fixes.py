"""Vòng rà soát 66 — gói tập/đăng ký vòng đời sâu lần hai.

BU1 hủy gói chưa trả đủ phần đã dùng thì hóa đơn bị hủy theo, công nợ
    phần đã dùng biến mất (chuỗi đổi gói vòng 53 đã giữ đúng phần này,
    hủy gói thường lại tha nợ).
BU2 khuyến mại giá trị quy đổi làm tròn về 0 (tặng 1 ngày cho gói rẻ/
    dài) không được tự áp dụng dù giao diện vẫn chọn.
BU3 gói hết buổi vẫn bảo lưu được, hạn bị kéo dài vô ích và gia hạn
    xếp hàng sau ngày đã kéo dài.
BU4 tên/mô tả gói nhận ký tự điều khiển; số chuỗi "300_000"/chữ số
    không phải ASCII lọt qua _parse_int.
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

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit66.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member66 {self.seq}",
            "phone": f"09000066{self.seq:02d}",
        })

    def plan(self, months=1, price=300000, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, start=None, pay=0, promotion_id=None):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": promotion_id}
        if start:
            payload["start_date"] = start.isoformat()
        sub = services.create_subscription(self.conn, payload)
        if pay:
            invoice = self.invoice_of(member["id"], sub["id"])
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": pay})
        return sub

    def invoice_of(self, member_id, subscription_id):
        return [i for i in services.list_invoices(self.conn, member_id)
                if i["subscription_id"] == subscription_id][0]


class CancelDebtTest(_Base):
    def test_cancel_unpaid_keeps_used_value_debt(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(),
                             start=TODAY - timedelta(days=9))
        used = services.subscription_used_value(
            self.conn, services.get_subscription(self.conn, sub["id"]))
        self.assertGreater(used, 0)
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 0)
        invoice = self.invoice_of(member["id"], sub["id"])
        self.assertNotEqual(invoice["status"], "cancelled")
        self.assertEqual(invoice["debt_vnd"], used)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], used)
        # Thu được phần nợ còn lại sau hủy.
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": used})
        self.assertEqual(
            self.invoice_of(member["id"], sub["id"])["debt_vnd"], 0)

    def test_cancel_expired_unpaid_keeps_full_debt(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(),
                             start=TODAY - timedelta(days=60))
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 0)
        invoice = self.invoice_of(member["id"], sub["id"])
        self.assertEqual(invoice["debt_vnd"], 300000)

    def test_cancel_paid_more_than_used_still_refunds_and_cancels(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(), pay=100000)
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertGreater(result["refund_vnd"], 0)
        invoice = self.invoice_of(member["id"], sub["id"])
        self.assertEqual(invoice["status"], "cancelled")
        self.assertEqual(invoice["debt_vnd"], 0)

    def test_cancel_partially_paid_less_than_used(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(),
                             start=TODAY - timedelta(days=29), pay=10000)
        used = services.subscription_used_value(
            self.conn, services.get_subscription(self.conn, sub["id"]))
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 0)
        invoice = self.invoice_of(member["id"], sub["id"])
        self.assertEqual(invoice["status"], "partial")
        self.assertEqual(invoice["debt_vnd"], used - 10000)


class BestPromotionZeroValueTest(_Base):
    def _promo(self, **extra):
        payload = {
            "name": "Ưu đãi nhỏ",
            "start_date": (TODAY - timedelta(days=1)).isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(),
            "applies_to": "all",
        }
        payload.update(extra)
        return services.create_promotion(self.conn, payload)

    def test_bonus_days_zero_rounded_value_still_auto_applies(self):
        member = self.member()
        plan = self.plan(months=600, price=1000)
        promo = self._promo(benefit_type="bonus_days", bonus_days=1)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])
        self.assertEqual(sub["bonus_days_applied"], 1)

    def test_tiny_percent_still_auto_applies(self):
        member = self.member()
        plan = self.plan(months=1, price=10)
        promo = self._promo(benefit_type="discount_percent",
                            discount_value=1)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])


class FreezeExhaustedTest(_Base):
    def test_freeze_sessions_exhausted_rejected(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(sessions=1), pay=300000)
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, checkin["id"])
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"], {"days": 10})
        after = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(after["end_date"], sub["end_date"])
        self.assertFalse(after["frozen_until"])


class PlanInputTest(_Base):
    def test_plan_control_chars_rejected(self):
        for i, payload in enumerate((
                {"name": "A\nB", "price_vnd": 1000, "duration_months": 1},
                {"name": "A\x00B", "price_vnd": 1000, "duration_months": 2},
                {"price_vnd": 1000, "duration_months": 3,
                 "description": "x\x00y"},
        )):
            with self.subTest(i=i):
                with self.assertRaises(services.GymError):
                    services.create_plan(self.conn, payload)

    def test_parse_int_rejects_underscore_and_non_ascii_digits(self):
        for i, value in enumerate(("300_000", "٣٠٠٠٠٠", "３０００００")):
            with self.subTest(value=value):
                with self.assertRaises(services.GymError):
                    services.create_plan(self.conn, {
                        "price_vnd": value, "duration_months": i + 1})
        # Chuỗi số ASCII thường vẫn nhận.
        plan = services.create_plan(self.conn, {
            "price_vnd": "300000", "duration_months": "6"})
        self.assertEqual(plan["price_vnd"], 300000)


class LifecycleLockTest(_Base):
    """Tổ hợp đúng sẵn, khóa lại tránh hồi quy."""

    def test_renew_after_middle_cancelled_requeues_in_gap(self):
        member = self.member()
        plan = self.plan()
        first = self.subscribe(member, plan, pay=300000)
        second = services.renew_subscription(
            self.conn, first["id"], {"promotion_id": None})
        third = services.renew_subscription(
            self.conn, second["id"], {"promotion_id": None})
        services.cancel_subscription(self.conn, second["id"], {})
        renewed = services.renew_subscription(
            self.conn, first["id"], {"promotion_id": None})
        self.assertEqual(renewed["start_date"], second["start_date"])
        self.assertEqual(renewed["end_date"], second["end_date"])
        self.assertEqual(
            services.get_subscription(self.conn, third["id"])["start_date"],
            third["start_date"])

    def test_freeze_resume_same_day_net_zero_repeatedly(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(), pay=300000)
        for _ in range(3):
            services.freeze_subscription(self.conn, sub["id"], {"days": 30})
            resumed = services.resume_subscription(self.conn, sub["id"])
            self.assertEqual(resumed["end_date"], sub["end_date"])

    def test_trial_survives_queued_cancel(self):
        member = self.member()
        services.start_trial(self.conn, member["id"], 7)
        sub = self.subscribe(member, self.plan(),
                             start=TODAY + timedelta(days=3))
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertIsNone(checkin["subscription_id"])
        services.check_out(self.conn, checkin["id"])
        services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(
            services.get_member(self.conn, member["id"])["status"], "trial")

    def test_change_frozen_package_unfreezes_new(self):
        member = self.member()
        sub = self.subscribe(member, self.plan(), pay=300000)
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        new_plan = self.plan(months=3, price=800000)
        new = services.change_subscription(self.conn, sub["id"], {
            "plan_id": new_plan["id"], "promotion_id": None})
        self.assertEqual(
            services.get_member(self.conn, member["id"])["status"], "active")
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertEqual(checkin["subscription_id"], new["id"])


if __name__ == "__main__":
    unittest.main()
