"""Vòng rà soát 126 — gói/đăng ký sâu lần bảy.

Bảo lưu/chuyển nhượng/hủy gói xét lượt mở nguyên văn SQL nên lượt
BLOB/toàn giác/checkout_at='false' lọt; chuyển nhượng lọt lịch PT
biến thể; sửa gói từng phần tạo trùng thời hạn+buổi và ghi lại số
biến thể nguyên văn; giờ tạo gói/đăng ký nguyên văn làm sắp xếp và
bỏ lỡ khuyến mại sai; migration reset buổi/bonus/version nhóm nghìn
và is_active '2'.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit126.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()
        # Dữ liệu biến thể chèn lúc app đang chạy (bảng tính/DB cũ)
        # vượt CHECK của schema hiện tại như vòng 115.
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member126 {self.seq}",
            "phone": f"090000126{self.seq}",
        })

    def plan(self, months=None, sessions=None):
        self.seq += 1
        payload = {
            "price_vnd": 300000,
            "duration_months": months if months is not None else 30 + self.seq,
        }
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscription(self, member=None, plan=None):
        member = member or self.member()
        plan = plan or self.plan()
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})

    def variant_open_checkin(self, member_id, subscription_id):
        # Lượt mở 5 phút trước: cùng ngày hoặc trong ân hạn 30 phút
        # qua nửa đêm ở mọi múi giờ, không thành lượt stale.
        moment = datetime.now() - timedelta(minutes=5)
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, result,"
            " checkin_at, checkout_at) VALUES (?, ?, ?, ?, 'false')",
            (str(member_id).encode(), str(subscription_id).encode(),
             "ＡＣＣＥＰＴＥＤ",
             moment.strftime("%d-%m-%Y %H:%M:%S")))
        self.conn.commit()
        return int(cur.lastrowid)


class OpenCheckinVariantTest(_Base):
    def test_freeze_blocked_by_variant_open_checkin(self):
        sub = self.subscription()
        self.variant_open_checkin(sub["member_id"], sub["id"])
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"], {"days": 3})

    def test_transfer_blocked_by_variant_open_checkin_and_pt(self):
        sub = self.subscription()
        target = self.member()
        self.variant_open_checkin(sub["member_id"], sub["id"])
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub["id"], {"to_member_id": target["id"]})

        sub2 = self.subscription()
        target2 = self.member()
        trainer_id = self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES ('PT126')").lastrowid
        future = date.today() + timedelta(days=2)
        self.conn.execute(
            "INSERT INTO pt_sessions(member_id, trainer_id, scheduled_at,"
            " status) VALUES (?, ?, ?, ?)",
            (str(sub2["member_id"]).encode(), trainer_id,
             future.strftime("%d-%m-%Y 10:00:00"),
             "ＳＣＨＥＤＵＬＥＤ"))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub2["id"], {"to_member_id": target2["id"]})

    def test_cancel_closes_all_variant_open_checkins(self):
        sub = self.subscription()
        first = self.variant_open_checkin(sub["member_id"], sub["id"])
        second = self.variant_open_checkin(sub["member_id"], sub["id"])
        services.cancel_subscription(self.conn, sub["id"], {})
        for checkin_id in (first, second):
            row = self.conn.execute(
                "SELECT checkout_at FROM checkins WHERE id = ?",
                (checkin_id,)).fetchone()
            self.assertNotIn(row["checkout_at"], (None, "", "false"))


class UpdatePlanPartialVariantTest(_Base):
    def test_partial_update_cannot_create_duplicate(self):
        self.plan(months=21, sessions=10)
        other = self.plan(months=22, sessions=10)
        self.conn.execute(
            "UPDATE plans SET session_limit = '１０' WHERE id = ?",
            (other["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.update_plan(
                self.conn, other["id"], {"duration_months": 21})

        self.plan(months=23, sessions=12)
        variant = self.plan(months=24, sessions=11)
        self.conn.execute(
            "UPDATE plans SET duration_months = '２３' WHERE id = ?",
            (variant["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.update_plan(
                self.conn, variant["id"], {"session_limit": 12})

    def test_partial_update_canonicalizes_salvageable_raw(self):
        plan = self.plan(months=25, sessions=10)
        self.conn.execute(
            "UPDATE plans SET name = ?, price_vnd = CAST('300.000' AS BLOB),"
            " duration_months = '２５', session_limit = '１０',"
            " description = 'Ｍô tả' WHERE id = ?",
            ("Gói EB126".encode(), plan["id"]))
        self.conn.commit()
        result = services.update_plan(
            self.conn, plan["id"], {"is_active": True})
        self.assertEqual(result["name"], "Gói EB126")
        row = self.conn.execute(
            "SELECT name, price_vnd, duration_months, session_limit,"
            " description FROM plans WHERE id = ?",
            (plan["id"],)).fetchone()
        self.assertEqual(row["name"], "Gói EB126")
        self.assertEqual(row["price_vnd"], 300000)
        self.assertEqual(row["duration_months"], 25)
        self.assertEqual(row["session_limit"], 10)
        self.assertEqual(row["description"], "Mô tả")
        audit = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'update_plan'"
            " ORDER BY id DESC LIMIT 1").fetchone()
        self.assertNotIn("b'", audit["detail"])


class PlanSubscriptionTimestampTest(_Base):
    def test_created_updated_canonical_and_sort_by_instant(self):
        plan = self.plan()
        wall = datetime(2026, 1, 2, 10, 0, 0)
        self.conn.execute(
            "UPDATE plans SET created_at = ?, updated_at = ? WHERE id = ?",
            (wall.strftime("%d-%m-%Y %H:%M:%S"),
             "２０２６-０１-０３ １１:００:００", plan["id"]))
        member = self.member()
        older = self.subscription(member=member)
        newer = self.subscription(member=member)
        self.conn.execute(
            "UPDATE subscriptions SET created_at = '2026-01-01 10:00:00',"
            " updated_at = '2026-01-01 10:00:00' WHERE id = ?",
            (older["id"],))
        self.conn.execute(
            "UPDATE subscriptions SET created_at = ?, updated_at = ?"
            " WHERE id = ?",
            (wall.strftime("%d-%m-%Y %H:%M:%S"),
             "２０２６-０１-０３ １１:００:００", newer["id"]))
        self.conn.commit()

        got_plan = services.get_plan(self.conn, plan["id"])
        expected_created = wall.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.assertEqual(got_plan["created_at"], expected_created)
        self.assertEqual(got_plan["updated_at"], "2026-01-03 11:00:00")

        listed = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(
            [item["id"] for item in listed], [newer["id"], older["id"]])
        self.assertEqual(listed[0]["created_at"], expected_created)
        self.assertEqual(listed[0]["updated_at"], "2026-01-03 11:00:00")

    def test_missed_promotion_created_after_registration_variant(self):
        member = self.member()
        sub = self.subscription(member=member)
        promo = services.create_promotion(self.conn, {
            "name": "KM126 sau đăng ký",
            "start_date": "2026-01-01", "end_date": "2026-01-31",
            "benefit_type": "discount_percent", "discount_value": 10,
            "applies_to": "all",
        })
        self.conn.execute(
            "UPDATE subscriptions SET created_at = '2026-01-02 10:00:00',"
            " missed_promotions_snapshot = NULL, promotion_id = NULL"
            " WHERE id = ?", (sub["id"],))
        self.conn.execute(
            "UPDATE promotions SET created_at = '03-01-2026 10:00:00'"
            " WHERE id = ?", (promo["id"],))
        self.conn.commit()
        listed = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(listed[0]["missed_promotions"], [])


class MigrationGroupedValuesTest(_Base):
    def test_grouped_sessions_bonus_queue_version_active_survive(self):
        plan = self.plan()
        sub = self.subscription(plan=plan)
        self.conn.execute(
            "UPDATE plans SET version = CAST('1.000' AS BLOB), is_active = CAST('2' AS BLOB)"
            " WHERE id = ?", (plan["id"],))
        self.conn.execute(
            "UPDATE subscriptions SET sessions_total = CAST('2.000' AS BLOB),"
            " sessions_used = CAST('1.000' AS BLOB), bonus_days_applied = CAST('1.000' AS BLOB),"
            " queue_shift_days = CAST('1.000' AS BLOB) WHERE id = ?", (sub["id"],))
        self.conn.commit()
        # Runtime trước khi mở lại DB: is_active '2' là đang bán như JS.
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["is_active"], 1)

        self.conn.close()
        self.conn = init_db(self.db_path)
        got_plan = services.get_plan(self.conn, plan["id"])
        self.assertEqual(got_plan["version"], 1000)
        self.assertEqual(got_plan["is_active"], 1)
        got_sub = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(got_sub["sessions_total"], 2000)
        self.assertEqual(got_sub["sessions_used"], 1000)
        self.assertEqual(got_sub["bonus_days_applied"], 1000)
        self.assertEqual(got_sub["queue_shift_days"], 1000)


if __name__ == "__main__":
    unittest.main()
