"""Vòng rà soát 139 — thời gian/ngày tháng sâu lần tám.

Đọc mốc lúc app đang chạy lệch chuẩn hóa khi mở DB (compact ngày +
giờ hai chấm, ISO một chữ số/dấu phẩy), tên tháng/hậu tố ICT-UTC
không chuẩn hóa, ngày + giờ compact mất giờ thành nửa đêm, lẻ giây
dài/AM-PM/tên tháng không parse, đuôi giờ rác vẫn cắt thành ngày.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_date_value, _legacy_timestamp, init_db


def _wall_utc_text(wall: datetime) -> str:
    return wall.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit139.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class RuntimeMigrationConsistencyTest(_Base):
    def test_compact_date_colon_time_same_instant(self):
        # Compact ngày + giờ hai chấm là giờ tường địa phương như
        # chuẩn hóa khi mở DB; đọc runtime coi UTC thì restart app
        # giờ lượt vào nhảy 7 tiếng.
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("20261209 10:00:00", "20261209T10:00:00",
                    "20261209, 10:00:00"):
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                _wall_utc_text(wall), raw)

    def test_compact_joined_runtime(self):
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("20261209T100000", "20261209 100000",
                    "20261209 1000"):
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)

    def test_iso_single_digit_and_comma_are_utc(self):
        # ISO một chữ số/dấu phẩy ngăn là ISO naive = UTC như
        # chuẩn hóa khi mở DB, không phải giờ tường địa phương/rác.
        expected = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        for raw in ("2026-12-9 10:00:00", "2026-12-09, 10:00:00"):
            self.assertEqual(services._stored_moment(raw), expected, raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-09 10:00:00", raw)
        self.assertEqual(
            services._stored_moment("2026-12-9 10:00:00+07:00"),
            datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))


class MonthNameAndTzSuffixTest(_Base):
    def test_month_name_and_tz_suffix_normalized(self):
        wall = datetime(2026, 12, 9, 10, 0, 0)
        ict = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)
        cases = {
            "09 Dec 2026 10:00:00": wall.astimezone(timezone.utc),
            "Wed, 09 Dec 2026 10:00:00 ICT": ict,
            "Dec 09, 2026 10:00:00 ICT": ict,
            "2026-12-09 10:00:00 ICT": ict,
            "2026-12-09 10:00:00 UTC+7": ict,
            "2026-12-09 10:00:00 GMT+07:00": ict,
        }
        for raw, expected in cases.items():
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                expected.strftime("%Y-%m-%d %H:%M:%S"), raw)
            self.assertEqual(
                services._stored_moment(raw), expected, raw)
        # UTC/GMT trần là instant UTC, hiện địa phương cộng offset.
        for raw in ("2026-12-09 10:00:00 UTC",
                    "2026-12-09 10:00:00 GMT",
                    "09 Dec 2026 10:00:00 GMT"):
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-09 10:00:00", raw)
            self.assertEqual(
                services._stored_moment(raw),
                datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc), raw)
        # Lịch PT giữ giờ tường địa phương của instant.
        self.assertEqual(
            _legacy_timestamp(
                "2026-12-09 10:00:00 UTC", local_wall=True),
            datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
            .astimezone().strftime("%Y-%m-%d %H:%M:%S"))

    def test_month_name_row_normalized_on_open(self):
        member = services.create_member(self.conn, {
            "full_name": "Time139", "phone": "0900001391"})
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at,"
            " result) VALUES (?, ?, ?, 'accepted')",
            (member["id"], "09 Dec 2026 10:00:00 ICT",
             "2026-12-09 11:00:00 ICT"))
        self.conn.commit()
        self.reopen()
        row = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins"
            " WHERE member_id = ?", (member["id"],)).fetchone()
        self.assertEqual(row["checkin_at"], "2026-12-09 03:00:00")
        self.assertEqual(row["checkout_at"], "2026-12-09 04:00:00")


class DateCompactTimeTest(_Base):
    def test_date_plus_compact_time_keeps_time(self):
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("2026-12-09 100000", "2026-12-09 1000",
                    "2026-12-09T100000", "09/12/2026 100000",
                    "09.12.2026 1000"):
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                _wall_utc_text(wall), raw)
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)

    def test_invalid_compact_or_colon_suffix_not_midnight(self):
        for raw in ("2026-12-09 999999", "2026-12-09 246060",
                    "2026-12-09 25:99:99", "2026-12-09 13:00 PM",
                    "2026-12-09 10:00:00+07:99"):
            self.assertIsNone(
                _legacy_timestamp(raw, local_wall=False), raw)
            self.assertIsNone(_legacy_date_value(raw), raw)
        # Đuôi giờ thật vẫn trích ngày cho cột ngày thuần.
        self.assertEqual(
            _legacy_date_value("2026-12-09 100000").isoformat(),
            "2026-12-09")
        self.assertEqual(
            _legacy_date_value("2026-12-09 10:00:00 ICT").isoformat(),
            "2026-12-09")


class FractionalAndAmpmTest(_Base):
    def test_long_fraction_and_ampm_event_time(self):
        wall = datetime(2026, 12, 9, 10, 0, 0, 123456)
        for raw in ("09/12/2026 10:00:00.123456789",
                    "09.12.2026 10:00:00,1234567",
                    "09 Dec 2026 10:00:00.1234567"):
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)
        evening = datetime(2026, 12, 9, 22, 0, 0, 500000)
        for raw in ("2026-12-09 10:00:00.5 PM",
                    "09/12/2026 10:00:00,5 PM",
                    "09 Dec 2026 10:00:00.5 PM",
                    "Dec 09, 2026 10:00 PM"):
            expected = evening if ".5" in raw or ",5" in raw else (
                datetime(2026, 12, 9, 22, 0))
            self.assertEqual(
                services._parse_event_datetime(raw), expected, raw)


if __name__ == "__main__":
    unittest.main()
