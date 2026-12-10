"""Vòng 56: đồng bộ DAHAHI sâu lần hai.

- Envelope lỗi dạng success=0/"0", ok=false, error="...", status=401,
  code="ERR", resultCode=401 kèm data vẫn nhập lượt quét.
- Khóa danh sách attendances/checkins/results/attendance_list không nhận,
  báo 0 lượt/chưa lấy hết mãi không nhập được.
- Phân trang total nằm trong pagination/meta, total_pages, has_next,
  total dạng "3.0" không lấy trang sau rồi đẩy last_sync qua mất dữ liệu.
- Endpoint đoán trả HTML (lỗi JSON) hoặc lỗi mạng thì dừng hẳn, không
  thử đường còn lại như HTTPError ở vòng 41.
- last_sync_at rác hoặc ở tương lai (đồng hồ máy lùi) làm mốc kẹt vĩnh
  viễn: cửa sổ lấy dữ liệu sai và _advance không bao giờ ghi đè được.
- Phần tử rác lẫn trong danh sách bị bỏ im lặng, trạng thái báo lỗi 0;
  cài đặt đổi giữa lúc tải mà tải lỗi thì trạng thái lỗi của cài đặt cũ
  ghi đè trạng thái của cài đặt mới.
"""
from __future__ import annotations

import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit56Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test56.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12}
        )
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901005601"}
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
        self.member = services.get_member(self.conn, member["id"])

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def ago(**kwargs) -> str:
        return (datetime.now() - timedelta(**kwargs)).strftime("%Y-%m-%d %H:%M:%S")

    def record(self, index: int = 1) -> dict:
        return {
            "employee_code": self.member["code"],
            "attenTime": self.ago(minutes=90 - index * 10),
            "attenId": f"E{index}",
        }

    def configure(self, **extra):
        payload = {"enabled": True, "secret_key": "secret", "device_code": "D1"}
        payload.update(extra)
        return services.update_dahahi_settings(self.conn, payload)

    def checkin_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM checkins").fetchone()[0]


class EnvelopeVariantTest(Audit56Base):
    def test_error_envelope_variants_not_imported(self):
        self.configure(api_url="https://example.com/api")
        for envelope in (
            {"success": 0},
            {"success": "0"},
            {"ok": False},
            {"error": "bad key"},
            {"status": 401},
            {"code": "ERR"},
            {"resultCode": 401},
        ):
            data = {**envelope, "data": [self.record()]}
            with self.subTest(envelope=envelope):
                with self.assertRaises(services.GymError):
                    services.sync_dahahi(self.conn, fetcher=lambda u, h, p, d=data: d)
        self.assertEqual(self.checkin_count(), 0)
        self.assertEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_success_envelope_variants_still_import(self):
        self.configure(api_url="https://example.com/api")
        data = {
            "success": 1,
            "ok": True,
            "error": None,
            "code": "SUCCESS",
            "status": 200,
            "data": [self.record()],
        }
        result = services.sync_dahahi(self.conn, fetcher=lambda u, h, p: data)
        self.assertEqual(result["checkin"], 1)


class ListKeyVariantTest(Audit56Base):
    def test_attendance_list_keys_import(self):
        self.configure(api_url="https://example.com/api")
        for index, key in enumerate(
            ("attendances", "checkins", "results", "attendance_list"), start=1
        ):
            data = {key: [self.record(index)]}
            with self.subTest(key=key):
                result = services.sync_dahahi(
                    self.conn, fetcher=lambda u, h, p, d=data: d
                )
                self.assertEqual(result["total"], 1)
        # 4 lượt cách nhau 10 phút: vào/ra/vào/ra.
        self.assertEqual(self.checkin_count(), 2)


class PaginationMetaTest(Audit56Base):
    def sync_pages(self, make_page):
        self.configure(api_url="https://example.com/api")
        calls = []

        def fetcher(url, headers, params):
            page = params.get("page", 1)
            calls.append(page)
            return make_page(page)

        result = services.sync_dahahi(self.conn, fetcher=fetcher)
        return calls, result

    def test_total_in_pagination_and_meta(self):
        for container in ("pagination", "meta"):
            with self.subTest(container=container):
                calls, result = self.sync_pages(
                    lambda page, c=container: {
                        c: {"total": 3},
                        "data": [self.record(page)],
                    }
                )
                self.assertEqual(calls, [1, 2, 3])
                self.assertEqual(result["total"], 3)
                self.assertNotEqual(
                    services.get_dahahi_settings(self.conn)["last_sync_at"], ""
                )
                # Lượt đồng bộ sau trong cùng test: xóa mốc để xét riêng.
                services.set_setting(self.conn, "dahahi_last_sync_at", "")
                self.conn.commit()

    def test_total_pages_with_partial_last_page(self):
        pages = {1: [self.record(1), self.record(2)], 2: [self.record(3), self.record(4)], 3: [self.record(5)]}
        calls, result = self.sync_pages(
            lambda page: {"total_pages": 3, "page": page, "data": pages[page]}
        )
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(result["total"], 5)
        self.assertNotIn("chưa lấy hết", result["status"])
        self.assertNotEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_has_next_paginates_until_false(self):
        calls, result = self.sync_pages(
            lambda page: {"has_next": page < 3, "data": [self.record(page)]}
        )
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(result["total"], 3)
        self.assertNotEqual(services.get_dahahi_settings(self.conn)["last_sync_at"], "")

    def test_total_float_string_paginates(self):
        calls, result = self.sync_pages(
            lambda page: {"total": "3.0", "data": [self.record(page)]}
        )
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(result["total"], 3)


class GuessedEndpointErrorTest(Audit56Base):
    def test_json_and_network_errors_try_next_guessed_endpoint(self):
        self.configure(domain="example.com")
        for error in (ValueError("Expecting value"), urllib.error.URLError("reset")):
            seen = []

            def fetcher(url, headers, params, error=error, seen=seen):
                seen.append(url)
                if url.endswith("/api/attendance"):
                    raise error
                return [self.record()]

            with self.subTest(error=type(error).__name__):
                result = services.sync_dahahi(self.conn, fetcher=fetcher)
                self.assertEqual(result["total"], 1)
                self.assertEqual(len(seen), 2)


class LastSyncStuckTest(Audit56Base):
    def test_garbage_and_future_last_sync_reset(self):
        self.configure(api_url="https://example.com/api")
        future = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        for stuck in ("garbage!!", future):
            services.set_setting(self.conn, "dahahi_last_sync_at", stuck)
            self.conn.commit()
            captured = {}

            def fetcher(url, headers, params, captured=captured):
                captured.update(params)
                return []

            with self.subTest(stuck=stuck):
                services.sync_dahahi(self.conn, fetcher=fetcher)
                self.assertNotEqual(captured["from"], stuck)
                self.assertLessEqual(captured["from"], captured["to"])
                self.assertEqual(
                    services.get_dahahi_settings(self.conn)["last_sync_at"],
                    captured["to"],
                )


class JunkAndStatusTest(Audit56Base):
    def test_mixed_junk_counted_as_rejected(self):
        self.configure(api_url="https://example.com/api")
        result = services.sync_dahahi(
            self.conn, fetcher=lambda u, h, p: [self.record(), "junk", 123]
        )
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(result["rejected"], 2)
        self.assertIn("lỗi 2", result["status"])

    def test_settings_changed_during_failed_fetch_keeps_new_status(self):
        self.configure(api_url="https://example.com/api")
        services.set_setting(self.conn, "dahahi_last_status", "trạng thái mới")
        self.conn.commit()

        def fetcher(url, headers, params):
            services.update_dahahi_settings(self.conn, {"device_code": "D2"})
            raise urllib.error.HTTPError(url, 500, "err", None, None)

        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=fetcher)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_status"], "trạng thái mới"
        )


if __name__ == "__main__":
    unittest.main()
