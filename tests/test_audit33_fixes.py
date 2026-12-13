"""Vòng 33: chốt chuỗi 24–33 — hồi quy toàn diện + hành trình lễ tân 1 ngày.

Hành trình đầu-cuối trên DB tạm + server tạm (HTTP thật): đăng nhập, thêm
hội viên ngày khuyến mại tự áp dụng tặng ngày, thu QR giả lập một phần rồi
đủ qua webhook SePay, quét mặt vào/ra, bán nước, gia hạn xếp hàng, bảo lưu
rồi mở (chuỗi xếp hàng dời đi/dời về nguyên trạng), đổi gói trừ giá trị chưa
dùng, chuyển nhượng, hủy gói, chi phí, báo cáo/dashboard đối chiếu khớp
nhau, xuất CSV 4 loại, sao lưu khôi phục thử, đóng cửa khi còn người trong
phòng. Kèm: seed chạy trên DB trống + chạy lại không trùng, và thao tác
thường không bị khóa ghi vòng 32 làm chậm.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from app import server as server_module
from app import services
from app.db import init_db

REPO = Path(__file__).resolve().parent.parent


class JourneyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "journey33.db"
        self.conn = init_db(self.db_path)
        self.conn.close()

    def tearDown(self) -> None:
        server_module._CLOSING.clear()
        self.tmp.cleanup()

    def test_receptionist_day_end_to_end(self) -> None:
        today = services.today()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.QLGymHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        token = None

        def call(method, path, payload=None, headers=None, raw=False):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode() if payload is not None else None,
                method=method,
            )
            req.add_header("Content-Type", "application/json")
            if token:
                req.add_header("Authorization", f"Bearer {token}")
            for key, value in (headers or {}).items():
                req.add_header(key, value)
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    body = resp.read()
                    return resp.status, body if raw else json.loads(body or b"{}")
            except urllib.error.HTTPError as exc:
                body = exc.read()
                return exc.code, body if raw else json.loads(body or b"{}")

        def ok(method, path, payload=None, **kw):
            status, result = call(method, path, payload, **kw)
            self.assertEqual(status, 200, (path, result))
            return result

        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.db_path)}):
            thread.start()
            try:
                token = ok("POST", "/api/login",
                           {"username": "admin", "password": "admin123"})["token"]
                plan1 = ok("POST", "/api/plans", {"price_vnd": 300000, "duration_months": 1})
                plan3 = ok("POST", "/api/plans", {"price_vnd": 800000, "duration_months": 3})
                ok("POST", "/api/promotions", {
                    "name": "Tặng 7 ngày",
                    "start_date": (today - timedelta(days=1)).isoformat(),
                    "end_date": (today + timedelta(days=7)).isoformat(),
                    "benefit_type": "bonus_days", "bonus_days": 7,
                    "applies_to": "new_member",
                })
                ok("PUT", "/api/settings/vietqr", {
                    "bank": "MB", "account": "0123456789",
                    "account_name": "CLUB GYM", "sepay_token": "test-token-33",
                })
                m1 = ok("POST", "/api/members",
                        {"full_name": "Nguyễn Văn A", "phone": "0901000091"})
                m2 = ok("POST", "/api/members",
                        {"full_name": "Trần Thị B", "phone": "0901000092"})

                # Thêm hội viên ngày khuyến mại: không gửi promotion_id thì
                # tự áp dụng tặng 7 ngày, hóa đơn vẫn đủ 300k.
                sub1 = ok("POST", "/api/subscriptions",
                          {"member_id": m1["id"], "plan_id": plan1["id"]})
                self.assertEqual(sub1["bonus_days_applied"], 7)
                expected_end = services.subscription_end(today, 1) + timedelta(days=7)
                self.assertEqual(sub1["end_date"], expected_end.isoformat())
                inv1 = [i for i in ok("GET", "/api/invoices")
                        if i["subscription_id"] == sub1["id"]][0]
                self.assertEqual((inv1["total_vnd"], inv1["debt_vnd"]), (300000, 300000))
                qr = ok("GET", f"/api/vietqr?invoice_id={inv1['id']}&amount=300000")
                self.assertIn(inv1["code"], qr["url"])

                # Thu QR giả lập: một phần rồi đủ qua webhook.
                wh = {"X-Webhook-Token": "test-token-33"}
                ok("POST", "/api/webhooks/sepay", {
                    "id": 33001, "content": f"Thanh toan {inv1['code']}",
                    "transferAmount": 100000, "transferType": "in",
                    "transactionDate": f"{today} 09:00:00"}, headers=wh)
                inv = [i for i in ok("GET", "/api/invoices") if i["id"] == inv1["id"]][0]
                self.assertEqual((inv["paid_vnd"], inv["debt_vnd"], inv["status"]),
                                 (100000, 200000, "partial"))
                ok("POST", "/api/webhooks/sepay", {
                    "id": 33002, "content": f"Thanh toan {inv1['code']}",
                    "transferAmount": 200000, "transferType": "in",
                    "transactionDate": f"{today} 09:05:00"}, headers=wh)
                inv = [i for i in ok("GET", "/api/invoices") if i["id"] == inv1["id"]][0]
                self.assertEqual((inv["paid_vnd"], inv["debt_vnd"], inv["status"]),
                                 (300000, 0, "paid"))

                # Quét mặt vào/ra, dashboard thấy đúng 1 người trong phòng.
                face = ok("POST", "/api/face-events",
                          {"external_member_id": m1["code"], "external_event_id": "j33-in"})
                self.assertEqual(face["action"], "checkin")
                self.assertEqual(ok("GET", "/api/dashboard")["inside_now"], 1)
                face = ok("POST", "/api/face-events", {
                    "external_member_id": m1["code"], "external_event_id": "j33-out",
                    "direction": "checkout"})
                self.assertEqual(face["action"], "checkout")
                self.assertEqual(ok("GET", "/api/dashboard")["inside_now"], 0)

                # Bán nước: tồn kho trừ đúng, doanh thu bán hàng 20k.
                prod = ok("POST", "/api/products",
                          {"name": "Nước suối 500ml", "price_vnd": 10000, "stock": 10})
                sale = ok("POST", "/api/sales", {"product_id": prod["id"],
                          "member_id": m1["id"], "quantity": 2, "method": "cash"})
                self.assertEqual(sale["total_vnd"], 20000)
                self.assertEqual(ok("GET", "/api/products")[0]["stock"], 8)

                # Gia hạn xếp hàng, bảo lưu 10 ngày rồi mở ngay: cả chuỗi
                # dời đi rồi dời về nguyên trạng.
                sub2 = ok("POST", f"/api/subscriptions/{sub1['id']}/renew", {})
                self.assertEqual(sub2["start_date"],
                                 (expected_end + timedelta(days=1)).isoformat())
                ok("POST", f"/api/subscriptions/{sub1['id']}/freeze",
                   {"days": 10, "reason": "đi công tác"})
                subs = {s["id"]: s for s in ok("GET", "/api/subscriptions")}
                self.assertEqual(subs[sub2["id"]]["start_date"],
                                 (expected_end + timedelta(days=11)).isoformat())
                ok("POST", f"/api/subscriptions/{sub1['id']}/resume", {})
                subs = {s["id"]: s for s in ok("GET", "/api/subscriptions")}
                self.assertEqual(subs[sub1["id"]]["end_date"], expected_end.isoformat())
                self.assertEqual(subs[sub2["id"]]["start_date"], sub2["start_date"])
                self.assertEqual(subs[sub2["id"]]["end_date"], sub2["end_date"])

                # Đổi gói cùng ngày đăng ký: trừ đủ 300k chưa dùng, hóa đơn
                # gói 3 tháng còn nợ 500k, chuỗi xếp hàng dời sau gói mới.
                changed = ok("POST", f"/api/subscriptions/{sub1['id']}/change",
                             {"plan_id": plan3["id"]})
                self.assertEqual(changed["start_date"], today.isoformat())
                inv3 = [i for i in ok("GET", "/api/invoices")
                        if i["subscription_id"] == changed["id"]][0]
                self.assertEqual((inv3["total_vnd"], inv3["discount_vnd"], inv3["debt_vnd"]),
                                 (800000, 300000, 500000))
                subs = {s["id"]: s for s in ok("GET", "/api/subscriptions")}
                self.assertEqual(
                    subs[sub2["id"]]["start_date"],
                    (services.parse_date(changed["end_date"]) + timedelta(days=1)).isoformat())

                # Chuyển nhượng sang m2 rồi hủy cả hai gói còn lại: gói xếp
                # hàng chưa trả nên hoàn 0; gói đã đổi hủy thì phần credit
                # 300k đã trả ở gói cũ được hoàn phần chưa dùng (trừ nợ
                # 500k của gói mới), không mất credit.
                transferred = ok("POST", f"/api/subscriptions/{changed['id']}/transfer",
                                 {"to_member_id": m2["id"]})
                self.assertEqual(transferred["member_id"], m2["id"])
                self.assertEqual(ok("POST", f"/api/subscriptions/{sub2['id']}/cancel",
                                    {"reason": "khách đổi ý"})["refund_vnd"], 0)
                changed_total_days = (
                    services.parse_date(changed["end_date"])
                    - services.parse_date(changed["start_date"])).days + 1
                expected_refund = 300000 - (
                    800000 * 2 + changed_total_days) // (
                        2 * changed_total_days)
                self.assertEqual(ok("POST", f"/api/subscriptions/{changed['id']}/cancel",
                                    {"reason": "khách nghỉ"})["refund_vnd"],
                                 expected_refund)
                for member in ok("GET", "/api/members"):
                    self.assertEqual(member["debt_vnd"], 0, member)

                # Chi phí + báo cáo đối chiếu: thu gói 300k - hoàn credit
                # 291.111 + bán hàng 20k - chi 50k = lợi nhuận -21.111,
                # dashboard khớp báo cáo.
                ok("POST", "/api/expenses", {"category": "Điện nước",
                   "amount_vnd": 50000, "spent_on": today.isoformat()})
                report = ok("GET", "/api/reports")
                self.assertEqual(
                    (report["revenue_vnd"], report["membership_revenue_vnd"],
                     report["pos_revenue_vnd"], report["refunds_vnd"],
                     report["expenses_vnd"], report["profit_vnd"]),
                    (320000 - expected_refund, 300000, 20000,
                     expected_refund, 50000,
                     270000 - expected_refund))
                self.assertEqual(sum(p["revenue_vnd"] for p in report["by_plan"]),
                                 300000 - expected_refund)
                self.assertEqual(report["new_members"], 2)
                self.assertEqual(report["checkins"], 1)
                dash = ok("GET", "/api/dashboard")
                self.assertEqual(dash["revenue_today_vnd"], report["revenue_vnd"])
                self.assertEqual(dash["inside_now"], 0)

                # Xuất CSV 4 loại + sao lưu khôi phục thử.
                for kind in ("members", "payments", "checkins", "subscriptions"):
                    status, body = call("GET", f"/api/reports/export?kind={kind}", raw=True)
                    self.assertEqual(status, 200, kind)
                    self.assertTrue(body.startswith(b"\xef\xbb\xbf"), kind)
                status, body = call("GET", "/api/backup", raw=True)
                self.assertEqual(status, 200)
                backup_path = Path(self.tmp.name) / "backup.db"
                backup_path.write_bytes(body)
                restored = sqlite3.connect(backup_path)
                try:
                    self.assertEqual(
                        restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(
                        restored.execute("SELECT COUNT(*) FROM members").fetchone()[0], 2)
                finally:
                    restored.close()

                # Đóng cửa khi còn 1 người trong phòng: check-out hết.
                m3 = ok("POST", "/api/members",
                        {"full_name": "Người Trong Phòng", "phone": "0901000094"})
                ok("POST", "/api/subscriptions",
                   {"member_id": m3["id"], "plan_id": plan1["id"], "promotion_id": None})
                ok("POST", "/api/face-events",
                   {"external_member_id": m3["code"], "external_event_id": "j33-in-3"})
                self.assertEqual(ok("POST", "/api/shutdown", {})["closed"], 1)
            finally:
                thread.join(timeout=5)
                httpd.server_close()
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL").fetchone()[0], 0)
        finally:
            conn.close()


@unittest.skipUnless((Path(__file__).resolve().parent.parent / 'seed_test_members.py').exists(), 'seed mẫu đã gỡ khỏi bản giao khách 2026-12-13')
class SeedAndSpeedTest(unittest.TestCase):
    def test_seed_on_empty_db_and_rerun_no_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "seed.db"
            env = {**os.environ, "QLGYM_DB": str(db_path)}
            for _ in range(2):
                result = subprocess.run(
                    [sys.executable, "seed_test_members.py"], cwd=REPO, env=env,
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
            conn = sqlite3.connect(db_path)
            try:
                counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                          for t in ("members", "plans", "promotions", "subscriptions",
                                    "invoices", "products", "sales")}
            finally:
                conn.close()
            self.assertEqual(counts, {"members": 8, "plans": 4, "promotions": 3,
                                      "subscriptions": 8, "invoices": 8,
                                      "products": 1, "sales": 1})

    def test_common_ops_not_slowed_by_write_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = init_db(Path(tmp) / "speed.db")
            try:
                plan = services.create_plan(conn, {"price_vnd": 300000, "duration_months": 1})
                members = []
                for i in range(50):
                    member = services.create_member(
                        conn, {"full_name": f"HV {i}", "phone": f"091{i:07d}"})
                    services.create_subscription(conn, {
                        "member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None})
                    members.append(member)
                start = time.perf_counter()
                for member in members:
                    services.face_scan(conn, {"external_member_id": member["code"],
                                              "external_event_id": f"s33-{member['id']}"})
                self.assertLess(time.perf_counter() - start, 5.0,
                                "50 lượt quét mặt không được chậm vì khóa ghi")
                start = time.perf_counter()
                for _ in range(10):
                    services.list_members(conn)
                    services.dashboard(conn)
                    services.report_summary(conn)
                self.assertLess(time.perf_counter() - start, 5.0)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
