"""Vòng rà soát 162 — phân quyền/tài khoản sâu lần chín.

HJ1 Cảnh báo công nợ lọt cho PT qua điểm danh tay: PT bị chặn mọi
    đường tài chính (debt_vnd về 0 ở danh sách/hồ sơ/tổng quan, chuông
    PT không có mục công nợ, nút Thu nợ ẩn với PT) nhưng POST
    /api/checkins — đường ghi duy nhất PT được dùng — trả
    ``warning: "Hội viên còn nợ 300.000đ"`` nguyên văn, lộ đúng số
    nợ của hội viên.
HJ2 Cảnh báo công nợ lọt cho máy quét qua quét mặt: face_scan gắn
    cảnh báo nợ vào message "Check-in thành công · Hội viên còn nợ
    ..." trong khi máy quét chỉ được nhận id/mã/tên/ảnh/trạng thái
    (server đã lược member về 5 trường nhưng bỏ sót message).
    Sửa: check_in/face_scan nhận for_role, chỉ gắn cảnh báo nợ khi
    vai trò được xem tài chính (admin/nhân viên); PT/máy quét thì
    không có warning/message nợ, lượt điểm danh vẫn ghi bình thường.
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit162.db"
        self.conn = init_db(self.path)
        self.plan = services.create_plan(self.conn, {
            "duration_months": 1, "price_vnd": 300000})
        self.member = services.create_member(self.conn, {
            "full_name": "Member162", "phone": "0900016201"})
        # Đăng ký không thu tiền ngay: hóa đơn còn nợ đủ 300.000đ.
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


class DebtWarningRoleTest(_Base):
    """HJ1/HJ2: cảnh báo nợ chỉ hiện với vai trò được xem tài chính."""

    def test_checkin_trainer_no_debt_warning(self):
        result = services.check_in(self.conn, {
            "member_id": self.member["id"], "source": "manual"},
            for_role="trainer")
        self.assertNotIn("warning", result)
        self.assertNotIn("300", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["result"], "accepted")

    def test_checkin_staff_and_admin_keep_warning(self):
        # SĐT phải khác nhau chắc chắn theo từng vai trò: hash(role)
        # ngẫu nhiên theo tiến trình Python nên hai vai trò có thể
        # cùng rơi vào một số điện thoại rồi lỗi trùng SĐT (flake
        # ~3% mỗi lượt chạy toàn bộ, không liên quan tới code app).
        for index, role in enumerate(("staff", "admin", "")):
            with self.subTest(role=role):
                member = services.create_member(self.conn, {
                    "full_name": f"Member162 {role or 'none'}",
                    "phone": f"09000162{10 + index:02d}"})
                services.create_subscription(self.conn, {
                    "member_id": member["id"], "plan_id": self.plan["id"],
                    "start_date": (
                        TODAY - timedelta(days=3)).isoformat()})
                result = services.check_in(self.conn, {
                    "member_id": member["id"], "source": "manual"},
                    for_role=role)
                self.assertIn("warning", result, result)
                self.assertIn("300.000", result["warning"])

    def test_face_scan_device_no_debt_in_message(self):
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"]},
            for_role="device")
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["action"], "checkin")
        self.assertEqual(result["message"], "Check-in thành công")
        self.assertNotIn("warning", result["checkin"])
        self.assertNotIn("300", result["message"])
        # Member đầy đủ ở tầng service được server lược về 5 trường
        # (id/code/full_name/avatar_path/status) trước khi trả cho máy
        # quét — test HTTP dưới đây khóa lại đúng hợp đồng đó.

    def test_face_scan_staff_keeps_debt_message(self):
        result = services.face_scan(self.conn, {
            "external_member_id": self.member["code"]},
            for_role="staff")
        self.assertTrue(result["accepted"], result)
        self.assertIn("300.000", result["message"])
        self.assertIn("warning", result["checkin"])


class DebtWarningHttpTest(_Base):
    """HJ1/HJ2 qua HTTP thật: PT điểm danh tay và máy quét không token."""

    def _login(self, port, username, password):
        conn = http.client.HTTPConnection(
            "127.0.0.1", port, timeout=10)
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

    def _request(self, port, method, path, token=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", port, timeout=10)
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

    def test_trainer_manual_checkin_http_no_warning(self):
        services.create_user(self.conn, {
            "username": "pt162", "password": "secret1",
            "full_name": "PT", "role": "trainer"}, user_id=1)
        services.create_user(self.conn, {
            "username": "nv162", "password": "secret1",
            "full_name": "NV", "role": "staff"}, user_id=1)
        self.conn.close()
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.path)}):
            httpd = server.ThreadingHTTPServer(
                ("127.0.0.1", 0), server.QLGymHandler)
            thread = threading.Thread(
                target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                pt_token = self._login(port, "pt162", "secret1")
                status, result = self._request(
                    port, "POST", "/api/checkins", pt_token,
                    {"member_id": self.member["id"], "source": "manual"})
                self.assertEqual(status, 200, result)
                self.assertNotIn("warning", result)
                self.assertNotIn("300", json.dumps(
                    result, ensure_ascii=False))
                # Nhân viên cùng lượt quét sau (đã check-out tay trước
                # bằng tài khoản PT để mở lượt mới) vẫn thấy cảnh báo.
                staff_token = self._login(port, "nv162", "secret1")
                status, _ = self._request(
                    port, "POST",
                    f"/api/checkins/{result['id']}/checkout",
                    staff_token, {})
                self.assertEqual(status, 200)
                status, result2 = self._request(
                    port, "POST", "/api/checkins", staff_token,
                    {"member_id": self.member["id"], "source": "manual"})
                self.assertEqual(status, 200, result2)
                self.assertIn("300.000", result2.get("warning", ""))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_device_face_scan_http_no_debt_message(self):
        self.conn.close()
        with mock.patch.dict(os.environ, {
                "QLGYM_DB": str(self.path),
                "QLGYM_FACE_TOKEN": ""}):
            httpd = server.ThreadingHTTPServer(
                ("127.0.0.1", 0), server.QLGymHandler)
            thread = threading.Thread(
                target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                status, result = self._request(
                    port, "POST", "/api/face-events", None,
                    {"external_member_id": self.member["code"]})
                self.assertEqual(status, 200, result)
                self.assertEqual(
                    result["message"], "Check-in thành công")
                self.assertNotIn("300", json.dumps(
                    result, ensure_ascii=False))
                self.assertEqual(
                    set(result["member"].keys()),
                    {"id", "code", "full_name", "avatar_path", "status"})
            finally:
                httpd.shutdown()
                httpd.server_close()
