"""Vòng rà soát 220 — quét mặt/điểm danh sâu lần mười lăm.

A Filler vô hình (Hangul filler U+3164/U+FFA0/U+115F/U+1160, braille
  blank U+2800, vòng 219) lọt qua đường quét mặt server: mã quét/
  đăng ký/direction/khóa payload/status/result/source đời cũ chèn
  filler không khớp bản thường, mặt lạ filler không gắn được.
B Direction cụm tiếng Việt (ra phòng/đi về/đến phòng/vào phòng tập/
  enter gym...) + khóa io/entry_exit/passage_type không được nhận.
C Source nhãn tiếng Việt (quét mặt/tại quầy/thủ công/điểm danh tay/
  manual-checkin/face-checkin) bị từ chối/hiện nguyên văn.
D Poll since_id dạng thập phân/toàn giác ("1.0"/"１") rơi về trang
  đầu thay vì poll tăng dần.
F Lượt duplicate quét liên tục trong 30 giây sinh hàng loạt dòng
  duplicate + toast trùng (rejected đã chống trùng, duplicate chưa).
(E là JS: poll tự gắn không loại mã placeholder.)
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

TODAY = services.today()
YDAY = TODAY - timedelta(days=1)
FILLERS = ("\u3164", "\uffa0", "\u115f", "\u1160", "\u2800")


def _text(day, hh, mm=0, ss=0):
    return f"{day.isoformat()} {hh:02d}:{mm:02d}:{ss:02d}"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit220.db")
        self.seq = 0
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member220 {self.seq}",
            "phone": f"09000220{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member


class FillerScanTest(_Base):
    def test_dirty_filler_identifier_falls_back_to_valid_key(self):
        member = self.member()
        for filler in FILLERS:
            with self.subTest(filler=repr(filler)):
                self.assertEqual(
                    services._clean_scan_code(f"FACE{filler}77"), "")
        result = services.face_scan(self.conn, {
            "external_member_id": "FACE\u316477",
            "member_code": member["code"],
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "checkin", result)

    def test_register_face_code_filler_rejected(self):
        member = self.member()
        for filler in FILLERS:
            with self.subTest(filler=repr(filler)):
                with self.assertRaises(services.GymError):
                    services.set_member_face_code(
                        self.conn, member["id"],
                        {"external_member_id": f"FACE{filler}77"})

    def test_placeholder_filler_not_unknown_face(self):
        result = services.face_scan(self.conn, {
            "external_member_id": "unk\u3164nown",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "rejected", result)
        self.assertIn("Thiếu mã", result["message"])
        self.assertFalse([
            e for e in services.list_face_events(self.conn)
            if e.get("external_member_id")])

    def test_legacy_enrollment_status_and_code_filler(self):
        member = self.member()
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, ?)",
            (member["id"], "LEG\u280077", "enrolled\u3164"))
        self.conn.commit()
        result = services.face_scan(self.conn, {
            "external_member_id": "LEG77",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "checkin", result)

    def test_direction_value_and_key_filler(self):
        self.assertEqual(
            services._direction_kind({"direction": "out\u3164"}), "out")
        self.assertEqual(
            services._direction_kind({"direct\u2800ion": "out"}), "out")
        member = self.member()
        self.assertEqual(
            services._extract_face_identifier(
                {"external\u3164_member_id": member["code"]}),
            member["code"])

    def test_attach_unknown_filler_event(self):
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result,"
            " occurred_at) VALUES (?, 'rejected', ?)",
            ("FACE\u316499", _text(YDAY, 9)))
        self.conn.commit()
        member = self.member()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE99"})
        row = self.conn.execute(
            "SELECT member_id, result FROM face_events").fetchone()
        self.assertEqual(row["member_id"], member["id"])
        self.assertEqual(row["result"], "enrolled")

    def test_legacy_result_source_filler(self):
        member = self.member()
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, checkin_at)"
            " VALUES (?, ?, ?, ?)",
            (member["id"], "face\u3164scan", "accepted\u2800",
             _text(YDAY, 10)))
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, occurred_at) VALUES (?, ?, ?, ?)",
            (member["id"], member["code"], "rejected\u3164",
             _text(YDAY, 11)))
        self.conn.commit()
        rows = services.list_checkins(self.conn)
        self.assertEqual(rows[0]["source"], "face")
        self.assertEqual(rows[0]["result"], "accepted")
        events = services.list_face_events(self.conn)
        self.assertEqual(events[0]["result"], "rejected")


class DirectionLabelTest(_Base):
    def test_vietnamese_direction_phrases(self):
        for value, want in (
                ("ra phòng", "out"), ("đi về", "out"),
                ("về phòng", "out"), ("ra khỏi phòng", "out"),
                ("đến phòng", "in"), ("tới phòng", "in"),
                ("vào phòng tập", "in"), ("vào tập", "in"),
                ("enter gym", "in"), ("exit gym", "out")):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}), want)

    def test_direction_key_variants(self):
        for key in ("io", "entry_exit", "passage_type",
                    "gate_direction"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._direction_kind({key: "out"}), "out")

    def test_direction_out_phrase_not_checkin(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": "ra phòng",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "rejected", result)

    def test_direction_guard_still_toggle(self):
        self.assertEqual(
            services._direction_kind({"direction": "face"}), "")
        self.assertEqual(
            services._direction_kind({"io": "2"}), "")


class SourceLabelTest(_Base):
    def test_source_labels(self):
        for value, want in (
                ("quét mặt", "face"), ("quét khuôn mặt", "face"),
                ("face-checkin", "face"), ("face attendance", "face"),
                ("tại quầy", "manual"), ("thủ công", "manual"),
                ("điểm danh tay", "manual"), ("checkin tay", "manual"),
                ("manual-checkin", "manual"),
                ("manual attendance", "manual")):
            with self.subTest(value=value):
                self.assertEqual(
                    services._checkin_source_value(value), want)

    def test_manual_checkin_vietnamese_source(self):
        member = self.member()
        row = services.check_in(self.conn, {
            "member_id": member["id"], "source": "tại quầy",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(row["source"], "manual")

    def test_legacy_source_label_list(self):
        member = self.member()
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, checkin_at)"
            " VALUES (?, 'quét mặt', 'accepted', ?)",
            (member["id"], _text(YDAY, 10)))
        self.conn.commit()
        self.assertEqual(
            services.list_checkins(self.conn)[0]["source"], "face")

    def test_source_guard_still_rejected(self):
        member = self.member()
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {
                "member_id": member["id"], "source": "camera",
                "occurred_at": _text(YDAY, 10)})


class PollSinceIdTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        for i in range(3):
            self.conn.execute(
                "INSERT INTO face_events(external_member_id, result,"
                " occurred_at) VALUES (?, 'rejected', ?)",
                (f"U{i}", _text(YDAY, 9, i)))
        self.conn.commit()

    def test_since_id_decimal_and_fullwidth(self):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM face_events ORDER BY id")]
        for since in ("1.0", "１", "1,0"):
            with self.subTest(since=since):
                got = [e["id"] for e in services.list_face_events(
                    self.conn, since_id=since)]
                self.assertEqual(got, ids[1:])

    def test_since_id_huge_still_empty(self):
        self.assertEqual(
            services.list_face_events(
                self.conn, since_id="99999999999999999999"), [])

    def test_since_id_garbage_first_page(self):
        got = services.list_face_events(self.conn, since_id="abc")
        self.assertEqual(len(got), 3)


class DuplicateSpamTest(_Base):
    def test_duplicate_events_deduped_30s(self):
        member = self.member()
        actions = [
            services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "occurred_at": _text(YDAY, 10, 0, s)})["action"]
            for s in (0, 5, 10, 15)]
        self.assertEqual(
            actions, ["checkin", "duplicate", "duplicate", "duplicate"])
        count = self.conn.execute(
            "SELECT count(*) c FROM face_events"
            " WHERE member_id = ? AND result = 'duplicate'",
            (member["id"],)).fetchone()["c"]
        self.assertEqual(count, 1)

    def test_duplicate_event_after_30s_recorded(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10)})
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 0, 5)})
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"], "direction": "in",
            "occurred_at": _text(YDAY, 10, 0, 40)})
        self.assertEqual(result["action"], "duplicate", result)
        count = self.conn.execute(
            "SELECT count(*) c FROM face_events"
            " WHERE member_id = ? AND result = 'duplicate'",
            (member["id"],)).fetchone()["c"]
        self.assertEqual(count, 2)

    def test_duplicate_other_member_recorded(self):
        first, second = self.member(), self.member()
        for member in (first, second):
            services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "occurred_at": _text(YDAY, 10)})
            services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "occurred_at": _text(YDAY, 10, 0, 5)})
        count = self.conn.execute(
            "SELECT count(*) c FROM face_events"
            " WHERE result = 'duplicate'").fetchone()["c"]
        self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
