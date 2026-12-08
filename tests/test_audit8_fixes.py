"""Vòng rà soát 8 — QLGym.

D1: file DB hỏng / DB đang bị khóa thì run.py sập cả traceback.
D2: SePay trả JSON lạ / số tiền lạ / timeout lúc đọc thì check_sepay_payment vỡ 500.
D3: form hội viên không giới hạn độ dài chữ (tên/ghi chú/địa chỉ/email).
D4: PT ghi được lịch PT cho PT khác với giá tùy ý rồi chấm hoàn thành để ghi hoa hồng.
D5: (JS harness riêng) mở app mà tải dữ liệu lỗi mạng thì bị đăng xuất oan.
D6: tên file CSV xuất ra không có ngày.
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
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.server import QLGymHandler


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _invoice_with_sepay(self):
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        member = services.create_member(self.conn, {"full_name": "SePay", "phone": "0900000801"})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM BAC CUONG", "sepay_token": "test-token"},
        )
        return invoice

    def _fake_resp(self, body: bytes, exc=None):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                if exc is not None:
                    raise exc
                return body

        return FakeResp()

    def test_sepay_malformed_json_reports_friendly_error(self):
        invoice = self._invoice_with_sepay()
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(b"not json at all")):
            with self.assertRaises(services.GymError):
                services.check_sepay_payment(self.conn, invoice["id"])

    def test_sepay_non_dict_json_reports_friendly_error(self):
        invoice = self._invoice_with_sepay()
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(b'["a", "b"]')):
            with self.assertRaises(services.GymError):
                services.check_sepay_payment(self.conn, invoice["id"])

    def test_sepay_non_numeric_amount_is_ignored_not_500(self):
        invoice = self._invoice_with_sepay()
        fake = {"data": [{"amount_in": "abc", "transaction_content": invoice["code"]}]}
        with patch(
            "app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps(fake).encode())
        ):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertFalse(result["paid"])

    def test_sepay_read_timeout_reports_friendly_error(self):
        invoice = self._invoice_with_sepay()
        with patch(
            "app.services.urllib.request.urlopen",
            return_value=self._fake_resp(b"", exc=TimeoutError("timed out")),
        ):
            with self.assertRaises(services.GymError):
                services.check_sepay_payment(self.conn, invoice["id"])

    def test_member_name_too_long_is_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Nguyễn " * 100, "phone": "0900000802"})

    def test_member_note_too_long_is_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_member(
                self.conn, {"full_name": "Ghi Chú Dài", "phone": "0900000803", "note": "x" * 2000}
            )

    def test_member_address_too_long_is_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_member(
                self.conn, {"full_name": "Địa Chỉ Dài", "phone": "0900000804", "address": "y" * 300}
            )

    def test_update_member_name_too_long_is_rejected(self):
        member = services.create_member(self.conn, {"full_name": "Bình Thường", "phone": "0900000805"})
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {"full_name": "Z" * 200})


class StartupTest(unittest.TestCase):
    def _free_port(self) -> int:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def _run_app(self, db_path: Path):
        env = dict(os.environ, QLGYM_DB=str(db_path))
        proc = subprocess.run(
            [sys.executable, "run.py", "--no-browser", "--port", str(self._free_port())],
            cwd=Path(__file__).resolve().parent.parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc

    def test_corrupt_db_reports_friendly_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "corrupt.db"
            db_path.write_bytes(b"garbage-not-sqlite-12345")
            proc = self._run_app(db_path)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("dữ liệu", proc.stderr)

    def test_locked_db_reports_friendly_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "locked.db"
            locker = sqlite3.connect(db_path)
            locker.execute("CREATE TABLE t(x)")
            locker.execute("BEGIN EXCLUSIVE")
            locker.execute("INSERT INTO t VALUES (1)")
            try:
                proc = self._run_app(db_path)
            finally:
                locker.rollback()
                locker.close()
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("khóa", proc.stderr)


class LiveServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "live.db"
        os.environ["QLGYM_DB"] = str(cls.db_path)
        init_db(cls.db_path).close()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.admin_token = cls._api("POST", "/api/login", {"username": "admin", "password": "admin123"})["token"]
        staff = cls._api(
            "POST", "/api/users", {"username": "nv8", "password": "test1234", "role": "staff"}, token=cls.admin_token
        )
        trainer = cls._api(
            "POST", "/api/users", {"username": "pt8", "password": "test1234", "role": "trainer"}, token=cls.admin_token
        )
        cls.staff_token = cls._api("POST", "/api/login", {"username": "nv8", "password": "test1234"})["token"]
        cls.trainer_token = cls._api("POST", "/api/login", {"username": "pt8", "password": "test1234"})["token"]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        os.environ.pop("QLGYM_DB", None)

    @classmethod
    def _api(cls, method, path, body=None, token=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"_status": exc.code, **json.loads(exc.read().decode("utf-8"))}

    @classmethod
    def _raw(cls, method, path, token=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}",
            headers={**({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    _phone_seq = [0]
    _plan = [None]

    def _pt_setup(self):
        LiveServerTest._phone_seq[0] += 1
        phone = f"09000008{LiveServerTest._phone_seq[0]:02d}"
        member = self._api("POST", "/api/members", {"full_name": "PT Test", "phone": phone}, token=self.admin_token)
        if LiveServerTest._plan[0] is None:
            LiveServerTest._plan[0] = self._api(
                "POST", "/api/plans", {"price_vnd": 300000, "duration_months": 12}, token=self.admin_token
            )
        plan = LiveServerTest._plan[0]
        self._api(
            "POST", "/api/subscriptions", {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
            token=self.admin_token,
        )
        trainer = self._api(
            "POST", "/api/trainers", {"full_name": "PT A", "commission_percent": 10}, token=self.admin_token
        )
        return member, trainer

    def test_trainer_cannot_create_pt_session(self):
        member, trainer = self._pt_setup()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        res = self._api(
            "POST", "/api/pt-sessions",
            {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": f"{tomorrow} 18:00", "price_vnd": 500000},
            token=self.trainer_token,
        )
        self.assertEqual(res.get("_status"), 401, "PT không được tự tạo lịch PT (không có liên kết tài khoản-PT để biết là lịch của ai)")

    def test_trainer_cannot_complete_pt_session(self):
        member, trainer = self._pt_setup()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        session = self._api(
            "POST", "/api/pt-sessions",
            {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": f"{tomorrow} 18:00", "price_vnd": 500000},
            token=self.staff_token,
        )
        self.assertNotIn("_status", session)
        res = self._api("PUT", f"/api/pt-sessions/{session['id']}", {"status": "completed"}, token=self.trainer_token)
        self.assertEqual(res.get("_status"), 401, "PT không được tự chấm hoàn thành buổi dạy (ghi hoa hồng)")

    def test_trainer_cannot_create_class(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        res = self._api(
            "POST", "/api/classes",
            {"title": "Yoga", "starts_at": f"{tomorrow} 18:00", "capacity": 10},
            token=self.trainer_token,
        )
        self.assertEqual(res.get("_status"), 401, "PT không được tự tạo lớp học")

    def test_staff_can_still_create_pt_session(self):
        member, trainer = self._pt_setup()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        res = self._api(
            "POST", "/api/pt-sessions",
            {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": f"{tomorrow} 19:00", "price_vnd": 500000},
            token=self.staff_token,
        )
        self.assertNotIn("_status", res)

    def test_csv_filename_has_date(self):
        status, headers, _ = self._raw("GET", "/api/reports/export?kind=members", token=self.admin_token)
        self.assertEqual(status, 200)
        today = date.today().strftime("%Y%m%d")
        self.assertIn(today, headers.get("Content-Disposition", ""), "Tên file CSV xuất ra phải có ngày")


if __name__ == "__main__":
    unittest.main()
