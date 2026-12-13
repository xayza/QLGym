"""Vòng rà soát 154 — thời gian/ngày tháng sâu lần chín.

Ngày tên tháng + giờ compact/24:00 mất giờ thật lúc app đang chạy
(migration đọc được, runtime không), 24:00 kèm lẻ giây khác 0 bị
coi rác, tên tháng đầy đủ + lẻ giây + AM/PM không parse, offset
múi giờ 1 chữ số kèm phút (+7:30) bị từ chối ở mọi đường.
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


def _local_naive(utc_moment: datetime) -> datetime:
    return utc_moment.astimezone().replace(tzinfo=None)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit154.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()


class MonthNameCompactAndMidnightTest(_Base):
    def test_month_name_compact_time_keeps_time(self):
        # Migration đổi tên tháng về ISO trước nên đọc được giờ
        # compact; runtime dùng _safe_parse_date (không đọc tên
        # tháng) nên lượt quét chèn lúc app đang chạy mất giờ thật,
        # restart app mới hiện lại giờ.
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("09 Dec 2026 100000", "09 Dec 2026 1000",
                    "December 09, 2026 100000",
                    "09 December 2026 100000"):
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                _wall_utc_text(wall), raw)

    def test_month_name_midnight_keeps_date(self):
        # 24:00 của ngày tên tháng là nửa đêm hôm sau như ISO;
        # nhánh midnight dùng _safe_parse_date nên trả None.
        expected = datetime(2026, 12, 10, 0, 0, 0)
        for raw in ("09 Dec 2026 24:00", "09 Dec 2026 24:00:00",
                    "December 09, 2026 24:00:00"):
            self.assertEqual(
                services._parse_event_datetime(raw), expected, raw)
            self.assertEqual(
                services._stored_moment(raw),
                expected.astimezone(timezone.utc), raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                _wall_utc_text(expected), raw)


class MidnightFractionTest(_Base):
    def test_midnight_with_fraction_rolls_to_next_day(self):
        # 24:00:00.500 là nửa đêm hôm sau (lẻ giây bỏ theo chuẩn
        # giây của migration), không phải giờ rác; migration đã lăn
        # ngày, runtime trả None làm lượt quét mất hẳn.
        expected = datetime(2026, 12, 10, 0, 0, 0)
        for raw in ("2026-12-09 24:00:00.500",
                    "2026-12-09 24:00:00,500"):
            self.assertEqual(
                services._parse_event_datetime(raw), expected, raw)
            # ISO 24:00 ở cột đã lưu là UTC như CURRENT_TIMESTAMP
            # (chuẩn hóa khi mở DB lăn thành 2026-12-10 00:00:00):
            # _stored_moment phải đọc cùng instant đó, không coi
            # là giờ tường địa phương rồi lệch 7 tiếng sau restart.
            self.assertEqual(
                services._stored_moment(raw),
                datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
                raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-10 00:00:00", raw)
        self.assertEqual(
            services._stored_moment("2026-12-09 24:00:00"),
            datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc))
        # Compact dính 24:00 cũng lăn ngày, không mất lượt.
        self.assertEqual(
            services._parse_event_datetime("20261209 240000"),
            expected)
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 240000.500"),
            expected)

    def test_midnight_fraction_garbage_stays_garbage(self):
        # 24:00:60 / 24:01 vẫn là giờ rác, không được lăn ngày.
        for raw in ("2026-12-09 24:00:60", "2026-12-09 24:01:00"):
            self.assertIsNone(
                services._parse_event_datetime(raw), raw)

    def test_split_date_time_midnight_fraction(self):
        # Giờ tách riêng của DAHAHI cũng lăn ngày khi 24:00 kèm lẻ
        # giây, không mất lượt quét như dạng đầy đủ.
        self.assertEqual(
            services._dahahi_event_time({
                "date": "2026-12-09", "time": "24:00:00.500"}),
            datetime(2026, 12, 10, 0, 0, 0))
        self.assertEqual(
            services._dahahi_event_time({
                "date": "2026-12-09", "time": "24:00:00.000"}),
            datetime(2026, 12, 10, 0, 0, 0))


class FullMonthFractionAmpmTest(_Base):
    def test_full_month_fraction_ampm(self):
        # Tên tháng viết tắt + lẻ giây + AM/PM đã đọc được vòng 139;
        # tên tháng đầy đủ thiếu đúng hai định dạng .%f %p nên
        # lượt quét mất giờ thật.
        evening = datetime(2026, 12, 9, 22, 0, 0, 123456)
        for raw in ("09 December 2026 10:00:00.123456 PM",
                    "December 09, 2026 10:00:00.123456 PM",
                    "09 December 2026 10:00:00,123456 PM"):
            self.assertEqual(
                services._parse_event_datetime(raw), evening, raw)
            self.assertEqual(
                services._stored_moment(raw),
                evening.astimezone(timezone.utc), raw)
        # Lẻ giây 24 giờ tên đầy đủ đã đọc được, giữ nguyên.
        self.assertEqual(
            services._parse_event_datetime(
                "09 December 2026 10:00:00.123456"),
            datetime(2026, 12, 9, 10, 0, 0, 123456))


class SingleDigitOffsetTest(_Base):
    def test_single_digit_hour_offset_with_minutes(self):
        # Offset "+7:30" (giờ 1 chữ số kèm phút) bị từ chối ở mọi
        # đường vì mọi chỗ đều cắt digits[:2] thành giờ 73; dạng
        # "+07:30"/"+0730" đã đúng nên instant phải khớp nhau.
        utc_moment = datetime(2026, 12, 9, 2, 30, tzinfo=timezone.utc)
        wall = _local_naive(utc_moment)
        for raw in ("2026-12-09 10:00:00 UTC+7:30",
                    "2026-12-09 10:00:00+7:30",
                    "2026-12-09 10:00:00 +7:30",
                    "09 Dec 2026 10:00:00 UTC+7:30"):
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
            self.assertEqual(
                services._stored_moment(raw), utc_moment, raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-09 02:30:00", raw)
        # Offset âm 1 chữ số kèm phút cũng vậy.
        utc_moment = datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)
        wall = _local_naive(utc_moment)
        for raw in ("2026-12-09 10:00:00 UTC-5:30",
                    "2026-12-09 10:00:00-5:30"):
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
            self.assertEqual(
                services._stored_moment(raw), utc_moment, raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-09 15:30:00", raw)

    def test_single_digit_offset_date_still_extracts(self):
        # Ngày thuần trích từ mốc kèm offset 1 chữ số vẫn là ngày đó,
        # không thành ngày rác vì giờ offset bị coi rác.
        self.assertEqual(
            _legacy_date_value("2026-12-09 10:00:00+7:30").isoformat(),
            "2026-12-09")
        self.assertEqual(
            services._member_date_value(
                "2026-12-09 10:00:00+7:30").isoformat(),
            "2026-12-09")

    def test_invalid_single_digit_offset_stays_invalid(self):
        # Giờ/phút offset vượt trần vẫn là rác, không được gập.
        for raw in ("2026-12-09 10:00:00 UTC+7:99",
                    "2026-12-09 10:00:00 UTC+24:30",
                    "2026-12-09 10:00:00+7:60"):
            self.assertIsNone(
                services._parse_event_datetime(raw), raw)
            self.assertIsNone(
                services._stored_moment(raw), raw)
            self.assertIsNone(
                _legacy_timestamp(raw, local_wall=False), raw)


if __name__ == "__main__":
    unittest.main()
