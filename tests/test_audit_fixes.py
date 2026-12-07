"""Kiểm thử rà soát (audit) — mỗi test tái hiện một lỗi tìm được trước khi sửa."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from app import services
from app.db import init_db


class AuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_plan(self, phone, price=500000, months=1, sessions=None):
        member = services.create_member(self.conn, {"full_name": "Kiểm Thử", "phone": phone})
        plan = services.create_plan(
            self.conn,
            {"price_vnd": price, "duration_months": months, **({"session_limit": sessions} if sessions else {})},
        )
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        return member, plan, sub

    def test_b1_face_scan_retry_same_event_must_not_toggle(self):
        """B1: máy quét gửi lại cùng một lượt quét (external_event_id trùng) thì
        không được check-out hội viên vừa check-in."""
        member, _, _ = self._member_with_plan("0900001001")
        services.upsert_face_enrollment(self.conn, member["id"], "FACE-001")
        first = services.face_scan(
            self.conn, {"external_member_id": "FACE-001", "external_event_id": "EVT-1001"}
        )
        self.assertEqual(first["action"], "checkin")
        # Giả lập máy gửi lại sau 2 phút (qua cửa sổ chống trùng 30 giây).
        self.conn.execute(
            "UPDATE checkins SET checkin_at = datetime('now', '-2 minutes') WHERE id = ?",
            (first["checkin"]["id"],),
        )
        self.conn.commit()
        retry = services.face_scan(
            self.conn, {"external_member_id": "FACE-001", "external_event_id": "EVT-1001"}
        )
        self.assertEqual(retry["action"], "duplicate")
        still_inside = services.get_checkin(self.conn, first["checkin"]["id"])
        self.assertIsNone(still_inside["checkout_at"])

    def test_b5_report_by_plan_counts_only_cash_received(self):
        """B5: doanh thu theo gói chỉ tính tiền đã thu, không tính hóa đơn chưa trả."""
        member, plan, _ = self._member_with_plan("0900001004", price=500000)
        report = services.report_summary(self.conn)
        by_plan = {item["plan_name"]: item for item in report["by_plan"]}
        self.assertIn(plan["name"], by_plan)
        self.assertEqual(by_plan[plan["name"]]["revenue_vnd"], 0)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 200000, "method": "cash"}
        )
        report = services.report_summary(self.conn)
        by_plan = {item["plan_name"]: item for item in report["by_plan"]}
        self.assertEqual(by_plan[plan["name"]]["revenue_vnd"], 200000)

    def test_b8_concurrent_sales_must_not_oversell(self):
        """B8: hai lượt bán cùng lúc khi kho chỉ còn 1 thì chỉ một lượt thành công."""
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 1}
        )
        barrier = threading.Barrier(2)
        results: list[object] = []
        orig = services.get_product

        def hooked(c, pid):
            item = orig(c, pid)
            barrier.wait(timeout=10)
            return item

        def sell():
            conn = init_db(self.db_path)
            try:
                results.append(services.create_sale(conn, {"product_id": product["id"], "quantity": 1}))
            except Exception as exc:  # noqa: BLE001 - ghi lại lỗi để test kiểm tra
                results.append(exc)
            finally:
                conn.close()

        services.get_product = hooked  # type: ignore[assignment]
        try:
            threads = [threading.Thread(target=sell) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            services.get_product = orig
        successes = [r for r in results if isinstance(r, dict)]
        failures = [r for r in results if isinstance(r, Exception)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        # Lượt thua phải báo lỗi nghiệp vụ rõ ràng, không phải lỗi CHECK constraint thô.
        self.assertIsInstance(failures[0], services.GymError)
        final = services.get_product(self.conn, product["id"])
        self.assertEqual(final["stock"], 0)

    def test_b22_vietqr_bank_code_normalized(self):
        """B22: mã ngân hàng VietQR lưu chữ hoa, không chứa khoảng trắng/ký tự lạ
        (mã sai làm ảnh QR VietQR không hiện)."""
        settings = services.update_vietqr_settings(
            self.conn, {"bank": " mb ", "account": "123456789", "account_name": "CLUB GYM"}
        )
        self.assertEqual(settings["bank"], "MB")
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(
                self.conn, {"bank": "M B", "account": "123456789", "account_name": "CLUB GYM"}
            )


if __name__ == "__main__":
    unittest.main()
