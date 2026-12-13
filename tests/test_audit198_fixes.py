"""Vòng rà soát 198 — đồng thời/khóa ghi sâu lần mười bốn.

B1 Webhook SePay nhánh hóa đơn hủy đọc trạng thái trước khóa ghi, không
   xét lại tươi trong khóa: hóa đơn được mở lại (hủy -> chưa trả) chen
   giữa lúc webhook chờ khóa thì tiền bị ghi unmatched "đã hủy" thay vì
   ghi thu. Nay xét lại trong khóa, còn nợ thì ghi tiền như nhánh chính.
Guard sao lưu tự động hai tiến trình: bản snapshot cũ hoàn tất sau
   không đè mất bản mới hơn cùng ngày (khóa file .backup.lock đã có).
B2 run() xóa cờ shop_closed trước khi bind cổng: bản app thứ hai bind
   hỏng (cổng đã có bản đang đóng cửa) vẫn mở cửa DB cho bản khác ghi
   sau đóng cửa. Nay bind xong mới xóa cờ + sao lưu khởi động.
B3 cleared_at đăng nhập đúng bị kéo lùi: hai lượt đăng nhập đúng song
   song, lượt bắt đầu sớm ghi cleared_at cũ hơn mốc đã xóa, lần sai
   giữa hai lượt hồi sinh. Nay cleared_at chỉ tiến (max).
B4 Audit đồng bộ DAHAHI ghi sau đóng cửa: sync xong thì audit dùng
   allow_closing nên ghi nhật ký sau khi đã đóng cửa/sao lưu. Nay đóng
   cửa thì bỏ audit, vẫn trả kết quả đồng bộ.
B5 (JS) loadAll/renderDashboard lượt cũ lỗi về sau vẫn ném lỗi toast đè
   lượt mới đã thành công / phiên mới. Nay lượt cũ bị chen thì im lặng.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import auto_backup_db, connect, init_db

ROOT = Path(__file__).resolve().parent.parent


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _invoice(self, price=600000):
        plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": price,
                        "duration_months": 1})
        member = services.create_member(
            self.conn, {"full_name": "Đồng Thời 198",
                        "phone": "0900000198"})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789",
             "account_name": "CLUB GYM", "sepay_token": "tok198"})
        return member, invoice


class TestWebhookCancelledStale(_Base):
    def test_uncancelled_while_waiting_lock_records_payment(self):
        _member, invoice = self._invoice()
        self.conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?",
            (invoice["id"],))
        self.conn.commit()
        result = {}

        def run_webhook():
            conn = connect(self.db_path)
            try:
                result["res"] = services.apply_sepay_webhook(
                    conn,
                    {"id": "198001", "transferAmount": 300000,
                     "content": invoice["code"],
                     "transaction_date": "2026-12-09 21:00:00"},
                    "tok198")
            except Exception as exc:  # noqa: BLE001
                result["error"] = repr(exc)
            finally:
                conn.close()

        with services._WRITE_LOCK:
            thread = threading.Thread(target=run_webhook)
            thread.start()
            time.sleep(0.6)
            # Hóa đơn được mở lại trong lúc webhook chờ khóa ghi.
            self.conn.execute(
                "UPDATE invoices SET status = 'unpaid' WHERE id = ?",
                (invoice["id"],))
            self.conn.commit()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        self.assertTrue(result["res"].get("ok"), result)
        payments = [tuple(r) for r in self.conn.execute(
            "SELECT amount_vnd FROM payments ORDER BY id")]
        self.assertEqual(payments, [(300000,)])

    def test_still_cancelled_stays_unmatched(self):
        _member, invoice = self._invoice()
        self.conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?",
            (invoice["id"],))
        self.conn.commit()
        res = services.apply_sepay_webhook(
            self.conn,
            {"id": "198002", "transferAmount": 300000,
             "content": invoice["code"],
             "transaction_date": "2026-12-09 21:00:00"},
            "tok198")
        self.assertFalse(res["ok"], res)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0)


class TestBackupRace(_Base):
    def test_older_snapshot_does_not_overwrite_newer_backup(self):
        services.create_member(
            self.conn, {"full_name": "Sao Lưu Một", "phone": "0900000199"})
        real_replace = os.replace
        paused = threading.Event()
        release = threading.Event()
        state = {"replace": 0}
        state_lock = threading.Lock()

        def fake_replace(src, dst, *args, **kwargs):
            if str(src).endswith(".tmp"):
                with state_lock:
                    state["replace"] += 1
                    first = state["replace"] == 1
                if first:
                    paused.set()
                    release.wait(timeout=15)
            return real_replace(src, dst, *args, **kwargs)

        results = {}

        def run_backup(key):
            try:
                results[key] = auto_backup_db(self.db_path, force=True)
            except Exception as exc:  # noqa: BLE001
                results[key] = repr(exc)

        with patch("app.db.os.replace", side_effect=fake_replace):
            first = threading.Thread(target=run_backup, args=("first",))
            first.start()
            self.assertTrue(paused.wait(timeout=10))
            services.create_member(
                self.conn,
                {"full_name": "Sao Lưu Hai", "phone": "0900000200"})
            second = threading.Thread(target=run_backup, args=("second",))
            second.start()
            time.sleep(0.8)
            release.set()
            first.join(timeout=20)
            second.join(timeout=20)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        dest = results.get("second") or results.get("first")
        self.assertIsInstance(dest, Path, results)
        check = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            count = check.execute(
                "SELECT COUNT(*) FROM members").fetchone()[0]
        finally:
            check.close()
        self.assertEqual(count, 2, results)


class TestRunBindBeforeReopen(_Base):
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

    def test_bind_failure_keeps_shop_closed(self):
        services.set_setting(self.conn, "shop_closed", "1")
        self.conn.commit()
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
        flag = self.conn.execute(
            "SELECT value FROM app_settings WHERE key = 'shop_closed'"
        ).fetchone()[0]
        self.assertEqual(str(flag), "1", out)

    def test_successful_start_reopens(self):
        services.set_setting(self.conn, "shop_closed", "1")
        self.conn.commit()
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        proc = self._driver(port)
        try:
            deadline = time.time() + 15
            flag = "1"
            while time.time() < deadline:
                row = self.conn.execute(
                    "SELECT value FROM app_settings"
                    " WHERE key = 'shop_closed'").fetchone()
                flag = str(row[0]) if row else ""
                if flag == "0":
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            self.assertEqual(flag, "0")
        finally:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=10)


class TestClearedAtMonotonic(_Base):
    def test_correct_login_does_not_regress_cleared_at(self):
        now = time.time()
        # Lần sai lệch đồng hồ +10s đã được một lượt đăng nhập đúng ở
        # mốc +30s xóa; lượt đúng bắt đầu sớm hơn ghi cleared_at=now
        # thì lần sai kia hồi sinh nếu cleared_at bị kéo lùi.
        services._store_db_login_failures(
            self.conn, "admin", [now + 10], False, cleared_at=now + 30)
        self.conn.commit()
        user = services.authenticate(self.conn, "admin", "admin123")
        self.assertEqual(user["username"], "admin")
        failures, _reported, cleared = services._db_login_failure_state(
            self.conn, "admin", time.time())
        self.assertEqual(failures, [])
        self.assertGreaterEqual(cleared, now + 29)


class TestDahahiAuditAfterClose(_Base):
    def _settings(self):
        services.update_dahahi_settings(
            self.conn,
            {"enabled": True, "domain": "https://dahahi.example",
             "api_url": "https://dahahi.example/api/attendance",
             "app_key": "app198", "secret_key": "secret198",
             "device_code": "D1", "poll_minutes": 10})

    def test_no_audit_written_after_shop_closed(self):
        self._settings()

        def fetcher(url, headers, params):
            other = connect(self.db_path)
            try:
                services.set_setting(other, "shop_closed", "1")
                other.commit()
            finally:
                other.close()
            return {"data": []}

        result = services.sync_dahahi(
            self.conn, fetcher=fetcher, user_id=1)
        self.assertTrue(result.get("ok"), result)
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'sync_dahahi'").fetchone()[0]
        self.assertEqual(rows, 0)

    def test_audit_written_when_open(self):
        self._settings()
        result = services.sync_dahahi(
            self.conn, fetcher=lambda url, headers, params: {"data": []},
            user_id=1)
        self.assertTrue(result.get("ok"), result)
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'sync_dahahi'").fetchone()[0]
        self.assertEqual(rows, 1)


if __name__ == "__main__":
    unittest.main()
