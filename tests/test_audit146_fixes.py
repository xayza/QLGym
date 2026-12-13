"""Vòng 146: DAHAHI sâu lần tám.

- Khóa payload cài đặt camelCase/toàn giác bị bỏ qua lặng lẽ.
- Envelope lỗi qua status_code/http_status/status timeout/message
  hết hạn vẫn nhập lượt quét.
- Khóa danh sách scan_records/... và cursor next_token bị bỏ.
- Khóa mã người/thiết bị/sự kiện biến thể *_no/scanner_id không nhận.
- Khóa giờ *_at/record_time, ngày+giờ tách tên tháng/lẻ giây và
  direction arrival/clock_out không nhận.
- Bản ghi nhận diện thất bại unverified/face_mismatch vẫn điểm danh;
  enabled lưu "enabled"/"active" bị coi tắt.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit146Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test146.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901010146"})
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

    def checkin_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]


class SettingsPayloadTest(Audit146Base):
    def test_camel_case_payload_saved(self):
        services.update_dahahi_settings(self.conn, {
            "enabled": True,
            "apiUrl": "https://example.com/api",
            "appKey": "appkey",
            "secretKey": "secret",
            "deviceCode": "D9",
            "pollMinutes": 15,
        })
        settings = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertEqual(settings["api_url"], "https://example.com/api")
        self.assertEqual(settings["app_key"], "appkey")
        self.assertEqual(settings["secret_key"], "secret")
        self.assertEqual(settings["device_code"], "D9")
        self.assertEqual(settings["poll_minutes"], 15)

    def test_fullwidth_and_separator_payload_saved(self):
        services.update_dahahi_settings(self.conn, {
            "ａｐｉ＿ｕｒｌ": "https://example.com/api",
            "secret-key": "secret",
            "device.code": "D8",
            "poll minutes": "２０",
        })
        settings = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertEqual(settings["api_url"], "https://example.com/api")
        self.assertEqual(settings["secret_key"], "secret")
        self.assertEqual(settings["device_code"], "D8")
        self.assertEqual(settings["poll_minutes"], 20)

    def test_expected_version_variant_blocks_stale_form(self):
        services.update_dahahi_settings(
            self.conn, {"domain": "https://example.com"})
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(self.conn, {
                "domain": "https://other.example.com",
                "expectedVersion": 999,
            })

    def test_canonical_key_wins_over_variant(self):
        services.update_dahahi_settings(self.conn, {
            "device_code": "D1", "deviceCode": "D2"})
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["device_code"], "D1")

    def test_enabled_stored_variants(self):
        for value in ("enabled", "active", "２", "2.0"):
            with self.subTest(value=value):
                services.set_setting(
                    self.conn, "dahahi_enabled", value)
                self.conn.commit()
                self.assertTrue(
                    services.get_dahahi_settings(self.conn)["enabled"])


class EnvelopeVariantTest(Audit146Base):
    def test_envelope_error_variants_not_imported(self):
        rec = self.record()
        for data in (
            {"status_code": 401, "data": [rec]},
            {"http_status": 500, "data": [rec]},
            {"response_code": "401", "data": [rec]},
            {"status": "timeout", "data": [rec]},
            {"status": "cancelled", "data": [rec]},
            {"message": "Token expired", "data": [rec]},
            {"message": "Too many requests", "data": [rec]},
            {"message": "Service unavailable", "data": [rec]},
            {"code": "HTTP401", "data": [rec]},
            {"success": "partially_completed", "data": [rec]},
        ):
            with self.subTest(data={k: v for k, v in data.items()
                                    if k != "data"}):
                self.assertIsNone(
                    services._extract_dahahi_records(data))
        # Mã trạng thái thành công không chặn đồng bộ.
        for data in (
            {"status_code": 200, "data": [rec]},
            {"http_status": 204, "data": [rec]},
            {"message": "Token refreshed", "data": [rec]},
        ):
            with self.subTest(data=list(data)):
                self.assertEqual(
                    services._extract_dahahi_records(data), [rec])


class ListPaginationVariantTest(Audit146Base):
    def test_list_key_variants(self):
        rec = self.record()
        for key in ("scan_records", "punch_records", "checkin_records",
                    "attendance_data", "timekeeping",
                    "face_records", "access_records"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._extract_dahahi_records({key: [rec]}),
                    [rec])

    def test_cursor_pagination_variants(self):
        rec = self.record()
        for key in ("next_token", "continuation_token", "end_cursor",
                    "next_page_token"):
            with self.subTest(key=key):
                info = services._dahahi_page_info(
                    {"data": [rec], key: "abc"})
                self.assertTrue(info["has_next"])


class RecordKeyVariantTest(Audit146Base):
    def test_identifier_key_variants(self):
        code = self.member["code"]
        for key in ("employee_no", "member_number", "person_number",
                    "staff_number", "card_code", "badge_code",
                    "external_code", "enroll_id", "pin_code"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_identifier({key: code}), code)

    def test_device_and_event_key_variants(self):
        for key in ("device_no", "terminal_no", "scanner_id",
                    "scanner_code", "reader_id"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_record_device({key: "SN1"}), "SN1")
        for key in ("log_no", "record_no", "scan_no", "event_no",
                    "attendance_no", "sequence_no"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_event_id(
                        {key: "E9"}, self.member["code"], None, "D1"),
                    "dahahi:D1:E9")

    def test_variant_record_imports_real_member(self):
        rec = self.record(1)
        rec.pop("employee_code")
        rec["employee_no"] = self.member["code"]
        result = services.import_dahahi_records(
            self.conn, [rec], "D1")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(self.checkin_count(), 1)


class EventTimeDirectionVariantTest(Audit146Base):
    def test_time_key_variants(self):
        expected = datetime(2026, 12, 9, 10, 0)
        for key in ("punch_at", "scan_at", "checkin_at",
                    "attendance_at", "record_time", "log_time",
                    "access_time"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_event_time(
                        {key: "2026-12-09 10:00:00"}),
                    expected)

    def test_split_date_time_variants(self):
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "09 Dec 2026", "time": "10:00:00"}),
            datetime(2026, 12, 9, 10, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "Dec 09, 2026", "time": "10:00:00"}),
            datetime(2026, 12, 9, 10, 0))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "2026-12-09", "time": "10:00:00.1234567"}),
            datetime(2026, 12, 9, 10, 0, 0, 123456))
        self.assertEqual(
            services._dahahi_event_time(
                {"date": "2026-12-09", "time": "10:00:00.123 PM"}),
            datetime(2026, 12, 9, 22, 0, 0, 123000))

    def test_direction_variants(self):
        for value in ("arrival", "clock_in", "sign_in"):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}),
                    "in")
        for value in ("departure", "clock_out", "sign_out"):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}),
                    "out")
        for key in ("checkin_type", "punch_type", "access_type"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._direction_kind({key: "out"}), "out")


class FailedRecordVariantTest(Audit146Base):
    def test_failed_keys_and_values(self):
        for key in ("verify_result_code", "match_result",
                    "recognition_result_code"):
            with self.subTest(key=key):
                self.assertTrue(
                    services._dahahi_record_failed({key: "failed"}))
        for value in ("unverified", "not_verified", "face_mismatch",
                      "blurry", "masked"):
            with self.subTest(value=value):
                self.assertTrue(
                    services._dahahi_record_failed({"status": value}))
        result = services.import_dahahi_records(
            self.conn,
            [self.record(1, status="unverified")], "D1")
        self.assertEqual(result["checkin"], 0)
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(self.checkin_count(), 0)


if __name__ == "__main__":
    unittest.main()
