"""Vòng rà soát 127 — khuyến mại sâu lần bảy.

EC1 Snapshot bỏ lỡ khuyến mại báo oan chương trình tạo sau lúc đăng
    ký cùng ngày (so ngày thay vì instant như đường tính động).
EC2 Giờ tạo/cập nhật/xóa khuyến mại trả nguyên văn biến thể; chương
    trình gắn gói không tồn tại hiện plan_name trống thành "Tất cả gói".
EC3 Sửa từng phần: hai ngày rác không sửa được từng ngày một; sửa
    discount/bonus khi benefit_type rác bị lặng lẽ bỏ qua.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit127.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member127 {self.seq}",
            "phone": f"09000127{self.seq:02d}",
        })

    def plan(self):
        return services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 1})

    def promo(self, name="Promo127", **kw):
        payload = {
            "name": name, "start_date": day(-1), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all",
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def raw_update_promo(self, promo_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE promotions SET {assignments} WHERE id = ?",
            (*fields.values(), promo_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")


class MissedSnapshotInstantTest(_Base):
    def test_promo_created_after_registration_same_day_not_missed(self):
        plan = self.plan()
        member = self.member()
        promo = self.promo(name="FutureCreated")
        future = datetime.now(timezone.utc) + timedelta(hours=2)
        self.raw_update_promo(
            promo["id"],
            created_at=future.strftime("%Y-%m-%d %H:%M:%S"))
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0), "promotion_id": None})
        rows = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(rows[0]["id"], sub["id"])
        self.assertEqual(rows[0]["missed_promotions"], [])

    def test_promo_created_before_registration_still_missed(self):
        plan = self.plan()
        member = self.member()
        self.promo(name="AlreadyThere")
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0), "promotion_id": None})
        rows = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(rows[0]["missed_promotions"], ["AlreadyThere"])


class PromotionTimesAndMissingPlanTest(_Base):
    def test_variant_times_canonical_and_missing_plan_named(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        self.raw_update_promo(
            promo["id"], plan_id=99999,
            created_at=TODAY.strftime("%d-%m-%Y") + " 01:02:03",
            updated_at=TODAY.strftime("%d/%m/%Y") + " 04:05:06")
        for got in (services.list_promotions(self.conn)[0],
                    services.get_promotion(self.conn, promo["id"])):
            self.assertRegex(
                got["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertRegex(
                got["updated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertEqual(got["plan_name"], "(gói đã xóa)")
            self.assertFalse(got["plan_usable"])


class PartialUpdateTest(_Base):
    def test_fix_dates_one_at_a_time_when_both_garbage(self):
        promo = self.promo()
        self.raw_update_promo(
            promo["id"], start_date="garbage", end_date="junk")
        got = services.update_promotion(
            self.conn, promo["id"], {"start_date": day(-1)})
        self.assertEqual(got["start_date"], day(-1))
        self.assertEqual(got["status"], "inactive")
        got = services.update_promotion(
            self.conn, promo["id"], {"end_date": day(30)})
        self.assertEqual(got["end_date"], day(30))
        self.assertEqual(got["status"], "active")

    def test_sent_date_still_checked_against_parseable_other(self):
        promo = self.promo()
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"start_date": day(31)})
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"end_date": day(-2)})

    def test_fix_amounts_while_benefit_garbage_not_ignored(self):
        promo = self.promo()
        self.raw_update_promo(
            promo["id"], benefit_type="gift_plan",
            discount_value="garbage", bonus_days="junk")
        got = services.update_promotion(
            self.conn, promo["id"], {"discount_value": 50000})
        self.assertEqual(got["discount_value"], 50000)
        self.assertEqual(got["status"], "inactive")
        got = services.update_promotion(
            self.conn, promo["id"], {"bonus_days": 7})
        self.assertEqual(got["bonus_days"], 7)
        got = services.update_promotion(
            self.conn, promo["id"], {"benefit_type": "discount_fixed"})
        self.assertEqual(got["status"], "active")
        self.assertEqual(got["discount_value"], 50000)

    def test_rename_and_delete_garbage_benefit_promo(self):
        promo = self.promo()
        self.raw_update_promo(
            promo["id"], benefit_type="gift_plan", applies_to="vip")
        got = services.update_promotion(
            self.conn, promo["id"], {"name": "Renamed127"})
        self.assertEqual(got["name"], "Renamed127")
        self.assertEqual(got["status"], "inactive")
        self.assertEqual(
            services.delete_promotion(self.conn, promo["id"]), {"ok": True})
        self.assertEqual(services.list_promotions(self.conn), [])


if __name__ == "__main__":
    unittest.main()
