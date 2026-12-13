"""Vòng rà soát 188 — tiền/hóa đơn sâu lần mười hai (55/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- F1 Hủy gói khi hóa đơn hiện tại đã hủy sẵn (dữ liệu cũ sửa tay) thì
  hoàn 0đ dù chuỗi đổi gói còn giữ tiền đã trả: cancel_subscription
  bỏ qua toàn bộ khối hoàn tiền khi hóa đơn hiện tại cancelled, trong
  khi vòng lặp trong khối đã tự chặn hoàn lần hai trên chính hóa đơn
  đó (refund_part = 0, nợ = 0). Nay khối hoàn vẫn chạy khi còn hóa đơn
  (chỉ bỏ qua khi không có hóa đơn nào): tiền đã trả ở hóa đơn chuỗi
  cũ được hoàn phần chưa dùng, hóa đơn hiện tại đã hủy vẫn không hoàn
  thêm. Trong app chỉ chính cancel_subscription đặt hóa đơn cancelled
  (và cùng lúc đặt gói cancelled nên hủy lần hai đã bị chặn ở đầu hàm),
  nên hóa đơn cancelled + gói active chỉ có từ dữ liệu cũ sửa tay.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.services import GymError

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def round_half_up(num, den):
    return (2 * num + den) // (2 * den)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit188.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member188 {self.seq}",
            "phone": f"0900188{self.seq:03d}",
        })

    def plan(self, price=300000, months=None):
        if months is None:
            months = self.seq  # moi goi mot thoi han de khoi trung goi cu
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def subscribe(self, member, plan, **kw):
        payload = {"member_id": member["id"], "plan_id": plan["id"]}
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def new_invoice(self, price=300000, **sub_kw):
        member = self.member()
        plan = self.plan(price=price)
        sub = self.subscribe(member, plan, **sub_kw)
        rows = services.list_invoices(self.conn, member["id"])
        self.assertEqual(len(rows), 1)
        return member, sub, rows[0]

    def raw_update(self, table, row_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in fields)}"
            " WHERE id = ?",
            (*fields.values(), row_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def pay(self, invoice_id, amount, **kw):
        payload = {"invoice_id": invoice_id, "amount_vnd": amount,
                   "method": "cash"}
        payload.update(kw)
        return services.record_payment(self.conn, payload, received_by=1)

    def refund_total(self, invoice_id):
        row = self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd),0) FROM refunds"
            " WHERE invoice_id = ?", (invoice_id,)).fetchone()
        return int(row[0])

    def used_one_day(self, subscription, price=300000):
        sub = services.get_subscription(self.conn, subscription["id"])
        total_days = (date.fromisoformat(sub["end_date"])
                      - date.fromisoformat(sub["start_date"])).days + 1
        return round_half_up(price, total_days), total_days


class RecordPaymentTest(_Base):
    def test_amount_bool_rejected(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], True)

    def test_amount_float_integral_ok(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 100000.0)
        self.assertEqual(services.invoice_debt(
            services.get_invoice(self.conn, inv["id"])), 200000)

    def test_amount_spaces_ok(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], " 100000 ")
        self.assertEqual(services.invoice_debt(
            services.get_invoice(self.conn, inv["id"])), 200000)

    def test_amount_plus_sign_pays_in_full(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], "+300000")
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "paid")
        self.assertEqual(services.invoice_debt(got), 0)

    def test_amount_fullwidth_rejected(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], "１２３")

    def test_method_combining_marks_cash(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 50000, method="Tie\u0300n ma\u0323t")
        row = self.conn.execute(
            "SELECT method FROM payments WHERE invoice_id = ?",
            (inv["id"],)).fetchone()
        self.assertEqual(row[0], "cash")

    def test_method_qr_space_transfer(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 50000, method="QR ")
        row = self.conn.execute(
            "SELECT method FROM payments WHERE invoice_id = ?",
            (inv["id"],)).fetchone()
        self.assertEqual(row[0], "transfer")

    def test_method_momo_rejected(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], 1000, method="momo")

    def test_note_ligature_over_limit_blocked(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], 1000, note="\ufb01" * 501)

    def test_note_ligature_at_limit_ok(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 1000, note="\ufb01" * 500)

    def test_note_newline_collapsed_to_space(self):
        _, _, inv = self.new_invoice()
        payment = self.pay(inv["id"], 1000, note="a\nb")
        row = self.conn.execute(
            "SELECT note FROM payments WHERE id = ?",
            (payment["id"],)).fetchone()
        self.assertEqual(row[0], "a b")

    def test_note_sepay_manual_blocked_auto_ok(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], 1000, note="SePay #123")
        services.record_payment(self.conn, {
            "invoice_id": inv["id"], "amount_vnd": 1000,
            "method": "cash", "note": "SePay #123"}, received_by=None)

    def test_invoice_id_float_string_rejected(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay("1.0", 1000)

    def test_pay_cancelled_variant_blocked(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], status="canceled")
        with self.assertRaises(GymError):
            self.pay(inv["id"], 1000)

    def test_pay_zero_and_negative_blocked(self):
        _, _, inv = self.new_invoice()
        with self.assertRaises(GymError):
            self.pay(inv["id"], 0)
        with self.assertRaises(GymError):
            self.pay(inv["id"], -5)

    def test_legacy_grouped_text_normalizes(self):
        # Cot invoices INTEGER affinity tu doi "300.000" thanh 300 khi
        # ghi tay, nen dang nhom nghin chi ton tai o DB cu cot TEXT:
        # kiem o muc chuan hoa dict nhu migration mo DB.
        norm = services._normalize_invoice_data(
            {"id": 999, "total_vnd": "300.000", "discount_vnd": 0,
             "paid_vnd": 0, "status": "unpaid", "code": "HD000999"},
            ledger={})
        self.assertEqual(norm["total_vnd"], 300000)
        self.assertEqual(services.invoice_debt(norm), 300000)
        self.assertEqual(norm["status"], "unpaid")
        self.assertEqual(services._legacy_stored_int("٣٠٠٠٠٠"), 300000)
        self.assertEqual(services._legacy_stored_int("３０００００"), 300000)

    def test_pay_despite_inflated_paid_column(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], paid_vnd=300000,
                        status="paid")
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)
        self.pay(inv["id"], 300000)
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["status"], "paid")

    def test_pay_capped_by_debt_after_cancel_wipe(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], discount_vnd=100000,
                        cancel_wipe_vnd=100000, paid_vnd=0,
                        status="unpaid")
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(services.invoice_debt(got), 200000)
        with self.assertRaises(GymError):
            self.pay(inv["id"], 250000)
        self.pay(inv["id"], 200000)
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["status"], "paid")


class InvoiceTest(_Base):
    def test_overdue_with_month_name_due(self):
        member, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"],
                        due_date=(TODAY - timedelta(days=1)).strftime(
                            "%d %b %Y"))
        rows = services.list_invoices(self.conn, member["id"])
        self.assertTrue(rows[0]["overdue"])

    def test_overdue_with_time_and_tz_due(self):
        member, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"],
                        due_date=f"{day(-1)} 10:00 GMT+7")
        rows = services.list_invoices(self.conn, member["id"])
        self.assertTrue(rows[0]["overdue"])
        self.assertEqual(rows[0]["due_date"], day(-1))

    def test_garbage_due_date_not_overdue(self):
        member, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], due_date="32/12/2026")
        rows = services.list_invoices(self.conn, member["id"])
        self.assertFalse(rows[0]["overdue"])

    def test_code_lowercase_spaces_canonical(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], code="hd 000 001")
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["code"], "HD000001")

    def test_code_seven_digits_falls_back_to_id(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], code="HD0000012")
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["code"], f"HD{inv['id']:06d}")

    def test_code_blob_canonical(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], code=b"HD000003")
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["code"], "HD000003")

    def test_code_empty_falls_back_to_id(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], code="")
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["code"], f"HD{inv['id']:06d}")

    def test_grouped_total_and_discount_normalize(self):
        norm = services._normalize_invoice_data(
            {"id": 998, "total_vnd": "300.000", "discount_vnd": "50.000",
             "paid_vnd": 0, "status": "unpaid", "code": "HD000998"},
            ledger={})
        self.assertEqual(
            (norm["total_vnd"], norm["discount_vnd"]), (300000, 50000))
        self.assertEqual(services.invoice_debt(norm), 250000)
        self.assertEqual(norm["status"], "unpaid")

    def test_status_from_ledger_not_paid_column(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], total_vnd=300000,
                        discount_vnd=0, paid_vnd=300000, status="paid")
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(got["paid_vnd"], 0)

    def test_payments_minus_refunds(self):
        member, _, inv = self.new_invoice()
        self.pay(inv["id"], 100000)
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason)"
            " VALUES (?, ?, 100000, 'test')",
            (inv["id"], member["id"]))
        self.conn.commit()
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["paid_vnd"], 0)
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)

    def test_future_payment_excluded_from_ledger(self):
        _, _, inv = self.new_invoice()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', ?)",
            (inv["id"], f"{day(1)} 10:00:00"))
        self.conn.commit()
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["paid_vnd"], 0)
        self.assertIsNone(got["last_paid_at"])
        self.assertEqual(services.invoice_debt(got), 300000)

    def test_first_and_last_paid_fixed_yesterday(self):
        member, _, inv = self.new_invoice()
        yesterday = TODAY - timedelta(days=1)
        for hour, amount in ((3, 50000), (4, 50000)):
            self.conn.execute(
                "INSERT INTO payments(invoice_id, amount_vnd, method,"
                " paid_at) VALUES (?, ?, 'cash', ?)",
                (inv["id"], amount, f"{yesterday.isoformat()} 0{hour}:00:00"))
        self.conn.commit()
        rows = services.list_invoices(self.conn, member["id"])
        self.assertEqual(rows[0]["first_paid_at"],
                         services._to_local_text(
                             f"{yesterday.isoformat()} 03:00:00"))
        self.assertEqual(rows[0]["last_paid_at"],
                         services._to_local_text(
                             f"{yesterday.isoformat()} 04:00:00"))

    def test_due_date_is_start_when_package_starts_late(self):
        member, _, inv = self.new_invoice(start_date=day(30))
        self.assertEqual(inv["due_date"], day(30))

    def test_zero_invoice_is_paid_and_uncollectable(self):
        # create_plan chan gia 0 nen hoa don 0d chi co tu du lieu cu.
        member, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], total_vnd=0, discount_vnd=0,
                        paid_vnd=0, status="unpaid")
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["total_vnd"], 0)
        self.assertEqual(got["status"], "paid")
        with self.assertRaises(GymError):
            self.pay(inv["id"], 1000)


class DeletePaymentTest(_Base):
    def test_delete_orphan_payment_ok(self):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (9999, 100000, 'cash')")
        self.conn.commit()
        pid = int(self.conn.execute(
            "SELECT last_insert_rowid()").fetchone()[0])
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.assertTrue(services.delete_payment(
            self.conn, pid, user_id=1)["deleted"])

    def test_delete_payment_bool_id_rejected(self):
        with self.assertRaises(GymError):
            services.delete_payment(self.conn, True)

    def test_delete_payment_with_zero_refund_ok(self):
        member, _, inv = self.new_invoice()
        payment = self.pay(inv["id"], 100000)
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason)"
            " VALUES (?, ?, 0, 'test')", (inv["id"], member["id"]))
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        self.assertTrue(services.delete_payment(
            self.conn, payment["id"], user_id=1)["deleted"])
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)

    def test_delete_payments_restores_debt_stepwise(self):
        _, _, inv = self.new_invoice()
        first = self.pay(inv["id"], 100000)
        second = self.pay(inv["id"], 200000)
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["status"], "paid")
        services.delete_payment(self.conn, second["id"], user_id=1)
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "partial")
        self.assertEqual(services.invoice_debt(got), 200000)
        services.delete_payment(self.conn, first["id"], user_id=1)
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)

    def test_delete_future_payment_leaves_debt(self):
        _, _, inv = self.new_invoice()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', ?)",
            (inv["id"], f"{day(1)} 10:00:00"))
        self.conn.commit()
        pid = int(self.conn.execute(
            "SELECT last_insert_rowid()").fetchone()[0])
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["paid_vnd"], 0)
        services.delete_payment(self.conn, pid, user_id=1)
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["paid_vnd"], 0)
        self.assertEqual(got["status"], "unpaid")

    def test_delete_payment_with_refund_blocked(self):
        member, _, inv = self.new_invoice()
        payment = self.pay(inv["id"], 100000)
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason)"
            " VALUES (?, ?, 50000, 'test')", (inv["id"], member["id"]))
        self.conn.commit()
        with self.assertRaises(GymError):
            services.delete_payment(self.conn, payment["id"], user_id=1)


class CancelRefundTest(_Base):
    def test_cancel_after_full_pay_refunds_unused(self):
        _, sub, inv = self.new_invoice()
        self.pay(inv["id"], 300000)
        used, _ = self.used_one_day(sub)
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi tap"}, user_id=1)
        self.assertEqual(result["refund_vnd"], 300000 - used)
        self.assertEqual(self.refund_total(inv["id"]), 300000 - used)
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["status"], "cancelled")

    def test_cancel_twice_reports_ended_no_double_refund(self):
        _, sub, inv = self.new_invoice()
        self.pay(inv["id"], 300000)
        services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi"}, user_id=1)
        before = self.refund_total(inv["id"])
        with self.assertRaises(GymError) as ctx:
            services.cancel_subscription(
                self.conn, sub["id"], {"reason": "lan 2"}, user_id=1)
        self.assertIn("đã kết thúc", str(ctx.exception))
        self.assertEqual(self.refund_total(inv["id"]), before)

    def test_cancel_partial_pay_wipes_debt_first(self):
        _, sub, inv = self.new_invoice()
        self.pay(inv["id"], 100000)
        used, _ = self.used_one_day(sub)
        unused = 300000 - used
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi"}, user_id=1)
        self.assertEqual(result["refund_vnd"], unused - 200000)
        self.assertEqual(self.refund_total(inv["id"]), unused - 200000)
        self.assertEqual(services.get_invoice(
            self.conn, inv["id"])["status"], "cancelled")

    def test_cancel_without_invoice_ok_no_refund(self):
        _, sub, inv = self.new_invoice()
        self.conn.execute("DELETE FROM invoices WHERE id = ?", (inv["id"],))
        self.conn.commit()
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi"}, user_id=1)
        self.assertEqual(result["refund_vnd"], 0)

    def test_cancel_with_prior_manual_refund_only_refunds_rest(self):
        member, sub, inv = self.new_invoice()
        self.pay(inv["id"], 300000)
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason)"
            " VALUES (?, ?, 50000, 'hoan tay cu')",
            (inv["id"], member["id"]))
        self.conn.commit()
        used, _ = self.used_one_day(sub)
        unused = 300000 - used
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi"}, user_id=1)
        self.assertEqual(result["refund_vnd"], unused - 50000)
        self.assertEqual(self.refund_total(inv["id"]), unused)

    def test_cancel_precancelled_invoice_still_refunds_chain(self):
        # F1: hoa don hien tai da huy san (du lieu cu) nhung chuoi cu
        # da tra du 300k thi phan chua dung van phai hoan.
        member, sub_a, inv_a = self.new_invoice()
        self.pay(inv_a["id"], 300000)
        plan_b = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 12})
        sub_b = services.change_subscription(
            self.conn, sub_a["id"], {"plan_id": plan_b["id"]}, user_id=1)
        rows = services.list_invoices(self.conn, member["id"])
        inv_b = [row for row in rows
                 if row["subscription_id"] == sub_b["id"]][0]
        self.assertEqual(inv_b["discount_vnd"], 300000)
        self.raw_update("invoices", inv_b["id"], status="cancelled")
        result = services.cancel_subscription(
            self.conn, sub_b["id"], {"reason": "nghi"}, user_id=1)
        used_b, _ = self.used_one_day(sub_b)
        self.assertEqual(result["refund_vnd"], 300000 - used_b)
        total_refund = int(self.conn.execute(
            "SELECT COALESCE(SUM(amount_vnd),0) FROM refunds"
            " WHERE member_id = ?", (member["id"],)).fetchone()[0])
        self.assertEqual(total_refund, 300000 - used_b)
        # Hoa don cu tra du 300k chi con giu dung gia tri 1 ngay da dung.
        self.assertEqual(services.get_invoice(
            self.conn, inv_a["id"])["paid_vnd"], used_b)

    def test_cancel_unpaid_no_refund(self):
        member, sub, inv = self.new_invoice()
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "nghi"}, user_id=1)
        self.assertEqual(result["refund_vnd"], 0)
        self.assertEqual(self.refund_total(inv["id"]), 0)


class ReceiptTest(_Base):
    def test_last_paid_at_local_matches_list(self):
        _, _, inv = self.new_invoice()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', '2026-12-10 17:30:00')",
            (inv["id"],))
        self.conn.commit()
        got = services.get_invoice(self.conn, inv["id"])
        listed = [item for item in services.list_invoices(self.conn)
                  if item["id"] == inv["id"]][0]
        self.assertEqual(got["last_paid_at"],
                         services._to_local_text("2026-12-10 17:30:00"))
        self.assertEqual(got["last_paid_at"], listed["last_paid_at"])
        self.assertTrue(got["code"].startswith("HD"))

    def test_receipt_debt_after_partial_payment(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 100000)
        got = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(got["paid_vnd"], 100000)
        self.assertEqual(services.invoice_debt(got), 200000)


class VietqrDebtTest(_Base):
    def setUp(self):
        super().setUp()
        services.update_vietqr_settings(self.conn, {
            "bank_code": "MB", "account_number": "0901000099",
            "account_name": "TEST VIETQR"}, user_id=1)

    def test_qr_clamps_to_remaining_debt_after_partial(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 100000)
        fresh = services.get_invoice(self.conn, inv["id"])
        url = services.vietqr_url(self.conn, fresh, 300000)
        self.assertIsNotNone(url)
        self.assertIn("amount=200000", url)

    def test_qr_clamps_after_cancel_wipe(self):
        _, _, inv = self.new_invoice()
        self.pay(inv["id"], 100000)
        self.raw_update("invoices", inv["id"], discount_vnd=100000,
                        cancel_wipe_vnd=100000, status="partial")
        fresh = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(services.invoice_debt(fresh), 100000)
        url = services.vietqr_url(self.conn, fresh, 300000)
        self.assertIsNotNone(url)
        self.assertIn("amount=100000", url)

    def test_qr_none_for_cancelled_invoice(self):
        _, _, inv = self.new_invoice()
        self.raw_update("invoices", inv["id"], status="cancelled")
        fresh = services.get_invoice(self.conn, inv["id"])
        self.assertIsNone(services.vietqr_url(self.conn, fresh, 300000))


if __name__ == "__main__":
    unittest.main()
