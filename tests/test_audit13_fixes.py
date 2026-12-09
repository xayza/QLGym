"""Vòng rà soát 13: tương thích ghi chú SePay cũ + webhook + khóa đăng nhập + nửa đêm.

Lỗi tái hiện ở đây (test fail khi chưa sửa):
- J1 — Ghi chú SePay đổi định dạng ở vòng 12 (I2): khoản ghi TRƯỚC vòng 12
  bằng ghi chú cũ ("SePay" trần, không mã, không thời điểm) thì đường hỏi
  SePay và webhook KHÔNG nhận ra là đã ghi khi SePay trả lại giao dịch đó
  kèm thời điểm chuyển — ghi trùng lần nữa, sổ thu thừa tiền.
- J2 — Tiền SePay tự động về không ghi vào nhật ký thao tác: record_payment
  chỉ audit khi có received_by, mà 2 đường SePay không truyền ai cả.
- J3 — Webhook SePay nhận danh sách (JSON array) thì vỡ 500
  ("'list' object has no attribute 'get'") thay vì xử lý từng giao dịch;
  trong danh sách, 2 lần chuyển cùng số tiền không mã/không ngày thì lần 2
  bị tính trùng (đường polling đã có cách đếm ở vòng 12, webhook chưa có).
- J4 — Khóa đăng nhập: hết 5 phút khóa tự mở nhưng cờ đã-báo-khóa không xóa
  nên lần khóa sau không ghi nhật ký nữa; lúc khóa được mở (đăng nhập lại
  thành công) cũng không có mục nhật ký nào.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def _member_with_plan(self, phone: str) -> dict:
        member = services.create_member(
            self.conn, {"full_name": "Nửa Đêm", "phone": phone, "face_external_id": f"FACE-{phone}"}
        )
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        return member

    def _invoice(self, price: int = 500000) -> dict:
        member = services.create_member(self.conn, {"full_name": "SePay Đôi", "phone": "0900001307"})
        plan = services.create_plan(self.conn, {"price_vnd": price, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        return services.list_invoices(self.conn, member["id"])[0]

    def _fake_resp(self, body: bytes):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        return FakeResp()

    def _payment_count(self, invoice_id: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) AS n FROM payments WHERE invoice_id = ?", (invoice_id,)
        ).fetchone()["n"]

    def _paid(self, invoice_id: int) -> int:
        return self.conn.execute("SELECT paid_vnd FROM invoices WHERE id = ?", (invoice_id,)).fetchone()["paid_vnd"]

    def _legacy_payment(self, invoice_id: int, amount: int, note: str, paid_at_utc: str) -> None:
        """Ghi thẳng 1 khoản thu như code TRƯỚC vòng 12 đã ghi (không qua record_payment)."""
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, received_by, note, paid_at)"
            " VALUES (?, ?, 'transfer', NULL, ?, ?)",
            (invoice_id, amount, note, paid_at_utc),
        )
        self.conn.execute(
            "UPDATE invoices SET paid_vnd = paid_vnd + ?, status = 'partial' WHERE id = ?",
            (amount, invoice_id),
        )
        self.conn.commit()


class LegacySepayNoteTest(_Base):
    """J1: khoản ghi bằng ghi chú cũ phải được nhận ra khi SePay trả lại kèm ngày."""

    def test_polling_legacy_bare_note_with_date_not_duplicated(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        # Chuyển lúc 10:00 giờ VN (03:00 UTC), ghi trước vòng 12 bằng ghi chú trần "SePay" lúc 03:05 UTC.
        self._legacy_payment(invoice["id"], 100000, "SePay", "2026-12-08 03:05:00")
        fake = {"data": [
            {"amount_in": 100000, "transaction_content": invoice["code"],
             "transaction_date": "2026-12-08 10:00:00"},
        ]}
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps(fake).encode())):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertEqual(self._payment_count(invoice["id"]), 1,
                         "Giao dịch đã ghi bằng ghi chú cũ 'SePay' không được ghi trùng khi SePay trả lại kèm ngày")
        self.assertEqual(self._paid(invoice["id"]), 100000)
        self.assertTrue(result.get("duplicate"))

    def test_webhook_legacy_bare_note_with_date_not_duplicated(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        self._legacy_payment(invoice["id"], 100000, "SePay", "2026-12-08 03:05:00")
        result = services.apply_sepay_webhook(
            self.conn,
            {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000,
             "transactionDate": "2026-12-08 10:00:00"},
            "webhook-secret",
        )
        self.assertTrue(result.get("duplicate"), "Webhook gửi lại giao dịch đã ghi bằng ghi chú cũ phải tính trùng")
        self.assertEqual(self._payment_count(invoice["id"]), 1)
        self.assertEqual(self._paid(invoice["id"]), 100000)

    def test_legacy_bare_note_does_not_block_different_later_transfer(self) -> None:
        """Khoản khác, cùng số tiền, chuyển sau (15:00 VN) thì vẫn phải ghi — không được chặn oan."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        self._legacy_payment(invoice["id"], 100000, "SePay", "2026-12-08 03:05:00")
        fake = {"data": [
            {"amount_in": 100000, "transaction_content": invoice["code"],
             "transaction_date": "2026-12-08 15:00:00"},
        ]}
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps(fake).encode())):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertEqual(self._payment_count(invoice["id"]), 2,
                         "Lần chuyển khác, cùng số tiền nhưng sau giờ ghi cũ, phải được ghi")
        self.assertEqual(self._paid(invoice["id"]), 200000)
        self.assertTrue(result["paid"] and result["amount"] == 100000)

    def test_legacy_ref_note_still_deduped(self) -> None:
        """Ghi chú cũ 'SePay #REF' vẫn nhận ra bình thường (khóa lại hành vi đúng)."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        self._legacy_payment(invoice["id"], 200000, "SePay #REF-OLD", "2026-12-08 03:05:00")
        fake = {"data": [
            {"amount_in": 200000, "transaction_content": invoice["code"], "reference_number": "REF-OLD"},
        ]}
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps(fake).encode())):
            services.check_sepay_payment(self.conn, invoice["id"])
        self.assertEqual(self._payment_count(invoice["id"]), 1)
        self.assertEqual(self._paid(invoice["id"]), 200000)


class SepayAuditTest(_Base):
    """J2: tiền SePay tự động về phải có mục trong nhật ký thao tác."""

    def _audit(self, action: str) -> list[dict]:
        return self.conn.execute(
            "SELECT * FROM audit_logs WHERE action = ?", (action,)
        ).fetchall()

    def test_polling_payment_is_audited(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        fake = {"data": [
            {"amount_in": 200000, "transaction_content": invoice["code"], "reference_number": "REF-AUD"},
        ]}
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps(fake).encode())):
            services.check_sepay_payment(self.conn, invoice["id"])
        rows = self._audit("sepay_payment")
        self.assertEqual(len(rows), 1, "Tiền SePay về qua đường hỏi phải ghi 1 mục nhật ký")
        self.assertIsNone(rows[0]["user_id"], "Khoản tự động không được ghi tên nhân viên đang đăng nhập")
        self.assertIn(invoice["code"], rows[0]["detail"])
        self.assertIn("200", rows[0]["detail"])

    def test_webhook_payment_is_audited(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        services.apply_sepay_webhook(
            self.conn,
            {"content": f"Thanh toan {invoice['code']}", "transferAmount": 150000, "id": "REF-AUD-W"},
            "webhook-secret",
        )
        rows = self._audit("sepay_payment")
        self.assertEqual(len(rows), 1, "Tiền SePay về qua webhook phải ghi 1 mục nhật ký")
        self.assertIsNone(rows[0]["user_id"])
        self.assertIn(invoice["code"], rows[0]["detail"])


class SepayWebhookListTest(_Base):
    """J3: webhook nhận danh sách giao dịch thì xử lý từng cái, không vỡ 500."""

    def test_webhook_list_recorded_first_then_new(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        first = services.apply_sepay_webhook(
            self.conn,
            {"content": f"Thanh toan {invoice['code']}", "transferAmount": 200000, "id": "REF-A"},
            "webhook-secret",
        )
        self.assertTrue(first["ok"])
        result = services.apply_sepay_webhook(
            self.conn,
            [
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 200000, "id": "REF-A"},
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 200000, "id": "REF-B"},
            ],
            "webhook-secret",
        )
        self.assertTrue(result["ok"], "Danh sách webhook có khoản đã ghi đứng trước thì vẫn phải xét khoản sau")
        self.assertEqual(self._payment_count(invoice["id"]), 2, "Khoản B mới trong danh sách phải được ghi")
        self.assertEqual(self._paid(invoice["id"]), 400000)

    def test_webhook_list_two_same_amount_no_ref_no_date(self) -> None:
        """Trong 1 danh sách, 2 lần chuyển cùng số tiền không mã/không ngày thì ghi cả 2 (đếm như polling)."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        result = services.apply_sepay_webhook(
            self.conn,
            [
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000},
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000},
            ],
            "webhook-secret",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(self._payment_count(invoice["id"]), 2)
        self.assertEqual(self._paid(invoice["id"]), 200000)

    def test_webhook_invalid_payload_no_500(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        result = services.apply_sepay_webhook(self.conn, "not-a-dict", "webhook-secret")
        self.assertFalse(result["ok"], "Dữ liệu webhook sai kiểu phải trả lỗi rõ, không vỡ 500")


class SepayWebhookHttpTest(_Base):
    """J3 (lớp HTTP): read_json() cũ biến body JSON dạng danh sách thành {}
    nên webhook danh sách không bao giờ tới được services — phải cho list qua."""

    def test_http_webhook_list_records_both(self) -> None:
        import os
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        from app.server import QLGymHandler

        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        self.conn.close()
        old_env = os.environ.get("QLGYM_DB")
        os.environ["QLGYM_DB"] = str(self.db_path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            body = json.dumps([
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000},
                {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000},
            ]).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/webhooks/sepay", data=body,
                headers={"Content-Type": "application/json", "X-Webhook-Token": "webhook-secret"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            if old_env is None:
                os.environ.pop("QLGYM_DB", None)
            else:
                os.environ["QLGYM_DB"] = old_env
            self.conn = init_db(self.db_path)
        self.assertTrue(result["ok"], f"Webhook danh sách qua HTTP phải xử lý được: {result}")
        self.assertEqual(result.get("recorded"), 2, "Danh sách 2 lần chuyển cùng số tiền phải ghi cả 2")
        self.assertEqual(self._payment_count(invoice["id"]), 2)
        self.assertEqual(self._paid(invoice["id"]), 200000)


class LoginLockoutTest(_Base):
    """J4: khóa đăng nhập hết hạn phải ghi nhật ký lần khóa sau; mở khóa phải có mục ghi."""

    def _fail(self, username: str = "admin", password: str = "sai-mat-khau") -> None:
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, username, password)

    def _lock_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE action = 'login_locked'"
        ).fetchone()["n"]

    def test_second_lockout_is_logged_after_expiry(self) -> None:
        clock = [1_700_000_000.0]

        def _now() -> float:
            return clock[0]

        with patch("time.time", side_effect=_now):
            for _ in range(5):
                self._fail()
            self._fail()  # lần 6: đang khóa
            self.assertEqual(self._lock_count(), 1, "Lần khóa đầu phải ghi nhật ký")
            clock[0] += 301  # hết 5 phút, khóa tự mở
            for _ in range(5):
                self._fail()
            self._fail()  # lần 6 của đợt 2: đang khóa lại
            self.assertEqual(self._lock_count(), 2, "Lần khóa sau khi hết hạn phải ghi nhật ký lại")

    def test_successful_login_after_lockout_is_logged(self) -> None:
        clock = [1_700_000_000.0]

        def _now() -> float:
            return clock[0]

        with patch("time.time", side_effect=_now):
            for _ in range(5):
                self._fail()
            self._fail()  # lần 6: đang khóa, ghi login_locked
            self.assertEqual(self._lock_count(), 1)
            clock[0] += 301
            user = services.authenticate(self.conn, "admin", "admin123")
            self.assertEqual(user["username"], "admin", "Hết 5 phút khóa phải mở lại, đăng nhập đúng được")
            unlocked = self.conn.execute(
                "SELECT COUNT(*) AS n FROM audit_logs WHERE action = 'login_unlocked'"
            ).fetchone()["n"]
            self.assertEqual(unlocked, 1, "Đăng nhập lại thành công sau khi bị khóa phải ghi lúc mở khóa")

    def test_correct_password_during_lockout_still_locked(self) -> None:
        """Trong lúc bị khóa mà nhập đúng mật khẩu vẫn báo khóa (khóa lại hành vi đúng)."""
        clock = [1_700_000_000.0]

        def _now() -> float:
            return clock[0]

        with patch("time.time", side_effect=_now):
            for _ in range(5):
                self._fail()
            with self.assertRaises(services.GymError) as ctx:
                services.authenticate(self.conn, "admin", "admin123")
            self.assertIn("5 phút", str(ctx.exception))


class ManualCheckinMidnightTest(_Base):
    """Mục 3 (khóa lại): điểm danh tay lúc 00:01 cho người vào 23:58 phải báo
    đang trong phòng, không mở lượt mới, rồi check-out tay vẫn được."""

    def test_manual_checkin_at_0001_reports_inside(self) -> None:
        member = self._member_with_plan("0900001301")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001301"})
        self.assertEqual(first["action"], "checkin")
        checkin_id = first["checkin"]["id"]
        # Vào 3 phút trước (trong giờ ân hạn 30 phút), nhưng "hôm nay" đã sang
        # ngày mới — mô phỏng vào 23:58, bấm tay 00:01 như vòng 12 đã làm với face_scan.
        utc = (datetime.now(timezone.utc) - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()
        tomorrow = services.today() + timedelta(days=1)
        with patch("app.services.today", return_value=tomorrow):
            with self.assertRaises(services.GymError) as ctx:
                services.check_in(self.conn, {"member_id": member["id"], "source": "manual"}, user_id=1)
            self.assertIn("đang trong phòng", str(ctx.exception))
            rows = self.conn.execute(
                "SELECT COUNT(*) AS n FROM checkins WHERE member_id = ?", (member["id"],)
            ).fetchone()["n"]
            self.assertEqual(rows, 1, "Không được mở lượt mới khi người ta còn trong phòng")
            done = services.check_out(self.conn, checkin_id, user_id=1)
            self.assertIsNotNone(done["checkout_at"], "Check-out tay lượt 23:58 phải được")


class AfterMidnightDashboardTest(_Base):
    """Mục 6 (khóa lại): vào 23:58 ra 00:01 chỉ tính 1 ngày, không tính sang ngày mới."""

    def test_session_counts_on_checkin_day_only(self) -> None:
        member = self._member_with_plan("0900001302")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001302"})
        self.assertEqual(first["action"], "checkin")
        checkin_id = first["checkin"]["id"]
        # Vào 23:58 hôm qua (giờ địa phương); hôm nay đã là ngày mới thật sự
        # nên không cần giả lập today() — ngày thật đã qua nửa đêm.
        yesterday = services.today() - timedelta(days=1)
        utc = services._to_utc_text(f"{yesterday.isoformat()} 23:58:00")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()
        today = services.today()
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["checkins_today"], 0,
                         "Lượt vào 23:58 không được tính vào 'Vào hôm nay' của ngày mới")
        self.assertEqual(dash["inside_now"], 1, "Người vào 23:58 chưa ra vẫn tính đang trong phòng")
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["current_streak_days"], 1,
                         "Vào 23:58 ra 00:01 chỉ tính 1 ngày đi tập, không thành 2 ngày")
        self.assertEqual(services.list_checkins(self.conn, "", today.isoformat()), [],
                         "Lọc 'Hôm nay' lúc 00:30 ngày mới không hiện lượt vào 23:58 hôm trước")
        self.assertEqual(len(services.list_checkins(self.conn, "", yesterday.isoformat())), 1)
        self.assertEqual(len(services.list_checkins(self.conn)), 1)


class DahahiChangedFaceCodeTest(_Base):
    """Mục 7 (khóa lại): đổi mã mặt rồi thì lượt quét mã cũ phải thành mặt lạ, mã mới vẫn vào được."""

    def test_old_code_after_change_is_unknown(self) -> None:
        member = self._member_with_plan("0900001303")
        old_code = f"FACE-0900001303"
        services.upsert_face_enrollment(self.conn, member["id"], "FACE-MOI-1303")
        # Giờ sự kiện lấy theo ngày hôm nay (không ghi cứng ngày — ở múi giờ
        # khác ngày cứng có thể là tương lai và bị chặn "không được ở tương lai").
        # Giờ hiện tại, không ghi cứng 10:00 (chạy test trước 10:00 thì
        # sự kiện thành tương lai và bị chặn từ vòng 26).
        now = datetime.now().astimezone()
        result = services.import_dahahi_records(
            self.conn, [{"employee_code": old_code, "time": now.strftime("%Y-%m-%d %H:%M:%S")}], "DAH-1017"
        )
        self.assertEqual(result["rejected"], 1, "Mã mặt cũ sau khi đổi phải thành mặt lạ, không nhận nhầm người")
        self.assertEqual(result["checkin"], 0)
        result2 = services.import_dahahi_records(
            self.conn, [{"employee_code": "FACE-MOI-1303", "time": (now + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")}], "DAH-1017"
        )
        self.assertEqual(result2["checkin"], 1, "Mã mặt mới phải đồng bộ vào được")
        self.assertEqual(result2["rejected"], 0)


if __name__ == "__main__":
    unittest.main()
