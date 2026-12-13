"""Vong 199 — thoi gian/mui gio sau lan muoi bon.

T1 ISO gio/phut/giay 1 chu so: runtime _stored_moment doc gio tuong
   (lech 7 tieng) con migration doc UTC; SePay phut/giay 1 chu so rong.
T2 Gio rut gon chi-gio / compact dinh kem offset 2 chu so: migration
   doc duoc, runtime/event/schedule khong; gio tach rieng DAHAHI "10"
   bi %H%M an thanh 01:00, "930"/"100" thanh gio sai.
T3 Ngay thu tu (9th Dec / Dec 9th) va ten thang gach noi/cheo
   (09-Dec-2026, 09/Dec/2026): SePay da nhan tu vong 197, duong
   quet/ho so/migration/JS chua.
T4 Ten mui EST/EDT/JST/WIB/CEST...: SePay da nhan (182/197), duong
   quet/ho so/migration/JS chua; BST/IST mo ho van la rac.
T5 Gio kieu Viet 10h30/22h00/10h30p15 va a.m./p.m. chua duong nao nhan.
T6 Tuan ISO 2026-W50-3: migration doc nua dem UTC, runtime khong doc;
   tuan+gio runtime doc UTC con migration khong doc.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_date_value, _legacy_timestamp, init_db

DAY = date(2026, 12, 9)


def _utc(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _stored_utc(text):
    moment = services._stored_moment(text)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else None


def _local_midnight_utc(day):
    return datetime(day.year, day.month, day.day).astimezone(
        timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit199.db"
        self.conn = init_db(str(self.db_path))

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()


class SingleDigitIsoTest(unittest.TestCase):
    def test_stored_matches_migration_utc(self):
        for text, want in (
                ("2026-12-09 0:00:00", "2026-12-09 00:00:00"),
                ("2026-12-09 10:0:00", "2026-12-09 10:00:00"),
                ("2026-12-09 10:00:0", "2026-12-09 10:00:00"),
                ("2026-12-9 0:0:0", "2026-12-09 00:00:00"),
                ("2026-12-09T9:5:3", "2026-12-09 09:05:03")):
            with self.subTest(text=text):
                self.assertEqual(_stored_utc(text), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want)

    def test_event_wall_single_digit(self):
        moment = services._parse_event_datetime("2026-12-09 9:5:3")
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-09 09:05:03")

    def test_sepay_single_digit_minute_second(self):
        self.assertEqual(
            services._sepay_tx_date("2026-12-09 21:0:0"),
            "2026-12-09 21:00:00")
        self.assertEqual(
            services._sepay_tx_date("09/12/2026 21:5:3"),
            "2026-12-09 21:05:03")
        self.assertEqual(
            services._sepay_tx_date("2026-12-09t21:00:00z"),
            "2026-12-10 04:00:00")


class HourOnlyTest(unittest.TestCase):
    def test_event_hour_only_wall(self):
        for text in ("2026-12-09 22", "2026-12-09T22", "09/12/2026 22",
                     "09 Dec 2026 22", "09 tháng 12 năm 2026 22"):
            with self.subTest(text=text):
                moment = services._parse_event_datetime(text)
                self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                                 "2026-12-09 22:00:00")

    def test_stored_hour_only_matches_migration(self):
        # ISO naive chi-gio la UTC nhu ISO day du; ten thang chi-gio la
        # gio tuong dia phuong nhu ten thang day du.
        self.assertEqual(_stored_utc("2026-12-09 22"),
                         "2026-12-09 22:00:00")
        self.assertEqual(
            _legacy_timestamp("2026-12-09 22", local_wall=False),
            "2026-12-09 22:00:00")
        wall_utc = datetime(2026, 12, 9, 22).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(_stored_utc("09 Dec 2026 22"), wall_utc)
        self.assertEqual(
            _legacy_timestamp("09 Dec 2026 22", local_wall=False), wall_utc)
        self.assertEqual(
            _legacy_timestamp("09 Dec 2026 22", local_wall=True),
            "2026-12-09 22:00:00")

    def test_hour_only_offset_and_compact_offset(self):
        moment = services._parse_event_datetime("2026-12-09 10Z")
        self.assertEqual(_utc(moment), "2026-12-09 10:00:00")
        self.assertEqual(_stored_utc("2026-12-09 10Z"),
                         "2026-12-09 10:00:00")
        moment = services._parse_event_datetime("20261209T100000+07")
        self.assertEqual(_utc(moment), "2026-12-09 03:00:00")
        self.assertEqual(_stored_utc("20261209T100000+07"),
                         "2026-12-09 03:00:00")
        moment = services._parse_event_datetime("20261209T10")
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-09 10:00:00")

    def test_member_legacy_date_hour_only(self):
        for text in ("2026-12-09 22", "09 Dec 2026 22",
                     "2026-12-09 10Z", "2026-12-09 25"):
            with self.subTest(text=text):
                want = None if text.endswith("25") else DAY
                self.assertEqual(services._member_date_value(text), want)
                self.assertEqual(_legacy_date_value(text), want)

    def test_dahahi_split_hour_only(self):
        for time_text, want in (("10", "2026-12-09 10:00:00"),
                                ("22", "2026-12-09 22:00:00"),
                                ("9", "2026-12-09 09:00:00"),
                                ("10 PM", "2026-12-09 22:00:00")):
            with self.subTest(time=time_text):
                moment = services._dahahi_event_time(
                    {"date": "2026-12-09", "time": time_text})
                self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"), want)
        for time_text in ("930", "100", "12345", "25"):
            with self.subTest(time=time_text):
                self.assertIsNone(services._dahahi_event_time(
                    {"date": "2026-12-09", "time": time_text}))

    def test_dash_time_garbage_stays_none(self):
        # Gio gach noi rac khong bi nhanh offset an thanh gio that.
        self.assertIsNone(services._parse_event_datetime(
            "09-12-2026 10-00-00"))
        self.assertEqual(
            _legacy_date_value("2026-W50-3 10:00:00"), DAY)
        self.assertEqual(
            _legacy_date_value("20261209T100000+07"), DAY)

    def test_schedule_and_sepay_hour_only(self):
        self.assertEqual(
            services._canonical_schedule_text("2026-12-09 22"),
            "2026-12-09 22:00:00")
        self.assertEqual(services._sepay_tx_date("2026-12-09 21"),
                         "2026-12-09 21:00:00")


class OrdinalMonthTest(unittest.TestCase):
    def test_date_values(self):
        for text in ("9th December 2026", "December 9th, 2026",
                     "9th Dec 2026", "Dec 9th, 2026", "09-Dec-2026",
                     "09/Dec/2026", "2026-Dec-09", "Dec-09-2026",
                     "09.Dec.2026", "09 Dec, 2026"):
            with self.subTest(text=text):
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
                self.assertEqual(services.parse_date(text), DAY)

    def test_event_and_migration(self):
        wall_utc = datetime(2026, 12, 9, 10).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for text in ("9th Dec 2026 10:00:00", "Dec 9th, 2026 10:00:00",
                     "09-Dec-2026 10:00:00", "09/Dec/2026 10:00:00"):
            with self.subTest(text=text):
                moment = services._parse_event_datetime(text)
                self.assertEqual(_utc(moment), wall_utc)
                self.assertEqual(_stored_utc(text), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=True),
                    "2026-12-09 10:00:00")

    def test_ordinal_garbage(self):
        for text in ("9x Dec 2026", "09-Foo-2026", "32nd Dec 2026"):
            with self.subTest(text=text):
                self.assertIsNone(services._member_date_value(text))
                self.assertIsNone(_legacy_date_value(text))


class ZoneAbbreviationTest(unittest.TestCase):
    def test_event_zones(self):
        for text, want_utc in (
                ("09 Dec 2026 10:00:00 EST", "2026-12-09 15:00:00"),
                ("09 Dec 2026 10:00:00 EDT", "2026-12-09 14:00:00"),
                ("09 Dec 2026 10:00:00 PST", "2026-12-09 18:00:00"),
                ("2026-12-09 10:00:00 JST", "2026-12-09 01:00:00"),
                ("2026-12-09 10:00:00 WIB", "2026-12-09 03:00:00"),
                ("2026-12-09 10:00:00 CEST", "2026-12-09 08:00:00"),
                ("Wed, 09 Dec 2026 10:00:00 EST", "2026-12-09 15:00:00")):
            with self.subTest(text=text):
                moment = services._parse_event_datetime(text)
                self.assertEqual(_utc(moment), want_utc)
                self.assertEqual(_stored_utc(text), want_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), want_utc)

    def test_date_values_zones(self):
        for text in ("09 Dec 2026 10:00 EST", "2026-12-09 10:00 JST"):
            with self.subTest(text=text):
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)

    def test_ambiguous_zones_stay_garbage(self):
        for text in ("09 Dec 2026 10:00:00 BST",
                     "09 Dec 2026 10:00:00 IST",
                     "09 Dec 2026 10:00:00 CUT"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(
                    _legacy_timestamp(text, local_wall=False))


class VietnameseTimeTest(unittest.TestCase):
    def test_event_h_notation(self):
        for text, want in (("2026-12-09 10h30", "2026-12-09 10:30:00"),
                           ("09/12/2026 22h00", "2026-12-09 22:00:00"),
                           ("2026-12-09 10h30p15", "2026-12-09 10:30:15"),
                           ("2026-12-09 10h", "2026-12-09 10:00:00"),
                           ("09 Dec 2026 10h30", "2026-12-09 10:30:00")):
            with self.subTest(text=text):
                moment = services._parse_event_datetime(text)
                self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"), want)
                wall_utc = datetime.strptime(
                    want, "%Y-%m-%d %H:%M:%S").astimezone(
                        timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                self.assertEqual(_stored_utc(text), wall_utc)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=False), wall_utc)
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)

    def test_event_meridiem_dots(self):
        for text, want in (("2026-12-09 10:00 a.m.", "2026-12-09 10:00:00"),
                           ("2026-12-09 10:00 p.m.", "2026-12-09 22:00:00"),
                           ("2026-12-09 10:00 PM.", "2026-12-09 22:00:00")):
            with self.subTest(text=text):
                moment = services._parse_event_datetime(text)
                self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"), want)
                self.assertEqual(
                    _legacy_timestamp(text, local_wall=True), want)
                self.assertEqual(services._member_date_value(text), DAY)

    def test_dahahi_split_vietnamese_time(self):
        for time_text, want in (("10h30", "2026-12-09 10:30:00"),
                                ("22h", "2026-12-09 22:00:00"),
                                ("10:00 p.m.", "2026-12-09 22:00:00"),
                                ("10:00 EST", None)):
            with self.subTest(time=time_text):
                moment = services._dahahi_event_time(
                    {"date": "2026-12-09", "time": time_text})
                if want is None:
                    # Gio tach rieng kem mui EST: 10:00 EST = 15:00 UTC,
                    # doi ve gio tuong dia phuong.
                    want_local = datetime(
                        2026, 12, 9, 15, tzinfo=timezone.utc).astimezone(
                        ).strftime("%Y-%m-%d %H:%M:%S")
                    self.assertEqual(
                        moment.strftime("%Y-%m-%d %H:%M:%S"), want_local)
                else:
                    self.assertEqual(
                        moment.strftime("%Y-%m-%d %H:%M:%S"), want)

    def test_sepay_vietnamese_time(self):
        self.assertEqual(services._sepay_tx_date("2026-12-09 21h00"),
                         "2026-12-09 21:00:00")
        self.assertEqual(services._sepay_tx_date("2026-12-09 9:00 p.m."),
                         "2026-12-09 21:00:00")

    def test_h_notation_garbage(self):
        for text in ("2026-12-09 25h00", "2026-12-09 10h99",
                     "2026-12-09 13:00 p.m."):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))
                self.assertIsNone(
                    _legacy_timestamp(text, local_wall=False))


class IsoWeekTest(unittest.TestCase):
    def test_week_date_values(self):
        for text in ("2026-W50-3", "2026W503"):
            with self.subTest(text=text):
                self.assertEqual(services._member_date_value(text), DAY)
                self.assertEqual(_legacy_date_value(text), DAY)
                self.assertEqual(services.parse_date(text), DAY)

    def test_week_pure_local_midnight(self):
        want = _local_midnight_utc(DAY)
        self.assertEqual(_stored_utc("2026-W50-3"), want)
        self.assertEqual(
            _legacy_timestamp("2026-W50-3", local_wall=False), want)
        self.assertEqual(
            _legacy_timestamp("2026-W50-3", local_wall=True),
            "2026-12-09 00:00:00")

    def test_week_datetime_matches(self):
        self.assertEqual(_stored_utc("2026-W50-3 10:00:00"),
                         "2026-12-09 10:00:00")
        self.assertEqual(
            _legacy_timestamp("2026-W50-3 10:00:00", local_wall=False),
            "2026-12-09 10:00:00")
        moment = services._parse_event_datetime("2026-W50-3 10:00:00")
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-09 10:00:00")
        self.assertEqual(
            services._canonical_schedule_text("2026-W50-3 10:00:00"),
            "2026-12-09 10:00:00")


class RealPathTest(_Base):
    def test_member_birth_ordinal_and_expense_h_time(self):
        member = services.create_member(self.conn, {
            "full_name": "Probe199", "phone": "0900019901",
            "birth_date": "9th Dec 1990"})
        self.assertEqual(member["birth_date"], "1990-12-09")
        self.conn.execute(
            "INSERT INTO expenses (spent_on, category, amount_vnd, note)"
            " VALUES (?,?,?,?)",
            ("2026-12-09 10h30", "Test", 100000, "probe"))
        self.conn.commit()
        rep = services.report_summary(self.conn, "2026-12-09", "2026-12-09")
        self.assertEqual(rep["expenses_vnd"], 100000)

    def test_legacy_rows_survive_reopen_same_instant(self):
        self.conn.execute(
            "INSERT INTO members (code, full_name, phone, created_at)"
            " VALUES (?,?,?,?)",
            ("HV0001", "Probe", "0900000001", "2026-W50-3"))
        self.conn.execute(
            "INSERT INTO expenses (spent_on, category, amount_vnd, note)"
            " VALUES (?,?,?,?)",
            ("09-Dec-2026", "Test", 50000, "probe"))
        self.conn.commit()
        before = services.report_summary(
            self.conn, "2026-12-09", "2026-12-09")
        self.assertEqual(before["new_members"], 1)
        self.assertEqual(before["expenses_vnd"], 50000)
        self.conn.close()
        self.conn = init_db(str(self.db_path))
        after = services.report_summary(
            self.conn, "2026-12-09", "2026-12-09")
        self.assertEqual(after["new_members"], 1)
        self.assertEqual(after["expenses_vnd"], 50000)


if __name__ == "__main__":
    unittest.main()
