"""Vòng rà soát 175 — quét mặt/điểm danh sâu lần mười một (42/100 chuỗi 134–233).

L1 Direction tường minh bị bỏ qua: direction số 0/1 (int, chuỗi, lồng
    trong data), khóa type/action/mode/state, giá trị arrive/depart/
    leaving/entering/exiting không được nhận — lượt RA tường minh khi
    chưa vào phòng thành check-in oan, trong 30 giây thì thành duplicate
    thay vì check-out.
L2 Máy báo nhận diện thất bại bị bỏ qua: status "failure"/
    "unsuccessful"/"not_success" và cờ bool false ở verified/matched/
    is_match/match/authenticated/liveness/face_match (kể cả lồng trong
    data) không được coi là thất bại — quét thất bại vẫn điểm danh vào.
L3 member_id dạng chuỗi mã của người khác + mã nhận diện của người này
    không bị chặn mâu thuẫn như member_id số (chỉ lặng lẽ điểm danh
    cho người theo mã nhận diện).
L4 Ghi bù điểm danh tay đúng mốc giờ vào của lượt đã đóng không bị chặn
    (so sánh khoảng dùng < nghiêm ngặt ở cả hai đầu) — tạo lượt chồng
    và trừ thêm buổi cho cùng một buổi tập.
L5 Mã sự kiện placeholder N/A/unknown/na/-/0000 không bị bỏ qua như
    0/-1/null ở cả đường quét trực tiếp và đường DAHAHI — lượt quét
    thật thứ hai bị nuốt thành duplicate, không check-out được.
L6 (Đã kiểm chứng, KHÔNG sửa) Lý do rejected lượt đời cũ chưa lưu lý
    do được tính lại theo trạng thái hiện tại: hội viên đã gia hạn thì
    subscription_block_reason có thể moi gói cũ đã hết ra lý do hết
    hạn, nhưng sửa bằng cách kiểm tra gói hiện tại/tập thử làm poll
    tốn 11 query (vượt trần 10 của test vòng 29) và để lý do trống —
    lượt đã lưu lý do lúc quét thì giữ nguyên đúng, lượt đời cũ chưa
    có lý do vẫn tính lại như thiết kế cũ.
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
        self.db_path = Path(self.tmp.name) / "audit175.db"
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
            "full_name": f"Member175 {self.seq}",
            "phone": f"09000175{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member

    def now_text(self, delta_seconds=0):
        moment = services._now_local() + timedelta(seconds=delta_seconds)
        return moment.strftime("%Y-%m-%d %H:%M:%S")


class DirectionTest(_Base):
    """L1: direction tường minh số/khóa/giá trị mới phải được nhận."""

    def test_direction_int_1_inside_checkouts(self):
        member = self.member_with_plan()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text(-10)})
        self.assertEqual(first["action"], "checkin", first)
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": 1, "occurred_at": self.now_text()})
        self.assertEqual(second["action"], "checkout", second)

    def test_direction_int_0_inside_stays_duplicate(self):
        member = self.member_with_plan()
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text(-10)})
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": 0, "occurred_at": self.now_text()})
        self.assertEqual(second["action"], "duplicate", second)

    def test_direction_string_1_no_open_rejected_not_checkin(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": "1", "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "rejected", result)
        self.assertEqual(
            len(services.list_checkins(self.conn)), 0)

    def test_direction_string_0_no_open_checkin(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "direction": "0", "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)

    def test_direction_type_action_mode_out_no_open_rejected(self):
        for key in ("type", "action", "mode", "state"):
            member = self.member_with_plan()
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                key: "checkout", "occurred_at": self.now_text()})
            self.assertEqual(result["action"], "rejected", (key, result))
            self.assertEqual(
                len([c for c in services.list_checkins(self.conn)
                     if c["member_id"] == member["id"]]), 0, key)

    def test_direction_verb_forms(self):
        # arrive/entering = vào (duplicate khi đang trong phòng),
        # depart/leaving/exiting = ra (checkout ngay trong 30 giây).
        for value, expected in (
                ("arrive", "duplicate"), ("entering", "duplicate"),
                ("depart", "checkout"), ("leaving", "checkout"),
                ("exiting", "checkout")):
            member = self.member_with_plan()
            services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "occurred_at": self.now_text(-10)})
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "direction": value, "occurred_at": self.now_text()})
            self.assertEqual(result["action"], expected, value)

    def test_direction_nested_int_1_no_open_rejected(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "data": {"direction": 1},
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "rejected", result)

    def test_direction_kind_non_directions_ignored(self):
        self.assertEqual(services._direction_kind({"direction": 2}), "")
        self.assertEqual(
            services._direction_kind({"direction": 1.5}), "")
        self.assertEqual(
            services._direction_kind({"direction": True}), "")
        self.assertEqual(
            services._direction_kind({"direction": "break"}), "")
        self.assertEqual(
            services._direction_kind({"direction": "1"}), "out")
        self.assertEqual(
            services._direction_kind({"direction": "0"}), "in")


class FailedStatusTest(_Base):
    """L2: máy báo nhận diện thất bại thì không được điểm danh."""

    def test_failed_status_words_rejected(self):
        for status in ("failure", "FAILURE", "unsuccessful",
                       "not_success", "not-success"):
            member = self.member_with_plan()
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "status": status, "occurred_at": self.now_text()})
            self.assertEqual(result["action"], "rejected", status)
            self.assertFalse(result["accepted"], status)

    def test_failed_bool_flags_rejected(self):
        for key in ("verified", "matched", "is_match", "match",
                    "authenticated", "liveness", "face_match"):
            member = self.member_with_plan()
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                key: False, "occurred_at": self.now_text()})
            self.assertEqual(result["action"], "rejected", key)

    def test_failed_bool_flag_nested_data_rejected(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "data": {"verified": False},
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "rejected", result)

    def test_success_status_still_checkin(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "status": "success", "result": "checkin",
            "match_score": 0.9, "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)


class MemberIdStringContradictionTest(_Base):
    """L3: member_id dạng chuỗi mã phải chặn mâu thuẫn như member_id số."""

    def test_member_id_code_string_of_other_rejected(self):
        first = self.member_with_plan()
        second = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "member_id": str(second["code"]),
            "external_member_id": first["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "rejected", result)
        self.assertIn("không khớp", result["message"])

    def test_member_id_code_string_of_self_checkin(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "member_id": str(member["code"]),
            "external_member_id": member["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)

    def test_member_id_garbage_string_with_valid_code_checkin(self):
        member = self.member_with_plan()
        result = services.face_scan(self.conn, {
            "member_id": "abc",
            "external_member_id": member["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)


class ManualBackfillBoundaryTest(_Base):
    """L4: ghi bù đúng mốc giờ vào của lượt đã đóng phải bị chặn."""

    def test_backfill_exactly_at_in_time_blocked(self):
        # Neo ngày hôm qua: 10:00 hôm nay ở New York còn ở tương lai
        # so với cutoff khi suite chạy sáng sớm (lỗi vòng 174).
        day = (TODAY - timedelta(days=1)).isoformat()
        member = self.member_with_plan()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": f"{day} 10:00:00"})
        services.check_out(self.conn, checkin["id"],
                           f"{day} 11:00:00")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {
                "member_id": member["id"],
                "occurred_at": f"{day} 10:00:00"})

    def test_backfill_exactly_at_out_time_allowed(self):
        day = (TODAY - timedelta(days=1)).isoformat()
        member = self.member_with_plan()
        checkin = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": f"{day} 10:00:00"})
        services.check_out(self.conn, checkin["id"],
                           f"{day} 11:00:00")
        created = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": f"{day} 11:00:00"})
        self.assertTrue(
            created["checkin_at"].endswith("11:00:00"), created)


class PlaceholderEventIdTest(_Base):
    """L5: mã sự kiện placeholder không được chống trùng lượt thật."""

    def test_placeholder_event_ids_second_scan_checkouts(self):
        for event_id in ("N/A", "unknown", "na", "-", "0000",
                         "NULL", " 0 "):
            member = self.member_with_plan()
            first = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "event_id": event_id,
                "occurred_at": self.now_text(-40)})
            self.assertEqual(first["action"], "checkin", event_id)
            second = services.face_scan(self.conn, {
                "external_member_id": member["code"],
                "event_id": event_id,
                "occurred_at": self.now_text()})
            self.assertEqual(second["action"], "checkout", event_id)

    def test_placeholder_event_id_helper(self):
        for event_id in ("N/A", "unknown", "na", "-", "0000",
                         "00", "NULL", "none"):
            self.assertEqual(
                services._face_external_event_id(
                    {"event_id": event_id}), "", event_id)
        self.assertEqual(
            services._face_external_event_id({"event_id": "EVT-1"}),
            "EVT-1")

    def test_dahahi_placeholder_event_id_falls_back_to_synthetic(self):
        moment = services._parse_event_datetime(self.now_text(-40))
        got = services._dahahi_event_id(
            {"event_id": "N/A"}, "HV0001", moment, "DEV1")
        self.assertNotIn("N/A", got)
        self.assertTrue(got.startswith("dahahi:DEV1:HV0001:"), got)


class RejectedReasonAtScanTimeTest(_Base):
    """L6: lý do rejected lưu lúc quét là chuẩn; lượt đời cũ chưa có
    lý do không được bịa lý do hết hạn cũ khi hội viên giờ tập được."""

    def test_stored_reason_kept_after_renewal(self):
        member = services.create_member(self.conn, {
            "full_name": "Exp175", "phone": "0900017599"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=60)).isoformat()})
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "rejected", result)
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": TODAY.isoformat()})
        events = services.list_face_events(self.conn, since_id=0)
        mine = [e for e in events if e.get("member_id") == member["id"]]
        self.assertTrue(mine, events)
        self.assertIn("hết hạn", mine[0].get("reason") or "")

    def test_legacy_empty_reason_recomputed_when_still_expired(self):
        member = services.create_member(self.conn, {
            "full_name": "Exp175c", "phone": "0900017597"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=60)).isoformat()})
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id,"
            " result, reason, occurred_at)"
            " VALUES (?, ?, 'rejected', '', CURRENT_TIMESTAMP)",
            (member["id"], member["code"]))
        self.conn.commit()
        events = services.list_face_events(self.conn, since_id=0)
        mine = [e for e in events if e.get("member_id") == member["id"]]
        self.assertTrue(mine, events)
        self.assertIn("hết hạn", mine[0].get("reason") or "")


class FutureOpenCheckinGuardTest(_Base):
    """Guard: lượt mở ngày mai không tính đang trong phòng (vòng 145)."""

    def test_future_open_checkin_tomorrow_scan_checkins_anew(self):
        member = self.member_with_plan()
        tomorrow = TODAY + timedelta(days=1)
        self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, checkin_at)"
            " VALUES (?, 'face', 'accepted', ?)",
            (member["id"], f"{tomorrow.isoformat()} 10:00:00"))
        self.conn.commit()
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)


class MidnightGraceGuardTest(_Base):
    """Guard: ân hạn nửa đêm 30 phút (vòng 145/169)."""

    def test_scan_out_3_minutes_after_midnight_checkouts(self):
        member = self.member_with_plan()
        yesterday = TODAY - timedelta(days=1)
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": f"{yesterday.isoformat()} 23:58:00"})
        self.assertEqual(first["action"], "checkin", first)
        second = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": f"{TODAY.isoformat()} 00:01:00"})
        self.assertEqual(second["action"], "checkout", second)

    def test_stale_open_closed_at_235959_previous_day(self):
        member = self.member_with_plan()
        yesterday = TODAY - timedelta(days=1)
        services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": f"{yesterday.isoformat()} 10:00:00"})
        result = services.face_scan(self.conn, {
            "external_member_id": member["code"],
            "occurred_at": self.now_text()})
        self.assertEqual(result["action"], "checkin", result)
        rows = [c for c in services.list_checkins(self.conn)
                if c["member_id"] == member["id"]]
        self.assertEqual(len(rows), 2, rows)
        self.assertTrue(
            rows[1].get("checkout_at", "").startswith(
                yesterday.isoformat())
            and rows[1]["checkout_at"].endswith("23:59:59"), rows)


if __name__ == "__main__":
    unittest.main()
