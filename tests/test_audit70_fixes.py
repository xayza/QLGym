"""Vòng 70 — quét mặt/điểm danh sâu lần ba.

BY1 Trường rác list/dict/bool ở tầng ngoài che trường hợp lệ lồng trong data.
BY2 Mã nhận diện/mã sự kiện chứa ký tự điều khiển/zero-width lưu nguyên,
    chèn được dòng nhật ký giả khi xóa lượt quét.
BY3 Ảnh hồ sơ /faces/ mất file không bao giờ được thay bằng ảnh quét mới.
BY4 image_url poll trả nguyên URL chứa ngoặc/khoảng trắng và data:image
    khổng lồ từ raw_payload cũ.
BY5 Ghi chú điểm danh tay chứa ký tự điều khiển lưu nguyên.
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError

JPG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"x" * 200).decode()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit70.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000, "session_limit": 10})
        self.member = services.create_member(
            self.conn, {"full_name": "An70", "phone": "0901000070"})
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": self.plan["id"],
            "start_date": (date.today() - timedelta(days=3)).isoformat(),
        })

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def avatar(self) -> str:
        return self.conn.execute(
            "SELECT avatar_path FROM members WHERE id = ?",
            (self.member["id"],)).fetchone()[0]


class GarbageShadowTest(_Base):
    def test_list_code_does_not_shadow_nested_code(self):
        result = services.face_scan(
            self.conn, {"code": [], "data": {"code": self.member["code"]}})
        self.assertEqual(result["action"], "checkin")

    def test_bool_direction_does_not_shadow_nested_out(self):
        services.face_scan(self.conn, {"external_member_id": self.member["code"]})
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "direction": True, "data": {"direction": "out"}})
        self.assertEqual(result["action"], "checkout")

    def test_dict_member_id_does_not_shadow_nested(self):
        result = services.face_scan(self.conn, {
            "member_id": {}, "data": {"member_id": self.member["id"]}})
        self.assertEqual(result["action"], "checkin")


class ControlCharCodeTest(_Base):
    def test_control_identifier_not_stored(self):
        result = services.face_scan(
            self.conn, {"external_member_id": "FACE\nFAKE\x00x"})
        self.assertEqual(result["action"], "rejected")
        stored = self.conn.execute(
            "SELECT external_member_id FROM face_events ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertNotIn("\n", stored)
        self.assertNotIn("\x00", stored)

    def test_zero_width_identifier_not_stored(self):
        services.face_scan(self.conn, {"external_member_id": "​‌"})
        stored = self.conn.execute(
            "SELECT external_member_id FROM face_events ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertEqual(stored, "")

    def test_control_event_id_not_stored(self):
        services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "EV\nFAKE"})
        stored = self.conn.execute(
            "SELECT external_event_id FROM face_events ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertNotIn("\n", stored or "")


class MissingAvatarFileTest(_Base):
    def test_scan_image_replaces_missing_faces_file(self):
        self.conn.execute(
            "UPDATE members SET avatar_path = '/faces/missing70.jpg' WHERE id = ?",
            (self.member["id"],))
        self.conn.commit()
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"], "image": JPG})
        self.assertEqual(result["action"], "checkin")
        self.assertNotEqual(self.avatar(), "/faces/missing70.jpg")
        self.assertTrue(self.avatar().startswith("/faces/"))

    def test_attach_unknown_replaces_missing_faces_file(self):
        services.face_scan(self.conn, {
            "external_member_id": "FACE70X", "image": JPG})
        self.conn.execute(
            "UPDATE members SET avatar_path = '/faces/missing70.jpg' WHERE id = ?",
            (self.member["id"],))
        self.conn.commit()
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "FACE70X"})
        self.assertNotEqual(self.avatar(), "/faces/missing70.jpg")


class PublicEventImageTest(_Base):
    def _insert(self, payload):
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result, raw_payload)"
            " VALUES ('X70', 'rejected', ?)", (json.dumps(payload),))
        self.conn.commit()
        return services.list_face_events(self.conn, 0, 1)[0]["image_url"]

    def test_quote_url_dropped(self):
        self.assertEqual(
            self._insert({"image_url": 'https://example.com/a.jpg" onerror="x'}),
            "")

    def test_huge_data_image_dropped(self):
        self.assertEqual(
            self._insert({"image": "data:image/png;base64," + "A" * 500000}), "")

    def test_clean_url_kept(self):
        self.assertEqual(
            self._insert({"image_url": "https://example.com/a.jpg"}),
            "https://example.com/a.jpg")


class ManualNoteControlTest(_Base):
    def test_checkin_note_control_rejected(self):
        with self.assertRaises(GymError):
            services.check_in(self.conn, {
                "member_id": self.member["id"], "note": "x\x00y"})


if __name__ == "__main__":
    unittest.main()
