"""Vòng rà soát 9 — QLGym.

Các lỗi vòng 9 (viết test fail trước rồi mới sửa):
- E1: form VietQR không bao giờ hiện thông tin đã lưu; bấm Lưu từ form trống
  sẽ XÓA ngân hàng/số tài khoản đã lưu (fillVietqrForm không ai gọi).
- E2: 3 lần quét mặt liên tiếp thì chỉ thông báo lần cuối; các lần trước bị
  mất (pollFaceEvents chỉ hiện events[0], showScanToast ghi đè).
- E3: chuông thông báo không tự làm mới khi app mở lâu (chỉ đổi khi loadAll).
- E4: sửa trùng — hai người cùng mở một hội viên/gói/khuyến mại rồi cùng Lưu,
  người sau ghi đè lặng lẽ, không báo (không có khóa lạc quan).
- E5: đăng nhập sai/khóa sau 5 lần không ghi nhật ký — admin không biết ai
  đang dò mật khẩu.
- E6: mã JS chết sau khi gỡ PT/lớp khỏi giao diện (renderActionList,
  renderPt, renderClasses, previewAvatar và chuỗi hàm PT/lớp đi kèm).
- E7: hội viên đã xóa mềm — doanh thu phải giữ nguyên, tìm kiếm phải loại,
  khôi phục phải trả lại đủ gói/hóa đơn.
- E8: token máy quét mặt — không/sai token phải 401, đúng token mới 200.
- E9: chèn mã SQL qua ô tìm kiếm phải không lọt được dữ liệu.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


def _past_month_start() -> str:
    return (date.today() - timedelta(days=60)).isoformat()


class Audit9Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_expired_paid_plan(self, phone: str) -> dict:
        member = services.create_member(self.conn, {"full_name": "Đã Xóa Test", "phone": phone})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None, "start_date": _past_month_start()},
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 300000, "method": "cash"}, received_by=1
        )
        return member


class SoftDeleteTest(Audit9Base):
    def test_revenue_keeps_deleted_member_payments(self) -> None:
        member = self._member_with_expired_paid_plan("0900000901")
        before = services.report_summary(self.conn, "2000-01-01", "2999-01-01")
        dash_before = services.dashboard(self.conn)
        services.delete_member(self.conn, member["id"], user_id=1)
        after = services.report_summary(self.conn, "2000-01-01", "2999-01-01")
        dash_after = services.dashboard(self.conn)
        self.assertEqual(after["revenue_vnd"], before["revenue_vnd"])
        self.assertEqual(after["revenue_vnd"], 300000)
        self.assertEqual(dash_after["revenue_month_vnd"], dash_before["revenue_month_vnd"])

    def test_deleted_member_hidden_from_search_but_restores_fully(self) -> None:
        member = self._member_with_expired_paid_plan("0900000902")
        services.delete_member(self.conn, member["id"], user_id=1)
        self.assertEqual(services.list_members(self.conn, "Đã Xóa Test"), [])
        self.assertEqual(services.list_members(self.conn, "0900000902"), [])
        restored = services.restore_member(self.conn, member["id"], user_id=1)
        self.assertIsNone(restored["deleted_at"])
        self.assertEqual(len(services.list_subscriptions(self.conn, member["id"])), 1)
        self.assertEqual(len(services.list_invoices(self.conn, member["id"])), 1)
        self.assertEqual(services.list_invoices(self.conn, member["id"])[0]["debt_vnd"], 0)


class OptimisticLockTest(Audit9Base):
    def test_stale_member_update_rejected(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Khóa Lạc Quan", "phone": "0900000903"})
        fresh = services.get_member(self.conn, member["id"])
        services.update_member(
            self.conn, member["id"], {"full_name": "Người Sửa Trước"}, user_id=1
        )
        with self.assertRaises(services.GymError):
            services.update_member(
                self.conn,
                member["id"],
                {"full_name": "Người Sửa Sau", "expected_version": fresh["version"]},
                user_id=1,
            )
        current = services.get_member(self.conn, member["id"])
        services.update_member(
            self.conn,
            member["id"],
            {"full_name": "Người Sửa Sau", "expected_version": current["version"]},
            user_id=1,
        )
        self.assertEqual(services.get_member(self.conn, member["id"])["full_name"], "Người Sửa Sau")

    def test_stale_plan_and_promotion_update_rejected(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        fresh_plan = services.get_plan(self.conn, plan["id"])
        services.update_plan(self.conn, plan["id"], {"price_vnd": 400000})
        with self.assertRaises(services.GymError):
            services.update_plan(
                self.conn, plan["id"], {"price_vnd": 500000, "expected_version": fresh_plan["version"]}
            )
        promo = services.create_promotion(
            self.conn,
            {
                "name": "KM Khóa",
                "start_date": date.today().isoformat(),
                "end_date": (date.today() + timedelta(days=30)).isoformat(),
                "benefit_type": "discount_percent",
                "discount_value": 10,
            },
        )
        fresh_promo = services.get_promotion(self.conn, promo["id"])
        services.update_promotion(self.conn, promo["id"], {"discount_value": 20})
        with self.assertRaises(services.GymError):
            services.update_promotion(
                self.conn,
                promo["id"],
                {"discount_value": 30, "expected_version": fresh_promo["version"]},
            )


class LoginAuditTest(Audit9Base):
    def _make_user(self, username: str) -> None:
        services.create_user(
            self.conn,
            {"username": username, "password": "matkhau123", "full_name": "Nhân Viên Test", "role": "staff"},
            user_id=1,
        )

    def test_failed_logins_are_audited(self) -> None:
        self._make_user("nv_audit9")
        for _ in range(3):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "nv_audit9", "sai_mat_khau")
        rows = services.list_audit_logs(self.conn)
        failed = [r for r in rows if r["action"] == "login_failed"]
        self.assertEqual(len(failed), 3)
        self.assertTrue(all("nv_audit9" in r["detail"] for r in failed))

    def test_lockout_after_five_failures_is_audited(self) -> None:
        self._make_user("nv_lock9")
        for _ in range(5):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "nv_lock9", "sai_mat_khau")
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "nv_lock9", "matkhau123")
        self.assertIn("quá nhiều lần", str(ctx.exception))
        rows = services.list_audit_logs(self.conn)
        locked = [r for r in rows if r["action"] == "login_locked"]
        self.assertEqual(len(locked), 1)
        self.assertIn("nv_lock9", locked[0]["detail"])


class SqlInjectionTest(Audit9Base):
    def test_search_injection_returns_nothing(self) -> None:
        services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0900000904"})
        services.create_member(self.conn, {"full_name": "Trần Thị B", "phone": "0900000905"})
        self.assertEqual(services.list_members(self.conn, "' OR '1'='1"), [])
        self.assertEqual(services.list_members(self.conn, "%"), [])
        self.assertEqual(services.list_checkins(self.conn, "' OR 1=1 --"), [])
        self.assertEqual(services.list_checkins(self.conn, "%"), [])


class FaceTokenServerTest(unittest.TestCase):
    PORT = 8767

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "face.db"
        env = dict(os.environ)
        env["QLGYM_DB"] = str(cls.db_path)
        env["QLGYM_FACE_TOKEN"] = "secret123"
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test token")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def _post_face(self, token: str | None) -> int:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}/api/face-events",
            data=json.dumps({"external_member_id": "FACE-TOKEN-1"}).encode(),
            headers={"Content-Type": "application/json", **({"X-Device-Token": token} if token else {})},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_no_token_rejected(self) -> None:
        self.assertEqual(self._post_face(None), 401)

    def test_wrong_token_rejected(self) -> None:
        self.assertEqual(self._post_face("sai-token"), 401)

    def test_right_token_accepted(self) -> None:
        self.assertEqual(self._post_face("secret123"), 200)


if __name__ == "__main__":
    unittest.main()
