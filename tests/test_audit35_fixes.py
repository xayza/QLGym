"""Vòng 35: vòng đời hội viên sâu.

Mọi mốc ngày/giờ tương đối với hiện tại/quá khứ, không ghi cứng giờ
hôm nay ở tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit35Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Hội Viên {self.seq}", "phone": f"09000035{self.seq:02d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)


class IdentifierCollisionTest(Audit35Base):
    def test_phone_with_letters_rejected_create_and_update(self):
        with self.assertRaises(services.GymError):
            services.create_member(
                self.conn, {"full_name": "A", "phone": "abc0901234567xyz"}
            )
        member = self.member()
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {"phone": "xyz0909999999"})
        # Cách gõ hợp lệ vẫn được: +84, khoảng trắng, chấm, gạch.
        ok = services.create_member(
            self.conn, {"full_name": "B", "phone": "+84 901.234-568"}
        )
        self.assertEqual(ok["phone"], "0901234568")

    def test_member_code_case_variant_duplicate_rejected(self):
        self.member(code="HV9001")
        with self.assertRaises(services.GymError):
            self.member(code="hv9001")

    def test_face_code_type_and_length(self):
        member = self.member()
        for bad in (["HV1"], {"x": 1}, True, "X" * 129):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(services.GymError):
                    services.set_member_face_code(
                        self.conn, member["id"], {"external_member_id": bad}
                    )
        with self.assertRaises(services.GymError):
            self.member(face_external_id="Y" * 129)


class TrialLifecycleTest(Audit35Base):
    def test_trial_after_started_subscription_rejected(self):
        member = self.member()
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 1}
        )
        start = (date.today() - timedelta(days=60)).isoformat()
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "promotion_id": None, "start_date": start},
        )
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 3)
        # Không đốt lượt tập thử vào trial_until vô hiệu.
        self.assertFalse(services.get_member(self.conn, member["id"])["trial_until"])

    def test_trial_days_strict_type(self):
        for bad in ("abc", 1.9, True, [3], None):
            member = self.member()
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(services.GymError):
                    services.start_trial(self.conn, member["id"], bad)


class MeasurementBoundaryTest(Audit35Base):
    def test_measurement_bool_note_and_tiny_height(self):
        member = self.member()
        for bad in (
            {"weight_kg": True},
            {"weight_kg": 70, "note": "x" * 1001},
            {"weight_kg": 70, "note": ["x"]},
            {"weight_kg": 70, "height_cm": 1},
            {"weight_kg": 0.5},
        ):
            with self.subTest(bad=str(bad)[:40]):
                with self.assertRaises(services.GymError):
                    services.add_measurement(self.conn, member["id"], bad)
        ok = services.add_measurement(
            self.conn, member["id"], {"weight_kg": 70, "height_cm": 175}
        )
        self.assertTrue(ok["id"])


class StreakAndHugeIdTest(Audit35Base):
    def test_streak_over_60_days_not_capped(self):
        member = self.member()
        # Giờ địa phương hôm nay lùi từng ngày, lưu UTC như app.
        now_local = datetime.now()
        for i in range(70):
            local = now_local - timedelta(days=i)
            utc = local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            self.conn.execute(
                "INSERT INTO checkins(member_id, source, result, checkin_at, checkout_at)"
                " VALUES (?, 'manual', 'accepted', ?, ?)",
                (member["id"], utc, utc),
            )
        self.conn.commit()
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 70)
        self.assertEqual(detail["attendance"]["current_streak_days"], 70)

    def test_huge_member_id_friendly_error(self):
        with self.assertRaises(services.GymError):
            services.get_member(self.conn, 10**30)
        with self.assertRaises(services.GymError):
            services._parse_int(10**30)
        with self.assertRaises(services.GymError):
            services._parse_int(float(10**30))


if __name__ == "__main__":
    unittest.main()
