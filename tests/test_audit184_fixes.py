"""Vong ra soat 184 — thoi gian sau lan muoi hai.

A1 Hau to GMT kem offset so / vung UT tran trong _member_date_value
    va _legacy_date_value: "10 Dec 2026 10:00 GMT+7" / "GMT+7:30" /
    "UT" / "GMT+7:30:15" / "UTC+7:30:15" / ngay Viet kem "GMT+7" deu
    tra None nen ngay sinh/ngay do/ngay chi/ky bao cao/ngay bat dau
    goi dang do mat khoi ho so/bao cao, trong khi _parse_event_datetime
    va JS legacyDateTimeText da doc duoc. Nay nhan du, offset rac
    (GMT+24:00/GMT+7:60, 25:00, 13:00 PM) van la None.
A2 _parse_event_datetime: offset kem giay (GMT+7:30:15) va khoang
    trang giua ten mui voi offset (GMT +7) roi xuong nhanh offset so
    cuoi chuoi, phan ten mui con lai bi de quy doi UTC ve gio dia
    phuong roi moi ap offset nen instant lech ca mui (10:00 GMT+7:30:15
    thanh 09:29:45 UTC thay vi 02:29:45 UTC). Nay nhanh ten mui nhan
    giay offset va khoang trang, giu giay trong delta.
A3 _legacy_timestamp (migration): cung hai dang tren tra None nen mo
    lai app gio luot vao/tien lech voi luc app dang chay. Nay nhan du,
    giu giay khi rebuild ve offset so.
A4 _sepay_tx_date: ISO kem GMT/UTC+offset ("2026-12-10 21:00:00
    GMT+7:30") tra rong trong khi nhanh ten thang da nhan, cung giao
    dich qua poll (ten thang) va webhook (ISO) thanh hai ghi chu khac
    nhau; chu thich cuoi RFC 2822 ("+0000 (UTC)", "(UTC)") khong duoc
    bo nhu _parse_event_datetime vong 169. Nay nhan du; chu thich mang
    so ("(GMT+7)") van la rac.
A5 Duong that: parse_date / dang ky goi / chi phi / bao cao / hoi vien
    moi ngay thuan ten thang sau mo lai DB.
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

DAY = date(2026, 12, 10)


def _utc(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit184.db"
        self.conn = init_db(str(self.db_path))

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()


class DateValueZoneTest(unittest.TestCase):
    def test_member_date_value_named_zone_offset(self):
        for text in (
                "10 Dec 2026 10:00 GMT+7",
                "10 Dec 2026 10:00 GMT+7:30",
                "10 Dec 2026 10:00 UT",
                "10 Dec 2026 10:00 GMT+7:30:15",
                "10 Dec 2026 10:00 UTC+7:30:15",
                "10 tháng 12 năm 2026 10:00 GMT+7",
                "10 Dec 2026 10:00 UTC+7",
                "10 Dec 2026 10:00 ICT",
                "10 Dec 2026 10:00 GMT",
                "10 Dec 2026 10:00 UTC",
                "10 Dec 2026 10:00 +07:30"):
            with self.subTest(text=text):
                self.assertEqual(services._member_date_value(text), DAY)

    def test_member_date_value_named_zone_garbage(self):
        for text in (
                "10 Dec 2026 10:00 GMT+24:00",
                "10 Dec 2026 10:00 GMT+7:60",
                "10 Dec 2026 25:00 GMT+7",
                "10 Dec 2026 13:00 PM GMT+7",
                "10 Dec 2026 10:00 CUT"):
            with self.subTest(text=text):
                self.assertIsNone(services._member_date_value(text))

    def test_legacy_date_value_named_zone_offset(self):
        for text in (
                "10 Dec 2026 10:00 GMT+7",
                "10 Dec 2026 10:00 GMT+7:30",
                "10 Dec 2026 10:00 UT",
                "10 Dec 2026 10:00 UTC+7"):
            with self.subTest(text=text):
                self.assertEqual(_legacy_date_value(text), DAY)
        self.assertIsNone(_legacy_date_value("10 Dec 2026 10:00 GMT+24:00"))

    def test_date_value_midnight_24_is_wall_date(self):
        # "09 Dec 2026 24:00" la nua dem cuoi ngay 09/12: ngay trich ra
        # la ngay tuong nhu da viet, giong 24:00 o duong gio su kien
        # doi ve 00:00 hom sau chi ap dung cho instant, khong phai date.
        self.assertEqual(
            services._member_date_value("09 Dec 2026 24:00"), date(2026, 12, 9))
        self.assertEqual(
            _legacy_date_value("09 Dec 2026 24:00"), date(2026, 12, 9))


class ParseEventZoneTest(unittest.TestCase):
    def test_named_zone_offset_with_seconds(self):
        moment = services._parse_event_datetime(
            "10 Dec 2026 10:00:00 GMT+7:30:15")
        self.assertEqual(_utc(moment), "2026-12-10 02:29:45")
        moment = services._parse_event_datetime(
            "10 Dec 2026 10:00:00 UTC+7:30:15")
        self.assertEqual(_utc(moment), "2026-12-10 02:29:45")

    def test_named_zone_space_before_offset(self):
        moment = services._parse_event_datetime(
            "10 Dec 2026 10:00:00 GMT +7")
        self.assertEqual(_utc(moment), "2026-12-10 03:00:00")

    def test_named_zone_garbage_stays_none(self):
        for text in (
                "2026-12-10 10:00:00GMT+7",
                "10 Dec 2026 10:00:00 GMT+24:00",
                "10 Dec 2026 10:00:00 GMT+7:60",
                "10 Dec 2026 10:00:00 CUT"):
            with self.subTest(text=text):
                self.assertIsNone(services._parse_event_datetime(text))

    def test_named_zone_bare_ut_control(self):
        moment = services._parse_event_datetime("10 Dec 2026 10:00:00 UT")
        self.assertEqual(_utc(moment), "2026-12-10 10:00:00")


class LegacyTimestampZoneTest(unittest.TestCase):
    def test_named_zone_offset_with_seconds(self):
        self.assertEqual(
            _legacy_timestamp("Wed, 10 Dec 2026 10:00:00 GMT+7:30:15",
                              local_wall=False),
            "2026-12-10 02:29:45")
        self.assertEqual(
            _legacy_timestamp("10 Dec 2026 10:00:00 UTC+7:30:15",
                              local_wall=False),
            "2026-12-10 02:29:45")

    def test_named_zone_space_before_offset(self):
        self.assertEqual(
            _legacy_timestamp("10 Dec 2026 10:00:00 GMT +7",
                              local_wall=False),
            "2026-12-10 03:00:00")

    def test_named_zone_offset_with_seconds_local_wall(self):
        want = datetime(2026, 12, 10, 2, 29, 45,
                        tzinfo=timezone.utc).astimezone().strftime(
                            "%Y-%m-%d %H:%M:%S")
        self.assertEqual(
            _legacy_timestamp("10 Dec 2026 10:00:00 GMT+7:30:15",
                              local_wall=True),
            want)

    def test_named_zone_garbage_stays_none(self):
        self.assertIsNone(_legacy_timestamp(
            "10 Dec 2026 10:00:00 GMT+24:00", local_wall=False))

    def test_pure_date_keeps_local_day(self):
        # Ngay thuan trong cot *_at la nua dem dia phuong: migration
        # doi ve UTC chu khong giu "00:00:00" lam UTC nua dem.
        want = datetime(2026, 12, 10).astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.assertEqual(
            _legacy_timestamp("10 Dec 2026", local_wall=False), want)
        raw_day = services._stored_moment("10 Dec 2026").astimezone().date()
        mig_day = services._stored_moment(
            _legacy_timestamp("10 Dec 2026", local_wall=False)
        ).astimezone().date()
        self.assertEqual(mig_day, raw_day)


class SepayZoneTest(unittest.TestCase):
    def test_iso_named_zone_offset(self):
        for text in (
                "2026-12-10 21:00:00 GMT+7:30",
                "2026-12-10 21:00:00 UTC+7:30",
                "2026-12-10 21:00:00 GMT+0730",
                "2026-12-10 21:00:00 UTC+7:30:15"):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_tx_date(text),
                                 "2026-12-10 20:30:00")

    def test_rfc2822_trailing_comment(self):
        self.assertEqual(
            services._sepay_tx_date("Wed, 10 Dec 2026 21:00:00 +0000 (UTC)"),
            "2026-12-11 04:00:00")
        # Chu thich (UTC) khong kem offset so: bo chu thich roi coi gio
        # tuong la gio dia phuong nhu _parse_event_datetime vong 169.
        self.assertEqual(
            services._sepay_tx_date("10 Dec 2026 21:00:00 (UTC)"),
            "2026-12-10 21:00:00")
        self.assertEqual(
            services._sepay_tx_date("2026-12-10 21:00:00 (UTC)"),
            "2026-12-10 21:00:00")

    def test_poll_webhook_same_key(self):
        self.assertEqual(
            services._sepay_tx_date("10 Dec 2026 21:00:00 GMT+7:30"),
            services._sepay_tx_date("2026-12-10 21:00:00 GMT+7:30"))

    def test_named_zone_garbage_stays_empty(self):
        for text in (
                "2026-12-10 21:00:00 GMT+24:00",
                "2026-12-10 21:00:00 GMT+7:60",
                "10 Dec 2026 21:00:00 +0700 (GMT+7)"):
            with self.subTest(text=text):
                self.assertEqual(services._sepay_tx_date(text), "")


class RealPathTest(_Base):
    def test_subscription_start_named_zone_offset(self):
        plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        member = services.create_member(self.conn, {
            "full_name": "Zone184", "phone": "0900018401"})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": "10 Dec 2026 10:00 GMT+7"})
        self.assertEqual(sub["start_date"], "2026-12-10")

    def test_expense_named_zone_offset_in_report(self):
        self.conn.execute(
            "INSERT INTO expenses (spent_on, category, amount_vnd, note)"
            " VALUES (?,?,?,?)",
            ("10 Dec 2026 10:00 GMT+7", "Test", 100000, "probe"))
        self.conn.commit()
        rows = services.list_expenses(self.conn, "2026-12-10", "2026-12-10")
        self.assertEqual(len(rows), 1)
        rep = services.report_summary(self.conn, "2026-12-10", "2026-12-10")
        self.assertEqual(rep["expenses_vnd"], 100000)

    def test_new_member_pure_month_name_survives_reopen(self):
        self.conn.execute(
            "INSERT INTO members (code, full_name, phone, created_at)"
            " VALUES (?,?,?,?)",
            ("HV0001", "Probe", "0900000001", "10 Dec 2026"))
        self.conn.commit()
        rep = services.report_summary(self.conn, "2026-12-10", "2026-12-10")
        self.assertEqual(rep["new_members"], 1)
        self.conn.close()
        self.conn = init_db(str(self.db_path))
        rep = services.report_summary(self.conn, "2026-12-10", "2026-12-10")
        self.assertEqual(rep["new_members"], 1)

    def test_dahahi_split_date_time_variants(self):
        moment = services._dahahi_event_time(
            {"date": "10 tháng 12 năm 2026", "time": "24:00"})
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-11 00:00:00")
        moment = services._dahahi_event_time(
            {"date": "10 Dec 2026", "time": "100000 PM"})
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-10 22:00:00")
        moment = services._dahahi_event_time(
            {"date": "10 Dec 2026 10:00 GMT+7", "time": "10:00"})
        self.assertEqual(moment.strftime("%Y-%m-%d %H:%M:%S"),
                         "2026-12-10 10:00:00")
        self.assertIsNone(services._dahahi_event_time(
            {"date": "10 Dec 2026", "time": "24:00:30"}))


if __name__ == "__main__":
    unittest.main()
