"""Vòng rà soát 124 — thời gian/ngày tháng sâu lần bảy.

Ký tự vô hình chèn trong ngày/giờ, mốc canonical 24:00 không được
chuẩn hóa khi mở DB, đuôi rác thành nửa đêm, offset phút/giây >= 60,
giờ sự kiện biến thể và ngày thuần chèn lúc app đang chạy bất nhất
giữa các đường đọc; bảo lưu dời chuỗi chạm 9999-12-31 tràn thô.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_date_value, _legacy_timestamp, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit124.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member_sub(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Time124 {self.seq}",
            "phone": f"090000124{self.seq}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 12 + self.seq})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })
        return member, plan, sub

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class InvisibleDateTimeTest(_Base):
    def test_invisible_chars_in_date_and_timestamp(self):
        yesterday = (datetime.now() - timedelta(days=1)).replace(
            hour=22, minute=0, second=0, microsecond=0)
        raw_date = yesterday.strftime("%Y\u200b-%m-%d")
        raw_moment = yesterday.strftime("%Y-%m-%d\u200b %H:%M:%S")
        self.assertEqual(
            services._safe_parse_date(raw_date), yesterday.date())
        self.assertEqual(
            services.parse_date(raw_date), yesterday.date())
        # ISO naive đã lưu là UTC: hiện địa phương cộng offset máy.
        self.assertEqual(
            services._to_local_text(raw_moment),
            yesterday.replace(tzinfo=timezone.utc).astimezone().strftime(
                "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(
            _legacy_date_value(raw_date), yesterday.date())
        self.assertEqual(
            _legacy_timestamp(raw_moment, local_wall=True),
            yesterday.strftime("%Y-%m-%d %H:%M:%S"))

        member, _plan, sub = self.member_sub()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (raw_date, sub["id"]))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, ?, 'accepted')",
            (member["id"], sub["id"], raw_moment,
             yesterday.strftime("%Y-%m-%d %H:%M:%S\u200b")))
        self.conn.commit()
        self.reopen()
        row = self.conn.execute(
            "SELECT start_date FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()
        self.assertEqual(row["start_date"], yesterday.date().isoformat())
        checkin = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins"
            " WHERE member_id = ?", (member["id"],)).fetchone()
        expected_utc = yesterday.strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(checkin["checkin_at"], expected_utc)
        self.assertEqual(checkin["checkout_at"], expected_utc)


class LegacyTimestampShapeTest(_Base):
    def test_canonical_2400_normalized_on_open(self):
        member, _plan, sub = self.member_sub()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, ?, 'accepted')",
            (member["id"], sub["id"], "2026-12-09 24:00:00",
             "2026-02-30 10:00:00"))
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT124", "phone": "0900001249"})
        cur = self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at)"
            " VALUES (?, ?, '2026-12-09 24:00:00')",
            (trainer["id"], member["id"]))
        pt_id = int(cur.lastrowid)
        self.conn.commit()
        self.reopen()
        checkin = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins"
            " WHERE member_id = ?", (member["id"],)).fetchone()
        self.assertEqual(checkin["checkin_at"], "2026-12-10 00:00:00")
        # Ngày không tồn tại giữ nguyên, không tự đoán sang ngày khác.
        self.assertEqual(checkin["checkout_at"], "2026-02-30 10:00:00")
        pt = self.conn.execute(
            "SELECT scheduled_at FROM pt_sessions WHERE id = ?",
            (pt_id,)).fetchone()
        self.assertEqual(pt["scheduled_at"], "2026-12-10 00:00:00")

    def test_trailing_junk_and_invalid_offset_not_guessed(self):
        self.assertIsNone(_legacy_date_value("2026-12-09 garbage"))
        self.assertIsNone(
            _legacy_timestamp("2026-12-09 garbage", local_wall=False))
        self.assertIsNone(
            _legacy_timestamp("09/12/2026 abc", local_wall=False))
        # Compact kèm phần lẻ giây vẫn là 22:00, không rơi về nửa đêm.
        local = datetime(2026, 12, 9, 22, 0, 0)
        self.assertEqual(
            _legacy_timestamp("20261209 220000.5", local_wall=False),
            local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        for raw in ("2026-12-09 10:00:00+07:99",
                    "2026-12-09 10:00:00+07:00:99",
                    "09/12/2026 10:00:00+07:99"):
            self.assertIsNone(
                _legacy_timestamp(raw, local_wall=False), raw)
            self.assertIsNone(services._stored_moment(raw), raw)
            self.assertIsNone(services._parse_event_datetime(raw), raw)
        # Offset có giây hợp lệ ở dạng slash vẫn đọc đúng instant.
        aware = datetime(2026, 12, 9, 10, 0, 0,
                         tzinfo=timezone(timedelta(hours=7, seconds=30)))
        self.assertEqual(
            _legacy_timestamp(
                "09/12/2026 10:00:00+07:00:30", local_wall=False),
            aware.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(
            services._stored_moment("09/12/2026 10:00:00+07:00:30"),
            aware.astimezone(timezone.utc))


class EventVariantTest(_Base):
    def test_event_time_variants(self):
        self.assertEqual(
            services._parse_event_datetime("09-12-2026 24:00:00"),
            datetime(2026, 12, 10, 0, 0, 0))
        self.assertEqual(
            services._parse_event_datetime("09/12/2026 24:00"),
            datetime(2026, 12, 10, 0, 0, 0))
        self.assertEqual(
            services._parse_event_datetime("20261209 220000.5"),
            datetime(2026, 12, 9, 22, 0, 0))
        self.assertEqual(
            services._parse_event_datetime("2026-12-09, 10:00:00"),
            datetime(2026, 12, 9, 10, 0, 0))
        self.assertEqual(
            _legacy_timestamp("2026-12-09 10:5:00", local_wall=True),
            "2026-12-09 10:05:00")
        self.assertEqual(
            _legacy_timestamp("2026-12-09, 10:00:00", local_wall=True),
            "2026-12-09 10:00:00")


class PureDateRuntimeTest(_Base):
    def test_pure_date_moment_consistent(self):
        day = services.today() + timedelta(days=2)
        expected_utc = datetime(
            day.year, day.month, day.day).astimezone(
                timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(
            services._canonical_utc_text(day.isoformat()), expected_utc)
        self.assertEqual(
            services._canonical_schedule_text(day.isoformat()),
            day.isoformat() + " 00:00:00")

        member, _plan, sub = self.member_sub()
        invoice = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, paid_at)"
            " VALUES (?, 1000, ?)", (invoice["id"], day.isoformat()))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, NULL, 'accepted')",
            (member["id"], sub["id"], day.isoformat()))
        self.conn.commit()
        detail = services.member_detail(self.conn, member["id"])
        self.assertFalse(any(
            item.get("amount_vnd") == 1000
            for item in detail.get("payments", [])))
        self.assertFalse(any(
            str(item.get("checkin_at") or "").startswith(day.isoformat())
            for item in detail.get("checkins", [])))

    def test_pure_date_open_checkin_stale_closes(self):
        member, _plan, sub = self.member_sub()
        yesterday = services.today() - timedelta(days=1)
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, NULL, 'accepted')",
            (member["id"], sub["id"], yesterday.isoformat()))
        self.conn.commit()
        result = services.check_in(
            self.conn, {"member_id": member["id"]})
        self.assertTrue(result["id"])
        old = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE member_id = ?"
            " ORDER BY id LIMIT 1", (member["id"],)).fetchone()
        self.assertIsNotNone(old["checkout_at"])

    def test_pure_date_future_pt_blocks_trainer_delete(self):
        member, _plan, _sub = self.member_sub()
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT124B", "phone": "0900001248"})
        tomorrow = services.today() + timedelta(days=1)
        self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at,"
            " status) VALUES (?, ?, ?, 'scheduled')",
            (trainer["id"], member["id"], tomorrow.isoformat()))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_trainer(self.conn, trainer["id"])


class FreezeOverflowTest(_Base):
    def test_freeze_shifting_queued_to_date_max_is_friendly(self):
        member, plan, sub = self.member_sub()
        end = services.today() + timedelta(days=30)
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            (end.isoformat(), sub["id"]))
        queued = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
            "start_date": (end + timedelta(days=1)).isoformat(),
        })
        self.conn.execute(
            "UPDATE subscriptions SET end_date = '9999-12-31'"
            " WHERE id = ?", (queued["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"], {"days": 1})
        row = self.conn.execute(
            "SELECT frozen_until, end_date FROM subscriptions"
            " WHERE id = ?", (sub["id"],)).fetchone()
        self.assertIsNone(row["frozen_until"])
        self.assertEqual(row["end_date"], end.isoformat())

    def test_freeze_shifting_due_date_to_date_max_is_friendly(self):
        member, plan, sub = self.member_sub()
        end = services.today() + timedelta(days=30)
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            (end.isoformat(), sub["id"]))
        queued = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
            "start_date": (end + timedelta(days=1)).isoformat(),
        })
        self.conn.execute(
            "UPDATE invoices SET due_date = '9999-12-31'"
            " WHERE subscription_id = ?", (queued["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"], {"days": 1})
        row = self.conn.execute(
            "SELECT frozen_until FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()
        self.assertIsNone(row["frozen_until"])


if __name__ == "__main__":
    unittest.main()
