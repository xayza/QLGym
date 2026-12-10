"""Vòng rà soát 115 — quét mặt/điểm danh sâu lần sáu.

Biến thể chèn lúc app đang chạy (bản app kia/dữ liệu nhập ngoài,
chưa qua chuẩn hóa khi mở DB vòng 100): mã liên kết BLOB/toàn giác,
result/source/status toàn giác, checkout_at 'false', giờ
dd-mm-yyyy/AM-PM/epoch. Lượt mở không nhận diện thì quét mở lượt
mới trừ buổi lần hai, mặt lạ không lên danh sách chờ gắn, retry
không chống trùng.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError


def _fullwidth(text: str) -> str:
    return "".join(
        chr(0xFF01 + ord(ch) - 33) if 33 <= ord(ch) <= 126 else ch
        for ch in text)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit115.db")
        self.seq = 0
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000,
            "session_limit": 10})
        self.member = self.new_member()
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": self.plan["id"],
            "start_date": (date.today() - timedelta(days=3)).isoformat()})
        self.sub_id = self.conn.execute(
            "SELECT id FROM subscriptions LIMIT 1").fetchone()[0]
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def new_member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member115 {self.seq}",
            "phone": f"09000115{self.seq:02d}",
        })

    def insert_checkin(self, member_id, checkin_at, **over):
        values = {
            "subscription_id": self.sub_id,
            "checkout_at": None,
            "source": "face",
            "result": "accepted",
            "note": "",
        }
        values.update(over)
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, source, result, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (member_id, values["subscription_id"], checkin_at,
             values["checkout_at"], values["source"], values["result"],
             values["note"]))
        self.conn.commit()
        return int(cur.lastrowid)


class RuntimeVariantOpenCheckinTest(_Base):
    def test_variant_open_row_blocks_manual_and_face_toggles_out(self):
        local = datetime.now() - timedelta(minutes=2)
        checkin_id = self.insert_checkin(
            _fullwidth(str(self.member["id"])),
            local.strftime("%d-%m-%Y %I:%M:%S %p"),
            subscription_id=str(self.sub_id).encode(),
            checkout_at="false",
            source=_fullwidth("face"),
            result=" " + _fullwidth("accepted") + " ",
            note="ok\u202e x")

        rows = services.list_checkins(
            self.conn, day=date.today().isoformat())
        self.assertEqual([r["id"] for r in rows], [checkin_id])
        row = rows[0]
        self.assertEqual(row["member_id"], self.member["id"])
        self.assertEqual(row["member_name"], self.member["full_name"])
        self.assertEqual(row["source"], "face")
        self.assertEqual(row["result"], "accepted")
        self.assertIsNone(row["checkout_at"])
        self.assertTrue(row["checkin_at"].startswith(
            date.today().isoformat()))
        self.assertNotIn("\u202e", row["note"])
        json.dumps(rows)

        member = services.get_member(self.conn, self.member["id"])
        self.assertEqual(member["visits_total"], 1)
        self.assertEqual(member["workout_days_total"], 1)
        self.assertTrue(str(member["last_checkin_at"]).startswith(
            date.today().isoformat()))
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], 1)
        self.assertEqual(dash["checkins_today"], 1)
        self.assertEqual(
            [c["id"] for c in dash["inside_list"]], [checkin_id])

        with self.assertRaises(GymError):
            services.check_in(
                self.conn, {"member_id": self.member["id"]})
        result = services.face_scan(
            self.conn, {"external_member_id": self.member["code"]})
        self.assertEqual(result["action"], "checkout")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (self.sub_id,)).fetchone()[0], 0)

    def test_stale_variant_closes_and_rejected_variant_no_checkout(self):
        yesterday = datetime.now() - timedelta(days=1)
        stale_id = self.insert_checkin(
            str(self.member["id"]).encode(),
            str(int(yesterday.timestamp())),
            checkout_at="０",
            result=_fullwidth("accepted"))
        rejected_id = self.insert_checkin(
            self.member["id"],
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            result=_fullwidth("rejected"))
        with self.assertRaises(GymError):
            services.check_out(self.conn, rejected_id)

        result = services.check_in(
            self.conn, {"member_id": self.member["id"]})
        self.assertEqual(result["member_id"], self.member["id"])
        stale = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (stale_id,)).fetchone()[0]
        self.assertEqual(
            services._local_date_of(str(stale)),
            (date.today() - timedelta(days=1)).isoformat())
        self.assertIn("23:59:59", services._to_local_text(str(stale)))

    def test_close_all_closes_variant_open_row(self):
        other = self.new_member()
        services.create_subscription(self.conn, {
            "member_id": other["id"], "plan_id": self.plan["id"],
            "start_date": date.today().isoformat()})
        checkin_id = self.insert_checkin(
            _fullwidth(str(other["id"])),
            (datetime.now() - timedelta(minutes=5)).strftime(
                "%d/%m/%Y %H:%M:%S"),
            checkout_at="false",
            result=_fullwidth("accepted"))
        closed = services.close_all_open_checkins(self.conn)
        self.assertGreaterEqual(closed["closed"], 1)
        row = self.conn.execute(
            "SELECT checkout_at, note FROM checkins WHERE id = ?",
            (checkin_id,)).fetchone()
        self.assertTrue(row[0] and row[0] != "false")
        self.assertIn("Tự đóng lúc đóng cửa", row[1])


class RuntimeVariantFaceEventTest(_Base):
    def test_retry_and_rejected_grouping_variant_rows(self):
        local = datetime.now() - timedelta(minutes=1)
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " external_event_id, result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, ?, '', ?, '{}')",
            (_fullwidth(str(self.member["id"])),
             _fullwidth(self.member["code"]),
             _fullwidth("EV115"), _fullwidth("checkin"),
             local.strftime("%d-%m-%Y %H:%M:%S")))
        self.conn.commit()
        retry = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "EV115"})
        self.assertEqual(retry["action"], "duplicate")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)

        # Rejected giống hệt vừa ghi dạng biến thể: quét thất bại lại
        # không sinh thêm dòng rejected/toast trùng.
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, ?, ?, '{}')",
            (_fullwidth(str(self.member["id"])), self.member["code"],
             _fullwidth("rejected"), "Máy quét báo nhận diện thất bại",
             datetime.now().strftime("%d-%m-%Y %H:%M:%S")))
        self.conn.commit()
        before = self.conn.execute(
            "SELECT COUNT(*) FROM face_events"
            " WHERE reason = 'Máy quét báo nhận diện thất bại'"
        ).fetchone()[0]
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "status": "failed"})
        self.assertEqual(result["action"], "rejected")
        after = self.conn.execute(
            "SELECT COUNT(*) FROM face_events"
            " WHERE reason = 'Máy quét báo nhận diện thất bại'"
        ).fetchone()[0]
        self.assertEqual(after, before)

    def test_unknown_variant_listed_and_bell_counts_once(self):
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, 'unknown', ?, '{}')",
            (_fullwidth("999"), _fullwidth("FACE115"),
             _fullwidth("rejected"),
             datetime.now().strftime("%d-%m-%Y %H:%M:%S")))
        # Lượt của hội viên thật dạng biến thể không phải mặt lạ.
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, 'unknown', ?, '{}')",
            (_fullwidth(str(self.member["id"])), "FACE-REAL",
             _fullwidth("rejected"),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        self.conn.commit()

        events = services.list_face_events(self.conn)
        by_code = {e["external_member_id"]: e for e in events}
        self.assertIn("FACE115", by_code)
        self.assertEqual(by_code["FACE115"]["result"], "rejected")
        self.assertFalse(by_code["FACE115"]["member_exists"])
        self.assertTrue(by_code["FACE-REAL"]["member_exists"])
        self.assertEqual(
            by_code["FACE-REAL"]["member_id"], self.member["id"])
        json.dumps(events)
        face_items = [
            item for item in services.get_notifications(self.conn)
            if item["kind"] == "face"]
        self.assertEqual(len(face_items), 1)
        self.assertIn("1 mặt mới", face_items[0]["title"])


class RuntimeVariantEnrollmentTest(_Base):
    def test_enrollment_variant_get_in_use_upsert_disable_attach(self):
        services.set_member_face_code(
            self.conn, self.member["id"],
            {"external_member_id": "FACE115A"})
        self.conn.execute(
            "UPDATE member_face_enrollments SET member_id = ?,"
            " external_member_id = ?, status = ?",
            (_fullwidth(str(self.member["id"])),
             _fullwidth("FACE115A"), _fullwidth("enrolled")))
        self.conn.commit()

        self.assertEqual(
            services.get_face_external_id(self.conn, self.member["id"]),
            "FACE115A")
        self.assertEqual(
            services.get_member(
                self.conn, self.member["id"])["face_external_id"],
            "FACE115A")
        other = self.new_member()
        with self.assertRaises(GymError):
            services.set_member_face_code(
                self.conn, other["id"],
                {"external_member_id": "FACE115A"})

        # Đổi mã cập nhật đúng dòng biến thể, không thêm dòng thứ hai;
        # xóa mã tắt đúng dòng đó.
        services.upsert_face_enrollment(
            self.conn, self.member["id"], "FACE115B")
        rows = [
            row for row in self.conn.execute(
                "SELECT member_id, external_member_id, status"
                " FROM member_face_enrollments").fetchall()
            if services._safe_id_or_none(row[0]) == self.member["id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(tuple(rows[0][1:]), ("FACE115B", "enrolled"))
        services.upsert_face_enrollment(
            self.conn, self.member["id"], "")
        self.assertEqual(
            services.get_face_external_id(self.conn, self.member["id"]),
            "")

        # Gắn mã cho lượt lạ biến thể: event về đúng hội viên, hết
        # rejected/chuông mặt lạ.
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, 'unknown', ?, '{}')",
            (_fullwidth("999"), _fullwidth("FACE115C"),
             _fullwidth("rejected"),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        self.conn.commit()
        services.set_member_face_code(
            self.conn, self.member["id"],
            {"external_member_id": "FACE115C"})
        row = self.conn.execute(
            "SELECT member_id, result, reason FROM face_events"
            " WHERE external_member_id LIKE '%FACE115C%'"
            " OR external_member_id LIKE '%ＦＡＣＥ１１５Ｃ%'"
        ).fetchone()
        self.assertEqual(row[0], self.member["id"])
        self.assertEqual(row[1], "enrolled")
        self.assertEqual(row[2], "")


class RuntimeVariantMemberDetailTest(_Base):
    def test_detail_attendance_streak_open_variant_rows(self):
        today_local = datetime.now() - timedelta(minutes=3)
        yesterday_local = today_local - timedelta(days=1)
        self.insert_checkin(
            _fullwidth(str(self.member["id"])),
            yesterday_local.strftime("%d-%m-%Y %H:%M:%S"),
            checkout_at=(yesterday_local + timedelta(hours=1)).strftime(
                "%d-%m-%Y %H:%M:%S"),
            result=_fullwidth("accepted"))
        open_id = self.insert_checkin(
            str(self.member["id"]).encode(),
            today_local.strftime("%d-%m-%Y %I:%M:%S %p"),
            checkout_at="false",
            source=_fullwidth("face"),
            result=_fullwidth("accepted"))
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, occurred_at, raw_payload) VALUES (?, ?, ?, ?, '{}')",
            (_fullwidth(str(self.member["id"])), self.member["code"],
             _fullwidth("checkin"),
             today_local.strftime("%d-%m-%Y %H:%M:%S")))
        self.conn.commit()

        detail = services.member_detail(self.conn, self.member["id"])
        self.assertEqual(len(detail["checkins"]), 2)
        self.assertEqual(detail["checkins"][0]["id"], open_id)
        self.assertEqual(detail["checkins"][0]["source"], "face")
        self.assertIsNone(detail["checkins"][0]["checkout_at"])
        self.assertEqual(detail["open_checkin"]["id"], open_id)
        self.assertEqual(detail["attendance"]["total_visits"], 2)
        self.assertEqual(detail["attendance"]["total_days"], 2)
        self.assertEqual(detail["attendance"]["current_streak_days"], 2)
        self.assertEqual(len(detail["face_events"]), 1)
        self.assertEqual(detail["face_events"][0]["result"], "checkin")
        json.dumps(detail)


if __name__ == "__main__":
    unittest.main()
