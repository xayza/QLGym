"""Vòng rà soát 168 — đồng thời sâu lần mười một.

HH1 nhập/đồng bộ DAHAHI hai tiến trình chen nhau: _DAHAHI_SYNC_LOCK
    chỉ là RLock trong một tiến trình — mở thêm một bản QLGym nữa (cổng
    khác) cùng DB thì đồng bộ tự động ở bản kia và nhập tay ở bản này
    không xếp hàng chờ nhau. Lô nhập tay chỉ có lượt RA được xét trước
    khi lô đồng bộ kịp nhập lượt VÀO: lượt ra bị rejected "Hội viên
    chưa check-in", rồi lần đồng bộ sau bỏ qua vì đã có mã sự kiện —
    lượt ra mất hẳn, hội viên kẹt đang trong phòng tới cuối ngày.
HH2 (guard) poll SePay + webhook cùng một giao dịch từ hai tiến trình:
    kiểm tra trùng + ghi tiền phải nguyên tử dưới một khóa thì giao
    dịch chỉ ghi đúng một lần, không thu trùng tiền.
HH3 (guard) đăng nhập sai song song từ hai tiến trình: mọi lần sai đều
    phải được đếm vào sổ chung trong DB, không lần nào bị ghi đè mất.
HH4 (guard) tiến trình khác giữ khóa ghi SQLite quá 5 giây: thao tác
    ghi phải báo rõ "Dữ liệu đang bận, thử lại sau" thay vì treo hay
    lỗi 500, và ghi lại được sau khi khóa được nhả.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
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
from unittest.mock import patch

from app import services
from app.db import connect


class _PauseConn:
    """Bọc connection để tạm dừng sau commit thứ N: mô phỏng bản app
    kia đang nhập dở lô dài rồi bị chen ngang — lúc dừng không giữ
    khóa ghi SQLite nên tiến trình khác chen vào được giữa hai lượt."""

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
    if mode == "import":
        use_conn = conn
        pause_after = payload.get("pause_after")
        if pause_after:
            use_conn = _PauseConn(
                conn, pause_after, payload.get("pause_seconds", 3))
        result = services.import_dahahi_records(
            use_conn, payload["records"], "D1")
    elif mode == "webhook":
        result = services.apply_sepay_webhook(
            conn, payload, "tok")
    elif mode == "poll":
        class FakeResp:
            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return self.raw if n < 0 else self.raw[:n]

        def fake(req, timeout=None):
            return FakeResp(json.dumps(
                {"data": [payload["tx"]]}).encode())

        with patch("app.services.urllib.request.urlopen",
                   side_effect=fake):
            result = services.check_sepay_payment(
                conn, payload["invoice_id"])
    elif mode == "login":
        try:
            services.authenticate(
                conn, payload["username"], payload["password"])
            result = {"ok": True}
        except services.GymError as exc:
            result = {"ok": False, "error": str(exc)}
    elif mode == "hold-lock":
        import time
        conn.execute("BEGIN IMMEDIATE")
        time.sleep(payload["seconds"])
        conn.rollback()
        result = {"ok": True}
    else:
        result = {"ok": False, "error": "unknown mode"}
    print(json.dumps(result, ensure_ascii=False, default=str))
finally:
    conn.close()
'''


class _Base(unittest.TestCase):
    price = 600000
    fillers = 100

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test168.db"
        self.conn = init_db(self.db_path)
        self.driver = Path(self.tmp.name) / "driver168.py"
        self.driver.write_text(DRIVER)
        self.plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": self.price,
                        "duration_months": 1})
        # Mốc ngày: hôm nay nếu đã qua 14h, không thì hôm qua — lượt
        # vào 10h/ra 12h cùng ngày và đều ở quá khứ, không vướng ân
        # hạn qua nửa đêm của close_stale_open_checkin.
        now = datetime.now()
        anchor = now.date() if now.hour >= 14 else now.date() - timedelta(days=1)
        self.anchor = anchor
        self.t_in = datetime(anchor.year, anchor.month, anchor.day, 10, 0)
        self.t_out = datetime(anchor.year, anchor.month, anchor.day, 12, 0)
        start = (anchor - timedelta(days=3)).isoformat()
        self.member = services.create_member(
            self.conn, {"full_name": "HH Một Sáu Tám", "phone": "0900000168"})
        services.create_subscription(
            self.conn, {"member_id": self.member["id"],
                        "plan_id": self.plan["id"], "start_date": start})
        self.invoice = services.list_invoices(self.conn, self.member["id"])[0]
        self.code = self.invoice["code"]
        services.update_vietqr_settings(
            self.conn,
            {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM",
             "sepay_token": "tok"},
        )
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def _run_driver(self, mode, payload):
        payload_path = Path(self.tmp.name) / f"payload-{mode}-{id(payload)}.json"
        payload_path.write_text(json.dumps(payload, ensure_ascii=False))
        proc = subprocess.Popen(
            [sys.executable, str(self.driver), str(ROOT), mode,
             str(self.db_path), str(payload_path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return proc

    def _finish_driver(self, proc, timeout=120):
        out, err = proc.communicate(timeout=timeout)
        self.assertEqual(proc.returncode, 0, f"driver lỗi: {err.strip()[-500:]}")
        return json.loads(out.strip().splitlines()[-1])

    def _record(self, code, when, event_id, direction=None):
        rec = {"employee_code": code,
               "attenTime": when.strftime("%Y-%m-%d %H:%M:%S"),
               "attenId": event_id}
        if direction:
            rec["checkType"] = direction
        return rec

    def _open_checkin(self, member_id):
        return self.conn.execute(
            "SELECT * FROM checkins WHERE member_id = ?"
            " AND checkout_at IS NULL",
            (member_id,)).fetchone()

    def _make_fillers(self):
        start = (self.anchor - timedelta(days=3)).isoformat()
        members = []
        for i in range(self.fillers):
            member = services.create_member(
                self.conn, {"full_name": f"Filler {i}",
                            "phone": f"0900016{i:03d}"})
            services.create_subscription(
                self.conn, {"member_id": member["id"],
                            "plan_id": self.plan["id"], "start_date": start})
            members.append(member)
        return members


class TestCrossProcessDahahiInterleave(_Base):
    def test_two_processes_importing_must_serialize(self):
        # Bản A (đồng bộ tự động): lô dài — 100 lượt vào của hội viên
        # khác rồi mới tới lượt vào của M lúc 10h. Bản B (nhập tay):
        # chỉ lượt ra của M lúc 12h. Hai bản cùng DB phải xếp hàng:
        # lượt ra chỉ được xét SAU khi lượt vào đã nhập, không được
        # rejected oan rồi mất hẳn.
        fillers = self._make_fillers()
        base = datetime(self.anchor.year, self.anchor.month,
                        self.anchor.day, 6, 0)
        batch_a = [
            self._record(m["code"], base + timedelta(minutes=i), f"F{i}")
            for i, m in enumerate(fillers)]
        batch_a.append(self._record(
            self.member["code"], self.t_in, "IN-M"))
        batch_b = [self._record(
            self.member["code"], self.t_out, "OUT-M", direction="out")]
        proc_a = self._run_driver(
            "import", {"records": batch_a, "pause_after": 50,
                       "pause_seconds": 3})
        # Bản B khởi động lúc bản A đang nhập dở lô dài, kịp chen vào
        # đúng quãng A tạm dừng giữa hai lượt (không giữ khóa ghi).
        threading.Event().wait(0.5)
        proc_b = self._run_driver("import", {"records": batch_b})
        result_a = self._finish_driver(proc_a)
        result_b = self._finish_driver(proc_b)
        self.assertEqual(result_a["checkin"], self.fillers + 1,
                         f"lô A phải nhập đủ lượt vào: {result_a}")
        self.assertEqual(result_b["checkout"], 1,
                         f"lượt ra của M phải check-out được, không rejected: {result_b}")
        self.assertEqual(result_b["rejected"], 0,
                         f"lượt ra không được rejected oan: {result_b}")
        self.assertIsNone(self._open_checkin(self.member["id"]),
                          "M phải đã ra khỏi phòng sau lượt ra 12h")
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE member_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (self.member["id"],)).fetchone()
        self.assertIsNotNone(row[0], "lượt vào của M phải có giờ ra")
        # Lượt ra bị rejected oan là mất hẳn: nhập lại cùng mã sự kiện
        # phải bị bỏ qua (skipped), không xử lý lại được nữa.
        again = services.import_dahahi_records(
            self.conn, batch_b, "D1")
        self.assertEqual(again["skipped"], 1,
                         f"nhập lại lượt ra đã ghi phải skipped: {again}")


class TestCrossProcessSepayOnce(_Base):
    def test_poll_and_webhook_same_tx_record_once(self):
        past = (datetime.now() - timedelta(hours=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        tx = {"id": "TX168", "transferAmount": 300000,
              "content": self.code, "transaction_date": past}
        proc_poll = self._run_driver(
            "poll", {"invoice_id": self.invoice["id"], "tx": tx})
        proc_hook = self._run_driver("webhook", tx)
        self._finish_driver(proc_poll)
        self._finish_driver(proc_hook)
        payments = [tuple(r) for r in self.conn.execute(
            "SELECT amount_vnd FROM payments WHERE invoice_id = ?"
            " ORDER BY id", (self.invoice["id"],))]
        self.assertEqual(payments, [(300000,)],
                         f"một giao dịch chỉ ghi đúng một lần: {payments}")


class TestCrossProcessLoginCount(_Base):
    def test_parallel_wrong_logins_all_counted(self):
        services.create_user(
            self.conn, {"username": "khoatk", "full_name": "Khóa Tạm",
                        "password": "MatKhau123", "role": "staff"})
        procs = [
            self._run_driver("login", {"username": "khoatk",
                                       "password": "sai-mat-khau"})
            for _ in range(8)]
        messages = []
        for proc in procs:
            result = self._finish_driver(proc)
            self.assertFalse(result["ok"], "sai mật khẩu phải bị từ chối")
            messages.append(result.get("error", ""))
        # Lượt sai bị khóa tạm (đủ 5 lần) thì bị từ chối ngay mà không
        # ghi thêm mốc — đó là thiết kế khóa, không phải mất dữ liệu:
        # số mốc trong DB phải bằng đúng số lượt được xử lý là sai.
        n_fail = sum(1 for msg in messages
                     if "Sai tên đăng nhập" in msg)
        n_lock = sum(1 for msg in messages if "quá nhiều lần" in msg)
        self.assertEqual(n_fail + n_lock, 8)
        self.assertGreaterEqual(n_fail, 5,
                                f"phải có ít nhất 5 lượt sai được đếm: {messages}")
        stamps, _reported, _cleared = services._db_login_failure_state(
            self.conn, services._variant_key("khoatk"),
            __import__("time").time())
        self.assertEqual(len(stamps), n_fail,
                         f"mọi lượt sai được xử lý phải đếm đủ, không mất: {len(stamps)} != {n_fail}")
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "khoatk", "MatKhau123")
        self.assertIn("quá nhiều lần", str(ctx.exception),
                      "đủ 5 lần sai thì tài khoản phải bị khóa tạm")


class TestCrossProcessBusyLock(_Base):
    def test_write_during_long_lock_fails_gracefully(self):
        holder = self._run_driver("hold-lock", {"seconds": 7})
        threading.Event().wait(1)
        with self.assertRaises(services.GymError) as ctx:
            services.record_payment(
                self.conn, {"invoice_id": self.invoice["id"],
                            "amount_vnd": 100000, "method": "cash"},
                received_by=1)
        self.assertIn("đang bận", str(ctx.exception),
                      "khóa ghi bị giữ quá lâu phải báo đang bận, không treo/500")
        self._finish_driver(holder, timeout=15)
        result = services.record_payment(
            self.conn, {"invoice_id": self.invoice["id"],
                        "amount_vnd": 100000, "method": "cash"},
            received_by=1)
        self.assertEqual(result["amount_vnd"], 100000,
                         "nhả khóa xong thu tiền phải ghi được")


if __name__ == "__main__":
    unittest.main()
