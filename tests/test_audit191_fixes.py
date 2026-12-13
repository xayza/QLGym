"""Vòng rà soát 191 — DAHAHI sâu lần mười hai (58/100 chuỗi 134–233).

E1/E2/E3 Envelope lỗi status dạng chữ kèm mã nằm giữa câu bị nhập như
    thành công: "Not Found (404)", "Error: 404", "HTTP/1.1 404 Not
    Found" — regex neo đầu chuỗi của `_dahahi_code_error` không thấy
    mã nên lượt của phản hồi lỗi được nhập rồi đẩy `last_sync`.
E13–E18 Status/code dạng chữ không kèm mã cũng lọt: "Bad Request",
    "Service Unavailable", "Internal Server Error", "Not Authorized",
    "Gateway Timeout" (cả ở khóa `code`) — tập từ của khóa `status`
    thiếu các cụm này trong khi khóa `message` đã có.
S1 Total phân trang lồng sau 7 tầng bị coi là hết trang rồi đẩy mốc:
    `_dahahi_page_info` dừng ở sâu 6 nên total ở tầng 7 không thấy,
    đồng bộ báo thành công và đẩy `last_sync` qua các trang sau.
F2/F3 Cờ nhận diện thất bại lồng sâu 4 tầng không bị từ chối:
    `_dahahi_record_failed` chỉ đi xuống sâu 3 nên `verified: false`
    / `status: "failed"` dưới `payload>data>result>person` vẫn điểm
    danh vào oan.
R1 Direction thì quá khứ "arrived"/"departed"/"entered"/"exited"
    không nhận: lượt RA tường minh thành check-in oan.
R6/R7 Mã sự kiện placeholder lặp qua dấu phân cách không bị bỏ qua:
    "N/A/N/A" dồn thành "nana", "unknown-unknown" thành
    "unknownunknown" nên lượt thật sau bị nuốt thành duplicate.
T1 Giờ compact 24:00 không dấu phân cách ("20261209240000") bị mất
    lượt: nhánh số compact strptime giờ 24 vỡ rồi rơi xuống epoch.
T3 Giờ tách riêng "10 PM" đọc sai thành 13:00: "%I%M %p" ăn "10"
    thành giờ 1 phút 0 buổi chiều thay vì 10 giờ tối.
T5/T7/T12 Ngày giờ kèm "(GMT+7)"/"(UTC+7)" có ngoặc KHÔNG được đọc
    thành giờ thật: vòng 169 đã khóa — chú thích mang số là chú thích,
    không phải hậu tố múi giờ (`_stored_moment` phải trả None, xem
    `test_trailing_parenthesized_comment`); dạng không ngoặc "GMT+7"
    vẫn đọc được (T4/T6). Do đó ba test này khóa hành vi None.
T8 Giờ tách riêng kèm múi giờ ("10:00:00 GMT+7") bị mất lượt: nhánh
    giờ tách riêng chỉ thử định dạng đồng hồ thuần.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class Base191(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "t191.db")
        self.today = services.today()
        self.yday = self.today - timedelta(days=1)
        self.yday2 = self.today - timedelta(days=2)
        self.plan = services.create_plan(
            self.conn, {"duration_months": 1, "price_vnd": 300000})
        self.seq = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        m = services.create_member(self.conn, {
            "full_name": f"M191 {self.seq}",
            "phone": f"09000191{self.seq:02d}"})
        services.create_subscription(self.conn, {
            "member_id": m["id"], "plan_id": self.plan["id"],
            "start_date": (self.today - timedelta(days=3)).isoformat()})
        return m

    def lt(self, day, hh, mm=0, ss=0):
        return f"{day.isoformat()} {hh:02d}:{mm:02d}:{ss:02d}"

    def rec(self, m, time_text, atten="E1", **extra):
        r = {"employee_code": m["code"], "attenTime": time_text,
             "attenId": atten}
        r.update(extra)
        return r

    def setup_sync(self, api_url=None, domain=""):
        services.update_dahahi_settings(self.conn, {
            "enabled": True, "domain": domain,
            "api_url": api_url or "",
            "app_key": "APP1", "secret_key": "SEC1",
            "device_code": "D1"})

    def sync(self, fetcher):
        return services.sync_dahahi(self.conn, fetcher=fetcher)

    def checkins(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]

    def last_sync(self):
        return services.get_setting(self.conn, "dahahi_last_sync_at")


class TestEnvelope191(Base191):
    def _envelope_error(self, env):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        with self.assertRaises(services.GymError):
            self.sync(lambda u, h, p, env=env: env)
        self.assertEqual(self.checkins(), 0)
        self.assertFalse(self.last_sync())

    def test_status_not_found_paren_404(self):
        m = self.member()
        self._envelope_error(
            {"status": "Not Found (404)",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_error_colon_404(self):
        m = self.member()
        self._envelope_error(
            {"status": "Error: 404",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_http_version_404(self):
        m = self.member()
        self._envelope_error(
            {"status": "HTTP/1.1 404 Not Found",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_bad_request(self):
        m = self.member()
        self._envelope_error(
            {"status": "Bad Request",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_service_unavailable(self):
        m = self.member()
        self._envelope_error(
            {"status": "Service Unavailable",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_internal_server_error(self):
        m = self.member()
        self._envelope_error(
            {"status": "Internal Server Error",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_not_authorized(self):
        m = self.member()
        self._envelope_error(
            {"status": "Not Authorized",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_code_bad_request(self):
        m = self.member()
        self._envelope_error(
            {"code": "Bad Request",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_gateway_timeout(self):
        m = self.member()
        self._envelope_error(
            {"status": "Gateway Timeout",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})

    def test_status_200_ok_success(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        m = self.member()
        r = self.sync(lambda u, h, p: {
            "status": "200 OK",
            "data": [self.rec(m, self.lt(self.yday, 10, 0))]})
        self.assertTrue(r.get("ok"))
        self.assertEqual(r.get("checkin"), 1)

    def test_status_404_not_found_control(self):
        m = self.member()
        self._envelope_error(
            {"status": "404 Not Found",
             "data": [self.rec(m, self.lt(self.yday, 10, 0))]})


class TestSync191(Base191):
    def test_total_nested_7_levels_no_advance(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        m = self.member()
        deep = {"response": {"data": {"result": {"pagination": {
            "meta": {"page": {"pagination": {"total": 3}}}}}}},
            "data": [self.rec(m, self.lt(self.yday, 10, 0))]}
        r = self.sync(lambda u, h, p: deep)
        self.assertTrue(r.get("ok"))
        self.assertEqual(r.get("checkin"), 1)
        self.assertFalse(self.last_sync())

    def test_total_25_max_20_pages_no_advance(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        members = [self.member() for _ in range(25)]
        calls = []

        def fetch25(url, headers, params):
            calls.append(dict(params))
            page = int(params.get("page", 1))
            mm = members[page - 1]
            return {"data": [self.rec(
                mm, self.lt(self.yday, 8, page - 1),
                atten=f"E{page}")], "total": 25}

        r = self.sync(fetch25)
        self.assertEqual(r.get("total"), 20)
        self.assertEqual(len(calls), 20)
        self.assertFalse(self.last_sync())

    def test_http_error_guessed_endpoint_fallback(self):
        self.setup_sync(domain="https://dahahi.example")
        m = self.member()

        def fetch_guess(url, headers, params):
            if url.endswith("/api/attendance"):
                raise urllib.error.HTTPError(url, 500, "boom", {}, None)
            return {"data": [self.rec(m, self.lt(self.yday, 10, 0))]}

        r = self.sync(fetch_guess)
        self.assertTrue(r.get("ok"))
        self.assertEqual(r.get("checkin"), 1)

    def test_network_error_guessed_endpoint_fallback(self):
        self.setup_sync(domain="https://dahahi.example")
        m = self.member()

        def fetch_net(url, headers, params):
            if url.endswith("/api/attendance"):
                raise ConnectionError("down")
            return {"data": [self.rec(m, self.lt(self.yday, 10, 0))]}

        r = self.sync(fetch_net)
        self.assertTrue(r.get("ok"))
        self.assertEqual(r.get("checkin"), 1)

    def test_html_all_endpoints_error_no_advance(self):
        self.setup_sync(domain="https://dahahi.example")
        with self.assertRaises(services.GymError):
            self.sync(lambda u, h, p: "<html>not json</html>")
        self.assertFalse(self.last_sync())

    def test_future_record_does_not_burn_event_id(self):
        m = self.member()
        now = services._now_local()
        fut = (now + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        r1 = services.import_dahahi_records(
            self.conn, [self.rec(m, fut, atten="F1")], "D1")
        r2 = services.import_dahahi_records(
            self.conn, [self.rec(m, self.lt(self.yday, 10, 0),
                                  atten="F1")], "D1")
        self.assertEqual(r1.get("rejected"), 1)
        self.assertEqual(r2.get("checkin"), 1)

    def test_forgotten_checkout_yesterday_closes_235959(self):
        m = self.member()
        services.import_dahahi_records(
            self.conn, [self.rec(m, self.lt(self.yday2, 10, 0),
                                  atten="E1")], "D1")
        services.import_dahahi_records(
            self.conn, [self.rec(m, self.lt(self.yday, 8, 0),
                                  atten="E2")], "D1")
        rows = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 2)
        # checkout_at lưu theo UTC như mọi mốc khác: 23:59:59 giờ
        # địa phương = 16:59:59 UTC.
        self.assertEqual(
            rows[0][1],
            services._to_utc_text(f"{self.yday2.isoformat()} 23:59:59"))

    def test_last_attempt_written_on_failure(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")

        def fetch_boom(url, headers, params):
            raise RuntimeError("boom")

        with self.assertRaises(services.GymError):
            self.sync(fetch_boom)
        self.assertTrue(services.get_setting(
            self.conn, "dahahi_last_attempt_at"))

    def test_pagination_keeps_page_size(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        members = [self.member() for _ in range(6)]
        sizes = []

        def fetch_pages(url, headers, params):
            page = int(params.get("page", 1))
            if page > 1:
                sizes.append(params.get("page_size"))
            mm = members[(page - 1) * 2: page * 2]
            return {"data": [self.rec(
                x, self.lt(self.yday, 8, i), atten=f"E{page}-{i}")
                for i, x in enumerate(mm)], "total": 6}

        r = self.sync(fetch_pages)
        self.assertEqual(r.get("total"), 6)
        self.assertEqual(sizes, [2, 2])

    def test_single_record_outer_level(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        m = self.member()
        r = self.sync(
            lambda u, h, p: self.rec(m, self.lt(self.yday, 10, 0)))
        self.assertEqual(r.get("checkin"), 1)

    def test_list_as_json_string(self):
        self.setup_sync(
            api_url="https://dahahi.example/api/attendance")
        m = self.member()
        r = self.sync(lambda u, h, p: {
            "data": json.dumps(
                [self.rec(m, self.lt(self.yday, 11, 0), atten="E2")])})
        self.assertEqual(r.get("checkin"), 1)


class TestFailedDeep191(Base191):
    def test_verified_false_4_levels(self):
        m = self.member()
        r = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0),
            **{"payload": {"data": {"result": {"person": {
                "verified": False}}}}})], "D1")
        self.assertEqual(r.get("rejected"), 1)
        self.assertEqual(r.get("checkin"), 0)

    def test_status_failed_4_levels(self):
        m = self.member()
        r = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0),
            **{"payload": {"data": {"result": {"person": {
                "status": "failed"}}}}})], "D1")
        self.assertEqual(r.get("rejected"), 1)
        self.assertEqual(r.get("checkin"), 0)

    def test_verified_false_3_levels_control(self):
        m = self.member()
        r = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0),
            **{"data": {"result": {"person": {
                "verified": False}}}})], "D1")
        self.assertEqual(r.get("rejected"), 1)


class TestDirection191(Base191):
    def test_direction_arrived(self):
        self.assertEqual(
            services._direction_kind({"direction": "arrived"}), "in")

    def test_direction_departed(self):
        self.assertEqual(
            services._direction_kind({"direction": "departed"}), "out")

    def test_direction_entered_exited(self):
        self.assertEqual(
            services._direction_kind({"direction": "entered"}), "in")
        self.assertEqual(
            services._direction_kind({"direction": "exited"}), "out")

    def test_direction_arrive_control(self):
        self.assertEqual(
            services._direction_kind({"direction": "arrive"}), "in")

    def test_placeholder_event_repeated_na(self):
        m = self.member()
        r1 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0), atten="N/A/N/A")], "D1")
        r2 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 5), atten="N/A/N/A")], "D1")
        self.assertEqual(r1.get("checkin"), 1)
        self.assertEqual(r2.get("checkout"), 1)

    def test_placeholder_event_repeated_unknown(self):
        m = self.member()
        r1 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0),
            atten="unknown-unknown")], "D1")
        r2 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 5),
            atten="unknown-unknown")], "D1")
        self.assertEqual(r1.get("checkin"), 1)
        self.assertEqual(r2.get("checkout"), 1)

    def test_placeholder_event_0_0_control(self):
        m = self.member()
        r1 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 0), atten="0_0")], "D1")
        r2 = services.import_dahahi_records(self.conn, [self.rec(
            m, self.lt(self.yday, 10, 5), atten="0_0")], "D1")
        self.assertEqual(r1.get("checkin"), 1)
        self.assertEqual(r2.get("checkout"), 1)


class TestDateTime191(Base191):
    def test_compact_240000_14_digits(self):
        self.assertEqual(
            services._parse_event_datetime("20261209240000"),
            datetime(2026, 12, 10, 0, 0))

    def test_compact_2400_12_digits(self):
        self.assertEqual(
            services._parse_event_datetime("202612092400"),
            datetime(2026, 12, 10, 0, 0))

    def test_vietnamese_date_gmt7_parens_locked(self):
        # Vòng 169 khóa: "(GMT+7)" là chú thích, không phải múi giờ.
        self.assertIsNone(services._parse_event_datetime(
            "09 tháng 12 năm 2026 10:00 (GMT+7)"))

    def test_iso_gmt7_parens_locked(self):
        self.assertIsNone(services._parse_event_datetime(
            "2026-12-09 10:00:00 (GMT+7)"))

    def test_iso_utc7_parens_locked(self):
        self.assertIsNone(services._parse_event_datetime(
            "2026-12-09 10:00:00 (UTC+7)"))

    def test_separate_time_10pm(self):
        m = self.member()
        et = services._dahahi_event_time({
            "employee_code": m["code"],
            "date": self.yday.isoformat(), "time": "10 PM"})
        self.assertEqual(
            et, datetime(self.yday.year, self.yday.month,
                         self.yday.day, 22, 0))

    def test_separate_time_10pm_full(self):
        self.assertEqual(
            services._parse_event_datetime(
                f"{self.yday.isoformat()} 10 PM"),
            datetime(self.yday.year, self.yday.month,
                     self.yday.day, 22, 0))

    def test_separate_time_gmt7(self):
        # "10:00 GMT+7" là 10:00 tại +07:00: giờ tường địa phương
        # đổi theo múi giờ máy chạy nên kỳ vọng phải đổi theo instant.
        from datetime import timezone
        want = services._local_naive_from_aware(datetime(
            self.yday.year, self.yday.month, self.yday.day, 10, 0,
            tzinfo=timezone(timedelta(hours=7))))
        m = self.member()
        et = services._dahahi_event_time({
            "employee_code": m["code"],
            "date": self.yday.isoformat(),
            "time": "10:00:00 GMT+7"})
        self.assertEqual(et, want)

    def test_separate_time_1000pm_control(self):
        m = self.member()
        et = services._dahahi_event_time({
            "employee_code": m["code"],
            "date": self.yday.isoformat(), "time": "10:00 PM"})
        self.assertEqual(
            et, datetime(self.yday.year, self.yday.month,
                         self.yday.day, 22, 0))

    def test_separate_date_vietnamese_control(self):
        m = self.member()
        et = services._dahahi_event_time({
            "employee_code": m["code"],
            "date": "09 tháng 12 năm 2026", "time": "10:00:00"})
        self.assertEqual(et, datetime(2026, 12, 9, 10, 0))

    def test_separate_time_2400_control(self):
        m = self.member()
        et = services._dahahi_event_time({
            "employee_code": m["code"],
            "date": self.yday.isoformat(), "time": "2400"})
        self.assertEqual(
            et, datetime(self.today.year, self.today.month,
                         self.today.day, 0, 0))

    def test_compact_100000_control(self):
        self.assertEqual(
            services._parse_event_datetime("20261209100000"),
            datetime(2026, 12, 9, 10, 0))

    def test_gmt7_no_parens_control(self):
        # Như test_separate_time_gmt7: kỳ vọng đổi theo instant.
        from datetime import timezone
        want = services._local_naive_from_aware(datetime(
            2026, 12, 9, 10, 0, tzinfo=timezone(timedelta(hours=7))))
        self.assertEqual(
            services._parse_event_datetime("09 Dec 2026 10:00 GMT+7"),
            want)


if __name__ == "__main__":
    unittest.main()
