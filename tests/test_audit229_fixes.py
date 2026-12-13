"""Vong 229 — thoi gian/mui gio sau lan muoi sau.

A AM/PM dinh lien (10:00PM, 10:00p.m): migration/SePay/JS/ho so doc
  duoc, runtime event/stored tra rac (restart app gio moi hien).
B Gio cham (10.30/10.30.15) + offset cham (+07.00/GMT+07.00):
  migration cat cut 10.30 thanh 10:00, cac duong khac tra rac.
C Hau to IANA (Asia/Bangkok, [Asia/Bangkok], (Asia/Bangkok),
  bracket fold America/New_York -04/-05): moi duong tra rac.
D Ngay ordinal ISO 2026-343/2026343 (thuan + kem gio/offset) nhu
  tuan ISO; SePay tuan ISO kem gio cung tra rong mat khoa chong trung.
E Gio Viet ruoi/kem/phut day du (10 gio ruoi, 11 gio kem 15,
  10h30phut): moi duong tra rac.
F Ngay epoch o cot ngay (valid_date ve ngay/start_date): instant
  epoch doc duoc o cot *_at nhung cot ngay tra rac, ve mat hieu luc.
Kem guard an han 30 phut dung 1800/1801 giay neo hom qua co dinh.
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

DAY = date(2026, 12, 9)


def _stored_utc(text):
    moment = services._stored_moment(text)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else None


def _event_utc(text):
    moment = services._parse_event_datetime(text)
    return (services._moment_instant(moment).strftime("%Y-%m-%d %H:%M:%S")
            if moment else None)


def _wall_utc(day, hour, minute=0, second=0):
    return datetime(day.year, day.month, day.day, hour, minute,
                    second).astimezone(timezone.utc).strftime(
                        "%Y-%m-%d %H:%M:%S")


class GluedAmPm229Test(unittest.TestCase):
    def test_glued_ampm_all_paths(self):
        for text, want in (
                ("2026-12-09 10:00PM", _wall_utc(DAY, 22)),
                ("2026-12-09 10:00pm", _wall_utc(DAY, 22)),
                ("2026-12-09 12:00AM", _wall_utc(DAY, 0)),
                ("2026-12-09 12:00PM", _wall_utc(DAY, 12)),
                ("2026-12-09 10:00p.m", _wall_utc(DAY, 22)),
                ("2026-12-09 10:00 p.m", _wall_utc(DAY, 22)),
                ("09/12/2026 10:00PM", _wall_utc(DAY, 22)),
                ("09/12/2026 10:00pm ICT", "2026-12-09 15:00:00"),
                ("2026-12-09 10:00PM ICT", "2026-12-09 15:00:00")):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), want)
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
        self.assertEqual(
            services._sepay_tx_date("2026-12-09 10:00PM"),
            "2026-12-09 22:00:00")
        self.assertEqual(
            services._sepay_tx_date("2026-12-09 10:00p.m"),
            "2026-12-09 22:00:00")
        moment = services._dahahi_event_time(
            {"date": "2026-12-09", "time": "10:00PM"})
        self.assertEqual(
            services._moment_instant(moment).strftime(
                "%Y-%m-%d %H:%M:%S"), _wall_utc(DAY, 22))

    def test_glued_ampm_guards(self):
        for text in ("2026-12-09 13:00PM", "2026-12-09 10:00XM",
                     "2026-12-09 00:30AM"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(services._stored_moment(text))


class DotTime229Test(unittest.TestCase):
    def test_dot_time_all_paths(self):
        for text, want in (
                ("09.12.2026 10.30.00", _wall_utc(DAY, 10, 30)),
                ("2026-12-09 10.30", _wall_utc(DAY, 10, 30)),
                ("2026-12-09 10.30.15", _wall_utc(DAY, 10, 30, 15)),
                ("09/12/2026 10.30", _wall_utc(DAY, 10, 30)),
                ("2026-12-09 24.00", _wall_utc(DAY + timedelta(days=1), 0)),
                ("2026-12-09 10:00:00+07.00", "2026-12-09 03:00:00"),
                ("2026-12-09 10:00:00 GMT+07.00", "2026-12-09 03:00:00")):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), want)
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
        self.assertEqual(
            services._sepay_tx_date("09.12.2026 10.30.00"),
            "2026-12-09 10:30:00")
        moment = services._dahahi_event_time(
            {"date": "2026-12-09", "time": "10.30"})
        self.assertEqual(
            services._moment_instant(moment).strftime(
                "%Y-%m-%d %H:%M:%S"), _wall_utc(DAY, 10, 30))

    def test_dot_time_guards_and_date_unchanged(self):
        self.assertEqual(services._member_date_value("09.12.2026"), DAY)
        for text in ("2026-12-09 10.99", "2026-12-09 25.00",
                     "2026-12-09 10.30.99", "2026-12-09 24.01"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(
                    _legacy_timestamp(text, local_wall=False))


class IanaZone229Test(unittest.TestCase):
    def test_iana_suffix_bracket_paren_all_paths(self):
        for text, want in (
                ("2026-12-09 10:00:00 Asia/Bangkok",
                 "2026-12-09 03:00:00"),
                ("2026-12-09 10:00:00 Asia/Ho_Chi_Minh",
                 "2026-12-09 03:00:00"),
                ("09/12/2026 10:00:00 Asia/Bangkok",
                 "2026-12-09 03:00:00"),
                ("2026-12-09 10:00:00 Asia/Kathmandu",
                 "2026-12-09 04:15:00"),
                ("2026-12-09T10:00:00+07:00[Asia/Bangkok]",
                 "2026-12-09 03:00:00"),
                ("2026-12-09 10:00:00 (Asia/Bangkok)",
                 "2026-12-09 03:00:00"),
                ("2026-11-01T01:30:00-04:00[America/New_York]",
                 "2026-11-01 05:30:00"),
                ("2026-11-01T01:30:00-05:00[America/New_York]",
                 "2026-11-01 06:30:00")):
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), want)
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)
        for text in ("2026-12-09 10:00:00 Asia/Bangkok",
                     "2026-12-09T10:00:00+07:00[Asia/Bangkok]"):
            self.assertEqual(services._member_date_value(text), DAY)
            self.assertEqual(_legacy_date_value(text), DAY)
        self.assertEqual(
            services._sepay_tx_date(
                "2026-12-09 10:00:00 Asia/Bangkok"),
            "2026-12-09 10:00:00")
        self.assertEqual(
            services._sepay_tx_date(
                "2026-11-01T01:30:00-05:00[America/New_York]"),
            "2026-11-01 13:30:00")

    def test_iana_dst_suffix_when_tzdata_available(self):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("America/New_York")
        except Exception:
            self.skipTest("khong co tzdata tren may nay")
        self.assertEqual(
            _event_utc("2026-12-09 10:00:00 America/New_York"),
            "2026-12-09 15:00:00")
        self.assertEqual(
            _stored_utc("2026-12-09 10:00:00 America/New_York"),
            "2026-12-09 15:00:00")

    def test_iana_guards(self):
        for text in ("2026-12-09 10:00:00 Asia/Foo",
                     "2026-12-09T10:00:00+08:00[Asia/Bangkok]",
                     "2026-12-09 10:00:00 Foo/Bar"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(services._stored_moment(text))
                self.assertIsNone(
                    _legacy_timestamp(text, local_wall=False))
                self.assertEqual(services._sepay_tx_date(text), "")


class OrdinalDate229Test(unittest.TestCase):
    def test_ordinal_pure_and_with_time(self):
        for text in ("2026-343", "2026343"):
            with self.subTest(text=text):
                self.assertEqual(services._safe_parse_date(text), DAY)
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
                self.assertEqual(
                    _stored_utc(text), _wall_utc(DAY, 0))
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False),
                    _wall_utc(DAY, 0))
        # Kem gio: event gio tuong, stored/migration ISO naive = UTC
        # nhu tuan ISO vong 199.
        self.assertEqual(
            _event_utc("2026-343 10:00:00"), _wall_utc(DAY, 10))
        self.assertEqual(
            _stored_utc("2026-343 10:00:00"), "2026-12-09 10:00:00")
        self.assertEqual(
            _legacy_timestamp("2026-343 10:00:00", local_wall=False),
            "2026-12-09 10:00:00")
        self.assertEqual(
            _event_utc("2026-343T10:00:00Z"), "2026-12-09 10:00:00")
        self.assertEqual(
            _stored_utc("2026343T10:00:00+07:00"),
            "2026-12-09 03:00:00")
        self.assertEqual(services._member_date_value(
            "2026-343 10:00:00"), DAY)
        self.assertEqual(_legacy_date_value("2026-343 10:00:00"), DAY)
        self.assertEqual(
            services._sepay_tx_date("2026-343 10:00:00"),
            "2026-12-09 10:00:00")
        self.assertEqual(
            services._sepay_tx_date("2026-W50-3 10:00:00"),
            "2026-12-09 10:00:00")
        self.assertEqual(
            services._safe_parse_date("2024-366"), date(2024, 12, 31))

    def test_ordinal_guards(self):
        for text in ("2026-366", "2026-000", "2026-343x", "2026-367"):
            with self.subTest(text=text):
                self.assertIsNone(services._safe_parse_date(text))
                self.assertIsNone(services._member_date_value(text))
                self.assertIsNone(_legacy_date_value(text))


class VietnameseTime229Test(unittest.TestCase):
    def test_ruoi_kem_phut_all_paths(self):
        for text, hour, minute in (
                ("09/12/2026 10 giờ rưỡi", 10, 30),
                ("09/12/2026 10 gio ruoi", 10, 30),
                ("09/12/2026 10 rưỡi", 10, 30),
                ("09/12/2026 11 giờ kém 15", 10, 45),
                ("09/12/2026 11 gio kem 15 phut", 10, 45),
                ("09/12/2026 11 giờ kém rưỡi", 10, 30),
                ("09/12/2026 10h30phút", 10, 30),
                ("09/12/2026 10h30phut", 10, 30),
                ("09/12/2026 10h30ph", 10, 30),
                ("2026-12-09 10 giờ rưỡi", 10, 30)):
            want = _wall_utc(DAY, hour, minute)
            with self.subTest(text=text):
                self.assertEqual(_event_utc(text), want)
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
        self.assertEqual(
            services._sepay_tx_date("09/12/2026 10 giờ rưỡi"),
            "2026-12-09 10:30:00")

    def test_vietnamese_time_guards(self):
        for text in ("09/12/2026 11 giờ kém 60",
                     "09/12/2026 25 giờ rưỡi",
                     "09/12/2026 10h99phút",
                     "09/12/2026 0 giờ kém 15"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))


class EpochDate229Test(unittest.TestCase):
    def test_epoch_date_columns(self):
        noon_local = datetime(
            DAY.year, DAY.month, DAY.day, 12, 0)
        epoch = int(noon_local.astimezone(timezone.utc).timestamp())
        for value in (epoch, str(epoch), epoch * 1000,
                      str(epoch * 1000), epoch * 1_000_000):
            with self.subTest(value=value):
                self.assertEqual(services._safe_parse_date(value), DAY)
                self.assertEqual(
                    services._member_date_value(value), DAY)
                self.assertEqual(_legacy_date_value(value), DAY)
        self.assertEqual(services._safe_parse_date(20261209), DAY)
        for value in (0, 12345, "0", "123456789"):
            with self.subTest(value=value):
                self.assertIsNone(services._safe_parse_date(value))

    def test_day_ticket_valid_date_epoch_and_ordinal(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = init_db(Path(tmp.name) / "test.db")
        self.addCleanup(conn.close)
        services.update_day_ticket_price(conn, {"price_vnd": 50000})
        ticket = services.sell_day_ticket(conn, {
            "full_name": "Khach Epoch", "phone": "0902000229",
            "method": "cash"})
        today = services.today()
        noon = datetime(today.year, today.month, today.day, 12, 0)
        epoch = int(noon.astimezone(timezone.utc).timestamp())
        for valid in (str(epoch),
                      f"{today.year}-{today.timetuple().tm_yday:03d}"):
            with self.subTest(valid=valid):
                conn.execute(
                    "UPDATE day_tickets SET valid_date = ? WHERE id = ?",
                    (valid, ticket["id"]))
                conn.commit()
                listed = services.list_day_tickets(conn)
                self.assertEqual(
                    [t["id"] for t in listed["today_tickets"]],
                    [ticket["id"]])
                self.assertIsNotNone(services._valid_day_ticket(
                    conn, ticket["member_id"], today))


class GraceAndSync229Test(unittest.TestCase):
    def test_midnight_grace_exact_1800_and_1801(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = init_db(Path(tmp.name) / "test.db")
        self.addCleanup(conn.close)
        member = services.create_member(conn, {
            "full_name": "Khach An Han", "phone": "0902000230"})
        yesterday = services.today() - timedelta(days=1)
        checkin_wall = datetime(
            yesterday.year, yesterday.month, yesterday.day, 23, 58)
        checkin_utc = checkin_wall.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        for seconds, still_open in ((1800, True), (1801, False)):
            with self.subTest(seconds=seconds):
                cursor = conn.execute(
                    "INSERT INTO checkins(member_id, checkin_at,"
                    " checkout_at, source, result)"
                    " VALUES (?, ?, NULL, 'manual', 'accepted')",
                    (member["id"], checkin_utc))
                conn.commit()
                reference = checkin_wall + timedelta(seconds=seconds)
                services.close_stale_open_checkin(
                    conn, member["id"], reference.date(),
                    event_moment=reference)
                row = conn.execute(
                    "SELECT checkout_at FROM checkins WHERE id = ?",
                    (cursor.lastrowid,)).fetchone()
                self.assertEqual(row["checkout_at"] is None, still_open)
                conn.execute(
                    "DELETE FROM checkins WHERE id = ?",
                    (cursor.lastrowid,))
                conn.commit()

    def test_dahahi_sync_moment_variants(self):
        for text, want in (
                ("2026-12-09 10:00PM", datetime(2026, 12, 9, 22, 0)),
                ("2026-12-09 10.30", datetime(2026, 12, 9, 10, 30)),
                ("2026-343 10:00:00", datetime(2026, 12, 9, 10, 0)),
                ("09/12/2026 10 giờ rưỡi",
                 datetime(2026, 12, 9, 10, 30))):
            with self.subTest(text=text):
                self.assertEqual(
                    services._parse_dahahi_sync_moment(text), want)
        moment = services._parse_dahahi_sync_moment(
            "2026-12-09 10:00:00 Asia/Bangkok")
        self.assertEqual(
            services._moment_instant(moment).strftime(
                "%Y-%m-%d %H:%M:%S"), "2026-12-09 03:00:00")


if __name__ == "__main__":
    unittest.main()
