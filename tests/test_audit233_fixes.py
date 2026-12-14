"""Vòng rà soát 233 — tiền/hóa đơn sâu lần mười sáu
(100/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Khóa payload tiếng Việt/đồng nghĩa thu tiền (ma_hoa_don/so_tien/
  phuong_thuc/ghi_chu, amount/paid_amount) bị bỏ qua; số tiền kèm đơn
  vị đúng trường (100k/100.000đ/0,1tr) bị từ chối như giá gói vòng 231.
- B Vé ngày: giá kèm đơn vị/alias gia_ve_ngay bị từ chối/bỏ qua; bán
  vé alias ho_ten/so_dien_thoai/phuong_thuc/da_thu và giá kỳ vọng kèm
  đơn vị (50k) bị bỏ qua/từ chối, nhãn đã thu/chưa thu bị từ chối.
- C Status hóa đơn hủy biến thể mới (void/voided/đã hủy hóa đơn/hủy
  rồi) và nhãn đã trả/chưa trả/trả một phần không canonical: hóa đơn
  hủy còn nợ/thu tiếp được, mở lại DB sống lại; loại hóa đơn vé tập
  ngày/day pass/dayticket bị đọc thành gói tháng, tách doanh thu sai.
- D Phương thức nhãn mới (nộp/thu tiền mặt, tiền mặt tại phòng, trả
  bằng tiền mặt/chuyển khoản, chuyển tiền, chuyển khoản/quét VietQR,
  banking/e-banking) bị thu tiền từ chối, dữ liệu cũ tách dòng.
- E Số tiền đời cũ lưu kèm đơn vị ngàn/₫ (400 ngàn/400.000₫, credit/
  cancel_wipe 50 ngàn) đọc thành 0 cả runtime lẫn migration; JS hiện
  0đ/mất nợ. Đơn vị sai trường (thu 7 ngày) vẫn chặn.
- F Cài đặt VietQR alias tiếng Việt (ma_ngan_hang/so_tk/
  ten_chu_tai_khoan/ma_sepay) bị bỏ qua lặng lẽ; số tiền QR kèm đơn
  vị (100k) không sinh được QR.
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
        self.db_path = Path(self.tmp.name) / "audit233.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO members(id,code,full_name,phone) "
            "VALUES(1,'HV0001','Member233','0900233001')")
        self.conn.commit()
        services.closing_event().clear()
    def tearDown(self):
        services.closing_event().clear()
        self.conn.close(); self.tmp.cleanup()
    def reopen(self):
        self.conn.close(); self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
    def invoice(self, iid=1, status="unpaid", total=300000, kind="subscription",
                discount=0, credit=0, wipe=0):
        self.conn.execute(
            "INSERT INTO invoices(id,member_id,total_vnd,discount_vnd,"
            "credit_vnd,cancel_wipe_vnd,code,status,invoice_kind) "
            "VALUES(?,1,?,?,?,?,?,?,?)",
            (iid, total, discount, credit, wipe, f"HD{iid:06d}", status, kind))
        self.conn.commit()
    def payment(self, iid=1, amount=100000, method="cash"):
        cur = self.conn.execute(
            "INSERT INTO payments(invoice_id,amount_vnd,method,paid_at) "
            "VALUES(?,?,?,?)", (iid, amount, method, day(-1) + " 03:00:00"))
        self.conn.commit(); return int(cur.lastrowid)

class RecordPaymentAliasUnitTest(_Base):
    def test_vn_keys_and_unit_amount(self):
        self.invoice()
        result = services.record_payment(self.conn, {
            "ma_hoa_don": 1, "so_tien": "100k",
            "phuong_thuc": "chuyển khoản", "ghi_chu": "thu đợt 1"},
            received_by=1)
        self.assertEqual(result["amount_vnd"], 100000)
        self.assertEqual(result["method"], "transfer")
        self.assertEqual(result["note"], "thu đợt 1")
        self.assertEqual(services.get_invoice(self.conn, 1)["paid_vnd"], 100000)
    def test_synonym_amount_units(self):
        self.invoice(total=500000)
        r1 = services.record_payment(self.conn, {
            "hoa_don_id": 1, "paid_amount": "100.000đ", "method": "cash"},
            received_by=1)
        self.assertEqual(r1["amount_vnd"], 100000)
        r2 = services.record_payment(self.conn, {
            "invoice_id": 1, "amount": "0,1tr", "method": "cash"},
            received_by=1)
        self.assertEqual(r2["amount_vnd"], 100000)
        r3 = services.record_payment(self.conn, {
            "invoice_id": 1, "so_tien_thanh_toan": "100 ngàn",
            "method": "cash"}, received_by=1)
        self.assertEqual(r3["amount_vnd"], 100000)
    def test_wrong_unit_guard(self):
        self.invoice()
        with self.assertRaises(GymError):
            services.record_payment(self.conn, {
                "invoice_id": 1, "amount_vnd": "7 ngày", "method": "cash"},
                received_by=1)
        with self.assertRaises(GymError):
            services.record_payment(self.conn, {
                "invoice_id": 1, "amount_vnd": "10%", "method": "cash"},
                received_by=1)
        # Số trần nhóm nghìn/thập phân vẫn chặn như vòng 173.
        for value in ("300.000", "100000.00"):
            with self.assertRaises(GymError, msg=value):
                services.record_payment(self.conn, {
                    "invoice_id": 1, "amount_vnd": value, "method": "cash"},
                    received_by=1)

class DayTicketMoneyTest(_Base):
    def test_price_alias_unit(self):
        result = services.update_day_ticket_price(
            self.conn, {"gia_ve_ngay": "50k"}, user_id=1)
        self.assertEqual(result["price_vnd"], 50000)
        result = services.update_day_ticket_price(
            self.conn, {"gia": "60.000đ"}, user_id=1)
        self.assertEqual(result["price_vnd"], 60000)
        with self.assertRaises(GymError):
            services.update_day_ticket_price(
                self.conn, {"price_vnd": "7 ngày"}, user_id=1)
    def test_sell_vn_keys_paid_label_expected_unit(self):
        services.update_day_ticket_price(
            self.conn, {"price_vnd": 50000}, user_id=1)
        ticket = services.sell_day_ticket(self.conn, {
            "ho_ten": "Khách233", "so_dien_thoai": "0900233002",
            "phuong_thuc": "tiền mặt", "da_thu": "đã thu",
            "gia_ky_vong": "50k"}, user_id=1)
        self.assertEqual(ticket["paid_vnd"], 50000)
        self.assertEqual(ticket["price_vnd"], 50000)
    def test_sell_unpaid_label(self):
        services.update_day_ticket_price(
            self.conn, {"price_vnd": 50000}, user_id=1)
        ticket = services.sell_day_ticket(self.conn, {
            "full_name": "Khách233b", "phone": "0900233003",
            "method": "transfer", "paid": "chưa thu"}, user_id=1)
        self.assertEqual(ticket["paid_vnd"], 0)
        self.assertEqual(ticket["debt_vnd"], 50000)

class InvoiceStatusKindTest(_Base):
    def test_status_new_labels(self):
        for raw, want in [("void", "cancelled"), ("voided", "cancelled"),
                          ("đã hủy hóa đơn", "cancelled"),
                          ("da huy hoa don", "cancelled"),
                          ("hủy rồi", "cancelled"),
                          ("đã trả đủ", "paid"), ("đã trả", "paid"),
                          ("chưa trả", "unpaid"),
                          ("trả một phần", "partial")]:
            self.assertEqual(services._invoice_status(raw), want, raw)
        self.assertEqual(services._invoice_status("quá hạn"), "qua han")
    def test_void_no_debt_no_record_survives_reopen(self):
        self.invoice(status="void"); self.payment()
        inv = services.get_invoice(self.conn, 1)
        self.assertEqual(inv["status"], "cancelled")
        self.assertEqual(services.invoice_debt(inv), 0)
        with self.assertRaises(GymError):
            services.record_payment(self.conn, {
                "invoice_id": 1, "amount_vnd": 1000, "method": "cash"},
                received_by=1)
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT status FROM invoices WHERE id=1").fetchone()[0],
            "cancelled")
    def test_kind_day_ticket_variants(self):
        for raw in ("vé tập ngày", "ve tap ngay", "day pass", "dayticket",
                    "vé ngày tập"):
            self.assertEqual(services._invoice_kind(raw), "day_ticket", raw)
        self.assertEqual(services._invoice_kind("gói tháng"), "subscription")
        self.invoice(kind="vé tập ngày")
        listed = services.list_invoices(self.conn)[0]
        self.assertEqual(listed["invoice_kind"], "day_ticket")
        self.assertEqual(listed["plan_name"], "Vé ngày")

class MethodLabelTest(_Base):
    CASH = ["nộp tiền mặt", "thu tiền mặt", "tiền mặt tại phòng",
            "trả bằng tiền mặt", "thanh toán bằng tiền mặt"]
    TRANSFER = ["chuyển tiền", "trả chuyển khoản",
                "thanh toán bằng chuyển khoản", "chuyển khoản VietQR",
                "quét VietQR", "banking", "e-banking",
                "chuyển khoản qua app ngân hàng"]
    def test_method_new_labels(self):
        for raw in self.CASH:
            self.assertEqual(services._canonical_method(raw), "cash", raw)
        for raw in self.TRANSFER:
            self.assertEqual(services._canonical_method(raw), "transfer", raw)
        self.assertEqual(services._canonical_method("momo"), "momo")
    def test_record_and_legacy_reopen(self):
        self.invoice(total=500000)
        result = services.record_payment(self.conn, {
            "invoice_id": 1, "amount_vnd": 100000,
            "method": "chuyển tiền"}, received_by=1)
        self.assertEqual(result["method"], "transfer")
        self.payment(amount=50000, method="nộp tiền mặt")
        methods = sorted(p["method"] for p in services.list_payments(self.conn))
        self.assertEqual(methods, ["cash", "transfer"])
        self.reopen()
        stored = sorted(r[0] for r in self.conn.execute(
            "SELECT method FROM payments").fetchall())
        self.assertEqual(stored, ["cash", "transfer"])

class LegacyMoneyUnitTest(_Base):
    def test_stored_ngan_dong_symbol(self):
        self.invoice(total="400 ngàn", discount="100.000₫",
                     credit="50 ngàn", wipe="50.000₫")
        inv = services.get_invoice(self.conn, 1)
        self.assertEqual(inv["total_vnd"], 400000)
        self.assertEqual(inv["discount_vnd"], 100000)
        self.assertEqual(inv["credit_vnd"], 50000)
        self.assertEqual(inv["cancel_wipe_vnd"], 50000)
        self.assertEqual(services.invoice_debt(inv), 300000)
        self.reopen()
        row = self.conn.execute(
            "SELECT total_vnd,discount_vnd,credit_vnd,cancel_wipe_vnd "
            "FROM invoices WHERE id=1").fetchone()
        self.assertEqual(tuple(row), (400000, 100000, 50000, 50000))
    def test_stored_payment_ngan(self):
        self.invoice(total=400000)
        self.payment(amount="100 ngàn")
        self.assertEqual(services.get_invoice(self.conn, 1)["paid_vnd"], 100000)
        self.reopen()
        self.assertEqual(self.conn.execute(
            "SELECT amount_vnd FROM payments").fetchone()[0], 100000)

class VietqrAliasAmountTest(_Base):
    def test_settings_vn_aliases(self):
        result = services.update_vietqr_settings(self.conn, {
            "ma_ngan_hang": "MB", "so_tk": "0123456789",
            "ten_chu_tai_khoan": "PHONG TAP 233",
            "ma_sepay": "sepay-token-233"}, user_id=1)
        self.assertEqual(result["bank"], "MB")
        self.assertEqual(result["account"], "0123456789")
        self.assertEqual(result["account_name"], "PHONG TAP 233")
        self.assertTrue(result["sepay_set"])
        self.assertTrue(result["configured"])
    def test_vietqr_amount_unit(self):
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "0123456789",
            "account_name": "PHONG TAP 233"}, user_id=1)
        self.invoice(total=300000)
        inv = services.get_invoice(self.conn, 1)
        url = services.vietqr_url(self.conn, inv, "100k")
        self.assertIsNotNone(url)
        self.assertIn("amount=100000", url)
        self.assertIn("addInfo=HD000001", url)
        self.assertIsNone(services.vietqr_url(self.conn, inv, "7 ngày"))

if __name__ == "__main__":
    unittest.main()
