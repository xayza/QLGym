"""Vòng 55: quét mặt/điểm danh sâu lần hai.

Mọi mốc giờ tương đối với hiện tại/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db
from app.services import GymError

JPG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"x" * 200).decode()
RAW_JPG = base64.b64encode(b"\xff\xd8\xff" + b"x" * 200).decode()


def ago(**kwargs) -> str:
    return (datetime.now() - timedelta(**kwargs)).strftime("%Y-%m-%d %H:%M:%S")


class Audit55Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn,
            {"duration_months": 1, "price_vnd": 300000, "session_limit": 10},
        )
        self.member = services.create_member(
            self.conn, {"full_name": "An", "phone": "0901000001"}
        )
        self.sub = services.create_subscription(
            self.conn,
            {
                "member_id": self.member["id"],
                "plan_id": self.plan["id"],
                "start_date": (date.today() - timedelta(days=3)).isoformat(),
            },
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def open_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]

    def sessions_used(self) -> int:
        return self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?", (self.sub["id"],)
        ).fetchone()[0]

    def events(self) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute("SELECT * FROM face_events ORDER BY id")
        ]


class NestedPayloadTest(Audit55Base):
    def test_nested_event_id_and_atten_time_direct_scan(self):
        moment = ago(hours=2)
        first = services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "data": {"event_id": "E9", "attenTime": moment},
            },
        )
        self.assertEqual(first["action"], "checkin")
        self.assertEqual(first["checkin"]["checkin_at"], moment)
        # Máy gửi lại cùng lượt (mã sự kiện lồng/viết hoa): không toggle
        # thành check-out dù lượt vào đã cách đây 2 giờ.
        retry = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"], "EventId": "E9"},
        )
        self.assertEqual(retry["action"], "duplicate")
        self.assertEqual(self.open_count(), 1)

    def test_raw_base64_scan_image_sets_avatar_and_event_image(self):
        result = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"], "attenImage": RAW_JPG},
        )
        self.assertEqual(result["action"], "checkin")
        avatar = services.get_member(self.conn, self.member["id"])["avatar_path"]
        self.assertTrue(avatar.startswith("/faces/"), avatar)
        event = services.list_face_events(self.conn)[0]
        self.assertTrue(event["image_url"].startswith("/faces/"), event["image_url"])

    def test_nested_member_id_and_junk_member_id_fallback(self):
        result = services.face_scan(self.conn, {"data": {"member_id": self.member["id"]}})
        self.assertEqual(result["action"], "checkin")
        # member_id rác nhưng mã nhận diện hợp lệ: vẫn nhận đúng người.
        result = services.face_scan(
            self.conn,
            {
                "member_id": "junk",
                "external_member_id": self.member["code"],
                "direction": "checkout",
            },
        )
        self.assertEqual(result["action"], "checkout")


class OutOfOrderTest(Audit55Base):
    def test_backfill_inside_closed_interval_rejected_no_session(self):
        # Neo hôm qua giữa ngày: mốc tương đối -3h/-2h qua nửa đêm thì
        # lượt đầu thành quên check-out hôm trước, không còn là vào/ra
        # cùng một lượt (test rớt theo giờ chạy).
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        services.face_scan(
            self.conn, {"external_member_id": self.member["code"],
                        "occurred_at": f"{yesterday} 10:00:00"}
        )
        services.face_scan(
            self.conn, {"external_member_id": self.member["code"],
                        "occurred_at": f"{yesterday} 11:00:00"}
        )
        self.assertEqual(self.sessions_used(), 1)
        # Ghi bù lượt vào nằm giữa lượt đã vào/ra: không mở lượt mới,
        # không trừ thêm buổi.
        result = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"],
             "occurred_at": f"{yesterday} 10:30:00"},
        )
        self.assertEqual(result["action"], "rejected")
        self.assertEqual(self.open_count(), 0)
        self.assertEqual(self.sessions_used(), 1)
        with self.assertRaises(GymError):
            services.check_in(
                self.conn,
                {"member_id": self.member["id"],
                 "occurred_at": f"{yesterday} 10:30:00"},
            )
        self.assertEqual(self.sessions_used(), 1)

    def test_scan_before_open_checkin_rejected_not_duplicate(self):
        services.face_scan(
            self.conn, {"external_member_id": self.member["code"], "occurred_at": ago(minutes=10)}
        )
        result = services.face_scan(
            self.conn, {"external_member_id": self.member["code"], "occurred_at": ago(hours=3)}
        )
        self.assertEqual(result["action"], "rejected")
        self.assertIn("trước", result["message"])
        result = services.face_scan(
            self.conn,
            {
                "external_member_id": self.member["code"],
                "occurred_at": ago(hours=4),
                "direction": "out",
            },
        )
        self.assertEqual(result["action"], "rejected")
        self.assertEqual(self.open_count(), 1)

    def test_dahahi_record_before_open_checkin_rejected(self):
        services.face_scan(
            self.conn, {"external_member_id": self.member["code"], "occurred_at": ago(minutes=10)}
        )
        summary = services.import_dahahi_records(
            self.conn,
            [
                {
                    "employee_code": self.member["code"],
                    "attenTime": ago(hours=3),
                    "attenId": "old1",
                }
            ],
        )
        self.assertEqual(summary["rejected"], 1)
        self.assertEqual(summary["duplicate"], 0)
        self.assertEqual(self.open_count(), 1)


class RejectedDedupTest(Audit55Base):
    def test_unknown_rejected_dedup_case_and_exact_old_repeat(self):
        services.face_scan(self.conn, {"external_member_id": "FACE99"})
        services.face_scan(self.conn, {"external_member_id": "face99"})
        self.assertEqual(len(self.events()), 1)
        old = ago(days=1)
        services.face_scan(
            self.conn, {"external_member_id": "FACE99", "occurred_at": old}
        )
        services.face_scan(
            self.conn, {"external_member_id": "face99", "occurred_at": old}
        )
        self.assertEqual(len(self.events()), 2)

    def test_known_member_rejected_spam_deduped(self):
        other = services.create_member(
            self.conn, {"full_name": "Bình", "phone": "0901000002"}
        )
        for _ in range(3):
            result = services.face_scan(
                self.conn, {"external_member_id": other["code"]}
            )
            self.assertEqual(result["action"], "rejected")
        rejected = [e for e in self.events() if e["member_id"] == other["id"]]
        self.assertEqual(len(rejected), 1)


class AttachFaceTest(Audit55Base):
    def test_attach_case_variant_updates_events_and_avatar(self):
        services.face_scan(
            self.conn, {"external_member_id": "FACE77", "attenImage": JPG}
        )
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "face77"}
        )
        event = self.events()[0]
        self.assertEqual(event["member_id"], self.member["id"])
        self.assertEqual(event["result"], "enrolled")
        self.assertEqual(event["reason"], "")
        avatar = services.get_member(self.conn, self.member["id"])["avatar_path"]
        self.assertTrue(avatar.startswith("/faces/"), avatar)

    def test_update_member_face_code_attaches_unknown_events(self):
        services.face_scan(self.conn, {"external_member_id": "FACE88"})
        services.update_member(
            self.conn,
            self.member["id"],
            {"face_external_id": "face88"},
        )
        event = self.events()[0]
        self.assertEqual(event["member_id"], self.member["id"])
        self.assertEqual(event["result"], "enrolled")


class DirectionVariantTest(Audit55Base):
    def test_more_direction_variants_and_alias_key(self):
        for value, expected in (
            ("entry", "in"),
            ("inbound", "in"),
            ("đi vào", "in"),
            ("di vao", "in"),
            ("outbound", "out"),
            ("đi ra", "out"),
            ("di ra", "out"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}), expected
                )
        self.assertEqual(services._direction_kind({"checkType": "out"}), "out")
        self.assertEqual(
            services._direction_kind({"data": {"attenType": "in"}}), "in"
        )
        # Nói rõ lượt ra bằng biến thể mới mà chưa vào: rejected, không
        # toggle thành check-in.
        result = services.face_scan(
            self.conn,
            {"external_member_id": self.member["code"], "direction": "outbound"},
        )
        self.assertEqual(result["action"], "rejected")
        self.assertEqual(self.open_count(), 0)


if __name__ == "__main__":
    unittest.main()
