"""Vòng rà soát 16: mã mặt trùng mã hội viên, hóa đơn gói bắt đầu tương lai,
đăng nhập phân biệt hoa thường, quét mặt gửi lại không có mã sự kiện,
đồng bộ DAHAHI với hội viên đã xóa, khôi phục mã mặt.

Lỗi tái hiện ở đây (test fail khi chưa sửa):
- N1 — update_user kiểm tra độ dài mật khẩu SAU lệnh UPDATE đầu tiên: đổi tên
  + mật khẩu ngắn thì lỗi ném ra nhưng lệnh UPDATE đã chạy (chỉ nhờ rollback
  của API mới không lưu). Thứ tự code phải kiểm tra trước.
- N2 — gắn mã mặt trùng mã hội viên của người khác không bị chặn khi mã hội
  viên đó không còn là mã mặt đang dùng của chủ nó (chủ đã đổi mã mặt khác):
  set_member_face_code / create_member / update_member đều lọt, lần quét sau
  đối chiếu mã hội viên trước nên nhận về chủ mã, không phải người gắn.
- N3 — hóa đơn gói bắt đầu tương lai: due_date = tạo + 7 ngày nên gói bắt đầu
  sau 10 ngày thì hóa đơn hiện "Quá hạn" trước cả khi gói bắt đầu; gia hạn sớm
  cũng vậy (gói mới bắt đầu sau 20 ngày mà hạn thu chỉ 7 ngày).
- N4 — đăng nhập "Admin" không vào được tài khoản "admin" (phân biệt hoa
  thường), nhưng khóa đăng nhập lại tính theo tên viết thường nên 5 lần sai
  với "ADMIN" khóa luôn "admin": hai chỗ không nhất quán.
- N5 — máy quét gửi lại cùng một lượt quét không có external_event_id sau
  30 giây: bị coi là lượt quét mới và check-out oan hội viên vừa check-in
  (cửa sổ trùng 30 giây đã qua, không còn gì để nhận ra đây là gửi lại).
- N6 — khôi phục hội viên đã xóa mà mã mặt của họ đã bị người khác lấy trong
  lúc họ bị xóa: lần quét mã đó nhận về người nào cũng được (LIMIT 1), không
  xác định.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_plan(self, phone: str, face: str | None = None) -> dict:
        member = services.create_member(
            self.conn, {"full_name": "Kiểm Tra", "phone": phone, "face_external_id": face or f"FACE-{phone}"}
        )
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        return member

    def _backdate_checkin_seconds(self, checkin_id: int, seconds: int) -> None:
        utc = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()

    def _local_now(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class UpdateUserOrderTest(_Base):
    """N1: kiểm tra mật khẩu phải chạy TRƯỚC lệnh UPDATE đầu tiên."""

    def test_short_password_leaves_other_fields_untouched(self) -> None:
        user = services.create_user(
            self.conn, {"username": "nv16", "password": "matkhau1", "full_name": "Nhân Viên", "role": "staff"}
        )
        before = dict(self.conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
        with self.assertRaises(services.GymError):
            services.update_user(
                self.conn, user["id"], {"full_name": "Tên Mới", "password": "123"}, user_id=user["id"]
            )
        after = dict(self.conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
        self.assertEqual(after["full_name"], before["full_name"])
        self.assertEqual(after["role"], before["role"])
        self.assertEqual(int(after["session_version"] or 0), int(before["session_version"] or 0))
        self.conn.rollback()


class FaceCodeVsMemberCodeTest(_Base):
    """N2: mã mặt không được trùng mã hội viên của người khác."""

    def _setup_owner_changed_face(self):
        owner = services.create_member(self.conn, {"full_name": "Chủ Mã", "phone": "0900001601"})
        services.set_member_face_code(self.conn, owner["id"], {"external_member_id": "FACE-CHU"})
        return owner

    def test_set_face_code_equal_to_other_member_code_blocked(self) -> None:
        owner = self._setup_owner_changed_face()
        other = services.create_member(self.conn, {"full_name": "Người Khác", "phone": "0900001602"})
        with self.assertRaises(services.GymError):
            services.set_member_face_code(self.conn, other["id"], {"external_member_id": owner["code"]})

    def test_create_member_face_code_equal_to_other_member_code_blocked(self) -> None:
        owner = self._setup_owner_changed_face()
        with self.assertRaises(services.GymError):
            services.create_member(
                self.conn, {"full_name": "Người Mới", "phone": "0900001603", "face_external_id": owner["code"]}
            )

    def test_update_member_face_code_equal_to_other_member_code_blocked(self) -> None:
        owner = self._setup_owner_changed_face()
        other = services.create_member(self.conn, {"full_name": "Người Khác", "phone": "0900001604"})
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, other["id"], {"face_external_id": owner["code"]})

    def test_own_member_code_as_face_code_still_allowed(self) -> None:
        owner = services.create_member(self.conn, {"full_name": "Chủ Mã", "phone": "0900001605"})
        out = services.set_member_face_code(self.conn, owner["id"], {"external_member_id": owner["code"]})
        self.assertEqual(out["id"], owner["id"])


class FutureStartInvoiceTest(_Base):
    """N3: hạn thu hóa đơn không được trước ngày gói bắt đầu."""

    def test_future_start_invoice_due_not_before_start(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Tương Lai", "phone": "0900001611"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        start = date.today() + timedelta(days=10)
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "start_date": start.isoformat(), "promotion_id": None}
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertGreaterEqual(invoice["due_date"], start.isoformat())
        self.assertFalse(invoice["overdue"])

    def test_renewal_invoice_due_not_before_new_start(self) -> None:
        member = self._member_with_plan("0900001612")
        sub = services.list_subscriptions(self.conn, member["id"])[0]
        # Gói cũ còn 20 ngày nữa mới hết: gia hạn tạo gói mới bắt đầu sau đó.
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((date.today() + timedelta(days=20)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        renewed = services.renew_subscription(self.conn, sub["id"], {})
        new_start = renewed["start_date"]
        invoice = [i for i in services.list_invoices(self.conn, member["id"]) if i["subscription_id"] == renewed["id"]][0]
        self.assertGreaterEqual(invoice["due_date"], new_start)


class LoginCaseTest(_Base):
    """N4: tên đăng nhập không phân biệt hoa thường — cả tra cứu lẫn khóa."""

    def setUp(self) -> None:
        super().setUp()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        super().tearDown()

    def test_login_uppercase_username_works(self) -> None:
        data = services.authenticate(self.conn, "Admin", "admin123")
        self.assertEqual(data["username"], "admin")

    def test_create_user_rejects_case_variant_username(self) -> None:
        with self.assertRaises(services.GymError):
            services.create_user(
                self.conn, {"username": "ADMIN", "password": "matkhau1", "full_name": "Trùng", "role": "staff"}
            )

    def test_lockout_counts_case_variants_together(self) -> None:
        for _ in range(5):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "ADMIN", "sai-mat-khau")
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "admin", "admin123")
        self.assertIn("5 phút", str(ctx.exception))


class FaceRetryWithoutEventIdTest(_Base):
    """N5: gửi lại cùng lượt quét (không có mã sự kiện) sau 30 giây."""

    def test_retry_same_scan_after_30s_is_duplicate(self) -> None:
        member = self._member_with_plan("0900001621", face="FACE-RETRY")
        payload = {"external_member_id": "FACE-RETRY", "occurred_at": self._local_now()}
        first = services.face_scan(self.conn, payload)
        self.assertEqual(first["action"], "checkin")
        self._backdate_checkin_seconds(int(first["checkin"]["id"]), 60)
        second = services.face_scan(self.conn, payload)
        self.assertEqual(second["action"], "duplicate")
        row = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?", (int(first["checkin"]["id"]),)
        ).fetchone()
        self.assertIsNone(row["checkout_at"])

    def test_second_scan_with_new_time_still_checkouts(self) -> None:
        member = self._member_with_plan("0900001622", face="FACE-RETRY2")
        payload = {"external_member_id": "FACE-RETRY2", "occurred_at": self._local_now()}
        first = services.face_scan(self.conn, payload)
        self.assertEqual(first["action"], "checkin")
        self._backdate_checkin_seconds(int(first["checkin"]["id"]), 60)
        # Lượt quét thật mới mang giờ xảy ra mới (sau cửa sổ trùng 30 giây),
        # khác giờ gốc nên vẫn check-out bình thường, không bị coi là gửi lại.
        later_time = (datetime.now() + timedelta(seconds=61)).strftime("%Y-%m-%d %H:%M:%S")
        later = {"external_member_id": "FACE-RETRY2", "occurred_at": later_time}
        second = services.face_scan(self.conn, later)
        self.assertEqual(second["action"], "checkout")


class DahahiDeletedMemberTest(_Base):
    """Mục 7: đồng bộ DAHAHI trả lượt quét của hội viên đã xóa mềm."""

    def test_deleted_member_scan_is_rejected_not_matched(self) -> None:
        member = services.create_member(
            self.conn, {"full_name": "Đã Xóa", "phone": "0900001631", "face_external_id": "FACE-DELETED"}
        )
        services.delete_member(self.conn, member["id"])
        result = services.import_dahahi_records(
            self.conn,
            [{"person_id": "FACE-DELETED", "check_time": self._local_now(), "attenId": "DEL-1"}],
            "DAH-1017",
        )
        self.assertGreaterEqual(result["rejected"], 1)
        self.assertEqual(result["checkin"], 0)
        rows = self.conn.execute("SELECT COUNT(*) AS total FROM checkins").fetchone()["total"]
        self.assertEqual(rows, 0)


class RestoreFaceCodeTest(_Base):
    """Mục 8: khôi phục hội viên đã xóa — mã mặt về lại."""

    def test_restore_keeps_face_code(self) -> None:
        member = services.create_member(
            self.conn, {"full_name": "Khôi Phục", "phone": "0900001641", "face_external_id": "FACE-RESTORE"}
        )
        services.delete_member(self.conn, member["id"])
        services.restore_member(self.conn, member["id"])
        found = services.resolve_face_member(self.conn, {"external_member_id": "FACE-RESTORE"})
        self.assertEqual(found["id"], member["id"])

    def test_restore_resets_face_code_when_taken_by_other(self) -> None:
        owner = services.create_member(
            self.conn, {"full_name": "Chủ Cũ", "phone": "0900001642", "face_external_id": "FACE-TAKEN"}
        )
        services.delete_member(self.conn, owner["id"])
        other = services.create_member(self.conn, {"full_name": "Người Lấy", "phone": "0900001643"})
        services.set_member_face_code(self.conn, other["id"], {"external_member_id": "FACE-TAKEN"})
        services.restore_member(self.conn, owner["id"])
        found_taken = services.resolve_face_member(self.conn, {"external_member_id": "FACE-TAKEN"})
        self.assertEqual(found_taken["id"], other["id"])
        found_owner = services.resolve_face_member(self.conn, {"external_member_id": owner["code"]})
        self.assertEqual(found_owner["id"], owner["id"])


if __name__ == "__main__":
    unittest.main()
