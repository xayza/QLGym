"""Vòng rà soát 153 — đồng thời sâu lần chín.

FC1 webhook đơn không mã/không giờ: hai lần chuyển cùng số tiền qua hai
    lần gọi webhook riêng bị coi trùng rồi im lặng — lần hai có thể là
    chuyển thật lần hai, tiền thừa không có dấu vết để đối chiếu/hoàn.
FC1b đường poll: danh sách có 2 lần chuyển trần cùng số tiền, nợ chỉ
    đủ 1 lần — lần 2 rơi vào nhánh đã trả đủ rồi bị coi "đã ghi" chỉ vì
    trùng số tiền, không có nhật ký hoàn tiền.
FC2 nhập DAHAHI thủ công không giữ _DAHAHI_SYNC_LOCK: đồng bộ tự động
    đang chạy mà nhập tay chen vào, hai lô xen kẽ từng lượt làm lượt ra
    bị rejected trước khi lượt vào của lô kia được nhập.
FC3 webhook nhánh trả đủ đọc nợ trước khóa: hoàn tiền chen giữa lúc đọc
    nợ và lúc vào khóa làm nợ dương trở lại nhưng webhook vẫn báo "đã
    thanh toán đủ" và không ghi tiền.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import connect, init_db


class _HookConn:
    """Bọc connection để chèn một thao tác khác ngay trước một câu SQL."""

    def __init__(self, conn, predicate, action):
        self._conn = conn
        self._predicate = predicate
        self._action = action
        self.fired = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def execute(self, sql, parameters=()):
        if not self.fired and self._predicate(str(sql)):
            self.fired = True
            self._action()
        return self._conn.execute(sql, parameters)


class _SepayBase(unittest.TestCase):
    price = 600000

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test153.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        self.member = services.create_member(
            self.conn, {"full_name": "QR Một Năm Ba", "phone": "0900000153"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"], "plan_id": self.plan["id"]})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        self.code = self.invoice["code"]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM",
             "sepay_token": "tok"},
        )
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def _bare(self, amount):
        return {"transferAmount": amount, "content": self.code}

    def _refd(self, amount, ref):
        past = (datetime.now() - timedelta(hours=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        return {"id": ref, "transferAmount": amount, "content": self.code,
                "transaction_date": past}

    def _webhook(self, payload, token="tok"):
        return services.apply_sepay_webhook(self.conn, payload, token)

    def _payments(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments ORDER BY id")]

    def _unmatched(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'sepay_unmatched'"
            " ORDER BY id")]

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

        with mock.patch("app.services.urllib.request.urlopen", side_effect=fake):
            return services.check_sepay_payment(self.conn, self.invoice["id"])

    def _poll_list(self, items):
        body = json.dumps({"data": {"transactions": items}}).encode()
        return self._poll_body(body)


class BareWebhookAmbiguousTest(_SepayBase):
    def test_second_bare_transfer_leaves_audit_trace(self):
        first = self._webhook(self._bare(200000))
        self.assertTrue(first["ok"])
        self.assertEqual(first["amount"], 200000)
        second = self._webhook(self._bare(200000))
        self.assertTrue(second["ok"])
        self.assertTrue(second.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [200000])
        traces = [d for (d,) in self._unmatched()
                  if "không phân biệt" in d]
        self.assertEqual(len(traces), 1,
                         "lần chuyển trần thứ hai phải để lại dấu vết đối chiếu")
        third = self._webhook(self._bare(200000))
        self.assertTrue(third.get("duplicate"))
        self.assertEqual(
            len([d for (d,) in self._unmatched() if "không phân biệt" in d]),
            1, "gửi lại lần nữa không được spam thêm dòng nhật ký")

    def test_bare_second_transfer_after_fully_paid_leaves_audit_trace(self):
        self.assertTrue(self._webhook(self._bare(200000))["ok"])
        services.record_payment(self.conn, {
            "invoice_id": self.invoice["id"], "amount_vnd": 400000,
            "method": "cash"})
        self.assertEqual(services.invoice_debt(
            services.get_invoice(self.conn, self.invoice["id"])), 0)
        second = self._webhook(self._bare(200000))
        self.assertTrue(second.get("duplicate"))
        traces = [d for (d,) in self._unmatched()
                  if "không phân biệt" in d]
        self.assertEqual(len(traces), 1,
                         "hóa đơn đã trả đủ mà tiền trần về lần nữa phải có dấu vết")

    def test_ref_duplicate_stays_silent(self):
        self.assertTrue(self._webhook(self._refd(200000, "P1"))["ok"])
        second = self._webhook(self._refd(200000, "P1"))
        self.assertTrue(second.get("duplicate"))
        self.assertEqual(self._unmatched(), [],
                         "trùng đúng mã giao dịch là gửi lại thật, không cần dấu vết")

    def test_list_batch_bare_duplicates_still_count(self):
        result = self._webhook([self._bare(200000), self._bare(200000)])
        self.assertTrue(result["ok"])
        self.assertEqual(result["recorded"], 2)
        self.assertEqual([p[1] for p in self._payments()], [200000, 200000])
        self.assertEqual(self._unmatched(), [],
                         "hai lần chuyển trong cùng một lô đã đếm đủ, không cần dấu vết")


class PollBareCountingTest(_SepayBase):
    def test_poll_two_bare_transfers_debt_covers_one_audits_second(self):
        services.record_payment(self.conn, {
            "invoice_id": self.invoice["id"], "amount_vnd": 400000,
            "method": "cash"})
        result = self._poll_list([self._bare(200000), self._bare(200000)])
        self.assertTrue(result["fully_paid"])
        self.assertEqual([p[1] for p in self._payments()], [400000, 200000])
        traces = [d for (d,) in self._unmatched()
                  if "đã thanh toán đủ" in d]
        self.assertEqual(len(traces), 1,
                         "lần chuyển trần thứ hai trong danh sách phải có nhật ký hoàn tiền")

    def test_poll_bare_retry_stays_silent(self):
        self.assertTrue(self._webhook(self._bare(200000))["ok"])
        services.record_payment(self.conn, {
            "invoice_id": self.invoice["id"], "amount_vnd": 400000,
            "method": "cash"})
        result = self._poll_list([self._bare(200000)])
        self.assertTrue(result.get("duplicate"))
        self.assertEqual([p[1] for p in self._payments()], [200000, 400000])
        self.assertEqual(self._unmatched(), [],
                         "hỏi lại cùng một lần chuyển trần đã ghi thì im lặng như cũ")


class WebhookStaleDebtTest(_SepayBase):
    def other_conn(self):
        other = connect(self.db_path)
        other.execute("PRAGMA busy_timeout = 5000")
        return other

    def test_refund_between_debt_read_and_lock_records_payment(self):
        services.record_payment(self.conn, {
            "invoice_id": self.invoice["id"], "amount_vnd": 600000,
            "method": "cash"})
        self.assertEqual(services.invoice_debt(
            services.get_invoice(self.conn, self.invoice["id"])), 0)

        def refund_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
                    " reason) VALUES (?, ?, 200000, 'hoàn tiền chen giữa')",
                    (self.invoice["id"], self.member["id"]))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: sql.strip().startswith("BEGIN IMMEDIATE"),
            refund_elsewhere)
        result = services.apply_sepay_webhook(
            hook, self._bare(200000), "tok")
        self.assertTrue(hook.fired)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result.get("amount"), 200000)
        self.assertIn(200000, [p[1] for p in self._payments()
                               if p[2] == "SePay"])
        self.assertEqual(
            [d for (d,) in self._unmatched() if "đã thanh toán đủ" in d], [],
            "hoàn tiền chen giữa làm nợ dương lại thì webhook phải ghi tiền, không báo trả đủ")


class DahahiImportLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test153-dahahi.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0901010153"})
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
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def _record(self, index=1):
        when = (datetime.now() - timedelta(minutes=300 - index * 10))
        return {"employee_code": self.member["code"],
                "attenTime": when.strftime("%Y-%m-%d %H:%M:%S"),
                "attenId": f"E{index}"}

    def _checkin_count(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]

    def test_manual_import_waits_for_running_sync(self):
        # Nhập tay chen vào lúc đồng bộ đang chạy thì xếp hàng chờ lượt
        # kia xong rồi nhập tiếp, không từ chối ngay (vòng 32: nhiều lượt
        # nhập cùng một bản ghi đều trả về ok) và không nhập xen kẽ lệch
        # thứ tự.
        services._DAHAHI_SYNC_LOCK.acquire()
        try:
            done = []

            def try_import():
                other = connect(self.db_path)
                other.execute("PRAGMA busy_timeout = 5000")
                try:
                    result = services.import_dahahi_records(
                        other, [self._record()], "D1")
                    done.append(result)
                except services.GymError as exc:
                    done.append(str(exc))
                finally:
                    other.close()

            worker = threading.Thread(target=try_import)
            worker.start()
            worker.join(timeout=2)
            self.assertTrue(worker.is_alive(),
                            "nhập tay phải chờ đồng bộ xong, không nhập chen giữa")
            self.assertEqual(self._checkin_count(), 0)
        finally:
            services._DAHAHI_SYNC_LOCK.release()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["checkin"], 1)
        self.assertEqual(self._checkin_count(), 1)

    def test_nested_import_from_sync_thread_allowed(self):
        # Lượt đồng bộ đang giữ khóa gọi nhập tiếp (cùng luồng) vẫn phải
        # được — khóa phải là RLock, không thì đồng bộ tự khóa chết.
        services._DAHAHI_SYNC_LOCK.acquire()
        try:
            result = services.import_dahahi_records(
                self.conn, [self._record()], "D1")
            self.assertEqual(result["checkin"], 1)
            self.assertEqual(self._checkin_count(), 1)
        finally:
            services._DAHAHI_SYNC_LOCK.release()

    def test_manual_import_works_after_sync_lock_released(self):
        result = services.import_dahahi_records(
            self.conn, [self._record()], "D1")
        self.assertEqual(result["checkin"], 1)


if __name__ == "__main__":
    unittest.main()
