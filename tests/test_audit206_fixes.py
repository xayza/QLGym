"""Vòng rà soát 206 — DAHAHI sâu lần mười bốn (73/100 chuỗi 134–233).

D1 Envelope lỗi biến thể còn lọt: status_code/http_status/response_code
    dạng chữ kèm mã ("404 Not Found"), code/status dạng mã chữ
    (AUTH_FAILED/TOKEN_EXPIRED/INVALID_TOKEN), cờ has_error/is_error/
    failed=true, succeeded=false, message "Authentication required"/
    "Bad credentials", và envelope error/message không kèm khóa danh
    sách nhưng kèm trường bản ghi — lượt của phản hồi lỗi được nhập
    rồi đẩy last_sync.
D2 Khóa danh sách/phân trang biến thể: scanData/punchData/faceEvents
    không nhận diện; total_record/num_records, meta_data/page_meta/
    paging_info, has_more_data/more_pages, page_total/num_pages/
    total_page_count, total nhóm nghìn dấu nháy ("1'000") bị coi hết
    trang rồi đẩy mốc mất trang sau.
D3 Khóa bản ghi biến thể: personnel_code/badge_no/pin/uid/customer_code
    (mã người), terminal_sn/device_serial_number/reader_code (thiết
    bị), atten_no/seq_no/event_uuid/txn_id (mã sự kiện),
    atten_datetime/scan_datetime/captured_at (giờ),
    entry_type/direction_code/atten_direction + come_in/go_out/
    inside/outside/checked_in (direction), ảnh HTTP viết hoa/base64
    urlsafe bị bỏ.
D4 Nhận diện thất bại biến thể: recognized/identified/access_granted/
    authorized/valid=false, status access_denied/verify_failed/
    face_not_recognized/unknown_person/not_enrolled/blocked — máy báo
    từ chối vẫn điểm danh vào oan.
D5 Bản ghi lồng container biến thể (detail/info/scan/punch/checkin/
    access/face/verification/body/response/content/entry): mã/giờ/
    direction/cờ thất bại bên trong không được tra nên lượt mất hẳn
    hoặc điểm danh oan.
D6 Cài đặt DAHAHI biến thể: payload đồng nghĩa (is_enabled/server_url/
    api_key/api_secret/device_id/sync_interval) bị bỏ qua lặng lẽ báo
    đã lưu; poll chữ số Ả Rập bị từ chối dù enabled/URL đã canonical;
    key/device chữ số Ả Rập vẫn bị chặn như thiết kế vòng 196; enabled "bật" (nhập mới + lưu cũ) thành tắt.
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


class Base206(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "t206.db")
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
            "full_name": f"M206 {self.seq}",
            "phone": f"09000206{self.seq:02d}"})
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


class TestEnvelope206(Base206):
    def _envelope_error(self, env):
        self.setup_sync()
        with self.assertRaises(services.GymError):
            services.sync_dahahi(self.conn, fetcher=lambda u, h, p: env)
        self.assertEqual(self.checkins(), 0)
        self.assertFalse(self.last_sync())

    def test_status_code_text_variants(self):
        m = self.member()
        for key, value in (("status_code", "404 Not Found"),
                           ("http_status", "HTTP 500"),
                           ("response_code", "Error: 401")):
            with self.subTest(key=key):
                self._envelope_error({key: value, "data": [self.rec(m)]})

    def test_code_word_variants(self):
        m = self.member()
        for env in ({"code": "AUTH_FAILED"}, {"code": "TOKEN_EXPIRED"},
                    {"code": "INVALID_TOKEN"}, {"status": "AUTH_FAILED"},
                    {"code": "ACCESS_DENIED"}):
            with self.subTest(env=env):
                self._envelope_error({**env, "data": [self.rec(m)]})

    def test_error_flags(self):
        m = self.member()
        for env in ({"has_error": True}, {"is_error": True},
                    {"failed": True}, {"error_flag": 1},
                    {"succeeded": False}, {"is_successful": False}):
            with self.subTest(env=env):
                self._envelope_error({**env, "data": [self.rec(m)]})

    def test_message_variants(self):
        m = self.member()
        for msg in ("Authentication required", "Bad credentials",
                    "Please login again"):
            with self.subTest(msg=msg):
                self._envelope_error(
                    {"message": msg, "data": [self.rec(m)]})

    def test_envelope_without_list_key(self):
        m = self.member()
        for env in ({"error": "unauthorized", **self.rec(m)},
                    {"message": "Invalid token", **self.rec(m)},
                    {"has_error": True, **self.rec(m)}):
            with self.subTest(env=list(env)[:1]):
                self._envelope_error(env)

    def test_envelope_guards(self):
        # Cờ lỗi tắt / code thành công / message chào vẫn nhập bình thường.
        m = self.member()
        self.setup_sync()
        result = services.sync_dahahi(self.conn, fetcher=lambda u, h, p: {
            "has_error": False, "failed": False, "succeeded": True,
            "status_code": "200 OK", "code": "SUCCESS",
            "message": "Welcome", "data": [self.rec(m)]})
        self.assertEqual(result["checkin"], 1)
        # Bản ghi đơn lẻ message thường vẫn nhập qua import tay.
        m2 = self.member()
        out = services.import_dahahi_records(
            self.conn, [{"message": "Welcome", **self.rec(m2, atten="E2")}],
            "D1")
        self.assertEqual(out["checkin"], 1)


class TestListPagination206(Base206):
    def test_list_key_variants(self):
        m = self.member()
        for key in ("scanData", "punchData", "checkinData", "faceData",
                    "accessData", "timekeepingData", "faceEvents",
                    "attendanceEvents"):
            with self.subTest(key=key):
                records = services._extract_dahahi_records(
                    {key: [self.rec(m)]})
                self.assertEqual(len(records or []), 1)

    def test_page_info_variants(self):
        m = self.member()
        for env, field, want in (
                ({"total_record": 50}, "total", 50),
                ({"num_records": 50}, "total", 50),
                ({"total_num": 50}, "total", 50),
                ({"meta_data": {"total": 50}}, "total", 50),
                ({"page_meta": {"total": 50}}, "total", 50),
                ({"paging_info": {"total": 50}}, "total", 50),
                ({"has_more_data": True}, "has_next", True),
                ({"more_pages": True}, "has_next", True),
                ({"page_total": 5}, "total_pages", 5),
                ({"num_pages": 5}, "total_pages", 5),
                ({"total_page_count": 5}, "total_pages", 5),
                ({"total": "1'000"}, "total", 1000)):
            with self.subTest(env=env):
                info = services._dahahi_page_info(
                    {"data": [self.rec(m)], **env})
                self.assertEqual(info[field], want)

    def test_sync_fetches_next_page_total_record(self):
        m = self.member()
        self.setup_sync()
        pages = {
            1: {"data": [self.rec(m, 10, "E1")], "total_record": 2},
            2: {"data": [self.rec(m, 11, "E2", direction="out")],
                "total_record": 2},
        }
        result = services.sync_dahahi(
            self.conn,
            fetcher=lambda u, h, p: pages[p.get("page", 1)])
        self.assertEqual((result["checkin"], result["checkout"]), (1, 1))
        self.assertTrue(self.last_sync())


class TestRecordKeys206(Base206):
    def test_identifier_key_variants(self):
        for key in ("personnel_code", "personnel_id", "badge_no",
                    "badge_number", "pin", "uid", "customer_code",
                    "customer_id", "worker_code", "identity_code",
                    "enroll_number", "face_no"):
            with self.subTest(key=key):
                # Hội viên riêng mỗi khóa: cùng người check-in lại
                # cùng ngày sau check-out bị chặn theo luật buổi.
                m = self.member()
                out = services.import_dahahi_records(self.conn, [{
                    key: m["code"], "attenTime": self.lt(10),
                    "attenId": f"E-{key}"}], "D1")
                self.assertEqual(out["checkin"], 1, out)

    def test_device_key_variants_distinguish_event(self):
        # Cùng attenId hai máy chỉ ghi terminal_sn: lượt máy hai không
        # bị chống trùng nuốt mất.
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            {**self.rec(m, 10, "SAME"), "terminal_sn": "DEV-A"},
            {**self.rec(m, 11, "SAME", direction="out"),
             "terminal_sn": "DEV-B"},
        ], "D1")
        self.assertEqual((out["checkin"], out["checkout"]), (1, 1), out)
        for key in ("device_serial_number", "machine_sn", "scanner_sn",
                    "reader_code", "serial_no", "device_uuid"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._dahahi_record_device({key: "DEV9"}), "DEV9")

    def test_event_id_key_variants(self):
        m = self.member()
        m2 = self.member()
        # atten_no khác nhau cùng giờ/người: hai lượt thật vào/ra,
        # không gộp thành một mã tổng hợp.
        out = services.import_dahahi_records(self.conn, [
            {"employee_code": m["code"], "attenTime": self.lt(10),
             "atten_no": "A1", "direction": "in"},
            {"employee_code": m["code"], "attenTime": self.lt(10),
             "atten_no": "A2", "direction": "out"},
        ], "D1")
        self.assertEqual((out["checkin"], out["checkout"]), (1, 1), out)
        for key in ("checkin_no", "punch_no", "transaction_no", "seq_no",
                    "unique_id", "event_uuid", "txn_id", "row_id"):
            with self.subTest(key=key):
                self.assertIn(
                    "EV9", services._dahahi_event_id(
                        {key: "EV9"}, m2["code"], None, "D1"))

    def test_time_key_variants(self):
        m = self.member()
        for key in ("atten_datetime", "check_datetime", "scan_datetime",
                    "punch_datetime", "access_datetime", "event_date_time",
                    "checkin_datetime", "occurred_time", "captured_at",
                    "detected_at", "recognition_time"):
            with self.subTest(key=key):
                moment = services._dahahi_event_time({key: self.lt(10)})
                self.assertIsNotNone(moment)
                self.assertEqual(moment.hour, 10)
        out = services.import_dahahi_records(self.conn, [{
            "employee_code": m["code"], "scan_datetime": self.lt(10),
            "attenId": "T1"}], "D1")
        self.assertEqual(out["checkin"], 1, out)

    def test_direction_key_value_variants(self):
        for key in ("entry_type", "pass_type", "io_type",
                    "direction_code", "atten_direction", "door_direction"):
            with self.subTest(key=key):
                self.assertEqual(
                    services._direction_kind({key: "out"}), "out")
        for value, want in (("come_in", "in"), ("go_out", "out"),
                            ("inside", "in"), ("outside", "out"),
                            ("checked_in", "in"), ("checked_out", "out"),
                            ("check-in successful", "in")):
            with self.subTest(value=value):
                self.assertEqual(
                    services._direction_kind({"direction": value}), want)
        # Lượt RA tường minh qua entry_type khi chưa vào: rejected,
        # không toggle thành check-in.
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            self.rec(m, 10, "DIR1", entry_type="out")], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)

    def test_image_variants(self):
        self.assertEqual(
            services._dahahi_image(
                {"image": "HTTP://example.com/a.jpg"}),
            "HTTP://example.com/a.jpg")
        # Base64 urlsafe của ảnh JPEG thật (magic FF D8 FF + đệm).
        import base64
        raw = b"\xff\xd8\xff" + b"\xfb\xff" * 60
        urlsafe = base64.urlsafe_b64encode(raw).decode()
        self.assertIn("-", urlsafe)
        image = services._dahahi_image({"image": urlsafe})
        self.assertTrue(image.startswith("data:image/jpeg;base64,"), image[:40])


class TestFailed206(Base206):
    def test_failed_flag_keys(self):
        m = self.member()
        for key in ("recognized", "is_recognized", "identified",
                    "face_detected", "passed", "access_granted",
                    "granted", "allowed", "authorized", "is_authorized",
                    "valid", "is_valid"):
            with self.subTest(key=key):
                out = services.import_dahahi_records(self.conn, [
                    self.rec(m, 10, f"F-{key}", **{key: False})], "D1")
                self.assertEqual(
                    (out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)

    def test_failed_status_values(self):
        m = self.member()
        for value in ("access_denied", "verify_failed",
                      "face_not_recognized", "unknown_person",
                      "unregistered", "not_enrolled", "blocked",
                      "refused", "reject"):
            with self.subTest(value=value):
                out = services.import_dahahi_records(self.conn, [
                    self.rec(m, 10, f"S-{value}", status=value)], "D1")
                self.assertEqual(
                    (out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)

    def test_failed_guards(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            self.rec(m, 10, "OK1", recognized=True, authorized=True,
                     valid=True, status="access_granted")], "D1")
        self.assertEqual(out["checkin"], 1, out)


class TestContainers206(Base206):
    def test_container_variants_import(self):
        for cont in ("detail", "info", "scan", "punch", "checkin",
                     "access", "face", "body", "response", "content",
                     "entry"):
            with self.subTest(cont=cont):
                m = self.member()
                out = services.import_dahahi_records(
                    self.conn, [{cont: self.rec(m, 10, f"C-{cont}")}], "D1")
                self.assertEqual(out["checkin"], 1, out)

    def test_container_failed_and_direction(self):
        m = self.member()
        out = services.import_dahahi_records(self.conn, [
            {"verification": {**self.rec(m, 10, "V1"),
                              "verified": False}}], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)
        out = services.import_dahahi_records(self.conn, [
            {"detail": self.rec(m, 10, "V2", direction="out")}], "D1")
        self.assertEqual((out["checkin"], out["rejected"]), (0, 1), out)
        self.assertEqual(self.checkins(), 0)


class TestSettings206(Base206):
    def test_payload_synonyms(self):
        services.update_dahahi_settings(self.conn, {
            "is_enabled": True, "server_url": "https://scanner.local",
            "api_key": "APP9", "api_secret": "SEC9",
            "device_id": "DEV9", "sync_interval": 30})
        settings = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["domain"], "https://scanner.local")
        self.assertEqual(settings["app_key"], "APP9")
        self.assertEqual(settings["secret_key"], "SEC9")
        self.assertEqual(settings["device_code"], "DEV9")
        self.assertEqual(settings["poll_minutes"], 30)

    def test_payload_canonical_wins_over_synonym(self):
        services.update_dahahi_settings(self.conn, {
            "domain": "https://canonical.local",
            "server_url": "https://synonym.local",
            "device_code": "DEV-C", "device_id": "DEV-S"})
        settings = services.get_dahahi_settings(self.conn)
        self.assertEqual(settings["domain"], "https://canonical.local")
        self.assertEqual(settings["device_code"], "DEV-C")

    def test_arabic_digits_poll(self):
        # Poll là trường số như enabled/URL đã canonical chữ số Ả Rập;
        # key/device vẫn chặn không ASCII như thiết kế vòng 196.
        services.update_dahahi_settings(
            self.conn, {"poll_minutes": "١٥"})
        settings = services.get_dahahi_settings(self.conn)
        self.assertEqual(settings["poll_minutes"], 15)
        for payload in ({"app_key": "APP١٢٣"},
                        {"device_code": "DEV١٢٣"}):
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(self.conn, payload)

    def test_enabled_vietnamese(self):
        services.update_dahahi_settings(self.conn, {"enabled": "bật"})
        self.assertTrue(services.get_dahahi_settings(self.conn)["enabled"])
        services.update_dahahi_settings(self.conn, {"enabled": "tắt"})
        self.assertFalse(services.get_dahahi_settings(self.conn)["enabled"])
        services.set_setting(self.conn, "dahahi_enabled", "bật")
        self.conn.commit()
        self.assertTrue(services.get_dahahi_settings(self.conn)["enabled"])


if __name__ == "__main__":
    unittest.main()
