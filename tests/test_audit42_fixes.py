"""Vòng 42: đăng nhập/phân quyền/bảo mật API sâu."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class UserValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "u42.db")

    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()

    def test_create_user_rejects_garbage_and_unloginable_accounts(self):
        bad = [
            {"username": ["evil"], "password": "matkhau123", "role": "staff"},
            {"username": "ok1", "password": ["matkhau123"], "role": "staff"},
            {"username": "u" * 129, "password": "matkhau123", "role": "staff"},
            {"username": "ok2", "password": "p" * 1025, "role": "staff"},
            {"username": "ok3", "password": "matkhau123", "full_name": "x" * 101, "role": "staff"},
            {"username": "co khoang trang", "password": "matkhau123", "role": "staff"},
            {"username": "ok4", "password": "matkhau123", "full_name": ["X"], "role": "staff"},
        ]
        for payload in bad:
            with self.subTest(payload=str(payload)[:60]):
                with self.assertRaises(services.GymError):
                    services.create_user(self.conn, payload)

    def test_username_unicode_casefold_unique_and_login(self):
        services.create_user(self.conn, {"username": "ÄBC", "password": "matkhau1", "role": "staff"})
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {"username": "äbc", "password": "matkhau2", "role": "admin"})
        self.assertEqual(services.authenticate(self.conn, "äbc", "matkhau1")["username"], "ÄBC")

    def test_update_user_is_active_false_string_and_garbage(self):
        user = services.create_user(self.conn, {"username": "victim42", "password": "matkhau123", "role": "staff"})
        self.assertEqual(services.update_user(self.conn, user["id"], {"is_active": "false"})["is_active"], 0)
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, user["id"], {"full_name": ["x"]})
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, user["id"], {"password": "p" * 1025})

    def test_authenticate_hides_session_version_and_checks_dummy_password(self):
        user = services.authenticate(self.conn, "admin", "admin123")
        self.assertNotIn("session_version", user)
        self.assertNotIn("password_hash", user)
        with mock.patch.object(services, "verify_password", wraps=services.verify_password) as verify:
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "khong-ton-tai-42", "sai-mat-khau")
            self.assertTrue(verify.called)


class SecurityHttpTest(unittest.TestCase):
    PORT = 8792

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, QLGYM_DB=str(Path(cls.tmp.name) / "http42.db"))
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
            raise RuntimeError("không khởi động được server test vòng 42")
        cls.admin = cls._login("admin", "admin123")
        for username, role in (("nv42http", "staff"), ("pt42http", "trainer")):
            assert cls._request("POST", "/api/users", token=cls.admin, body={
                "username": username, "password": "matkhau123", "role": role})[0] == 200
        cls.staff = cls._login("nv42http", "matkhau123")
        cls.trainer = cls._login("pt42http", "matkhau123")
        cls._request("PUT", "/api/settings/dahahi", token=cls.admin, body={
            "domain": "x.local", "app_key": "APPKEY42", "secret_key": "SECRET42", "device_code": "DEV1"})
        _, _, body = cls._request("POST", "/api/members", token=cls.admin, body={
            "full_name": "Formula42", "phone": "0901004299"})
        cls.member = json.loads(body)
        # Tên BOM đời cũ (vòng 80 chặn nhập mới): CSV vẫn phải thoát.
        _conn = sqlite3.connect(Path(cls.tmp.name) / "http42.db")
        _conn.execute("UPDATE members SET full_name = ? WHERE id = ?",
                      ("\ufeff=2+5", cls.member["id"]))
        _conn.commit(); _conn.close()
        cls._request("POST", "/api/members", token=cls.admin, body={
            "full_name": "|2+5", "phone": "0901004298"})
        cls._request("POST", "/api/face-events", token=cls.admin, body={
            "external_member_id": cls.member["code"], "external_event_id": "evt42",
            "avatar": "/faces/scan42.jpg", "secret_field": "RAWSECRET42"})

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try: cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired: cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _request(cls, method, path, token=None, body=None, headers=None):
        h = {"Content-Type": "application/json"}
        if token: h["Authorization"] = f"Bearer {token}"
        if headers: h.update(headers)
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.PORT}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")

    @classmethod
    def _login(cls, username, password):
        status, _, body = cls._request("POST", "/api/login", body={"username": username, "password": password})
        assert status == 200, body
        return json.loads(body)["token"]

    def test_staff_and_trainer_do_not_see_dahahi_app_key(self):
        for token in (self.staff, self.trainer):
            status, _, body = self._request("GET", "/api/settings/dahahi", token=token)
            self.assertEqual(status, 200)
            self.assertNotIn("APPKEY42", body)
            self.assertNotIn("SECRET42", body)
        self.assertIn("APPKEY42", self._request("GET", "/api/settings/dahahi", token=self.admin)[2])

    def test_face_events_hide_raw_payload_but_keep_scan_image(self):
        for token in (self.admin, self.staff, self.trainer):
            status, _, body = self._request("GET", "/api/face-events", token=token)
            self.assertEqual(status, 200)
            self.assertNotIn("raw_payload", body)
            self.assertNotIn("RAWSECRET42", body)
            events = json.loads(body)
            self.assertEqual(events[0].get("image_url"), "/faces/scan42.jpg")
        _, _, body = self._request("GET", f"/api/members/{self.member['id']}/detail", token=self.trainer)
        self.assertNotIn("raw_payload", body)
        self.assertNotIn("RAWSECRET42", body)

    def test_security_headers_and_no_store_api(self):
        _, headers, _ = self._request("GET", "/")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        _, headers, _ = self._request("GET", "/api/members", token=self.admin)
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_huge_ids_are_400_without_internal_error_leak(self):
        huge = "9" * 30
        for path in (f"/api/subscriptions?member_id={huge}", f"/api/classes/{huge}"):
            status, _, body = self._request("GET", path, token=self.admin)
            self.assertEqual(status, 400, path)
            self.assertNotIn("SQLite", body)
            self.assertNotIn("Lỗi hệ thống:", body)

    def test_csv_formula_variants_neutralized(self):
        status, _, body = self._request("GET", "/api/reports/export?kind=members", token=self.staff)
        self.assertEqual(status, 200)
        self.assertNotIn(",\ufeff=2+5", body)
        self.assertNotIn(",|2+5", body)

    def test_bearer_scheme_case_insensitive(self):
        status, _, _ = self._request("GET", "/api/members", headers={"Authorization": f"bearer {self.admin}"})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
