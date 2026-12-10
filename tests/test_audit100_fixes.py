"""Vòng rà soát 100 — quét mặt/điểm danh sâu lần năm.

DA1 Mã liên kết đời cũ ở checkins/enrollments/face_events dạng
    BLOB/toàn giác không chuẩn hóa như vòng 96–99: JOIN mất hội viên,
    JSON vỡ bytes, lượt mở không nhận diện nên quét trừ buổi lần hai.
DA2 Payload quét trực tiếp chưa nhất quán DAHAHI: status failed/
    success false vẫn điểm danh; uuid/guid/transaction_id retry
    toggle oan; scan_time/date+time/imageUrl/external_id/memberID
    mã hội viên/similarity bị bỏ.
DA3 Mặt lạ mồ côi (member_id trỏ hội viên không tồn tại): health
    không đếm, optimize không dọn stale và cắt payload/ảnh chờ gắn.
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import database_health, init_db, optimize_database


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit100.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000,
            "session_limit": 10})
        self.plan = plan
        self.member = self.new_member()
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": plan["id"],
            "start_date": (date.today() - timedelta(days=3)).isoformat()})
        self.sub_id = self.conn.execute(
            "SELECT id FROM subscriptions LIMIT 1").fetchone()[0]

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def new_member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member100 {self.seq}",
            "phone": f"09000100{self.seq:02d}",
        })

    def reopen(self):
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)

    def clear_scans(self):
        self.conn.execute("DELETE FROM checkins")
        self.conn.execute("DELETE FROM face_events")
        self.conn.execute("UPDATE members SET avatar_path = ''")
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 0")
        self.conn.commit()


class LegacyFaceRefsTest(_Base):
    def test_blob_refs_join_json_and_open_checkin_toggles_out(self):
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "UPDATE member_face_enrollments SET member_id = ?,"
            " device_id = ? WHERE member_id = ?",
            (str(self.member["id"]).encode(), b"999", self.member["id"]))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " source, device_id, match_score, result, note)"
            " VALUES (?, ?, ?, 'face', ?, ?, 'accepted', ?)",
            (str(self.member["id"]).encode(), "１", now_utc, b"999",
             b"0.9", "ok\u202e x"))
        self.conn.execute(
            "INSERT INTO face_events(device_id, member_id,"
            " external_member_id, external_event_id, match_score, result,"
            " reason, occurred_at, raw_payload)"
            " VALUES (?, ?, 'FACE100', 'ＥＶ１００', ?, 'checkin', ?, ?, '{}')",
            (b"999", str(self.member["id"]).encode(), b"0.8",
             "ok\u202e", now_utc))
        self.conn.commit()
        self.reopen()

        checkins = services.list_checkins(self.conn)
        self.assertEqual(checkins[0]["member_id"], self.member["id"])
        self.assertEqual(checkins[0]["subscription_id"], self.sub_id)
        self.assertEqual(checkins[0]["member_name"],
                         self.member["full_name"])
        self.assertIsNone(checkins[0]["device_id"])
        self.assertEqual(checkins[0]["match_score"], 0.9)
        self.assertNotIn("\u202e", checkins[0]["note"])
        events = services.list_face_events(self.conn)
        self.assertEqual(events[0]["member_id"], self.member["id"])
        self.assertIsNone(events[0]["device_id"])
        self.assertEqual(events[0]["external_event_id"], "EV100")
        self.assertEqual(events[0]["match_score"], 0.8)
        self.assertNotIn("\u202e", events[0]["reason"])
        json.dumps(checkins)
        json.dumps(events)
        json.dumps(services.member_detail(self.conn, self.member["id"]))

        # Lượt mở đời cũ phải được nhận diện: quét là check-out, không
        # mở lượt mới trừ buổi lần hai.
        self.conn.execute(
            "UPDATE checkins SET checkin_at ="
            " datetime(checkin_at, '-60 seconds')")
        self.conn.commit()
        result = services.face_scan(
            self.conn, {"external_member_id": self.member["code"]})
        self.assertEqual(result["action"], "checkout")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 1)
        # Retry đúng mã sự kiện đời cũ dạng ASCII là duplicate.
        retry = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "EV100"})
        self.assertEqual(retry["action"], "duplicate")


class DirectPayloadParityTest(_Base):
    def test_failed_recognition_does_not_check_in_or_out(self):
        for payload in (
                {"status": "failed"},
                {"success": False},
                {"verify_result": "denied"},
                {"data": {"success": "false"}}):
            self.clear_scans()
            result = services.face_scan(self.conn, {
                "external_member_id": self.member["code"], **payload})
            self.assertEqual(result["action"], "rejected", payload)
            self.assertEqual(self.conn.execute(
                "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)

    def test_event_id_aliases_retry_is_duplicate(self):
        for key in ("uuid", "guid", "transaction_id", "attendance_id",
                    "checkin_id"):
            self.clear_scans()
            payload = {"external_member_id": self.member["code"],
                       key: f"EV-{key}"}
            first = services.face_scan(self.conn, payload)
            self.assertEqual(first["action"], "checkin", key)
            self.conn.execute(
                "UPDATE checkins SET checkin_at ="
                " datetime(checkin_at, '-60 seconds')")
            self.conn.commit()
            retry = services.face_scan(self.conn, payload)
            self.assertEqual(retry["action"], "duplicate", key)

    def test_identifier_time_image_score_aliases(self):
        yesterday = date.today() - timedelta(days=1)
        image = ("data:image/jpeg;base64," + base64.b64encode(
            b"\xff\xd8\xff" + b"x" * 200).decode())
        cases = [
            ({"external_id": self.member["code"]}, None),
            ({"memberID": self.member["code"]}, None),
            ({"member_id": "１"}, None),
            ({"external_member_id": self.member["code"],
              "scan_time": f"{yesterday.isoformat()} 10:00:00"},
             yesterday),
            ({"external_member_id": self.member["code"],
              "date": yesterday.isoformat(), "time": "10:00:00"},
             yesterday),
            ({"external_member_id": self.member["code"],
              "imageUrl": image, "similarity": "0,95"}, None),
        ]
        for payload, expected_day in cases:
            self.clear_scans()
            result = services.face_scan(self.conn, payload)
            self.assertEqual(result["action"], "checkin", payload)
            row = self.conn.execute(
                "SELECT checkin_at, match_score FROM checkins"
                " ORDER BY id DESC LIMIT 1").fetchone()
            if expected_day is not None:
                local_day = services._local_date_of(row[0])
                self.assertEqual(local_day, expected_day.isoformat(),
                                 payload)
            if "imageUrl" in payload:
                avatar = self.conn.execute(
                    "SELECT avatar_path FROM members WHERE id = ?",
                    (self.member["id"],)).fetchone()[0]
                self.assertTrue(avatar, "imageUrl phải thành avatar")
                self.assertEqual(row[1], 0.95)


class OrphanUnknownFaceTest(_Base):
    def test_health_counts_and_optimize_keeps_recent_payload(self):
        now_utc = datetime.now(timezone.utc)
        recent = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        stale = (now_utc - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (999999, 'ORPHAN-RECENT', 'rejected', 'unknown', ?,"
            " '{\"image\":\"/faces/orphan.jpg\"}')", (recent,))
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (999998, 'ORPHAN-STALE', 'rejected', 'unknown', ?,"
            " '{}')", (stale,))
        for _ in range(205):
            self.conn.execute(
                "INSERT INTO face_events(external_member_id, result,"
                " occurred_at, raw_payload)"
                " VALUES ('X', 'checkin', ?, '{}')",
                (now_utc.strftime("%Y-%m-%d %H:%M:%S"),))
        self.conn.commit()

        self.assertEqual(database_health(self.conn)["unknown_faces"], 2)
        result = optimize_database(self.conn)
        self.assertEqual(result["deleted_stale_unknown"], 1)
        row = self.conn.execute(
            "SELECT raw_payload FROM face_events"
            " WHERE external_member_id = 'ORPHAN-RECENT'").fetchone()
        self.assertIsNotNone(row)
        self.assertIn("/faces/orphan.jpg", row[0])
        self.assertEqual(database_health(self.conn)["unknown_faces"], 1)


if __name__ == "__main__":
    unittest.main()
