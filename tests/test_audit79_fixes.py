"""Vòng rà soát 79 — thời gian/ngày tháng sâu lần ba.

Ngày rác đời cũ không được làm sập dashboard/list/report, không được
thành gói/khuyến mại/tập thử/bảo lưu đang hiệu lực, và lượt điểm danh
tương lai không được tính là đang trong phòng hay chặn lượt hiện tại.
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
        self.db_path = Path(self.tmp.name) / "audit79.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Time79 {self.seq}",
            "phone": f"09000079{self.seq:02d}",
        })

    def member_sub(self, *, start=None, months=None):
        member = self.member()
        self.seq += 1
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000,
            "duration_months": months or (12 + self.seq),
        })
        payload = {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        }
        if start is not None:
            payload["start_date"] = start.isoformat()
        sub = services.create_subscription(self.conn, payload)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, plan, sub, invoice

    def insert_checkin(self, member_id, sub_id, moment, *, open_row=False):
        checkout = None if open_row else moment + timedelta(hours=1)
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, ?, 'accepted')",
            (
                member_id, sub_id,
                moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                checkout.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                if checkout else None,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)


class LegacyInvalidDateTest(_Base):
    def test_invalid_promotion_dates_do_not_crash_or_auto_apply(self):
        member, plan, _sub, _invoice = self.member_sub()
        today = services.today()
        promo = services.create_promotion(self.conn, {
            "name": "Rác ngày", "start_date": today.isoformat(),
            "end_date": today.isoformat(), "benefit_type": "discount_percent",
            "discount_value": 50, "applies_to": "all",
        })
        self.conn.execute(
            "UPDATE promotions SET start_date = '2026-99-99',"
            " end_date = '9999-99-99' WHERE id = ?", (promo["id"],))
        self.conn.commit()

        listed = services.list_promotions(self.conn)
        self.assertEqual(listed[0]["status"], "inactive")
        self.assertEqual(services.dashboard(self.conn)["active_promotions"], [])
        other = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": other["id"], "plan_id": plan["id"],
        })
        self.assertIsNone(sub["promotion_id"])
        self.assertEqual(member["id"], member["id"])

    def test_expiring_garbage_row_does_not_hide_valid_row(self):
        member, _plan, sub, _invoice = self.member_sub()
        today = services.today()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            ((today - timedelta(days=20)).isoformat(),
             (today + timedelta(days=5)).isoformat() + "x", sub["id"]))
        plan2 = services.create_plan(self.conn, {
            "price_vnd": 100000, "duration_months": 99})
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date, end_date,"
            " status) VALUES (?, ?, ?, ?, 'active')",
            (member["id"], plan2["id"],
             (today - timedelta(days=20)).isoformat(),
             (today + timedelta(days=10)).isoformat()))
        self.conn.commit()

        expiring = services.dashboard(self.conn)["expiring_soon"]
        self.assertEqual([row["member_id"] for row in expiring], [member["id"]])
        self.assertEqual(expiring[0]["days_remaining"], 10)

    def test_at_risk_invalid_min_start_does_not_crash_report(self):
        member, _plan, sub, _invoice = self.member_sub(
            start=services.today() - timedelta(days=30))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = '0001-99-99' WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        report = services.report_summary(self.conn)
        self.assertNotIn(member["id"], [row["id"] for row in report["at_risk"]])

    def test_invalid_subscription_dates_are_not_active_or_checkinable(self):
        member, _plan, sub, _invoice = self.member_sub()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = '0001-99-99',"
            " end_date = '9999-99-99' WHERE id = ?", (sub["id"],))
        self.conn.commit()

        self.assertIsNone(services.active_subscription(self.conn, member["id"]))
        detail = services.get_member(self.conn, member["id"])
        self.assertEqual(detail["status"], "expired")
        self.assertIsNone(detail["active_subscription"])
        self.assertIsNone(detail["current_subscription"])
        listed = services.list_members(self.conn)[0]
        self.assertEqual(listed["status"], "expired")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})

    def test_invalid_freeze_is_ignored_and_can_freeze_again(self):
        member, _plan, sub, _invoice = self.member_sub()
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = 'x',"
            " frozen_until = '9999-99-99' WHERE id = ?", (sub["id"],))
        self.conn.commit()

        self.assertEqual(
            services.get_member(self.conn, member["id"])["status"], "active")
        with self.assertRaisesRegex(services.GymError, "không đang bảo lưu"):
            services.resume_subscription(self.conn, sub["id"])
        frozen = services.freeze_subscription(
            self.conn, sub["id"], {"days": 2})
        self.assertEqual(
            frozen["frozen_until"],
            (services.today() + timedelta(days=1)).isoformat())
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscription_freezes"
                " WHERE frozen_until = '9999-99-99'").fetchone()[0], 0)

    def test_invalid_trial_does_not_allow_checkin(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET trial_until = '9999-99-99' WHERE id = ?",
            (member["id"],))
        self.conn.commit()

        self.assertEqual(
            services.get_member(self.conn, member["id"])["status"], "expired")
        self.assertEqual(services.list_members(self.conn)[0]["status"], "expired")
        self.assertEqual(services.dashboard(self.conn)["trials"], [])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})

    def test_invalid_invoice_due_date_is_not_overdue(self):
        _member, _plan, _sub, invoice = self.member_sub()
        self.conn.execute(
            "UPDATE invoices SET due_date = '0001-99-99' WHERE id = ?",
            (invoice["id"],))
        self.conn.commit()
        self.assertFalse(services.list_invoices(self.conn)[0]["overdue"])


class FutureCheckinTest(_Base):
    def test_future_open_checkin_does_not_block_or_count_inside(self):
        member, _plan, sub, _invoice = self.member_sub()
        future_id = self.insert_checkin(
            member["id"], sub["id"],
            datetime.now(timezone.utc) + timedelta(days=1), open_row=True)

        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], 0)
        self.assertEqual(dash["inside_list"], [])
        self.assertEqual(services.report_summary(self.conn)["inside_now"], 0)
        self.assertIsNone(
            services.member_detail(self.conn, member["id"])["open_checkin"])

        current = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertNotEqual(current["id"], future_id)
        face = services.face_scan(
            self.conn, {"external_member_id": member["code"]})
        self.assertEqual(face["action"], "duplicate")

    def test_close_all_does_not_close_future_open_before_checkin(self):
        member, _plan, sub, _invoice = self.member_sub()
        future_id = self.insert_checkin(
            member["id"], sub["id"],
            datetime.now(timezone.utc) + timedelta(days=1), open_row=True)
        result = services.close_all_open_checkins(self.conn)
        self.assertEqual(result["closed"], 0)
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (future_id,)).fetchone()
        self.assertIsNone(row["checkout_at"])

    def test_future_attendance_not_counted_in_totals_or_month(self):
        member, _plan, sub, _invoice = self.member_sub()
        now = datetime.now(timezone.utc)
        self.insert_checkin(member["id"], sub["id"], now - timedelta(hours=2))
        for days in range(1, 71):
            self.insert_checkin(
                member["id"], sub["id"], now + timedelta(days=days))

        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["visits_total"], 1)
        self.assertEqual(detail["member"]["workout_days_total"], 1)
        self.assertEqual(detail["attendance"]["total_visits"], 1)
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["days_this_month"], 1)
        self.assertEqual(detail["attendance"]["visits_this_month"], 1)
        self.assertEqual(len(detail["attendance"]["dates"]), 1)
        listed = services.list_members(self.conn)[0]
        self.assertEqual(listed["visits_total"], 1)
        self.assertEqual(listed["workout_days_total"], 1)


class StoredTimestampTest(_Base):
    def test_stored_iso_offset_and_z_are_not_shifted_twice(self):
        # 03:00Z = 10:00 Bangkok / 22:00 hôm trước New York; mốc có
        # offset +07 phải giữ nguyên giờ tường địa phương tương ứng.
        self.assertEqual(
            services._to_local_text("2026-12-09T03:00:00Z"),
            services._to_local_text("2026-12-09 03:00:00"))
        self.assertEqual(
            services._local_date_of("2026-12-09T03:00:00Z"),
            services._local_date_of("2026-12-09 03:00:00"))
        self.assertEqual(
            services._to_local_text("2026-12-09T10:00:00+07:00"),
            services._to_local_text("2026-12-09 03:00:00"))
        self.assertEqual(
            services._local_date_of("2026-12-09T02:00:00"),
            services._local_date_of("2026-12-09 02:00:00"))


class LegacyDateMigrationTest(_Base):
    def test_date_only_columns_normalized_on_reopen(self):
        member, plan, sub, invoice = self.member_sub()
        today = services.today()
        promo = services.create_promotion(self.conn, {
            "name": "Chuẩn hóa", "start_date": today.isoformat(),
            "end_date": today.isoformat(), "benefit_type": "discount_fixed",
            "discount_value": 1000, "applies_to": "all",
        })
        compact = today.strftime("%Y%m%d")
        slash = today.strftime("%d/%m/%Y")
        self.conn.execute(
            "UPDATE members SET birth_date = ?, trial_until = ? WHERE id = ?",
            (compact, slash, member["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " frozen_from = ?, frozen_until = ? WHERE id = ?",
            (compact, slash, compact, slash, sub["id"]))
        self.conn.execute(
            "UPDATE promotions SET start_date = ?, end_date = ? WHERE id = ?",
            (compact, slash, promo["id"]))
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE id = ?",
            (compact, invoice["id"]))
        self.conn.execute(
            "INSERT INTO member_measurements(member_id, measured_on, weight_kg)"
            " VALUES (?, ?, 70)", (member["id"], slash))
        self.conn.commit()
        self.conn.close()

        self.conn = init_db(self.db_path)
        iso = today.isoformat()
        self.assertEqual(tuple(self.conn.execute(
            "SELECT birth_date, trial_until FROM members WHERE id = ?",
            (member["id"],)).fetchone()), (iso, iso))
        self.assertEqual(tuple(self.conn.execute(
            "SELECT start_date, end_date, frozen_from, frozen_until"
            " FROM subscriptions WHERE id = ?", (sub["id"],)).fetchone()),
            (iso, iso, iso, iso))
        self.assertEqual(tuple(self.conn.execute(
            "SELECT start_date, end_date FROM promotions WHERE id = ?",
            (promo["id"],)).fetchone()), (iso, iso))
        self.assertEqual(self.conn.execute(
            "SELECT due_date FROM invoices WHERE id = ?",
            (invoice["id"],)).fetchone()[0], iso)
        self.assertEqual(self.conn.execute(
            "SELECT measured_on FROM member_measurements WHERE member_id = ?",
            (member["id"],)).fetchone()[0], iso)
        self.assertEqual(plan["id"], plan["id"])


if __name__ == "__main__":
    unittest.main()
