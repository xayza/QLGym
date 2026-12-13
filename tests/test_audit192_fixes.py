"""Vong ra soat 192 — phan quyen/tai khoan sau lan 11 (59/100 chuoi 134–233).

R1 Canh bao cong no lot qua diem danh tay/quet mat khi for_role mang
    dau to hop: check_in (app/services.py:5915) so vai tro bang
    _variant_key — NFKC gop "tra\\u0301iner" thanh "tráiner" nen !=
    "trainer", warning "Hoi vien con no 300.000d" lot cho PT; tuong tu
    "devi\\u0301ce" != "device" lot cho may quet, va face_scan ghep
    warning vao message. Nay dung _canonical_word (NFD bo dau to hop
    truoc khi casefold, tach tu _canonical_role) cho ca "trainer" va
    "device". Qua HTTP khong lot vi get_token_user da canonical vai
    tro — day la lop phong thu cho moi duong loc nhan vai tro chua
    canonical nhu vong 177 W3.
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

TODAY = services.today()
NFD_TRAINER = "tra\u0301iner"
NFD_DEVICE = "devi\u0301ce"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit192.db"
        self.conn = init_db(self.path)
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        self.member = services.create_member(self.conn, {
            "full_name": "Member192", "phone": "0900019201"})
        services.create_subscription(self.conn, {
            "member_id": self.member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        self.assertEqual(
            services.get_member(self.conn, self.member["id"])["debt_vnd"],
            300000)

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _debt_member(self, suffix: str) -> dict:
        member = services.create_member(self.conn, {
            "full_name": f"Member192 {suffix}",
            "phone": f"09000192{suffix}"})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan["id"],
            "start_date": (TODAY - timedelta(days=3)).isoformat()})
        return member


class CanonicalWordTest(_Base):
    def test_canonical_word_strips_combining_marks(self):
        self.assertEqual(services._canonical_word(NFD_TRAINER), "trainer")
        self.assertEqual(services._canonical_word("ＴＲＡＩＮＥＲ"), "trainer")
        self.assertEqual(services._canonical_word(NFD_DEVICE), "device")
        self.assertEqual(services._canonical_word("ADMIN"), "admin")
        self.assertEqual(services._canonical_word("  staff  "), "staff")

    def test_canonical_role_unchanged(self):
        self.assertEqual(services._canonical_role(NFD_TRAINER), "trainer")
        self.assertEqual(services._canonical_role("ＴＲＡＩＮＥＲ"), "trainer")
        self.assertEqual(services._canonical_role("device"), "")
        self.assertEqual(services._canonical_role("superadmin"), "")


class CheckinDebtWarningVariantTest(_Base):
    def test_checkin_nfd_trainer_no_warning(self):
        member = self._debt_member("11")
        result = services.check_in(
            self.conn, {"member_id": member["id"], "source": "manual"},
            for_role=NFD_TRAINER)
        self.assertNotIn("warning", result)
        self.assertNotIn("300", json.dumps(result, ensure_ascii=False))

    def test_checkin_nfd_device_no_warning(self):
        member = self._debt_member("12")
        result = services.check_in(
            self.conn, {"member_id": member["id"], "source": "manual"},
            for_role=NFD_DEVICE)
        self.assertNotIn("warning", result)
        self.assertNotIn("300", json.dumps(result, ensure_ascii=False))

    def test_checkin_fullwidth_trainer_no_warning(self):
        member = self._debt_member("13")
        result = services.check_in(
            self.conn, {"member_id": member["id"], "source": "manual"},
            for_role="ＴＲＡＩＮＥＲ")
        self.assertNotIn("warning", result)

    def test_checkin_staff_admin_keep_warning(self):
        for index, role in enumerate(("staff", "admin", "")):
            with self.subTest(role=role):
                member = self._debt_member(f"2{index}")
                result = services.check_in(
                    self.conn, {"member_id": member["id"],
                                "source": "manual"},
                    for_role=role)
                self.assertIn("warning", result, result)
                self.assertIn("300.000", result["warning"])


class FaceScanDebtWarningVariantTest(_Base):
    def test_face_scan_nfd_trainer_no_debt_message(self):
        result = services.face_scan(
            self.conn, {"external_member_id": self.member["code"]},
            for_role=NFD_TRAINER)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["message"], "Check-in thành công")
        self.assertNotIn("warning", result["checkin"])
        self.assertNotIn("300", result["message"])

    def test_face_scan_nfd_device_no_debt_message(self):
        member = self._debt_member("31")
        result = services.face_scan(
            self.conn, {"external_member_id": member["code"]},
            for_role=NFD_DEVICE)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["message"], "Check-in thành công")
        self.assertNotIn("warning", result["checkin"])

    def test_face_scan_staff_keeps_debt_message(self):
        member = self._debt_member("32")
        result = services.face_scan(
            self.conn, {"external_member_id": member["code"]},
            for_role="staff")
        self.assertTrue(result["accepted"], result)
        self.assertIn("300.000", result["message"])
        self.assertIn("warning", result["checkin"])


class NfdRoleGuardTest(_Base):
    def test_notifications_and_strips_nfd_trainer(self):
        notes = services.get_notifications(self.conn, NFD_TRAINER)
        self.assertFalse({"debt", "stock"} & {n["kind"] for n in notes})
        rows = services.strip_member_list_financials(
            services.list_members(self.conn), NFD_TRAINER)
        self.assertTrue(all(x["debt_vnd"] == 0 for x in rows))
        dash = services.strip_dashboard_financials(
            services.dashboard(self.conn), NFD_TRAINER)
        self.assertEqual(dash["revenue_month_vnd"], 0)
        self.assertEqual(dash["low_stock_products"], [])
        settings = services.get_dahahi_settings(
            self.conn, for_role=NFD_TRAINER)
        self.assertEqual(settings["device_code"], "")
        self.assertEqual(settings["app_key"], "")


class DebtWarningHttpTest(_Base):
    """Khoa lai qua HTTP: PT diem danh tay khong thay canh bao no."""

    def _login(self, port, username, password):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/login",
                     body=json.dumps({
                         "username": username,
                         "password": password}).encode(),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        self.assertEqual(resp.status, 200, raw)
        return json.loads(raw)["token"]

    def _request(self, port, method, path, token, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path,
                     body=json.dumps(body or {}).encode(), headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, json.loads(raw) if raw else {}

    def test_trainer_manual_checkin_http_no_warning(self):
        services.create_user(self.conn, {
            "username": "pt192", "password": "secret1",
            "full_name": "PT", "role": "trainer"}, user_id=1)
        self.conn.close()
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.path)}):
            httpd = server.ThreadingHTTPServer(
                ("127.0.0.1", 0), server.QLGymHandler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                port = httpd.server_address[1]
                token = self._login(port, "pt192", "secret1")
                status, result = self._request(
                    port, "POST", "/api/checkins", token,
                    {"member_id": self.member["id"], "source": "manual"})
                self.assertEqual(status, 200, result)
                self.assertNotIn("warning", result)
                self.assertNotIn("300", json.dumps(
                    result, ensure_ascii=False))
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
