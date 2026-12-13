"""Vòng rà soát 167 — VietQR/SePay sâu lần mười một.

GA1 poll: data dạng dict khóa theo id giao dịch kèm metadata
    (total/pagination, giao dịch lỗi không mã/không tiền) thì đường cũ
    đòi TẤT CẢ giá trị là giao dịch nên bỏ cả danh sách, tiền mất;
GA2 poll: giao dịch đơn lồng trong data.data.transactions (dict) kèm
    metadata, hoặc danh sách transactions kèm giao dịch lẻ khóa theo
    id, thì giao dịch lẻ mất hút;
GA3 poll: phân trang bằng cursor (next_cursor/cursor) và liên kết
    trang sau nằm trong pagination/meta không được nhận nên chỉ lấy
    trang 1; cursor trả lại y hệt thì không được rơi về tín hiệu
    số trang/total;
GA4 webhook: dict khóa theo id giao dịch (trong data, tầng ngoài,
    phần tử của danh sách) không được bóc nên báo "không khớp mã";
GA5 webhook: mã xác thực chỉ nhận X-Webhook-Token/X-Api-Key và
    Authorization Apikey/Bearer — Authorization Token,
    X-Webhook-Secret, X-Secret-Token, ?token= trên query và token
    trong thân JSON đều bị từ chối dù mã đúng;
GA6 giờ chuyển: tên tháng kèm dấu chấm (Sept.), offset GMT/UTC kèm
    phút (GMT+7:30, UTC+07:30, GMT+0730), epoch dạng chuỗi có đuôi
    thập phân (1700000000.5) đều bị coi rác, mất khóa chống trùng.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    price = 600000

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Một Sáu Bảy", "phone": "0900000167"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"], "plan_id": self.plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        self.code = self.invoice["code"]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM",
             "sepay_token": "tok"},
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _tx(self, amount, ref, date="2026-12-11 10:00:00"):
        return {"id": ref, "transferAmount": amount, "content": self.code,
                "transaction_date": date}

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)

    def _poll_body(self, body, urls=None):
        class FakeResp:
            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return self.raw if n < 0 else self.raw[:n]

        def fake(req, timeout=None):
            url = req.full_url
            if urls is not None:
                urls.append(url)
            raw = body(url) if callable(body) else body
            return FakeResp(raw)

        with patch("app.services.urllib.request.urlopen", side_effect=fake):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll_json(self, payload, urls=None):
        return self._poll_body(json.dumps(payload).encode(), urls=urls)


class TestPollIdKeyedWithMetadata(_Base):
    def test_id_keyed_in_data_with_total_records_both(self):
        result = self._poll_json({"data": {
            "1001": self._tx(300000, "P1"), "1002": self._tx(300000, "P2"),
            "total": 2}})
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_id_keyed_without_metadata_still_records(self):
        # Guard FB3 vòng 152: dict khóa theo id không metadata vẫn đúng.
        result = self._poll_json({"data": {
            "1001": self._tx(300000, "P1"), "1002": self._tx(300000, "P2")}})
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_id_keyed_top_level_with_total_records(self):
        result = self._poll_json({
            "1001": self._tx(300000, "P1"), "total": 1})
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_nested_single_tx_dict_with_total_records(self):
        result = self._poll_json({"data": {
            "transactions": self._tx(300000, "P1"), "total": 5}})
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_id_keyed_with_pagination_dict_metadata_records(self):
        result = self._poll_json({"data": {
            "1001": self._tx(300000, "P1"),
            "pagination": {"total": 5}}})
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_id_keyed_with_failed_sibling_keeps_good_tx(self):
        result = self._poll_json({"data": {
            "1001": self._tx(300000, "P1"),
            "1002": {"id": "1002", "status": "failed"}}})
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_nested_list_plus_id_keyed_sibling_records_both(self):
        result = self._poll_json({"data": {
            "transactions": [self._tx(300000, "P1")],
            "1002": self._tx(300000, "P2")}})
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])


class TestPollCursorPagination(_Base):
    def _cursor_pages(self, page_bodies):
        urls = []

        def body(url):
            for marker, payload in page_bodies:
                if marker in url:
                    return json.dumps(payload).encode()
            return json.dumps(page_bodies[0][1]).encode()

        return self._poll_body(body, urls=urls), urls

    def test_cursor_advances_and_follows(self):
        result, urls = self._cursor_pages([
            ("page=1", {"data": [self._tx(200000, "C1")],
                        "next_cursor": "abc"}),
            ("cursor=abc", {"data": [self._tx(200000, "C2")],
                            "next_cursor": "def"}),
            ("cursor=def", {"data": [self._tx(200000, "C3")]}),
        ])
        self.assertEqual(len(urls), 3, f"phải lấy đủ 3 trang theo cursor: {urls}")
        self.assertIn("cursor=abc", urls[1])
        self.assertIn("cursor=def", urls[2])
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()],
                         [200000, 200000, 200000])

    def test_repeated_cursor_falls_back_to_page_signals(self):
        result, urls = self._cursor_pages([
            ("page=1", {"data": [self._tx(200000, "C1")],
                        "next_cursor": "abc", "total": 3}),
            ("cursor=abc", {"data": [self._tx(200000, "C2")],
                            "next_cursor": "abc", "total": 3}),
            ("page=3", {"data": [self._tx(200000, "C3")], "total": 3}),
        ])
        self.assertEqual(len(urls), 3, f"cursor lặp phải rơi về page: {urls}")
        self.assertNotIn("cursor=", urls[2],
                         "trang 3 đi bằng số trang, không gửi lại cursor cũ")
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()],
                         [200000, 200000, 200000])

    def test_links_inside_pagination_fetches_page2(self):
        urls = []

        def body(url):
            if "&page=2" in url:
                return json.dumps(
                    {"data": [self._tx(300000, "L2")]}).encode()
            return json.dumps({"data": [self._tx(300000, "L1")],
                               "pagination": {"links": {
                                   "next": "https://x/?page=2"}}}).encode()

        result = self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2, "links.next trong pagination mà không lấy trang 2")
        self.assertTrue(result["fully_paid"])

    def test_cursor_inside_pagination_dict(self):
        urls = []

        def body(url):
            if "cursor=c1" in url:
                return json.dumps(
                    {"data": [self._tx(300000, "L2")]}).encode()
            return json.dumps({"data": [self._tx(300000, "L1")],
                               "pagination": {"next_cursor": "c1"}}).encode()

        result = self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 2, "next_cursor trong pagination mà không lấy trang 2")
        self.assertTrue(result["fully_paid"])

    def test_has_next_page_cursor_and_links_variants(self):
        self.assertTrue(services._sepay_has_next_page(
            {"next_cursor": "abc"}, 1, 1))
        self.assertTrue(services._sepay_has_next_page(
            {"pagination": {"cursor": "xyz"}}, 1, 1))
        self.assertTrue(services._sepay_has_next_page(
            {"meta": {"links": [{"rel": "next", "href": "https://x/?page=2"}]}},
            1, 1))
        self.assertFalse(services._sepay_has_next_page(
            {"next_cursor": ""}, 1, 1))
        self.assertFalse(services._sepay_has_next_page(
            {"pagination": {"links": {"next": ""}}}, 1, 1))
        self.assertFalse(services._sepay_has_next_page(
            {"data": [{"id": 1}], "total": 1}, 1, 1))


class TestSepayTxDateVariants(_Base):
    def test_month_name_gmt_offset_with_minutes(self):
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+7:30"),
            "2026-12-09 20:30:00")

    def test_month_name_utc_offset_with_minutes(self):
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 UTC+07:30"),
            "2026-12-09 20:30:00")

    def test_month_name_gmt_offset_no_colon(self):
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+0730"),
            "2026-12-09 20:30:00")

    def test_month_name_with_dot(self):
        self.assertEqual(
            services._sepay_tx_date("09 Sept. 2026 21:00:00"),
            "2026-09-09 21:00:00")
        self.assertEqual(
            services._sepay_tx_date("Sept. 09, 2026 21:00:00"),
            "2026-09-09 21:00:00")

    def test_epoch_string_with_fraction(self):
        self.assertEqual(
            services._sepay_tx_date("1700000000.5"), "2023-11-15 05:13:20")

    def test_gmt_offset_bad_minutes_rejected(self):
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+7:99"), "")
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 GMT+25:00"), "")

    def test_plain_offset_with_minutes_unchanged(self):
        self.assertEqual(
            services._sepay_tx_date("09 Dec 2026 21:00:00 +07:30"),
            "2026-12-09 20:30:00")


class TestWebhookIdKeyedDict(_Base):
    def test_id_keyed_in_data_records_both(self):
        result = self._webhook({"data": {
            "1001": self._tx(300000, "W1"), "1002": self._tx(300000, "W2")}})
        self.assertTrue(result["ok"], f"webhook dict khóa theo id phải ghi: {result}")
        self.assertEqual(result.get("recorded"), 2)
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_id_keyed_top_level_records(self):
        result = self._webhook({"1001": self._tx(300000, "W1")})
        self.assertTrue(result["ok"], f"webhook dict khóa theo id tầng ngoài phải ghi: {result}")
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_id_keyed_with_total_metadata_records(self):
        result = self._webhook({"data": {
            "1001": self._tx(300000, "W1"), "total": 2}})
        self.assertTrue(result["ok"], f"webhook dict khóa theo id kèm total phải ghi: {result}")
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_list_of_id_keyed_dicts_records_both(self):
        result = self._webhook([{"1001": self._tx(300000, "W1")},
                                {"1002": self._tx(300000, "W2")}])
        self.assertTrue(result["ok"], f"webhook list phần tử dict khóa theo id phải ghi: {result}")
        self.assertEqual(result.get("recorded"), 2)
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_list_mixed_envelope_and_id_keyed_records_both(self):
        result = self._webhook([{"data": self._tx(300000, "W1")},
                                {"1002": self._tx(300000, "W2")}])
        self.assertTrue(result["ok"], f"webhook list trộn envelope + dict khóa theo id phải ghi: {result}")
        self.assertEqual(result.get("recorded"), 2)
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_single_tx_dict_still_records(self):
        # Guard: giao dịch đơn dạng dict cũ không bị vòng bóc mới làm hỏng.
        result = self._webhook(self._tx(300000, "W1"))
        self.assertTrue(result["ok"])
        self.assertEqual([p[1] for p in self._payments()], [300000])


class TestWebhookBodyToken(_Base):
    def test_body_token_field_records(self):
        result = self._webhook(
            {"token": "tok", **self._tx(300000, "W1")}, token="")
        self.assertTrue(result["ok"], f"token trong thân JSON phải xác thực được: {result}")
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_body_api_key_field_records(self):
        result = self._webhook(
            {"api_key": "tok", **self._tx(300000, "W1")}, token="")
        self.assertTrue(result["ok"], f"api_key trong thân JSON phải xác thực được: {result}")
        self.assertEqual([p[1] for p in self._payments()], [300000])

    def test_wrong_header_and_body_token_rejected(self):
        with self.assertRaises(services.GymError):
            self._webhook(
                {"token": "sai", **self._tx(300000, "W1")}, token="sai")
        self.assertEqual(self._payments(), [])

    def test_body_token_wrong_but_header_right_records(self):
        # Header đúng thì thân sai không chặn (mã đúng ở một kênh là đủ).
        result = self._webhook(
            {"token": "sai", **self._tx(300000, "W1")}, token="tok")
        self.assertTrue(result["ok"])
        self.assertEqual([p[1] for p in self._payments()], [300000])


class SepayWebhookHttpTokenTest(_Base):
    """Mã xác thực webhook qua HTTP: các dạng header/scheme/query."""

    def _post(self, port, path, headers=None, body=None):
        import urllib.error
        import urllib.request

        if body is None:
            body = json.dumps(
                {"content": f"Thanh toan {self.code}",
                 "transferAmount": 100000,
                 "transaction_date": "2026-12-11 10:00:00"}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=body,
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _run_http(self, fn):
        import os
        import threading
        from http.server import ThreadingHTTPServer

        from app.server import QLGymHandler

        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        self.conn.close()
        old_env = os.environ.get("QLGYM_DB")
        os.environ["QLGYM_DB"] = str(self.db_path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return fn(port)
        finally:
            server.shutdown()
            server.server_close()
            if old_env is None:
                os.environ.pop("QLGYM_DB", None)
            else:
                os.environ["QLGYM_DB"] = old_env
            self.conn = init_db(self.db_path)

    def test_http_authorization_token_scheme(self):
        def run(port):
            return self._post(port, "/api/webhooks/sepay",
                              {"Authorization": "Token webhook-secret"})

        status, result = self._run_http(run)
        self.assertEqual(status, 200, f"Authorization Token phải xác thực được: {result}")
        self.assertTrue(result.get("ok"))
        self.assertEqual(self._payments()[0][1], 100000)

    def test_http_webhook_secret_header(self):
        def run(port):
            return self._post(port, "/api/webhooks/sepay",
                              {"X-Webhook-Secret": "webhook-secret"})

        status, result = self._run_http(run)
        self.assertEqual(status, 200, f"X-Webhook-Secret phải xác thực được: {result}")
        self.assertTrue(result.get("ok"))

    def test_http_secret_token_header(self):
        def run(port):
            return self._post(port, "/api/webhooks/sepay",
                              {"X-Secret-Token": "webhook-secret"})

        status, result = self._run_http(run)
        self.assertEqual(status, 200, f"X-Secret-Token phải xác thực được: {result}")
        self.assertTrue(result.get("ok"))

    def test_http_query_token(self):
        def run(port):
            return self._post(port, "/api/webhooks/sepay?token=webhook-secret")

        status, result = self._run_http(run)
        self.assertEqual(status, 200, f"?token= trên query phải xác thực được: {result}")
        self.assertTrue(result.get("ok"))

    def test_http_body_token(self):
        def run(port):
            body = json.dumps(
                {"token": "webhook-secret",
                 "content": f"Thanh toan {self.code}",
                 "transferAmount": 100000,
                 "transaction_date": "2026-12-11 10:00:00"}).encode()
            return self._post(port, "/api/webhooks/sepay", {}, body)

        status, result = self._run_http(run)
        self.assertEqual(status, 200, f"token trong thân JSON qua HTTP phải xác thực được: {result}")
        self.assertTrue(result.get("ok"))

    def test_http_wrong_token_still_rejected(self):
        def run(port):
            return self._post(port, "/api/webhooks/sepay",
                              {"X-Webhook-Token": "sai"})

        status, result = self._run_http(run)
        self.assertEqual(status, 400, "mã sai vẫn phải bị từ chối")
        self.assertEqual(self._payments(), [])


if __name__ == "__main__":
    unittest.main()
