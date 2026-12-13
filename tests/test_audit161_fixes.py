"""Vòng 161: DAHAHI đồng bộ sâu lần chín.

- Danh sách lượt quét dạng dict khóa theo id ({"data": {"1001": {...}}})
  bị coi sai dạng, đồng bộ báo lỗi thay vì nhập (SePay đã nhận dạng
  này ở vòng 152 FB3, DAHAHI thì chưa).
- Phân trang còn trang sau dạng {"next": {"href": ...}} / is_last=false /
  more=true không được coi là còn trang nên đẩy mốc last_sync qua mất
  các trang sau.
- Ngày+giờ tách riêng với giờ ở khóa punch_time/record_time/log_time/
  access_time (hoặc ngày ở khóa punch_date/record_date/...) không parse
  được nên lượt quét bị đếm lỗi, trong khi date+time đã nhận từ lâu.
- Total phân trang dạng "1,000.00" (nhóm nghìn kèm thập phân) đọc thành
  0 nên không lấy trang sau, đẩy mốc mất dữ liệu.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit161Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test161.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        self.members = []
        for index, phone in enumerate(("0901010161", "0901010162")):
            member = services.create_member(
                self.conn, {"full_name": f"Hội Viên {index + 1}",
                            "phone": phone})
            sub = services.create_subscription(
                self.conn,
                {"member_id": member["id"], "plan_id": self.plan["id"],
                 "promotion_id": None})
            start = (datetime.now() - timedelta(days=30)).date().isoformat()
            self.conn.execute(
                "UPDATE subscriptions SET start_date = ? WHERE id = ?",
                (start, sub["id"]))
            self.members.append(services.get_member(self.conn, member["id"]))
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def ago(**kwargs) -> str:
        return (datetime.now() - timedelta(**kwargs)).strftime(
            "%Y-%m-%d %H:%M:%S")

    def record(self, member_index: int = 0, index: int = 1, **extra) -> dict:
        rec = {
            "employee_code": self.members[member_index]["code"],
            "attenTime": self.ago(minutes=300 - index * 10),
            "attenId": f"E{index}",
        }
        rec.update(extra)
        return rec

    def configure(self, **extra):
        payload = {"enabled": True, "secret_key": "secret",
                   "device_code": "D1",
                   "api_url": "https://example.com/api"}
        payload.update(extra)
        return services.update_dahahi_settings(self.conn, payload)

    def checkin_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]


class DictKeyedRecordsTest(Audit161Base):
    def test_extract_dict_keyed_by_id_under_data(self):
        rec1, rec2 = self.record(0, 1), self.record(1, 2)
        records, junk = services._extract_dahahi_records_detailed(
            {"data": {"1001": rec1, "1002": rec2}})
        self.assertIsNotNone(records)
        self.assertEqual(len(records), 2)
        self.assertEqual(junk, 0)

    def test_extract_top_level_dict_keyed_by_id(self):
        rec1, rec2 = self.record(0, 1), self.record(1, 2)
        records, junk = services._extract_dahahi_records_detailed(
            {"1001": rec1, "1002": rec2})
        self.assertIsNotNone(records)
        self.assertEqual(len(records), 2)

    def test_extract_dict_keyed_bad_entry_counts_junk(self):
        good = self.record(0, 1)
        bad = {"employee_code": self.members[1]["code"]}
        records, junk = services._extract_dahahi_records_detailed(
            {"data": {"1001": good, "1002": bad}})
        self.assertIsNotNone(records)
        self.assertEqual(len(records), 1)
        self.assertEqual(junk, 1)

    def test_sync_dict_keyed_imports_both(self):
        self.configure()
        rec1, rec2 = self.record(0, 1), self.record(1, 2)
        calls = []

        def fetch(url, headers, params):
            calls.append(params)
            return {"data": {"1001": rec1, "1002": rec2}}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertTrue(result["ok"])
        self.assertEqual(result["total"], 2)
        self.assertEqual(self.checkin_count(), 2)


class PaginationSignalsTest(Audit161Base):
    def test_page_info_next_as_dict_href(self):
        info = services._dahahi_page_info(
            {"data": [], "next": {"href": "https://x/api/attendance?page=2"}})
        self.assertTrue(info["has_next"])

    def test_page_info_is_last_false(self):
        self.assertTrue(
            services._dahahi_page_info({"is_last": False})["has_next"])
        self.assertTrue(
            services._dahahi_page_info({"isLastPage": False})["has_next"])
        self.assertFalse(
            services._dahahi_page_info({"is_last": True})["has_next"])

    def test_page_info_more_true(self):
        self.assertTrue(
            services._dahahi_page_info({"more": True})["has_next"])
        self.assertFalse(
            services._dahahi_page_info({"more": False})["has_next"])

    def test_sync_follows_next_dict_to_page_two(self):
        self.configure()
        rec1, rec2 = self.record(0, 1), self.record(1, 2)
        calls = []

        def fetch(url, headers, params):
            calls.append(dict(params))
            if params.get("page") == 2:
                return {"data": [rec2]}
            return {"data": [rec1],
                    "next": {"href": "https://x/api/attendance?page=2"}}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertTrue(result["ok"])
        self.assertEqual(result["total"], 2)
        self.assertEqual(self.checkin_count(), 2)
        self.assertTrue(any(call.get("page") == 2 for call in calls))

    def test_sync_total_thousands_decimal_paginates(self):
        self.configure()
        rec1, rec2 = self.record(0, 1), self.record(1, 2)
        calls = []

        def fetch(url, headers, params):
            calls.append(dict(params))
            if params.get("page") == 2:
                return {"data": [rec2], "total": "1,000.00"}
            return {"data": [rec1], "total": "1,000.00"}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        # Trang 2 phải được lấy (total 1000 > 1 bản ghi đã lấy) và cả
        # hai lượt đều nhập; chưa lấy hết thì không đẩy mốc.
        self.assertEqual(result["total"], 2)
        self.assertEqual(self.checkin_count(), 2)
        self.assertTrue(any(call.get("page") == 2 for call in calls))
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], "")


class DahahiNumberTest(Audit161Base):
    def test_number_thousands_with_decimal_tail(self):
        self.assertEqual(services._dahahi_number("1,000.00"), 1000)
        self.assertEqual(services._dahahi_number("1.000,50"), 1000)
        self.assertEqual(services._dahahi_number("100.000,00"), 100000)
        self.assertEqual(services._dahahi_number("1.000"), 1000)
        self.assertEqual(services._dahahi_number("1,000"), 1000)
        self.assertEqual(services._dahahi_number("3.0"), 3)


class SplitDateTimeTest(Audit161Base):
    def test_split_date_with_punch_time(self):
        moment = services._dahahi_event_time(
            {"date": "09 Dec 2026", "punch_time": "10:00:00"})
        self.assertEqual(moment, datetime(2026, 12, 9, 10, 0, 0))

    def test_split_date_with_record_log_access_time(self):
        for key in ("record_time", "log_time", "access_time",
                    "checkin_at", "attendance_at", "scan_at", "punch_at"):
            with self.subTest(key=key):
                moment = services._dahahi_event_time(
                    {"date": "09 Dec 2026", key: "10:00:00"})
                self.assertEqual(moment, datetime(2026, 12, 9, 10, 0, 0))

    def test_split_punch_date_with_time(self):
        for date_key in ("punch_date", "record_date", "log_date",
                         "access_date"):
            with self.subTest(date_key=date_key):
                moment = services._dahahi_event_time(
                    {date_key: "2026-12-09", "time": "10:00:00"})
                self.assertEqual(moment, datetime(2026, 12, 9, 10, 0, 0))

    def test_split_date_punch_time_ampm(self):
        moment = services._dahahi_event_time(
            {"date": "09 Dec 2026", "punch_time": "10:00:00 PM"})
        self.assertEqual(moment, datetime(2026, 12, 9, 22, 0, 0))

    def test_import_split_date_punch_time(self):
        yesterday = (datetime.now() - timedelta(days=1)).strftime(
            "%d %b %Y")
        result = services.import_dahahi_records(self.conn, [{
            "employee_code": self.members[0]["code"],
            "date": yesterday, "punch_time": "10:00:00",
            "attenId": "E161",
        }], "D1")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(self.checkin_count(), 1)


if __name__ == "__main__":
    unittest.main()
