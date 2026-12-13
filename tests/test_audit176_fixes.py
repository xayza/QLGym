"""Vòng rà soát 176 — DAHAHI sâu lần mười một (43/100 chuỗi 134–233).

E1 Envelope lỗi dạng chữ kèm mã bị nhập như thành công:
    status "404 Not Found"/"500 Internal Server Error", code "HTTP 404"/
    "404 Not Found" và message chỉ "Bad Request" đều lọt qua
    _dahahi_envelope_error (regex mã đòi dấu -/_ sát số, tập cụm
    message thiếu "bad request"/"not authorized") — lượt của phản hồi
    lỗi được nhập rồi đẩy last_sync qua mất dữ liệu.
E2 Khóa device thuần bị bỏ qua: _dahahi_record_device không nhận
    "device" nên hai máy trùng attenId chung một mã sự kiện; nhánh
    mã legacy (chỉ device cài đặt) còn nuốt luôn lượt máy sau dù mã
    mới đã xét device — lượt máy thứ hai mất hẳn.
E3 Domain chứa chữ không ASCII ("máy-chủ.local") được lưu dù key/mã
    thiết bị đã chặn không ASCII từ trước.
E4 Máy báo nhận diện thất bại bằng cờ bool false lồng dưới
    person/user/employee/member không bị _dahahi_record_failed phát
    hiện (walk chỉ đi xuống data/event/..., _record_lookup_all lọc
    bỏ bool) — quét thất bại vẫn điểm danh vào.
E5 Total phân trang lồng sâu hơn 3 tầng (response/body/result/meta)
    bị _dahahi_page_info bỏ qua nên đồng bộ tưởng đã hết trang rồi
    đẩy last_sync qua mất các trang sau.
E6 Danh sách lượt quét dạng chuỗi JSON ("[{...}]") ở khóa data bị coi
    là sai dạng rồi bỏ cả lô thay vì bóc ra nhập.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit176.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên 176", "phone": "0900017601"})
        services.create_subscription(
            self.conn, {"member_id": member["id"],
                        "plan_id": self.plan["id"]})
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE member_id = ?",
            ((datetime.now() - timedelta(days=30)).date().isoformat(),
             member["id"]))
        self.conn.commit()
        self.member = services.get_member(self.conn, member["id"])
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def ago(**kwargs) -> str:
        return (datetime.now() - timedelta(**kwargs)).strftime(
            "%Y-%m-%d %H:%M:%S")

    def record(self, **extra) -> dict:
        self.seq += 1
        rec = {"employee_code": self.member["code"],
               "attenTime": self.ago(minutes=60),
               "attenId": f"E176-{self.seq}"}
        rec.update(extra)
        return rec

    def configure(self, **extra):
        payload = {"enabled": True, "secret_key": "secret",
                   "device_code": "D1", "domain": "example.com"}
        payload.update(extra)
        return services.update_dahahi_settings(self.conn, payload)

    def checkin_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]

    def last_sync(self) -> str:
        return services.get_setting(self.conn, "dahahi_last_sync_at")


class EnvelopeErrorTest(_Base):
    """E1: envelope lỗi dạng chữ kèm mã phải báo lỗi, không nhập,
    không đẩy last_sync."""

    def assert_envelope_rejected(self, envelope):
        self.configure()
        rec = self.record()
        envelope = dict(envelope, data=[rec])
        with self.assertRaises(services.GymError):
            services.sync_dahahi(
                self.conn, fetcher=lambda u, h, p, d=envelope: d)
        self.assertEqual(self.checkin_count(), 0)
        self.assertEqual(self.last_sync(), "")

    def test_status_404_not_found(self):
        self.assert_envelope_rejected({"status": "404 Not Found"})

    def test_status_500_internal_server_error(self):
        self.assert_envelope_rejected(
            {"status": "500 Internal Server Error"})

    def test_code_http_404(self):
        self.assert_envelope_rejected({"code": "HTTP 404"})

    def test_code_404_not_found(self):
        self.assert_envelope_rejected({"code": "404 Not Found"})

    def test_message_bad_request_only(self):
        self.assert_envelope_rejected({"message": "Bad Request"})

    def test_message_not_authorized_only(self):
        self.assert_envelope_rejected({"message": "Not authorized"})

    def test_status_200_ok_still_success(self):
        self.configure()
        rec = self.record()
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: {"status": "200 OK", "data": [rec]})
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(self.checkin_count(), 1)
        self.assertNotEqual(self.last_sync(), "")

    def test_message_success_still_success(self):
        self.configure()
        rec = self.record()
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: {"message": "Success", "data": [rec]})
        self.assertEqual(result["checkin"], 1)


class DeviceKeyTest(_Base):
    """E2: khóa device thuần + nhánh mã legacy xét device bản ghi gốc."""

    def test_record_device_plain_device_key(self):
        self.assertEqual(
            services._dahahi_record_device({"device": "D2"}), "D2")

    def test_record_device_specific_key_wins_over_device(self):
        self.assertEqual(
            services._dahahi_record_device(
                {"device_code": "D1", "device": "D2"}), "D1")

    def test_two_machines_same_atten_id_both_processed(self):
        # Neo cả hai lượt về 10:00/11:00 hôm qua: ago(hours=2)/
        # ago(hours=1) chạy lúc 00:00–02:00 sẽ rải hai lượt qua
        # nửa đêm (lượt vào 23:xx hôm kia, lượt ra 00:xx hôm qua),
        # lượt vào bị đóng vét 23:59:59 rồi lượt ra thành lượt vào
        # mới (checkin 2) — đúng luật đóng vét, không phải lỗi
        # code. Neo giờ cố định hôm qua giữ cả hai cùng ngày.
        # (ago(days=1, hours=1/2) vẫn rải qua nửa đêm khi chạy
        # lúc 00:00–01:00 nên không dùng.)
        yesterday = (datetime.now() - timedelta(days=1)).replace(
            minute=0, second=0, microsecond=0)
        first = self.record(
            attenTime=yesterday.replace(hour=10).strftime(
                "%Y-%m-%d %H:%M:%S"), device="D1")
        second = self.record(
            attenTime=yesterday.replace(hour=11).strftime(
                "%Y-%m-%d %H:%M:%S"), device="D2")
        second["attenId"] = first["attenId"]
        result = services.import_dahahi_records(
            self.conn, [first, second], "D1")
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(result["checkout"], 1)
        self.assertEqual(result["skipped"], 0)

    def test_same_machine_resent_with_device_field_still_skipped(self):
        # Lượt nhập trước khi xét device (bản ghi gốc không có
        # device): gửi lại kèm device thì mã legacy vẫn bỏ qua để
        # không toggle oan, chỉ khác máy thật mới được xử lý tiếp.
        first = self.record(attenTime=self.ago(hours=2))
        result = services.import_dahahi_records(
            self.conn, [first], "D1")
        self.assertEqual(result["checkin"], 1)
        retry = dict(first, device="D2")
        result = services.import_dahahi_records(
            self.conn, [retry], "D1")
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["checkin"], 0)
        self.assertEqual(result["checkout"], 0)


class DahahiUrlValueTest(_Base):
    """E3: domain/API URL chứa host không ASCII bị chặn."""

    def test_non_ascii_domain_rejected(self):
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(
                self.conn, {"domain": "máy-chủ.local",
                            "secret_key": "s"})

    def test_non_ascii_api_url_host_rejected(self):
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(
                self.conn, {"api_url": "https://máy-chủ.local/api",
                            "secret_key": "s"})

    def test_ascii_domain_accepted(self):
        settings = services.update_dahahi_settings(
            self.conn, {"domain": "192.168.1.50:8080",
                        "secret_key": "s"})
        self.assertEqual(settings["domain"], "192.168.1.50:8080")

    def test_unicode_path_still_accepted(self):
        # Đường dẫn có dấu vẫn được vì _fetch mã hóa phần trăm;
        # chỉ host không ASCII mới bị chặn.
        settings = services.update_dahahi_settings(
            self.conn, {"api_url": "https://example.com/api/quét",
                        "secret_key": "s"})
        self.assertIn("example.com", settings["api_url"])


class FailedFlagNestedTest(_Base):
    """E4: cờ bool false lồng dưới person/user/employee/member."""

    def test_verified_false_under_person(self):
        rec = self.record()
        rec["person"] = {"verified": False}
        result = services.import_dahahi_records(
            self.conn, [rec], "D1")
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(result["checkin"], 0)

    def test_verified_false_under_user_member_employee(self):
        for key in ("user", "member", "employee"):
            with self.subTest(key=key):
                rec = self.record()
                rec[key] = {"matched": False}
                result = services.import_dahahi_records(
                    self.conn, [rec], "D1")
                self.assertEqual(result["rejected"], 1)
                self.assertEqual(result["checkin"], 0)

    def test_verified_true_under_person_still_checkin(self):
        rec = self.record()
        rec["person"] = {"verified": True}
        result = services.import_dahahi_records(
            self.conn, [rec], "D1")
        self.assertEqual(result["checkin"], 1)

    def test_failed_string_under_person_rejected(self):
        rec = self.record()
        rec["person"] = {"status": "failed"}
        result = services.import_dahahi_records(
            self.conn, [rec], "D1")
        self.assertEqual(result["rejected"], 1)


class DeepPageInfoTest(_Base):
    """E5: total lồng sâu 4 tầng vẫn đọc được, không đẩy mốc sớm."""

    def test_total_four_levels_deep(self):
        info = services._dahahi_page_info(
            {"response": {"body": {"result": {"meta": {"total": 9}}}}})
        self.assertEqual(info["total"], 9)

    def test_total_three_data_levels_deep(self):
        info = services._dahahi_page_info(
            {"data": {"data": {"data": {"pagination": {"total": 7}}}}})
        self.assertEqual(info["total"], 7)

    def test_sync_paginates_on_deep_total(self):
        self.configure()
        first = [self.record(attenTime=self.ago(hours=3)),
                 self.record(attenTime=self.ago(hours=2))]
        second = [self.record(attenTime=self.ago(hours=1)),
                  self.record(attenTime=self.ago(minutes=30))]

        def fetch(url, headers, params):
            if params.get("page", 1) in (1, "1", None):
                return {"response": {"body": {"result": {
                    "meta": {"total": 4}, "records": first}}}}
            return {"response": {"body": {"result": {
                "meta": {"total": 4}, "records": second}}}}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(result["total"], 4)
        self.assertNotEqual(self.last_sync(), "")


class JsonStringListTest(_Base):
    """E6: danh sách dạng chuỗi JSON ở khóa data được bóc ra nhập."""

    def test_extract_json_string_list(self):
        rec = self.record()
        records, junk = services._extract_dahahi_records_detailed(
            {"data": json.dumps([rec])})
        self.assertEqual(records, [rec])
        self.assertEqual(junk, 0)

    def test_sync_json_string_list(self):
        self.configure()
        rec = self.record()
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: {"data": json.dumps([rec])})
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(self.checkin_count(), 1)

    def test_invalid_json_string_still_malformed(self):
        records, _junk = services._extract_dahahi_records_detailed(
            {"data": "[not json"})
        self.assertIsNone(records)
        records, _junk = services._extract_dahahi_records_detailed(
            {"data": "ok"})
        self.assertIsNone(records)
