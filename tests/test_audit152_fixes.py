"""Vòng rà soát 152 — VietQR/SePay sâu lần chín.

FB1 phân trang poll: total/total_pages/next_page_url nằm trong
    data.data (dict lồng) thì has_next không thấy, chỉ lấy trang 1,
    tiền ở trang 2 mất hút;
FB2 webhook: giao dịch nằm trong {"transactions": {...}} /
    {"data": {"transactions": {...}}} / {"data": {"transactions": [...]}}
    không được bóc, tiền về không ghi;
FB3 poll: data dạng dict khóa theo id giao dịch {"1001": {...}, ...}
    (cả ở data.data lẫn tầng ngoài) bị coi không có giao dịch, tiền mất.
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
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Một Năm Hai", "phone": "0900000152"})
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

    def _tx(self, amount, ref):
        return {"id": ref, "transferAmount": amount, "content": self.code,
                "transaction_date": "2026-12-11 10:00:00"}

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


class TestPollNestedPagination(_Base):
    def _two_pages(self, page1_meta):
        urls = []

        def body(url):
            if "&page=2" in url:
                return json.dumps(
                    {"data": {"transactions": [self._tx(300000, "P2")]}}).encode()
            page1 = {"transactions": [self._tx(300000, "P1")]}
            page1.update(page1_meta)
            return json.dumps({"data": page1}).encode()

        result = self._poll_body(body, urls=urls)
        return result, urls

    def test_total_inside_data_dict_fetches_page2(self):
        result, urls = self._two_pages({"total": 2})
        self.assertEqual(len(urls), 2, "total=2 trong data.data mà không lấy trang 2")
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [300000, 300000])

    def test_total_pages_inside_data_dict_fetches_page2(self):
        result, urls = self._two_pages({"total_pages": 2})
        self.assertEqual(len(urls), 2, "total_pages=2 trong data.data mà không lấy trang 2")
        self.assertTrue(result["fully_paid"])

    def test_next_page_url_inside_data_dict_fetches_page2(self):
        result, urls = self._two_pages(
            {"next_page_url": "https://userapi.sepay.vn/v2/transactions?page=2"})
        self.assertEqual(len(urls), 2, "next_page_url trong data.data mà không lấy trang 2")
        self.assertTrue(result["fully_paid"])

    def test_total_one_inside_data_dict_no_extra_page(self):
        urls = []
        body = json.dumps({"data": {"transactions": [self._tx(300000, "S1")],
                                    "total": 1}}).encode()
        result = self._poll_body(body, urls=urls)
        self.assertEqual(len(urls), 1, "total=1 mà vẫn lấy thêm trang")
        self.assertEqual(result["amount"], 300000)


class TestWebhookNestedTransactions(_Base):
    def test_transactions_dict_single(self):
        res = self._webhook({"transactions": self._tx(300000, "W1")})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(self._payments(), [(self.invoice["id"], 300000, "SePay #W1")])

    def test_data_transactions_dict_single(self):
        res = self._webhook({"data": {"transactions": self._tx(300000, "W2")}})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(self._payments(), [(self.invoice["id"], 300000, "SePay #W2")])

    def test_data_transactions_list(self):
        res = self._webhook({"data": {"transactions": [self._tx(300000, "W3")]}})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("recorded"), 1)
        self.assertEqual(self._payments(), [(self.invoice["id"], 300000, "SePay #W3")])


class TestPollDictKeyedTransactions(_Base):
    def test_data_dict_keyed_by_id(self):
        body = json.dumps({"data": {"1001": self._tx(300000, "K1"),
                                    "1002": self._tx(300000, "K2")}}).encode()
        result = self._poll_body(body)
        self.assertTrue(result["fully_paid"], result)
        self.assertEqual([p[2] for p in self._payments()],
                         ["SePay #K1", "SePay #K2"])

    def test_top_level_dict_keyed_by_id(self):
        body = json.dumps({"1001": self._tx(300000, "K3")}).encode()
        result = self._poll_body(body)
        self.assertEqual(result["amount"], 300000, result)
        self.assertEqual([p[2] for p in self._payments()], ["SePay #K3"])


if __name__ == "__main__":
    unittest.main()
