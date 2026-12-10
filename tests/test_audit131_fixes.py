"""Vòng 131: đồng bộ DAHAHI sâu lần bảy.

- Envelope lỗi qua message/msg/detail/errors, trạng thái pending/partial
  và error_code dạng AUTH_401 vẫn nhập lượt quét + đẩy mốc.
- Mã người/thiết bị placeholder (0/unknown/N/A) che mã hợp lệ ở khóa
  sau; khóa badge/card/user_code, punch/scan/access id, terminal/machine
  không nhận diện.
- Bản ghi nhận diện thất bại qua verify/match/recognition/auth/face
  status và giá trị cancelled/timeout/no-face-detected vẫn điểm danh.
- Khóa danh sách attendanceRecords/punchLogs/body/responseData... và
  metadata next_page_url/total_rows/has_next=y bị bỏ, mất trang sau.
- Giờ sự kiện kèm ICT/GMT/UTC+7, tên tháng, RFC 2822, ngày+giờ tách
  dạng compact/24:00/số không parse được.
- URL API đời cũ chứa credential/query token lọt vào kết quả/trạng
  thái/lỗi đồng bộ trả cho nhân viên.
"""
from __future__ import annotations

import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit131Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test131.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901010131"})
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


class EnvelopeVariantTest(Audit131Base):
    def test_message_errors_detail_envelopes_not_imported(self):
        rec = self.record()
        for data in (
            {"message": "Invalid token", "data": [rec]},
            {"msg": "error", "data": [rec]},
            {"message": "Token không hợp lệ", "data": [rec]},
            {"detail": "Unauthorized", "data": [rec]},
            {"errors": ["bad key"], "data": [rec]},
            {"errors": {"auth": "denied"}, "data": [rec]},
            {"status": "pending", "data": [rec]},
            {"status": "processing", "data": [rec]},
            {"success": "partial", "data": [rec]},
            {"error_code": "AUTH_401", "data": [rec]},
            {"error_code": "401_UNAUTHORIZED", "data": [rec]},
        ):
            with self.subTest(data={k: v for k, v in data.items()
                                    if k != "data"}):
                self.assertIsNone(
                    services._extract_dahahi_records(data))
        # Envelope thành công kèm message/errors rỗng vẫn nhập bình thường.
        for data in (
            {"message": "Success", "data": [rec]},
            {"message": "OK", "errors": [], "data": [rec]},
            {"detail": "ok", "data": [rec]},
        ):
            with self.subTest(data=list(data)):
                self.assertEqual(
                    services._extract_dahahi_records(data), [rec])


class PlaceholderAndKeyVariantTest(Audit131Base):
    def test_placeholder_identifier_and_device_fall_through(self):
        code = self.member["code"]
        for placeholder in ("0", "-1", "unknown", "N/A", "null", "-"):
            with self.subTest(placeholder=placeholder):
                self.assertEqual(
                    services._dahahi_identifier(
                        {"employee_code": placeholder,
                         "member_code": code}),
                    code)
                self.assertEqual(
                    services._dahahi_record_device(
                        {"device_code": placeholder,
                         "device_sn": "SN1"}),
                    "SN1")
        # attenId placeholder ở tầng ngoài không che mã thật lồng trong.
        self.assertEqual(
            services._dahahi_event_id(
                {"attenId": 0, "data": {"attenId": "E9"}},
                code, None, "D1"),
            "dahahi:D1:E9")

    def test_identifier_event_device_key_variants(self):
        code = self.member["code"]
        for key in ("badge_id", "card_id", "user_code", "emp_code",
                    "member_no", "staff_no", "person_no"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_identifier({key: code}), code)
        for key in ("punch_id", "scan_id", "access_id",
                    "face_event_id", "attendance_record_id"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_event_id(
                        {key: "E9"}, code, None, "D1"),
                    "dahahi:D1:E9")
        for key in ("terminal_id", "machine_id", "device_serial",
                    "terminal_code", "machine_code"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_record_device({key: "SN1"}), "SN1")

    def test_placeholder_record_imports_real_member(self):
        result = services.import_dahahi_records(
            self.conn,
            [self.record(1, employee_code="unknown",
                         member_code=self.member["code"])],
            "D1")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(self.checkin_count(), 1)


class FailedRecordVariantTest(Audit131Base):
    def test_failed_keys_and_values_not_checked_in(self):
        for key in ("verify_status", "match_status",
                    "recognition_status", "auth_status", "face_status",
                    "liveness_result"):
            with self.subTest(key=key):
                self.assertTrue(
                    services._dahahi_record_failed({key: "failed"}))
        for value in ("cancelled", "canceled", "timeout", "expired",
                      "no_face_detected", "face_not_detected",
                      "low_quality", "spoof_detected",
                      "liveness_failed", "unmatched", "mismatch"):
            with self.subTest(value=value):
                self.assertTrue(
                    services._dahahi_record_failed({"status": value}))
        result = services.import_dahahi_records(
            self.conn,
            [self.record(1, verify_status="no_face_detected")], "D1")
        self.assertEqual(result["checkin"], 0)
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(self.checkin_count(), 0)


class ListAndPaginationVariantTest(Audit131Base):
    def test_list_key_variants(self):
        rec = self.record()
        for key in ("attendanceRecords", "punchLogs", "scanLogs",
                    "faceLogs", "accessLogs", "entries", "history",
                    "responseData", "resultData", "dataList",
                    "recordList"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._extract_dahahi_records({key: [rec]}),
                    [rec])
        self.assertEqual(
            services._extract_dahahi_records({"body": {"data": [rec]}}),
            [rec])
        self.assertEqual(
            services._extract_dahahi_records({"body": [rec]}), [rec])

    def test_pagination_metadata_variants(self):
        rec = self.record()
        info = services._dahahi_page_info(
            {"data": [rec], "next_page_url": "https://x.example/?page=2"})
        self.assertTrue(info["has_next"])
        info = services._dahahi_page_info(
            {"data": [rec], "total_rows": 5})
        self.assertEqual(info["total"], 5)
        info = services._dahahi_page_info(
            {"data": [rec], "has_next": "y"})
        self.assertTrue(info["has_next"])
        info = services._dahahi_page_info(
            {"data": [rec], "pager": {"total": 5, "total_pages": 3}})
        self.assertEqual((info["total"], info["total_pages"]), (5, 3))


class EventTimeVariantTest(Audit131Base):
    def test_timezone_suffix_and_month_name(self):
        expected_ict = datetime(
            2026, 12, 9, 10, 0,
            tzinfo=timezone(timedelta(hours=7)),
        ).astimezone().replace(tzinfo=None)
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 10:00:00 ICT"),
            expected_ict)
        self.assertEqual(
            services._parse_event_datetime("2026-12-09 10:00:00 UTC+7"),
            expected_ict)
        expected_gmt = datetime(
            2026, 12, 9, 3, 0, tzinfo=timezone.utc,
        ).astimezone().replace(tzinfo=None)
        self.assertEqual(
            services._parse_event_datetime(
                "Wed, 09 Dec 2026 03:00:00 GMT"),
            expected_gmt)
        self.assertEqual(
            services._parse_event_datetime("09 Dec 2026 10:00:00"),
            datetime(2026, 12, 9, 10, 0))
        self.assertEqual(
            services._parse_event_datetime("Dec 09, 2026 10:00:00"),
            datetime(2026, 12, 9, 10, 0))

    def test_split_compact_and_midnight(self):
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "20261209", "time": "100000"}),
            datetime(2026, 12, 9, 10, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": 20261209, "time": "10:00"}),
            datetime(2026, 12, 9, 10, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "2026-12-09", "time": "24:00"}),
            datetime(2026, 12, 10, 0, 0))


class SyncUrlLeakTest(Audit131Base):
    def _legacy_api_url(self):
        self.configure()
        services.set_setting(
            self.conn, "dahahi_api_url",
            "https://user:pass@host.example/api?key=xyz")
        self.conn.commit()

    def test_success_result_url_has_no_credential(self):
        self._legacy_api_url()
        result = services.sync_dahahi(
            self.conn, fetcher=lambda url, headers, params: {"data": []})
        self.assertNotIn("pass", repr(result))
        self.assertNotIn("key=xyz", repr(result))
        self.assertIn("host.example", result["url"])

    def test_error_status_has_no_credential(self):
        self._legacy_api_url()

        def fetch(url, headers, params):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)

        with self.assertRaises(services.GymError) as ctx:
            services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertNotIn("pass", str(ctx.exception))
        self.assertNotIn("key=xyz", str(ctx.exception))
        status = services.get_setting(
            self.conn, services.DAHAHI_SETTING_KEYS["last_status"])
        self.assertNotIn("pass", status)
        self.assertNotIn("key=xyz", status)


if __name__ == "__main__":
    unittest.main()
