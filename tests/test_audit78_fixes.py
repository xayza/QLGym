"""Vòng rà soát 78 — đồng thời/race sâu lần ba.

Commit giữa chừng nhả khóa ghi SQLite xuyên tiến trình: gia hạn hai bản
app cùng lọt qua kiểm tra khi một bên đóng lượt stale; sửa hội viên/gắn
mã mặt/đổi gói/hủy gói/quét mặt/đồng bộ DAHAHI/SePay để lại trạng thái
nửa vời khi đoạn sau lỗi. Thêm: TOKENS duyệt dict đua pop, đăng nhập
cấp phiên sau đóng cửa + đếm sai chỉ trong một tiến trình, sao lưu cũ
đè sao lưu mới, optimize ghi đè avatar mới, đóng cửa lần hai sau khi
bản app khác đã mở lại.
"""
from __future__ import annotations

import base64
import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import auto_backup_db, connect, init_db, optimize_database
import app.db as db_module


def _mp_renew(db_path, sub_id, paused, release, queue, slow):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from app import services as sv
    from app.db import connect as cn

    conn = cn(db_path)
    try:
        if slow:
            original = sv.create_subscription

            def paused_create(*args, **kwargs):
                paused.set()
                release.wait(timeout=15)
                return original(*args, **kwargs)

            sv.create_subscription = paused_create
        result = sv.renew_subscription(conn, sub_id, {})
        queue.put(("ok", result["id"]))
    except Exception as exc:  # noqa: BLE001
        queue.put(("err", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit78.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        services.closing_event().clear()

    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        services.closing_event().clear()
        server_module.TOKENS.clear()
        self.conn.close()
        self.tmp.cleanup()

    def member_sub(self, *, price=300000, months=1, sessions=None,
                   start_yesterday=False):
        self.seq += 1
        payload = {"price_vnd": price, "duration_months": months + self.seq}
        if sessions:
            payload["session_limit"] = sessions
        plan = services.create_plan(self.conn, payload)
        member = services.create_member(self.conn, {
            "full_name": f"Race78 {self.seq}",
            "phone": f"09000078{self.seq:02d}",
        })
        sub_payload = {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        }
        if start_yesterday:
            sub_payload["start_date"] = (
                services.today() - timedelta(days=1)).isoformat()
        sub = services.create_subscription(self.conn, sub_payload)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, plan, sub, invoice


class CrossProcessMidCommitTest(_Base):
    def test_two_processes_renew_after_stale_close_create_one(self):
        member, _plan, sub, _invoice = self.member_sub()
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE checkins SET checkin_at = ? WHERE id = ?",
            (services._to_utc_text(yesterday + " 10:00:00"), checkin["id"]))
        self.conn.commit()
        self.conn.close()

        paused, release = mp.Event(), mp.Event()
        queue = mp.Queue()
        first = mp.Process(
            target=_mp_renew,
            args=(str(self.db_path), sub["id"], paused, release, queue, True))
        second = mp.Process(
            target=_mp_renew,
            args=(str(self.db_path), sub["id"], paused, release, queue, False))
        first.start()
        self.assertTrue(paused.wait(timeout=15), "tiến trình đầu không tới điểm dừng")
        second.start()
        # Cho tiến trình hai đủ thời gian chạy hết nếu khóa bị nhả giữa chừng.
        time.sleep(1.5)
        release.set()
        first.join(timeout=20)
        second.join(timeout=20)
        results = [queue.get(timeout=5) for _ in range(2)]
        self.conn = connect(self.db_path)
        renewals = self.conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE renewed_from_id = ?"
            " AND status = 'active'", (sub["id"],)).fetchone()[0]
        self.assertEqual(renewals, 1, results)
        self.assertEqual(sum(1 for status, _ in results if status == "ok"), 1, results)


class AtomicOperationTest(_Base):
    def test_update_member_face_failure_rolls_back_profile(self):
        member, _plan, _sub, _invoice = self.member_sub()
        with patch.object(
                services, "upsert_face_enrollment",
                side_effect=services.GymError("mã mặt trùng")):
            with self.assertRaises(services.GymError):
                services.update_member(self.conn, member["id"], {
                    "full_name": "Tên Mới Không Được Lưu",
                    "face_external_id": "FACE78X",
                })
        fresh = services.get_member(self.conn, member["id"])
        self.assertEqual(fresh["full_name"], member["full_name"])

    def test_set_face_code_attach_failure_rolls_back_enrollment(self):
        member, _plan, _sub, _invoice = self.member_sub()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE78OLD"})
        with patch.object(
                services, "_attach_unknown_face_events",
                side_effect=RuntimeError("đĩa hỏng")):
            with self.assertRaises(RuntimeError):
                services.set_member_face_code(
                    self.conn, member["id"], {"external_member_id": "FACE78NEW"})
        self.assertEqual(
            services.get_face_external_id(self.conn, member["id"]), "FACE78OLD")

    def test_change_subscription_adjust_failure_rolls_back(self):
        member, _plan, sub, _invoice = self.member_sub()
        bigger = services.create_plan(
            self.conn, {"price_vnd": 600000, "duration_months": 37})
        before = self.conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE member_id = ?",
            (member["id"],)).fetchone()[0]
        with patch.object(
                services, "_adjust_queued_after_change",
                side_effect=RuntimeError("đĩa hỏng")):
            with self.assertRaises(RuntimeError):
                services.change_subscription(
                    self.conn, sub["id"], {"plan_id": bigger["id"]})
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"], "active")
        after = self.conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE member_id = ?",
            (member["id"],)).fetchone()[0]
        self.assertEqual(after, before)

    def test_face_scan_event_failure_rolls_back_checkin(self):
        member, _plan, sub, _invoice = self.member_sub(
            sessions=10, start_yesterday=True)
        occurred = (datetime.now() - timedelta(minutes=10)).strftime(
            "%Y-%m-%d %H:%M:%S")
        with patch.object(
                services, "record_face_event",
                side_effect=RuntimeError("đĩa hỏng")):
            with self.assertRaises(RuntimeError):
                services.face_scan(self.conn, {
                    "external_member_id": member["code"],
                    "external_event_id": "EV78FACE",
                    "occurred_at": occurred,
                })
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ?"
            " AND checkout_at IS NULL", (member["id"],)).fetchone()[0]
        self.assertEqual(open_rows, 0)
        used = self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()[0]
        self.assertEqual(used, 0)

    def test_dahahi_import_event_failure_rolls_back_checkin(self):
        member, _plan, sub, _invoice = self.member_sub(
            sessions=10, start_yesterday=True)
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE78IMP"})
        occurred = (datetime.now() - timedelta(minutes=10)).strftime(
            "%Y-%m-%d %H:%M:%S")
        with patch.object(
                services, "record_face_event",
                side_effect=RuntimeError("đĩa hỏng")):
            with self.assertRaises(RuntimeError):
                services.import_dahahi_records(self.conn, [{
                    "external_member_id": "FACE78IMP",
                    "occurred_at": occurred,
                    "event_id": "EV78IMP",
                }], "DEV78")
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ?"
            " AND checkout_at IS NULL", (member["id"],)).fetchone()[0]
        self.assertEqual(open_rows, 0)
        used = self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()[0]
        self.assertEqual(used, 0)

    def test_cancel_audit_failure_rolls_back_checkout_and_refund(self):
        member, _plan, sub, invoice = self.member_sub()
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000})
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        original_audit = services.audit

        def failing_audit(conn, user_id, action, detail=""):
            if action == "cancel_subscription":
                raise RuntimeError("đĩa hỏng")
            return original_audit(conn, user_id, action, detail)

        with patch.object(services, "audit", side_effect=failing_audit):
            with self.assertRaises(RuntimeError):
                services.cancel_subscription(self.conn, sub["id"], {})
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (checkin["id"],)).fetchone()
        self.assertIsNone(row[0])
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"], "active")
        refunds = self.conn.execute(
            "SELECT COUNT(*) FROM refunds WHERE invoice_id = ?",
            (invoice["id"],)).fetchone()[0]
        self.assertEqual(refunds, 0)

    def test_sepay_excess_audit_failure_rolls_back_payment(self):
        _member, _plan, _sub, invoice = self.member_sub()
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "sepay_token": "tok78"})
        payload = {
            "id": "TX78EXCESS", "content": invoice["code"],
            "transferAmount": 350000, "transferType": "in",
        }
        with patch.object(
                services, "_audit_sepay_excess",
                side_effect=RuntimeError("đĩa hỏng")):
            with self.assertRaises(RuntimeError):
                services.apply_sepay_webhook(self.conn, payload, "tok78")
        payments = self.conn.execute(
            "SELECT COUNT(*) FROM payments WHERE invoice_id = ?",
            (invoice["id"],)).fetchone()[0]
        self.assertEqual(payments, 0)
        # Gửi lại sau khi hết lỗi: ghi tiền + nhật ký phần thừa đúng một lần.
        result = services.apply_sepay_webhook(self.conn, payload, "tok78")
        self.assertTrue(result["ok"], result)
        payments = self.conn.execute(
            "SELECT amount_vnd FROM payments WHERE invoice_id = ?",
            (invoice["id"],)).fetchall()
        self.assertEqual([row[0] for row in payments], [300000])
        excess = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(excess, 1)


class TokenAndLoginRaceTest(_Base):
    def test_prune_tokens_concurrent_pop_does_not_crash(self):
        now = time.time()
        for index in range(2000):
            server_module.TOKENS[f"old78-{index}"] = {
                "user_id": 1, "session_version": 0,
                "created_at": now - 25 * 3600}
        original = server_module._token_created_at

        def slow_created(entry):
            time.sleep(0.0001)
            return original(entry)

        errors = []

        def prune():
            try:
                server_module._prune_expired_tokens()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with patch.object(server_module, "_token_created_at", slow_created):
            thread = threading.Thread(target=prune)
            thread.start()
            time.sleep(0.02)
            server_module._pop_token("old78-1999")
            thread.join(timeout=10)
        self.assertEqual(errors, [])

    def test_shop_closing_during_password_check_blocks_login(self):
        original_verify = services.verify_password

        def closing_verify(password, stored):
            other = connect(self.db_path)
            try:
                services.set_setting(other, "shop_closed", "1")
                other.commit()
            finally:
                other.close()
            return original_verify(password, stored)

        with patch.object(services, "verify_password", closing_verify):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "admin", "admin123")
        successes = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'login_success'"
        ).fetchone()[0]
        self.assertEqual(successes, 0)

    def test_login_failures_shared_across_processes(self):
        for _ in range(5):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "admin", "sai-mat-khau")
        # Bản app thứ hai có bộ nhớ đếm riêng: xóa bộ nhớ mô phỏng tiến
        # trình kia, khóa tạm vẫn phải còn hiệu lực qua DB dùng chung.
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "admin", "admin123")
        self.assertIn("quá nhiều lần", str(ctx.exception))


class BackupOptimizeCloseRaceTest(_Base):
    def test_older_backup_does_not_overwrite_newer(self):
        dest = auto_backup_db(self.db_path, force=True)
        self.assertIsNotNone(dest)
        paused, release = threading.Event(), threading.Event()
        original_replace = os.replace
        calls = {"count": 0}
        calls_lock = threading.Lock()

        def pausing_replace(src, dst):
            with calls_lock:
                calls["count"] += 1
                first = calls["count"] == 1
            if first:
                paused.set()
                release.wait(timeout=15)
            return original_replace(src, dst)

        results = {}
        with patch.object(db_module.os, "replace", pausing_replace):
            older = threading.Thread(
                target=lambda: results.__setitem__(
                    "older", auto_backup_db(self.db_path, force=True)))
            older.start()
            self.assertTrue(paused.wait(timeout=10))
            self.conn.execute(
                "INSERT INTO audit_logs(user_id, action, detail)"
                " VALUES (NULL, 'marker78', 'bản mới')")
            self.conn.commit()
            newer = threading.Thread(
                target=lambda: results.__setitem__(
                    "newer", auto_backup_db(self.db_path, force=True)))
            newer.start()
            newer.join(timeout=1.0)
            release.set()
            older.join(timeout=15)
            newer.join(timeout=15)
        check = sqlite3.connect(dest)
        try:
            marker = check.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action = 'marker78'"
            ).fetchone()[0]
        finally:
            check.close()
        self.assertEqual(marker, 1, results)

    def test_optimize_does_not_overwrite_newer_avatar(self):
        member, _plan, _sub, _invoice = self.member_sub()
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 100
        uri = "data:image/png;base64," + base64.b64encode(png).decode()
        self.conn.execute(
            "UPDATE members SET avatar_path = ? WHERE id = ?",
            (uri, member["id"]))
        self.conn.commit()
        paused, release = threading.Event(), threading.Event()
        original_persist = db_module.persist_face_image

        def pausing_persist(value, db_dir):
            if isinstance(value, str) and value.startswith("data:image/"):
                paused.set()
                release.wait(timeout=15)
            return original_persist(value, db_dir)

        errors = []

        def run_optimize():
            conn = connect(self.db_path)
            try:
                optimize_database(conn)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                conn.close()

        with patch.object(db_module, "persist_face_image", pausing_persist):
            thread = threading.Thread(target=run_optimize)
            thread.start()
            self.assertTrue(paused.wait(timeout=10))
            other = connect(self.db_path)
            other.execute("PRAGMA busy_timeout = 100")
            writer_ok = False
            try:
                other.execute(
                    "UPDATE members SET avatar_path = '/faces/new78.jpg'"
                    " WHERE id = ?", (member["id"],))
                other.commit()
                writer_ok = True
            except sqlite3.OperationalError:
                other.rollback()
            finally:
                other.close()
            release.set()
            thread.join(timeout=15)
        self.assertEqual(errors, [])
        avatar = self.conn.execute(
            "SELECT avatar_path FROM members WHERE id = ?",
            (member["id"],)).fetchone()[0]
        if writer_ok:
            self.assertEqual(avatar, "/faces/new78.jpg")
        else:
            self.assertTrue(avatar.startswith("/faces/"), avatar)

    def test_shutdown_soon_does_not_reclose_after_reopen(self):
        member, _plan, _sub, _invoice = self.member_sub()
        services.check_in(self.conn, {"member_id": member["id"]})
        services.close_all_open_checkins(self.conn)
        # Bản app khác khởi động lại (mở cửa) trong 1 giây chờ tắt: lượt
        # vào mới của ca mới không bị lượt đóng vét của bản cũ đóng lại.
        services.clear_shop_closed(self.conn)
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.close_all_open_checkins(self.conn, respect_reopen=True)
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (checkin["id"],)).fetchone()
        self.assertIsNone(row[0])
        self.assertFalse(services._shop_closed(self.conn))


if __name__ == "__main__":
    unittest.main()
