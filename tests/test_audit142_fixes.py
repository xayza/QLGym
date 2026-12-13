"""Vòng rà soát 142 — khuyến mại sâu lần tám.

ER1 Ngày khuyến mại dạng tên tháng/kèm giờ thật bị từ chối khi nhập
    và chương trình cũ dạng đó inactive + hiện nguyên văn, trong khi
    ngày bắt đầu gói/hồ sơ đã nhận cùng dạng (vòng 140/141).
ER2 benefit_type/applies_to dạng dấu phân cách/camelCase
    (discount-fixed, newMember) bị coi rác inactive cả nhập mới,
    dữ liệu cũ runtime/migration và giao diện.
ER3 Tên khuyến mại đo độ dài trước khi gộp khoảng trắng nên tên
    hợp lệ bị chặn oan; tên cũ ligature nở qua trần gửi lại nguyên
    văn đã đọc bị chặn như hồ sơ/gói vòng 140/141.
ER4 Giảm tiền cố định đời cũ vượt trần hiện nguyên số khổng lồ qua
    API/giao diện, trong khi giảm %/tặng ngày đã kẹp trần hiển thị.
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


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit142.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member142 {self.seq}",
            "phone": f"09000142{self.seq:02d}",
        })

    def plan(self):
        return services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 1})

    def promo(self, name="Promo142", **kw):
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


class PromotionDateVariantTest(_Base):
    def test_create_with_month_name_and_datetime_dates(self):
        promo = self.promo(
            start_date=TODAY.strftime("%d %b %Y"),
            end_date=(TODAY + timedelta(days=30)).strftime("%b %d, %Y"))
        self.assertEqual(promo["start_date"], day(0))
        self.assertEqual(promo["end_date"], day(30))
        self.assertEqual(promo["status"], "active")
        promo2 = self.promo(
            name="Promo142b",
            start_date=day(-1) + " 10:00:00",
            end_date=(TODAY + timedelta(days=30)).strftime(
                "%d/%m/%Y") + " 23:59")
        self.assertEqual(promo2["start_date"], day(-1))
        self.assertEqual(promo2["end_date"], day(30))

    def test_garbage_time_tail_still_rejected(self):
        with self.assertRaises(services.GymError):
            self.promo(start_date=day(-1) + " 25:99:99")
        with self.assertRaises(services.GymError):
            self.promo(end_date=day(30) + " garbage")

    def test_legacy_runtime_and_migration_dates_active(self):
        plan = self.plan()
        member = self.member()
        promo = self.promo()
        self.raw_update_promo(
            promo["id"],
            start_date=TODAY.strftime("%d %b %Y"),
            end_date=day(30) + " 10:00:00")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["start_date"], day(0))
        self.assertEqual(got["end_date"], day(30))
        self.assertEqual(got["status"], "active")
        # Tự áp dụng vẫn đúng chương trình này (không đổi logic tự áp).
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0)})
        self.assertEqual(sub["promotion_id"], promo["id"])
        # Mở lại DB: migration chuẩn hóa ngày về ISO trong DB.
        self.conn.close()
        self.conn = init_db(self.db_path)
        raw = self.conn.execute(
            "SELECT start_date, end_date FROM promotions WHERE id = ?",
            (promo["id"],)).fetchone()
        self.assertEqual(tuple(raw), (day(0), day(30)))


class PromotionBenefitVariantTest(_Base):
    def test_create_separator_and_camel_variants(self):
        promo = self.promo(
            benefit_type="discount-fixed", applies_to="new-member")
        self.assertEqual(promo["benefit_type"], "discount_fixed")
        self.assertEqual(promo["applies_to"], "new_member")
        self.assertEqual(promo["status"], "active")
        promo2 = self.promo(
            name="Promo142b", benefit_type="bonusDays",
            bonus_days=7, discount_value=0, applies_to="newMember")
        self.assertEqual(promo2["benefit_type"], "bonus_days")
        self.assertEqual(promo2["applies_to"], "new_member")

    def test_legacy_separator_variant_active_and_migrated(self):
        promo = self.promo()
        self.raw_update_promo(
            promo["id"], benefit_type="discount-fixed",
            applies_to="new member")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["benefit_type"], "discount_fixed")
        self.assertEqual(got["applies_to"], "new_member")
        self.assertEqual(got["status"], "active")
        self.conn.close()
        self.conn = init_db(self.db_path)
        raw = self.conn.execute(
            "SELECT benefit_type, applies_to FROM promotions WHERE id = ?",
            (promo["id"],)).fetchone()
        self.assertEqual(tuple(raw), ("discount_fixed", "new_member"))

    def test_garbage_benefit_still_invalid(self):
        with self.assertRaises(services.GymError):
            self.promo(benefit_type="gift-plan")
        promo = self.promo(name="Promo142c")
        self.raw_update_promo(promo["id"], benefit_type="gift-plan")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["status"], "inactive")


class PromotionNameLengthTest(_Base):
    def test_name_length_measured_after_collapsing_spaces(self):
        promo = self.promo(name="A" + " " * 50 + "B" * 90)
        self.assertEqual(len(promo["name"]), 92)

    def test_legacy_ligature_name_resent_unchanged_kept(self):
        promo = self.promo()
        self.raw_update_promo(promo["id"], name="ﬀ" * 60)
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(len(got["name"]), 120)
        updated = services.update_promotion(
            self.conn, promo["id"],
            {"name": got["name"], "end_date": day(31)})
        self.assertEqual(updated["name"], got["name"])
        self.assertEqual(updated["end_date"], day(31))

    def test_new_name_over_limit_still_rejected(self):
        with self.assertRaises(services.GymError):
            self.promo(name="A" * 101)
        promo = self.promo(name="Promo142d")
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn, promo["id"], {"name": "B" * 101})


class PromotionHugeFixedDisplayTest(_Base):
    def test_huge_fixed_discount_capped_in_api(self):
        promo = self.promo()
        self.raw_update_promo(promo["id"], discount_value=10**13)
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["discount_value"], 10**12)
        self.assertEqual(got["status"], "inactive")
        listed = services.list_promotions(self.conn)[0]
        self.assertEqual(listed["discount_value"], 10**12)


if __name__ == "__main__":
    unittest.main()
