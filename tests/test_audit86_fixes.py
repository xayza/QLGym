"""Vòng 86: đồng bộ DAHAHI sâu lần bốn.

- Phân trang: page_size tăng theo số bản ghi đã lấy làm máy chủ bỏ qua
  một đoạn bản ghi; total đã đủ mà has_next cũ vẫn báo chưa lấy hết mãi.
- Envelope/metadata biến thể: error rỗng chặn đồng bộ, status=false/0
  vẫn nhập, code=201 bị coi lỗi, cursor số/links HAL/total nghìn chấm
  không nhận diện.
- Payload biến thể: memberId/card_no, event_time/checkin_time, ngày và
  giờ tách riêng, epoch micro giây, atten_id/uuid không nhận diện.
- Bản ghi của thiết bị khác trùng attenId bị chống trùng nuốt; bản ghi
  máy báo nhận diện thất bại vẫn điểm danh.
- Cài đặt cũ enabled="true" thành tắt; sửa cài đặt xong poll vẫn chờ
  hết chu kỳ của lượt thử lỗi trước; last_sync dạng T không tiến mốc.
- Endpoint đoán trả danh sách toàn rác rồi endpoint khác rỗng vẫn báo
  thành công đẩy mốc; fetch không đọc charset/JSON bọc chuỗi; redirect
  cùng host khác cổng mang theo Secret Key.
"""
from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import services
from app.db import init_db


class Audit86Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test86.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901008601"})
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
            "attenTime": self.ago(minutes=200 - index * 10),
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


class PaginationTest(Audit86Base):
    def test_page_size_stays_initial_page_size(self):
        self.configure()
        all_records = [self.record(i) for i in range(1, 7)]

        def fetch(url, headers, params):
            page = params.get("page", 1)
            size = params.get("page_size", 2)
            return {"total": 6,
                    "data": all_records[(page - 1) * size:page * size]}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(result["total"], 6)
        self.assertNotIn("chưa lấy hết", result["status"])
        self.assertTrue(
            services.get_dahahi_settings(self.conn)["last_sync_at"])

    def test_total_reached_overrides_stale_has_next(self):
        self.configure()

        def fetch(url, headers, params):
            if params.get("page") == 2:
                return {"total": 1, "data": [], "has_next": False}
            return {"total": 1, "data": [self.record()], "has_next": True}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertNotIn("chưa lấy hết", result["status"])
        self.assertTrue(
            services.get_dahahi_settings(self.conn)["last_sync_at"])


class EnvelopeMetadataTest(Audit86Base):
    def test_envelope_variants(self):
        self.configure()
        for index, envelope in enumerate((
            {"error": []},
            {"error": {}},
            {"code": 201},
            {"code": "201"},
        ), start=1):
            data = {**envelope, "data": [self.record(index)]}
            with self.subTest(envelope=envelope):
                result = services.sync_dahahi(
                    self.conn, fetcher=lambda u, h, p, d=data: d)
                self.assertEqual(result["total"], 1)
        for envelope in (
            {"status": False},
            {"status": 0},
            {"status": "0"},
            {"status": "false"},
        ):
            data = {**envelope, "data": [self.record(9)]}
            with self.subTest(envelope=envelope):
                with self.assertRaises(services.GymError):
                    services.sync_dahahi(
                        self.conn, fetcher=lambda u, h, p, d=data: d)

    def test_page_metadata_variants(self):
        for data in (
            {"next_cursor": 123},
            {"links": {"next": {"href": "https://example.com/api?page=2"}}},
            {"has_next": 2},
            {"has_next": "on"},
        ):
            with self.subTest(data=data):
                self.assertTrue(services._dahahi_page_info(data)["has_next"])
        self.assertEqual(
            services._dahahi_page_info({"total": "1.000"})["total"], 1000)
        self.assertEqual(
            services._dahahi_page_info({"total": "1 000"})["total"], 1000)
        self.assertEqual(
            services._dahahi_page_info({"total": "3.0"})["total"], 3)


class PayloadVariantTest(Audit86Base):
    def test_identifier_time_and_event_id_variants(self):
        moment = datetime.now() - timedelta(minutes=90)
        stamp = moment.strftime("%Y-%m-%d %H:%M:%S")
        cases = [
            {"memberId": self.member["id"], "attenTime": stamp,
             "attenId": "V1"},
            {"card_no": self.member["code"], "attenTime": stamp,
             "attenId": "V2"},
            {"employee_code": self.member["code"], "event_time": stamp,
             "attenId": "V3"},
            {"employee_code": self.member["code"], "checkin_time": stamp,
             "attenId": "V4"},
            {"employee_code": self.member["code"],
             "date": moment.strftime("%Y-%m-%d"),
             "time": moment.strftime("%H:%M:%S"), "attenId": "V5"},
            {"employee_code": self.member["code"],
             "timestamp": int(moment.timestamp() * 1_000_000),
             "attenId": "V6"},
        ]
        for rec in cases:
            with self.subTest(rec=rec):
                self.assertTrue(services._dahahi_identifier(rec))
                self.assertIsNotNone(services._dahahi_event_time(rec))
        self.assertIn(
            "A1", services._dahahi_event_id(
                {"atten_id": "A1"}, self.member["code"], moment, "D1"))
        self.assertIn(
            "U1", services._dahahi_event_id(
                {"uuid": "U1"}, self.member["code"], moment, "D1"))
        # Nhập thật một bản ghi chỉ có memberId + event_time.
        result = services.import_dahahi_records(self.conn, [{
            "memberId": self.member["id"], "event_time": stamp,
            "atten_id": "V7",
        }], "D1")
        self.assertEqual(result["checkin"], 1)


class RecordDeviceStatusTest(Audit86Base):
    def test_record_device_scopes_event_id(self):
        first = services.import_dahahi_records(
            self.conn, [self.record(1, device_code="DEV-A")], "")
        second = services.import_dahahi_records(
            self.conn,
            [self.record(2, device_code="DEV-B", attenId="E1")], "")
        self.assertEqual(first["checkin"], 1)
        # Cùng attenId nhưng máy khác là lượt thật (check-out), không
        # bị chống trùng nuốt.
        self.assertEqual(second["checkout"], 1)
        self.assertEqual(second["skipped"], 0)

    def test_failed_record_not_checked_in(self):
        for index, extra in enumerate((
            {"status": "failed"},
            {"verify_result": "denied"},
            {"success": False},
        ), start=1):
            with self.subTest(extra=extra):
                result = services.import_dahahi_records(
                    self.conn, [self.record(index, **extra)], "D1")
                self.assertEqual(result["checkin"], 0)
                self.assertEqual(result["checkout"], 0)
                self.assertEqual(result["rejected"], 1)
        self.assertEqual(self.checkin_count(), 0)


class SettingsPollTest(Audit86Base):
    def test_legacy_enabled_and_attempt_cleared_on_update(self):
        self.configure(poll_minutes=1440)
        services.set_setting(self.conn, "dahahi_enabled", "true")
        services.set_setting(
            self.conn, "dahahi_last_attempt_at",
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.conn.commit()
        settings = services.get_dahahi_settings(self.conn)
        self.assertTrue(settings["enabled"])
        self.assertFalse(services.dahahi_sync_due(settings))
        # Admin sửa key xong: poll phải thử lại ngay, không chờ hết
        # chu kỳ 1440 phút của lượt thử lỗi trước.
        services.update_dahahi_settings(
            self.conn, {"secret_key": "newsecret"})
        settings = services.get_dahahi_settings(self.conn)
        self.assertEqual(settings["last_attempt_at"], "")
        self.assertTrue(services.dahahi_sync_due(settings))

    def test_last_sync_t_format_advances_and_due(self):
        self.configure(poll_minutes=10)
        legacy = (datetime.now() - timedelta(hours=2)).strftime(
            "%Y-%m-%dT%H:%M:%S")
        services.set_setting(self.conn, "dahahi_last_sync_at", legacy)
        services.set_setting(self.conn, "dahahi_last_attempt_at", "")
        self.conn.commit()
        settings = services.get_dahahi_settings(self.conn)
        self.assertTrue(services.dahahi_sync_due(settings))
        result = services.sync_dahahi(
            self.conn, fetcher=lambda u, h, p: {"data": [self.record()]})
        self.assertEqual(result["total"], 1)
        advanced = services.get_dahahi_settings(self.conn)["last_sync_at"]
        self.assertNotEqual(advanced, legacy)
        self.assertNotIn("T", advanced)


class GuessedEndpointFetchTest(Audit86Base):
    def test_junk_only_guessed_endpoint_not_empty_success(self):
        self.configure(api_url="", domain="example.com")

        def fetch(url, headers, params):
            if url.endswith("/api/attendance"):
                return {"data": ["junk"]}
            return {"data": []}

        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], "")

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

    def test_fetch_charset_and_double_encoded_json(self):
        body = json.dumps({"data": []}).encode("utf-16")
        opener = mock.Mock()
        opener.open.return_value = self.FakeResponse(
            body, {"Content-Type": "application/json; charset=utf-16"})
        with mock.patch.object(
                services.urllib.request, "build_opener",
                return_value=opener):
            self.assertEqual(
                services._fetch_dahahi_json(
                    "https://example.com/api", {}, {}),
                {"data": []})
        wrapped = json.dumps(json.dumps({"data": []})).encode()
        opener = mock.Mock()
        opener.open.return_value = self.FakeResponse(wrapped)
        with mock.patch.object(
                services.urllib.request, "build_opener",
                return_value=opener):
            self.assertEqual(
                services._fetch_dahahi_json(
                    "https://example.com/api", {}, {}),
                {"data": []})

    def test_redirect_same_host_other_port_blocked(self):
        handler = services._DahahiRedirectHandler()
        request = services.urllib.request.Request(
            "https://example.com/api",
            headers={"Authorization": "Bearer secret"})
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(
                request, None, 302, "Found", {},
                "https://example.com:8443/api")
        upgraded = services.urllib.request.Request(
            "http://example.com/api",
            headers={"Authorization": "Bearer secret"})
        self.assertIsNotNone(handler.redirect_request(
            upgraded, None, 302, "Found", {},
            "https://example.com/api"))


if __name__ == "__main__":
    unittest.main()
