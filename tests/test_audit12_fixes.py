"""Vòng rà soát 12: nửa đêm + SePay trùng khi không có mã + các điểm còn nghi ngờ.

Lỗi tái hiện ở đây (test fail khi chưa sửa):
- I1 — face_scan quên lượt đang mở trong giờ ân hạn: vào 23:58, quét ra 00:01
  (hoặc 00:20, trong ân hạn 30 phút) thì close_stale KHÔNG đóng (đúng), nhưng
  face_scan gán open_row = None bất kể, rồi check_in mới và bị từ chối
  "đang trong phòng" thay vì check-out lượt 23:58.
- I2 — SePay 2 lần chuyển cùng số tiền, không có mã giao dịch: lần 2 bị chặn
  nhầm là trùng (chống trùng theo ghi chú + số tiền). Cả đường hỏi SePay
  (polling) và webhook đều mất 1 lần chuyển. Test vòng 11 chỉ dùng 2 số
  tiền khác nhau (200k/150k) nên không bắt được trường hợp này.
- I3 — đường hỏi SePay gặp item đã ghi trước trong danh sách thì trả về
  ngay mà không xét các item sau: danh sách cũ-trước [A(đã ghi), B(mới)]
  thì B không bao giờ được ghi.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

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

    def _member_with_plan(self, phone: str) -> dict:
        member = services.create_member(
            self.conn, {"full_name": "Nửa Đêm", "phone": phone, "face_external_id": f"FACE-{phone}"}
        )
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        return member

    def _backdate_checkin(self, checkin_id: int, minutes_ago: int) -> None:
        utc = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()


class MidnightCheckoutTest(_Base):
    """I1: quét ra ngay sau nửa đêm, trong giờ ân hạn 30 phút, phải check-out."""

    def test_checkout_3_min_after_midnight(self) -> None:
        member = self._member_with_plan("0900001201")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001201"})
        self.assertEqual(first["action"], "checkin")
        self._backdate_checkin(first["checkin"]["id"], 3)
        tomorrow = services.today() + timedelta(days=1)
        with patch("app.services.today", return_value=tomorrow):
            second = services.face_scan(self.conn, {"external_member_id": "FACE-0900001201"})
        self.assertEqual(second["action"], "checkout", f"Vào 23:58 ra 00:01 phải check-out, không được {second}")

    def test_checkout_22_min_after_midnight_within_grace(self) -> None:
        member = self._member_with_plan("0900001202")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001202"})
        self.assertEqual(first["action"], "checkin")
        self._backdate_checkin(first["checkin"]["id"], 22)
        tomorrow = services.today() + timedelta(days=1)
        with patch("app.services.today", return_value=tomorrow):
            second = services.face_scan(self.conn, {"external_member_id": "FACE-0900001202"})
        self.assertEqual(second["action"], "checkout", f"Vào 23:58 ra 00:20 (trong ân hạn) phải check-out, không được {second}")

    def test_forgotten_checkin_new_checkin_next_morning(self) -> None:
        """Vào 23:58 rồi quên hẳn tới sáng hôm sau: lượt cũ tự đóng 23:59:59, quét mới mở lượt mới."""
        member = self._member_with_plan("0900001203")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001203"})
        self.assertEqual(first["action"], "checkin")
        checkin_id = first["checkin"]["id"]
        # Lượt vào 23:58 hai ngày trước (quá ân hạn ở mọi giờ chạy test):
        # vá today() sang ngày mai không còn đủ vì face_scan tính giờ sự
        # kiện theo giờ thật từ vòng 34.
        two_days_ago = services.today() - timedelta(days=2)
        utc = services._to_utc_text(f"{two_days_ago.isoformat()} 23:58:00")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()
        checkin_at = self.conn.execute("SELECT checkin_at FROM checkins WHERE id = ?", (checkin_id,)).fetchone()["checkin_at"]
        second = services.face_scan(self.conn, {"external_member_id": "FACE-0900001203"})
        self.assertEqual(second["action"], "checkin")
        old = self.conn.execute("SELECT checkout_at FROM checkins WHERE id = ?", (checkin_id,)).fetchone()
        local_day = services._local_date_of(str(checkin_at))
        expected = services._to_utc_text(f"{local_day} 23:59:59")
        self.assertEqual(str(old["checkout_at"]), expected, "Lượt quên phải tự đóng 23:59:59 giờ địa phương của ngày vào")


class _SepayBase(_Base):
    def _invoice(self, price: int = 500000) -> dict:
        member = services.create_member(self.conn, {"full_name": "SePay Đôi", "phone": "0900001207"})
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


class SepaySameAmountNoRefTest(_SepayBase):
    """I2: 2 lần chuyển cùng 100k, không có mã giao dịch — phải ghi cả 2."""

    def test_polling_two_same_amount_no_ref(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        fake = {"data": [
            {"amount_in": 100000, "transaction_content": invoice["code"]},
            {"amount_in": 100000, "transaction_content": invoice["code"]},
        ]}
        body = json.dumps(fake).encode()
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(body)):
            first = services.check_sepay_payment(self.conn, invoice["id"])
            second = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertTrue(first["paid"])
        self.assertTrue(second["paid"], "Lần chuyển 100k thứ 2 (không mã) phải được ghi, không được tính trùng")
        self.assertEqual(self._payment_count(invoice["id"]), 2)
        self.assertEqual(self._paid(invoice["id"]), 200000)

    def test_polling_oldest_first_new_transfer_not_lost(self) -> None:
        """I3: danh sách SePay cũ-trước [A(đã ghi), B(mới)] — B vẫn phải được ghi."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        item_a = {"amount_in": 200000, "transaction_content": invoice["code"], "reference_number": "REF-A"}
        item_b = {"amount_in": 200000, "transaction_content": invoice["code"], "reference_number": "REF-B"}
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps({"data": [item_a]}).encode())):
            services.check_sepay_payment(self.conn, invoice["id"])
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(json.dumps({"data": [item_a, item_b]}).encode())):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertTrue(result["paid"], "Giao dịch B mới trong danh sách phải được ghi dù A đã ghi trước đó")
        self.assertEqual(self._payment_count(invoice["id"]), 2)
        self.assertEqual(self._paid(invoice["id"]), 400000)

    def test_webhook_two_same_amount_no_ref_different_dates(self) -> None:
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        first = services.apply_sepay_webhook(
            self.conn,
            {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "transactionDate": "2026-12-08 10:00:00"},
            "webhook-secret",
        )
        second = services.apply_sepay_webhook(
            self.conn,
            {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "transactionDate": "2026-12-08 10:05:00"},
            "webhook-secret",
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"], "Lần chuyển 100k thứ 2 khác thời điểm, không mã thì phải ghi cả 2")
        self.assertEqual(self._payment_count(invoice["id"]), 2)
        self.assertEqual(self._paid(invoice["id"]), 200000)

    def test_webhook_retry_same_date_records_once(self) -> None:
        """Webhook gửi lại đúng 1 giao dịch (cùng thời điểm, cùng số tiền): chỉ ghi 1 lần."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        payload = {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "transactionDate": "2026-12-08 10:00:00"}
        first = services.apply_sepay_webhook(self.conn, payload, "webhook-secret")
        second = services.apply_sepay_webhook(self.conn, payload, "webhook-secret")
        self.assertTrue(first["ok"])
        self.assertTrue(second.get("duplicate"), "Webhook gửi lại cùng 1 giao dịch phải được tính trùng")
        self.assertEqual(self._payment_count(invoice["id"]), 1)


class VietqrUrlTest(_Base):
    def test_account_name_with_diacritics_and_ampersand(self) -> None:
        services.update_vietqr_settings(
            self.conn, {"bank": "MB", "account": "0901000099", "account_name": "NGUYỄN VĂN A & Co."}
        )
        invoice = {"id": 1, "code": "HD000001"}
        url = services.vietqr_url(self.conn, invoice, 300000)
        self.assertIsNotNone(url)
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs["accountName"], ["NGUYỄN VĂN A & Co."], "Tên tài khoản có dấu/& phải mã hóa đúng, không được vỡ link")
        self.assertEqual(qs["addInfo"], ["HD000001"])
        self.assertEqual(qs["amount"], ["300000"])

    def test_account_with_space_rejected(self) -> None:
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {"bank": "MB", "account": "0901 000 099"})


class ExpiringWithRenewalTest(_Base):
    def test_renewed_member_not_in_expiring(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Sắp Hết", "phone": "0900001211"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        start = (services.today() - timedelta(days=20)).isoformat()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "start_date": start, "promotion_id": None}
        )
        self.assertTrue(any(item["member_id"] == member["id"] for item in services.dashboard(self.conn)["expiring_soon"]),
                        "Trước khi gia hạn thì hội viên sắp hết hạn phải có trong danh sách")
        services.renew_subscription(self.conn, sub["id"], {}, user_id=1)
        self.assertFalse(any(item["member_id"] == member["id"] for item in services.dashboard(self.conn)["expiring_soon"]),
                         "Đã có gói gia hạn xếp hàng tiếp nối thì không được nhắc sắp hết hạn nữa")
        self.assertFalse(any(item.get("member_id") == member["id"] and item.get("kind") == "expiring"
                             for item in services.get_notifications(self.conn)),
                         "Chuông cũng không được nhắc sắp hết hạn khi đã có gói tiếp nối")


class AuditSecretsTest(_Base):
    def test_settings_mask_secrets(self) -> None:
        services.update_vietqr_settings(self.conn, {"bank": "MB", "account": "0901000099", "sepay_token": "SEP-SECRET-XYZ"})
        services.update_dahahi_settings(self.conn, {"domain": "demo.dahahi.local", "secret_key": "DAH-SECRET-XYZ"})
        vietqr = services.get_vietqr_settings(self.conn)
        self.assertEqual(vietqr["sepay_token"], "")
        self.assertTrue(vietqr["sepay_set"])
        dahahi = services.get_dahahi_settings(self.conn)
        self.assertEqual(dahahi["secret_key"], "")
        self.assertTrue(dahahi["secret_set"])

    def test_audit_log_contains_no_secrets(self) -> None:
        services.update_vietqr_settings(self.conn, {"bank": "MB", "account": "0901000099", "sepay_token": "SEP-SECRET-XYZ"})
        services.update_dahahi_settings(self.conn, {"domain": "demo.dahahi.local", "secret_key": "DAH-SECRET-XYZ"})
        services.create_member(self.conn, {"full_name": "Kiểm Tra", "phone": "0900001212"})
        try:
            services.authenticate(self.conn, "admin", "sai-mat-khau")
        except services.GymError:
            pass
        rows = self.conn.execute("SELECT detail FROM audit_logs").fetchall()
        for row in rows:
            self.assertNotIn("SEP-SECRET-XYZ", str(row["detail"]))
            self.assertNotIn("DAH-SECRET-XYZ", str(row["detail"]))


class VersionInterplayTest(_Base):
    def test_edit_name_after_freeze_keeps_both(self) -> None:
        """Một người sửa tên, một người bảo lưu gói: hai việc khác bảng, không được mất nhau."""
        member = self._member_with_plan("0900001213")
        subs = services.list_subscriptions(self.conn, member["id"])
        self.assertTrue(subs)
        member_now = services.get_member(self.conn, member["id"])
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 5, "reason": "Đi công tác"}, user_id=1)
        updated = services.update_member(
            self.conn, member["id"],
            {"full_name": "Tên Mới", "expected_version": member_now["version"]},
            user_id=1,
        )
        self.assertEqual(updated["full_name"], "Tên Mới")
        sub_after = services.get_subscription(self.conn, subs[0]["id"])
        self.assertIsNotNone(sub_after["frozen_until"], "Bảo lưu gói vẫn còn sau khi sửa tên hội viên")


class SalePriceTest(_Base):
    def test_old_sale_keeps_total_after_price_change(self) -> None:
        product = services.create_product(self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 100})
        sale = services.create_sale(self.conn, {"product_id": product["id"], "quantity": 2, "method": "cash"}, user_id=1)
        self.assertEqual(sale["total_vnd"], 20000)
        services.update_product(self.conn, product["id"], {"price_vnd": 15000})
        old = [s for s in services.list_sales(self.conn) if s["id"] == sale["id"]][0]
        self.assertEqual(old["total_vnd"], 20000, "Đổi giá sau khi bán không được đổi tổng tiền đơn cũ")
        new_sale = services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1, "method": "cash"}, user_id=1)
        self.assertEqual(new_sale["total_vnd"], 15000, "Đơn bán mới phải tính theo giá lúc bấm bán")


if __name__ == "__main__":
    unittest.main()
