"""Vòng 116: đồng bộ DAHAHI sâu lần sáu.

- Khóa bản ghi/envelope toàn giác, chứa khoảng trắng/dấu chấm hoặc
  camelCase/snake_case lẫn nhau (attendanceId, atten_type, person_code,
  ｄａｔａ) không nhận diện: lượt ra thành lượt mới, retry toggle oan,
  envelope lỗi vẫn nhập, metadata phân trang lồng payload/response/
  page/paging bị bỏ nên đẩy mốc mất trang sau.
- Cài đặt lưu cũ/nhập mới toàn giác/chèn ký tự vô hình (domain, API
  URL, app key, secret, device, poll, last_sync dd-mm-yyyy) làm đồng
  bộ gọi sai địa chỉ/header hoặc mốc không parse được.
- Ngày+giờ tách riêng dạng chấm, attenDate + attenTime chỉ có giờ,
  giờ toàn giác không parse được.
- Fetch raw deflate, charset có khoảng trắng quanh dấu =, JSON bọc
  chuỗi hai lớp không đọc được.
- Endpoint nhập tay chỉ nhận khóa records, khóa danh sách khác bị
  báo thành công 0 lượt.
"""
from __future__ import annotations

import json
import tempfile
import unittest
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import server, services
from app.db import init_db


class Audit116Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test116.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901010116"})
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


class RecordKeyVariantTest(Audit116Base):
    def test_fullwidth_and_camel_keys_import_checkout_and_retry(self):
        first = services.import_dahahi_records(
            self.conn, [self.record(1)], "D1")
        self.assertEqual(first["checkin"], 1)
        variant = {
            "ｐｅｒｓｏｎ＿ｃｏｄｅ": self.member["code"],
            "ａｔｔｅｎＴｉｍｅ": self.ago(minutes=270),
            "attendanceId": "E2",
            "atten_type": "out",
        }
        second = services.import_dahahi_records(
            self.conn, [variant], "D1")
        self.assertEqual(second["checkout"], 1)
        retry = services.import_dahahi_records(
            self.conn, [dict(variant)], "D1")
        self.assertEqual(retry["skipped"], 1)
        self.assertEqual(self.checkin_count(), 1)

    def test_failed_fullwidth_key_not_checked_in(self):
        result = services.import_dahahi_records(
            self.conn,
            [self.record(1, **{"ｓｔａｔｕｓ": "failed"})], "D1")
        self.assertEqual(result["checkin"], 0)
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(self.checkin_count(), 0)

    def test_list_key_variants(self):
        rec = self.record()
        for data in (
            {"ｄａｔａ": [rec]},
            {"attendance list": [rec]},
            {"attendance.list": [rec]},
            {"attendance＿list": [rec]},
        ):
            with self.subTest(data=list(data)):
                self.assertEqual(
                    services._extract_dahahi_records(data), [rec])


class EnvelopePageVariantTest(Audit116Base):
    def test_envelope_error_value_variants_not_imported(self):
        rec = self.record()
        for envelope in (
            {"success": "ｆａｌｓｅ"},
            {"success": "fa\u200blse"},
            {"status": "ｅｒｒｏｒ"},
            {"error\u200b_message": "bad key"},
        ):
            data = {**envelope, "data": [rec]}
            with self.subTest(envelope=envelope):
                self.assertIsNone(
                    services._extract_dahahi_records(data))

    def test_page_info_wrapper_variants(self):
        for data in (
            {"payload": {"data": [1], "total": 5}},
            {"response": {"data": [1], "total": 5}},
            {"page": {"total": 5, "total_pages": 3}},
            {"data": [1], "paging": {"total": 5}},
        ):
            with self.subTest(data=data):
                self.assertEqual(
                    services._dahahi_page_info(data)["total"], 5)
        self.assertTrue(services._dahahi_page_info(
            {"meta": {"has_next": "ｔｒｕｅ"}})["has_next"])

    def test_sync_paginates_on_total_inside_payload(self):
        self.configure()
        records = [self.record(1), self.record(2)]

        def fetch(url, headers, params):
            page = params.get("page", 1)
            return {"payload": {"data": [records[page - 1]], "total": 2}}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(result["total"], 2)
        self.assertNotIn("chưa lấy hết", result["status"])


class SettingsVariantTest(Audit116Base):
    def test_stored_settings_variants_sync_canonical(self):
        last_sync = datetime.now() - timedelta(days=2)
        raw = {
            "dahahi_enabled": "ｙｅｓ",
            "dahahi_domain": "ｈｔｔｐｓ://ｅｘａｍｐｌｅ.com/dahahi",
            "dahahi_api_url": "ｈｔｔｐｓ://ｅｘａｍｐｌｅ.com/api\u200b",
            "dahahi_app_key": "ａｐｐｋｅｙ",
            "dahahi_secret_key": "ｓｅｃｒｅｔ\u200bkey",
            "dahahi_device_code": "Ｄ１",
            "dahahi_poll_minutes": "１５",
            "dahahi_last_sync_at": last_sync.strftime("%d-%m-%Y %H:%M:%S"),
            "dahahi_last_attempt_at": "",
            "dahahi_last_status": "",
        }
        for key, value in raw.items():
            services.set_setting(self.conn, key, value)
        self.conn.commit()
        settings = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertEqual(settings["domain"], "https://example.com/dahahi")
        self.assertEqual(settings["api_url"], "https://example.com/api")
        self.assertEqual(settings["app_key"], "appkey")
        self.assertEqual(settings["secret_key"], "secretkey")
        self.assertEqual(settings["device_code"], "D1")
        self.assertEqual(
            services.get_dahahi_settings(
                self.conn, for_role="staff")["domain"],
            "https://example.com")
        captured = {}

        def fetch(url, headers, params):
            captured.update(url=url, headers=headers, params=params)
            return {"data": []}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertTrue(result["ok"])
        self.assertEqual(captured["url"], "https://example.com/api")
        self.assertEqual(
            captured["headers"]["Authorization"], "Bearer secretkey")
        self.assertEqual(captured["headers"]["X-App-Key"], "appkey")
        self.assertEqual(captured["headers"]["X-Device-Code"], "D1")
        self.assertEqual(
            captured["params"]["from"],
            last_sync.strftime("%Y-%m-%d %H:%M:%S"))

    def test_update_settings_fullwidth_inputs_canonical(self):
        saved = services.update_dahahi_settings(self.conn, {
            "enabled": True,
            "domain": "ｈｔｔｐｓ://ｅｘａｍｐｌｅ.com",
            "api_url": "https://example.com/ａｐｉ",
            "app_key": "ａｐｐ",
            "secret_key": "ｓｅｃｒｅｔ",
            "device_code": "Ｄ１",
            "poll_minutes": "１５",
        })
        self.assertEqual(saved["domain"], "https://example.com")
        self.assertEqual(saved["api_url"], "https://example.com/api")
        self.assertEqual(saved["app_key"], "app")
        self.assertEqual(saved["device_code"], "D1")
        self.assertEqual(saved["poll_minutes"], 15)
        self.assertEqual(
            services.get_dahahi_settings(
                self.conn, include_secret=True)["secret_key"], "secret")


class EventTimeVariantTest(Audit116Base):
    def test_dot_and_split_event_time_variants(self):
        moment = (datetime.now() - timedelta(minutes=90)).replace(
            microsecond=0)
        self.assertEqual(
            services._parse_event_datetime(
                moment.strftime("%d.%m.%Y %H:%M:%S")), moment)
        cases = (
            {"date": moment.strftime("%d.%m.%Y"),
             "time": moment.strftime("%H:%M:%S")},
            {"date": moment.strftime("%Y.%m.%d"),
             "time": moment.strftime("%H:%M:%S")},
            {"attenDate": moment.strftime("%Y-%m-%d"),
             "attenTime": moment.strftime("%H:%M:%S")},
            {"date": moment.strftime("%Y-%m-%d"),
             "time": moment.strftime("%H:%M:%S").translate(
                 str.maketrans("0123456789:", "０１２３４５６７８９："))},
        )
        for rec in cases:
            with self.subTest(rec=rec):
                self.assertEqual(
                    services._dahahi_event_time(rec), moment)


class FetchVariantTest(Audit116Base):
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

    def test_fetch_raw_deflate_charset_spaces_double_encoded(self):
        body = json.dumps({"data": []}).encode()
        raw_deflate = zlib.compress(body)[2:-4]
        self.assertEqual(
            self.fetch_with(
                raw_deflate, {"Content-Encoding": "deflate"}),
            {"data": []})
        self.assertEqual(
            self.fetch_with(
                json.dumps({"data": []}).encode("utf-16"),
                {"Content-Type": "application/json; charset = utf-16"}),
            {"data": []})
        triple = json.dumps(json.dumps(json.dumps({"data": []})))
        self.assertEqual(
            self.fetch_with(triple.encode(), {}), {"data": []})


class ImportEndpointVariantTest(Audit116Base):
    def test_import_endpoint_accepts_list_key_variants(self):
        self.configure()
        handler = server.QLGymHandler.__new__(server.QLGymHandler)
        with mock.patch.object(
                server, "get_token_user",
                return_value={"id": 1, "role": "admin"}):
            result = handler.route_write(
                self.conn, "POST", "/api/dahahi/import",
                {"attendanceList": [self.record(1), "junk"]},
                {"id": 1, "role": "admin"}, bearer="tok")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(result["rejected"], 1)

    def test_import_endpoint_envelope_error_rejected(self):
        self.configure()
        handler = server.QLGymHandler.__new__(server.QLGymHandler)
        with mock.patch.object(
                server, "get_token_user",
                return_value={"id": 1, "role": "admin"}):
            with self.assertRaises(services.GymError):
                handler.route_write(
                    self.conn, "POST", "/api/dahahi/import",
                    {"success": "ｆａｌｓｅ", "data": [self.record(1)]},
                    {"id": 1, "role": "admin"}, bearer="tok")
        self.assertEqual(self.checkin_count(), 0)


if __name__ == "__main__":
    unittest.main()
