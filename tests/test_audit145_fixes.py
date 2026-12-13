"""Vòng rà soát 145 — quét mặt/điểm danh sâu lần tám.

EU1 Khóa payload check-in tay biến thể (memberId/occurredAt) bị bỏ
    qua lặng lẽ: memberId báo không tìm thấy hội viên, occurredAt
    ghi giờ hiện tại thay giờ đã gửi như gói/thu tiền vòng 141/143.
EU2 Khóa payload gắn mã mặt biến thể (externalMemberId/faceCode)
    bị bỏ qua báo thiếu mã; mã chính khoảng trắng che mã dự phòng.
EU3 Lọc lịch sử ra vào theo ngày dạng Việt/tên tháng/kèm giờ thật
    bị từ chối như lọc chi phí vòng 144.
EU4 Nguồn điểm danh dấu phân cách (face-scan/manual_entry) bị từ
    chối khi nhập, dữ liệu cũ cùng dạng hiện/count thành thủ công.
EU5 Ghi chú điểm danh cắt trần 1000 trước khi gộp khoảng trắng
    thừa nên mất chữ thật phía sau dù gộp lại dưới trần.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit145.db"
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
            "full_name": f"Member145 {self.seq}",
            "phone": f"09000145{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member

    def raw_checkin(self, member_id, source):
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, note)"
            " VALUES (?, ?, 'accepted', '')", (member_id, source))
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        return int(cur.lastrowid)


class CheckinPayloadKeyTest(_Base):
    def test_member_id_and_occurred_at_camel_keys(self):
        member = self.member_with_plan()
        past = TODAY - timedelta(days=1)
        result = services.check_in(self.conn, {
            "memberId": member["id"],
            "occurredAt": f"{past.isoformat()} 08:00:00",
            "source": "manual"})
        self.assertEqual(result["member_id"], member["id"])
        self.assertTrue(result["checkin_at"].startswith(past.isoformat()))

    def test_canonical_key_wins_over_alias(self):
        member = self.member_with_plan()
        other = self.member_with_plan()
        result = services.check_in(self.conn, {
            "member_id": member["id"], "memberId": other["id"]})
        self.assertEqual(result["member_id"], member["id"])

    def test_empty_source_is_manual_default(self):
        member = self.member_with_plan()
        result = services.check_in(self.conn, {
            "member_id": member["id"], "source": "  "})
        self.assertEqual(result["source"], "manual")


class FaceCodePayloadKeyTest(_Base):
    def test_external_member_id_camel_key(self):
        member = self.member_with_plan()
        result = services.set_member_face_code(
            self.conn, member["id"], {"externalMemberId": "FACE145A"})
        self.assertEqual(result["face_external_id"], "FACE145A")

    def test_face_code_alias_key(self):
        member = self.member_with_plan()
        result = services.set_member_face_code(
            self.conn, member["id"], {"faceCode": "FACE145B"})
        self.assertEqual(result["face_external_id"], "FACE145B")

    def test_whitespace_primary_falls_back(self):
        member = self.member_with_plan()
        result = services.set_member_face_code(self.conn, member["id"], {
            "external_member_id": "   ",
            "face_external_id": "FACE145C"})
        self.assertEqual(result["face_external_id"], "FACE145C")


class CheckinDayFilterTest(_Base):
    def test_vietnamese_and_month_name_day_filter(self):
        member = self.member_with_plan()
        services.check_in(self.conn, {"member_id": member["id"]})
        vn = f"{TODAY.day:02d}/{TODAY.month:02d}/{TODAY.year}"
        self.assertEqual(len(services.list_checkins(self.conn, "", vn)), 1)
        month_name = TODAY.strftime("%d %b %Y")
        self.assertEqual(
            len(services.list_checkins(self.conn, "", month_name)), 1)
        with_time = f"{TODAY.isoformat()} 08:00:00"
        self.assertEqual(
            len(services.list_checkins(self.conn, "", with_time)), 1)

    def test_garbage_time_tail_still_rejected(self):
        with self.assertRaises(GymError):
            services.list_checkins(
                self.conn, "", f"{TODAY.isoformat()} 25:99:99")


class CheckinSourceVariantTest(_Base):
    def test_separator_source_input(self):
        member = self.member_with_plan()
        result = services.check_in(self.conn, {
            "member_id": member["id"], "source": "face-scan"})
        self.assertEqual(result["source"], "face")
        member2 = self.member_with_plan()
        result2 = services.check_in(self.conn, {
            "member_id": member2["id"], "source": "manual_entry"})
        self.assertEqual(result2["source"], "manual")

    def test_unknown_source_still_rejected(self):
        member = self.member_with_plan()
        with self.assertRaises(GymError):
            services.check_in(self.conn, {
                "member_id": member["id"], "source": "camera"})

    def test_legacy_separator_source_runtime_and_migration(self):
        member = self.member_with_plan()
        checkin_id = self.raw_checkin(member["id"], "face_scan")
        self.assertEqual(
            services.get_checkin(self.conn, checkin_id)["source"], "face")
        self.conn.close()
        self.conn = init_db(self.db_path)
        raw = self.conn.execute(
            "SELECT source FROM checkins WHERE id = ?",
            (checkin_id,)).fetchone()[0]
        self.assertEqual(raw, "face")


class CheckinNoteLengthTest(_Base):
    def test_long_note_still_truncated_at_cap(self):
        member = self.member_with_plan()
        result = services.check_in(self.conn, {
            "member_id": member["id"], "note": "x" * 5000})
        self.assertEqual(len(result["note"]), 1000)

    def test_whitespace_heavy_note_under_cap_kept(self):
        member = self.member_with_plan()
        note = " ".join(["từ"] * 200)  # gộp khoảng trắng thừa vẫn < 1000
        padded = note.replace(" ", " " * 10)
        result = services.check_in(self.conn, {
            "member_id": member["id"], "note": padded})
        self.assertEqual(result["note"], note)


if __name__ == "__main__":
    unittest.main()
