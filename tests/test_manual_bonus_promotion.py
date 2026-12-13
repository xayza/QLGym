"""Tặng thêm ngày tùy ý + chọn khuyến mại tường minh.

Lễ tân tặng thêm số ngày theo ý khách lúc thêm hội viên/đăng ký/
gia hạn: cộng dồn ngày tặng khuyến mại, lưu riêng
manual_bonus_days, nhắc hết hạn theo hạn cuối. Chọn khuyến mại
tay (promotion_id tường minh, null = không áp) được kiểm tra lại
lúc lưu, hết suất báo rõ không lặng lẽ đổi chương trình.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class ManualBonusPromotionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "bonus.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self):
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Bonus {self.seq}",
            "phone": f"0915240{self.seq:03d}"})

    def plan(self, months=1, price=400000):
        self.seq += 1
        return services.create_plan(self.conn, {
            "name": f"Gói bonus {self.seq}", "price_vnd": price,
            "duration_months": months})

    def promotion(self, **extra):
        self.seq += 1
        payload = {
            "name": f"KM {self.seq}",
            "start_date": (TODAY - timedelta(days=1)).isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(),
            "benefit_type": "bonus_days", "bonus_days": 7,
            "applies_to": "all", "is_active": True}
        payload.update(extra)
        return services.create_promotion(self.conn, payload)

    def sub(self, member, plan, **extra):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)

    def test_manual_bonus_0_7_30_and_validation(self):
        plan = self.plan()
        base_end = None
        for days in (0, 7, 30):
            sub = self.sub(self.member(), plan, manual_bonus_days=days)
            self.assertEqual(sub["manual_bonus_days"], days)
            end = date.fromisoformat(sub["end_date"])
            if base_end is None:
                base_end = end
            self.assertEqual((end - base_end).days, days)
        for bad in (-1, 366, 1.5, "abc"):
            with self.assertRaises(services.GymError, msg=str(bad)):
                self.sub(self.member(), plan, manual_bonus_days=bad)

    def test_manual_bonus_stacks_with_promotion_bonus(self):
        plan = self.plan()
        promo = self.promotion(bonus_days=7)
        member = self.member()
        plain = self.sub(self.member(), plan)
        sub = self.sub(member, plan, promotion_id=promo["id"],
                       manual_bonus_days=10)
        self.assertEqual(sub["bonus_days_applied"], 7)
        self.assertEqual(sub["manual_bonus_days"], 10)
        self.assertEqual(
            (date.fromisoformat(sub["end_date"])
             - date.fromisoformat(plain["end_date"])).days, 17)
        # Nhật ký ghi tặng tay.
        details = [r["detail"] for r in
                   services.list_audit_logs(self.conn, 20)]
        self.assertTrue(
            any("tặng thêm 10 ngày" in d for d in details), details)

    def test_renew_manual_bonus_and_expiring_reminder(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member, plan)
        renewed = services.renew_subscription(self.conn, sub["id"], {
            "promotion_id": None, "manual_bonus_days": 15})
        self.assertEqual(renewed["manual_bonus_days"], 15)
        # Nhắc hết hạn theo hạn cuối gồm ngày tặng tay: gói hết hạn
        # sau 3 ngày nhờ tặng tay thì chưa vào danh sách sắp hết hạn
        # hôm nay như gói không tặng.
        member2 = self.member()
        sub2 = self.sub(
            member2, plan,
            start_date=(TODAY - timedelta(days=25)).isoformat(),
            manual_bonus_days=30)
        expiring_ids = [item["id"] for item in
                        services.dashboard(self.conn)["expiring_soon"]]
        self.assertNotIn(sub2["id"], expiring_ids)

    def test_promotion_choice_explicit_and_usage_limit(self):
        plan = self.plan()
        promo_a = self.promotion(
            benefit_type="discount_percent", discount_value=10,
            bonus_days=0)
        promo_b = self.promotion(
            benefit_type="discount_fixed", discount_value=50000,
            bonus_days=0, usage_limit=1)
        # Chọn từng chương trình: hóa đơn đúng số phải trả.
        sub_a = self.sub(self.member(), plan, promotion_id=promo_a["id"])
        inv_a = [i for i in services.list_invoices(self.conn)
                 if i["subscription_id"] == sub_a["id"]][0]
        self.assertEqual(inv_a["discount_vnd"], 40000)
        sub_b = self.sub(self.member(), plan, promotion_id=promo_b["id"])
        inv_b = [i for i in services.list_invoices(self.conn)
                 if i["subscription_id"] == sub_b["id"]][0]
        self.assertEqual(inv_b["discount_vnd"], 50000)
        # Không áp dụng: giá gốc.
        sub_none = self.sub(self.member(), plan, promotion_id=None)
        inv_none = [i for i in services.list_invoices(self.conn)
                    if i["subscription_id"] == sub_none["id"]][0]
        self.assertEqual(inv_none["discount_vnd"], 0)
        # Hết suất: báo rõ, không lặng lẽ đổi chương trình.
        with self.assertRaises(services.GymError) as ctx:
            self.sub(self.member(), plan, promotion_id=promo_b["id"])
        self.assertIn("giới hạn", str(ctx.exception))

    def test_old_db_without_column_migrates(self):
        plan = self.plan()
        sub = self.sub(self.member(), plan, manual_bonus_days=5)
        self.conn.close()
        # Giả lập DB cũ thiếu cột: bỏ cột rồi mở lại phải tự thêm.
        import sqlite3
        raw = sqlite3.connect(self.db_path)
        raw.execute(
            "ALTER TABLE subscriptions DROP COLUMN manual_bonus_days")
        raw.commit()
        raw.close()
        self.conn = init_db(self.db_path)
        reopened = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(reopened["manual_bonus_days"], 0)
        sub2 = self.sub(self.member(), plan, manual_bonus_days=3)
        self.assertEqual(sub2["manual_bonus_days"], 3)


if __name__ == "__main__":
    unittest.main()
