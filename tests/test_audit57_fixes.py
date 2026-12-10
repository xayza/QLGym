"""Vòng 57: đăng nhập/phân quyền/bảo mật sâu lần hai."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from app import services
from app.db import init_db, verify_password

APP_DIR = Path(__file__).resolve().parent.parent


class LoginHardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "u57.db")

    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()

    def test_authenticate_rejects_non_string_without_garbage_audit(self):
        for username, password in [(["admin"], "admin123"), ("admin", ["admin123"]),
                                   (True, "admin123"), ("admin", None)]:
            with self.subTest(username=repr(username)):
                with self.assertRaises(services.GymError):
                    services.authenticate(self.conn, username, password)
        details = [r[0] for r in self.conn.execute("SELECT detail FROM audit_logs").fetchall()]
        self.assertFalse(any("['admin']" in d or "True" in d for d in details), details)

    def test_login_audit_username_control_chars_sanitized(self):
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "x\nFAKE\tadmin ok", "sai-mat-khau")
        details = [r[0] for r in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'login_failed'").fetchall()]
        self.assertTrue(details)
        self.assertFalse(any("\n" in d or "\t" in d for d in details), details)

    def test_verify_password_malformed_stored_hash(self):
        for stored in ["pbkdf2_sha256$zz$00", "pbkdf2_sha256$" + "ab" * 5000 + "$00",
                       "pbkdf2_sha256$abc$00", None, 123]:
            with self.subTest(stored=str(stored)[:30]):
                self.assertFalse(verify_password("matkhau123", stored))


class AuditActorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "a57.db")
        self.admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        self.member = services.create_member(
            self.conn, {"full_name": "Audit 57", "phone": "0901005798"}, self.admin_id)

    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()

    def _actions(self):
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT action, user_id FROM audit_logs").fetchall()}

    def test_sensitive_ops_record_actor(self):
        services.start_trial(self.conn, self.member["id"], 1, user_id=self.admin_id)
        services.set_member_face_code(
            self.conn, self.member["id"], {"external_member_id": "FACE57"},
            user_id=self.admin_id)
        services.add_measurement(
            self.conn, self.member["id"], {"weight_kg": 70}, user_id=self.admin_id)
        event = services.face_scan(self.conn, {"external_member_id": "FACE57"})
        events = services.list_face_events(self.conn)
        services.delete_face_event(self.conn, events[0]["id"], user_id=self.admin_id)
        actions = self._actions()
        for action in ("start_trial", "set_face_code", "add_measurement", "delete_face_event"):
            self.assertEqual(actions.get(action), self.admin_id, actions)


class SecurityHttp57Test(unittest.TestCase):
    PORT = 8797

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, QLGYM_DB=str(Path(cls.tmp.name) / "http57.db"))
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1); break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 57")
        cls.admin = cls._login("admin", "admin123")
        assert cls._request("POST", "/api/users", token=cls.admin, body={
            "username": "pt57http", "password": "matkhau123", "role": "trainer"})[0] == 200
        cls.trainer = cls._login("pt57http", "matkhau123")
        _, _, body = cls._request("POST", "/api/members", token=cls.admin, body={
            "full_name": "Probe 57", "phone": "0901005799", "address": "Dia chi rieng 57"})
        cls.member = json.loads(body)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try: cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired: cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _request(cls, method, path, token=None, body=None, headers=None, raw=None):
        h = {"Content-Type": "application/json"}
        if token: h["Authorization"] = f"Bearer {token}"
        if headers: h.update(headers)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}", data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode(errors="replace")

    @classmethod
    def _login(cls, username, password):
        status, _, body = cls._request(
            "POST", "/api/login", body={"username": username, "password": password})
        assert status == 200, body
        return json.loads(body)["token"]

    def test_cross_site_origin_and_rebinding_host_blocked(self):
        code = self.member["code"]
        # Web lạ trên trình duyệt lễ tân POST giả lượt quét (không token máy):
        status, _, _ = self._request(
            "POST", "/api/face-events",
            body={"external_member_id": code, "external_event_id": "evil57-origin"},
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        # DNS rebinding: Origin khớp Host nhưng Host là tên miền công cộng.
        status, _, _ = self._request(
            "POST", "/api/face-events",
            body={"external_member_id": code, "external_event_id": "evil57-host"},
            headers={"Host": "evil.example", "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self._request(
            "GET", "/faces/x.jpg",
            headers={"Host": "evil.example", "Cookie": f"qlgym_token={self.admin}"})
        self.assertEqual(status, 403)
        # Khóa đăng nhập admin từ web lạ cũng bị chặn trước khi đếm lần sai.
        status, _, _ = self._request(
            "POST", "/api/login", body={"username": "admin", "password": "sai"},
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        # Máy quét thật không gửi Origin vẫn qua; app cùng origin vẫn qua.
        status, _, _ = self._request(
            "POST", "/api/face-events",
            body={"external_member_id": code, "external_event_id": "device57-ok"})
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            "POST", "/api/login", body={"username": "admin", "password": "admin123"},
            headers={"Origin": f"http://127.0.0.1:{self.PORT}"})
        self.assertEqual(status, 200)

    def test_device_face_response_minimal_member(self):
        status, _, body = self._request(
            "POST", "/api/face-events",
            body={"external_member_id": self.member["code"],
                  "external_event_id": "device57-minimal"})
        self.assertEqual(status, 200)
        member = json.loads(body).get("member") or {}
        for field in ("phone", "address", "email", "debt_vnd", "birth_date", "note"):
            self.assertNotIn(field, member)
        self.assertEqual(member.get("code"), self.member["code"])

    def test_deep_nested_json_is_400_not_500(self):
        raw = b'{"x":' + b"[" * 2000 + b"]" * 2000 + b"}"
        status, _, _ = self._request("POST", "/api/face-events", raw=raw)
        self.assertEqual(status, 400)

    def test_logout_cookie_token_invalidated(self):
        token = self._login("admin", "admin123")
        status, _, _ = self._request(
            "POST", "/api/logout", body={}, headers={"Cookie": f"qlgym_token={token}"})
        self.assertEqual(status, 200)
        status, _, _ = self._request("GET", "/api/members", token=token)
        self.assertEqual(status, 401)

    def test_trainer_no_device_info_and_backup_audited(self):
        status, _, _ = self._request("GET", "/api/device-info", token=self.trainer)
        self.assertEqual(status, 401)
        status, _, _ = self._request("GET", "/api/backup", token=self.admin)
        self.assertEqual(status, 200)
        status, _, body = self._request("GET", "/api/audit-logs", token=self.admin)
        actions = {a["action"]: a["username"] for a in json.loads(body)}
        self.assertEqual(actions.get("download_backup"), "admin")


if __name__ == "__main__":
    unittest.main()
