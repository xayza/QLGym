"""Vòng rà soát 125 — hội viên/hồ sơ sâu lần bảy.

Version hội viên biến thể bị SQL version+1 reset về 1, xóa hội viên
lọt lịch PT/lớp giờ biến thể, tập thử cấp cho người đã bắt đầu gói
ngày biến thể (đốt lượt, trạng thái vẫn expired), hồ sơ/danh sách
lệch face_seen/face_code/giờ tạo với mã/giờ biến thể.
"""
from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

PNG_URI = "data:image/png;base64," + base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"x" * 100).decode()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit125.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member125 {self.seq}",
            "phone": f"090000125{self.seq}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def set_version_variant(self, member_id):
        self.conn.execute(
            "UPDATE members SET version = '３' WHERE id = ?", (member_id,))
        self.conn.commit()
        self.assertEqual(
            services.get_member(self.conn, member_id)["version"], 3)


class MemberVersionVariantTest(_Base):
    def test_update_trial_facecode_delete_restore_keep_version(self):
        updated = self.member()
        self.set_version_variant(updated["id"])
        result = services.update_member(
            self.conn, updated["id"],
            {"full_name": "Member125 Updated", "expected_version": 3})
        self.assertEqual(result["version"], 4)

        trial = self.member()
        self.set_version_variant(trial["id"])
        self.assertEqual(
            services.start_trial(self.conn, trial["id"], 3)["version"], 4)

        faced = self.member()
        self.set_version_variant(faced["id"])
        self.assertEqual(
            services.set_member_face_code(
                self.conn, faced["id"],
                {"external_member_id": "FACE125"})["version"], 4)

        deleted = self.member()
        self.set_version_variant(deleted["id"])
        services.delete_member(self.conn, deleted["id"])
        row = self.conn.execute(
            "SELECT version FROM members WHERE id = ?",
            (deleted["id"],)).fetchone()
        self.assertEqual(row["version"], 4)
        restored = services.restore_member(self.conn, deleted["id"])
        self.assertEqual(restored["version"], 5)

    def test_scan_avatar_update_keeps_version(self):
        member = self.member()
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 14})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.set_version_variant(member["id"])
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "image": PNG_URI,
        })
        self.assertTrue(result["accepted"], result)
        after = services.get_member(self.conn, member["id"])
        self.assertTrue(after["avatar_path"])
        self.assertEqual(after["version"], 4)


class DeleteMemberScheduleVariantTest(_Base):
    def test_future_pt_and_class_variant_block_delete(self):
        future = date.today() + timedelta(days=2)
        pt_member = self.member()
        trainer_id = self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES ('PT125')").lastrowid
        self.conn.execute(
            "INSERT INTO pt_sessions(member_id, trainer_id, scheduled_at,"
            " status) VALUES (?, ?, ?, 'scheduled')",
            (pt_member["id"], trainer_id,
             future.strftime("%d-%m-%Y 10:00:00")))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, pt_member["id"])

        class_member = self.member()
        session_id = self.conn.execute(
            "INSERT INTO class_sessions(title, starts_at, capacity)"
            " VALUES ('Yoga125', ?, 10)",
            (future.strftime("２０２６-%m-%d 10:00:00")
             if future.year == 2026 else
             future.strftime("%d-%m-%Y 10:00:00"),)).lastrowid
        self.conn.execute(
            "INSERT INTO class_bookings(session_id, member_id, status)"
            " VALUES (?, ?, 'booked')",
            (session_id, class_member["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, class_member["id"])


class TrialStartedVariantTest(_Base):
    def test_started_package_variant_date_blocks_trial(self):
        member = self.member()
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 13})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        yesterday = date.today() - timedelta(days=1)
        self.conn.execute(
            "UPDATE subscriptions SET status = 'cancelled',"
            " start_date = ?, end_date = ? WHERE id = ?",
            (yesterday.strftime("%d-%m-%Y"),
             date.today().strftime("%d-%m-%Y"), sub["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 7)
        self.assertIsNone(
            services.get_member(self.conn, member["id"])["trial_until"])


class MemberProfileVariantTest(_Base):
    def test_face_seen_face_code_and_times_canonical(self):
        member = self.member(face_external_id="FACE125")
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, occurred_at) VALUES (?, ?, 'checkin',"
            " CURRENT_TIMESTAMP)",
            (member["id"], "ＦＡＣＥ１２５"))
        wall = datetime(2026, 12, 9, 10, 0, 0)
        self.conn.execute(
            "UPDATE members SET created_at = ?, updated_at = ?"
            " WHERE id = ?",
            (wall.strftime("%d-%m-%Y %H:%M:%S"),
             "２０２６-１２-０９ １１:００:００", member["id"]))
        self.conn.commit()
        detail = services.get_member(self.conn, member["id"])
        listed = services.list_members(self.conn)[0]
        self.assertTrue(detail["face_seen"])
        self.assertEqual(detail["face_seen"], listed["face_seen"])
        expected_created = wall.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.assertEqual(detail["created_at"], expected_created)
        self.assertEqual(detail["updated_at"], "2026-12-09 11:00:00")

        other = self.member()
        self.conn.execute(
            "UPDATE members SET code = ' ＨＶ９９９９ ' WHERE id = ?",
            (other["id"],))
        self.conn.execute(
            "DELETE FROM member_face_enrollments WHERE member_id = ?",
            (other["id"],))
        self.conn.commit()
        got = services.get_member(self.conn, other["id"])
        self.assertEqual(got["code"], "HV9999")
        self.assertEqual(got["face_code"], "HV9999")
        listed_other = [
            item for item in services.list_members(self.conn)
            if item["id"] == other["id"]][0]
        self.assertEqual(listed_other["face_code"], "HV9999")

    def test_measurement_created_at_canonical(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO member_measurements(member_id, measured_on,"
            " weight_kg, height_cm, note, created_at)"
            " VALUES (?, ?, 70, 170, 'x', ?)",
            (member["id"], date.today().isoformat(),
             "09-12-2026 10:00:00"))
        self.conn.commit()
        item = services.list_measurements(self.conn, member["id"])[0]
        wall = datetime(2026, 12, 9, 10, 0, 0)
        self.assertEqual(
            item["created_at"],
            wall.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))


if __name__ == "__main__":
    unittest.main()
