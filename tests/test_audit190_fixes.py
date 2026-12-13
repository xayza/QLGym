"""Vòng rà soát 190 — quét mặt sâu lần mười hai (57/100 chuỗi 134–233).

A1 Ân hạn nửa đêm đúng 30 phút (1800 giây) bị đóng stale: vào 23:58,
    quét ra 00:28 đúng 1800 giây thì lượt cũ bị đóng 23:59:59 rồi mở
    lượt mới thay vì check-out lượt cũ (`close_stale_open_checkin`
    so `< 1800` thay vì `<= 1800`).
A7/A8 Mã sự kiện placeholder biến thể dấu phân cách không bị bỏ qua:
    event_id "N.A."/"---" không nằm trong tập placeholder nên lượt
    quét thật thứ hai bị nuốt thành duplicate, không check-out được
    (`_is_placeholder_code` chỉ nhận nguyên văn "n/a"/"-"/...).
A11 Lượt rejected ghi bù sớm hơn 30 giây sinh dòng trùng: cửa sổ
    chống trùng rejected chỉ xét delta 0..30 giây về phía sau, gửi lại
    mang giờ sớm hơn (lệch đồng hồ/ghi bù) thì thành dòng mới
    (`_recent_rejected_event`).
B1 Check-out tay trước giờ check-in trong 10 phút bị kẹp lặng thành
    lượt 0 phút: `check_out` đặt checkout_at bằng đúng giờ vào thay vì
    báo lỗi "Giờ check-out không được trước giờ check-in".
J3 (JS, `pollFaceEventsOnce`) Poll tự gắn so mã lạ bằng `faceCodeText`
    (phân biệt hoa/thường): cùng một mặt lạ quét 2 lần khác hoa thường
    trong một đợt poll thì có 2 "mã" nên không tự gắn cho hội viên đang
    chờ — nay so bằng `faceCodeKey`.
C1 Poll trang đầu không kèm mặt lạ cũ: vòng extra trong
    `list_face_events` đếm cả mã đã có trong 50 chính vào trần 50 mã
    rồi `break` — khi 50 chính toàn mặt lạ thì extra = 0, mặt lạ cũ
    không bao giờ tới được danh sách chờ gắn dù chuông vẫn báo. Nay
    trần chỉ đếm dòng extra thực gắn (tối đa 50 dòng sau 50 chính).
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
TOM = TODAY + timedelta(days=1)

PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
       "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG2 = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFklEQVR42mP8"
        "z8BQz0AEYBxVSF+QnYGBgD8YwL9p9t7AAAAAASUVORK5CYII=")


def _text(day, hh, mm=0, ss=0):
    return f"{day.isoformat()} {hh:02d}:{mm:02d}:{ss:02d}"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit190.db")
        self.seq = 0
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000})
        self.plan2 = services.create_plan(
            self.conn, {"duration_months": 2, "price_vnd": 500000})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, with_plan=True):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member190 {self.seq}",
            "phone": f"09000190{self.seq:02d}"})
        if with_plan:
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": self.plan["id"],
                "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member

    def now_text(self, delta_seconds=0):
        return (services._now_local()
                + timedelta(seconds=delta_seconds)).strftime(
                    "%Y-%m-%d %H:%M:%S")

    def checkins_of(self, member_id):
        return [x for x in services.list_checkins(self.conn)
                if x["member_id"] == member_id]


class MidnightGraceTest(_Base):
    """A1: ân hạn nửa đêm đúng 1800 giây vẫn là cùng một lượt."""

    def test_scan_out_exactly_1800s_after_2358_checks_out(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 23, 58)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(TODAY, 0, 28)})
        self.assertEqual(second["action"], "checkout", second)
        rows = self.checkins_of(member["id"])
        self.assertEqual(len(rows), 1, rows)
        self.assertTrue(str(rows[0]["checkout_at"]).endswith("00:28:00"),
                        rows[0])

    def test_scan_out_1801s_after_2358_is_new_checkin(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 23, 58)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(TODAY, 0, 28, 1)})
        self.assertEqual(second["action"], "checkin", second)


class PlaceholderEventIdTest(_Base):
    """A7/A8: mã sự kiện placeholder biến thể dấu phân cách."""

    def test_event_id_n_dot_a_does_not_swallow_checkout(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "N.A.",
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "N.A.",
            "occurred_at": _text(YDAY, 10, 1, 0)})
        self.assertEqual(second["action"], "checkout", second)

    def test_event_id_triple_dash_does_not_swallow_checkout(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "---",
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "---",
            "occurred_at": _text(YDAY, 10, 1, 0)})
        self.assertEqual(second["action"], "checkout", second)

    def test_event_id_zero_dash_zero_is_placeholder(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "0-0",
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "0-0",
            "occurred_at": _text(YDAY, 10, 1, 0)})
        self.assertEqual(second["action"], "checkout", second)

    def test_real_event_id_still_dedupes(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "EVT-190",
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"], "event_id": "EVT-190",
            "occurred_at": _text(YDAY, 10, 1, 0)})
        self.assertEqual(second["action"], "duplicate", second)


class RejectedDedupeTest(_Base):
    """A11: lượt rejected ghi bù sớm hơn trong cửa sổ 30 giây."""

    def test_rejected_backfill_30s_earlier_is_one_row(self):
        code = "FACE-UNKNOWN-190A"
        services.face_scan(self.conn, {
            "external_member_id": code,
            "occurred_at": self.now_text(-60)})
        services.face_scan(self.conn, {
            "external_member_id": code,
            "occurred_at": self.now_text(-90)})
        rows = [e for e in services.list_face_events(self.conn)
                if e.get("external_member_id") == code]
        self.assertEqual(len(rows), 1, rows)

    def test_rejected_60s_apart_are_two_rows(self):
        code = "FACE-UNKNOWN-190B"
        services.face_scan(self.conn, {
            "external_member_id": code,
            "occurred_at": self.now_text(-60)})
        services.face_scan(self.conn, {
            "external_member_id": code,
            "occurred_at": self.now_text(-120)})
        rows = [e for e in services.list_face_events(self.conn)
                if e.get("external_member_id") == code]
        self.assertEqual(len(rows), 2, rows)


class ManualCheckoutTest(_Base):
    """B1: check-out tay trước giờ check-in phải chặn, không kẹp lặng."""

    def test_checkout_5_min_before_checkin_rejected(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        with self.assertRaises(services.GymError):
            services.check_out(self.conn, checkin["id"],
                               _text(YDAY, 9, 55, 0))
        row = services.get_checkin(self.conn, checkin["id"])
        self.assertIn(row.get("checkout_at"), (None, ""), row)

    def test_checkout_15_min_before_checkin_rejected(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        with self.assertRaises(services.GymError):
            services.check_out(self.conn, checkin["id"],
                               _text(YDAY, 9, 45, 0))

    def test_checkout_at_checkin_time_is_allowed(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        got = services.check_out(self.conn, checkin["id"],
                                 _text(YDAY, 10, 0, 0))
        self.assertEqual(got["checkout_at"], got["checkin_at"], got)


class FaceScanGuardsTest(_Base):
    """Nhóm 1/2/4/5: các guard đã đúng, khóa lại bằng test."""

    def test_scan_exactly_30s_after_checkin_checks_out(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 0, 30)})
        self.assertEqual(second["action"], "checkout", second)

    def test_nested_event_time_is_used(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "data": {"eventTime": _text(YDAY, 10, 0, 0),
                     "external_member_id": member["code"]}})
        self.assertEqual(result["action"], "checkin", result)
        rows = self.checkins_of(member["id"])
        self.assertTrue(rows and "10:00" in str(rows[0]["checkin_at"]),
                        rows)

    def test_member_id_float_of_other_member_conflicts(self):
        first, second = self.member(), self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": first["code"],
            "member_id": float(second["id"]),
            "occurred_at": self.now_text(-60)})
        self.assertEqual(result["action"], "rejected", result)
        self.assertEqual(
            self.checkins_of(first["id"]) + self.checkins_of(
                second["id"]), [])

    def test_failed_status_uppercase_and_nested_flag_rejected(self):
        member = self.member()
        for payload in (
                {"status": "FAILED"},
                {"person": {"verified": False}}):
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "occurred_at": self.now_text(-60), **payload})
            self.assertEqual(result["action"], "rejected", result)
        self.assertEqual(self.checkins_of(member["id"]), [])

    def test_scan_image_sets_avatar_once(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"], "attenImage": PNG,
            "occurred_at": self.now_text(-120)})
        self.assertEqual(result["action"], "checkin", result)
        avatar1 = services.get_member(self.conn, member["id"]).get(
            "avatar_path")
        self.assertTrue(avatar1, avatar1)
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "attenImage": PNG2,
            "direction": "out", "occurred_at": self.now_text(-60)})
        self.assertEqual(
            services.get_member(self.conn, member["id"]).get(
                "avatar_path"), avatar1)

    def test_scan_image_replaces_broken_avatar(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET avatar_path='/faces/nope.png' WHERE id=?",
            (member["id"],))
        self.conn.commit()
        services.face_scan(self.conn, {
            "external_member_id": member["code"], "attenImage": PNG,
            "occurred_at": self.now_text(-60)})
        avatar = services.get_member(self.conn, member["id"]).get(
            "avatar_path")
        self.assertTrue(avatar and avatar != "/faces/nope.png", avatar)

    def test_rejected_reason_kept_after_renewal(self):
        member = self.member(with_plan=False)
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text(-60)})
        self.assertEqual(result["action"], "rejected", result)
        events = [e for e in services.list_face_events(self.conn)
                  if e.get("external_member_id") == member["code"]]
        self.assertTrue(events and events[0].get("reason"), events)
        reason = events[0]["reason"]
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=1)).isoformat()})
        events = [e for e in services.list_face_events(self.conn)
                  if e.get("external_member_id") == member["code"]]
        self.assertTrue(events and events[0]["reason"] == reason, events)

    def test_future_scan_clamped_to_now(self):
        member = self.member()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text(3600)})
        self.assertEqual(result["action"], "checkin", result)
        rows = self.checkins_of(member["id"])
        self.assertTrue(rows and str(rows[0]["checkin_at"])
                        <= self.now_text(60), rows)

    def test_manual_checkin_at_closed_session_checkout_time(self):
        member = self.member()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        services.check_out(self.conn, checkin["id"],
                           _text(YDAY, 11, 0, 0))
        got = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": _text(YDAY, 11, 0, 0)})
        self.assertEqual(got["member_id"], member["id"], got)

    def test_stale_open_checkin_closed_prev_day_235959(self):
        member = self.member()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(YDAY, 10, 0, 0)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": _text(TODAY, 9, 0, 0)})
        self.assertEqual(second["action"], "checkin", second)
        rows = self.checkins_of(member["id"])
        old = [x for x in rows
               if str(x.get("checkin_at", "")).startswith(YDAY.isoformat())]
        self.assertTrue(old and "23:59:59" in str(old[0]["checkout_at"]),
                        old)

    def test_future_open_checkin_does_not_block_today(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source,"
            " result, checkin_at) VALUES (?, ?, 'manual', 'accepted', ?)",
            (member["id"], None, f"{TOM.isoformat()} 10:00:00"))
        self.conn.commit()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text(-60)})
        self.assertEqual(result["action"], "checkin", result)

    def test_change_plan_keeps_open_checkin_subscription(self):
        member = self.member()
        # Neo 60 giay truoc: neo 1 gio truoc chay luc 00:30-01:00
        # thanh luot hom qua qua an han 30 phut, bi dong stale dung
        # luat chu khong phai loi doi goi (vong 214).
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": self.now_text(-60)})
        services.change_subscription(
            self.conn, checkin["subscription_id"],
            {"plan_id": self.plan2["id"]})
        row = services.get_checkin(self.conn, checkin["id"])
        self.assertEqual(row.get("subscription_id"),
                         checkin["subscription_id"], row)
        self.assertIn(row.get("checkout_at"), (None, ""), row)


class PollAndFaceCodeTest(_Base):
    """Nhóm 3/4: poll phân trang + gắn mã mặt."""

    def test_poll_first_page_is_50_main_plus_unknown_extras(self):
        for i in range(110):
            services.record_face_event(
                self.conn,
                {"external_member_id": f"FACE-POLL-{i:03d}",
                 "occurred_at": self.now_text(-i)},
                None, "rejected", "test poll")
        page1 = services.list_face_events(self.conn, since_id=0)
        self.assertEqual(len(page1), 100, len(page1))
        last_id = max(e["id"] for e in page1)
        page2 = services.list_face_events(self.conn, since_id=last_id)
        ids2 = [e["id"] for e in page2]
        self.assertEqual(ids2, sorted(ids2), ids2)
        self.assertEqual(len(page2), 10, len(page2))

    def test_poll_since_id_page_capped_at_200(self):
        first_id = None
        for i in range(250):
            services.record_face_event(
                self.conn,
                {"external_member_id": f"FACE-LIM-{i:03d}",
                 "occurred_at": self.now_text(-i)},
                None, "rejected", "test")
            if first_id is None:
                first_id = self.conn.execute(
                    "SELECT MAX(id) FROM face_events").fetchone()[0]
        page = services.list_face_events(
            self.conn, since_id=first_id, limit=500)
        self.assertEqual(len(page), 200, len(page))

    def test_attach_face_code_phone_of_other_allowed(self):
        first, second = self.member(), self.member()
        got = services.set_member_face_code(
            self.conn, first["id"],
            {"external_member_id": second["phone"]})
        self.assertEqual(got["id"], first["id"], got)

    def test_attach_face_code_member_code_of_other_blocked(self):
        first, second = self.member(), self.member()
        with self.assertRaises(services.GymError):
            services.set_member_face_code(
                self.conn, first["id"],
                {"external_member_id": second["code"]})

    def test_attach_face_code_zero_width_duplicate_blocked(self):
        first = self.member()
        services.set_member_face_code(
            self.conn, first["id"], {"external_member_id": "FACE-ZW-190"})
        second = self.member()
        with self.assertRaises(services.GymError):
            services.set_member_face_code(
                self.conn, second["id"],
                {"external_member_id": "FACE-ZW-190​"})

    def test_attach_unknown_event_links_to_member(self):
        code = "FACE-UNK-190D"
        services.face_scan(self.conn, {
            "external_member_id": code,
            "occurred_at": self.now_text(-60)})
        member = self.member()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": code})
        row = self.conn.execute(
            "SELECT member_id FROM face_events WHERE external_member_id=?",
            (code,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], member["id"])


if __name__ == "__main__":
    unittest.main()
