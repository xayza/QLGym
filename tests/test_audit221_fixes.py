"""Vòng rà soát 221 — DAHAHI sâu lần mười lăm (88/100 chuỗi 134–233).

A Envelope lỗi biến thể: http_code/status_text/response_status/
    return_code/ret_code/err_code/errno/result_status/api_status,
    is_ok/is_succeeded/authenticated=false, fault/exception/
    error_detail/error_reason, code SESSION_TIMEOUT/RATE_LIMITED/
    BAD_REQUEST/NOT_FOUND/ACCOUNT_LOCKED, message "Login required"/
    "Quota exceeded"/"Timed out" — lượt của phản hồi lỗi được nhập
    rồi đẩy last_sync.
B Khóa danh sách/phân trang biến thể: punch_list/scan_list/punches/
    scans/transactions/visits, records_total/total_entries/
    number_of_pages/has_more_records/is_final/next_offset/
    after_cursor, container page_data/pagination_data/meta_info,
    total "1000 records" bị coi hết trang rồi đẩy mốc mất trang sau.
C Khóa bản ghi biến thể: client_code/subject_id/enrollment_id/
    card_uid/member_uuid (mã người, cả quét trực tiếp),
    recognition_datetime/checked_at/entry_time/event_timestamp
    (giờ), terminal_serial/gate_id/door_code/equipment_id/
    mac_address (thiết bị), event_code/scan_code/entry_id/
    recognition_id/external_id (mã sự kiện), scan_type/record_type/
    movement_type + vào ca/ra ca/đến nơi/rời đi (direction),
    face_photo/image_data/snapshot_url (ảnh).
D Nhận diện thất bại biến thể: recognition_success/access_allowed/
    approved/accepted/detected/found/registered/known=false,
    status unknown_user/face_unknown/not_registered/access_blocked/
    verify_timeout/stranger/mask_detected — máy báo từ chối vẫn
    điểm danh vào oan.
E Bản ghi lồng container biến thể (visitor/customer/client/subject/
    identity/profile/account/card/credential/capture/gate/door/
    terminal/device_info/scanner/machine): mã/giờ/direction/cờ
    thất bại bên trong không được tra.
F Cài đặt DAHAHI biến thể: payload đồng nghĩa is_active/host_url/
    endpoint_url/access_key/api_token/terminal_code/sync_minutes
    bị bỏ qua lặng lẽ báo đã lưu; poll "15 mins" đọc thành mặc định.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
if not (_root / "app").exists():
    _root = _root / "qlgym-app"
sys.path.insert(0, str(_root))

from app import services
from app.db import init_db


class Base221(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "t221.db")
        self.today = services.today()
        self.yday = self.today - timedelta(days=1)
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000})
        self.seq = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        m = services.create_member(self.conn, {
            "full_name": f"M221 {self.seq}",
            "phone": f"09000221{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": m["id"], "plan_id": self.plan["id"],
            "start_date": (self.today - timedelta(days=3)).isoformat()})
        return m

    def lt(self, hh, mm=0):
        return f"{self.yday.isoformat()} {hh:02d}:{mm:02d}:00"

    def rec(self, m, hh=10, atten="E1", **extra):
        r = {"employee_code": m["code"], "attenTime": self.lt(hh),
             "attenId": atten}
        r.update(extra)
        return r

    def setup_sync(self):
        services.update_dahahi_settings(self.conn, {
            "enabled": True, "domain": "",
            "api_url": "https://dahahi.example/api/attendance",
            "app_key": "APP1", "secret_key": "SEC1",
            "device_code": "D1"})

    def checkins(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]

    def last_sync(self):
        return services.get_setting(self.conn, "dahahi_last_sync_at")


class TestEnvelope221(Base221):
    def _envelope_error(self, env):
        self.setup_sync()
        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=lambda u, h, p: env)
        self.assertEqual(self.checkins(), 0)
        self.assertFalse(self.last_sync())

    def test_status_key_variants(self):
        m = self.member()
        for key, value in (("http_code", 404), ("http_code", "404"),
                           ("status_text", "Not Found"),
                           ("response_status", 500),
                           ("return_code", 1), ("ret_code", -1),
                           ("err_code", 401), ("errno", 1),
                           ("result_status", "failed"),
                           ("api_status", "error")):
            with self.subTest(key=key, value=value):
                self._envelope_error({key: value, "data": [self.rec(m)]})

    def test_flag_and_error_field_variants(self):
        m = self.member()
        for env in ({"is_ok": False}, {"is_succeeded": False},
                    {"has_succeeded": False}, {"authenticated": False},
                    {"fault": "boom"}, {"exception": "boom"},
                    {"error_detail": "boom"}, {"error_info": "boom"},
                    {"error_text": "boom"}, {"error_reason": "boom"},
                    {"failure_reason": "boom"}, {"has_error": "y"}):
            with self.subTest(env=env):
                self._envelope_error({**env, "data": [self.rec(m)]})

    def test_code_and_message_variants(self):
        m = self.member()
        for code in ("SESSION_TIMEOUT", "RATE_LIMITED",
                     "TOO_MANY_REQUESTS", "BAD_REQUEST", "NOT_FOUND",
                     "SERVICE_UNAVAILABLE", "ACCOUNT_LOCKED",
                     "IP_BLOCKED", "SIGNATURE_MISMATCH"):
            with self.subTest(code=code):
                self._envelope_error(
                    {"code": code, "data": [self.rec(m)]})
        for msg in ("Login required", "Not logged in",
                    "Wrong password", "Quota exceeded",
                    "Server busy, try again later",
                    "Temporarily unavailable", "Timed out",
                    "Under maintenance", "Sign in required"):
            with self.subTest(msg=msg):
                self._envelope_error(
                    {"message": msg, "data": [self.rec(m)]})

    def test_envelope_without_list_key(self):
        m = self.member()
        for env in ({"is_ok": False, **self.rec(m)},
                    {"fault": "boom", **self.rec(m)},
                    {"message": "Login required", **self.rec(m)}):
            with self.subTest(env=list(env)[:1]):
                self._envelope_error(env)

    def test_envelope_guards(self):
        m = self.member()
        self.setup_sync()
        result = services.sync_dahahi(self.conn, fetcher=lambda u, h, p: {
            "http_code": 200, "return_code": 0, "err_code": 0,
            "is_ok": True, "authenticated": True, "fault": "",
            "code": "SUCCESS", "message": "Login successful",
            "data": [self.rec(m)]})
        self.assertEqual(result["checkin"], 1)


class TestListPagination221(Base221):
    def test_list_key_variants(self):
        m = self.member()
        for key in ("punch_list", "scan_list", "face_list",
                    "access_list", "timekeeping_list", "event_list",
                    "record_data", "log_data", "event_data",
                    "result_list", "item_list", "punches", "scans",
                    "face_scans", "recognitions", "transactions",
                    "visits", "movements", "passages"):
            with self.subTest(key=key):
                records = services._extract_dahahi_records(
                    {key: [self.rec(m)]})
                self.assertEqual(len(records or []), 1)

    def test_page_info_variants(self):
        m = self.member()
        for env, field, want in (
                ({"records_total": 50}, "total", 50),
                ({"items_total": 50}, "total", 50),
                ({"total_entries": 50}, "total", 50),
                ({"entry_count": 50}, "total", 50),
                ({"total_found": 50}, "total", 50),
                ({"total_hits": 50}, "total", 50),
                ({"total_size": 50}, "total", 50),
                ({"number_of_pages": 5}, "total_pages", 5),
                ({"pages_total": 5}, "total_pages", 5),
                ({"max_page": 5}, "total_pages", 5),
                ({"has_more_records": True}, "has_next", True),
                ({"more_data": True}, "has_next", True),
                ({"more_records": True}, "has_next", True),
                ({"is_final": False}, "has_next", True),
                ({"final_page": False}, "has_next", True),
                ({"next_offset": 20}, "has_next", True),
                ({"after_cursor": "abc"}, "has_next", True),
                ({"continuation": "abc"}, "has_next", True),
                ({"page_data": {"total": 50}}, "total", 50),
                ({"pagination_data": {"total": 50}}, "total", 50),
                ({"meta_info": {"total": 50}}, "total", 50),
                ({"navigation": {"next": "x"}}, "has_next", True),
                ({"total": "1000 records"}, "total", 1000)):
            with self.subTest(env=env):
                info = services._dahahi_page_info(
                    {"data": [self.rec(m)], **env})
                self.assertEqual(info[field], want)

    def test_page_guards(self):
        info = services._dahahi_page_info(
            {"data": [], "next_offset": 0, "after_cursor": "",
             "is_final": True, "has_more_records": False})
        self.assertFalse(info["has_next"])

    def test_sync_fetches_next_page_records_total(self):
        m = self.member()
        self.setup_sync()
        pages = {
            1: {"data": [self.rec(m, 10, "E1")], "records_total": 2},
            2: {"data": [self.rec(m, 11, "E2", direction="out")],
                "records_total": 2},
        }
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: pages[p.get("page", 1)])
        self.assertEqual((result["checkin"], result["checkout"]), (1, 1))
        self.assertTrue(self.last_sync())


class TestRecordKeys221(Base221):
    def test_identifier_key_variants(self):
        for key in ("client_code", "client_id", "customer_no",
                    "trainee_code", "subject_id", "subject_code",
                    "enrol_id", "enrollment_id", "registration_id",
                    "card_uid", "rfid_code", "nfc_id", "member_uuid",
                    "person_uuid", "employee_card", "staff_card",
                    "identity_id", "identity_no", "face_token",
                    "candidate_id"):
            with self.subTest(key=key):
                m = self.member()
                out = services.import_dahahi_records(self.conn, [{
                    key: m["code"], "attenTime": self.lt(10),
                    "attenId": f"E-{key}"}], "D1")
                self.assertEqual(out["checkin"], 1, out)
                # Quét trực tiếp cùng khóa như đồng bộ.
                self.assertEqual(
                    services._extract_face_identifier({key: "HV0001"}),
                    "HV0001")

    def test_device_key_variants_distinguish_event(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            {**self.rec(m, 10, "SAME"), "gate_id": "DEV-A"},
            {**self.rec(m, 11, "SAME", direction="out"),
             "gate_id": "DEV-B"},
        ], "D1")
        self.assertEqual((out["checkin"], out["checkout"]), (1, 1), out)
        for key in ("terminal_serial", "machine_serial",
                    "scanner_serial", "reader_serial", "gate_code",
                    "door_id", "door_code", "unit_id", "equipment_id",
                    "equipment_code", "mac_address", "device_name",
                    "terminal_name"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_record_device({key: "DEV9"}), "DEV9")

    def test_event_id_key_variants(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            {"employee_code": m["code"], "attenTime": self.lt(10),
             "event_code": "A1", "direction": "in"},
            {"employee_code": m["code"], "attenTime": self.lt(10),
             "event_code": "A2", "direction": "out"},
        ], "D1")
        self.assertEqual((out["checkin"], out["checkout"]), (1, 1), out)
        for key in ("log_code", "record_code", "scan_code",
                    "punch_code", "access_code", "transaction_code",
                    "attendance_code", "checkin_code", "entry_id",
                    "visit_id", "movement_id", "recognition_id",
                    "verify_id", "external_id", "reference_id"):
            with self.subTest(key=key):
                self.assertIn(
                    "EV9", services._dahahi_event_id(
                        {key: "EV9"}, m["code"], None, "D1"))

    def test_time_key_variants(self):
        m = self.member()
        for key in ("recognition_datetime", "verify_datetime",
                    "auth_datetime", "checked_at", "entry_time",
                    "exit_time", "clock_in_time", "present_at",
                    "occurred_datetime", "event_timestamp",
                    "scan_timestamp", "atten_timestamp",
                    "timestamp_ms", "unix_time"):
            with self.subTest(key=key):
                moment = services._dahahi_event_time({key: self.lt(10)})
                self.assertIsNotNone(moment)
                self.assertEqual(moment.hour, 10)
        out = services.import_dahahi_records(self.conn, [{
            "employee_code": m["code"], "checked_at": self.lt(10),
            "attenId": "T1"}], "D1")
        self.assertEqual(out["checkin"], 1, out)

    def test_direction_key_value_variants(self):
        for key in ("scan_type", "record_type", "movement_type",
                    "door_type"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._direction_kind({key: "out"}), "out")
        for value, want in (("vào ca", "in"), ("ra ca", "out"),
                            ("đến nơi", "in"), ("rời đi", "out")):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}), want)
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            self.rec(m, 10, "DIR1", scan_type="out")], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)

    def test_image_key_variants(self):
        for key in ("face_photo", "facePhoto", "photo_data",
                    "image_data", "capture_image", "snapshot_url",
                    "pic", "pic_url", "thumb", "thumbnail", "portrait"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_image(
                        {key: "https://example.com/a.jpg"}),
                    "https://example.com/a.jpg")


class TestFailed221(Base221):
    def test_failed_flag_keys(self):
        m = self.member()
        for key in ("recognition_success", "verify_success",
                    "match_success", "auth_success", "access_allowed",
                    "entry_allowed", "permitted", "approved",
                    "is_approved", "accepted", "is_accepted",
                    "confirmed", "is_confirmed", "detected",
                    "is_detected", "found", "is_found", "enrolled",
                    "registered", "known", "is_known", "permission"):
            with self.subTest(key=key):
                out = services.import_dahahi_records(self.conn, [
                    self.rec(m, 10, f"F-{key}", **{key: False})], "D1")
                self.assertEqual(
                    (out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)

    def test_failed_status_values(self):
        m = self.member()
        for value in ("unknown_user", "unknown_member", "face_unknown",
                      "person_unknown", "not_registered",
                      "access_blocked", "verify_timeout",
                      "recognition_timeout", "mask_detected",
                      "low_quality_face", "stranger",
                      "no_permission_to_enter", "not_found_face",
                      "multiple_faces", "face_too_small", "too_dark"):
            with self.subTest(value=value):
                out = services.import_dahahi_records(self.conn, [
                    self.rec(m, 10, f"S-{value}", status=value)], "D1")
                self.assertEqual(
                    (out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)

    def test_failed_guards(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            self.rec(m, 10, "OK1", approved=True, detected=True,
                     known=True, status="known_user")], "D1")
        self.assertEqual(out["checkin"], 1, out)


class TestContainers221(Base221):
    def test_container_variants_import(self):
        for cont in ("visitor", "customer", "client", "subject",
                     "identity", "profile", "account", "holder",
                     "card", "credential", "biometric", "capture",
                     "snapshot", "gate", "door", "terminal",
                     "device_info", "scanner", "machine", "reader",
                     "unit", "equipment"):
            with self.subTest(cont=cont):
                m = self.member()
                out = services.import_dahahi_records(
                    self.conn, [{cont: self.rec(m, 10, f"C-{cont}")}],
                    "D1")
                self.assertEqual(out["checkin"], 1, out)

    def test_container_failed_and_direction(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            {"identity": {**self.rec(m, 10, "V1"),
                          "approved": False}}], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)
        out = services.import_dahahi_records(self.conn, [
            {"terminal": self.rec(m, 10, "V2", direction="out")}], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)


class TestSettings221(Base221):
    def test_payload_synonyms(self):
        services.update_dahahi_settings(self.conn, {
            "is_active": True, "host_url": "https://scanner.local",
            "endpoint_url": "https://api.local/attendance",
            "access_key": "APP9", "api_token": "SEC9",
            "terminal_code": "DEV9", "sync_minutes": 30})
        settings = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["domain"], "https://scanner.local")
        self.assertEqual(settings["api_url"],
                         "https://api.local/attendance")
        self.assertEqual(settings["app_key"], "APP9")
        self.assertEqual(settings["secret_key"], "SEC9")
        self.assertEqual(settings["device_code"], "DEV9")
        self.assertEqual(settings["poll_minutes"], 30)

    def test_payload_synonym_variants(self):
        for payload, field, want in (
                ({"enabled_flag": True}, "enabled", True),
                ({"server_host": "scanner.local"}, "domain",
                 "scanner.local"),
                ({"base_uri": "https://scanner.local"}, "domain",
                 "https://scanner.local"),
                ({"api_host": "https://api.local"}, "api_url",
                 "https://api.local"),
                ({"auth_key": "APP8"}, "app_key", "APP8"),
                ({"machine_code": "DEV8"}, "device_code", "DEV8"),
                ({"scanner_code": "DEV7"}, "device_code", "DEV7"),
                ({"device_serial": "DEV6"}, "device_code", "DEV6"),
                ({"refresh_minutes": 25}, "poll_minutes", 25),
                ({"check_interval": 20}, "poll_minutes", 20)):
            with self.subTest(payload=payload):
                services.update_dahahi_settings(self.conn, payload)
                self.assertEqual(
                    services.get_dahahi_settings(self.conn)[field], want)
        for payload in ({"access_token": "SEC8"},
                        {"auth_secret": "SEC7"},
                        {"private_key": "SEC6"}):
            with self.subTest(payload=payload):
                services.update_dahahi_settings(self.conn, payload)
                self.assertEqual(
                    services.get_dahahi_settings(
                        self.conn, include_secret=True)["secret_key"],
                    list(payload.values())[0])

    def test_payload_canonical_wins_over_synonym(self):
        services.update_dahahi_settings(self.conn, {
            "domain": "https://canonical.local",
            "host_url": "https://synonym.local",
            "device_code": "DEV-C", "terminal_code": "DEV-S"})
        settings = services.get_dahahi_settings(self.conn)
        self.assertEqual(settings["domain"], "https://canonical.local")
        self.assertEqual(settings["device_code"], "DEV-C")

    def test_poll_mins_unit(self):
        services.update_dahahi_settings(
            self.conn, {"poll_minutes": "15 mins"})
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["poll_minutes"], 15)
        services.set_setting(self.conn, "dahahi_poll_minutes", "20 mins")
        self.conn.commit()
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["poll_minutes"], 20)


if __name__ == "__main__":
    unittest.main()
