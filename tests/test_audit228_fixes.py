"""Vòng rà soát 228 — đồng thời/khóa ghi sâu lần mười sáu.

A Cùng một lượt quét đến bằng hai đường (webhook face-events và đồng
   bộ/nhập DAHAHI): mã sự kiện hai đường khác dạng nên chống trùng theo
   mã không nhận ra nhau, lượt RA bị xử lý thành check-in mới, hội viên
   kẹt đang trong phòng. Nay chống trùng thêm theo hội viên + giờ xảy
   ra của lượt đã accepted (direction ngược tường minh vẫn xử lý).
B Giá vé ngày + trạng thái chăm sóc khách vé ngày không có khóa lạc
   quan như cài đặt VietQR/DAHAHI: hai quầy sửa cùng lúc, lượt sau ghi
   đè lặng lẽ; bán vé theo giá hiện trên form cũ trong khi giá đã đổi
   thì khách bị thu giá khác giá đã báo. Nay có version + expected
   price khi bán.
C Audit trái quyền (GET) xét đóng cửa rồi mới ghi mà không giữ khóa
   ghi SQLite: bản app khác đóng cửa + sao lưu chen giữa hai bước thì
   audit vẫn ghi sau sao lưu; chống spam audit chỉ trong bộ nhớ nên
   hai tiến trình ghi trùng trong một phút. Logout/optimize audit
   cùng khe. Nay xét+ghi nguyên tử dưới BEGIN IMMEDIATE, chống spam
   xét thêm nhật ký trong DB.
D (JS) loadAll scanOnly (poll mặt/check-in/check-out vé ngày) không
   tải lại vé ngày: trạng thái Đang trong phòng của khách vé ngày cũ
   mãi tới lượt tải đầy đủ sau.
E (guard) hai tiến trình bán vé cùng SĐT, đăng nhập sai song song,
   hủy vé/SePay chen nhau: chỉ một kết quả đúng, không trùng tiền/vé.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import connect, init_db

ROOT = Path(__file__).resolve().parent.parent

DRIVER = '''
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from app import services
from app.db import connect

mode, db_path, payload_path = sys.argv[2], sys.argv[3], sys.argv[4]
payload = json.loads(Path(payload_path).read_text())
conn = connect(db_path)
try:
    try:
        if mode == "sell":
            result = services.sell_day_ticket(conn, payload)
            result = {"ok": True, "id": result["id"],
                      "member_id": result["member_id"]}
        elif mode == "login":
            services.authenticate(
                conn, payload["username"], payload["password"])
            result = {"ok": True}
        else:
            result = {"ok": False, "error": "unknown mode"}
    except services.GymError as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, default=str))
finally:
    conn.close()
'''


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server._DENIED_AUDIT_AT.clear()
        services.closing_event().clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test228.db"
        self.conn = init_db(self.db_path)
        self._old_db_env = os.environ.get("QLGYM_DB")
        os.environ["QLGYM_DB"] = str(self.db_path)

    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        server._DENIED_AUDIT_AT.clear()
        services.closing_event().clear()
        if self._old_db_env is None:
            os.environ.pop("QLGYM_DB", None)
        else:
            os.environ["QLGYM_DB"] = self._old_db_env
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _member_with_plan(self, phone="0900000228"):
        plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 600000,
                        "duration_months": 1})
        member = services.create_member(
            self.conn, {"full_name": "Hai Đường Quét", "phone": phone})
        start = (services.today() - timedelta(days=2)).isoformat()
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "start_date": start})
        return member

    def _yesterday(self):
        return (services.today() - timedelta(days=1)).isoformat()

    def _checkin_counts(self):
        total = self.conn.execute(
            "SELECT COUNT(*) FROM checkins").fetchone()[0]
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins"
            " WHERE checkout_at IS NULL").fetchone()[0]
        return total, open_rows

    def _run_driver(self, mode, payload):
        payload_path = Path(self.tmp.name) / f"payload-{uuid.uuid4()}.json"
        payload_path.write_text(json.dumps(payload))
        driver_path = Path(self.tmp.name) / f"driver-{uuid.uuid4()}.py"
        driver_path.write_text(DRIVER)
        proc = subprocess.Popen(
            [sys.executable, str(driver_path), str(ROOT), mode,
             str(self.db_path), str(payload_path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return proc

    def _finish_driver(self, proc):
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        return json.loads(out.strip().splitlines()[-1])


class TestDualPathScan(_Base):
    def test_webhook_then_import_same_scans_skipped(self):
        member = self._member_with_plan()
        day = self._yesterday()
        for clock, atten in (("10:00:00", "A2281"), ("12:00:00", "A2282")):
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"], "attenId": atten,
                "occurred_at": f"{day} {clock}"})
            self.assertIn(result["action"], ("checkin", "checkout"))
        self.assertEqual(self._checkin_counts(), (1, 0))
        summary = services.import_dahahi_records(self.conn, [
            {"personcode": member["code"], "attenTime": f"{day} {clock}",
             "attenId": atten}
            for clock, atten in (("10:00:00", "A2281"),
                                 ("12:00:00", "A2282"))], "DEV1")
        self.assertEqual(summary["checkin"], 0)
        self.assertEqual(summary["skipped"], 2)
        self.assertEqual(self._checkin_counts(), (1, 0))

    def test_import_then_webhook_same_scans_duplicate(self):
        member = self._member_with_plan("0900000229")
        day = self._yesterday()
        summary = services.import_dahahi_records(self.conn, [
            {"personcode": member["code"], "attenTime": f"{day} {clock}",
             "attenId": atten}
            for clock, atten in (("10:00:00", "B2281"),
                                 ("12:00:00", "B2282"))], "DEV1")
        self.assertEqual(
            (summary["checkin"], summary["checkout"]), (1, 1))
        for clock, atten in (("10:00:00", "B2281"), ("12:00:00", "B2282")):
            result = services.face_scan(self.conn, {
                "external_member_id": member["code"], "attenId": atten,
                "occurred_at": f"{day} {clock}"})
            self.assertEqual(result["action"], "duplicate")
        self.assertEqual(self._checkin_counts(), (1, 0))

    def test_opposite_direction_same_second_still_processed(self):
        member = self._member_with_plan("0900000230")
        day = self._yesterday()
        first = services.face_scan(self.conn, {
            "external_member_id": member["code"], "attenId": "C2281",
            "occurred_at": f"{day} 10:00:00", "direction": "in"})
        self.assertEqual(first["action"], "checkin")
        summary = services.import_dahahi_records(self.conn, [{
            "personcode": member["code"],
            "attenTime": f"{day} 10:00:00", "attenId": "C2282",
            "direction": "out"}], "DEV1")
        self.assertEqual(summary["checkout"], 1)
        self.assertEqual(self._checkin_counts(), (1, 0))

    def test_rejected_out_then_import_in_out_still_closes(self):
        # Lượt RA trực tiếp đến trước khi lô nhập kịp có lượt VÀO bị
        # rejected; lô nhập sau đó vẫn phải đóng được lượt, không bị
        # chống trùng theo giờ nuốt mất lượt RA.
        member = self._member_with_plan("0900000231")
        day = self._yesterday()
        early = services.face_scan(self.conn, {
            "external_member_id": member["code"], "attenId": "D2282",
            "occurred_at": f"{day} 12:00:00", "direction": "out"})
        self.assertEqual(early["action"], "rejected")
        summary = services.import_dahahi_records(self.conn, [
            {"personcode": member["code"], "attenTime": f"{day} {clock}",
             "attenId": atten}
            for clock, atten in (("10:00:00", "D2281"),
                                 ("12:00:00", "D2282"))], "DEV1")
        self.assertEqual(
            (summary["checkin"], summary["checkout"]), (1, 1))
        self.assertEqual(self._checkin_counts(), (1, 0))


class TestDayTicketVersion(_Base):
    def setUp(self) -> None:
        super().setUp()
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})

    def test_stale_price_update_blocked(self):
        version = services.list_day_tickets(self.conn)["version"]
        services.update_day_ticket_price(
            self.conn, {"price_vnd": 60000, "expected_version": version})
        with self.assertRaises(services.GymError):
            services.update_day_ticket_price(
                self.conn,
                {"price_vnd": 55000, "expected_version": version})
        self.assertEqual(services.get_day_ticket_price(self.conn), 60000)

    def test_price_update_without_version_still_works(self):
        result = services.update_day_ticket_price(
            self.conn, {"price_vnd": 70000})
        self.assertEqual(result["price_vnd"], 70000)
        self.assertEqual(
            services.list_day_tickets(self.conn)["price_vnd"], 70000)

    def test_sell_with_stale_expected_price_blocked_no_writes(self):
        services.update_day_ticket_price(self.conn, {"price_vnd": 60000})
        with self.assertRaises(services.GymError):
            services.sell_day_ticket(self.conn, {
                "full_name": "Khách Giá Cũ", "phone": "0902000228",
                "method": "cash", "expected_price_vnd": 50000})
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM day_tickets").fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM members"
            " WHERE phone = '0902000228'").fetchone()[0], 0)
        ticket = services.sell_day_ticket(self.conn, {
            "full_name": "Khách Giá Cũ", "phone": "0902000228",
            "method": "cash", "expected_price_vnd": 60000})
        self.assertEqual(ticket["price_vnd"], 60000)

    def test_stale_lead_status_blocked(self):
        ticket = services.sell_day_ticket(self.conn, {
            "full_name": "Khách Chăm Sóc", "phone": "0902000229",
            "method": "cash"})
        lead = services.list_day_tickets(self.conn)["leads"][0]
        services.update_lead_status(
            self.conn, ticket["member_id"],
            {"lead_status": "contacted",
             "expected_version": lead["version"]})
        with self.assertRaises(services.GymError):
            services.update_lead_status(
                self.conn, ticket["member_id"],
                {"lead_status": "not_interested",
                 "expected_version": lead["version"]})
        fresh = services.list_day_tickets(self.conn)["leads"][0]
        self.assertEqual(fresh["lead_status"], "contacted")
        # Lượt nối tiếp của chính lễ tân dùng version mới từ kết quả
        # lượt trước thì vẫn ghi được (chuỗi JS hai lượt liên tiếp).
        result = services.update_lead_status(
            self.conn, ticket["member_id"],
            {"lead_status": "not_interested",
             "expected_version": fresh["version"]})
        self.assertEqual(result["lead_status"], "not_interested")


class TestAuditClosingAtomic(_Base):
    def _denied_count(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs"
            " WHERE action = 'access_denied'").fetchone()[0]

    def test_denied_audit_queued_behind_closing_not_written(self):
        holder = connect(self.db_path)
        holder.execute("BEGIN IMMEDIATE")
        services.set_setting(holder, "shop_closed", "1")
        user = {"id": 1, "username": "admin", "role": "admin"}
        thread = threading.Thread(
            target=server._audit_access_denied,
            args=(user, "/api/users"))
        thread.start()
        time.sleep(0.5)
        holder.commit()
        holder.close()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self._denied_count(), 0)
        # Không tiêu dấu chống spam: mở cửa lại vẫn ghi được.
        services.set_setting(self.conn, "shop_closed", "0")
        self.conn.commit()
        server._audit_access_denied(user, "/api/users")
        self.assertEqual(self._denied_count(), 1)

    def test_denied_audit_spam_across_processes(self):
        user = {"id": 1, "username": "admin", "role": "admin"}
        server._audit_access_denied(user, "/api/users")
        self.assertEqual(self._denied_count(), 1)
        # Tiến trình kia không có dấu chống spam trong bộ nhớ của
        # tiến trình này: nhật ký trong DB phải đỡ được lượt trùng.
        server._DENIED_AUDIT_AT.clear()
        server._audit_access_denied(user, "/api/users")
        self.assertEqual(self._denied_count(), 1)
        # Nhóm đường khác vẫn ghi riêng như cũ.
        server._DENIED_AUDIT_AT.clear()
        server._audit_access_denied(user, "/api/backup")
        self.assertEqual(self._denied_count(), 2)


class TestGuards(_Base):
    def test_two_processes_sell_same_phone_one_ticket(self):
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        payload = {"full_name": "Khách Hai Quầy",
                   "phone": "0902000230", "method": "cash"}
        procs = [self._run_driver("sell", payload) for _ in range(2)]
        results = [self._finish_driver(proc) for proc in procs]
        self.assertEqual(
            sorted(result["ok"] for result in results), [False, True])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM day_tickets").fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM members"
            " WHERE phone = '0902000230'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM payments").fetchone()[0], 1)

    def test_two_processes_wrong_login_counted(self):
        payload = {"username": "admin", "password": "sai228"}
        procs = [self._run_driver("login", payload) for _ in range(4)]
        results = [self._finish_driver(proc) for proc in procs]
        self.assertTrue(all(not result["ok"] for result in results))
        failures, _reported, _cleared = (
            services._db_login_failure_state(
                self.conn, "admin", time.time()))
        self.assertEqual(len(failures), 4)

    def test_cancel_vs_sepay_both_orders(self):
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM", "sepay_token": "tok"})
        # SePay trả trước: hủy vé bị chặn, tiền giữ nguyên một khoản.
        first = services.sell_day_ticket(self.conn, {
            "full_name": "Khách QR Một", "phone": "0902000231",
            "method": "transfer", "paid": False})
        code = services.get_invoice(
            self.conn, first["invoice_id"])["code"]
        services.apply_sepay_webhook(self.conn, {
            "id": "228001", "transferAmount": 50000, "content": code,
            "transaction_date": "2026-12-09 21:00:00"}, "tok")
        with self.assertRaises(services.GymError):
            services.cancel_day_ticket(self.conn, first["id"])
        # Hủy trước: SePay về sau không ghi tiền vào hóa đơn đã hủy.
        second = services.sell_day_ticket(self.conn, {
            "full_name": "Khách QR Hai", "phone": "0902000232",
            "method": "transfer", "paid": False})
        code2 = services.get_invoice(
            self.conn, second["invoice_id"])["code"]
        services.cancel_day_ticket(self.conn, second["id"])
        services.apply_sepay_webhook(self.conn, {
            "id": "228002", "transferAmount": 50000, "content": code2,
            "transaction_date": "2026-12-09 21:05:00"}, "tok")
        payments = self.conn.execute(
            "SELECT invoice_id, amount_vnd FROM payments"
            " ORDER BY id").fetchall()
        self.assertEqual(
            [tuple(row) for row in payments],
            [(first["invoice_id"], 50000)])


if __name__ == "__main__":
    unittest.main()
