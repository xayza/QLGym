"""Vòng 18: rà soát phần vòng 17 (ảnh mặt ra file, poll since_id, sao lưu
xoay vòng, at_risk 14 ngày, direction=checkout tường minh)."""
from __future__ import annotations

import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from app import services
from app.db import auto_backup_db, init_db, persist_face_image
from app.server import QLGymHandler

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def data_uri(mime: str, raw: bytes) -> str:
    return f"data:image/{mime};base64," + base64.b64encode(raw).decode("ascii")


class Audit18Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test18.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 6})
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_sub(self, start_offset_days: int = 0):
        self._phone += 1
        m = services.create_member(
            self.conn, {"full_name": f"Hội Viên {self._phone}", "phone": f"0902000{self._phone:03d}"}
        )
        start = (date.today() + timedelta(days=start_offset_days)).isoformat()
        sub = services.create_subscription(
            self.conn, {"member_id": m["id"], "plan_id": self.plan["id"], "start_date": start}
        )
        return m, sub

    # --- direction tường minh ---
    def test_direction_checkout_without_open_session_does_not_check_in(self) -> None:
        m, _ = self.member_with_sub()
        res = services.face_scan(self.conn, {"external_member_id": m["code"], "direction": "checkout"})
        self.assertNotEqual(res["action"], "checkin")
        self.assertFalse(res["accepted"])
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL", (m["id"],)
        ).fetchone()[0]
        self.assertEqual(open_rows, 0)

    def test_direction_checkin_while_inside_does_not_check_out(self) -> None:
        m, _ = self.member_with_sub()
        self.assertEqual(services.face_scan(self.conn, {"external_member_id": m["code"]})["action"], "checkin")
        self.conn.execute("UPDATE checkins SET checkin_at = datetime('now', '-5 minutes')")
        self.conn.commit()
        res = services.face_scan(self.conn, {"external_member_id": m["code"], "direction": "checkin"})
        self.assertEqual(res["action"], "duplicate")
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL", (m["id"],)
        ).fetchone()[0]
        self.assertEqual(open_rows, 1)

    # --- at_risk ---
    def test_at_risk_excludes_frozen_locked_and_brand_new_subscription(self) -> None:
        frozen, frozen_sub = self.member_with_sub(-30)
        services.freeze_subscription(self.conn, frozen_sub["id"], {"days": 20})
        locked, _ = self.member_with_sub(-30)
        self.conn.execute("UPDATE members SET is_locked = 1 WHERE id = ?", (locked["id"],))
        # Gói mới bắt đầu 5 ngày, lần check-in duy nhất là tập thử 20 ngày trước:
        # chưa đủ 14 ngày của gói hiện tại thì không được liệt kê oan.
        fresh, _ = self.member_with_sub(-5)
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at, source, result) "
            "VALUES (?, datetime('now', '-20 days'), datetime('now', '-20 days', '+1 hour'), 'face', 'accepted')",
            (fresh["id"],),
        )
        absent, _ = self.member_with_sub(-30)
        self.conn.commit()
        ids = {r["id"] for r in services.report_summary(self.conn, "", "")["at_risk"]}
        self.assertNotIn(frozen["id"], ids)
        self.assertNotIn(locked["id"], ids)
        self.assertNotIn(fresh["id"], ids)
        self.assertIn(absent["id"], ids)

    # --- ảnh mặt ra file ---
    def test_persist_face_image_rejects_non_image_and_broken_base64(self) -> None:
        db_dir = Path(self.tmp.name)
        self.assertEqual(persist_face_image(data_uri("svg+xml", b"<svg onload=alert(1)>"), db_dir), "")
        self.assertEqual(persist_face_image(data_uri("png", b"<html><script>alert(1)</script>"), db_dir), "")
        self.assertEqual(persist_face_image("data:image/png;base64,!!!not-base64!!!", db_dir), "")
        faces = db_dir / "faces"
        self.assertFalse(faces.is_dir() and any(faces.iterdir()))

    def test_persist_face_image_uses_real_magic_not_declared_mime(self) -> None:
        db_dir = Path(self.tmp.name)
        url = persist_face_image(data_uri("jpeg", PNG_1PX), db_dir)
        self.assertTrue(url.startswith("/faces/"))
        self.assertTrue(url.endswith(".png"), url)

    def test_persist_face_image_oversize_is_dropped_not_stored_inline(self) -> None:
        db_dir = Path(self.tmp.name)
        big = data_uri("png", PNG_1PX + b"x" * 5_100_000)
        self.assertEqual(persist_face_image(big, db_dir), "")

    # --- sao lưu xoay vòng ---
    def test_auto_backup_prunes_even_when_today_backup_exists(self) -> None:
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        for i in range(1, 6):
            (backups / f"qlgym-2026-01-0{i}.db").write_bytes(b"old")
        (backups / f"qlgym-{date.today().isoformat()}.db").write_bytes(b"today")
        auto_backup_db(self.db_path, keep_days=2)
        remaining = sorted(p.name for p in backups.glob("qlgym-*.db"))
        self.assertEqual(len(remaining), 2)
        self.assertIn(f"qlgym-{date.today().isoformat()}.db", remaining)

    # --- /faces phải đăng nhập ---
    def test_faces_route_requires_login_and_sets_nosniff(self) -> None:
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir()
        (faces / "abc123.png").write_bytes(PNG_1PX)
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.db_path)}):
            server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]

                def request(method, path, body=None, headers=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request(method, path, body=body, headers=headers or {})
                    resp = conn.getresponse()
                    data = resp.read()
                    hdrs = {k.lower(): v for k, v in resp.getheaders()}
                    conn.close()
                    return resp.status, hdrs, data

                status, _, _ = request("GET", "/faces/abc123.png")
                self.assertEqual(status, 401)

                status, _, _ = request("GET", "/faces/../test18.db")
                self.assertIn(status, (401, 404))

                status, hdrs, data = request(
                    "POST",
                    "/api/login",
                    body=json.dumps({"username": "admin", "password": "admin123"}),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 200, data)
                cookie = hdrs.get("set-cookie", "")
                self.assertIn("qlgym_token=", cookie)
                status, hdrs, data = request("GET", "/faces/abc123.png", headers={"Cookie": cookie.split(";")[0]})
                self.assertEqual(status, 200)
                self.assertEqual(data, PNG_1PX)
                self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
