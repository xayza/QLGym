"""Vòng rà soát 205 — quét mặt/điểm danh sâu lần mười bốn.

A1 Mã quét/mã sự kiện chèn dấu vô hình Cf/Mn (soft hyphen U+00AD,
    Arabic letter mark U+061C, function application U+2061,
    variation selector U+FE0F, combining grapheme joiner U+034F)
    lọt qua `_clean_scan_code`/`_validate_face_code`/
    `_is_placeholder_code`: placeholder biến thể thành mã sự kiện
    dùng chung nuốt lượt thật thành duplicate, mã người biến thể
    thành mặt lạ, đăng ký mã mặt biến thể không bao giờ quét khớp.
A2 Dữ liệu đời cũ chèn dấu Mn vô hình (status enrolled, result
    accepted, checkout_at false, source face, mã mặt) không khớp
    bản thường vì `_variant_text`/`_identity_key` chỉ bỏ Cf.
A3 Poll trang đầu cắt 500 lượt mặt lạ đầu: 510 lượt cùng một mã
    che mặt lạ cũ khác mã, không bao giờ tới danh sách chờ gắn.
A4 Direction dấu ngăn check.out/check/out/check:out/check–out,
    số thập phân "1.0"/"0.0", punch/swipe/login/logout/ingress/
    egress/về/rời/đến không được nhận, lượt RA thành check-in oan.
A5 `_latest_open_checkin` lấy id lớn nhất thay vì giờ vào mới
    nhất: lượt ghi bù giờ sớm chèn sau che lượt vừa vào, quét lại
    sau 20 giây thành check-out thay vì duplicate chống trùng.
A6 (JS) faceCodeKey/isPlaceholderFaceCode/faceResult/checkoutValue
    không bỏ dấu vô hình Cf/Mn như server.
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


def _text(day, hh, mm=0, ss=0):
    return f"{day.isoformat()} {hh:02d}:{mm:02d}:{ss:02d}"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit205.db")
        self.seq = 0
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member205 {self.seq}",
            "phone": f"09000205{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member


class InvisibleScanCodeTest(_Base):
    def test_placeholder_event_id_invisible_variants(self):
        for event_id in ("unk\u00adnown", "unknown\ufe0f", "n\u034f/a",
                         "unk\u061cnown", "unk\u2061nown"):
            with self.subTest(event_id=repr(event_id)):
                member = self.member()
                first = services.face_scan(self.conn, {
                    "external_member_id": member["code"],
                    "event_id": event_id, "occurred_at": _text(YDAY, 10)})
                second = services.face_scan(self.conn, {
                    "external_member_id": member["code"],
                    "event_id": event_id,
                    "occurred_at": _text(YDAY, 10, 1)})
                self.assertEqual(first["action"], "checkin", first)
                self.assertEqual(second["action"], "checkout", second)

    def test_placeholder_identifier_invisible_not_unknown_face(self):
        for code in ("unk\u00adnown", "unknown\ufe0f"):
            with self.subTest(code=repr(code)):
                result = services.face_scan(self.conn, {
                    "external_member_id": code,
                    "occurred_at": _text(YDAY, 10)})
                self.assertEqual(result["action"], "rejected", result)
                self.assertIn("Thiếu mã", result["message"])
        self.assertFalse([
            e for e in services.list_face_events(self.conn)
            if e.get("external_member_id")])

    def test_dirty_identifier_falls_back_to_valid_key(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": "FACE\ufe0f77",
            "member_code": member["code"],
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "checkin", result)

    def test_register_face_code_invisible_rejected(self):
        member = self.member()
        for code in ("FACE\ufe0f77", "FACE\u00ad77", "FACE\u034f77",
                     "unknown\ufe0f", "unk\u00adnown"):
            with self.subTest(code=repr(code)):
                with self.assertRaises(services.GymError):
                    services.set_member_face_code(
                        self.conn, member["id"],
                        {"external_member_id": code})


class LegacyInvisibleVariantTest(_Base):
    def test_enrollment_status_and_code_invisible_mn(self):
        member = self.member()
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, ?)",
            (member["id"], "FACE\ufe0f99", "enrolled\ufe0f"))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.commit()
        self.assertEqual(
            services.get_face_external_id(self.conn, member["id"]),
            "FACE99")
        result = services.face_scan(self.conn, {
            "external_member_id": "FACE99",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "checkin", result)

    def test_legacy_open_checkin_invisible_mn(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"], "occurred_at": _text(YDAY, 10)})
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "UPDATE checkins SET result = ?, checkout_at = ?,"
            " source = ? WHERE id = ?",
            ("accepted\ufe0f", "false\ufe0f", "face\ufe0f",
             checkin["id"]))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.commit()
        rows = [x for x in services.list_checkins(self.conn)
                if x["member_id"] == member["id"]]
        self.assertEqual(rows[0]["result"], "accepted", rows)
        self.assertIsNone(rows[0]["checkout_at"], rows)
        self.assertEqual(rows[0]["source"], "face", rows)
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 11)})
        self.assertEqual(result["action"], "checkout", result)

    def test_manual_source_invisible_mn(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"], "source": "face\ufe0f",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(checkin["source"], "face", checkin)

    def test_attach_legacy_unknown_invisible_mn(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at)"
            " VALUES (NULL, ?, 'rejected', 'x', ?)",
            ("FACE\ufe0f88", _text(YDAY, 10)))
        self.conn.commit()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE88"})
        events = [e for e in services.list_face_events(self.conn)
                  if "FACE" in str(e.get("external_member_id"))]
        self.assertEqual(events[0]["result"], "enrolled", events)
        self.assertEqual(events[0]["member_id"], member["id"], events)


class PollUnknownBeyond500Test(_Base):
    def test_old_unique_unknown_beyond_500_same_code(self):
        for _ in range(510):
            self.conn.execute(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result, reason, occurred_at)"
                " VALUES (NULL, 'SAME99', 'rejected', 'x', ?)",
                (_text(YDAY, 10),))
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at)"
            " VALUES (NULL, 'OLDUNIQ', 'rejected', 'x', ?)",
            (_text(YDAY - timedelta(days=1), 10),))
        self.conn.commit()
        codes = {e.get("external_member_id")
                 for e in services.list_face_events(self.conn)}
        self.assertIn("OLDUNIQ", codes)
        self.assertIn("SAME99", codes)


class DirectionVariantTest(_Base):
    def test_explicit_out_variants_rejected_when_not_inside(self):
        for value in ("check.out", "check/out", "check:out",
                      "check\u2013out", "check\u2011out", "1.0",
                      "punch-out", "swipe-out", "logout", "egress",
                      "về", "rời phòng"):
            with self.subTest(value=value):
                member = self.member()
                result = services.face_scan(self.conn, {
                    "external_member_id": member["code"],
                    "direction": value,
                    "occurred_at": _text(YDAY, 10)})
                self.assertEqual(result["action"], "rejected", result)

    def test_explicit_in_variants_duplicate_when_inside(self):
        for value in ("check.in", "0.0", "punch-in", "login",
                      "ingress", "đến"):
            with self.subTest(value=value):
                member = self.member()
                services.check_in(self.conn, {
                    "member_id": member["id"],
                    "occurred_at": _text(YDAY, 10)})
                result = services.face_scan(self.conn, {
                    "external_member_id": member["code"],
                    "direction": value,
                    "occurred_at": _text(YDAY, 11)})
                self.assertEqual(result["action"], "duplicate", result)

    def test_direction_guard_values_still_toggle(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": "2.0", "type": "face",
            "occurred_at": _text(YDAY, 10)})
        self.assertEqual(result["action"], "checkin", result)


class LatestOpenCheckinTest(_Base):
    def _two_open_rows(self, member):
        latest = services.check_in(self.conn, {
            "member_id": member["id"], "occurred_at": _text(YDAY, 10)})
        self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, checkin_at)"
            " VALUES (?, 'manual', 'accepted', ?)",
            (member["id"], services._to_utc_text(_text(YDAY, 9))))
        self.conn.commit()
        return latest

    def test_scan_20s_after_latest_open_is_duplicate(self):
        member = self.member()
        self._two_open_rows(member)
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 0, 20)})
        self.assertEqual(result["action"], "duplicate", result)

    def test_toggle_closes_latest_moment_open(self):
        member = self.member()
        latest = self._two_open_rows(member)
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 1)})
        self.assertEqual(result["action"], "checkout", result)
        self.assertEqual(result["checkin"]["id"], latest["id"], result)


if __name__ == "__main__":
    unittest.main()
