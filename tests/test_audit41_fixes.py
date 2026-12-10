"""Vòng 41: đồng bộ DAHAHI sâu.

- Cài đặt DAHAHI nhận rác (enabled "false" vẫn bật, list/dict thành chuỗi,
  poll_minutes khổng lồ/lẻ, secret có khoảng trắng/xuống dòng, domain
  javascript:) lưu nguyên vào DB.
- Envelope lỗi (success=false/code khác 0) vẫn nhập dữ liệu; danh sách
  toàn phần tử không phải dict báo thành công 0 lượt và đẩy last_sync;
  data rỗng che mất records; data.list không nhận; total lồng trong data
  không phân trang.
- Bản ghi lồng data.{employee_code,attenTime} và khóa viết hoa
  EmployeeCode/AttenTime/Direction không nhận diện được.
- Phân trang quá 20 trang nhập một phần rồi đẩy last_sync qua mất phần
  còn lại; last_sync ghi giờ hoàn tất thay vì mốc "to" của cửa sổ lấy dữ
  liệu nên lượt quét phát sinh lúc đang đồng bộ bị bỏ qua lần sau.
- Mã sự kiện dài >128 bị cắt khi lưu nhưng chống trùng tra mã đầy đủ nên
  gửi lại cùng attenId ở giờ khác vẫn xử lý; lượt tương lai không có mã
  sự kiện ghi rejected trùng mỗi lần đồng bộ.
- Endpoint đoán đầu tiên trả HTTP 500 thì dừng hẳn, không thử đường còn lại.
"""
from __future__ import annotations

import base64
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db

JPEG = "data:image/jpeg;base64," + base64.b64encode(
    b"\xff\xd8\xff\xe0" + b"X" * 3000 + b"\xff\xd9"
).decode()


class Audit41Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test41.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12}
        )
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self._phone += 1
        member = services.create_member(
            self.conn,
            {"full_name": "Hội Viên", "phone": f"09010041{self._phone:02d}"},
        )
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": self.plan["id"], "promotion_id": None},
        )
        start = (datetime.now() - timedelta(days=30)).date().isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?", (start, sub["id"])
        )
        self.conn.commit()
        return services.get_member(self.conn, member["id"])

    @staticmethod
    def ago(**kwargs) -> str:
        return (datetime.now() - timedelta(**kwargs)).strftime("%Y-%m-%d %H:%M:%S")

    def configure(self, **extra):
        payload = {"enabled": True, "secret_key": "secret", "device_code": "D1"}
        payload.update(extra)
        return services.update_dahahi_settings(self.conn, payload)


class SettingsTest(Audit41Base):
    def test_garbage_settings_rejected_and_not_stored(self):
        self.configure(domain="example.com")
        bad_payloads = [
            {"enabled": "false", "domain": ["x"]},
            {"enabled": True, "domain": "javascript:alert(1)"},
            {"enabled": True, "api_url": "ftp://example.com/api"},
            {"enabled": True, "app_key": "k" * 100000},
            {"enabled": True, "secret_key": "a b\nc"},
            {"enabled": True, "device_code": {"d": 1}},
            {"enabled": True, "poll_minutes": 1.9},
            {"enabled": True, "poll_minutes": 10**30},
            {"enabled": True, "poll_minutes": True},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:60]):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(self.conn, payload)
        settings = services.get_dahahi_settings(self.conn)
        self.assertEqual(settings["domain"], "example.com")
        self.assertTrue(settings["enabled"])

    def test_enabled_false_string_and_valid_domain_with_port(self):
        settings = services.update_dahahi_settings(
            self.conn,
            {
                "enabled": "false",
                "domain": "example.com:8080",
                "secret_key": "secret",
                "poll_minutes": "15",
            },
        )
        self.assertFalse(settings["enabled"])
        self.assertEqual(settings["domain"], "example.com:8080")
        self.assertEqual(settings["poll_minutes"], 15)


class ExtractShapeTest(Audit41Base):
    def test_error_envelope_not_imported(self):
        member = self.member()
        self.configure(api_url="https://example.com/api")
        for envelope in (
            {"success": False, "message": "bad key"},
            {"code": 401, "message": "unauthorized"},
            {"status": "error", "message": "boom"},
        ):
            data = {
                **envelope,
                "data": [
                    {"employee_code": member["code"], "attenTime": self.ago(hours=2), "attenId": "E1"}
                ],
            }
            with self.subTest(envelope=envelope):
                with self.assertRaises(services.GymError):
                    services.sync_dahahi(self.conn, fetcher=lambda u, h, p, d=data: d)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM checkins").fetchone()[0], 0
        )
        self.assertEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_non_dict_list_not_false_success(self):
        self.configure(api_url="https://example.com/api")
        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=lambda u, h, p: ["junk", 123, None])
        self.assertEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_empty_data_does_not_hide_records_and_list_key(self):
        member = self.member()
        record = {"employee_code": member["code"], "attenTime": self.ago(hours=2), "attenId": "R1"}
        self.assertEqual(
            services._extract_dahahi_records({"data": [], "records": [record]}), [record]
        )
        self.assertEqual(
            services._extract_dahahi_records({"data": {"list": [record]}}), [record]
        )

    def test_nested_total_paginates(self):
        member = self.member()
        self.configure(api_url="https://example.com/api")
        base = datetime.now() - timedelta(hours=5)
        calls = []

        def fetcher(url, headers, params):
            page = params.get("page", 1)
            calls.append(page)
            moment = (base + timedelta(minutes=page * 10)).strftime("%Y-%m-%d %H:%M:%S")
            return {
                "data": {
                    "total": 3,
                    "records": [
                        {"employee_code": member["code"], "attenTime": moment, "attenId": f"T{page}"}
                    ],
                }
            }

        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(result["total"], 3)


class RecordShapeTest(Audit41Base):
    def test_nested_and_capitalized_record_fields(self):
        member = self.member()
        # Neo vào giữa trưa hôm qua: giờ tương đối theo phút chạy gần
        # nửa đêm thì lượt vào hôm qua, lượt ra hôm nay quá ân hạn
        # 30 phút bị rejected (test rớt theo giờ chạy, không phải lỗi).
        base = (datetime.now() - timedelta(days=1)).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        records = [
            {"data": {"employee_code": member["code"], "attenTime": (base - timedelta(minutes=50)).strftime("%Y-%m-%d %H:%M:%S")}, "attenId": "N1"},
            {
                "EmployeeCode": member["code"],
                "AttenTime": (base - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
                "Direction": "checkout",
                "AttenImage": JPEG,
                "attenId": "N2",
            },
        ]
        result = services.import_dahahi_records(self.conn, records, "D1")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(result["checkout"], 1)
        self.assertEqual(result["rejected"], 0)
        avatar = self.conn.execute(
            "SELECT avatar_path FROM members WHERE id = ?", (member["id"],)
        ).fetchone()[0]
        self.assertTrue(str(avatar).startswith("/faces/"), avatar)


class PaginationAndWindowTest(Audit41Base):
    def test_incomplete_pagination_does_not_advance_last_sync(self):
        member = self.member()
        self.configure(api_url="https://example.com/api")
        base = datetime.now() - timedelta(hours=5)

        def fetcher(url, headers, params):
            page = params.get("page", 1)
            moment = (base + timedelta(minutes=page)).strftime("%Y-%m-%d %H:%M:%S")
            return {
                "total": 100,
                "data": [
                    {"employee_code": member["code"], "attenTime": moment, "attenId": f"P{page}"}
                ],
            }

        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(result["total"], 20)
        self.assertEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")
        self.assertIn("chưa lấy hết", result["status"])

    def test_last_sync_is_fetch_window_end(self):
        self.configure(api_url="https://example.com/api")
        captured = {}

        def fetcher(url, headers, params):
            captured.update(params)
            time.sleep(1.05)
            return []

        services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_sync_at"], captured["to"]
        )


class EventIdTest(Audit41Base):
    def test_huge_event_id_dedup_consistent(self):
        member = self.member()
        first = {"employee_code": member["code"], "attenTime": self.ago(hours=3), "attenId": "X" * 200}
        again = {"employee_code": member["code"], "attenTime": self.ago(hours=2), "attenId": "X" * 200}
        self.assertEqual(services.import_dahahi_records(self.conn, [first], "D1")["checkin"], 1)
        result = services.import_dahahi_records(self.conn, [again], "D1")
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["checkout"], 0)

    def test_future_record_without_id_not_spammed(self):
        member = self.member()
        future = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        record = {"employee_code": member["code"], "attenTime": future}
        for _ in range(3):
            result = services.import_dahahi_records(self.conn, [record], "D1")
            self.assertEqual(result["rejected"], 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM face_events").fetchone()[0], 1
        )


class GuessedEndpointTest(Audit41Base):
    def test_http_500_on_guessed_endpoint_tries_next(self):
        member = self.member()
        self.configure(domain="example.com")
        seen = []

        def fetcher(url, headers, params):
            seen.append(url)
            if url.endswith("/api/attendance"):
                raise urllib.error.HTTPError(url, 500, "err", None, None)
            return [
                {"employee_code": member["code"], "attenTime": self.ago(hours=2), "attenId": "G1"}
            ]

        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(len(seen), 2)


if __name__ == "__main__":
    unittest.main()
