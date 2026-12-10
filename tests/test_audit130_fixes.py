"""Vòng rà soát 130 — quét mặt/điểm danh sâu lần bảy.

Đường nhập DAHAHI còn tra lượt mở/mã sự kiện nguyên văn trong SQL
trong khi quét trực tiếp đã xét giá trị thật từ vòng 115: lượt mở
BLOB/toàn giác/checkout_at 'false' bị bỏ sót nên lượt ra thành
rejected hoặc check-in mới trừ buổi lần hai, retry mã sự kiện biến
thể bị nhập lại, rejected tương lai biến thể không gỡ được. Poll
since_id bị 50 lượt mã vô hình chặn vĩnh viễn, mặt lạ mã đã thuộc
hội viên thật vẫn lên danh sách chờ gắn, mã có khoảng trắng thừa
không gắn/chống trùng được, source điểm danh biến thể bị từ chối.
"""

from __future__ import annotations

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
        self.conn = init_db(Path(self.tmp.name) / "audit130.db")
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
            "full_name": f"Member130 {self.seq}",
            "phone": f"09000130{self.seq:02d}",
        })

    def insert_variant_open(self, minutes_ago=5):
        local = datetime.now() - timedelta(minutes=minutes_ago)
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, source, result, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_fullwidth(str(self.member["id"])),
             str(self.sub_id).encode(),
             local.strftime("%d-%m-%Y %H:%M:%S"), "false",
             _fullwidth("face"), _fullwidth("accepted"), ""))
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_face_event(self, **over):
        values = {
            "member_id": self.member["id"],
            "external_member_id": self.member["code"],
            "external_event_id": "",
            "result": "checkin",
            "reason": "",
            "occurred_at": datetime.now(timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%S"),
        }
        values.update(over)
        cur = self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " external_event_id, result, reason, occurred_at, raw_payload)"
            " VALUES (?, ?, ?, ?, ?, ?, '{}')",
            (values["member_id"], values["external_member_id"],
             values["external_event_id"], values["result"],
             values["reason"], values["occurred_at"]))
        self.conn.commit()
        return int(cur.lastrowid)

    def sessions_used(self):
        return self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (self.sub_id,)).fetchone()[0]


class ImportVariantTest(_Base):
    def test_import_direction_out_closes_variant_open_row(self):
        checkin_id = self.insert_variant_open()
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "OUT130",
            "occurred_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "direction": "out",
        }])
        self.assertEqual(summary["checkout"], 1)
        self.assertEqual(summary["rejected"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 1)
        checkout_at = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (checkin_id,)).fetchone()[0]
        self.assertTrue(checkout_at and checkout_at != "false")
        self.assertEqual(self.sessions_used(), 0)

    def test_import_toggle_closes_variant_open_row_no_double_session(self):
        self.insert_variant_open(minutes_ago=5)
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "TOGGLE130",
            "occurred_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }])
        self.assertEqual(summary["checkout"], 1)
        self.assertEqual(summary["checkin"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 1)
        self.assertEqual(self.sessions_used(), 0)

    def test_import_retry_variant_event_id_skipped(self):
        now = datetime.now() - timedelta(minutes=2)
        self.insert_face_event(
            external_member_id=_fullwidth(self.member["code"]),
            external_event_id=_fullwidth("dahahi:EV130"),
            result=_fullwidth("checkin"),
            occurred_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "EV130",
            "occurred_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }])
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["checkin"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)

    def test_import_retry_spaced_event_id_skipped(self):
        now = datetime.now() - timedelta(minutes=2)
        self.insert_face_event(
            external_member_id=f" {self.member['code']} ",
            external_event_id=" dahahi:EV130S ",
            result=" checkin ",
            occurred_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "EV130S",
            "occurred_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }])
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)

    def test_import_future_rejected_variant_reprocessed(self):
        now = datetime.now() - timedelta(minutes=2)
        self.insert_face_event(
            member_id=None,
            external_event_id="dahahi:EV130F",
            result=_fullwidth("rejected"),
            reason=" Thời gian điểm danh ở tương lai ",
            occurred_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "EV130F",
            "occurred_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }])
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["skipped"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 1)
        self.assertEqual(self.sessions_used(), 1)

    def test_import_legacy_event_id_variant_skipped(self):
        now = datetime.now() - timedelta(minutes=2)
        self.insert_face_event(
            external_member_id=_fullwidth(self.member["code"]),
            external_event_id=_fullwidth("dahahi:DEV1:EV130L"),
            result=_fullwidth("checkin"),
            occurred_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        summary = services.import_dahahi_records(self.conn, [{
            "external_member_id": self.member["code"],
            "attenId": "EV130L",
            "device_code": "DEV2",
            "occurred_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }], device_code="DEV1")
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["checkin"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)


class PollAndUnknownTest(_Base):
    def test_poll_since_id_not_blocked_by_invisible_codes(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        dummy_id = self.insert_face_event(occurred_at=now)
        for i in range(55):
            self.insert_face_event(
                member_id=None, external_member_id="\u200b",
                external_event_id=f"INV130-{i}", result="rejected",
                reason="x", occurred_at=now)
        self.insert_face_event(
            external_event_id="REAL130", occurred_at=now)
        events = services.list_face_events(
            self.conn, since_id=dummy_id, limit=50)
        self.assertEqual(
            [e["external_event_id"] for e in events], ["REAL130"])

    def test_unknown_extra_excludes_known_code_keeps_real_unknown(self):
        now = datetime.now(timezone.utc)
        for i in range(60):
            self.insert_face_event(occurred_at=(
                now - timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"))
        self.insert_face_event(
            member_id=None, result="rejected", reason="x",
            occurred_at=(now - timedelta(days=2)).strftime(
                "%Y-%m-%d %H:%M:%S"))
        self.insert_face_event(
            member_id=None, external_member_id="FACE130UNKNOWN",
            result="rejected", reason="x",
            occurred_at=(now - timedelta(days=3)).strftime(
                "%Y-%m-%d %H:%M:%S"))
        events = services.list_face_events(self.conn)
        rejected_codes = [
            e["external_member_id"] for e in events
            if e["result"] == "rejected"]
        self.assertEqual(rejected_codes, ["FACE130UNKNOWN"])


class SpacedCodeTest(_Base):
    def test_attach_unknown_spaced_code(self):
        event_id = self.insert_face_event(
            member_id=None, external_member_id=" FACE130 ",
            result="rejected", reason="Không nhận diện được hội viên")
        services.set_member_face_code(
            self.conn, self.member["id"],
            {"external_member_id": "FACE130"})
        row = self.conn.execute(
            "SELECT member_id, result, reason FROM face_events"
            " WHERE id = ?", (event_id,)).fetchone()
        self.assertEqual(row[0], self.member["id"])
        self.assertEqual(row[1], "enrolled")
        self.assertEqual(row[2], "")

    def test_direct_retry_spaced_event_id_duplicate(self):
        now = datetime.now() - timedelta(minutes=2)
        self.insert_face_event(
            external_event_id=" EV130D ",
            occurred_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"],
            "external_event_id": "EV130D"})
        self.assertEqual(result["action"], "duplicate")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0], 0)


class SourceVariantTest(_Base):
    def test_checkin_source_variants_canonical(self):
        for raw, expected in (
                ("FACE", "face"), (" face ", "face"),
                (_fullwidth("face"), "face"),
                ("MANUAL", "manual"), (" manual ", "manual")):
            row = services.check_in(self.conn, {
                "member_id": self.member["id"], "source": raw})
            self.assertEqual(row["source"], expected)
            services.check_out(self.conn, row["id"])
        with self.assertRaises(GymError):
            services.check_in(self.conn, {
                "member_id": self.member["id"], "source": "scanner-x"})


if __name__ == "__main__":
    unittest.main()
