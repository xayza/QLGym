"""Vòng rà soát 108 — thao tác đồng thời sâu lần sáu.

DJ1 rebuild bảng đời cũ đọc hết dòng vào Python rồi DROP bảng cũ mà
không giữ khóa ghi SQLite: bản app kia ghi vào bảng cũ giữa chừng thì
dòng mới bị DROP mất trắng.
DJ2 xuất CSV/tải sao lưu (GET) ghi nhật ký + gửi dữ liệu ra ngoài mà
không qua khóa ghi và không xét cờ đóng cửa: đóng cửa ở bản app kia
xong vẫn xuất được, hoặc chen vào giữa lúc đóng cửa đang sao lưu.
DJ3 list_trainers/list_audit_logs/get_setting đọc nhiều query không
snapshot: số liệu hai query thuộc hai thời điểm khác nhau.
"""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_module
from app import server as server_module
from app import services
from app.db import connect, init_db


class _HookConn:
    """Proxy connection: chạy action ngay trước câu SQL khớp predicate
    (đúng điểm bản app kia commit chen vào giữa hai query)."""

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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit108.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()
        server_module.TOKENS.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        server_module.TOKENS.clear()
        self.conn.close()
        self.tmp.cleanup()

    def other_conn(self, busy_ms=5000):
        other = connect(self.db_path)
        other.execute(f"PRAGMA busy_timeout = {int(busy_ms)}")
        return other


class MigrationRaceTest(_Base):
    def test_rebuild_does_not_lose_concurrent_insert(self):
        member = services.create_member(self.conn, {
            "full_name": "Hoi Vien Cu", "phone": "0900000108",
            "email": "cu108@example.com"})
        # Chỉ mục UNIQUE lạ trên email: bảng members bị rebuild khi mở DB,
        # rebuild đọc hết dòng vào Python rồi DROP bảng cũ.
        self.conn.execute(
            "CREATE UNIQUE INDEX idx_members_email_108 ON members(email)")
        self.conn.commit()
        outcome = {}

        def concurrent_insert():
            other = self.other_conn(busy_ms=0)
            try:
                other.execute(
                    "INSERT INTO members(code, full_name, phone, email)"
                    " VALUES ('HV108X', 'Hoi Vien Moi', '0900002108'," 
                    " 'moi108@example.com')")
                other.commit()
                outcome["committed"] = True
            except sqlite3.OperationalError:
                outcome["committed"] = False
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "members__qlgym_new" in sql
            and sql.startswith("DROP TABLE"),
            concurrent_insert)
        db_module.migrate(hook)
        self.conn.commit()
        self.assertTrue(hook.fired)
        # Bản app kia không được commit chen giữa rebuild: ghi vào bảng
        # cũ sau khi rebuild đã đọc dòng thì bị DROP mất trắng. Nó phải
        # chờ khóa ghi, rebuild xong mới ghi vào bảng mới.
        self.assertFalse(outcome["committed"])
        codes = [row[0] for row in self.conn.execute(
            "SELECT code FROM members ORDER BY id")]
        self.assertEqual(codes, [member["code"]])


class ReadSnapshotTest(_Base):
    def test_list_trainers_one_snapshot(self):
        cur = self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES ('PT Mot Linh Tam')")
        trainer_id = int(cur.lastrowid)
        member = services.create_member(self.conn, {
            "full_name": "Hoc Vien 108", "phone": "0900001108"})
        self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at,"
            " status, commission_vnd) VALUES (?, ?, '2026-01-01 10:00:00',"
            " 'completed', 100)",
            (trainer_id, member["id"]))
        self.conn.commit()

        def add_session():
            other = self.other_conn()
            try:
                other.execute(
                    "INSERT INTO pt_sessions(trainer_id, member_id,"
                    " scheduled_at, status, commission_vnd) VALUES"
                    " (?, ?, '2026-01-02 10:00:00', 'completed', 50)",
                    (trainer_id, member["id"]))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn, lambda sql: "FROM pt_sessions" in sql, add_session)
        rows = services.list_trainers(hook)
        self.assertTrue(hook.fired)
        mine = [r for r in rows if r["id"] == trainer_id][0]
        # Danh sách PT đọc trước khi buổi mới commit: tổng hoa hồng
        # phải cùng snapshot cũ, không nhảy số giữa hai query.
        self.assertEqual(mine["commission_total_vnd"], 100)
        self.assertEqual(mine["sessions_total"], 1)

    def test_list_audit_logs_one_snapshot(self):
        # user_id BLOB đời cũ không JOIN được: username tra ở query hai.
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "INSERT INTO audit_logs(user_id, action, detail)"
            " VALUES (CAST(x'31' AS BLOB), 'probe108', 'x')")
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")

        def rename_admin():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE users SET username = 'boss108' WHERE id = 1")
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "SELECT id, username FROM users" in sql,
            rename_admin)
        rows = services.list_audit_logs(hook)
        self.assertTrue(hook.fired)
        probe = [r for r in rows if r["action"] == "probe108"][0]
        self.assertEqual(probe["username"], "admin")

    def test_get_setting_one_snapshot(self):
        self.conn.execute(
            "INSERT INTO app_settings(key, value) VALUES ('VietQR_Bank ', 'MB')")
        self.conn.commit()

        def change_value():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE app_settings SET value = 'VCB'"
                    " WHERE key = 'VietQR_Bank '")
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "SELECT key, value FROM app_settings" in sql,
            change_value)
        value = services.get_setting(hook, "vietqr_bank")
        self.assertTrue(hook.fired)
        self.assertEqual(value, "MB")


class ExportBackupClosingTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        self.conn = connect(self.db_path)
        self.env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        self.env.start()
        self.httpd = server_module.ThreadingHTTPServer(
            ("127.0.0.1", 0), server_module.QLGymHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        super().tearDown()

    def request(self, path, body=None, token=None, method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                method, path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": f"Bearer {token}"} if token else {}),
                })
            resp = conn.getresponse()
            raw = resp.read()
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                data = {"raw": raw.decode("utf-8", "replace")}
            return resp.status, data
        finally:
            conn.close()

    def login_admin(self):
        status, data = self.request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, data)
        return data["token"]

    def audit_count(self, action):
        return self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = ?",
            (action,)).fetchone()[0]

    def test_backup_blocked_after_other_instance_closed_shop(self):
        token = self.login_admin()
        other = self.other_conn()
        try:
            services.set_setting(other, "shop_closed", "1")
            other.commit()
        finally:
            other.close()
        status, _data = self.request("/api/backup", token=token, method="GET")
        self.assertEqual(status, 400)
        self.assertEqual(self.audit_count("download_backup"), 0)

    def test_export_waits_write_lock_then_blocked_by_closing(self):
        token = self.login_admin()
        out = {}
        lock = services.write_lock()
        lock.acquire()
        thread = threading.Thread(target=lambda: out.__setitem__(
            "res", self.request(
                "/api/reports/export?kind=members",
                token=token, method="GET")))
        thread.start()
        time.sleep(0.7)
        try:
            # Xuất dữ liệu phải xếp hàng sau khóa ghi như mọi đường ghi
            # nhật ký, không chen giữa lúc đóng cửa đang giữ khóa.
            self.assertTrue(thread.is_alive())
            services.closing_event().set()
        finally:
            lock.release()
        thread.join(timeout=10)
        self.assertEqual(out["res"][0], 400)
        self.assertEqual(self.audit_count("export_data"), 0)


if __name__ == "__main__":
    unittest.main()
