"""Vòng rà soát 94 — thời gian/ngày tháng sâu lần năm.

Mốc giờ đời cũ dạng slash/T/offset ở điểm danh/mặt/hội viên chưa được
chuẩn hóa như tiền nên sắp xếp/lần cuối/lọc ngày lệch; giờ máy quét
AM/PM, dd-mm-yyyy, compact, 24:00, epoch khoa học bị bỏ thành giờ
nhận; ngày bắt đầu gói/khuyến mại gõ nhầm năm 0206 vẫn tạo được;
poll DAHAHI qua giờ lặp DST xét mốc naive; cửa sổ bảo lưu từ năm
0001 làm streak tràn ngày.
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit94.db"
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
            "full_name": f"Time94 {self.seq}",
            "phone": f"09000094{self.seq:02d}",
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


class LegacyTimestampTest(_Base):
    def test_attendance_face_member_timestamps_normalized_on_open(self):
        member, _plan, sub = self.member_sub()
        moment = (datetime.now() - timedelta(hours=2)).replace(
            minute=0, second=0, microsecond=0)
        slash = moment.strftime("%d/%m/%Y %H:%M:%S")
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, NULL, 'accepted')",
            (member["id"], sub["id"], slash))
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, member_id, result,"
            " occurred_at) VALUES ('FACE94', ?, 'checkin', ?)",
            (member["id"], slash))
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (slash, member["id"]))
        offset_text = moment.astimezone().isoformat(sep="T")
        self.conn.execute(
            "UPDATE subscriptions SET created_at = ? WHERE id = ?",
            (offset_text, sub["id"]))
        self.conn.commit()
        self.reopen()
        expected_utc = moment.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        row = self.conn.execute(
            "SELECT checkin_at FROM checkins WHERE member_id = ?",
            (member["id"],)).fetchone()
        self.assertEqual(row["checkin_at"], expected_utc)
        event = self.conn.execute(
            "SELECT occurred_at FROM face_events"
            " WHERE external_member_id = 'FACE94'").fetchone()
        self.assertEqual(event["occurred_at"], expected_utc)
        created = self.conn.execute(
            "SELECT created_at FROM members WHERE id = ?",
            (member["id"],)).fetchone()
        self.assertEqual(created["created_at"], expected_utc)
        sub_created = self.conn.execute(
            "SELECT created_at FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()
        self.assertEqual(sub_created["created_at"], expected_utc)
        listed = services.list_checkins(
            self.conn, day=moment.date().isoformat())
        self.assertTrue(any(
            item["member_id"] == member["id"] for item in listed))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(
            detail["attendance"]["last_checkin_at"],
            moment.strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(detail["attendance"]["total_days"], 1)

    def test_schedule_timestamps_normalized_to_local_wall(self):
        member, _plan, _sub = self.member_sub()
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT94", "phone": "0900009499"})
        moment = (datetime.now() + timedelta(days=2)).replace(
            hour=10, minute=0, second=0, microsecond=0)
        cur = self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at)"
            " VALUES (?, ?, ?)",
            (trainer["id"], member["id"],
             moment.strftime("%d/%m/%Y %H:%M:%S")))
        pt_id = int(cur.lastrowid)
        cur = self.conn.execute(
            "INSERT INTO class_sessions(title, starts_at) VALUES (?, ?)",
            ("Lớp 94", moment.astimezone().isoformat(sep="T")))
        class_id = int(cur.lastrowid)
        self.conn.commit()
        self.reopen()
        pt = self.conn.execute(
            "SELECT scheduled_at FROM pt_sessions WHERE id = ?",
            (pt_id,)).fetchone()
        self.assertEqual(
            pt["scheduled_at"], moment.strftime("%Y-%m-%d %H:%M:%S"))
        cls = self.conn.execute(
            "SELECT starts_at FROM class_sessions WHERE id = ?",
            (class_id,)).fetchone()
        self.assertEqual(
            cls["starts_at"], moment.strftime("%Y-%m-%d %H:%M:%S"))


class EventDatetimeFormatTest(_Base):
    def test_scanner_datetime_variants(self):
        cases = {
            "09-12-2026 10:00:00 PM": datetime(2026, 12, 9, 22, 0),
            "2026-12-09 12:00:00 AM": datetime(2026, 12, 9, 0, 0),
            "2026-12-09 12:00:00 PM": datetime(2026, 12, 9, 12, 0),
            "20261209 220000": datetime(2026, 12, 9, 22, 0),
            "20261209220000": datetime(2026, 12, 9, 22, 0),
            "2026-12-09 24:00:00": datetime(2026, 12, 10, 0, 0),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(
                    services._parse_event_datetime(text), expected)
        epoch = datetime(
            2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(
            services._parse_event_datetime(f"{epoch:.12e}"),
            services._parse_event_datetime(epoch))


class AncientDateInputTest(_Base):
    def test_subscription_and_promotion_year_typo_rejected(self):
        member, plan, _sub = self.member_sub()
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"],
                "start_date": "0206-12-09", "promotion_id": None,
            })
        with self.assertRaises(services.GymError):
            services.create_promotion(self.conn, {
                "name": "Sai năm", "start_date": "0206-12-01",
                "end_date": "0206-12-31",
                "benefit_type": "discount_percent", "discount_value": 10,
            })


class DahahiDstPollTest(_Base):
    def test_sync_due_uses_instant_across_dst_fold(self):
        base = {
            "enabled": True, "domain": "example.com", "api_url": "",
            "poll_minutes": 10, "last_sync_at": "",
        }
        # Vào 01:55 EDT (-04), nay 01:02 EST (-05): mới 7 phút thật,
        # so giờ tường naive thì mốc thử nằm ở tương lai nên poll ngay.
        settings = {
            **base, "last_attempt_at": "2026-11-01 01:55:00-04:00"}
        now = datetime(
            2026, 11, 1, 1, 2, tzinfo=timezone(timedelta(hours=-5)))
        self.assertFalse(services.dahahi_sync_due(settings, now=now))
        later = datetime(
            2026, 11, 1, 1, 20, tzinfo=timezone(timedelta(hours=-5)))
        self.assertTrue(services.dahahi_sync_due(settings, now=later))


class StreakAncientFreezeTest(_Base):
    def test_freeze_window_from_year_one_does_not_overflow(self):
        member, _plan, sub = self.member_sub()
        self.conn.execute(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?, ?, '0001-01-01', ?)",
            (sub["id"], member["id"],
             services.today().isoformat()))
        self.conn.commit()
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 0)


if __name__ == "__main__":
    unittest.main()
