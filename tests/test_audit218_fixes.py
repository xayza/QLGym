"""Vòng rà soát 218 — tiền/hóa đơn sâu lần mười lăm (85/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa (probe218.py):
- A Status hóa đơn tiếng Việt như nhãn giao diện ('đã hủy'/'đã thanh
  toán'/'chưa thanh toán'/'thanh toán một phần', kể cả không dấu) không
  canonical: hóa đơn đã hủy còn nợ, thu tiếp/xóa phiếu/sinh QR/in biên
  nhận được, mở lại DB migration ghi thành partial/unpaid; status chèn
  dấu tổ hợp 'cancel\\u0301led' runtime là cancelled nhưng migration
  mở lại DB ghi đè thành unpaid, hóa đơn hủy sống lại.
- B Phương thức nhãn giao diện 'Chuyển khoản (quét QR)'/'quét QR'/
  'chuyển khoản ngân hàng' bị thu tiền từ chối, dữ liệu cũ tách dòng
  báo cáo/hiện nguyên văn cả runtime, migration, JS.
- C Mã HD chèn dấu tổ hợp (H\\u0301D000781) hoặc viết HĐ000781 bị rơi
  về mã theo id, mở lại DB dedupe sinh lại mã khác mã đã in.
"""
from __future__ import annotations
import tempfile, unittest
from datetime import date, timedelta
from pathlib import Path
from app import services
from app.db import init_db
from app.services import GymError

TODAY = date.today()
def day(off): return (TODAY + timedelta(days=off)).isoformat()

class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit218.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("INSERT INTO members(id,code,full_name,phone) VALUES(1,'HV0001','Member218','0900218001')")
        self.conn.commit()
    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()
    def reopen(self):
        self.conn.close(); self.conn = init_db(self.db_path)
    def invoice(self, iid=1, code="HD000001", status="unpaid", total=300000, due=None):
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO invoices(id,member_id,total_vnd,code,status,due_date) VALUES(?,1,?,?,?,?)",
            (iid, total, code, status, due))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.commit()
    def payment(self, iid=1, amount=100000, method="cash"):
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        cur = self.conn.execute(
            "INSERT INTO payments(invoice_id,amount_vnd,method,paid_at) VALUES(?,?,?,?)",
            (iid, amount, method, day(-1) + " 03:00:00"))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.commit(); return int(cur.lastrowid)

class InvoiceStatusVietnameseTest(_Base):
    def test_status_labels_canonical(self):
        for raw, want in [("đã hủy","cancelled"),("da huy","cancelled"),
                          ("Đã Hủy","cancelled"),("cancel\u0301led","cancelled"),
                          ("đã thanh toán","paid"),("da thanh toan","paid"),
                          ("chưa thanh toán","unpaid"),("chua thanh toan","unpaid"),
                          ("thanh toán một phần","partial"),
                          ("thanh toan mot phan","partial")]:
            self.assertEqual(services._invoice_status(raw), want, raw)
    def test_status_unknown_guard(self):
        self.assertEqual(services._invoice_status("quá hạn"), "qua han")
        self.assertEqual(services._invoice_status("lạ"), "la")
    def test_cancelled_vn_no_debt_no_record_no_delete(self):
        self.invoice(status="đã hủy", due=day(-3))
        pid = self.payment()
        inv = services.get_invoice(self.conn, 1)
        self.assertEqual(inv["status"], "cancelled")
        self.assertEqual(services.invoice_debt(inv), 0)
        listed = services.list_invoices(self.conn)[0]
        self.assertFalse(listed["overdue"])
        self.assertEqual(listed["debt_vnd"], 0)
        with self.assertRaises(GymError):
            services.record_payment(self.conn, {"invoice_id":1,"amount_vnd":1000,"method":"cash"}, received_by=1)
        with self.assertRaises(GymError):
            services.delete_payment(self.conn, pid, user_id=1)
        pays = services.list_payments(self.conn)
        self.assertEqual(pays[0]["invoice_status"], "cancelled")
    def test_cancelled_vn_survives_reopen(self):
        self.invoice(status="đã hủy"); self.payment()
        self.reopen()
        row = self.conn.execute("SELECT status,paid_vnd FROM invoices WHERE id=1").fetchone()
        self.assertEqual(tuple(row), ("cancelled", 100000))
    def test_cancelled_combining_survives_reopen(self):
        self.invoice(status="cancel\u0301led")
        self.assertEqual(services.get_invoice(self.conn,1)["status"], "cancelled")
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT status FROM invoices WHERE id=1").fetchone()[0], "cancelled")
    def test_paid_label_derives_from_ledger_guard(self):
        # Nhãn 'đã thanh toán' nhưng sổ chưa thu đủ: status suy theo sổ.
        self.invoice(status="đã thanh toán"); self.payment(amount=100000)
        self.assertEqual(services.get_invoice(self.conn,1)["status"], "partial")
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT status FROM invoices WHERE id=1").fetchone()[0], "partial")

class MethodLabelTest(_Base):
    def test_method_labels_canonical(self):
        for raw in ["Chuyển khoản (quét QR)", "quét QR", "chuyển khoản ngân hàng",
                    "chuyen khoan (quet QR)"]:
            self.assertEqual(services._canonical_method(raw), "transfer", raw)
        self.assertEqual(services._canonical_method("momo"), "momo")
    def test_record_payment_ui_label(self):
        self.invoice()
        result = services.record_payment(self.conn, {
            "invoice_id":1,"amount_vnd":100000,
            "method":"Chuyển khoản (quét QR)"}, received_by=1)
        self.assertEqual(result["method"], "transfer")
    def test_legacy_method_label_list_and_reopen(self):
        self.invoice(); self.payment(method="Chuyển khoản (quét QR)")
        self.assertEqual(services.list_payments(self.conn)[0]["method"], "transfer")
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT method FROM payments").fetchone()[0], "transfer")
        self.assertEqual(services.list_payments(self.conn)[0]["method"], "transfer")

class InvoiceCodeCombiningTest(_Base):
    def test_code_combining_and_hd_viet(self):
        for raw in ["H\u0301D000781","HD\u0301000781","HD00078\u03011",
                    "HĐ000781","hđ-000-781"]:
            self.assertEqual(services._canonical_invoice_code(raw, 5), "HD000781", raw)
        self.assertEqual(services._canonical_invoice_code("HD0000012", 1), "HD000001")
    def test_code_combining_survives_reopen(self):
        self.invoice(iid=2, code="H\u0301D000781")
        self.assertEqual(services.get_invoice(self.conn,2)["code"], "HD000781")
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT code FROM invoices WHERE id=2").fetchone()[0], "HD000781")
    def test_code_hd_viet_survives_reopen(self):
        self.invoice(iid=3, code="HĐ000782")
        self.assertEqual(services.get_invoice(self.conn,3)["code"], "HD000782")
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT code FROM invoices WHERE id=3").fetchone()[0], "HD000782")

class GuardTest(_Base):
    def test_due_date_variants_overdue(self):
        self.invoice(due=day(-2))
        self.assertTrue(services.list_invoices(self.conn)[0]["overdue"])
    def test_partial_then_full_paid(self):
        self.invoice()
        services.record_payment(self.conn, {"invoice_id":1,"amount_vnd":100000,"method":"cash"}, received_by=1)
        self.assertEqual(services.get_invoice(self.conn,1)["status"], "partial")
        services.record_payment(self.conn, {"invoice_id":1,"amount_vnd":200000,"method":"Chuyển khoản (quét QR)"}, received_by=1)
        inv = services.get_invoice(self.conn,1)
        self.assertEqual((inv["status"], services.invoice_debt(inv)), ("paid", 0))

if __name__ == "__main__":
    unittest.main()
