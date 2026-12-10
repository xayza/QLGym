"""Vòng 26: quét mặt/điểm danh/DAHAHI sâu.

- occurred_at rác/tương lai/offset múi giờ: không lưu nguyên văn vào
  face_events (poll xếp rác lên đầu mãi), offset +00:00/Z không lệch 7h.
- Lý do rejected lưu tại thời điểm quét, không tính lại lúc poll
  (đổi gói/gia hạn xong lý do cũ biến thành "hết hạn" sai).
- Payload lạ (member_id/device_id/match_score/identifier sai kiểu,
  chuỗi khổng lồ, avatar javascript:) không vỡ quét, không phình DB/poll.
- external_event_id trùng khác người không nuốt lượt quét người sau;
  lượt vào/ra cùng giây khác direction không bị chống trùng nuốt.
- DAHAHI: vào hôm qua quên ra, hôm nay vào lại là check-in mới
  (đóng lượt cũ cuối ngày hôm qua), ân hạn 23:58->00:01 vẫn check-out;
  JSON lạ không báo đồng bộ thành công giả; total nhiều trang lấy đủ.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db, persist_face_image


class Audit26Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test26.db"
        self.conn = init_db(self.db_path)
        self._phone = 0
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12}
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, backdate_days=0):
        self._phone += 1
        member = services.create_member(
            self.conn,
            {"full_name": "Hội Viên", "phone": f"09010026{self._phone:02d}"},
        )
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": self.plan["id"], "promotion_id": None},
        )
        if backdate_days:
            start = (datetime.now() - timedelta(days=backdate_days)).date().isoformat()
            self.conn.execute(
                "UPDATE subscriptions SET start_date = ? WHERE id = ?", (start, sub["id"])
            )
            self.conn.commit()
        return services.get_member(self.conn, member["id"]), sub

    def events(self, member_id):
        return [
            tuple(row)
            for row in self.conn.execute(
                "SELECT occurred_at, result FROM face_events WHERE member_id = ? ORDER BY id",
                (member_id,),
            ).fetchall()
        ]


class OccurredAtTest(Audit26Base):
    def test_garbage_and_future_occurred_at_not_stored_verbatim(self):
        for occurred in ("không phải giờ", ["2026-01-01"], {"t": 1}, True,
                         (datetime.now() + timedelta(days=365)).strftime("%Y-%m-%d %H:%M:%S"),
                         "99999999999999999"):
            member, _ = self.member()
            result = services.face_scan(
                self.conn, {"external_member_id": member["code"], "occurred_at": occurred}
            )
            self.assertEqual(result["action"], "checkin", occurred)
            stored = self.events(member["id"])[0][0]
            parsed = datetime.strptime(stored, "%Y-%m-%d %H:%M:%S")
            self.assertLessEqual(parsed, datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10), occurred)

    def test_offset_occurred_at_honored(self):
        member, _ = self.member()
        moment_utc = datetime.now(timezone.utc).replace(tzinfo=None).replace(microsecond=0)
        services.face_scan(
            self.conn,
            {"external_member_id": member["code"],
             "occurred_at": moment_utc.strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        stored = self.events(member["id"])[0][0]
        self.assertEqual(stored, moment_utc.strftime("%Y-%m-%d %H:%M:%S"))

    def test_parse_event_datetime_rejects_bool_and_huge(self):
        for value in (True, False, float("nan"), float("inf"), 99999999999999999,
                      "99999999999999999", {"x": 1}, [1]):
            self.assertIsNone(services._parse_event_datetime(value), value)

    def test_dahahi_future_checkout_rejected(self):
        member, _ = self.member(backdate_days=10)
        past = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        services.import_dahahi_records(
            self.conn, [{"code": member["code"], "attenTime": past, "id": "FUT1"}]
        )
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        summary = services.import_dahahi_records(
            self.conn,
            [{"code": member["code"], "attenTime": future, "id": "FUT2", "direction": "out"}],
        )
        self.assertEqual(summary["checkout"], 0)
        self.assertEqual(summary["rejected"], 1)
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL",
            (member["id"],),
        ).fetchone()[0]
        self.assertEqual(open_rows, 1)


class RejectedReasonTest(Audit26Base):
    def test_direction_checkout_reason_stored_not_recomputed(self):
        member, _ = self.member()
        result = services.face_scan(
            self.conn, {"external_member_id": member["code"], "direction": "checkout"}
        )
        self.assertEqual(result["action"], "rejected")
        events = [e for e in services.list_face_events(self.conn)
                  if e.get("member_id") == member["id"]]
        self.assertEqual(events[0]["reason"], "Hội viên chưa check-in, không check-out được")

    def test_rejected_reason_survives_renewal(self):
        member, sub = self.member()
        yesterday = (datetime.now() - timedelta(days=1)).date().isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?", (yesterday, sub["id"])
        )
        self.conn.commit()
        services.face_scan(self.conn, {"external_member_id": member["code"]})
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": self.plan["id"], "promotion_id": None},
        )
        events = [e for e in services.list_face_events(self.conn)
                  if e.get("member_id") == member["id"] and e["result"] == "rejected"]
        self.assertEqual(events[0]["reason"], f"Gói đã hết hạn ngày {yesterday}")


class WeirdPayloadTest(Audit26Base):
    def test_member_id_wrong_types_rejected_not_crash(self):
        member, _ = self.member()
        for bad in ("abc", [member["id"]], member["id"] + 0.5, True):
            result = services.face_scan(self.conn, {"member_id": bad})
            self.assertEqual(result["action"], "rejected", bad)
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]
        self.assertEqual(open_rows, 0)

    def test_device_and_score_garbage_do_not_break_scan(self):
        member, _ = self.member()
        result = services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "device_id": "xyz",
             "match_score": "abc"},
        )
        self.assertEqual(result["action"], "checkin")
        row = self.conn.execute(
            "SELECT device_id, match_score FROM face_events WHERE member_id = ?",
            (member["id"],),
        ).fetchone()
        self.assertIsNone(row[0])
        self.assertIsNone(row[1])

    def test_huge_identifier_and_payload_capped(self):
        member, _ = self.member()
        services.face_scan(self.conn, {"external_member_id": "X" * 100000})
        services.face_scan(
            self.conn, {"external_member_id": member["code"], "blob": "A" * 2000000}
        )
        max_id_len, max_raw = self.conn.execute(
            "SELECT MAX(LENGTH(external_member_id)), MAX(LENGTH(raw_payload)) FROM face_events"
        ).fetchone()
        self.assertLessEqual(max_id_len, 128)
        self.assertLess(max_raw, 100000)
        self.assertLess(len(str(services.list_face_events(self.conn, limit=5))), 100000)

    def test_avatar_non_http_scheme_dropped(self):
        member, _ = self.member()
        services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "avatar": "javascript:alert(1)"},
        )
        self.assertFalse(services.get_member(self.conn, member["id"])["avatar_path"])
        self.assertEqual(persist_face_image("javascript:alert(1)", Path(self.tmp.name)), "")
        self.assertEqual(
            persist_face_image("https://example.com/face.jpg", Path(self.tmp.name)),
            "https://example.com/face.jpg",
        )
        self.assertEqual(
            persist_face_image("/faces/abc.jpg", Path(self.tmp.name)), "/faces/abc.jpg"
        )

    def test_list_face_events_bad_since_id(self):
        member, _ = self.member()
        services.face_scan(self.conn, {"external_member_id": member["code"]})
        self.assertTrue(services.list_face_events(self.conn, since_id="abc"))
        self.assertTrue(services.list_face_events(self.conn, since_id=-5))


class EventIdCollisionTest(Audit26Base):
    def test_same_event_id_different_person_both_processed(self):
        first, _ = self.member()
        second, _ = self.member()
        services.face_scan(
            self.conn, {"external_member_id": first["code"], "external_event_id": "EV1"}
        )
        result = services.face_scan(
            self.conn, {"external_member_id": second["code"], "external_event_id": "EV1"}
        )
        self.assertEqual(result["action"], "checkin")
        self.assertEqual(result["member"]["id"], second["id"])
        # Gửi lại của người thứ hai vẫn chống trùng đúng người đó.
        retry = services.face_scan(
            self.conn, {"external_member_id": second["code"], "external_event_id": "EV1"}
        )
        self.assertEqual(retry["action"], "duplicate")
        self.assertEqual(retry["member"]["id"], second["id"])
        events = services.list_face_events(self.conn, since_id=0)
        self.assertEqual(
            len([e for e in events if e.get("member_id") == second["id"]]), 1
        )

    def test_dahahi_same_id_different_person_both_processed(self):
        first, _ = self.member(backdate_days=10)
        second, _ = self.member(backdate_days=10)
        past = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        services.import_dahahi_records(
            self.conn, [{"code": first["code"], "attenTime": past, "id": "DUP1"}]
        )
        summary = services.import_dahahi_records(
            self.conn, [{"code": second["code"], "attenTime": past, "id": "DUP1"}]
        )
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["skipped"], 0)

    def test_dahahi_in_out_same_second_no_id(self):
        member, _ = self.member(backdate_days=10)
        past = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        summary = services.import_dahahi_records(
            self.conn,
            [
                {"code": member["code"], "attenTime": past, "direction": "in"},
                {"code": member["code"], "attenTime": past, "direction": "out"},
            ],
        )
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["checkout"], 1)

    def test_face_scan_same_occurred_opposite_direction_processed(self):
        member, _ = self.member()
        # 1 phút trước (không phải 1 giờ): chạy lúc 00:13 thì 1 giờ trước
        # là hôm qua, lượt mở bị coi quên check-out quá ân hạn (vòng 34).
        occurred = (datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        first = services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "occurred_at": occurred,
             "direction": "in"},
        )
        self.assertEqual(first["action"], "checkin")
        self.conn.execute(
            "UPDATE checkins SET checkin_at = datetime('now', '-2 minutes') WHERE member_id = ?",
            (member["id"],),
        )
        self.conn.commit()
        second = services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "occurred_at": occurred,
             "direction": "out"},
        )
        self.assertEqual(second["action"], "checkout")


class DahahiStaleAndSyncTest(Audit26Base):
    def test_yesterday_in_today_in_is_new_checkin(self):
        member, _ = self.member(backdate_days=10)
        now = datetime.now()
        yesterday = (now - timedelta(days=1)).replace(hour=18, minute=0, second=0)
        today_in = now.replace(hour=9, minute=0, second=0) if now.hour > 9 else now
        services.import_dahahi_records(
            self.conn,
            [{"code": member["code"],
              "attenTime": yesterday.strftime("%Y-%m-%d %H:%M:%S"), "id": "S1"}],
        )
        summary = services.import_dahahi_records(
            self.conn,
            [{"code": member["code"],
              "attenTime": today_in.strftime("%Y-%m-%d %H:%M:%S"), "id": "S2"}],
        )
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["checkout"], 0)
        rows = self.conn.execute(
            "SELECT checkout_at, note FROM checkins WHERE member_id = ? ORDER BY id",
            (member["id"],),
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[0][0])
        self.assertIn("quên check-out", rows[0][1])
        self.assertIsNone(rows[1][0])

    def test_grace_2358_to_0001_still_checkout(self):
        member, _ = self.member(backdate_days=10)
        now = datetime.now()
        in_at = (now - timedelta(days=1)).replace(hour=23, minute=58, second=0)
        out_at = now.replace(hour=0, minute=1, second=0)
        summary = services.import_dahahi_records(
            self.conn,
            [
                {"code": member["code"],
                 "attenTime": in_at.strftime("%Y-%m-%d %H:%M:%S"), "id": "G1"},
                {"code": member["code"],
                 "attenTime": out_at.strftime("%Y-%m-%d %H:%M:%S"), "id": "G2"},
            ],
        )
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["checkout"], 1)

    def _settings(self):
        services.update_dahahi_settings(
            self.conn,
            {"domain": "https://dahahi.example", "secret_key": "s", "device_code": "D1"},
        )

    def test_sync_unrecognized_json_not_false_success(self):
        self._settings()
        for payload in ("hello", None, 42, {"data": "x"}):
            with self.assertRaises(services.GymError, msg=repr(payload)):
                services.sync_dahahi(self.conn, fetcher=lambda u, h, p, v=payload: v)

    def test_sync_single_record_dict_imported(self):
        self._settings()
        member, _ = self.member(backdate_days=10)
        past = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: {"code": member["code"], "attenTime": past, "id": "ONE1"},
        )
        self.assertEqual(result["checkin"], 1)

    def test_sync_pagination_fetches_all_pages(self):
        self._settings()
        member, _ = self.member(backdate_days=10)
        base = datetime.now() - timedelta(hours=3)
        records = [
            {"code": member["code"],
             "attenTime": (base + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
             "id": f"PG{i}"}
            for i in range(3)
        ]

        def fetcher(url, headers, params):
            page = int(params.get("page", 1))
            return {"data": records[page - 1:page], "total": 3, "page": page}

        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["checkin"], 2)
        self.assertEqual(result["checkout"], 1)


if __name__ == "__main__":
    unittest.main()
