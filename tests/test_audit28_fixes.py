"""Vòng 28: hội viên/gói/khuyến mại CRUD + đầu vào biên.

- Gói/khuyến mại dùng int() trực tiếp: số lẻ bị cắt cụt lặng lẽ (giá
  9999.9 thành 9999, tặng 7.9 ngày thành 7), bool thành 1, chữ vỡ
  ValueError thô, số khổng lồ vỡ OverflowError SQLite, tặng 1 tỉ ngày
  tạo được rồi đăng ký gói tự áp dụng là vỡ.
- Hội viên: email rác (a@.b, a@b., có khoảng trắng, @@) vẫn lưu, tên
  dạng list thành chuỗi "['X']", giới tính/mã dài hàng nghìn ký tự,
  is_locked="false" vẫn khóa.
- Khôi phục hội viên mà SĐT đã bị người mới dùng: vỡ IntegrityError thô.
- expected_version lẻ 0.9 bị int() cắt thành 0 nên lọt khóa lạc quan.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit28Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit28.db")
        self.phone_seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.phone_seq += 1
        payload = {"full_name": f"Hội viên {self.phone_seq}", "phone": f"09100000{self.phone_seq:02d}"}
        payload.update(kw)
        return services.create_member(self.conn, payload)

    def plan(self, **kw):
        payload = {"price_vnd": 300000, "duration_months": 1}
        payload.update(kw)
        return services.create_plan(self.conn, payload)

    def promo(self, **kw):
        today = services.today()
        payload = {
            "name": "Khuyến mại",
            "start_date": today.isoformat(),
            "end_date": today.isoformat(),
            "benefit_type": "discount_percent",
            "discount_value": 10,
            "applies_to": "all",
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)


class PlanInputTest(Audit28Base):
    def test_plan_rejects_bool_float_text_and_huge_numbers(self):
        bad_payloads = [
            {"price_vnd": True, "duration_months": 2},
            {"price_vnd": 9999.9, "duration_months": 3},
            {"price_vnd": "abc", "duration_months": 4},
            {"price_vnd": 10**30, "duration_months": 5},
            {"price_vnd": float("nan"), "duration_months": 6},
            {"price_vnd": 1000, "duration_months": True, "session_limit": 5},
            {"price_vnd": 1000, "duration_months": 1.9, "session_limit": 6},
            {"price_vnd": 1000, "duration_months": 10**9},
            {"price_vnd": 1000, "duration_months": 7, "session_limit": True},
            {"price_vnd": 1000, "duration_months": 8, "session_limit": 2.9},
            {"price_vnd": 1000, "duration_months": 9, "name": "N" * 5000},
            {"price_vnd": 1000, "duration_months": 10, "description": "D" * 50000},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:60]):
                with self.assertRaises(services.GymError):
                    services.create_plan(self.conn, payload)

    def test_plan_update_rejects_bad_numbers_and_keeps_old(self):
        plan = self.plan()
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {"price_vnd": 1.5})
        self.assertEqual(services.get_plan(self.conn, plan["id"])["price_vnd"], 300000)

    def test_plan_is_active_string_false_means_inactive(self):
        plan = self.plan(duration_months=2, is_active="false")
        self.assertEqual(plan["is_active"], 0)

    def test_delete_plan_uses_local_today_boundary(self):
        today = services.today()
        ended = self.plan(duration_months=2)
        m1 = self.member()
        services.create_subscription(
            self.conn,
            {"member_id": m1["id"], "plan_id": ended["id"], "promotion_id": None,
             "start_date": (today - timedelta(days=70)).isoformat()},
        )
        self.assertTrue(services.delete_plan(self.conn, ended["id"])["ok"])
        current = self.plan(duration_months=3)
        m2 = self.member()
        services.create_subscription(
            self.conn,
            {"member_id": m2["id"], "plan_id": current["id"], "promotion_id": None,
             "start_date": (today - timedelta(days=89)).isoformat()},
        )
        # Gói 3 tháng bắt đầu 89 ngày trước: còn hạn hôm nay hoặc vừa hết
        # hôm qua tùy tháng lịch — chỉ khẳng định không vỡ và nhất quán
        # với ngày kết thúc thật.
        sub = services.list_subscriptions(self.conn, m2["id"])[0]
        if sub["end_date"] >= today.isoformat():
            with self.assertRaises(services.GymError):
                services.delete_plan(self.conn, current["id"])
        else:
            self.assertTrue(services.delete_plan(self.conn, current["id"])["ok"])


class PromotionInputTest(Audit28Base):
    def test_promotion_rejects_bool_float_text_and_huge_numbers(self):
        bad = [
            {"discount_value": 10.9},
            {"discount_value": True},
            {"discount_value": "abc"},
            {"benefit_type": "discount_fixed", "discount_value": 10**30},
            {"benefit_type": "bonus_days", "discount_value": 0, "bonus_days": 10**9},
            {"benefit_type": "bonus_days", "discount_value": 0, "bonus_days": 7.9},
            {"name": "P" * 5000},
            {"usage_limit": 10**30},
        ]
        for kw in bad:
            with self.subTest(kw=str(kw)[:60]):
                with self.assertRaises(services.GymError):
                    self.promo(**kw)

    def test_promotion_is_active_string_false_means_inactive(self):
        promo = self.promo(is_active="false")
        self.assertEqual(promo["is_active"], 0)
        self.assertEqual(promo["status"], "inactive")

    def test_promotion_boundary_dates_and_tie_best(self):
        today = services.today()
        plan = self.plan()
        # Bắt đầu/kết thúc đúng hôm nay: đang chạy.
        first = self.promo(name="Giảm 10%", discount_value=10)
        # Giá trị bằng nhau (10% của 300k = 30k): chọn ổn định một chương
        # trình, đăng ký tự áp dụng không vỡ và giảm đúng 30k.
        self.promo(name="Giảm 30k", benefit_type="discount_fixed", discount_value=30000)
        member = self.member()
        best = services.best_promotion(self.conn, plan["id"], member["id"])
        self.assertIsNotNone(best)
        self.assertEqual(services.promotion_value_for_plan(best, plan), 30000)
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["discount_vnd"], 30000)
        self.assertEqual(sub["promotion_id"], best["id"])
        # Hết hạn hôm qua / bắt đầu ngày mai: không áp dụng.
        self.promo(name="Hết hôm qua", discount_value=90,
                   start_date=(today - timedelta(days=2)).isoformat(),
                   end_date=(today - timedelta(days=1)).isoformat())
        self.promo(name="Mai mới chạy", discount_value=90,
                   start_date=(today + timedelta(days=1)).isoformat(),
                   end_date=(today + timedelta(days=2)).isoformat())
        member2 = self.member()
        best2 = services.best_promotion(self.conn, plan["id"], member2["id"])
        self.assertEqual(services.promotion_value_for_plan(best2, plan), 30000)
        self.assertEqual(first["status"], "active")


class MemberInputTest(Audit28Base):
    def test_member_rejects_garbage_email(self):
        for email in ["a@.b", "a@b.", "a b@c.d", "a@@b.c", "@b.c", "a@b", "a@-b.c"]:
            with self.subTest(email=email):
                with self.assertRaises(services.GymError):
                    self.member(email=email)
        ok = self.member(email="nguyen.van+a@example.com.vn")
        self.assertEqual(ok["email"], "nguyen.van+a@example.com.vn")

    def test_member_rejects_non_text_and_huge_fields(self):
        with self.assertRaises(services.GymError):
            self.member(full_name=["X"])
        with self.assertRaises(services.GymError):
            self.member(gender="x" * 5000)
        with self.assertRaises(services.GymError):
            self.member(code="C" * 5000)
        with self.assertRaises(services.GymError):
            self.member(phone=["0910000099"])

    def test_member_is_locked_string_false_means_unlocked(self):
        member = self.member(is_locked="false")
        self.assertEqual(member["is_locked"], 0)
        locked = self.member(is_locked="true")
        self.assertEqual(locked["is_locked"], 1)

    def test_restore_member_phone_reused_friendly_error(self):
        old = self.member()
        services.delete_member(self.conn, old["id"])
        services.create_member(self.conn, {"full_name": "Người mới", "phone": old["phone"]})
        with self.assertRaises(services.GymError):
            services.restore_member(self.conn, old["id"])

    def test_expected_version_float_rejected(self):
        member = self.member()
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {"full_name": "Tên mới", "expected_version": 0.9})
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {"full_name": "Tên mới", "expected_version": True})
        updated = services.update_member(
            self.conn, member["id"], {"full_name": "Tên mới", "expected_version": member["version"]}
        )
        self.assertEqual(updated["full_name"], "Tên mới")


class RegistrationEdgeTest(Audit28Base):
    def test_expired_and_cancelled_previous_not_new_member(self):
        today = services.today()
        plan = self.plan()
        self.promo(name="Người mới tặng 7 ngày", benefit_type="bonus_days",
                   discount_value=0, bonus_days=7, applies_to="new_member")
        expired = self.member()
        services.create_subscription(
            self.conn,
            {"member_id": expired["id"], "plan_id": plan["id"], "promotion_id": None,
             "start_date": (today - timedelta(days=90)).isoformat()},
        )
        sub = services.create_subscription(self.conn, {"member_id": expired["id"], "plan_id": plan["id"]})
        self.assertIsNone(sub["promotion_id"])
        cancelled = self.member()
        first = services.create_subscription(
            self.conn, {"member_id": cancelled["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        services.cancel_subscription(self.conn, first["id"], {})
        sub2 = services.create_subscription(self.conn, {"member_id": cancelled["id"], "plan_id": plan["id"]})
        self.assertIsNone(sub2["promotion_id"])

    def test_locked_member_cannot_register(self):
        plan = self.plan()
        member = self.member(is_locked=True)
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})

    def test_search_and_status_filter_consistent(self):
        member = self.member(full_name="Nguyễn %_\\ Văn")
        for query in ["%", "_", "\\", "nguyen", "NGUYỄN"]:
            names = [m["full_name"] for m in services.list_members(self.conn, query)]
            self.assertIn(member["full_name"], names)
        for listed in services.list_members(self.conn):
            self.assertEqual(listed["status"], services.get_member(self.conn, listed["id"])["status"])


if __name__ == "__main__":
    unittest.main()
