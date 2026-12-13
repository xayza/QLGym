"""Vong 214 — thoi gian/mui gio sau lan muoi lam.

A Ten mui con lai MSK/NPT/ACST/AEDT/NZDT/AKST/HST... SePay da nhan
  vong 212, runtime/ho so/migration/JS chua (NPT +05:45, ACST +09:30).
B Tien to thu trong tuan (Wed,/Wednesday/Wed, Thu Tu/Chu Nhat):
  ho so/SePay tra rac, migration doc ISO+thu thanh UTC con runtime
  doc gio tuong (lech ca mui sau restart).
C Chu thich cuoi khong so (UTC)/(MSK)/(ICT): event/SePay/JS doc gio
  tuong, ho so tra None, migration doc ISO thanh UTC. (GMT+7) co so
  van la rac da khoa vong 169/191.
D SePay 24:00, epoch khoa hoc, offset 1 chu so, slash/compact kem
  offset: runtime da nhan, SePay tra rong mat khoa chong trung.
E Gio Viet "luc 10:00", "10 gio 30 phut", "10h30p": moi duong rac.
F close_all_open_checkins: an han 30 phut tinh theo gio dong cua
  ghi bu (khong theo bay gio), gio dong rac ghi nguyen van vao
  checkout_at.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_date_value, _legacy_timestamp, init_db


def _stored_utc(text):
    moment = services._stored_moment(text)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else None


def _event_utc(text):
    moment = services._parse_event_datetime(text)
    return (services._moment_instant(moment).strftime("%Y-%m-%d %H:%M:%S")
            if moment else None)


class ZoneNames214Test(unittest.TestCase):
    def test_remaining_zone_names_all_paths(self):
        for text, want in (
                ("2026-12-09 10:00:00 MSK", "2026-12-09 07:00:00"),
                ("2026-12-09 10:00:00 TRT", "2026-12-09 07:00:00"),
                ("2026-12-09 10:00:00 EAT", "2026-12-09 07:00:00"),
                ("2026-12-09 10:00:00 SAST", "2026-12-09 08:00:00"),
                ("2026-12-09 10:00:00 WET", "2026-12-09 10:00:00"),
                ("2026-12-09 10:00:00 WEST", "2026-12-09 09:00:00"),
                ("2026-12-09 10:00:00 PKT", "2026-12-09 05:00:00"),
                ("2026-12-09 10:00:00 NPT", "2026-12-09 04:15:00"),
                ("2026-12-09 10:00:00 AWST", "2026-12-09 02:00:00"),
                ("2026-12-09 10:00:00 ACST", "2026-12-09 00:30:00"),
                ("2026-12-09 10:00:00 AEST", "2026-12-09 00:00:00"),
                ("2026-12-09 10:00:00 AEDT", "2026-12-08 23:00:00"),
                ("2026-12-09 10:00:00 NZST", "2026-12-08 22:00:00"),
                ("2026-12-09 10:00:00 NZDT", "2026-12-08 21:00:00"),
                ("2026-12-09 10:00:00 AKST", "2026-12-09 19:00:00"),
                ("2026-12-09 10:00:00 AKDT", "2026-12-09 18:00:00"),
                ("2026-12-09 10:00:00 HST", "2026-12-09 20:00:00"),
                ("09 Dec 2026 10:00:00 MSK", "2026-12-09 07:00:00")):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), want)
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)
                self.assertEqual(
                    services._member_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    _legacy_date_value(text), date(2026, 12, 9))

    def test_dst_name_pair_distinct_and_ambiguous_guard(self):
        self.assertNotEqual(
            _event_utc("2026-11-01 01:10:00 AKDT"),
            _event_utc("2026-11-01 01:10:00 AKST"))
        for zone in ("BST", "IST", "GST", "AST"):
            with self.subTest(zone=zone):
                self.assertIsNone(services._parse_event_datetime(
                    f"2026-12-09 10:00:00 {zone}"))
                self.assertIsNone(services._member_date_value(
                    f"2026-12-09 10:00:00 {zone}"))


class WeekdayPrefix214Test(unittest.TestCase):
    def test_weekday_prefix_wall_all_paths(self):
        # Gio tuong dia phuong: UTC ky vong tinh tu gio tuong 10:00.
        wall_utc = datetime(2026, 12, 9, 10, 0).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for text in (
                "Wed, 2026-12-09 10:00:00",
                "Wednesday, 2026-12-09 10:00:00",
                "Wed 2026-12-09 10:00:00",
                "Wednesday 09 Dec 2026 10:00:00",
                "Wed 09 Dec 2026 10:00:00",
                "Thứ Tư, 09/12/2026 10:00:00",
                "Thu Tu, 09/12/2026 10:00:00",
                "Chủ Nhật, 09/12/2026 10:00:00",
                "T4, 09/12/2026 10:00:00"):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), wall_utc)
                self.assertEqual(_stored_utc(text), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), wall_utc)
                self.assertEqual(
                    services._member_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    _legacy_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    services._sepay_tx_date(text), "2026-12-09 10:00:00")

    def test_weekday_date_only_member_and_guard(self):
        for text in ("Wed, 09 Dec 2026", "Wednesday, December 9, 2026",
                     "Thứ Tư, 09/12/2026"):
            with self.subTest(text=text):
                self.assertEqual(
                    services._member_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    _legacy_date_value(text), date(2026, 12, 9))
                # Chi ngay khong gio: event van khong tu thanh nua dem.
                self.assertIsNone(services._parse_event_datetime(text))


class CommentTail214Test(unittest.TestCase):
    def test_comment_tail_wall_all_paths(self):
        wall_utc = datetime(2026, 12, 9, 10, 0).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for text in ("2026-12-09 10:00:00 (UTC)",
                     "2026-12-09 10:00:00 (MSK)",
                     "09 Dec 2026 10:00:00 (ICT)"):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), wall_utc)
                self.assertEqual(_stored_utc(text), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), wall_utc)
                self.assertEqual(
                    services._member_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    _legacy_date_value(text), date(2026, 12, 9))

    def test_digit_comment_still_garbage_guard(self):
        for text in ("2026-12-09 10:00:00 (GMT+7)",
                     "2026-12-09 10:00:00 (UTC+7)"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(services._member_date_value(text))
                self.assertIsNone(
                    _legacy_timestamp(text, local_wall=False))


class Sepay214Test(unittest.TestCase):
    def test_sepay_midnight_2400(self):
        for text, want in (
                ("2026-12-09 24:00:00", "2026-12-10 00:00:00"),
                ("09/12/2026 24:00:00", "2026-12-10 00:00:00"),
                ("09 Dec 2026 24:00:00", "2026-12-10 00:00:00"),
                ("2026-12-09 24:00:00+07:00", "2026-12-10 00:00:00"),
                ("2026-12-09 24:00 ICT", "2026-12-10 00:00:00"),
                ("2026-12-09 24:00:00Z", "2026-12-10 07:00:00"),
                ("2026-12-09 24:00:00 MSK", "2026-12-10 04:00:00")):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_tx_date(text), want)
        for text in ("2026-12-09 24:00:01", "2026-12-09 24:01:00"):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_tx_date(text), "")

    def test_sepay_epoch_scientific_and_offset_variants(self):
        for text, want in (
                ("1.7653284e9", "2025-12-10 08:00:00"),
                ("1765328400e0", "2025-12-10 08:00:00"),
                ("2026-12-09 10:00:00+7", "2026-12-09 10:00:00"),
                ("09/12/2026 10:00:00+07:00", "2026-12-09 10:00:00"),
                ("09/12/2026 10:00:00 MSK", "2026-12-09 14:00:00"),
                ("20261209T100000+07", "2026-12-09 10:00:00"),
                ("2026/12/09 10:00:00+07:00", "2026-12-09 10:00:00")):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_tx_date(text), want)


class VietnameseTime214Test(unittest.TestCase):
    def test_luc_and_gio_phut_all_paths(self):
        wall_utc = datetime(2026, 12, 9, 10, 30).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for text in (
                "2026-12-09 10 giờ 30 phút",
                "2026-12-09 10 gio 30 phut",
                "09/12/2026 lúc 10:30:00",
                "2026-12-09 lúc 10:30",
                "2026-12-09 10h30p"):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), wall_utc)
                self.assertEqual(_stored_utc(text), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), wall_utc)
                self.assertEqual(
                    services._member_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    _legacy_date_value(text), date(2026, 12, 9))
                self.assertEqual(
                    services._sepay_tx_date(text), "2026-12-09 10:30:00")

    def test_gio_phut_seconds_and_garbage_guard(self):
        moment = services._parse_event_datetime(
            "2026-12-09 10 giờ 30 phút 15 giây")
        self.assertEqual(moment.strftime("%H:%M:%S"), "10:30:15")
        self.assertIsNone(services._parse_event_datetime(
            "2026-12-09 25 giờ 30 phút"))
        self.assertIsNone(services._parse_event_datetime(
            "2026-12-09 10 giờ 99 phút"))


class CloseAllGrace214Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(str(Path(self.tmp.name) / "audit214.db"))
        self.member = services.create_member(
            self.conn, {"full_name": "An Han", "phone": "0900000214"})
        # Neo co dinh hai ngay truoc/hom qua: khong phu thuoc gio chay.
        self.day_before = date.today() - timedelta(days=2)
        self.yesterday = date.today() - timedelta(days=1)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _open_checkin(self, local_text):
        utc = services._to_utc_text(local_text)
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, source, result, checkin_at)"
            " VALUES (?, 'manual', 'accepted', ?)",
            (self.member["id"], utc))
        self.conn.commit()
        return int(cur.lastrowid)

    def _checkout_local(self, checkin_id):
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (checkin_id,)).fetchone()
        return services._to_local_text(row[0]) if row[0] else None

    def test_grace_uses_closing_time_not_now(self):
        checkin_id = self._open_checkin(
            f"{self.day_before.isoformat()} 23:58:00")
        result = services.close_all_open_checkins(
            self.conn,
            checkout_at=f"{self.yesterday.isoformat()} 00:10:00")
        self.assertEqual(result["closed"], 1)
        self.assertEqual(
            self._checkout_local(checkin_id),
            f"{self.yesterday.isoformat()} 00:10:00")

    def test_grace_exactly_30_minutes_and_stale_guard(self):
        checkin_id = self._open_checkin(
            f"{self.day_before.isoformat()} 23:40:00")
        services.close_all_open_checkins(
            self.conn,
            checkout_at=f"{self.yesterday.isoformat()} 00:10:00")
        self.assertEqual(
            self._checkout_local(checkin_id),
            f"{self.yesterday.isoformat()} 00:10:00")

    def test_stale_over_30_minutes_closes_end_of_day_guard(self):
        checkin_id = self._open_checkin(
            f"{self.day_before.isoformat()} 23:39:59")
        services.close_all_open_checkins(
            self.conn,
            checkout_at=f"{self.yesterday.isoformat()} 00:10:00")
        self.assertEqual(
            self._checkout_local(checkin_id),
            f"{self.day_before.isoformat()} 23:59:59")

    def test_garbage_closing_time_rejected_not_written(self):
        checkin_id = self._open_checkin(
            f"{self.yesterday.isoformat()} 10:00:00")
        with self.assertRaises(services.GymError):
            services.close_all_open_checkins(
                self.conn, checkout_at="garbage")
        self.assertIsNone(self._checkout_local(checkin_id))


if __name__ == "__main__":
    unittest.main()
