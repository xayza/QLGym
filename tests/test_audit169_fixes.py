"""Vòng rà soát 169 — thời gian/ngày tháng sâu lần mười một.

VI1 Ngày dạng Việt ("09 tháng 12 năm 2026", "ngày 09 tháng 12 năm
    2026", không dấu "09 thang 12 nam 2026") không đọc được ở cả
    runtime lẫn migration nên ngày sinh/ngày đo/ngày chi/kỳ báo cáo
    dạng Việt mất khỏi hồ sơ/báo cáo; tiền tố "ngày" cũng chặn cả
    ngày tên tháng tiếng Anh ("ngày 09 Dec 2026").
VI2 Tên tháng viết tắt "Sept."/"Sept" không đọc được ở cả hai phía
    (chỉ "Sep"/"September" đọc được) dù là cách viết tắt thường gặp;
    vòng 167 mới sửa riêng cho _sepay_tx_date.
VI3 Vùng RFC 2822 "UT" (= UTC) không đọc được ở cả hai phía.
VI4 Chú thích cuối RFC 2822 "+0000 (UTC)" không đọc được ở cả hai phía.
VI5 Ngày + giờ compact kèm AM/PM ("2026-12-09 100000 PM") không
    đọc được ở cả hai phía nên lượt quét mất giờ thật.
VI6 Ngày + giờ tách riêng: giờ compact "240000" mất lượt, "2400"
    bị strptime %H%M%S đọc nhầm thành 02:40 thay vì nửa đêm hôm sau;
    giờ compact kèm AM/PM ("100000 PM") cũng mất.
VI7 parse_date chỉ nhận ISO nên ngày đăng ký gói dạng Việt/tên tháng
    báo lỗi oan dù kỳ báo cáo đã dùng _member_date_value.
VI8 (khóa hành vi) giờ lặp DST fall-back: lượt vào 01:50-04:00 rồi
    ra 01:10-05:00 là 20 phút sau theo instant, không được coi là ra
    trước giờ vào (chỉ chạy dưới múi giờ America/New_York).
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_date_value, _legacy_timestamp, init_db


def _wall_utc_text(wall: datetime) -> str:
    return wall.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _is_new_york_tz() -> bool:
    return any(name in ("EST", "EDT") for name in time.tzname)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit169.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()


class VietnameseDateTest(_Base):
    def test_member_date_value_vietnamese(self):
        for raw in (
                "09 tháng 12 năm 2026",
                "ngày 09 tháng 12 năm 2026",
                "9 tháng 12 năm 2026",
                "09 Tháng 12 Năm 2026",
                "09 thang 12 nam 2026",
                "ngày 9 thang 12 nam 2026"):
            self.assertEqual(
                services._member_date_value(raw), date(2026, 12, 9), raw)

    def test_member_date_value_vietnamese_time_tail(self):
        # Ngày Việt kèm giờ thật là cùng ngày như ngày tên tháng
        # tiếng Anh kèm giờ (vòng 140 EP5).
        for raw in ("09 tháng 12 năm 2026 10:00",
                    "09 tháng 12 năm 2026 10:00:00",
                    "ngày 09 tháng 12 năm 2026 10:00 PM"):
            self.assertEqual(
                services._member_date_value(raw), date(2026, 12, 9), raw)

    def test_member_date_value_vietnamese_garbage(self):
        # Ngày không tồn tại/năm 2 chữ số/thiếu ngày vẫn là rác,
        # không tự đoán (quyết định cũ về năm 2 chữ số giữ nguyên).
        for raw in ("32 tháng 12 năm 2026", "30 tháng 2 năm 2026",
                    "09 tháng 13 năm 2026", "09 tháng 12 năm 26",
                    "tháng 12 năm 2026",
                    "09 tháng 12 năm 2026 garbage",
                    "09 tháng 12 năm 2026 13:00 PM",
                    "09 tháng 12 năm 2026 25:00"):
            self.assertIsNone(services._member_date_value(raw), raw)
            self.assertIsNone(_legacy_date_value(raw), raw)

    def test_legacy_date_value_vietnamese(self):
        for raw in ("09 tháng 12 năm 2026",
                    "ngày 09 tháng 12 năm 2026"):
            self.assertEqual(
                _legacy_date_value(raw), date(2026, 12, 9), raw)

    def test_ngay_prefix_english_month(self):
        # Tiền tố "ngày" không được chặn ngày tên tháng tiếng Anh.
        self.assertEqual(
            services._member_date_value("ngày 09 Dec 2026"),
            date(2026, 12, 9))
        self.assertEqual(
            _legacy_date_value("ngày 09 Dec 2026"), date(2026, 12, 9))

    def test_parse_event_datetime_vietnamese(self):
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("09 tháng 12 năm 2026 10:00:00",
                    "ngày 09 tháng 12 năm 2026 10:00",
                    "09 thang 12 nam 2026 10:00:00",
                    "ngày 09 Dec 2026 10:00:00"):
            self.assertEqual(
                services._parse_event_datetime(raw), wall, raw)
        self.assertEqual(
            services._parse_event_datetime("09 tháng 12 năm 2026 24:00"),
            datetime(2026, 12, 10, 0, 0, 0))

    def test_stored_moment_and_migration_parity_vietnamese(self):
        wall = datetime(2026, 12, 9, 10, 0, 0)
        for raw in ("09 tháng 12 năm 2026 10:00:00",
                    "ngày 09 tháng 12 năm 2026 10:00",
                    "ngày 09 Dec 2026 10:00:00"):
            self.assertEqual(
                services._stored_moment(raw),
                wall.astimezone(timezone.utc), raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                _wall_utc_text(wall), raw)

    def test_migration_normalizes_vietnamese_birth_date(self):
        # Ngày sinh dạng Việt lưu sẵn trong DB phải về ISO khi mở
        # lại app như ngày tên tháng tiếng Anh (vòng 142).
        self.conn.execute(
            "INSERT INTO members (code, full_name, phone, birth_date)"
            " VALUES ('HV16901', 'Viet169', '0900016901',"
            " '09 tháng 12 năm 1990')")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        row = self.conn.execute(
            "SELECT birth_date FROM members WHERE code = 'HV16901'"
        ).fetchone()
        self.assertEqual(row["birth_date"], "1990-12-09")

    def test_birth_date_input_vietnamese(self):
        self.assertEqual(
            services.validate_birth_date("09 tháng 12 năm 1990"),
            "1990-12-09")
        with self.assertRaises(services.GymError):
            services.validate_birth_date("09 tháng 12 năm 2030")

    def test_expense_date_vietnamese(self):
        item = services._normalize_expense_data({
            "id": 1, "spent_on": "09 tháng 12 năm 2026",
            "category": "Điện", "amount_vnd": 100000})
        self.assertEqual(item["spent_on"], "2026-12-09")

    def test_report_period_vietnamese(self):
        # Kỳ báo cáo dạng Việt/tên tháng không được báo lỗi oan.
        summary = services.report_summary(
            self.conn, "01 tháng 12 năm 2026", "09 tháng 12 năm 2026")
        self.assertEqual(summary["revenue_vnd"], 0)
        summary = services.report_summary(
            self.conn, "01 Dec 2026", "09 Dec 2026")
        self.assertEqual(summary["revenue_vnd"], 0)


class SeptMonthTest(_Base):
    def test_sept_abbreviation(self):
        for raw in ("09 Sept. 2026", "09 Sept 2026", "Sept. 09, 2026",
                    "09 Sept. 2026 10:00:00"):
            self.assertEqual(
                services._member_date_value(raw), date(2026, 9, 9), raw)
            self.assertEqual(
                _legacy_date_value(raw), date(2026, 9, 9), raw)
        wall = datetime(2026, 9, 9, 10, 0, 0)
        self.assertEqual(
            services._parse_event_datetime("09 Sept. 2026 10:00:00"),
            wall)
        self.assertEqual(
            services._stored_moment("09 Sept. 2026 10:00:00"),
            wall.astimezone(timezone.utc))
        self.assertEqual(
            _legacy_timestamp("09 Sept. 2026 10:00:00",
                              local_wall=False),
            _wall_utc_text(wall))
        # Dạng cũ vẫn đọc được, dạng rác vẫn là rác.
        self.assertEqual(
            services._member_date_value("09 September 2026"),
            date(2026, 9, 9))
        self.assertEqual(
            services._member_date_value("09 Sep 2026"), date(2026, 9, 9))
        self.assertIsNone(services._member_date_value("09 Sepx 2026"))


class Rfc2822ZoneTest(_Base):
    def test_ut_zone_is_utc(self):
        wall_utc = datetime(2026, 12, 9, 3, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            services._stored_moment("Wed, 09 Dec 2026 03:00:00 UT"),
            wall_utc)
        self.assertEqual(
            _legacy_timestamp("Wed, 09 Dec 2026 03:00:00 UT",
                              local_wall=False),
            "2026-12-09 03:00:00")
        # Giờ tường 10:00 kèm vùng UT là instant 10:00 UTC.
        self.assertEqual(
            services._stored_moment("09 Dec 2026 10:00 UT"),
            datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc))

    def test_trailing_parenthesized_comment(self):
        wall_utc = datetime(2026, 12, 9, 3, 0, 0, tzinfo=timezone.utc)
        for raw in ("Wed, 09 Dec 2026 03:00:00 +0000 (UTC)",
                    "Wed, 09 Dec 2026 03:00:00 GMT (UTC)"):
            self.assertEqual(
                services._stored_moment(raw), wall_utc, raw)
            self.assertEqual(
                _legacy_timestamp(raw, local_wall=False),
                "2026-12-09 03:00:00", raw)
        # Chú thích mang số vẫn không được cắt thành giờ thật.
        self.assertIsNone(services._stored_moment(
            "2026-12-09 10:00:00 (GMT+7)"))
        self.assertIsNone(services._stored_moment(
            "2026-12-09 garbage (note)"))


class CompactAmPmTest(_Base):
    def test_date_compact_time_ampm(self):
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 100000 PM"),
            datetime(2026, 12, 9, 22, 0, 0))
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 120000 AM"),
            datetime(2026, 12, 9, 0, 0, 0))
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 120000 PM"),
            datetime(2026, 12, 9, 12, 0, 0))
        wall = datetime(2026, 12, 9, 22, 0, 0)
        self.assertEqual(
            services._stored_moment("2026-12-09 100000 PM"),
            wall.astimezone(timezone.utc))
        self.assertEqual(
            _legacy_timestamp("2026-12-09 100000 PM", local_wall=False),
            _wall_utc_text(wall))
        # Giờ 12 tiếng mà giờ 13 trở lên vẫn là rác.
        self.assertIsNone(
            services._parse_event_datetime("2026-12-09 130000 PM"))
        self.assertIsNone(
            _legacy_timestamp("2026-12-09 130000 PM", local_wall=False))

    def test_split_date_compact_midnight(self):
        # Giờ compact 24:00 tách riêng là nửa đêm hôm sau, không
        # được mất lượt (240000) hay đọc nhầm thành 02:40 (2400 —
        # strptime %H%M%S ăn "24" thành giờ 2 phút 40).
        expected = datetime(2026, 12, 10, 0, 0, 0)
        for time_text in ("240000", "2400", "240000.500"):
            self.assertEqual(
                services._dahahi_event_time(
                    {"date": "2026-12-09", "time": time_text}),
                expected, time_text)
        self.assertIsNone(services._dahahi_event_time(
            {"date": "2026-12-09", "time": "250000"}))
        self.assertIsNone(services._dahahi_event_time(
            {"date": "2026-12-09", "time": "240100"}))

    def test_split_date_compact_ampm(self):
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "2026-12-09", "time": "100000 PM"}),
            datetime(2026, 12, 9, 22, 0, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "2026-12-09", "time": "1000 PM"}),
            datetime(2026, 12, 9, 22, 0, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "09 tháng 12 năm 2026", "time": "10:00:00"}),
            datetime(2026, 12, 9, 10, 0, 0))


class ParseDateVariantsTest(_Base):
    def test_parse_date_accepts_variants(self):
        for raw in ("09/12/2026", "09 Dec 2026",
                    "09 tháng 12 năm 2026", "2026-12-09",
                    "20261209"):
            self.assertEqual(
                services.parse_date(raw), date(2026, 12, 9), raw)

    def test_parse_date_rejects_garbage(self):
        for raw in ("garbage", "09/12/26", "32 tháng 12 năm 2026",
                    "2026-02-30"):
            with self.assertRaises(services.GymError, msg=raw):
                services.parse_date(raw)
        self.assertEqual(services.parse_date(None), services.today())


@unittest.skipUnless(_is_new_york_tz(),
                     "giờ lặp DST chỉ có ở múi giờ America/New_York")
class DstFoldTest(_Base):
    def test_fold_preserved_in_parse(self):
        first = services._parse_event_datetime("2026-11-01 01:30:00-04:00")
        second = services._parse_event_datetime("2026-11-01 01:30:00-05:00")
        self.assertEqual(first.fold, 0)
        self.assertEqual(second.fold, 1)
        self.assertEqual(
            services._utc_text_of_local(first), "2026-11-01 05:30:00")
        self.assertEqual(
            services._utc_text_of_local(second), "2026-11-01 06:30:00")

    def test_checkout_second_fold_occurrence(self):
        plan = services.create_plan(self.conn, {
            "duration_months": 3, "price_vnd": 900000})
        member = services.create_member(self.conn, {
            "full_name": "Fold169", "phone": "0900016902"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": "2026-10-01"})
        # Vào 01:50 lần lặp đầu (EDT, UTC 05:50), ra 01:10 lần lặp
        # sau (EST, UTC 06:10): tường ra sớm hơn tường vào nhưng
        # instant ra muộn hơn 20 phút nên phải check-out được.
        checkin = services.check_in(self.conn, {
            "member_id": member["id"], "source": "face",
            "occurred_at": "2026-11-01 01:50:00-04:00"})
        result = services.check_out(
            self.conn, checkin["id"], "2026-11-01 01:10:00-05:00")
        # Giờ ra hiện giờ địa phương lần lặp sau; giờ lưu trong DB
        # là instant UTC 06:10, muộn hơn giờ vào 05:50.
        self.assertEqual(result["checkout_at"], "2026-11-01 01:10:00")
        row = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins WHERE id = ?",
            (checkin["id"],)).fetchone()
        self.assertEqual(row["checkin_at"], "2026-11-01 05:50:00")
        self.assertEqual(row["checkout_at"], "2026-11-01 06:10:00")


if __name__ == "__main__":
    unittest.main()
