"""Vòng rà soát 48 — đồng thời/race sâu.

AR1 khóa ghi chỉ trong 1 tiến trình: 2 bản app cùng DB thu tiền trùng;
AR2 update_dahahi_settings thiếu khóa ghi (decorator gắn nhầm hàm kiểm tra
URL) nên sửa từng phần song song mất cập nhật; AR3 thao tác ghi đang chờ
khóa vẫn chạy sau khi đóng cửa/tài khoản bị hạ quyền; AR4 đăng nhập đua
đổi mật khẩu vẫn cấp token sống; AR5 đồng bộ DAHAHI chồng lượt + cài đặt
đổi giữa lúc tải vẫn nhập theo cài đặt cũ; AR6 token SePay đổi giữa chừng
vẫn ghi tiền; AR7 báo cáo/tổng quan đọc nhiều query không cùng snapshot;
AR8 SQLite bị khóa từ tiến trình khác vỡ lỗi thô.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import connect, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit48.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_invoice(self, price=300000):
        self.seq += 1
        plan = services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": 100 + self.seq})
        member = services.create_member(
            self.conn, {"full_name": f"Race {self.seq}", "phone": f"09000048{self.seq:02d}"})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, plan, invoice

    def race(self, fns):
        barrier = threading.Barrier(len(fns))
        out: list = [None] * len(fns)

        def worker(i, fn):
            conn = connect(self.db_path)
            try:
                barrier.wait(timeout=10)
                out[i] = ("ok", fn(conn))
            except Exception as exc:  # noqa: BLE001
                out[i] = ("err", f"{type(exc).__name__}: {exc}")
                conn.rollback()
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(fns)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return out


def _mp_pay(db_path, invoice_id, barrier, queue):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from app import services as sv
    from app.db import connect as cn

    conn = cn(db_path)
    try:
        barrier.wait(timeout=10)
        original = sv.get_invoice

        def slow(conn_, iid):
            row = original(conn_, iid)
            time.sleep(0.3)  # nới cửa sổ kiểm tra-rồi-ghi như đĩa chậm
            return row

        sv.get_invoice = slow
        queue.put(("ok", sv.record_payment(
            conn, {"invoice_id": invoice_id, "amount_vnd": 300000})["amount_vnd"]))
    except Exception as exc:  # noqa: BLE001
        queue.put(("err", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


class CrossProcessWriteTest(_Base):
    def test_two_processes_cannot_overpay_same_invoice(self):
        _member, _plan, invoice = self.member_with_invoice()
        self.conn.close()
        barrier = mp.Barrier(2)
        queue = mp.Queue()
        procs = [mp.Process(target=_mp_pay, args=(str(self.db_path), invoice["id"], barrier, queue))
                 for _ in range(2)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=20)
        results = [queue.get(timeout=5) for _ in procs]
        self.conn = connect(self.db_path)
        total = self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd), 0) FROM payments").fetchone()[0]
        self.assertEqual(total, 300000, results)
        self.assertEqual(sum(1 for status, _ in results if status == "ok"), 1, results)

    def test_sqlite_locked_by_other_process_is_friendly_error(self):
        _member, _plan, invoice = self.member_with_invoice()
        other = connect(self.db_path)
        other.execute("BEGIN IMMEDIATE")
        other.execute("UPDATE app_settings SET value = value WHERE key = 'vietqr_bank'")
        conn = connect(self.db_path)
        conn.execute("PRAGMA busy_timeout = 100")
        try:
            with self.assertRaises(services.GymError) as ctx:
                services.record_payment(
                    conn, {"invoice_id": invoice["id"], "amount_vnd": 1000})
            self.assertIn("bận", str(ctx.exception))
        finally:
            conn.close()
            other.rollback()
            other.close()


class DahahiSettingsRaceTest(_Base):
    def test_partial_updates_concurrently_keep_both_fields(self):
        services.update_dahahi_settings(self.conn, {
            "domain": "old.example", "device_code": "DEV0",
            "secret_key": "s3cret", "enabled": True})
        for _ in range(10):
            services.update_dahahi_settings(
                self.conn, {"domain": "old.example", "device_code": "DEV0"})
            out = self.race([
                lambda c: services.update_dahahi_settings(c, {"domain": "new.example"}),
                lambda c: services.update_dahahi_settings(c, {"device_code": "DEV1"}),
            ])
            self.assertTrue(all(status == "ok" for status, _ in out), out)
            settings = services.get_dahahi_settings(self.conn)
            self.assertEqual(
                (settings["domain"], settings["device_code"]),
                ("new.example", "DEV1"))


class DahahiSyncRaceTest(_Base):
    def _setup_sync(self):
        member, _plan, _invoice = self.member_with_invoice()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE48"})
        services.update_dahahi_settings(self.conn, {
            "domain": "d.example", "api_url": "https://d.example/api",
            "device_code": "DEV0", "secret_key": "s3cret", "enabled": True})
        services.set_setting(self.conn, "dahahi_last_status", "trạng thái cũ")
        self.conn.commit()
        occurred = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
        return member, {"data": [{
            "external_member_id": "FACE48", "occurred_at": occurred,
            "event_id": "EV48"}]}

    def test_settings_changed_during_fetch_aborts_import(self):
        member, payload = self._setup_sync()
        started, release = threading.Event(), threading.Event()

        def fetcher(url, headers, params):
            started.set()
            release.wait(timeout=10)
            return payload

        out = {}

        def do_sync():
            conn = connect(self.db_path)
            try:
                out["res"] = services.sync_dahahi(conn, fetcher=fetcher)
            except Exception as exc:  # noqa: BLE001
                out["err"] = exc
            finally:
                conn.close()

        thread = threading.Thread(target=do_sync)
        thread.start()
        self.assertTrue(started.wait(timeout=5))
        services.update_dahahi_settings(
            self.conn, {"secret_key": "rotated", "device_code": "DEV9"})
        release.set()
        thread.join(timeout=10)
        self.assertIn("err", out, out)
        events = self.conn.execute(
            "SELECT COUNT(*) FROM face_events WHERE external_member_id = 'FACE48'"
        ).fetchone()[0]
        self.assertEqual(events, 0)
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL",
            (member["id"],)).fetchone()[0]
        self.assertEqual(open_rows, 0)
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["last_status"], "trạng thái cũ")

    def test_second_sync_while_first_running_is_rejected(self):
        _member, payload = self._setup_sync()
        started, release = threading.Event(), threading.Event()

        def slow_fetcher(url, headers, params):
            started.set()
            release.wait(timeout=10)
            return {"data": []}

        out = {}

        def do_sync():
            conn = connect(self.db_path)
            try:
                out["res"] = services.sync_dahahi(conn, fetcher=slow_fetcher)
            except Exception as exc:  # noqa: BLE001
                out["err"] = exc
            finally:
                conn.close()

        thread = threading.Thread(target=do_sync)
        thread.start()
        try:
            self.assertTrue(started.wait(timeout=5))
            with self.assertRaises(services.GymError):
                services.sync_dahahi(self.conn, fetcher=lambda u, h, p: payload)
        finally:
            release.set()
            thread.join(timeout=10)


class SepayTokenRotationTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        _member, _plan, self.invoice = self.member_with_invoice()
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "sepay_token": "tok-cu"})

    def _rotate(self):
        conn = connect(self.db_path)
        try:
            services.update_vietqr_settings(conn, {
                "bank": "MB", "account": "123456789",
                "account_name": "CLUB GYM", "sepay_token": "tok-moi"})
        finally:
            conn.close()

    def _paid_total(self):
        return self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd), 0) FROM payments").fetchone()[0]

    def test_webhook_token_rotated_mid_processing_not_recorded(self):
        original = services._sepay_item_codes

        def codes_then_rotate(item):
            result = original(item)
            self._rotate()
            return result

        with mock.patch.object(services, "_sepay_item_codes", codes_then_rotate):
            res = services.apply_sepay_webhook(self.conn, {
                "id": 4801, "content": self.invoice["code"],
                "transferAmount": 100000, "transferType": "in"}, "tok-cu")
        self.assertFalse(res.get("ok") and not res.get("duplicate"), res)
        self.assertEqual(self._paid_total(), 0)

    def test_poll_token_rotated_during_network_not_recorded(self):
        body = json.dumps({"data": [{
            "id": 4802, "amount_in": 100000,
            "transaction_content": self.invoice["code"]}]}).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return body

        def urlopen_then_rotate(req, timeout=None):
            self._rotate()
            return FakeResp()

        with mock.patch("app.services.urllib.request.urlopen", urlopen_then_rotate):
            with self.assertRaises(services.GymError):
                services.check_sepay_payment(self.conn, self.invoice["id"])
        self.assertEqual(self._paid_total(), 0)


class AuthenticateRaceTest(_Base):
    def test_password_changed_during_verify_fails_login(self):
        staff = services.create_user(self.conn, {
            "username": "staff48", "password": "secret1", "role": "staff"})
        original = services.verify_password

        def verify_then_rotate(password, stored):
            ok = original(password, stored)
            conn = connect(self.db_path)
            try:
                services.update_user(
                    conn, staff["id"], {"password": "newpass1"}, user_id=1)
            finally:
                conn.close()
            return ok

        with mock.patch.object(services, "verify_password", verify_then_rotate):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "staff48", "secret1")


class ReadSnapshotTest(_Base):
    def test_dashboard_reads_one_snapshot(self):
        _member, _plan, invoice = self.member_with_invoice()
        original = services.list_members

        def list_then_pay(conn, *args, **kwargs):
            rows = original(conn, *args, **kwargs)
            other = connect(self.db_path)
            try:
                services.record_payment(
                    other, {"invoice_id": invoice["id"], "amount_vnd": 300000})
            finally:
                other.close()
            return rows

        with mock.patch.object(services, "list_members", list_then_pay):
            data = services.dashboard(self.conn)
        # Khoản thu commit giữa lúc dashboard đang đọc không được nửa
        # trong nửa ngoài: snapshot từ đầu dashboard chưa có khoản này.
        self.assertEqual(data["revenue_today_vnd"], 0, data)


class HttpGateRaceTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        _member, _plan, self.invoice = self.member_with_invoice()
        self.staff = services.create_user(self.conn, {
            "username": "staff48", "password": "secret1", "role": "staff"})
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "sepay_token": "tok"})
        self.conn.close()
        self.conn = connect(self.db_path)
        server_module._CLOSING.clear()
        server_module.TOKENS.clear()
        self.env = mock.patch.dict(os.environ, {"QLGYM_DB": str(self.db_path)})
        self.env.start()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.QLGymHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        server_module._CLOSING.clear()
        server_module.TOKENS.clear()
        self.env.stop()
        super().tearDown()

    def request(self, path, body=None, token=None, method="POST"):
        # http.client thay vì urllib: test mock urllib.request.urlopen cho
        # đường SePay phía server, client test không được bị mock đó nuốt.
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                method, path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json",
                         **({"Authorization": f"Bearer {token}"} if token else {})})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def login(self, username="admin", password="admin123"):
        status, data = self.request(
            "/api/login", {"username": username, "password": password})
        self.assertEqual(status, 200, data)
        return data["token"]

    def paid_total(self):
        return self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd), 0) FROM payments").fetchone()[0]

    def queued_payment(self, token, amount, while_queued):
        lock = services.write_lock()
        lock.acquire()
        out = {}
        thread = threading.Thread(target=lambda: out.__setitem__(
            "res", self.request(
                "/api/payments",
                {"invoice_id": self.invoice["id"], "amount_vnd": amount}, token)))
        thread.start()
        time.sleep(0.5)  # request đã qua kiểm tra đầu, đang chờ khóa ghi
        while_queued()
        lock.release()
        thread.join(timeout=10)
        return out["res"]

    def test_queued_payment_rejected_after_account_demoted(self):
        token = self.login("staff48", "secret1")

        def demote():
            conn = connect(self.db_path)
            conn.execute(
                "UPDATE users SET role = 'trainer',"
                " session_version = session_version + 1 WHERE id = ?",
                (self.staff["id"],))
            conn.commit()
            conn.close()

        status, _data = self.queued_payment(token, 100000, demote)
        self.assertEqual(status, 401)
        self.assertEqual(self.paid_total(), 0)

    def test_queued_payment_rejected_after_closing_started(self):
        token = self.login()
        status, _data = self.queued_payment(
            token, 50000, server_module._CLOSING.set)
        self.assertNotEqual(status, 200)
        self.assertEqual(self.paid_total(), 0)

    def test_login_token_dead_if_password_changed_after_authenticate(self):
        original = services.authenticate

        def auth_then_rotate(conn, username, password):
            user = original(conn, username, password)
            if username == "staff48":
                other = connect(self.db_path)
                try:
                    services.update_user(
                        other, self.staff["id"], {"password": "newpass1"}, user_id=1)
                finally:
                    other.close()
            return user

        with mock.patch.object(services, "authenticate", auth_then_rotate):
            status, data = self.request(
                "/api/login", {"username": "staff48", "password": "secret1"})
        self.assertEqual(status, 200, data)
        status, _ = self.request("/api/members", token=data["token"], method="GET")
        self.assertEqual(status, 401)

    def test_sepay_poll_rejected_if_account_demoted_during_network(self):
        token = self.login("staff48", "secret1")
        body = json.dumps({"data": [{
            "id": 4803, "amount_in": 100000,
            "transaction_content": self.invoice["code"]}]}).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return body

        def urlopen_then_demote(req, timeout=None):
            conn = connect(self.db_path)
            conn.execute(
                "UPDATE users SET role = 'trainer',"
                " session_version = session_version + 1 WHERE id = ?",
                (self.staff["id"],))
            conn.commit()
            conn.close()
            return FakeResp()

        with mock.patch("app.services.urllib.request.urlopen", urlopen_then_demote):
            status, _ = self.request(
                f"/api/vietqr/status?invoice_id={self.invoice['id']}",
                token=token, method="GET")
        self.assertEqual(status, 401)
        self.assertEqual(self.paid_total(), 0)

    def test_login_prunes_expired_tokens(self):
        server_module.TOKENS["expired48"] = {
            "user_id": 1, "session_version": 0,
            "created_at": time.time() - 25 * 3600}
        self.login()
        self.assertNotIn("expired48", server_module.TOKENS)


if __name__ == "__main__":
    unittest.main()
