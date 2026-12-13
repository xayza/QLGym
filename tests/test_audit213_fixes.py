"""Vòng rà soát 213 — đồng thời/khóa ghi sâu lần mười lăm.

A Ghi nhật ký/sổ đếm sau đóng cửa: audit nhập DAHAHI thủ công,
   login_failed/login_locked (đóng cửa chen lúc kiểm tra mật khẩu),
   access_denied và logout vẫn ghi sau sao lưu đóng cửa của bản app
   khác. Nay đóng cửa thì bỏ ghi phụ, thao tác chính vẫn trả đúng
   kết quả (nhập xong, sai mật khẩu, khóa tạm, đăng xuất).
B run() init_db trước khi bind cổng: bản app thứ hai bind hỏng vẫn
   migration/seed admin mặc định vào DB đã đóng cửa. Nay bind xong
   mới init_db, bind hỏng không chạm DB.
C (JS) poll gắn mã mặt cho hội viên chờ A về sau khi đã mở đăng ký
   mặt cho B thì xóa pending + đóng modal của B.
D (JS) sửa form cài đặt VietQR/DAHAHI trong lúc đang lưu bị kết quả
   lưu ghi đè mất phần vừa sửa.
E access_denied GET giữ khóa chống spam trong lúc ghi DB chờ khóa
   SQLite của route ghi, route ghi lại chờ khóa chống spam: kẹt tới
   busy_timeout 5 giây và mất dòng audit GET. Nay xét/ghi audit trái
   quyền dưới khóa ghi như mọi đường ghi, thứ tự khóa thống nhất.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import connect, init_db

ROOT = Path(__file__).resolve().parent.parent


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server._DENIED_AUDIT_AT.clear()
        services.closing_event().clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server._DENIED_AUDIT_AT.clear()
        services.closing_event().clear()
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _audit_count(self, action: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = ?",
            (action,)).fetchone()[0]

    def _set_closed(self, value: str = "1") -> None:
        other = connect(self.db_path)
        try:
            services.set_setting(other, "shop_closed", value)
            other.commit()
        finally:
            other.close()


class TestAuditAfterClose(_Base):
    def test_import_dahahi_audit_skipped_when_closed(self):
        self._set_closed()
        result = services.import_dahahi_records(
            self.conn, [], user_id=1)
        self.assertEqual(result["total"], 0)
        self.assertEqual(self._audit_count("import_dahahi"), 0)

    def test_import_dahahi_audit_written_when_open(self):
        result = services.import_dahahi_records(
            self.conn, [], user_id=1)
        self.assertEqual(result["total"], 0)
        self.assertEqual(self._audit_count("import_dahahi"), 1)

    def test_wrong_login_closing_during_verify_writes_nothing(self):
        def verify_then_close(password, stored_hash):
            self._set_closed()
            return False

        with mock.patch.object(
                services, "verify_password", verify_then_close):
            with self.assertRaises(services.GymError) as ctx:
                services.authenticate(self.conn, "admin", "sai213")
        self.assertIn("Sai tên đăng nhập", str(ctx.exception))
        self.assertEqual(self._audit_count("login_failed"), 0)
        failures, _reported, _cleared = (
            services._db_login_failure_state(
                self.conn, "admin", time.time()))
        self.assertEqual(failures, [])
        self.assertEqual(services._login_failures.get("admin", []), [])

    def test_wrong_login_open_still_counts_and_audits(self):
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "sai213")
        self.assertEqual(self._audit_count("login_failed"), 1)
        failures, _reported, _cleared = (
            services._db_login_failure_state(
                self.conn, "admin", time.time()))
        self.assertEqual(len(failures), 1)

    def _seed_locked(self):
        now = time.time()
        services._store_db_login_failures(
            self.conn, "admin", [now - 10] * 5, False)
        self.conn.commit()

    def test_locked_login_closing_after_check_writes_nothing(self):
        self._seed_locked()
        calls = {"count": 0}
        real_closed = services._shop_closed

        def closed_after_first_check(conn):
            calls["count"] += 1
            if calls["count"] == 1:
                self._set_closed()
                return False
            return real_closed(conn)

        with mock.patch.object(
                services, "_shop_closed", closed_after_first_check):
            with self.assertRaises(services.GymError) as ctx:
                services.authenticate(self.conn, "admin", "admin123")
        self.assertIn("quá nhiều lần", str(ctx.exception))
        self.assertEqual(self._audit_count("login_locked"), 0)
        _failures, reported, _cleared = (
            services._db_login_failure_state(
                self.conn, "admin", time.time()))
        self.assertFalse(reported)

    def test_locked_login_open_still_audits_once(self):
        self._seed_locked()
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "admin123")
        self.assertEqual(self._audit_count("login_locked"), 1)

    def test_access_denied_skipped_when_closed_not_spam_consumed(self):
        user = {"id": 1, "username": "nv213", "role": "staff"}
        self._set_closed()
        server._audit_access_denied(user, "/api/users", conn=self.conn)
        self.assertEqual(self._audit_count("access_denied"), 0)
        self._set_closed("0")
        server._audit_access_denied(user, "/api/users", conn=self.conn)
        self.assertEqual(self._audit_count("access_denied"), 1)

    def test_access_denied_skipped_while_closing_event(self):
        user = {"id": 1, "username": "nv213b", "role": "staff"}
        services.closing_event().set()
        try:
            server._audit_access_denied(
                user, "/api/reports", conn=self.conn)
        finally:
            services.closing_event().clear()
        self.assertEqual(self._audit_count("access_denied"), 0)
        server._audit_access_denied(user, "/api/reports", conn=self.conn)
        self.assertEqual(self._audit_count("access_denied"), 1)


class TestLogoutAuditAfterClose(_Base):
    def test_logout_after_close_pops_token_without_audit(self):
        env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        env.start()
        httpd = server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.QLGymHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        def req(method, path, token=None, body=None):
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=10)
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            conn.request(
                method, path, body=json.dumps(body or {}).encode(),
                headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            conn.close()
            return resp.status, json.loads(raw) if raw else {}

        try:
            status, data = req("POST", "/api/login", body={
                "username": "admin", "password": "admin123"})
            self.assertEqual(status, 200, data)
            token = data["token"]
            self._set_closed()
            status, _ = req("POST", "/api/logout", token)
            self.assertEqual(status, 200)
            self.assertEqual(self._audit_count("logout"), 0)
            status, _ = req("GET", "/api/members", token)
            self.assertEqual(status, 401)
            # Mở cửa lại: đăng nhập + đăng xuất ghi audit như cũ.
            self._set_closed("0")
            status, data = req("POST", "/api/login", body={
                "username": "admin", "password": "admin123"})
            self.assertEqual(status, 200, data)
            status, _ = req("POST", "/api/logout", data["token"])
            self.assertEqual(status, 200)
            self.assertEqual(self._audit_count("logout"), 1)
        finally:
            httpd.shutdown()
            httpd.server_close()
            env.stop()


class TestRunBindBeforeInit(_Base):
    def _driver(self, port):
        payload = Path(self.tmp.name) / f"payload-{uuid.uuid4().hex}.json"
        payload.write_text(json.dumps({"port": port}))
        code = (
            "import json,sys;"
            "sys.path.insert(0, sys.argv[1]);"
            "from app.server import run;"
            "run(port=json.loads(open(sys.argv[2]).read())['port'])"
        )
        env = dict(os.environ, QLGYM_DB=str(self.db_path))
        return subprocess.Popen(
            [sys.executable, "-c", code, str(ROOT), str(payload)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True)

    def _staff_only_closed(self):
        self.conn.execute(
            "UPDATE users SET username = 'nv213', role = 'staff'"
            " WHERE username = 'admin'")
        services.set_setting(self.conn, "shop_closed", "1")
        self.conn.commit()

    def test_bind_failure_does_not_seed_admin_or_reopen(self):
        self._staff_only_closed()
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        try:
            proc = self._driver(port)
            out, _ = proc.communicate(timeout=20)
        finally:
            blocker.close()
        self.assertNotEqual(proc.returncode, 0, out)
        usernames = [row[0] for row in self.conn.execute(
            "SELECT username FROM users ORDER BY id")]
        self.assertEqual(usernames, ["nv213"], out)
        flag = self.conn.execute(
            "SELECT value FROM app_settings WHERE key = 'shop_closed'"
        ).fetchone()[0]
        self.assertEqual(str(flag), "1", out)

    def test_successful_start_seeds_admin_and_reopens(self):
        self._staff_only_closed()
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        proc = self._driver(port)
        try:
            deadline = time.time() + 15
            usernames = []
            flag = "1"
            while time.time() < deadline:
                usernames = [row[0] for row in self.conn.execute(
                    "SELECT username FROM users ORDER BY id")]
                row = self.conn.execute(
                    "SELECT value FROM app_settings"
                    " WHERE key = 'shop_closed'").fetchone()
                flag = str(row[0]) if row else ""
                if "admin" in usernames and flag == "0":
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            self.assertIn("admin", usernames)
            self.assertEqual(flag, "0")
        finally:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=10)


class TestDeniedAuditLockOrder(_Base):
    def test_get_denied_and_write_denied_do_not_deadlock(self):
        user_get = {"id": 1, "username": "nv213get", "role": "staff"}
        user_write = {"id": 1, "username": "nv213write", "role": "staff"}
        env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        env.start()
        thread = threading.Thread(
            target=server._audit_access_denied,
            args=(user_get, "/api/users"))
        try:
            with services.write_lock():
                self.conn.execute("BEGIN IMMEDIATE")
                thread.start()
                time.sleep(0.5)
                started = time.monotonic()
                server._audit_access_denied(
                    user_write, "/api/reports", conn=self.conn)
                elapsed = time.monotonic() - started
                if self.conn.in_transaction:
                    self.conn.commit()
            thread.join(timeout=10)
        finally:
            env.stop()
        self.assertFalse(thread.is_alive())
        self.assertLess(elapsed, 3, f"audit route ghi kẹt {elapsed:.1f}s")
        self.assertEqual(self._audit_count("access_denied"), 2)


if __name__ == "__main__":
    unittest.main()
