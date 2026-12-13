"""Vong ra soat 183 — dong thoi sau lan muoi hai.

L1 nhan bao khoa dang nhap trung khi hai tien trinh cung cham nguong:
    nhanh locked trong authenticate doc lai `_reported` tu DB roi bo
    khong dung — tien trinh thu hai van ghi audit login_locked du tien
    trinh dau da bao. Nay chi ghi khi `_reported` con False.
L2 nhan mo khoa trung khi hai tien trinh dang nhap dung cung luc sau
    khi khoa tam het mot phan: `was_locked` tinh tu snapshot truoc khoa
    ghi. Nay doc lai state trong _write_txn roi moi ghi login_unlocked.
L3 co bao khoa dot moi sau khi khoa cu het han mot phan: co `reported`
    phai reset khi khoa tam khong con hieu luc (duoi 5 moc) — neu khong
    lan khoa sau bi coi la da bao roi mat audit.
Guard: dong bo DAHAHI tu dong (sync_dahahi + fetcher) chen nhap tay chi
    co luot RA — luot RA khong duoc xet truoc khi lo dong bo nhap luot
    VAO (khoa file vong 168 giu suot ca fetch + nhap).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import connect, init_db

ROOT = Path(__file__).resolve().parent.parent

DRIVER = '''
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from app import services
from app.db import connect


class _PauseConn:
    def __init__(self, conn, pause_after, pause_seconds):
        self._conn = conn
        self._pause_after = pause_after
        self._pause_seconds = pause_seconds
        self._commits = 0
        self._paused = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        self._conn.commit()
        self._commits += 1
        if not self._paused and self._commits >= self._pause_after:
            self._paused = True
            import time as _time
            _time.sleep(self._pause_seconds)

    def rollback(self):
        return self._conn.rollback()


mode, db_path, payload_path = sys.argv[2], sys.argv[3], sys.argv[4]
payload = json.loads(Path(payload_path).read_text())
conn = connect(db_path)
try:
    use_conn = conn
    pause_after = payload.get("pause_after")
    if pause_after:
        use_conn = _PauseConn(conn, pause_after, payload.get("pause_seconds", 3))
    if mode == "import":
        result = services.import_dahahi_records(use_conn, payload["records"], "D1")
    elif mode == "sync":
        def fetcher(url, headers, params):
            return {"data": payload["records"]}
        result = services.sync_dahahi(use_conn, fetcher=fetcher)
    elif mode == "hold-lock":
        import time
        conn.execute("BEGIN IMMEDIATE")
        time.sleep(payload["seconds"])
        conn.rollback()
        result = {"ok": True}
    elif mode == "login":
        try:
            services.authenticate(conn, payload["username"], payload["password"])
            result = {"ok": True}
        except services.GymError as exc:
            result = {"ok": False, "error": str(exc)}
    else:
        result = {"ok": False, "error": "unknown mode"}
    print(json.dumps(result, ensure_ascii=False, default=str))
finally:
    conn.close()
'''


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test183.db"
        self.conn = init_db(self.db_path)
        self.driver = Path(self.tmp.name) / "driver183.py"
        self.driver.write_text(DRIVER)
        # So dem lan sai dang nhap la bo nho theo tien trinh, khong theo
        # DB: DB tam moi phai bat dau sach nhu vong 102/132.
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.conn.close()
        self.tmp.cleanup()

    def _run_driver(self, mode, payload):
        payload_path = Path(self.tmp.name) / f"payload-{mode}-{uuid.uuid4().hex}.json"
        payload_path.write_text(json.dumps(payload, ensure_ascii=False))
        return subprocess.Popen(
            [sys.executable, str(self.driver), str(ROOT), mode,
             str(self.db_path), str(payload_path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def _finish_driver(self, proc, timeout=120):
        out, err = proc.communicate(timeout=timeout)
        self.assertEqual(proc.returncode, 0, f"driver loi: {err.strip()[-500:]}")
        return json.loads(out.strip().splitlines()[-1])

    def _audit_count(self, action):
        return self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = ?",
            (action,)).fetchone()[0]

    def _make_user(self):
        services.create_user(self.conn, {"username": "khoatk",
                                         "password": "MatKhau123",
                                         "full_name": "Khoa TK",
                                         "role": "staff"})

    def _fail_logins(self, n):
        for _ in range(n):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "khoatk", "Sai12345")


class TestLoginLockoutDuplicate(_Base):
    def test_two_processes_lockout_reports_once(self):
        self._make_user()
        self._fail_logins(5)
        holder = self._run_driver("hold-lock", {"seconds": 3})
        threading.Event().wait(1)
        proc_a = self._run_driver(
            "login", {"username": "khoatk", "password": "Sai12345"})
        proc_b = self._run_driver(
            "login", {"username": "khoatk", "password": "Sai12345"})
        ra = self._finish_driver(proc_a)
        rb = self._finish_driver(proc_b)
        self._finish_driver(holder)
        self.assertIn("quá nhiều lần", ra["error"])
        self.assertIn("quá nhiều lần", rb["error"])
        self.assertEqual(self._audit_count("login_locked"), 1,
                         "mot lan khoa chi duoc ghi 1 dong login_locked")

    def test_new_lockout_after_partial_expiry_reports_again(self):
        # Khoa cu da bao roi het mot phan: con 1 moc + reported=True.
        # Them 4 lan sai nua -> khoa moi, phai bao lai dung 1 lan.
        self._make_user()
        now = time.time()
        key = services._login_failure_db_key(
            services._variant_key("khoatk"))
        services.set_setting(self.conn, key, json.dumps(
            {"stamps": [now - 60], "reported": True, "cleared_at": 0.0}))
        self.conn.commit()
        self._fail_logins(4)
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "khoatk", "Sai12345")
        self.assertIn("quá nhiều lần", str(ctx.exception))
        self.assertEqual(self._audit_count("login_locked"), 1,
                         "khoa dot moi phai bao lai 1 lan")
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "khoatk", "Sai12345")
        self.assertEqual(self._audit_count("login_locked"), 1,
                         "lan thu sau khoa khong bao them")

    def test_two_processes_unlock_reports_once(self):
        self._make_user()
        now = time.time()
        key = services._login_failure_db_key(
            services._variant_key("khoatk"))
        services.set_setting(self.conn, key, json.dumps(
            {"stamps": [now - 60], "reported": True, "cleared_at": 0.0}))
        self.conn.commit()
        holder = self._run_driver("hold-lock", {"seconds": 3})
        threading.Event().wait(1)
        proc_a = self._run_driver(
            "login", {"username": "khoatk", "password": "MatKhau123"})
        proc_b = self._run_driver(
            "login", {"username": "khoatk", "password": "MatKhau123"})
        ra = self._finish_driver(proc_a)
        rb = self._finish_driver(proc_b)
        self._finish_driver(holder)
        self.assertTrue(ra["ok"], f"A phai dang nhap dung duoc: {ra}")
        self.assertTrue(rb["ok"], f"B phai dang nhap dung duoc: {rb}")
        self.assertEqual(self._audit_count("login_unlocked"), 1,
                         "mot lan mo khoa chi duoc ghi 1 dong login_unlocked")


class TestSyncVsImportInterleave(_Base):
    def test_sync_batch_in_before_manual_out(self):
        # Ban A (dong bo tu dong qua fetcher): lo dai — 100 luot vao
        # cua hoi vien khac roi moi toi luot vao cua M luc 10h.
        # Ban B (nhap tay): chi luot ra cua M luc 12h. Khoa file vong
        # 168 phai giu suot ca fetch + nhap: luot ra chi duoc xet SAU
        # khi luot vao da nhap, khong duoc rejected oan roi mat han.
        plan = services.create_plan(
            self.conn, {"name": "1 thang", "price_vnd": 600000,
                        "duration_months": 1})
        now = datetime.now()
        anchor = now.date() if now.hour >= 14 else now.date() - timedelta(days=1)
        t_in = datetime(anchor.year, anchor.month, anchor.day, 10, 0)
        t_out = datetime(anchor.year, anchor.month, anchor.day, 12, 0)
        start = (anchor - timedelta(days=3)).isoformat()
        member = services.create_member(
            self.conn, {"full_name": "HH Mot Tam Ba", "phone": "0900000183"})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "start_date": start})
        services.update_dahahi_settings(self.conn, {
            "domain": "https://example.local", "secret_key": "KEY183",
            "device_code": "D1", "app_key": "APP183", "enabled": True})

        def rec(code, when, event_id, direction=None):
            r = {"employee_code": code,
                 "attenTime": when.strftime("%Y-%m-%d %H:%M:%S"),
                 "attenId": event_id}
            if direction:
                r["checkType"] = direction
            return r

        fillers = []
        for i in range(100):
            m = services.create_member(
                self.conn, {"full_name": f"Filler {i}",
                            "phone": f"0900018{i:03d}"})
            services.create_subscription(
                self.conn, {"member_id": m["id"], "plan_id": plan["id"],
                            "start_date": start})
            fillers.append(m)
        base = datetime(anchor.year, anchor.month, anchor.day, 6, 0)
        batch_a = [rec(m["code"], base + timedelta(minutes=i), f"F{i}")
                   for i, m in enumerate(fillers)]
        batch_a.append(rec(member["code"], t_in, "IN-M"))
        batch_b = [rec(member["code"], t_out, "OUT-M", direction="out")]
        proc_a = self._run_driver(
            "sync", {"records": batch_a, "pause_after": 50,
                     "pause_seconds": 3})
        threading.Event().wait(0.5)
        proc_b = self._run_driver("import", {"records": batch_b})
        result_a = self._finish_driver(proc_a)
        result_b = self._finish_driver(proc_b)
        self.assertEqual(result_a["checkin"], 101,
                         f"lo dong bo phai nhap du luot vao: {result_a}")
        self.assertEqual(result_b["checkout"], 1,
                         f"luot ra phai check-out duoc: {result_b}")
        self.assertEqual(result_b["rejected"], 0,
                         f"luot ra khong duoc rejected oan: {result_b}")
        open_row = self.conn.execute(
            "SELECT * FROM checkins WHERE member_id = ?"
            " AND checkout_at IS NULL",
            (member["id"],)).fetchone()
        self.assertIsNone(open_row, "M phai da ra khoi phong sau luot ra 12h")


if __name__ == "__main__":
    unittest.main()
