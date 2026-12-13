"""Vòng rà soát 138 — đồng thời/khóa ghi sâu lần tám.

EN1 get_invoice/database_health đọc nhiều query không snapshot: bản app
kia commit chen giữa làm hóa đơn/sổ thu và các số đếm thuộc hai thời
điểm khác nhau.
EN2 đăng nhập đúng ở bản app kia xóa sổ sai trong DB, nhưng bộ nhớ lần
sai cũ của bản này vẫn hồi sinh đủ 5 lần và khóa oan.
EN3 optimize xét quyền/đóng cửa trước khi chờ BEGIN IMMEDIATE: bản app
kia đóng cửa trong lúc chờ khóa, đoạn dọn đầu vẫn chạy sau đóng cửa.
EN4 nhật ký trái quyền giữ dấu chống spam trong lúc ghi: lượt trái
quyền song song bị nuốt, lượt đầu ghi lỗi là mất dấu vết hẳn.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import connect, database_health, init_db, optimize_database


class _HookConn:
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
        self.db_path = Path(self.tmp.name) / "audit138.db"
        self.conn = init_db(self.db_path)
        self._env_patch = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        self._env_patch.start()
        services.closing_event().clear()
        server_module.TOKENS.clear()
        server_module._DENIED_AUDIT_AT.clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        server_module.TOKENS.clear()
        server_module._DENIED_AUDIT_AT.clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self._env_patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def other_conn(self):
        other = connect(self.db_path)
        other.execute("PRAGMA busy_timeout = 5000")
        return other


class ReadSnapshotTest(_Base):
    def test_get_invoice_one_snapshot(self):
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(self.conn, {
            "full_name": "Hội Viên 138", "phone": "0900000138"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]

        def pay_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "INSERT INTO payments(invoice_id, amount_vnd, method)"
                    " VALUES (?, 300000, 'cash')", (invoice["id"],))
                other.execute(
                    "UPDATE invoices SET paid_vnd = 300000, status = 'paid'"
                    " WHERE id = ?", (invoice["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "SELECT invoice_id, amount_vnd, paid_at FROM payments" in sql,
            pay_elsewhere)
        result = services.get_invoice(hook, invoice["id"])
        self.assertTrue(hook.fired)
        self.assertEqual(result["paid_vnd"], 0)
        self.assertEqual(result["status"], "unpaid")
        self.assertEqual(services.invoice_debt(result), 300000)

    def test_database_health_one_snapshot(self):
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(self.conn, {
            "full_name": "Hội Viên 138", "phone": "0900000138"})

        def subscribe_elsewhere():
            other = self.other_conn()
            try:
                today = date.today()
                other.execute(
                    "INSERT INTO subscriptions(member_id, plan_id,"
                    " start_date, end_date, status) VALUES (?, ?, ?, ?, 'active')",
                    (member["id"], plan["id"], today.isoformat(),
                     (today + timedelta(days=30)).isoformat()))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: sql.strip() == "SELECT COUNT(*) FROM subscriptions",
            subscribe_elsewhere)
        health = database_health(hook)
        self.assertTrue(hook.fired)
        self.assertEqual(health["counts"]["members"], 1)
        self.assertEqual(health["counts"]["subscriptions"], 0)


class LoginFailureSharedTest(_Base):
    def test_success_elsewhere_clears_stale_memory_failures(self):
        for _ in range(4):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "admin", "sai-mat-khau")
        stale_memory = list(services._login_failures["admin"])
        # Bản app kia đăng nhập đúng: sổ DB được xóa. Bộ nhớ của bản này
        # vẫn giữ 4 mốc cũ (mô phỏng bằng cách khôi phục sau lượt đúng).
        services.authenticate(self.conn, "admin", "admin123")
        services._login_failures["admin"] = stale_memory
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "sai-mat-khau")
        # Chỉ 1 lần sai sau lượt đúng: đăng nhập đúng không bị khóa oan.
        user = services.authenticate(self.conn, "admin", "admin123")
        self.assertEqual(user["username"], "admin")


class OptimizeRecheckTest(_Base):
    def test_optimize_rechecks_after_begin_immediate(self):
        old = (datetime.now(timezone.utc) - timedelta(days=8)).strftime(
            "%Y-%m-%d %H:%M:%S")
        cur = self.conn.execute(
            "INSERT INTO face_events(external_member_id, member_id, result,"
            " occurred_at, raw_payload) VALUES ('FACE138', NULL, 'rejected',"
            " ?, '{}')", (old,))
        event_id = cur.lastrowid
        self.conn.commit()

        def close_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "INSERT INTO app_settings(key, value) VALUES ('shop_closed', '1')"
                    " ON CONFLICT(key) DO UPDATE SET value = '1'")
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: sql.strip() == "BEGIN IMMEDIATE",
            close_elsewhere)
        with self.assertRaises(PermissionError):
            optimize_database(
                hook,
                still_authorized=lambda: not services._shop_closed(self.conn))
        self.assertTrue(hook.fired)
        row = self.conn.execute(
            "SELECT id FROM face_events WHERE id = ?", (event_id,)).fetchone()
        self.assertIsNotNone(row)


class DeniedAuditConcurrentTest(_Base):
    def test_concurrent_denied_audit_not_lost_on_first_failure(self):
        admin_id = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        user = {"id": admin_id, "username": "admin", "role": "staff"}
        real_audit = services.audit
        first_entered = threading.Event()
        release_first = threading.Event()
        calls = []
        calls_lock = threading.Lock()

        def flaky_audit(conn, user_id, action, detail):
            with calls_lock:
                calls.append(action)
                is_first = len(calls) == 1
            if is_first:
                first_entered.set()
                release_first.wait(5)
                raise RuntimeError("DB bận")
            return real_audit(conn, user_id, action, detail)

        errors = []

        def denied():
            try:
                server_module._audit_access_denied(user, "/api/users")
            except Exception as exc:  # pragma: no cover - ghi lại để assert
                errors.append(exc)

        with mock.patch.object(services, "audit", flaky_audit):
            first = threading.Thread(target=denied)
            first.start()
            self.assertTrue(first_entered.wait(5))
            second = threading.Thread(target=denied)
            second.start()
            time.sleep(0.3)
            release_first.set()
            first.join(5)
            second.join(5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'access_denied'"
        ).fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
