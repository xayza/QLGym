"""Vong ra soat 207 — phan quyen sau lan 14 (74/100 chuoi 134-233).

A Vai tro/ten dang nhap dau to hop o migration/seed (app/db.py):
    role "ad\\u0301min" bi ha xuong PT roi seed them admin/admin123.
B Audit trai quyen (app/server.py): bucket /api/other gop moi tai
    nguyen la, duong bien the (/api/invoices/, /api/%75sers,
    PATCH /api/users) tra 404/400/405 khong dau vet.
C PT diem danh tay gui occurred_at lui ngay + source=face +
    match_score gia lap luot quet mat qua khu.
D Dang xuat khong xoa DOM du lieu phien cu (dashboard/chuong/bang/
    bao cao/modal) — harness JS rieng.
E URL dong bo DAHAHI giu doan path chua token cho nhan vien;
    trang thai chua credential tran (token=/Bearer/api_key:).
F Audit cai dat nhay cam thieu co doi App key/API/bat-tat/chu ky/
    ten tai khoan; tran audit login_failed nuot login_locked.
"""

from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import hash_password, init_db


class LegacyRoleMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _legacy(self, name: str, username: str, role: str):
        path = Path(self.tmp.name) / name
        raw = sqlite3.connect(path)
        raw.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT,"
            " password_hash TEXT, full_name TEXT, role TEXT,"
            " is_active INTEGER, session_version INTEGER, version INTEGER,"
            " created_at TEXT, updated_at TEXT)")
        raw.execute(
            "INSERT INTO users VALUES (1, ?, ?, 'Nguyễn Văn Đức', ?,"
            " 1, 0, 0, '', '')",
            (username, hash_password("secret1"), role))
        raw.commit()
        raw.close()
        return init_db(path)

    def test_combining_admin_stays_admin_no_seed(self) -> None:
        conn = self._legacy("a.db", "boss207", "ad\u0301min")
        try:
            rows = [(r[0], r[1], r[2]) for r in conn.execute(
                "SELECT username, role, full_name FROM users")]
            self.assertEqual(rows, [("boss207", "admin", "Nguyễn Văn Đức")])
        finally:
            conn.close()

    def test_combining_staff_and_trainer_marks(self) -> None:
        for index, (role, expected) in enumerate((
                ("sta\u20d0ff", "staff"), ("tra\u1ab0iner", "trainer"))):
            with self.subTest(role=role):
                conn = self._legacy(f"b{index}.db", f"user{index}", role)
                try:
                    got = conn.execute(
                        "SELECT role FROM users WHERE username = ?",
                        (f"user{index}",)).fetchone()[0]
                    self.assertEqual(got, expected)
                finally:
                    conn.close()

    def test_combining_username_admin_blocks_seed(self) -> None:
        conn = self._legacy("c.db", "ad\u0301min", "staff")
        try:
            rows = conn.execute("SELECT username FROM users").fetchall()
            self.assertEqual(len(rows), 1, rows)
        finally:
            conn.close()

    def test_unknown_role_still_trainer_and_seed(self) -> None:
        conn = self._legacy("d.db", "boss207", "manager")
        try:
            rows = {(r[0], r[1]) for r in conn.execute(
                "SELECT username, role FROM users")}
            self.assertIn(("boss207", "trainer"), rows)
            self.assertIn(("admin", "admin"), rows)
        finally:
            conn.close()


class DeniedAuditBucketTest(unittest.TestCase):
    def test_known_resources_distinct_buckets(self) -> None:
        buckets = {
            server._denied_audit_bucket(path) for path in (
                "/api/members", "/api/plans", "/api/shutdown",
                "/api/settings/vietqr", "/api/settings/dahahi",
                "/api/reports", "/api/reports/export",
                "/api/data/health", "/api/data/optimize")}
        self.assertEqual(len(buckets), 9, buckets)

    def test_arbitrary_suffix_still_grouped(self) -> None:
        self.assertEqual(
            server._denied_audit_bucket("/api/users-spam207-1"),
            server._denied_audit_bucket("/api/users-spam207-2"))
        self.assertEqual(
            server._denied_audit_bucket("/api/settings/spam207-1"),
            "/api/settings")
        self.assertEqual(
            server._denied_audit_bucket("/api/settings/spam207-2"),
            "/api/settings")

    def test_normalized_variant_paths(self) -> None:
        for raw, expected in (
                ("/api//INVOICES/", "/api/invoices"),
                ("/api/%75sers", "/api/users"),
                ("/api/%2562ackup", "/api/backup"),
                ("/api/checkins/../users", "/api/users"),
                ("/api/settings;jsessionid=x/vietqr",
                 "/api/settings/vietqr"),
                ("/api/ｉｎｖｏｉｃｅｓ", "/api/invoices")):
            with self.subTest(raw=raw):
                self.assertEqual(server._normalized_api_path(raw), expected)


class _HttpBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit207.db"
        self.conn = init_db(self.path)
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        self.yesterday = services.today() - timedelta(days=1)
        self.members = []
        for index in range(2):
            member = services.create_member(self.conn, {
                "full_name": f"Member207 {index}",
                "phone": f"090002070{index}"})
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": self.plan["id"],
                "start_date": (
                    services.today() - timedelta(days=3)).isoformat()})
            self.members.append(member)
        services.create_user(self.conn, {
            "username": "pt207", "password": "secret1",
            "full_name": "PT", "role": "trainer"}, user_id=1)
        services.create_user(self.conn, {
            "username": "nv207", "password": "secret1",
            "full_name": "NV", "role": "staff"}, user_id=1)
        self.conn.close()
        server._DENIED_AUDIT_AT.clear()
        self._env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.path)})
        self._env.start()
        self.httpd = server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.QLGymHandler)
        threading.Thread(
            target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._env.stop()
        server._DENIED_AUDIT_AT.clear()
        self.tmp.cleanup()

    def req(self, method, path, token=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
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

    def login(self, username, password="secret1"):
        status, data = self.req("POST", "/api/login", body={
            "username": username, "password": password})
        self.assertEqual(status, 200, data)
        return data["token"]


class DeniedVariantHttpTest(_HttpBase):
    def test_variant_paths_denied_and_audited(self) -> None:
        pt = self.login("pt207")
        nv = self.login("nv207")
        adm = self.login("admin", "admin123")
        cases = [
            ("PATCH", "/api/users", nv, 405),
            ("GET", "/api/invoices/", pt, 401),
            ("GET", "/api/%75sers", nv, 401),
            ("GET", "/api//backup", nv, 401),
            ("GET", "/api/device-info/", pt, 401),
            ("POST", "/api/checkinsXYZ", pt, 401),
            ("PUT", "/api/settings", nv, 401),
            ("DELETE", "/api/payments/1/", nv, 401),
            ("POST", "/api/members", pt, 401),
            ("POST", "/api/plans", pt, 401),
            ("POST", "/api/shutdown", pt, 401),
        ]
        for method, path, token, expected in cases:
            with self.subTest(method=method, path=path):
                status, _ = self.req(method, path, token, {})
                self.assertEqual(status, expected)
        status, rows = self.req("GET", "/api/audit-logs?limit=1000", adm)
        self.assertEqual(status, 200)
        details = " | ".join(
            row["detail"] for row in rows
            if row["action"] in ("access_denied", "settings_change_denied"))
        for bucket in ("/api/invoices", "/api/users", "/api/backup",
                       "/api/device-info", "/api/settings",
                       "/api/payments", "/api/members", "/api/plans",
                       "/api/shutdown"):
            self.assertIn(bucket, details)


class TrainerCheckinForgeHttpTest(_HttpBase):
    def test_trainer_cannot_backdate_or_forge_face(self) -> None:
        pt = self.login("pt207")
        status, result = self.req("POST", "/api/checkins", pt, {
            "member_id": self.members[0]["id"], "source": "face",
            "occurredAt": f"{self.yesterday.isoformat()} 08:00:00",
            "deviceId": 999, "matchScore": 99})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["source"], "manual")
        self.assertIsNone(result["match_score"])
        self.assertIsNone(result["device_id"])
        self.assertFalse(
            result["checkin_at"].startswith(
                f"{self.yesterday.isoformat()} 08:00"), result)

    def test_staff_backfill_still_works(self) -> None:
        nv = self.login("nv207")
        status, result = self.req("POST", "/api/checkins", nv, {
            "member_id": self.members[1]["id"], "source": "face",
            "occurred_at": f"{self.yesterday.isoformat()} 08:00:00",
            "match_score": 88})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["source"], "face")
        self.assertTrue(
            result["checkin_at"].startswith(self.yesterday.isoformat()),
            result)


class DahahiUrlStatusTest(unittest.TestCase):
    def test_sync_url_path_secret_redacted_endpoint_kept(self) -> None:
        url = services._dahahi_url_for_status(
            "https://scanner.local/api/attendance/SECRET207")
        self.assertNotIn("SECRET207", url)
        self.assertIn("/api/attendance/", url)
        self.assertEqual(
            services._dahahi_url_for_status(
                "https://scanner.local/api/attendance"),
            "https://scanner.local/api/attendance")

    def test_public_status_bare_credentials(self) -> None:
        for text in (
                "loi token=SECRET207 khi dong bo",
                "Authorization: Bearer SECRET207",
                "api_key: SECRET207",
                r"https:\\user:pass@scanner.local\api?token=SECRET207"):
            with self.subTest(text=text):
                out = services._dahahi_public_status(text)
                self.assertNotIn("SECRET207", out)
                self.assertNotIn("pass@", out)

    def test_public_status_plain_text_kept(self) -> None:
        text = "Đồng bộ lúc 10:30 ngày 12/2026, liên hệ duc@gmail.com"
        self.assertEqual(services._dahahi_public_status(text), text)


class SettingsAuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit207.db")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _detail(self, action: str) -> str:
        return self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = ?"
            " ORDER BY id DESC LIMIT 1", (action,)).fetchone()[0]

    def test_dahahi_settings_audit_flags(self) -> None:
        services.update_dahahi_settings(self.conn, {
            "domain": "https://scanner.local",
            "api_url": "https://scanner.local/api/attendance",
            "app_key": "KEY207A", "device_code": "DEV207",
            "enabled": True, "poll_minutes": 10}, user_id=1)
        services.update_dahahi_settings(self.conn, {
            "app_key": "KEY207B",
            "api_url": "https://other.local/api/attendance",
            "enabled": False, "poll_minutes": 30}, user_id=1)
        detail = self._detail("update_dahahi_settings")
        for flag in ("App key", "other.local", "tắt đồng bộ", "30 phút"):
            self.assertIn(flag, detail)
        self.assertNotIn("KEY207B", detail)

    def test_vietqr_account_name_change_flagged(self) -> None:
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "NGUYEN VAN A"}, user_id=1)
        services.update_vietqr_settings(self.conn, {
            "account_name": "TRAN VAN B"}, user_id=1)
        detail = self._detail("update_vietqr_settings")
        self.assertIn("đổi tên tài khoản", detail)
        self.assertNotIn("TRAN VAN B", detail)

    def test_login_locked_not_swallowed_by_failed_cap(self) -> None:
        for index in range(25):
            services._audit_login_failure(
                self.conn, "login_failed", f"fake207-{index}")
        services._audit_login_failure(
            self.conn, "login_locked", "real207 locked")
        failed = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'login_failed'").fetchone()[0]
        locked = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'login_locked'").fetchone()[0]
        self.assertEqual(failed, 20)
        self.assertEqual(locked, 1)


if __name__ == "__main__":
    unittest.main()
