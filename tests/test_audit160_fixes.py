"""Vòng rà soát 160 — quét mặt/điểm danh sâu lần chín.

HG1 Khóa mã nhận diện đường quét trực tiếp thiếu so với đường DAHAHI
    (vòng 146): employee_no/member_number/person_number/staff_number/
    card_code/badge_code/external_code/enroll_id/pin_code gửi thẳng
    /api/face-events bị rejected "Không nhận diện được hội viên"
    dù cùng mã đó qua đồng bộ DAHAHI nhận đúng người.
HG2 Mã sự kiện đường quét trực tiếp thiếu so với đường DAHAHI
    (vòng 131/146): punch_id/scan_id/access_id/face_event_id/
    attendance_record_id/log_no/scan_no/event_no không được chống
    trùng — máy gửi lại cùng lượt (giờ xảy ra mới) sau 30 giây thì
    toggle thành check-out oan thay vì duplicate.
HG3 Mã sự kiện placeholder ở đường quét trực tiếp không bị bỏ qua
    như đường DAHAHI (vòng 146): máy gửi attenId/event_id = 0 cho
    mọi lượt thì lượt quét thật thứ hai của cùng hội viên bị nuốt
    thành duplicate, không check-out được.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit160.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_plan(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member160 {self.seq}",
            "phone": f"09000160{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member

    def now_text(self, delta_seconds=0):
        moment = services._now_local() + timedelta(seconds=delta_seconds)
        return moment.strftime("%Y-%m-%d %H:%M:%S")


class DirectIdentifierKeyTest(_Base):
    """HG1: mã nhận diện ở khóa DAHAHI phải nhận đúng người khi quét trực tiếp."""

    def test_employee_no_direct_scan(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "employee_no": member["code"],
            "occurred_at": self.now_text()})
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["action"], "checkin")

    def test_member_number_direct_scan(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "member_number": member["code"],
            "occurred_at": self.now_text()})
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["action"], "checkin")

    def test_card_code_and_pin_code_direct_scan(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "card_code": member["code"],
            "occurred_at": self.now_text(-70)})
        self.assertTrue(result["accepted"], result)
        result2 = services.face_scan(self.conn, {
            "pin_code": member["code"],
            "occurred_at": self.now_text(-10)})
        # Đã vào phòng 60 giây trước: quét lại không kèm direction
        # thì toggle ra (đúng hành vi), không phải rejected lạ.
        self.assertTrue(result2["accepted"], result2)
        self.assertEqual(result2["action"], "checkout")

    def test_person_number_staff_number_badge_external_enroll_direct_scan(self):
        for key in ("person_number", "staff_number", "badge_code",
                    "external_code", "enroll_id"):
            member = self.member_with_plan()
            result = services.face_scan(self.conn, {
                key: member["code"],
                "occurred_at": self.now_text()})
            self.assertTrue(result["accepted"], result)
            self.assertEqual(result["action"], "checkin")

    def test_dahahi_identifier_keys_match_direct_keys(self):
        # Khóa DAHAHI đã nhận (vòng 146) mà quét trực tiếp không nhận
        # là lệch hai đường cùng một máy quét.
        member = self.member_with_plan()
        code = member["code"]
        for key in ("employee_no", "member_number", "person_number",
                    "staff_number", "card_code", "badge_code",
                    "external_code", "enroll_id", "pin_code"):
            got = services._extract_face_identifier({key: code})
            self.assertEqual(got, code, key)
            got_dahahi = services._dahahi_identifier({key: code})
            self.assertEqual(got_dahahi, code, key)


class DirectEventIdRetryTest(_Base):
    """HG2: gửi lại cùng lượt quét (mã sự kiện DAHAHI) phải duplicate."""

    def test_retry_same_punch_id_new_time_is_duplicate(self):
        member = self.member_with_plan()
        payload = {
            "external_member_id": member["code"],
            "punch_id": "PUNCH-160-1",
            "occurred_at": self.now_text(-40)}
        first = services.face_scan(self.conn, payload)
        self.assertEqual(first["action"], "checkin", first)
        retry = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "punch_id": "PUNCH-160-1",
            "occurred_at": self.now_text()})
        self.assertTrue(retry["accepted"], retry)
        self.assertEqual(retry["action"], "duplicate", retry)

    def test_retry_same_scan_id_new_time_is_duplicate(self):
        member = self.member_with_plan()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "scan_id": "SCAN-160-2",
            "occurred_at": self.now_text(-40)})
        self.assertEqual(first["action"], "checkin", first)
        retry = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "scan_id": "SCAN-160-2",
            "occurred_at": self.now_text()})
        self.assertEqual(retry["action"], "duplicate", retry)

    def test_retry_same_log_no_new_time_is_duplicate(self):
        member = self.member_with_plan()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "log_no": "LOG-160-3",
            "occurred_at": self.now_text(-40)})
        self.assertEqual(first["action"], "checkin", first)
        retry = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "log_no": "LOG-160-3",
            "occurred_at": self.now_text()})
        self.assertEqual(retry["action"], "duplicate", retry)

    def test_real_second_scan_different_event_id_still_checkouts(self):
        # Guard: mã sự kiện khác nhau vẫn là lượt thật mới (toggle ra).
        member = self.member_with_plan()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "punch_id": "PUNCH-160-4A",
            "occurred_at": self.now_text(-40)})
        self.assertEqual(first["action"], "checkin", first)
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "punch_id": "PUNCH-160-4B",
            "occurred_at": self.now_text()})
        self.assertEqual(second["action"], "checkout", second)

    def test_event_id_keys_recognized(self):
        for key in ("punch_id", "scan_id", "access_id",
                    "face_event_id", "attendance_record_id",
                    "log_no", "record_no", "scan_no", "event_no",
                    "attendance_no", "sequence_no"):
            got = services._face_external_event_id(
                {key: "EVT-160-X"})
            self.assertEqual(got, "EVT-160-X", key)

    def test_placeholder_event_id_zero_not_used_for_dedup(self):
        member = self.member_with_plan()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "event_id": "0",
            "occurred_at": self.now_text(-40)})
        self.assertEqual(first["action"], "checkin", first)
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "event_id": "0",
            "occurred_at": self.now_text()})
        self.assertEqual(second["action"], "checkout", second)
        self.assertEqual(
            services._face_external_event_id({"event_id": "0"}), "")
        self.assertEqual(
            services._face_external_event_id({"event_id": "-1"}), "")


if __name__ == "__main__":
    unittest.main()
