"""Vòng rà soát 202 — khuyến mại sâu lần mười bốn (69/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A1 Sửa khuyến mại gắn gói đã bị xóa cứng vỡ IntegrityError FOREIGN KEY
  thô (sửa từng phần chỉ đổi tên, gửi lại đúng plan_id cũ, payload đầy
  đủ của form sửa đều vỡ) trong khi plan_id rác/âm đã được hạ NULL +
  tắt chương trình từ vòng 82/187. Nay gói không còn tồn tại cũng hạ
  NULL + tắt để quản trị viên chọn lại gói + bật lại; gói xóa mềm còn
  dòng thì giữ nguyên, đổi sang gói không tồn tại khác vẫn báo lỗi.
- A2 Dòng bỏ lỡ tính động (đăng ký cũ chưa có snapshot) mất chương
  trình bị xóa sau lúc đăng ký vì list_promotions loại chương trình
  đã xóa, trái luật snapshot "sửa/xóa sau đó không viết lại dòng bỏ
  lỡ". Nay chương trình xóa sau lúc đăng ký vẫn là bỏ lỡ, xóa trước
  lúc đăng ký thì không.
- A3 (JS, harness riêng) Form sửa khuyến mại số liệu rác/gói không hợp
  lệ hiện số đã kẹp trần + ô "Bật chương trình" vẫn tick: chỉ sửa tên
  rồi lưu là chương trình tự bật lại với giảm 100%/không giới hạn
  suất/mọi gói. Nay form cảnh báo và bỏ tick sẵn, quản trị viên kiểm
  tra số liệu/gói rồi tự tick mới chạy lại.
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
from app.services import GymError

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit202.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member202 {self.seq}",
            "phone": f"0900202{self.seq:03d}",
        })

    def plan(self, price=300000, months=1):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def promo(self, **kw):
        payload = {
            "name": "KM202", "start_date": day(-5), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all", "usage_limit": None,
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def subscribe(self, member, plan, **kw):
        payload = {"member_id": member["id"], "plan_id": plan["id"]}
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def missed(self, member):
        rows = services.list_subscriptions(self.conn, member["id"])
        return rows[0]["missed_promotions"] if rows else []

    def hard_delete_plan(self, plan_id):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys=ON")


class TestPlanHardDeletedUpdate(_Base):
    def test_partial_name_update(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        self.hard_delete_plan(plan["id"])
        updated = services.update_promotion(
            self.conn, promo["id"], {"name": "KM202b"})
        self.assertEqual(updated["name"], "KM202b")
        self.assertIsNone(updated["plan_id"])
        self.assertEqual(updated["is_active"], 0)
        self.assertEqual(updated["status"], "inactive")

    def test_explicit_same_plan_id(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        self.hard_delete_plan(plan["id"])
        updated = services.update_promotion(self.conn, promo["id"], {
            "name": "KM202c", "plan_id": plan["id"]})
        self.assertIsNone(updated["plan_id"])
        self.assertEqual(updated["status"], "inactive")

    def test_full_form_payload(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        self.hard_delete_plan(plan["id"])
        current = services.get_promotion(self.conn, promo["id"])
        updated = services.update_promotion(self.conn, promo["id"], {
            "name": "KM202d", "start_date": day(-5), "end_date": day(30),
            "plan_id": plan["id"], "benefit_type": "discount_fixed",
            "discount_value": 100000, "bonus_days": 0,
            "applies_to": "all", "usage_limit": None, "is_active": 1,
            "expected_version": current["version"],
        })
        self.assertIsNone(updated["plan_id"])
        self.assertEqual(updated["status"], "inactive")

    def test_reactivate_after_choosing_real_plan(self):
        plan = self.plan()
        other = self.plan(600000, 3)
        promo = self.promo(plan_id=plan["id"])
        self.hard_delete_plan(plan["id"])
        services.update_promotion(self.conn, promo["id"], {"name": "KM202e"})
        updated = services.update_promotion(self.conn, promo["id"], {
            "plan_id": other["id"], "is_active": 1})
        self.assertEqual(updated["plan_id"], other["id"])
        self.assertEqual(updated["status"], "active")

    def test_soft_deleted_plan_kept(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        services.delete_plan(self.conn, plan["id"])
        updated = services.update_promotion(
            self.conn, promo["id"], {"name": "KM202f"})
        self.assertEqual(updated["plan_id"], plan["id"])
        self.assertEqual(updated["is_active"], 1)

    def test_move_to_nonexistent_plan_still_error(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        with self.assertRaises(GymError):
            services.update_promotion(
                self.conn, promo["id"], {"plan_id": 999999})

    def test_variant_plan_id_nonexistent_partial(self):
        plan = self.plan()
        promo = self.promo()
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "UPDATE promotions SET plan_id = '999999' WHERE id = ?",
            (promo["id"],))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys=ON")
        updated = services.update_promotion(
            self.conn, promo["id"], {"name": "KM202g"})
        self.assertIsNone(updated["plan_id"])
        self.assertEqual(updated["status"], "inactive")


class TestMissedCreatedAtGuards(_Base):
    # Luật EC1 vòng 127 giữ nguyên: created_at sau lúc đăng ký là
    # chương trình chưa tồn tại lúc đăng ký, không phải bỏ lỡ.
    def test_future_created_at_not_missed_today(self):
        member = self.member()
        plan = self.plan()
        promo = self.promo(name="FutureKM")
        self.conn.execute(
            "UPDATE promotions SET created_at = datetime('now', '+2 days')"
            " WHERE id = ?", (promo["id"],))
        self.conn.commit()
        self.subscribe(member, plan, promotion_id=None)
        self.assertEqual(self.missed(member), [])

    def test_backdated_registration_created_later_not_missed(self):
        member = self.member()
        plan = self.plan()
        self.promo(name="TodayKM")
        self.subscribe(
            member, plan, promotion_id=None, registration_date=day(-2))
        self.assertEqual(self.missed(member), [])

    def test_promo_created_after_registration_not_in_snapshot(self):
        member = self.member()
        plan = self.plan()
        self.subscribe(member, plan, promotion_id=None)
        self.promo(name="LaterKM")
        self.assertEqual(self.missed(member), [])


class TestDynamicMissedDeletedPromo(_Base):
    def _old_subscription(self, promo_created, sub_created, deleted_at):
        member = self.member()
        plan = self.plan()
        promo = self.promo(name="DynKM")
        sub = self.subscribe(member, plan, promotion_id=None)
        self.conn.execute(
            "UPDATE promotions SET created_at = ?, deleted_at = ?"
            " WHERE id = ?", (promo_created, deleted_at, promo["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET missed_promotions_snapshot = NULL,"
            " created_at = ? WHERE id = ?", (sub_created, sub["id"]))
        self.conn.commit()
        return member

    def test_deleted_after_registration_still_missed(self):
        yesterday = day(-1)
        member = self._old_subscription(
            f"{yesterday} 09:00:00", f"{yesterday} 10:00:00",
            f"{yesterday} 12:00:00")
        self.assertEqual(self.missed(member), ["DynKM"])

    def test_deleted_before_registration_not_missed(self):
        yesterday = day(-1)
        member = self._old_subscription(
            f"{yesterday} 09:00:00", f"{yesterday} 10:00:00",
            f"{yesterday} 08:00:00")
        self.assertEqual(self.missed(member), [])

    def test_not_deleted_dynamic_missed_unchanged(self):
        yesterday = day(-1)
        member = self._old_subscription(
            f"{yesterday} 09:00:00", f"{yesterday} 10:00:00", None)
        self.assertEqual(self.missed(member), ["DynKM"])

    def test_deleted_promo_not_auto_applied(self):
        member = self.member()
        plan = self.plan()
        promo = self.promo(name="GoneKM")
        services.delete_promotion(self.conn, promo["id"])
        sub = self.subscribe(member, plan)
        self.assertIsNone(sub["promotion_id"])
        self.assertEqual(self.missed(member), [])


class TestGuards(_Base):
    def test_snapshot_rename_delete_kept(self):
        member = self.member()
        plan = self.plan()
        promo = self.promo(name="SnapKM")
        self.subscribe(member, plan)
        services.update_promotion(
            self.conn, promo["id"], {"name": "RenamedKM"})
        services.delete_promotion(self.conn, promo["id"])
        rows = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(rows[0]["promotion_name"], "SnapKM")
        invoices = services.list_invoices(self.conn, member["id"])
        self.assertEqual(invoices[0]["promotion_name"], "SnapKM")

    def test_weird_promotion_id_types_friendly_error(self):
        member = self.member()
        plan = self.plan()
        promo = self.promo()
        for value in ([promo["id"]], {"id": promo["id"]}, 1.5, True,
                      "1.5", 10 ** 30):
            with self.assertRaises(GymError):
                services.validate_promotion_for_subscription(
                    self.conn, value, plan["id"], member["id"])

    def test_usage_limit_lowered_below_used_exhausted(self):
        plan = self.plan()
        promo = self.promo(usage_limit=5)
        self.subscribe(self.member(), plan)
        self.subscribe(self.member(), plan)
        updated = services.update_promotion(
            self.conn, promo["id"], {"usage_limit": 1})
        self.assertEqual(updated["used_count"], 2)
        self.assertTrue(updated["usage_exhausted"])
        self.assertIsNone(
            services.best_promotion(self.conn, plan["id"],
                                    self.member()["id"]))

    def test_change_auto_after_own_promo_expired(self):
        member = self.member()
        plan = self.plan()
        other = self.plan(600000, 3)
        promo = self.promo(name="OldKM", end_date=day(0))
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE promotions SET end_date = ? WHERE id = ?",
            (day(-1), promo["id"]))
        self.conn.commit()
        self.promo(name="NewKM", discount_value=50000)
        changed = services.change_subscription(
            self.conn, sub["id"], {"plan_id": other["id"]})
        self.assertEqual(changed["promotion_name"], "NewKM")

    def test_register_today_start_after_promo_end(self):
        member = self.member()
        plan = self.plan()
        self.promo(name="TodayOnly", start_date=day(0), end_date=day(0))
        sub = self.subscribe(member, plan, start_date=day(60))
        self.assertEqual(sub["promotion_name"], "TodayOnly")


if __name__ == "__main__":
    unittest.main()
