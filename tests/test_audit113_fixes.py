"""Vòng rà soát 113 — tiền/hóa đơn sâu lần sáu.

DO1 Hóa đơn/phiếu thu biến thể chèn lúc app đang chạy (mã liên kết,
    số tiền, trạng thái, mã hóa đơn, ngày/giờ BLOB/toàn giác/nhóm
    nghìn/vô hình) bị coi 0/mất hội viên-gói, công nợ lệch hồ sơ.
DO2 Hóa đơn đã hủy biến thể vẫn thu tiền/xóa phiếu/sinh QR được;
    trạng thái rác không suy lại theo số tiền, giảm/credit/giảm nợ
    vượt tổng không kẹp.
DO3 Thu tiền/xóa phiếu/hoàn tiền biến thể không tính lại đúng hóa
    đơn; hủy/đổi gói với hóa đơn biến thể hoàn/credit 0đ.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def legacy_day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).strftime("%d-%m-%Y")


def fullwidth(value: object) -> str:
    return str(value).translate(
        str.maketrans("0123456789", "０１２３４５６７８９"))


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit113.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member113 {self.seq}",
            "phone": f"09000113{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        for existing in services.list_plans(self.conn):
            if existing["duration_months"] == months:
                return existing
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def subscribe(self, member, plan):
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None, "start_date": TODAY.isoformat()})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return sub, invoice

    def raw_update(self, table, row_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE {table} SET {assignments} WHERE id = ?",
            (*fields.values(), row_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")


class InvoiceRuntimeVariantTest(_Base):
    def test_variant_invoice_payment_normalized_and_collectable(self):
        member = self.member()
        plan = self.plan()
        sub, invoice = self.subscribe(member, plan)
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
            "method": "cash"}, received_by=1)
        self.raw_update(
            "invoices", invoice["id"],
            member_id=fullwidth(member["id"]),
            subscription_id=str(sub["id"]).encode(),
            total_vnd="３００.０００", discount_vnd=b"50000",
            credit_vnd="２０.０００", cancel_wipe_vnd="１００００",
            paid_vnd="１００.０００", status=" Ｐａｒｔｉａｌ ",
            code=f" ＨＤ{fullwidth(f'{invoice['id']:06d}')}\u200b ",
            due_date=legacy_day(7), note=" Ｇｈｉ\u200b ｃｈｕ ",
            promotion_name_snapshot="\u200b\u202e")
        self.raw_update(
            "payments", payment["id"],
            invoice_id=fullwidth(invoice["id"]),
            amount_vnd="１００.０００", method="ＣＡＳＨ".encode(),
            received_by=fullwidth(1), note=" Ｔｈｕ\u200b ｔｉｅｎ ",
            paid_at=f"{legacy_day(-1)} 10:00:00")

        listed = services.list_invoices(self.conn, member["id"])
        self.assertEqual([item["id"] for item in listed], [invoice["id"]])
        for got in (listed[0], services.get_invoice(self.conn, invoice["id"])):
            json.dumps(got)
            self.assertEqual(got["member_id"], member["id"])
            self.assertEqual(got["subscription_id"], sub["id"])
            self.assertEqual(got["total_vnd"], 300000)
            self.assertEqual(got["discount_vnd"], 50000)
            self.assertEqual(got["credit_vnd"], 20000)
            self.assertEqual(got["cancel_wipe_vnd"], 10000)
            self.assertEqual(got["paid_vnd"], 100000)
            self.assertEqual(got["status"], "partial")
            self.assertEqual(got["code"], f"HD{invoice['id']:06d}")
            self.assertEqual(got["due_date"], day(7))
            self.assertEqual(got["note"], "Ghi chu")
        self.assertEqual(listed[0]["member_name"], member["full_name"])
        self.assertEqual(listed[0]["plan_name"], "1 tháng")
        self.assertIsNone(listed[0]["promotion_name"])
        self.assertEqual(listed[0]["debt_vnd"], 150000)
        self.assertEqual(listed[0]["last_paid_at"][:10], day(-1))
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 150000)
        self.assertEqual(
            services.list_members(self.conn)[0]["debt_vnd"], 150000)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["invoices"][0]["debt_vnd"], 150000)
        self.assertEqual(detail["payments"][0]["amount_vnd"], 100000)

        payments = services.list_payments(self.conn)
        json.dumps(payments)
        self.assertEqual(payments[0]["invoice_id"], invoice["id"])
        self.assertEqual(payments[0]["member_id"], member["id"])
        self.assertEqual(payments[0]["member_name"], member["full_name"])
        self.assertEqual(payments[0]["amount_vnd"], 100000)
        self.assertEqual(payments[0]["method"], "cash")
        self.assertEqual(payments[0]["received_by"], 1)
        self.assertEqual(payments[0]["note"], "Thu tien")

        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 150000,
            "method": "transfer"}, received_by=1)
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["paid_vnd"], 250000)
        self.assertEqual(got["status"], "paid")
        self.assertEqual(services.invoice_debt(got), 0)


class CancelledVariantTest(_Base):
    def test_cancelled_variant_blocks_money_and_garbage_derives(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000},
            received_by=1)
        self.raw_update(
            "invoices", invoice["id"], total_vnd="３００.０００",
            discount_vnd="４００.０００", credit_vnd="５００.０００",
            cancel_wipe_vnd="６００.０００", paid_vnd="１００.０００",
            status=" Ｃａｎｃｅｌｌｅｄ\u200b ")
        self.raw_update(
            "payments", payment["id"],
            invoice_id=fullwidth(invoice["id"]),
            amount_vnd="１００.０００")

        got = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(got["status"], "cancelled")
        self.assertEqual(got["discount_vnd"], 300000)
        self.assertEqual(got["credit_vnd"], 300000)
        self.assertEqual(got["cancel_wipe_vnd"], 0)
        self.assertEqual(got["debt_vnd"], 0)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 0)
        self.assertEqual(services.invoice_debt({
            "status": b"cancelled", "total_vnd": "３００.０００",
            "discount_vnd": 0, "paid_vnd": 0}), 0)
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"], "amount_vnd": 1000},
                received_by=1)
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, payment["id"], 1)

        other = self.member()
        _sub2, invoice2 = self.subscribe(other, self.plan())
        self.raw_update(
            "invoices", invoice2["id"], total_vnd=b"300000",
            discount_vnd="５０.０００", paid_vnd="１００.０００",
            status="unknown")
        # Vòng 128: paid_vnd suy từ sổ phiếu thu, không tin cột lệch sổ.
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, '１００.０００', 'cash')", (invoice2["id"],))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        got2 = services.get_invoice(self.conn, invoice2["id"])
        self.assertEqual(got2["status"], "partial")
        self.assertEqual(services.invoice_debt(got2), 150000)


class PaymentLifecycleVariantTest(_Base):
    def test_delete_variant_payment_recalculates_and_refund_blocks(self):
        member = self.member()
        _sub, invoice = self.subscribe(member, self.plan())
        payment = services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000},
            received_by=1)
        self.raw_update(
            "invoices", invoice["id"], total_vnd="３００.０００",
            paid_vnd="１００.０００", status="Ｐａｒｔｉａｌ",
            member_id=fullwidth(member["id"]))
        self.raw_update(
            "payments", payment["id"],
            invoice_id=str(invoice["id"]).encode(),
            amount_vnd="１００.０００")
        services.delete_payment(self.conn, payment["id"], 1)
        got = services.get_invoice(self.conn, invoice["id"])
        self.assertEqual(got["paid_vnd"], 0)
        self.assertEqual(got["status"], "unpaid")
        self.assertEqual(services.invoice_debt(got), 300000)

        other = self.member()
        _sub2, invoice2 = self.subscribe(other, self.plan())
        payment2 = services.record_payment(self.conn, {
            "invoice_id": invoice2["id"], "amount_vnd": 100000},
            received_by=1)
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_by) VALUES (?, ?, ?, 'r', ?)",
            (str(invoice2["id"]).encode(), fullwidth(other["id"]),
             "２０.０００", fullwidth(1)))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.raw_update(
            "payments", payment2["id"],
            invoice_id=fullwidth(invoice2["id"]),
            amount_vnd="１００.０００")
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, payment2["id"], 1)

    def test_cancel_and_change_variant_invoice_refund_credit(self):
        member = self.member()
        sub, invoice = self.subscribe(member, self.plan())
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 250000},
            received_by=1)
        self.raw_update(
            "invoices", invoice["id"],
            member_id=fullwidth(member["id"]),
            subscription_id=str(sub["id"]).encode(),
            total_vnd="３００.０００", discount_vnd=b"50000",
            credit_vnd="２０.０００", paid_vnd="２５０.０００",
            status="Ｐａｒｔｉａｌ")
        result = services.cancel_subscription(
            self.conn, sub["id"], {"reason": "x"}, 1)
        self.assertEqual(result["refund_vnd"], 250000)
        refund = self.conn.execute(
            "SELECT invoice_id, member_id, amount_vnd FROM refunds"
        ).fetchone()
        self.assertEqual(tuple(refund), (invoice["id"], member["id"], 250000))
        self.assertEqual(
            services.get_invoice(self.conn, invoice["id"])["status"],
            "cancelled")

        other = self.member()
        sub2, invoice2 = self.subscribe(other, self.plan())
        services.record_payment(self.conn, {
            "invoice_id": invoice2["id"], "amount_vnd": 300000},
            received_by=1)
        self.raw_update(
            "invoices", invoice2["id"], total_vnd="３００.０００",
            paid_vnd="３００.０００", status="Ｐａｉｄ",
            subscription_id=fullwidth(sub2["id"]))
        bigger = self.plan(months=3, price=800000)
        new_sub = services.change_subscription(
            self.conn, sub2["id"],
            {"plan_id": bigger["id"], "promotion_id": None}, 1)
        new_invoice = next(
            item for item in services.list_invoices(self.conn, other["id"])
            if item["subscription_id"] == new_sub["id"])
        self.assertGreater(new_invoice["credit_vnd"], 250000)
        self.assertLess(new_invoice["debt_vnd"], 550000)


if __name__ == "__main__":
    unittest.main()
