"""Vòng 40: quét mặt/điểm danh sâu.

Mọi mốc giờ tương đối với hiện tại/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db
from app.services import GymError

PAST = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
JPG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"x" * 50).decode()


class Audit40Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000}
        )
        self.member = services.create_member(
            self.conn, {"full_name": "An", "phone": "0901000001"}
        )
        services.create_subscription(
            self.conn,
            {
                "member_id": self.member["id"],
                "plan_id": self.plan["id"],
                "start_date": (date.today() - timedelta(days=1)).isoformat(),
            },
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def open_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]


class DeviceAndPayloadTest(Audit40Base):
    def test_face_scan_unknown_device_id_does_not_crash_after_checkin(self):
        result = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"], "device_id": 7, "match_score": 0.9},
        )
        self.assertEqual(result["action"], "checkin")
        self.assertIsNone(result["checkin"]["device_id"])
        self.assertEqual(self.open_count(), 1)

    def test_manual_checkin_payload_junk_sanitized(self):
        result = services.check_in(
            self.conn,
            {
                "member_id": self.member["id"],
                "device_id": [1],
                "match_score": "abc",
                "note": "x" * 5000,
            },
        )
        self.assertIsNone(result["device_id"])
        self.assertIsNone(result["match_score"])
        self.assertLessEqual(len(result["note"]), 1000)
        with self.assertRaises(GymError):
            services.check_in(
                self.conn, {"member_id": self.member["id"], "note": ["x"]}
            )


class AliasDedupTest(Audit40Base):
    def test_event_id_retry_with_face_code_alias_is_duplicate(self):
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "FACE1"}
        )
        first = services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "external_event_id": "E1",
                "occurred_at": PAST,
            },
        )
        self.assertEqual(first["action"], "checkin")
        retry = services.face_scan(
            self.conn,
            {"external_member_id": "FACE1", "external_event_id": "E1"},
        )
        self.assertEqual(retry["action"], "duplicate")
        self.assertEqual(self.open_count(), 1)

    def test_occurred_retry_with_alias_and_member_id_is_duplicate(self):
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "FACE1"}
        )
        first = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"], "occurred_at": PAST},
        )
        self.assertEqual(first["action"], "checkin")
        # Cùng giờ xảy ra, định danh khác (mã mặt / member_id): vẫn là gửi lại.
        # Đưa occurred_at về hiện tại ở lượt thử thứ hai không dùng được vì
        # khác giờ; ở đây giữ nguyên giờ gốc như máy retry thật.
        retry = services.face_scan(
            self.conn, {"external_member_id": "FACE1", "occurred_at": PAST}
        )
        self.assertEqual(retry["action"], "duplicate")
        retry2 = services.face_scan(
            self.conn, {"member_id": self.member["id"], "occurred_at": PAST}
        )
        self.assertEqual(retry2["action"], "duplicate")
        self.assertEqual(self.open_count(), 1)


class DirectionTest(Audit40Base):
    def test_direction_variants_explicit_in_out(self):
        for direction in ("check-in", "CHECK_IN", "enter", "vao"):
            with self.subTest(direction=direction):
                tmp = tempfile.TemporaryDirectory()
                conn = init_db(Path(tmp.name) / "t.db")
                try:
                    plan = services.create_plan(
                        conn, {"duration_months": 1, "price_vnd": 300000}
                    )
                    member = services.create_member(
                        conn, {"full_name": "An", "phone": "0901000001"}
                    )
                    services.create_subscription(
                        conn,
                        {
                            "member_id": member["id"],
                            "plan_id": plan["id"],
                            "start_date": (date.today() - timedelta(days=1)).isoformat(),
                        },
                    )
                    services.face_scan(
                        conn,
                        {"external_member_id": member["code"], "occurred_at": PAST},
                    )
                    result = services.face_scan(
                        conn,
                        {"external_member_id": member["code"], "direction": direction},
                    )
                    self.assertEqual(result["action"], "duplicate")
                finally:
                    conn.close()
                    tmp.cleanup()

    def test_direction_out_variants_and_nested_rejected_when_not_inside(self):
        for payload in (
            {"direction": "check-out"},
            {"direction": "CHECK_OUT"},
            {"direction": "exit"},
            {"direction": "ra"},
            {"data": {"direction": "checkout"}},
        ):
            with self.subTest(payload=payload):
                result = services.face_scan(
                    self.conn,
                    {"external_member_id": self.member["code"], **payload},
                )
                self.assertEqual(result["action"], "rejected")
                self.assertEqual(self.open_count(), 0)

    def test_dahahi_direction_variant_out_rejected(self):
        summary = services.import_dahahi_records(
            self.conn,
            [
                {
                    "employee_code": self.member["code"],
                    "attenTime": PAST,
                    "direction": "check-out",
                }
            ],
        )
        self.assertEqual(summary["rejected"], 1)
        self.assertEqual(summary["checkin"], 0)


class EventTimeAndImageTest(Audit40Base):
    def test_garbage_occurred_falls_back_to_valid_event_time(self):
        result = services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "occurred_at": "garbage",
                "event_time": PAST,
            },
        )
        self.assertEqual(result["action"], "checkin")
        self.assertEqual(result["checkin"]["checkin_at"], PAST)

    def test_dahahi_garbage_atten_time_falls_back(self):
        summary = services.import_dahahi_records(
            self.conn,
            [
                {
                    "employee_code": self.member["code"],
                    "attenTime": "garbage",
                    "time": PAST,
                }
            ],
        )
        self.assertEqual(summary["checkin"], 1)

    def test_parse_event_datetime_strict(self):
        self.assertIsNone(services._parse_event_datetime("2020-01-01 10:00:00GARBAGE"))
        self.assertIsNone(services._parse_event_datetime("2020-01-01"))
        self.assertIsNone(services._parse_event_datetime(0))
        self.assertIsNone(services._parse_event_datetime(-1))
        expected = (
            datetime(2020, 1, 1, 10, 0, tzinfo=timezone.utc)
            .astimezone()
            .replace(tzinfo=None)
        )
        self.assertEqual(
            services._parse_event_datetime("2020-01-01T10:00:00+0000"), expected
        )

    def test_nested_scan_image_sets_avatar(self):
        services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "data": {"attenImage": JPG},
            },
        )
        avatar = services.get_member(self.conn, self.member["id"])["avatar_path"]
        self.assertTrue(avatar.startswith("/faces/"), avatar)


class IdAndGraceTest(Audit40Base):
    def test_checkout_and_delete_face_event_bool_huge_ids(self):
        checkin = services.check_in(self.conn, {"member_id": self.member["id"]})
        for bad_id in (True, 10**30, 1.5, "abc"):
            with self.subTest(bad_id=repr(bad_id)):
                with self.assertRaises(GymError):
                    services.check_out(self.conn, bad_id)
        self.assertEqual(self.open_count(), 1)
        services.face_scan(self.conn, {"external_member_id": "UNKNOWN1"})
        for bad_id in (True, 10**30, 1.5, "abc"):
            with self.subTest(bad_id=repr(bad_id)):
                with self.assertRaises(GymError):
                    services.delete_face_event(self.conn, bad_id)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM face_events").fetchone()[0], 1
        )
        self.assertIsNotNone(checkin)

    def test_list_face_events_huge_since_id_no_crash(self):
        services.face_scan(self.conn, {"external_member_id": self.member["code"]})
        self.assertEqual(services.list_face_events(self.conn, since_id=10**30), [])
        self.assertTrue(services.list_face_events(self.conn, since_id=True))

    def test_manual_checkin_grace_uses_event_time_not_now(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        today_text = date.today().isoformat()
        first = services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "occurred_at": f"{yesterday} 23:58:00",
            },
        )
        self.assertEqual(first["action"], "checkin")
        # Lượt tay ghi bù lúc 00:01 (trong ân hạn 30 phút của lượt 23:58):
        # vẫn đang trong phòng, không tự đóng lượt cũ rồi mở lượt mới.
        with self.assertRaises(GymError):
            services.check_in(
                self.conn,
                {
                    "member_id": self.member["id"],
                    "occurred_at": f"{today_text} 00:01:00",
                },
            )
        self.assertEqual(self.open_count(), 1)


class FaceCodeCaseAndAvatarTest(Audit40Base):
    def test_member_code_and_face_code_case_insensitive(self):
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "FaceABC"}
        )
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": self.member["code"].lower()}
            )["id"],
            self.member["id"],
        )
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "faceabc"}
            )["id"],
            self.member["id"],
        )
        other = services.create_member(
            self.conn, {"full_name": "Binh", "phone": "0901000002"}
        )
        with self.assertRaises(GymError):
            services.set_member_face_code(
                self.conn, other["id"], {"external_member_id": "FACEABC"}
            )

    def test_invalid_avatar_scheme_replaced_by_scan_image(self):
        self.conn.execute(
            "UPDATE members SET avatar_path = 'javascript:alert(1)' WHERE id = ?",
            (self.member["id"],),
        )
        self.conn.commit()
        services.face_scan(
            self.conn, {"external_member_id": self.member["code"], "image": JPG}
        )
        avatar = services.get_member(self.conn, self.member["id"])["avatar_path"]
        self.assertTrue(avatar.startswith("/faces/"), avatar)

    def test_assign_face_code_clears_rejected_reason(self):
        services.face_scan(self.conn, {"external_member_id": "NEWFACE"})
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "NEWFACE"}
        )
        event = services.list_face_events(self.conn)[0]
        self.assertEqual(event["result"], "enrolled")
        self.assertEqual(event["reason"], "")


if __name__ == "__main__":
    unittest.main()
