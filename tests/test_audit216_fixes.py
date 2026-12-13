"""Vòng rà soát 216 — gói/đăng ký sâu lần mười lăm (83/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa (probe216.py/probe216b.py/probe216.js):
- A Tên/mô tả gói chỉ ký hiệu/emoji (⭐/🏋️) bị từ chối hoặc hiện thành
  tên tự sinh/rỗng, snapshot đăng ký mất tên thật (JS vẫn giữ).
- B Số đã lưu chèn dấu tổ hợp/vô hình Mn (giá/tháng/buổi/mã liên kết/
  bonus/queue) đọc thành 0/không giới hạn/mất liên kết ở runtime, JS
  và migration mở lại DB.
- C Ngày bắt đầu/hạn/bảo lưu chèn dấu tổ hợp hoặc dấu ngăn gạch dài/
  chấm giữa dán từ Word bị coi ngày rác: gói mất hiệu lực, bảo lưu
  lệch ngày bắt đầu cửa sổ.
- D Lý do bảo lưu/hủy chỉ dấu tổ hợp lưu nguyên vào nhật ký/hoàn tiền,
  dấu Mn vô hình trong tên/mô tả gói/lý do không được lược, lý do
  ligature nở qua trần 1000 sau NFKC vẫn lọt.
- E is_active gói đời cũ/payload 'đang bán'/'mở bán' đọc thành ngưng
  bán ở server/JS/migration.
- F Status đăng ký đời cũ tiếng Việt 'đang tập'/'đã hủy'/'đã đổi'/
  'hết hạn' không được coi trạng thái thật: gói đang tập mất hiệu
  lực, gói đã hủy gia hạn tiếp được.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


def day(offset: int) -> date:
    return TODAY + timedelta(days=offset)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit216.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member216 {self.seq}",
            "phone": f"090000216{self.seq:02d}"})

    def plan(self, months=1, price=300000, sessions=None, **kw):
        self.seq += 1
        payload = {
            "name": f"Plan216 {self.seq} {months}m", "price_vnd": price,
            "duration_months": months, "session_limit": sessions,
            "description": "", "is_active": True}
        payload.update(kw)
        return services.create_plan(self.conn, payload)

    def sub(self, member_id, plan_id, start=None):
        payload = {"member_id": member_id, "plan_id": plan_id,
                   "promotion_id": None}
        if start is not None:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def raw(self, sql, args=()):
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, args)
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def get(self, sub_id):
        return services.get_subscription(self.conn, sub_id)


class SymbolPlanTest(_Base):
    def test_create_symbol_name_and_emoji_description_kept(self):
        plan = self.plan(name="⭐", description="🏋️⭐")
        self.assertEqual(plan["name"], "⭐")
        self.assertIn("🏋", plan["description"])
        self.assertIn("⭐", plan["description"])

    def test_legacy_symbol_plan_and_snapshot_kept(self):
        plan = self.plan()
        self.raw(
            "UPDATE plans SET name = '⭐', description = '🏋️' WHERE id = ?",
            (plan["id"],))
        got = services.get_plan(self.conn, plan["id"])
        self.assertEqual((got["name"], got["description"]), ("⭐", "🏋️"))
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        self.assertEqual(sub["plan_name"], "⭐")
        self.assertEqual(sub["plan_name_snapshot"], "⭐")

    def test_placeholder_description_still_empty(self):
        plan = self.plan(description="---")
        self.assertEqual(plan["description"], "")


class StoredNumberCombiningTest(_Base):
    def test_sessions_bonus_queue_combining(self):
        plan = self.plan(sessions=10)
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        self.raw(
            "UPDATE subscriptions SET sessions_total = '10️',"
            " sessions_used = '3́', bonus_days_applied = '5́',"
            " queue_shift_days = '7️' WHERE id = ?",
            (sub["id"],))
        got = self.get(sub["id"])
        self.assertEqual(
            (got["sessions_total"], got["sessions_used"],
             got["sessions_remaining"], got["bonus_days_applied"],
             got["queue_shift_days"]),
            (10, 3, 7, 5, 7))

    def test_plan_numbers_combining_register(self):
        plan = self.plan()
        self.raw(
            "UPDATE plans SET price_vnd = '300000️',"
            " duration_months = '2́', session_limit = '12͏'"
            " WHERE id = ?",
            (plan["id"],))
        got = services.get_plan(self.conn, plan["id"])
        self.assertEqual(
            (got["price_vnd"], got["duration_months"],
             got["session_limit"]),
            (300000, 2, 12))
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        self.assertEqual(sub["sessions_total"], 12)

    def test_subscription_ref_ids_combining(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        # FK tắt tạm để chèn mã liên kết dạng chữ như dữ liệu đời cũ.
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "UPDATE subscriptions SET member_id = ?, plan_id = ?"
            " WHERE id = ?",
            (f"{member['id']}́", f"{plan['id']}️", sub["id"]))
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        self.conn.execute("PRAGMA foreign_keys = ON")
        got = self.get(sub["id"])
        self.assertEqual(
            (got["member_id"], got["plan_id"]),
            (member["id"], plan["id"]))

    def test_fraction_number_still_garbage(self):
        self.assertEqual(services._legacy_stored_int("100.5́"), 0)
        self.assertIsNone(services._stored_int_or_none("100.5́"))


class DateCombiningSeparatorTest(_Base):
    def test_start_date_combining_and_en_dash(self):
        plan = self.plan()
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
            "start_date": day(-1).isoformat() + "́"})
        self.assertEqual(sub["start_date"], day(-1).isoformat())
        plan2 = self.plan(months=2)
        member2 = self.member()
        start = day(-1)
        sub2 = services.create_subscription(self.conn, {
            "member_id": member2["id"], "plan_id": plan2["id"],
            "promotion_id": None,
            "start_date": f"{start.day:02d}–{start.month:02d}–{start.year}"})
        self.assertEqual(sub2["start_date"], start.isoformat())

    def test_legacy_end_and_frozen_dates_combining(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-10))
        self.raw(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            (day(10).isoformat() + "́", sub["id"]))
        got = self.get(sub["id"])
        self.assertEqual(got["end_date"], day(10).isoformat())
        self.assertIsNotNone(
            services.active_subscription(self.conn, member["id"]))
        self.raw(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (day(-1).isoformat() + "́", day(5).isoformat() + "️",
             sub["id"]))
        got = self.get(sub["id"])
        self.assertEqual(got["frozen_from"], day(-1).isoformat())
        self.assertEqual(got["frozen_until"], day(5).isoformat())
        self.assertIsNone(
            services.active_subscription(self.conn, member["id"]))

    def test_garbage_date_still_rejected(self):
        plan = self.plan()
        member = self.member()
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"],
                "promotion_id": None, "start_date": "32–12–2026"})


class ReasonInvisibleTest(_Base):
    def test_combining_only_reason_rejected(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"],
                {"days": 3, "reason": "́️"}, user_id=1)

    def test_invisible_mn_stripped_from_reason_and_plan_text(self):
        plan = self.plan(name="Gói️ 1 tháng", description="Tập͏")
        self.assertEqual(plan["name"], "Gói 1 tháng")
        self.assertEqual(plan["description"], "Tập")
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        services.cancel_subscription(
            self.conn, sub["id"], {"reason": "ốm️"}, user_id=1)
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertNotIn("️", detail)

    def test_reason_ligature_length_after_nfkc(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"],
                {"days": 3, "reason": "ﬁ" * 501}, user_id=1)


class VietnamesePlanActiveTest(_Base):
    def test_legacy_and_payload_dang_ban(self):
        plan = self.plan()
        self.raw(
            "UPDATE plans SET is_active = 'đang bán' WHERE id = ?",
            (plan["id"],))
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["is_active"], 1)
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-1))
        self.assertEqual(sub["status"], "active")
        plan2 = self.plan(months=2, is_active="mở bán")
        self.assertEqual(plan2["is_active"], 1)

    def test_ngung_ban_still_inactive(self):
        plan = self.plan()
        self.raw(
            "UPDATE plans SET is_active = 'ngưng bán' WHERE id = ?",
            (plan["id"],))
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["is_active"], 0)


class VietnameseSubscriptionStatusTest(_Base):
    def test_dang_tap_active(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-5))
        self.raw(
            "UPDATE subscriptions SET status = 'đang tập' WHERE id = ?",
            (sub["id"],))
        self.assertEqual(self.get(sub["id"])["status"], "active")
        self.assertIsNotNone(
            services.active_subscription(self.conn, member["id"]))

    def test_da_huy_blocks_renew(self):
        plan = self.plan()
        member = self.member()
        sub = self.sub(member["id"], plan["id"], day(-5))
        self.raw(
            "UPDATE subscriptions SET status = 'đã hủy' WHERE id = ?",
            (sub["id"],))
        self.assertEqual(self.get(sub["id"])["status"], "cancelled")
        with self.assertRaises(services.GymError):
            services.renew_subscription(
                self.conn, sub["id"], {"promotion_id": None}, user_id=1)

    def test_het_han_and_da_doi(self):
        self.assertEqual(
            services._subscription_status("hết hạn"), "expired")
        self.assertEqual(
            services._subscription_status("đã đổi"), "changed")
        self.assertEqual(
            services._subscription_status("đang nghỉ"), "đang nghi")


class MigrationReopenTest(_Base):
    def test_reopen_preserves_symbol_combining_vietnamese(self):
        member = self.member()
        plan = self.plan(sessions=10)
        sub = self.sub(member["id"], plan["id"], day(-5))
        self.raw(
            "UPDATE plans SET name = '⭐', description = '🏋️',"
            " price_vnd = '300000́', duration_months = '1️',"
            " session_limit = '10́', is_active = 'đang bán'"
            " WHERE id = ?",
            (plan["id"],))
        self.raw(
            "UPDATE subscriptions SET status = 'đang tập', end_date = ?,"
            " sessions_total = '10́', sessions_used = '3️'"
            " WHERE id = ?",
            (day(10).isoformat() + "́", sub["id"]))
        self.conn.close()
        self.conn = init_db(self.db_path)
        got_plan = services.get_plan(self.conn, plan["id"])
        got_sub = self.get(sub["id"])
        self.assertEqual(
            (got_plan["name"], got_plan["price_vnd"],
             got_plan["duration_months"], got_plan["session_limit"],
             got_plan["is_active"]),
            ("⭐", 300000, 1, 10, 1))
        self.assertIn("🏋", got_plan["description"])
        self.assertEqual(
            (got_sub["status"], got_sub["end_date"],
             got_sub["sessions_total"], got_sub["sessions_used"]),
            ("active", day(10).isoformat(), 10, 3))


if __name__ == "__main__":
    unittest.main()
