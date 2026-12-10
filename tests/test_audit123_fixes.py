"""Vòng rà soát 123 — đồng thời/khóa ghi sâu lần bảy.

DY1 list_invoices/list_payments/list_sales/list_class_sessions/
get_notifications/get_subscription/get_pt_session đọc nhiều query không
snapshot: bản app kia commit chen giữa làm số liệu hai query thuộc hai
thời điểm khác nhau.
DY2 đóng cửa lỗi giữa chừng (check-out hàng loạt/nhật ký ném lỗi) để
cờ _CLOSING bật vĩnh viễn: server còn chạy nhưng mọi ghi/đăng nhập bị
chặn tới khi khởi động lại tay.
DY3 hàm ghi commit nội bộ rồi mới đọc kết quả trả về: khóa SQLite đã
nhả, bản app kia sửa/xóa bản ghi chen vào làm thao tác thành công lại
báo lỗi hoặc trả dữ liệu của lần sửa sau.
DY4 nhật ký trái quyền giữ dấu chống spam trước khi ghi: ghi nhật ký
lỗi (DB bận) thì dấu vết mất và 60 giây sau vẫn bị nuốt.
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import connect, init_db


class _HookConn:
    """Proxy connection: chạy action ngay trước câu SQL khớp predicate,
    hoặc ngay sau commit đầu tiên (điểm bản app kia chen vào)."""

    def __init__(self, conn, predicate=None, action=None, on_commit=None):
        self._conn = conn
        self._predicate = predicate
        self._action = action
        self._on_commit = on_commit
        self.fired = False
        self.commit_fired = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def execute(self, sql, parameters=()):
        if (not self.fired and self._predicate is not None
                and self._predicate(str(sql))):
            self.fired = True
            self._action()
        return self._conn.execute(sql, parameters)

    def commit(self):
        self._conn.commit()
        if self._on_commit is not None and not self.commit_fired:
            self.commit_fired = True
            self._on_commit()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit123.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()
        server_module.TOKENS.clear()
        server_module._DENIED_AUDIT_AT.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        server_module.TOKENS.clear()
        server_module._DENIED_AUDIT_AT.clear()
        self.conn.close()
        self.tmp.cleanup()

    def other_conn(self):
        other = connect(self.db_path)
        other.execute("PRAGMA busy_timeout = 5000")
        return other

    def _member_with_invoice(self):
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(self.conn, {
            "full_name": "Hội Viên 123", "phone": "0900000123"})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return plan, member, sub, invoice


class ReadSnapshotTest(_Base):
    def test_list_invoices_one_snapshot(self):
        _plan, member, _sub, invoice = self._member_with_invoice()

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
            lambda sql: "SELECT invoice_id, paid_at FROM payments" in sql,
            pay_elsewhere)
        rows = services.list_invoices(hook, member["id"])
        self.assertTrue(hook.fired)
        mine = [r for r in rows if r["id"] == invoice["id"]][0]
        # Map hội viên đọc trước lúc khoản thu commit: trạng thái/công
        # nợ phải cùng snapshot cũ, không nhảy sang đã trả giữa chừng.
        self.assertEqual(mine["status"], "unpaid")
        self.assertEqual(mine["debt_vnd"], 300000)
        self.assertIsNone(mine["last_paid_at"])

    def test_list_payments_one_snapshot(self):
        _plan, member, _sub, invoice = self._member_with_invoice()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"}, received_by=1)

        def change_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE payments SET amount_vnd = 111"
                    " WHERE invoice_id = ?", (invoice["id"],))
                other.execute(
                    "UPDATE members SET full_name = 'Tên Mới 123'"
                    " WHERE id = ?", (member["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: sql.strip() == "SELECT * FROM payments",
            change_elsewhere)
        rows = services.list_payments(hook)
        self.assertTrue(hook.fired)
        self.assertEqual(len(rows), 1)
        # Map hóa đơn/hội viên đọc trước: số tiền phiếu thu cũng phải
        # thuộc snapshot đó, không trộn tiền mới với tên cũ.
        self.assertEqual(rows[0]["amount_vnd"], 100000)
        self.assertEqual(rows[0]["member_name"], "Hội Viên 123")

    def test_list_sales_one_snapshot(self):
        _plan, member, _sub, _invoice = self._member_with_invoice()
        product = services.create_product(self.conn, {
            "name": "Nước 123", "price_vnd": 10000, "stock": 5})
        services.create_sale(self.conn, {
            "product_id": product["id"], "member_id": member["id"],
            "quantity": 1, "method": "cash"}, user_id=1)

        def rename_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE products SET name = 'Nước Mới 123'"
                    " WHERE id = ?", (product["id"],))
                other.execute(
                    "UPDATE members SET full_name = 'Tên Mới 123'"
                    " WHERE id = ?", (member["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "FROM products WHERE id IN" in sql,
            rename_elsewhere)
        rows = services.list_sales(hook)
        self.assertTrue(hook.fired)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["product_current_name"], "Nước 123")
        self.assertEqual(rows[0]["member_name"], "Hội Viên 123")

    def test_list_class_sessions_one_snapshot(self):
        cur = self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES ('PT Cũ 123')")
        trainer_id = int(cur.lastrowid)
        cur = self.conn.execute(
            "INSERT INTO class_sessions(title, trainer_id, starts_at,"
            " capacity) VALUES ('Lớp 123', ?, ?, 10)",
            (trainer_id, f"{date.today().isoformat()} 18:00:00"))
        session_id = int(cur.lastrowid)
        member = services.create_member(self.conn, {
            "full_name": "Học Viên 123", "phone": "0900001123"})
        self.conn.commit()

        def book_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE trainers SET full_name = 'PT Mới 123'"
                    " WHERE id = ?", (trainer_id,))
                other.execute(
                    "INSERT INTO class_bookings(session_id, member_id,"
                    " status) VALUES (?, ?, 'booked')",
                    (session_id, member["id"]))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "SELECT full_name FROM trainers" in sql,
            book_elsewhere)
        rows = services.list_class_sessions(hook)
        self.assertTrue(hook.fired)
        mine = [r for r in rows if r["id"] == session_id][0]
        self.assertEqual(mine["trainer_name"], "PT Cũ 123")
        self.assertEqual(mine["booked_count"], 0)

    def test_get_notifications_one_snapshot(self):
        _plan, _member, _sub, _invoice = self._member_with_invoice()

        def unknown_face_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "INSERT INTO face_events(external_member_id, result)"
                    " VALUES ('FACE123X', 'rejected')")
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "FROM face_events" in sql
            and "external_member_id" in sql,
            unknown_face_elsewhere)
        items = services.get_notifications(hook, "admin")
        self.assertTrue(hook.fired)
        kinds = [item["kind"] for item in items]
        # Chuông công nợ lấy từ snapshot đầu: mặt lạ commit sau đó
        # không được chen vào cùng một lần chuông.
        self.assertIn("debt", kinds)
        self.assertNotIn("face", kinds)

    def test_get_subscription_one_snapshot(self):
        _plan, _member, sub, _invoice = self._member_with_invoice()
        services.freeze_subscription(
            self.conn, sub["id"], {"days": 5}, user_id=1)
        # Cửa sổ bảo lưu chỉ còn trong lịch sử (cột trên gói bị mất):
        # get_subscription phải đọc lịch sử cùng snapshot với gói.
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = NULL,"
            " frozen_until = NULL WHERE id = ?", (sub["id"],))
        self.conn.commit()

        def resume_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE subscription_freezes"
                    " SET frozen_until = date('now', '-1 day')"
                    " WHERE subscription_id = ?", (sub["id"],))
                other.execute(
                    "UPDATE subscriptions"
                    " SET frozen_until = date('now', '-1 day')"
                    " WHERE id = ?", (sub["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "FROM subscription_freezes" in sql,
            resume_elsewhere)
        item = services.get_subscription(hook, sub["id"])
        self.assertTrue(hook.fired)
        # Gói đọc trước lúc mở bảo lưu commit: cửa sổ bảo lưu hiện tại
        # phải cùng snapshot, không biến mất giữa hai query.
        self.assertGreaterEqual(
            item["frozen_until"], date.today().isoformat())

    def test_get_pt_session_one_snapshot(self):
        cur = self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES ('PT Cũ 123')")
        trainer_id = int(cur.lastrowid)
        member = services.create_member(self.conn, {
            "full_name": "Học Viên PT 123", "phone": "0900002123"})
        cur = self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at,"
            " status, price_vnd) VALUES (?, ?, ?, 'scheduled', 200000)",
            (trainer_id, member["id"],
             f"{date.today().isoformat()} 10:00:00"))
        session_id = int(cur.lastrowid)
        self.conn.commit()

        def rename_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE trainers SET full_name = 'PT Mới 123'"
                    " WHERE id = ?", (trainer_id,))
                other.execute(
                    "UPDATE members SET full_name = 'Tên Mới 123'"
                    " WHERE id = ?", (member["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(
            self.conn,
            lambda sql: "SELECT full_name FROM trainers" in sql,
            rename_elsewhere)
        item = services.get_pt_session(hook, session_id)
        self.assertTrue(hook.fired)
        self.assertEqual(item["trainer_name"], "PT Cũ 123")
        self.assertEqual(item["member_name"], "Học Viên PT 123")


class CommitThenReadTest(_Base):
    def test_create_plan_returns_own_write(self):
        def rename_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE plans SET name = 'Tên Khác 123'"
                    " WHERE name = 'Gói 123'")
                other.commit()
            finally:
                other.close()

        hook = _HookConn(self.conn, on_commit=rename_elsewhere)
        plan = services.create_plan(hook, {
            "name": "Gói 123", "price_vnd": 300000, "duration_months": 1})
        self.assertTrue(hook.commit_fired)
        self.assertEqual(plan["name"], "Gói 123")

    def test_record_payment_returns_own_write(self):
        _plan, _member, _sub, invoice = self._member_with_invoice()

        def delete_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "DELETE FROM payments WHERE invoice_id = ?",
                    (invoice["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(self.conn, on_commit=delete_elsewhere)
        payment = services.record_payment(hook, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"}, received_by=1)
        self.assertTrue(hook.commit_fired)
        self.assertEqual(payment["amount_vnd"], 100000)

    def test_freeze_returns_own_write(self):
        _plan, _member, sub, _invoice = self._member_with_invoice()

        def cancel_elsewhere():
            other = self.other_conn()
            try:
                other.execute(
                    "UPDATE subscriptions SET status = 'cancelled'"
                    " WHERE id = ?", (sub["id"],))
                other.commit()
            finally:
                other.close()

        hook = _HookConn(self.conn, on_commit=cancel_elsewhere)
        item = services.freeze_subscription(
            hook, sub["id"], {"days": 5}, user_id=1)
        self.assertTrue(hook.commit_fired)
        self.assertEqual(item["status"], "active")
        self.assertGreaterEqual(
            item["frozen_until"], date.today().isoformat())


class DeniedAuditTest(_Base):
    def test_failed_denied_audit_is_retried(self):
        user = {"id": 1, "username": "admin", "role": "staff"}
        with mock.patch.object(
                services, "audit",
                side_effect=RuntimeError("db busy")):
            server_module._audit_access_denied(user, "/api/users", conn=self.conn)
        # Ghi nhật ký lỗi thì không giữ dấu chống spam: lần trái quyền
        # kế tiếp phải ghi được dấu vết thật.
        server_module._audit_access_denied(user, "/api/users", conn=self.conn)
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'access_denied'").fetchone()[0]
        self.assertEqual(count, 1)
        # Ghi thành công rồi mới chống spam như cũ.
        server_module._audit_access_denied(user, "/api/users", conn=self.conn)
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'access_denied'").fetchone()[0]
        self.assertEqual(count, 1)


class ShutdownFailureTest(_Base):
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

    def test_failed_shutdown_does_not_brick_app(self):
        status, data = self.request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, data)
        token = data["token"]
        with mock.patch.object(
                services, "close_all_open_checkins",
                side_effect=services.GymError("DB đang bận")):
            status, _data = self.request("/api/shutdown", {}, token=token)
        self.assertEqual(status, 400)
        # Đóng cửa thất bại: server còn chạy thì cờ đóng cửa phải mở
        # lại, không khóa cứng mọi thao tác tới khi khởi động lại tay.
        self.assertFalse(services.closing_event().is_set())
        status, data = self.request(
            "/api/plans",
            {"name": "Gói Sau Lỗi 123", "price_vnd": 300000,
             "duration_months": 1},
            token=token)
        self.assertIn(status, (200, 201), data)


if __name__ == "__main__":
    unittest.main()
