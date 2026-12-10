"""Vòng 71: đồng bộ DAHAHI sâu lần ba.

- Mã nhận diện/mã sự kiện/device chứa ký tự vô hình lách _clean_scan_code:
  face_events lưu external_event_id rỗng, chống trùng không khớp.
- Scheme viết hoa HTTPS:// được lưu nhưng đồng bộ prepend thêm https://.
- Endpoint đoán phân trang lỗi hoặc chỉ có bản ghi invalid bị coi rỗng
  thành công, đẩy last_sync qua mất dữ liệu.
- Envelope success=failed/status=unauthorized/code=FAILURE vẫn nhập;
  khóa events/content/attendance_logs không nhận; next_cursor/links.next
  không được coi còn trang nên đẩy mốc qua phần chưa lấy.
- _fetch_dahahi_json đọc không giới hạn, JSON lồng sâu vỡ RecursionError,
  gzip không giải, redirect sang host khác mang theo Secret Key.
- Poll tự động: last_sync tương lai không bao giờ tới hạn để tự sửa;
  đồng bộ lỗi/chưa hết dữ liệu thử lại mỗi 30 giây thay vì poll_minutes.
- App key/Secret/device/domain chứa ký tự vô hình/bidi/không ASCII lưu
  nguyên, vỡ header hoặc chèn nhật ký/hiển thị đảo chiều.
"""
from __future__ import annotations

import gzip
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import services
from app.db import init_db


class Audit71Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test71.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12}
        )
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901007101"}
        )
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": self.plan["id"],
             "promotion_id": None},
        )
        start = (datetime.now() - timedelta(days=30)).date().isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start, sub["id"]),
        )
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
            "attenTime": self.ago(minutes=90 - index * 10),
            "attenId": f"E{index}",
        }
        rec.update(extra)
        return rec

    def configure(self, **extra):
        payload = {"enabled": True, "secret_key": "secret",
                   "device_code": "D1"}
        payload.update(extra)
        return services.update_dahahi_settings(self.conn, payload)

    def checkin_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]


class InvisibleCodeTest(Audit71Base):
    def test_invisible_event_id_stored_and_deduped(self):
        rec = self.record(attenId="E\u200b1")
        first = services.import_dahahi_records(self.conn, [rec], "D1")
        self.assertEqual(first["checkin"], 1)
        stored = self.conn.execute(
            "SELECT external_event_id FROM face_events").fetchone()[0]
        self.assertTrue(stored)
        self.assertNotIn("\u200b", stored)
        # Gửi lại cùng mã nhưng giờ đã sửa muộn hơn: vẫn là cùng lượt,
        # không toggle check-out oan.
        retry = dict(rec, attenTime=self.ago(minutes=20))
        second = services.import_dahahi_records(self.conn, [retry], "D1")
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(second["checkout"], 0)

    def test_invisible_identifier_falls_back_to_valid_key(self):
        rec = {
            "employee_code": "HV\u200b0001",
            "member_code": self.member["code"],
            "attenTime": self.ago(minutes=60),
            "attenId": "E9",
        }
        self.assertEqual(
            services._dahahi_identifier(rec), self.member["code"])
        result = services.import_dahahi_records(self.conn, [rec], "D1")
        self.assertEqual(result["checkin"], 1)

    def test_invisible_device_code_event_id_stored(self):
        rec = self.record()
        del rec["attenId"]
        services.import_dahahi_records(self.conn, [rec], "D\u200b1")
        stored = self.conn.execute(
            "SELECT external_event_id FROM face_events").fetchone()[0]
        self.assertTrue(stored)
        self.assertNotIn("\u200b", stored)


class UppercaseSchemeTest(Audit71Base):
    def test_uppercase_scheme_not_double_prefixed(self):
        self.configure(api_url="HTTPS://example.com/api")
        urls = []
        services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: (urls.append(u), {"data": []})[1],
        )
        self.assertEqual(urls, ["https://example.com/api"])

    def test_legacy_uppercase_domain_syncs(self):
        self.configure(domain="example.com")
        services.set_setting(
            self.conn, "dahahi_domain", "Http://192.168.1.50:8080")
        urls = []
        services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: (urls.append(u), {"data": [self.record()]})[1],
        )
        self.assertEqual(urls[0], "http://192.168.1.50:8080/api/attendance")
        self.assertEqual(self.checkin_count(), 1)


class GuessedEndpointLossTest(Audit71Base):
    def test_pagination_fetch_error_not_empty_success(self):
        self.configure(domain="example.com")

        def fetch(url, headers, params):
            if url.endswith("/api/attendance"):
                if params.get("page") == 2:
                    raise urllib.error.URLError("down")
                return {"total": 2, "data": [self.record()]}
            return {"data": []}

        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], "")
        self.assertEqual(self.checkin_count(), 0)

    def test_invalid_only_records_not_empty_success(self):
        self.configure(domain="example.com")

        def fetch(url, headers, params):
            if url.endswith("/api/attendance"):
                return {"data": [{"employee_code": "HV9999"}]}
            return {"data": []}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertTrue(result["url"].endswith("/api/attendance"))
        self.assertEqual(result["rejected"], 1)
        self.assertIn("lỗi 1", result["status"])


class EnvelopeVariantTest(Audit71Base):
    def test_more_error_envelopes_not_imported(self):
        self.configure(api_url="https://example.com/api")
        for envelope in (
            {"success": "failed"},
            {"success": "error"},
            {"ok": "error"},
            {"status": "unauthorized"},
            {"status": "forbidden"},
            {"code": "FAILURE"},
            {"error_code": "E401"},
        ):
            data = {**envelope, "data": [self.record()]}
            with self.subTest(envelope=envelope):
                with self.assertRaises(services.GymError):
                    services.sync_dahahi(
                        self.conn, fetcher=lambda u, h, p, d=data: d)
        self.assertEqual(self.checkin_count(), 0)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_more_list_keys_import(self):
        self.configure(api_url="https://example.com/api")
        for index, key in enumerate(
            ("events", "content", "attendance_logs", "checkin_logs"),
            start=1,
        ):
            data = {key: [self.record(index)]}
            with self.subTest(key=key):
                result = services.sync_dahahi(
                    self.conn, fetcher=lambda u, h, p, d=data: d)
                self.assertEqual(result["total"], 1)

    def test_next_cursor_marks_incomplete(self):
        self.configure(api_url="https://example.com/api")
        for extra in (
            {"next_cursor": "abc"},
            {"next": "https://example.com/api?page=2"},
            {"links": {"next": "https://example.com/api?page=2"}},
        ):
            services.set_setting(self.conn, "dahahi_last_sync_at", "")
            self.conn.commit()
            data = {"data": [self.record()], **extra}
            with self.subTest(extra=extra):
                result = services.sync_dahahi(
                    self.conn, fetcher=lambda u, h, p, d=data: d)
                self.assertIn("chưa lấy hết", result["status"])
                self.assertEqual(
                    services.get_dahahi_settings(self.conn)["last_sync_at"],
                    "",
                )


class FetchHardeningTest(Audit71Base):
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

    def test_fetch_caps_size_and_depth(self):
        huge = b'{"data": "' + b"x" * 5_100_000 + b'"}'
        opener = mock.Mock()
        opener.open.return_value = self.FakeResponse(huge)
        with mock.patch.object(
            services.urllib.request, "build_opener", return_value=opener,
        ):
            with self.assertRaises(ValueError):
                services._fetch_dahahi_json(
                    "https://example.com/api", {}, {})
        deep = {"data": []}
        cur = deep
        for _ in range(300):
            cur["data"] = {"data": []}
            cur = cur["data"]
        opener = mock.Mock()
        opener.open.return_value = self.FakeResponse(
            json.dumps(deep).encode())
        with mock.patch.object(
            services.urllib.request, "build_opener", return_value=opener,
        ):
            with self.assertRaises(ValueError):
                services._fetch_dahahi_json(
                    "https://example.com/api", {}, {})

    def test_extract_deep_nesting_no_recursion(self):
        deep = {"data": []}
        cur = deep
        for _ in range(3000):
            cur["data"] = {"data": []}
            cur = cur["data"]
        self.assertIsNone(services._extract_dahahi_records(deep))

    def test_fetch_gzip_and_unicode_path(self):
        body = gzip.compress(json.dumps({"data": []}).encode())
        captured = {}

        def fake_open(request, timeout=0):
            captured["url"] = request.full_url
            return self.FakeResponse(
                body, {"Content-Encoding": "gzip"})

        opener = mock.Mock()
        opener.open.side_effect = fake_open
        with mock.patch.object(
            services.urllib.request, "build_opener", return_value=opener):
            data = services._fetch_dahahi_json(
                "https://example.com/cà phê", {}, {"q": "mặt"})
        self.assertEqual(data, {"data": []})
        self.assertNotIn("à", captured["url"])
        self.assertNotIn(" ", captured["url"])

    def test_redirect_cross_host_blocked(self):
        handler = services._DahahiRedirectHandler()
        request = services.urllib.request.Request(
            "https://example.com/api",
            headers={"Authorization": "Bearer secret"},
        )
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(
                request, None, 302, "Found", {},
                "https://evil.example.net/api",
            )
        same = handler.redirect_request(
            request, None, 302, "Found", {},
            "https://example.com/api2",
        )
        self.assertIsNotNone(same)


class PollDueTest(Audit71Base):
    def test_future_last_sync_is_due(self):
        settings = {
            "enabled": True, "domain": "example.com", "api_url": "",
            "poll_minutes": 10,
            "last_sync_at": (datetime.now() + timedelta(days=1)).strftime(
                "%Y-%m-%d %H:%M:%S"),
            "last_attempt_at": "",
        }
        self.assertTrue(services.dahahi_sync_due(settings))

    def test_recent_attempt_not_due(self):
        now = datetime.now()
        settings = {
            "enabled": True, "domain": "example.com", "api_url": "",
            "poll_minutes": 10, "last_sync_at": "",
            "last_attempt_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.assertFalse(services.dahahi_sync_due(settings, now=now))
        later = now + timedelta(minutes=11)
        self.assertTrue(services.dahahi_sync_due(settings, now=later))

    def test_failed_sync_records_attempt(self):
        self.configure(api_url="https://example.com/api", poll_minutes=10)
        with self.assertRaises(services.GymError):
            services.sync_dahahi(
                self.conn,
                fetcher=lambda u, h, p: (_ for _ in ()).throw(
                    urllib.error.URLError("down")),
            )
        settings = services.get_dahahi_settings(self.conn)
        self.assertTrue(settings["last_attempt_at"])
        self.assertFalse(services.dahahi_sync_due(settings))


class SettingsInvisibleTest(Audit71Base):
    def test_invisible_and_non_ascii_settings_rejected(self):
        self.configure(domain="example.com")
        for payload in (
            {"device_code": "D\u200b1"},
            {"app_key": "k\u202eey"},
            {"secret_key": "sécret"},
            {"domain": "exa\u200bmple.com"},
            {"api_url": "https://example.com/\u202eapi"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(self.conn, payload)


if __name__ == "__main__":
    unittest.main()
