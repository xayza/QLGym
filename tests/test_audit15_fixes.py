"""Vòng rà soát 15: doanh thu theo gói chưa trừ hoàn tiền, thứ tự đối chiếu
mã mặt, thu tiền hóa đơn đã hủy, bán sản phẩm đã xóa, mật khẩu yếu,
tìm kiếm bằng SĐT khác cách gõ, giữ cửa sổ bảo lưu sau khi mở."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db, verify_password
from app.services import GymError

OLD_TZ = os.environ.get("TZ")


def set_tz_bangkok() -> None:
    os.environ["TZ"] = "Asia/Bangkok"
    if hasattr(time, "tzset"):
        time.tzset()


def restore_tz() -> None:
    if OLD_TZ is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = OLD_TZ
    if hasattr(time, "tzset"):
        time.tzset()


def d(days: int) -> date:
    return date.today() + timedelta(days=days)


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        set_tz_bangkok()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
        restore_tz()

    def _member(self, name="Nguyễn Văn An", phone=None):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": phone or f"0901000{self._phone:03d}"}
        )

    def _plan(self, price=300000, months=1):
        return services.create_plan(
            self.conn, {"name": f"{months} tháng", "price_vnd": price, "duration_months": months}
        )

    def _subscribe(self, member_id, plan_id, start=None):
        payload = {"member_id": member_id, "plan_id": plan_id}
        if start is not None:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def _pay_and_cancel(self, price=300000):
        """Đăng ký + trả đủ + hủy gói, trả về (refund, kept)."""
        member = self._member()
        plan = self._plan(price=price)
        sub = self._subscribe(member["id"], plan["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": price, "method": "cash"},
            received_by=1,
        )
        services.cancel_subscription(self.conn, sub["id"], {"reason": "test"}, user_id=1)
        refund = int(self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd), 0) AS t FROM refunds"
        ).fetchone()["t"])
        self.assertGreater(refund, 0, "hủy gói phải có khoản hoàn tiền")
        return refund, price - refund

    # --- Mục 3: doanh thu theo gói và hoàn tiền ---

    def test_by_plan_subtracts_refund_and_matches_total(self):
        refund, kept = self._pay_and_cancel()
        report = services.report_summary(self.conn, "2020-01-01", "2999-12-31")
        self.assertEqual(report["membership_revenue_vnd"], 300000)
        self.assertEqual(report["refunds_vnd"], refund)
        by_plan = {row["plan_name"]: row["revenue_vnd"] for row in report["by_plan"]}
        self.assertIn("1 tháng", by_plan, "gói đã hủy vẫn phải hiện trong doanh thu theo gói")
        self.assertEqual(
            by_plan["1 tháng"], kept,
            "doanh thu theo gói phải bằng phần tiền giữ lại sau hoàn (300k - hoàn)",
        )
        self.assertEqual(
            sum(by_plan.values()),
            report["membership_revenue_vnd"] - report["refunds_vnd"],
            "tổng doanh thu theo gói phải khớp tổng doanh thu trừ hoàn tiền",
        )

    def test_by_plan_refund_attributed_to_refund_month(self):
        member = self._member()
        plan = self._plan(price=300000)
        sub = self._subscribe(member["id"], plan["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # Trả tiền tháng 11, hoàn tiền tháng 12, hóa đơn đã hủy.
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, received_by, paid_at)"
            " VALUES (?, 300000, 'cash', 1, '2026-11-15 10:00:00')",
            (invoice["id"],),
        )
        self.conn.execute(
            "UPDATE invoices SET paid_vnd = 300000, status = 'paid' WHERE id = ?",
            (invoice["id"],),
        )
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason, created_by, created_at)"
            " VALUES (?, ?, 290000, 'test', 1, '2026-12-05 10:00:00')",
            (invoice["id"], member["id"]),
        )
        self.conn.execute(
            "UPDATE invoices SET paid_vnd = 10000, status = 'cancelled' WHERE id = ?",
            (invoice["id"],),
        )
        self.conn.commit()
        nov = services.report_summary(self.conn, "2026-11-01", "2026-11-30")
        nov_plan = {row["plan_name"]: row["revenue_vnd"] for row in nov["by_plan"]}
        self.assertEqual(nov["membership_revenue_vnd"], 300000)
        self.assertEqual(nov["refunds_vnd"], 0)
        self.assertEqual(
            nov_plan.get("1 tháng"), 300000,
            "báo cáo tháng 11 không được trừ lùi khoản hoàn tháng 12",
        )
        dec = services.report_summary(self.conn, "2026-12-01", "2026-12-31")
        dec_plan = {row["plan_name"]: row["revenue_vnd"] for row in dec["by_plan"]}
        self.assertEqual(dec["membership_revenue_vnd"], 0)
        self.assertEqual(dec["refunds_vnd"], 290000)
        self.assertEqual(
            dec_plan.get("1 tháng"), -290000,
            "khoản hoàn phải trừ vào tháng hoàn tiền (tháng 12)",
        )

    # --- Mục 4: thứ tự đối chiếu mã mặt ---

    def test_face_match_member_code_beats_face_code(self):
        a = self._member("A", phone="0901000001")
        b = self._member("B", phone="0901000002")
        c = self._member("C", phone="0901000003")
        # Mã mặt của C trùng mã hội viên của B. (Không gắn qua API được vì
        # mã hội viên vốn đã là mã mặt mặc định của chính B, nên chèn thẳng
        # dòng đăng ký để kiểm tra thứ tự ưu tiên trong resolve.)
        self.conn.execute(
            "INSERT INTO member_face_enrollments(member_id, external_member_id, status)"
            " VALUES (?, ?, 'enrolled')",
            (c["id"], b["code"]),
        )
        self.conn.commit()
        found = services.resolve_face_member(self.conn, {"code": b["code"]})
        self.assertEqual(found["id"], b["id"], "mã hội viên phải thắng mã mặt đã đăng ký")

    def test_face_match_face_code_beats_phone(self):
        a = self._member("A", phone="0900001303")
        c = self._member("C", phone="0901000003")
        services.set_member_face_code(
            self.conn, c["id"], {"external_member_id": "0900001303"}
        )
        found = services.resolve_face_member(self.conn, {"code": "0900001303"})
        self.assertEqual(found["id"], c["id"], "mã mặt đã đăng ký phải thắng SĐT")

    # --- Mục 5: thu tiền hóa đơn đã hủy ---

    def test_pay_cancelled_invoice_blocked(self):
        member = self._member()
        plan = self._plan()
        sub = self._subscribe(member["id"], plan["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.cancel_subscription(self.conn, sub["id"], {"reason": "test"}, user_id=1)
        with self.assertRaises(GymError):
            services.record_payment(
                self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"},
                received_by=1,
            )

    # --- Mục 6: bán sản phẩm đã xóa ---

    def test_sell_deleted_product_blocked(self):
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 10}
        )
        services.delete_product(self.conn, product["id"])
        with self.assertRaises(GymError):
            services.create_sale(
                self.conn, {"product_id": product["id"], "quantity": 1, "method": "cash"},
                user_id=1,
            )

    # --- Mục 7: mật khẩu tài khoản ---

    def test_weak_passwords_blocked_on_create(self):
        for weak in ("123", "admin"):
            with self.assertRaises(GymError, msg=f"mật khẩu {weak!r} phải bị chặn"):
                services.create_user(
                    self.conn,
                    {"username": f"user_{weak}", "password": weak, "full_name": "Test",
                     "role": "staff"},
                    user_id=1,
                )

    def test_own_password_change_kicks_own_session(self):
        user = services.create_user(
            self.conn,
            {"username": "nv1", "password": "matkhau1", "full_name": "NV 1", "role": "staff"},
            user_id=1,
        )
        before = int(self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?", (user["id"],)
        ).fetchone()["session_version"])
        services.update_user(
            self.conn, user["id"], {"password": "matkhau2moi"}, user_id=user["id"]
        )
        after = int(self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?", (user["id"],)
        ).fetchone()["session_version"])
        self.assertEqual(after, before + 1, "tự đổi mật khẩu phải tăng session_version (đá phiên cũ)")
        row = self.conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user["id"],)
        ).fetchone()
        self.assertTrue(verify_password("matkhau2moi", row["password_hash"]))
        self.assertFalse(verify_password("matkhau1", row["password_hash"]))

    def test_short_password_blocked_on_update(self):
        user = services.create_user(
            self.conn,
            {"username": "nv2", "password": "matkhau1", "full_name": "NV 2", "role": "staff"},
            user_id=1,
        )
        with self.assertRaises(GymError):
            services.update_user(
                self.conn, user["id"], {"password": "123"}, user_id=1
            )
        self.conn.rollback()
        row = self.conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user["id"],)
        ).fetchone()
        self.assertTrue(verify_password("matkhau1", row["password_hash"]))

    # --- Mục 8: tìm kiếm bằng SĐT khác cách gõ ---

    def test_search_by_phone_formats(self):
        member = self._member("Nguyễn Văn An", phone="0901000001")
        for query in ("0901000001", "0901 000 001", "+84901000001", "0901-000-001"):
            found = services.list_members(self.conn, query)
            self.assertIn(
                member["id"], [m["id"] for m in found],
                f"tìm {query!r} phải ra hội viên SĐT 0901000001",
            )

    # --- Mục 2: giữ cửa sổ bảo lưu sau khi mở ---

    def test_resume_then_refreeze_no_double_count(self):
        member = self._member()
        plan = self._plan()
        sub = self._subscribe(member["id"], plan["id"])
        original_end = sub["end_date"]
        services.freeze_subscription(
            self.conn, sub["id"], {"days": 7, "reason": "đi công tác"}, user_id=1
        )
        services.resume_subscription(self.conn, sub["id"], user_id=1)
        row = self.conn.execute(
            "SELECT * FROM members WHERE id = ?", (member["id"],)
        ).fetchone()
        self.assertEqual(
            services.member_status(self.conn, row), "active",
            "mở bảo lưu xong hội viên không được hiện 'Đang bảo lưu'",
        )
        active = services.active_subscription(self.conn, member["id"])
        self.assertIsNotNone(active, "mở bảo lưu xong gói vẫn phải đang hoạt động")
        frozen = services.freeze_subscription(
            self.conn, sub["id"], {"days": 3, "reason": "lần 2"}, user_id=1
        )
        expected_end = (date.fromisoformat(original_end) + timedelta(days=3)).isoformat()
        self.assertEqual(
            frozen["end_date"], expected_end,
            "bảo lưu lần 2 chỉ cộng 3 ngày, không cộng dồn 7 ngày lần 1",
        )


if __name__ == "__main__":
    unittest.main()
