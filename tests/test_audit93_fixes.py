"""Vòng rà soát 93 — đồng thời/khóa ghi sâu lần năm.

Hai tiến trình cùng DB: hạ quyền chưa commit làm route ghi xét quyền cũ
rồi chờ khóa SQLite và ghi sau khi hạ quyền đã commit; import DAHAHI
commit từng lượt nên đóng cửa/đổi cài đặt/hạ quyền chen giữa lô vẫn nhập
tiếp; xuất CSV/báo cáo xét quyền một lần lúc đầu; optimize chạy nhiều
đoạn không xét lại admin/đóng cửa; đăng xuất không qua khóa ghi nên phiên
chết giữa thao tác đang xếp hàng.
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import connect, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit93.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()
        server_module.TOKENS.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        server_module.TOKENS.clear()
        self.conn.close()
        self.tmp.cleanup()

    def member_invoice(self):
        self.seq += 1
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 12 + self.seq})
        member = services.create_member(self.conn, {
            "full_name": f"Race93 {self.seq}",
            "phone": f"09000093{self.seq:02d}",
        })
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, invoice

    def dahahi_member(self):
        member, _invoice = self.member_invoice()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = date(start_date, '-3 days')"
            " WHERE member_id = ?", (member["id"],))
        self.conn.commit()
        services.set_member_face_code(
            self.conn, member["id"],
            {"external_member_id": f"FACE93-{self.seq}"})
        return member

    def dahahi_records(self, member, count=2):
        base = datetime.now() - timedelta(hours=2)
        return [{
            "external_member_id": f"FACE93-{self.seq}",
            "event_id": f"evt93-{self.seq}-{index}",
            "occurred_at": (base + timedelta(minutes=index * 40)).strftime(
                "%Y-%m-%d %H:%M:%S"),
            "direction": "in" if index % 2 == 0 else "out",
        } for index in range(count)]


class _CommitHookConn:
    """Connection proxy: chạy action ngay sau commit thứ N, đúng điểm
    khóa ghi SQLite vừa nhả giữa hai lượt import."""

    def __init__(self, conn, action, commit_number=1):
        self._conn = conn
        self._action = action
        self._commit_number = commit_number
        self._commits = 0

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        self._conn.commit()
        self._commits += 1
        if self._commits == self._commit_number:
            self._action()


class ImportMidBatchTest(_Base):

    def test_import_stops_when_shop_closes_mid_batch(self):
        member = self.dahahi_member()
        records = self.dahahi_records(member)

        def close_shop():
            other = connect(self.db_path)
            try:
                services.set_setting(other, "shop_closed", "1")
                other.commit()
            finally:
                other.close()

        with self.assertRaises(services.GymError):
            services.import_dahahi_records(
                _CommitHookConn(self.conn, close_shop), records)
        rows = self.conn.execute(
            "SELECT result FROM face_events ORDER BY id").fetchall()
        self.assertEqual([row[0] for row in rows], ["checkin"])
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]
        self.assertEqual(open_rows, 1)

    def test_sync_stops_when_settings_change_mid_batch(self):
        member = self.dahahi_member()
        records = self.dahahi_records(member)
        services.update_dahahi_settings(self.conn, {
            "enabled": True, "domain": "dahahi.example",
            "secret_key": "secret93", "device_code": "DEV93",
        })

        def rotate_secret():
            other = connect(self.db_path)
            try:
                services.update_dahahi_settings(
                    other, {"secret_key": "rotated93"})
            finally:
                other.close()

        # Commit 1 là last_attempt_at, commit 2 là lượt nhập đầu tiên.
        with self.assertRaises(services.GymError):
            services.sync_dahahi(
                _CommitHookConn(self.conn, rotate_secret, commit_number=2),
                fetcher=lambda *_args: {"data": records})
        rows = self.conn.execute(
            "SELECT result FROM face_events ORDER BY id").fetchall()
        self.assertEqual([row[0] for row in rows], ["checkin"])


class HttpRaceTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.member, self.invoice = self.member_invoice()
        self.staff = services.create_user(self.conn, {
            "username": "staff93", "password": "secret1", "role": "staff"})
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

    def login(self, username="admin", password="admin123"):
        status, data = self.request(
            "/api/login", {"username": username, "password": password})
        self.assertEqual(status, 200, data)
        return data["token"]

    def demote_staff(self):
        other = connect(self.db_path)
        try:
            other.execute(
                "UPDATE users SET role = 'trainer',"
                " session_version = session_version + 1 WHERE id = ?",
                (self.staff["id"],))
            other.commit()
        finally:
            other.close()

    def test_payment_waits_for_uncommitted_demotion_then_rejected(self):
        token = self.login("staff93", "secret1")
        other = connect(self.db_path)
        other.execute("BEGIN IMMEDIATE")
        other.execute(
            "UPDATE users SET role = 'trainer',"
            " session_version = session_version + 1 WHERE id = ?",
            (self.staff["id"],))
        out = {}
        thread = threading.Thread(target=lambda: out.__setitem__(
            "res", self.request(
                "/api/payments",
                {"invoice_id": self.invoice["id"], "amount_vnd": 100000},
                token)))
        thread.start()
        time.sleep(0.7)  # route đã xét quyền cũ, đang chờ khóa ghi SQLite
        other.commit()
        other.close()
        thread.join(timeout=10)
        status, _data = out["res"]
        self.assertEqual(status, 401)
        paid = self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd), 0) FROM payments"
        ).fetchone()[0]
        self.assertEqual(paid, 0)

    def test_export_rechecks_role_and_closing_before_sending(self):
        token = self.login()
        original = services.list_members

        def list_then_demote_admin(conn, *args, **kwargs):
            rows = original(conn, *args, **kwargs)
            other = connect(self.db_path)
            try:
                other.execute(
                    "UPDATE users SET role = 'trainer',"
                    " session_version = session_version + 1 WHERE id = 1")
                other.commit()
            finally:
                other.close()
            return rows

        with mock.patch.object(
                services, "list_members", list_then_demote_admin):
            status, _data = self.request(
                "/api/reports/export?kind=members", token=token, method="GET")
        self.assertEqual(status, 401)
        audits = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'export_data'"
        ).fetchone()[0]
        self.assertEqual(audits, 0)

    def test_report_rechecks_role_before_sending(self):
        token = self.login("staff93", "secret1")
        original = services.report_summary

        def report_then_demote(conn, *args, **kwargs):
            result = original(conn, *args, **kwargs)
            self.demote_staff()
            return result

        with mock.patch.object(
                services, "report_summary", report_then_demote):
            status, _data = self.request(
                "/api/reports", token=token, method="GET")
        self.assertEqual(status, 401)

    def test_sync_stops_when_account_demoted_mid_batch(self):
        member = self.dahahi_member()
        records = self.dahahi_records(member)
        services.update_dahahi_settings(self.conn, {
            "enabled": True, "domain": "dahahi.example",
            "secret_key": "secret93", "device_code": "DEV93",
        })
        checks = {"count": 0}

        def still_authorized():
            checks["count"] += 1
            return checks["count"] == 1

        with self.assertRaises(PermissionError):
            services.sync_dahahi(
                self.conn, fetcher=lambda *_args: {"data": records},
                still_authorized=still_authorized)
        rows = self.conn.execute(
            "SELECT result FROM face_events ORDER BY id").fetchall()
        self.assertEqual([row[0] for row in rows], ["checkin"])

    def test_optimize_rechecks_admin_before_deleting_orphans(self):
        from app.db import optimize_database

        faces = Path(self.tmp.name) / "faces"
        faces.mkdir()
        orphan = faces / "orphan93.jpg"
        orphan.write_bytes(b"\xff\xd8\xff" + b"x" * 32)
        checks = {"count": 0}

        def still_authorized():
            checks["count"] += 1
            return checks["count"] == 1

        with self.assertRaises(PermissionError):
            optimize_database(self.conn, still_authorized=still_authorized)
        self.assertTrue(orphan.exists())

    def test_logout_waits_for_write_lock(self):
        token = self.login("staff93", "secret1")
        lock = services.write_lock()
        lock.acquire()
        out = {}
        thread = threading.Thread(target=lambda: out.__setitem__(
            "res", self.request("/api/logout", {}, token)))
        thread.start()
        time.sleep(0.5)
        try:
            self.assertTrue(thread.is_alive())
            self.assertIn(token, server_module.TOKENS)
        finally:
            lock.release()
        thread.join(timeout=10)
        self.assertEqual(out["res"][0], 200)
        self.assertNotIn(token, server_module.TOKENS)


if __name__ == "__main__":
    unittest.main()
