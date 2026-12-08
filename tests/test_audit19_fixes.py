"""Vòng 19: tác dụng phụ của 5 bản sửa vòng 18 (cookie /faces, since_id,
sao lưu xoay vòng, at_risk sau bảo lưu, direction)."""
from __future__ import annotations

import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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


class Audit19Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test19.db"
        self.conn = init_db(self.db_path)
        self.plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 6})
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_sub(self, start_offset_days: int = 0):
        self._phone += 1
        m = services.create_member(
            self.conn, {"full_name": f"Hội Viên {self._phone}", "phone": f"0904000{self._phone:03d}"}
        )
        start = (date.today() + timedelta(days=start_offset_days)).isoformat()
        sub = services.create_subscription(
            self.conn, {"member_id": m["id"], "plan_id": self.plan["id"], "start_date": start}
        )
        return m, sub

    # --- since_id: hơn 50 sự kiện mới không được mất đoạn giữa ---
    def test_since_id_returns_oldest_fresh_first_so_nothing_is_skipped(self) -> None:
        for i in range(60):
            self.conn.execute(
                "INSERT INTO face_events(external_member_id, result) VALUES (?, 'rejected')", (f"X{i}",)
            )
        self.conn.commit()
        first = services.list_face_events(self.conn, since_id=5)
        self.assertEqual([e["id"] for e in first], list(range(6, 56)))
        rest = services.list_face_events(self.conn, since_id=first[-1]["id"])
        self.assertEqual([e["id"] for e in rest], list(range(56, 61)))

    # --- sao lưu: file tên lạ không bị xóa và không đẩy bản hôm nay ra ---
    def test_backup_prune_ignores_non_dated_files(self) -> None:
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        for name in ("qlgym-2026-01-01.db", "qlgym-2026-01-02.db", "qlgym-manual-keep.db", "qlgym-zzz.db"):
            (backups / name).write_bytes(b"x")
        auto_backup_db(self.db_path, keep_days=2)
        remaining = sorted(p.name for p in backups.glob("*.db"))
        self.assertIn("qlgym-manual-keep.db", remaining)
        self.assertIn("qlgym-zzz.db", remaining)
        self.assertIn(f"qlgym-{date.today().isoformat()}.db", remaining)
        self.assertIn("qlgym-2026-01-02.db", remaining)
        self.assertNotIn("qlgym-2026-01-01.db", remaining)

    # --- at_risk: vừa mở bảo lưu dài hôm qua chưa phải nghỉ 14 ngày ---
    def test_at_risk_counts_absence_net_of_freeze_window(self) -> None:
        resumed, sub = self.member_with_sub(-60)
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at, result) "
            "VALUES (?, datetime('now', '-40 days'), datetime('now', '-40 days', '+1 hour'), 'accepted')",
            (resumed["id"],),
        )
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE id = ?",
            (
                (date.today() - timedelta(days=39)).isoformat(),
                (date.today() - timedelta(days=1)).isoformat(),
                sub["id"],
            ),
        )
        # Bảo lưu ngắn gần đây nhưng vắng mặt dài trước đó: vẫn phải liệt kê.
        absent, sub2 = self.member_with_sub(-60)
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at, result) "
            "VALUES (?, datetime('now', '-40 days'), datetime('now', '-40 days', '+1 hour'), 'accepted')",
            (absent["id"],),
        )
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE id = ?",
            (
                (date.today() - timedelta(days=6)).isoformat(),
                (date.today() - timedelta(days=5)).isoformat(),
                sub2["id"],
            ),
        )
        self.conn.commit()
        ids = {r["id"] for r in services.report_summary(self.conn, "", "")["at_risk"]}
        self.assertNotIn(resumed["id"], ids)
        self.assertIn(absent["id"], ids)

    # --- direction: hoa/thừa khoảng trắng vẫn hiểu, chuỗi lạ quét thường ---
    def test_direction_case_and_whitespace(self) -> None:
        m, _ = self.member_with_sub()
        res = services.face_scan(self.conn, {"external_member_id": m["code"]})
        self.assertEqual(res["action"], "checkin")
        res = services.face_scan(
            self.conn, {"external_member_id": m["code"], "direction": "  CHECKOUT "}
        )
        self.assertEqual(res["action"], "checkout")

    # --- persist_face_image: đúng ngưỡng 5MB và ghi song song cùng ảnh ---
    def test_persist_face_image_at_size_limit_and_concurrent(self) -> None:
        raw = b"\xff\xd8\xff" + b"x" * (5_000_000 - 3)
        uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
        db_dir = Path(self.tmp.name)
        with ThreadPoolExecutor(max_workers=8) as pool:
            urls = list(pool.map(lambda _: persist_face_image(uri, db_dir), range(8)))
        self.assertEqual(len(set(urls)), 1)
        saved = db_dir / "faces" / Path(urls[0]).name
        self.assertEqual(saved.stat().st_size, 5_000_000)

    # --- cookie /faces: cookie cũ hỏng không chặn gắn cookie mới ---
    def test_stale_cookie_is_replaced_and_logout_kills_faces_access(self) -> None:
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir()
        (faces / "abc123.png").write_bytes(PNG_1PX)
        services.create_user(
            self.conn,
            {"username": "pt19", "password": "pt123456", "full_name": "PT 19", "role": "trainer"},
        )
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

                # Logo trang đăng nhập xem được khi chưa đăng nhập.
                status, _, _ = request("GET", "/logo-light.png")
                self.assertEqual(status, 200)

                status, hdrs, data = request(
                    "POST",
                    "/api/login",
                    body=json.dumps({"username": "admin", "password": "admin123"}),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 200, data)
                token = json.loads(data)["token"]
                cookie = hdrs.get("set-cookie", "")
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Lax", cookie)
                self.assertIn("Path=/", cookie)

                # Phiên localStorage + cookie cũ hỏng: API phải gắn lại cookie đúng.
                status, hdrs, _ = request(
                    "GET",
                    "/api/dashboard",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Cookie": "qlgym_token=stale-invalid",
                    },
                )
                self.assertEqual(status, 200)
                self.assertIn(f"qlgym_token={token}", hdrs.get("set-cookie", ""))

                # Bearer hỏng không được ghi đè cookie đang tốt.
                status, hdrs, _ = request(
                    "GET",
                    "/api/dashboard",
                    headers={
                        "Authorization": "Bearer invalid-token",
                        "Cookie": f"qlgym_token={token}",
                    },
                )
                self.assertEqual(status, 401)
                self.assertNotIn("invalid-token", hdrs.get("set-cookie", ""))

                # PT xem được ảnh mặt (điểm danh) nhưng không gọi được health/optimize.
                status, _, data = request(
                    "POST",
                    "/api/login",
                    body=json.dumps({"username": "pt19", "password": "pt123456"}),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 200, data)
                pt_token = json.loads(data)["token"]
                status, _, _ = request(
                    "GET", "/faces/abc123.png", headers={"Authorization": f"Bearer {pt_token}"}
                )
                self.assertEqual(status, 200)
                status, _, _ = request(
                    "GET", "/api/data/health", headers={"Authorization": f"Bearer {pt_token}"}
                )
                self.assertEqual(status, 401)
                status, _, _ = request(
                    "POST", "/api/data/optimize", headers={"Authorization": f"Bearer {pt_token}"}
                )
                self.assertEqual(status, 401)

                # Đăng xuất xong cookie cũ không xem được ảnh nữa.
                status, hdrs, _ = request(
                    "POST", "/api/logout", headers={"Authorization": f"Bearer {token}"}
                )
                self.assertEqual(status, 200)
                self.assertIn("Max-Age=0", hdrs.get("set-cookie", ""))
                status, _, _ = request(
                    "GET", "/faces/abc123.png", headers={"Cookie": f"qlgym_token={token}"}
                )
                self.assertEqual(status, 401)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
