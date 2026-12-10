"""Vòng 85 — quét mặt/điểm danh sâu lần bốn.

CM1 Trường rác dạng chuỗi ở tầng ngoài che trường hợp lệ lồng trong data;
    khóa camelCase/wrapper lạ không nhận diện.
CM2 Mã toàn giác không khớp mã hội viên/mã mặt; SĐT 0084 không nhận diện.
CM3 Mã sự kiện dài bị cắt cụt va nhau; mã nhận diện >128 ký tự khớp
    nhầm người có mã là tiền tố.
CM4 member_id mâu thuẫn mã nhận diện vẫn điểm danh cho người theo
    member_id; check-out được lượt rejected đời cũ.
"""

from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError

JPG = "data:image/jpeg;base64," + base64.b64encode(
    b"\xff\xd8\xff" + b"x" * 200).decode()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit85.db")
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000,
                        "session_limit": 10})
        self.member = services.create_member(
            self.conn, {"full_name": "An85", "phone": "0901000085"})
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": self.plan["id"],
            "start_date": (date.today() - timedelta(days=3)).isoformat(),
        })

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def second_member(self) -> dict:
        member = services.create_member(
            self.conn, {"full_name": "Binh85", "phone": "0901000086"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (date.today() - timedelta(days=3)).isoformat(),
        })
        return member


class GarbageShadowTest(_Base):
    def test_blank_code_does_not_shadow_nested(self):
        result = services.face_scan(self.conn, {
            "code": "   ", "data": {"code": self.member["code"]}})
        self.assertEqual(result["action"], "checkin")

    def test_garbage_direction_does_not_shadow_nested_out(self):
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "direction": "???", "data": {"direction": "out"}})
        self.assertEqual(result["action"], "rejected")

    def test_garbage_occurred_does_not_shadow_nested(self):
        old = datetime.now() - timedelta(days=1)
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "occurred_at": "garbage",
            "data": {"occurred_at": old.strftime("%Y-%m-%d %H:%M:%S")}})
        self.assertEqual(result["action"], "checkin")
        self.assertTrue(
            result["checkin"]["checkin_at"].startswith(old.strftime("%Y-%m-%d")))

    def test_garbage_image_does_not_shadow_nested(self):
        services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "image": "javascript:alert(1)", "data": {"image": JPG}})
        avatar = self.conn.execute(
            "SELECT avatar_path FROM members WHERE id = ?",
            (self.member["id"],)).fetchone()[0]
        self.assertTrue(avatar.startswith("/faces/"))

    def test_camel_code_keys_and_wrapper(self):
        for payload in (
            {"memberCode": self.member["code"]},
            {"employeeCode": self.member["code"]},
            {"event": {"external_member_id": self.member["code"]}},
            {"attendance": {"external_member_id": self.member["code"]}},
        ):
            with self.subTest(payload=payload):
                self.conn.execute("DELETE FROM checkins")
                self.conn.execute("DELETE FROM face_events")
                self.conn.commit()
                self.assertEqual(
                    services.face_scan(self.conn, payload)["action"], "checkin")

    def test_event_type_direction_key(self):
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"], "eventType": "out"})
        self.assertEqual(result["action"], "rejected")


class FullwidthTest(_Base):
    def test_fullwidth_member_code(self):
        result = services.face_scan(
            self.conn, {"external_member_id": "ＨＶ0001"})
        self.assertEqual(result["action"], "checkin")

    def test_fullwidth_face_code_both_ways(self):
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "ＦＡＣＥ８５"})
        result = services.face_scan(
            self.conn, {"external_member_id": "FACE85"})
        self.assertEqual(result["action"], "checkin")

    def test_attach_fullwidth_to_ascii_unknown(self):
        services.face_scan(self.conn, {"external_member_id": "FACE85Y"})
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "ＦＡＣＥ８５Ｙ"})
        row = self.conn.execute(
            "SELECT member_id, result FROM face_events").fetchone()
        self.assertEqual(tuple(row), (self.member["id"], "enrolled"))

    def test_phone_0084(self):
        result = services.face_scan(
            self.conn, {"external_member_id": "0084901000085"})
        self.assertEqual(result["action"], "checkin")


class LongCodeTest(_Base):
    def test_long_event_ids_differing_tail_not_duplicate(self):
        first = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "E" * 200})
        self.conn.execute(
            "UPDATE checkins SET checkin_at = datetime('now', '-2 minutes')")
        self.conn.commit()
        second = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "E" * 200 + "X"})
        self.assertEqual(first["action"], "checkin")
        self.assertEqual(second["action"], "checkout")

    def test_scoped_long_event_retry_is_duplicate(self):
        other = self.second_member()
        services.set_member_face_code(
            self.conn, other["id"], {"external_member_id": "FACE85LONGIDENTIFIER"})
        event_id = "E" * 120
        services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": event_id})
        first = services.face_scan(self.conn, {
            "external_member_id": "FACE85LONGIDENTIFIER",
            "external_event_id": event_id})
        retry = services.face_scan(self.conn, {
            "external_member_id": "FACE85LONGIDENTIFIER",
            "external_event_id": event_id})
        self.assertEqual(first["action"], "checkin")
        self.assertEqual(retry["action"], "duplicate")

    def test_identifier_longer_than_registered_prefix_rejected(self):
        code = "F" * 128
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": code})
        result = services.face_scan(
            self.conn, {"external_member_id": code + "X"})
        self.assertEqual(result["action"], "rejected")


class MismatchTest(_Base):
    def test_member_id_conflicting_with_code_rejected(self):
        other = self.second_member()
        result = services.face_scan(self.conn, {
            "member_id": other["id"],
            "external_member_id": self.member["code"]})
        self.assertEqual(result["action"], "rejected")
        count = self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]
        self.assertEqual(count, 0)

    def test_member_id_with_own_code_still_checkin(self):
        result = services.face_scan(self.conn, {
            "member_id": self.member["id"],
            "external_member_id": self.member["code"]})
        self.assertEqual(result["action"], "checkin")

    def test_checkout_rejected_legacy_row_blocked(self):
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, note)"
            " VALUES (?, 'manual', 'rejected', 'x')", (self.member["id"],))
        self.conn.commit()
        with self.assertRaises(GymError):
            services.check_out(self.conn, int(cur.lastrowid))


if __name__ == "__main__":
    unittest.main()
