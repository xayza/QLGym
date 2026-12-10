"""Vòng 101: đồng bộ DAHAHI sâu lần năm.

- Khóa danh sách camelCase (attendanceList/checkinList/attendanceLogs)
  và wrapper payload/response không nhận diện; envelope
  error_message/isSuccess=false/success="off"/result="failed"/
  state="error" kèm data vẫn nhập lượt quét.
- Metadata phân trang totalRecords/total_items/hasNextPage/last_page/
  nextPage không nhận diện nên không lấy trang sau, đẩy mốc mất dữ liệu.
- Bản ghi máy báo thất bại dạng bool (status/verify_result=false),
  success="no"/"off", status match_failed/unknown_face/not_found vẫn
  điểm danh.
- Mã sự kiện placeholder attenId=0 / GUID toàn 0 dùng chung cho mọi
  lượt nên lượt thật sau bị chống trùng nuốt mất.
- Ngày+giờ tách riêng dạng dd-mm-yyyy và giờ AM/PM không parse được.
- Fetch không giải deflate, charset có ngoặc kép không đọc được.
"""
from __future__ import annotations

import json
import tempfile
import unittest
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import services
from app.db import init_db


class Audit101Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test101.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901010101"})
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": self.plan["id"],
             "promotion_id": None})
        start = (datetime.now() - timedelta(days=30)).date().isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start, sub["id"]))
        self.conn.commit()
        self.member = services.get_member(self.conn, member["id"])

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def ago(**kwargs) -> str:
        return (datetime.now() - timedelta(**kwargs)).strftime(
            "%Y-%m-%d %H:%M:%S")

    def record(self, index: int = 1, **extra) -> dict:
        rec = {
            "employee_code": self.member["code"],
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


class ExtractEnvelopeTest(Audit101Base):
    def test_camel_list_keys_and_wrappers(self):
        rec = self.record()
        for data in (
            {"attendanceList": [rec]},
            {"checkinList": [rec]},
            {"attendanceLogs": [rec]},
            {"payload": [rec]},
            {"response": {"data": [rec]}},
        ):
            with self.subTest(data=list(data)):
                self.assertEqual(
                    services._extract_dahahi_records(data), [rec])
        # Nhập thật qua đồng bộ với khóa camelCase.
        self.configure()
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: {"attendanceList": [rec]})
        self.assertEqual(result["checkin"], 1)

    def test_envelope_error_variants_not_imported(self):
        rec = self.record()
        for envelope in (
            {"error_message": "bad key"},
            {"errorMessage": "bad key"},
            {"isSuccess": False},
            {"success": "off"},
            {"result": "failed"},
            {"state": "error"},
        ):
            data = {**envelope, "data": [rec]}
            with self.subTest(envelope=envelope):
                self.assertIsNone(
                    services._extract_dahahi_records(data))
        self.configure()
        with self.assertRaises(services.GymError):
            services.sync_dahahi(
                self.conn,
                fetcher=lambda u, h, p: {
                    "error_message": "bad key", "data": [rec]})
        self.assertEqual(self.checkin_count(), 0)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], "")


class PageMetadataTest(Audit101Base):
    def test_page_metadata_variants(self):
        self.assertEqual(
            services._dahahi_page_info({"totalRecords": 5})["total"], 5)
        self.assertEqual(
            services._dahahi_page_info({"total_items": 5})["total"], 5)
        self.assertTrue(
            services._dahahi_page_info({"hasNextPage": True})["has_next"])
        self.assertEqual(
            services._dahahi_page_info(
                {"last_page": 3, "current_page": 1})["total_pages"], 3)
        self.assertTrue(
            services._dahahi_page_info({"nextPage": 2})["has_next"])

    def test_sync_paginates_on_total_records(self):
        self.configure()
        records = [self.record(1), self.record(2)]

        def fetch(url, headers, params):
            page = params.get("page", 1)
            return {"totalRecords": 2, "data": [records[page - 1]]}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(result["total"], 2)
        self.assertNotIn("chưa lấy hết", result["status"])
        self.assertTrue(
            services.get_dahahi_settings(self.conn)["last_sync_at"])


class FailedRecordTest(Audit101Base):
    def test_failed_record_variants_not_checked_in(self):
        for index, extra in enumerate((
            {"status": False},
            {"verify_result": False},
            {"success": "no"},
            {"success": "off"},
            {"status": "match_failed"},
            {"status": "unknown_face"},
            {"status": "not_found"},
        ), start=1):
            with self.subTest(extra=extra):
                result = services.import_dahahi_records(
                    self.conn, [self.record(index, **extra)], "D1")
                self.assertEqual(result["checkin"], 0)
                self.assertEqual(result["checkout"], 0)
                self.assertEqual(result["rejected"], 1)
        self.assertEqual(self.checkin_count(), 0)


class PlaceholderEventIdTest(Audit101Base):
    def test_zero_event_id_not_shared_across_scans(self):
        first = services.import_dahahi_records(
            self.conn, [self.record(1, attenId=0)], "D1")
        second = services.import_dahahi_records(
            self.conn, [self.record(2, attenId=0)], "D1")
        self.assertEqual(first["checkin"], 1)
        # attenId=0 là placeholder, lượt sau là lượt thật (check-out),
        # không bị chống trùng nuốt mất.
        self.assertEqual(second["checkout"], 1)
        self.assertEqual(second["skipped"], 0)

    def test_zero_guid_falls_through_to_real_id(self):
        moment = datetime.now() - timedelta(minutes=90)
        zero_guid = "00000000-0000-0000-0000-000000000000"
        event_id = services._dahahi_event_id(
            {"uuid": zero_guid, "id": "REAL1"},
            self.member["code"], moment, "D1")
        self.assertIn("REAL1", event_id)
        self.assertNotIn(zero_guid, event_id)


class SplitDateTimeTest(Audit101Base):
    def test_split_date_time_variants(self):
        moment = (datetime.now() - timedelta(minutes=90)).replace(
            microsecond=0)
        cases = (
            {"date": moment.strftime("%d-%m-%Y"),
             "time": moment.strftime("%H:%M:%S")},
            {"date": moment.strftime("%Y-%m-%d"),
             "time": moment.strftime("%I:%M:%S %p")},
            {"date": moment.strftime("%d/%m/%Y"),
             "time": moment.strftime("%I:%M %p")},
        )
        for rec in cases:
            with self.subTest(rec=rec):
                parsed = services._dahahi_event_time(rec)
                self.assertIsNotNone(parsed)
                self.assertEqual(
                    parsed.strftime("%Y-%m-%d %H:%M"),
                    moment.strftime("%Y-%m-%d %H:%M"))


class FetchVariantTest(Audit101Base):
    class FakeResponse:
        def __init__(self, body: bytes, headers=None):
            self.body = body
            self.headers = headers or {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, amount=-1):
            if amount is None or amount < 0:
                return self.body
            return self.body[:amount]

    def fetch_with(self, body: bytes, headers=None):
        opener = mock.Mock()
        opener.open.return_value = self.FakeResponse(body, headers)
        with mock.patch.object(
                services.urllib.request, "build_opener",
                return_value=opener):
            return services._fetch_dahahi_json(
                "https://example.com/api", {}, {})

    def test_fetch_deflate_and_quoted_charset(self):
        body = zlib.compress(json.dumps({"data": []}).encode())
        self.assertEqual(
            self.fetch_with(body, {"Content-Encoding": "deflate"}),
            {"data": []})
        body = json.dumps({"data": []}).encode("utf-16")
        self.assertEqual(
            self.fetch_with(
                body,
                {"Content-Type": 'application/json; charset="utf-16"'}),
            {"data": []})


if __name__ == "__main__":
    unittest.main()
