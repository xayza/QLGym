"""Vong 222 — phan quyen sau lan 15 (89/100 chuoi 134-233).

A Audit trai quyen: PATCH ghi vao duong cam (cai dat/xoa phieu/PT ghi
  moi duong) tra 405 khong dau vet; PT GET shutdown/dahahi sync/import
  404 khong dau vet; PT PUT settings ghi access_denied thay vi
  settings_change_denied nhu nhan vien.
B Audit khuyen mai: tao/sua/xoa chi ghi ten, doi giam 10% -> 90%,
  han/suat/gói/bat-tat khong thay trong nhat ky.
C Audit thao tac nhay cam khac: khoa/mo hoi vien + doi ma mat qua
  update_member, hoa hong PT tao/xoa, gia buoi PT, doi ho ten tai
  khoan deu khong co co trong chi tiet nhat ky.
D Vai tro la tuong minh o tang service fail-open: strip/chuong/
  VietQR/DAHAHI/canh bao no coi nhu nhan vien.
E JS: chuong PT khong loc kind debt/stock cu, applyRoleVisibility
  mac dinh staff, showPage khong chan trang cam theo vai tro.
F Dashboard PT lo ngay sinh nhat du birth_date ho so da che.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit222.db"
        self.conn = init_db(self.path)
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        self.member = services.create_member(self.conn, {
            "full_name": "Member222", "phone": "0900022201",
            "address": "Dia chi rieng", "note": "ghi chu rieng"})
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": self.plan["id"],
            "start_date": (
                services.today() - timedelta(days=3)).isoformat()})
        services.create_user(self.conn, {
            "username": "pt222", "password": "secret1",
            "full_name": "PT", "role": "trainer"}, user_id=1)
        services.create_user(self.conn, {
            "username": "nv222", "password": "secret1",
            "full_name": "NV", "role": "staff"}, user_id=1)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def audit_details(self, action: str) -> list[str]:
        return [row[0] for row in self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = ? ORDER BY id",
            (action,))]


class PromotionAuditTest(_Base):
    def test_promotion_audit_shows_benefit_and_changes(self) -> None:
        promo = services.create_promotion(self.conn, {
            "name": "Promo222",
            "start_date": services.today().isoformat(),
            "end_date": (services.today() + timedelta(days=30)).isoformat(),
            "benefit_type": "discount_percent", "discount_value": 10,
            "applies_to": "all", "usage_limit": 5}, user_id=2)
        services.update_promotion(
            self.conn, promo["id"], {"discount_value": 90}, user_id=2)
        services.delete_promotion(self.conn, promo["id"], user_id=2)
        created = self.audit_details("create_promotion")[-1]
        updated = self.audit_details("update_promotion")[-1]
        deleted = self.audit_details("delete_promotion")[-1]
        self.assertIn("10%", created)
        self.assertIn("90%", updated)
        self.assertIn("10%", updated)
        self.assertIn("90%", deleted)


class SensitiveAuditDetailTest(_Base):
    def test_member_lock_and_face_code_flagged(self) -> None:
        services.update_member(
            self.conn, self.member["id"], {"is_locked": True}, user_id=2)
        services.update_member(self.conn, self.member["id"], {
            "is_locked": False, "face_external_id": "FACE222NEW"},
            user_id=2)
        details = self.audit_details("update_member")
        self.assertIn("khóa", details[-2].lower())
        self.assertIn("mở khóa", details[-1].lower())
        self.assertIn("FACE222NEW", details[-1])

    def test_trainer_pt_and_user_audit_details(self) -> None:
        trainer = services.create_trainer(self.conn, {
            "full_name": "Trainer222", "commission_percent": 50},
            user_id=2)
        trainer2 = services.create_trainer(self.conn, {
            "full_name": "Trainer222b", "commission_percent": 40},
            user_id=2)
        services.create_pt_session(self.conn, {
            "trainer_id": trainer2["id"], "member_id": self.member["id"],
            "scheduled_at": (
                services.today() + timedelta(days=1)).isoformat()
                + " 10:00:00",
            "price_vnd": 500000}, user_id=2)
        services.delete_trainer(self.conn, trainer["id"], user_id=2)
        self.assertIn("50%", self.audit_details("create_trainer")[0])
        self.assertIn("Trainer222", self.audit_details("delete_trainer")[-1])
        self.assertIn("50%", self.audit_details("delete_trainer")[-1])
        self.assertIn(
            "500.000", self.audit_details("create_pt_session")[-1])
        nv = [u for u in services.list_users(self.conn)
              if u["username"] == "nv222"][0]
        services.update_user(
            self.conn, nv["id"], {"full_name": "NV Renamed"}, user_id=1)
        self.assertIn(
            "đổi họ tên", self.audit_details("update_user")[-1].lower())


class UnknownRoleFailClosedTest(_Base):
    def test_unknown_role_treated_as_trainer(self) -> None:
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "GYM OWNER"}, user_id=1)
        services.update_dahahi_settings(self.conn, {
            "enabled": True, "domain": "https://scanner.local",
            "app_key": "APPKEY222", "secret_key": "SECRET222",
            "device_code": "DEV222", "poll_minutes": 10}, user_id=1)
        for role in ("manager", "pt", "nhan-vien"):
            with self.subTest(role=role):
                members = services.strip_member_list_financials(
                    services.list_members(self.conn), role)
                self.assertEqual(members[0]["debt_vnd"], 0)
                self.assertEqual(members[0]["address"], "")
                kinds = [item["kind"] for item in
                         services.get_notifications(self.conn, role)]
                self.assertNotIn("debt", kinds)
                self.assertNotIn("stock", kinds)
                self.assertEqual(services.get_vietqr_settings(
                    self.conn, for_role=role)["account"], "")
                dahahi = services.get_dahahi_settings(
                    self.conn, for_role=role)
                self.assertEqual(dahahi["device_code"], "")
                self.assertEqual(dahahi["app_key"], "")

    def test_known_roles_and_internal_unchanged(self) -> None:
        self.assertGreater(services.strip_member_list_financials(
            services.list_members(self.conn), "staff")[0]["debt_vnd"], 0)
        self.assertGreater(services.strip_member_list_financials(
            services.list_members(self.conn), "")[0]["debt_vnd"], 0)
        self.assertIn("debt", [item["kind"] for item in
                                services.get_notifications(self.conn, "")])

    def test_dashboard_birthday_hidden_for_trainer(self) -> None:
        tomorrow = services.today() + timedelta(days=1)
        born = tomorrow.replace(year=tomorrow.year - 30)
        services.update_member(self.conn, self.member["id"], {
            "birth_date": born.isoformat()}, user_id=1)
        staff = services.strip_dashboard_financials(
            services.dashboard(self.conn), "staff")
        trainer = services.strip_dashboard_financials(
            services.dashboard(self.conn), "trainer")
        self.assertTrue(staff["birthdays"])
        self.assertTrue(staff["birthdays"][0]["birthday"])
        self.assertTrue(trainer["birthdays"])
        self.assertFalse(trainer["birthdays"][0].get("birthday"))


class DeniedAuditHttpTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.conn.close()
        server._DENIED_AUDIT_AT.clear()
        self._env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.path)})
        self._env.start()
        self.httpd = server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.QLGymHandler)
        threading.Thread(
            target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._env.stop()
        server._DENIED_AUDIT_AT.clear()
        self.tmp.cleanup()

    def req(self, method, path, token=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path,
                     body=json.dumps(body or {}).encode(),
                     headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, json.loads(raw) if raw else {}

    def login(self, username, password="secret1"):
        status, data = self.req("POST", "/api/login", body={
            "username": username, "password": password})
        self.assertEqual(status, 200, data)
        return data["token"]

    def test_patch_and_get_denied_audited(self) -> None:
        pt = self.login("pt222")
        nv = self.login("nv222")
        adm = self.login("admin", "admin123")
        cases = [
            ("PATCH", "/api/settings/vietqr", nv, 405),
            ("PATCH", "/api/payments/1", nv, 405),
            ("PATCH", "/api/sales/1", nv, 405),
            ("PATCH", "/api/members", pt, 405),
            ("PATCH", "/api/shutdown", pt, 405),
            ("PATCH", "/api/dahahi/sync", pt, 405),
            ("PUT", "/api/settings/dahahi", pt, 401),
            ("GET", "/api/shutdown", pt, 404),
            ("GET", "/api/dahahi/sync", pt, 404),
            ("GET", "/api/dahahi/import", pt, 404),
            # Guard: duong vai tro duoc phep chi sai phuong thuc /
            # admin thi khong ghi audit trai quyen.
            ("PATCH", "/api/members", nv, 405),
            ("PATCH", "/api/users", adm, 405),
            ("HEAD", "/api/settings/vietqr", nv, 405),
        ]
        for method, path, token, expected in cases:
            with self.subTest(method=method, path=path):
                status, _ = self.req(method, path, token, {})
                self.assertEqual(status, expected)
        status, rows = self.req(
            "GET", "/api/audit-logs?limit=1000", adm)
        self.assertEqual(status, 200)
        denied = [(row["action"], row["detail"]) for row in rows
                  if "denied" in row["action"]]
        joined = " | ".join(f"{a}:{d}" for a, d in denied)
        for bucket in ("/api/settings/vietqr", "/api/payments",
                       "/api/sales", "/api/members", "/api/shutdown",
                       "/api/dahahi/sync", "/api/dahahi/import"):
            self.assertIn(bucket, joined)
        self.assertTrue(any(
            action == "settings_change_denied"
            and "pt222" in detail for action, detail in denied), denied)
        self.assertFalse(any(
            "nv222" in detail and "/api/members" in detail
            for _, detail in denied), denied)
        self.assertFalse(any(
            "admin" in detail for _, detail in denied), denied)


if __name__ == "__main__":
    unittest.main()
