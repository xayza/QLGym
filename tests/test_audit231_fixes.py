"""Vòng rà soát 231 — gói/đăng ký sâu lần mười sáu
(98/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Khóa payload tiếng Việt/đồng nghĩa (ten_goi/gia/so_thang,
  ma_hoi_vien/ma_goi, ma_goi_moi khi gia hạn, new_plan_id khi đổi,
  hoi_vien_nhan_id/to_member khi chuyển, so_ngay_bao_luu/ly_do khi
  bảo lưu/hủy, phien_ban/version khi sửa gói) bị bỏ qua lặng lẽ:
  gia hạn dùng gói cũ, khóa lạc quan không chặn bản sửa cũ.
- B is_active nhãn tiếng Việt mới (đang mở/còn mở bán/hoạt động,
  tạm khóa/đã khóa/hết bán/không còn bán) bị từ chối khi nhập và
  đọc thành ngưng bán ở dữ liệu đời cũ.
- C Version dạng v3/#3/version 3 bị coi rác: sửa gói báo phiên bản
  không hợp lệ, version đời cũ lưu v3 đọc thành 0/mở DB nhảy số lạ.
- D Số kèm đơn vị (300k/300.000đ/3 tháng/12 buổi/không giới hạn,
  bảo lưu 7 ngày/1 tuần) bị từ chối; giá đời cũ lưu 300k đọc 0.
- E Status gói tiếng Việt mới (còn hạn/chưa hết hạn/đang còn hạn,
  đã hết hạn/quá hạn, đã hủy gói/hủy rồi, đã đổi rồi) giữ nguyên
  văn: gói còn hạn mất hiệu lực, gói đã hủy gia hạn tiếp được.
- F Lý do bảo lưu/hủy chỉ filler vô hình lưu nguyên vào nhật ký/
  hoàn tiền hiện dòng trống; tên gói chèn filler dính chữ.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit231.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member231 {self.seq}",
            "phone": f"0915231{self.seq:03d}"})

    def plan(self, months=1, price=300000, **extra):
        self.seq += 1
        payload = {"name": f"Gói231 {self.seq}", "price_vnd": price,
                   "duration_months": months}
        payload.update(extra)
        return services.create_plan(self.conn, payload)

    def sub(self, member=None, plan=None):
        member = member or self.member()
        plan = plan or self.plan()
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})


class TestPayloadAliases(_Base):
    def test_plan_vietnamese_and_synonym_keys(self):
        plan = services.create_plan(self.conn, {
            "ten_goi": "Gói VN", "gia": 300000, "so_thang": 3,
            "so_buoi": 12, "mo_ta": "mô tả", "dang_ban": True})
        self.assertEqual(
            (plan["name"], plan["price_vnd"], plan["duration_months"],
             plan["session_limit"], plan["description"],
             plan["is_active"]),
            ("Gói VN", 300000, 3, 12, "mô tả", 1))
        plan2 = services.create_plan(self.conn, {
            "plan_name": "Gói Syn", "price": 200000, "months": 2,
            "sessions": 8, "desc": "x", "active": False})
        self.assertEqual(
            (plan2["name"], plan2["price_vnd"],
             plan2["duration_months"], plan2["session_limit"],
             plan2["is_active"]),
            ("Gói Syn", 200000, 2, 8, 0))
        updated = services.update_plan(self.conn, plan["id"], {
            "gia": 350000, "phien_ban": plan["version"]})
        self.assertEqual(updated["price_vnd"], 350000)
        # phien_ban/version cũ phải chặn như expected_version cũ.
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "price_vnd": 360000, "phien_ban": plan["version"]})
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "price_vnd": 360000, "version": plan["version"]})
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["price_vnd"], 350000)

    def test_subscription_vietnamese_and_synonym_keys(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(self.conn, {
            "ma_hoi_vien": member["id"], "ma_goi": plan["id"],
            "ngay_bat_dau": TODAY.isoformat(), "ma_khuyen_mai": None})
        self.assertEqual(sub["member_id"], member["id"])
        self.assertEqual(sub["plan_id"], plan["id"])
        member2 = self.member()
        sub2 = services.create_subscription(self.conn, {
            "memberId": member2["id"], "plan": plan["id"],
            "start": TODAY.isoformat(), "promotion": None})
        self.assertEqual(sub2["member_id"], member2["id"])

    def test_renew_change_transfer_freeze_cancel_aliases(self):
        member = self.member()
        plan1 = self.plan(months=1)
        plan3 = self.plan(months=3, price=800000)
        sub = self.sub(member, plan1)
        # Gia hạn ma_goi_moi không được lặng lẽ dùng gói cũ.
        renewed = services.renew_subscription(self.conn, sub["id"], {
            "ma_goi_moi": plan3["id"], "promotion_id": None})
        self.assertEqual(renewed["plan_id"], plan3["id"])

        member2 = self.member()
        sub2 = self.sub(member2, plan1)
        changed = services.change_subscription(self.conn, sub2["id"], {
            "new_plan_id": plan3["id"], "promotion_id": None})
        self.assertEqual(changed["plan_id"], plan3["id"])

        member3 = self.member()
        receiver = self.member()
        sub3 = self.sub(member3, plan1)
        frozen = services.freeze_subscription(self.conn, sub3["id"], {
            "so_ngay_bao_luu": 7, "ly_do": "ốm"})
        self.assertEqual(
            frozen["frozen_until"],
            (TODAY + timedelta(days=6)).isoformat())
        services.resume_subscription(self.conn, sub3["id"])
        moved = services.transfer_subscription(self.conn, sub3["id"], {
            "hoi_vien_nhan_id": receiver["id"]})
        self.assertEqual(moved["member_id"], receiver["id"])

        member4 = self.member()
        receiver2 = self.member()
        sub4 = self.sub(member4, plan1)
        moved2 = services.transfer_subscription(self.conn, sub4["id"], {
            "to_member": receiver2["id"]})
        self.assertEqual(moved2["member_id"], receiver2["id"])
        cancelled = services.cancel_subscription(self.conn, sub4["id"], {
            "ly_do": "bận việc"})
        self.assertEqual(cancelled["status"], "cancelled")
        details = [row["detail"] for row in
                   services.list_audit_logs(self.conn, 20)]
        self.assertTrue(any("bận việc" in d for d in details), details)
        self.assertTrue(any("ốm" in d for d in details), details)


class TestActiveLabels(_Base):
    def test_new_vietnamese_labels_input_and_legacy(self):
        cases = [("đang mở", 1), ("còn mở bán", 1), ("hoạt động", 1),
                 ("tạm khóa", 0), ("đã khóa", 0), ("hết bán", 0),
                 ("không còn bán", 0)]
        for index, (label, want) in enumerate(cases):
            plan = services.create_plan(self.conn, {
                "name": f"Nhãn {index}", "price_vnd": 100000,
                "duration_months": 10 + index, "is_active": label})
            self.assertEqual(plan["is_active"], want, label)
            self.conn.execute(
                "INSERT INTO plans(name, price_vnd, duration_months,"
                " is_active) VALUES (?, ?, ?, ?)",
                (f"Cũ {index}", 100000, 40 + index, label))
        self.conn.commit()
        legacy = {p["name"]: p["is_active"]
                  for p in services.list_plans(self.conn)
                  if p["name"].startswith("Cũ ")}
        for index, (label, want) in enumerate(cases):
            self.assertEqual(legacy[f"Cũ {index}"], want, label)
        # Mở lại DB: migration giữ đúng nhãn đang bán, không tắt oan.
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        legacy = {p["name"]: p["is_active"]
                  for p in services.list_plans(self.conn)
                  if p["name"].startswith("Cũ ")}
        for index, (label, want) in enumerate(cases):
            self.assertEqual(legacy[f"Cũ {index}"], want, label)


class TestVersionForms(_Base):
    def test_prefixed_version_input_and_legacy(self):
        plan = self.plan()
        for form in ("v{}", "#{}", "version {}"):
            current = services.get_plan(self.conn, plan["id"])
            updated = services.update_plan(self.conn, plan["id"], {
                "price_vnd": current["price_vnd"] + 10000,
                "expected_version": form.format(current["version"])})
            self.assertEqual(updated["version"], current["version"] + 1)
        # Version cũ dạng v vẫn chặn ghi đè.
        with self.assertRaises(services.GymError):
            services.update_plan(self.conn, plan["id"], {
                "price_vnd": 999000, "expected_version": "v0"})
        # Version đời cũ lưu v3 đọc đúng 3, mở DB không nhảy số lạ.
        self.conn.execute(
            "UPDATE plans SET version = 'v3' WHERE id = ?", (plan["id"],))
        self.conn.commit()
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["version"], 3)
        updated = services.update_plan(self.conn, plan["id"], {
            "price_vnd": 400000, "expected_version": "#3"})
        self.assertEqual(updated["version"], 4)
        self.conn.execute(
            "UPDATE plans SET version = '#5' WHERE id = ?", (plan["id"],))
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["version"], 5)


class TestUnitNumbers(_Base):
    def test_plan_units_and_unlimited_sessions(self):
        plan = services.create_plan(self.conn, {
            "name": "Gói Đơn Vị", "price_vnd": "300.000đ",
            "duration_months": "3 tháng", "session_limit": "12 buổi"})
        self.assertEqual(
            (plan["price_vnd"], plan["duration_months"],
             plan["session_limit"]), (300000, 3, 12))
        plan_k = services.create_plan(self.conn, {
            "name": "Gói K", "price_vnd": "300k", "duration_months": 1})
        self.assertEqual(plan_k["price_vnd"], 300000)
        plan_tr = services.create_plan(self.conn, {
            "name": "Gói Tr", "price_vnd": "1,5tr",
            "duration_months": "1 năm",
            "session_limit": "không giới hạn"})
        self.assertEqual(
            (plan_tr["price_vnd"], plan_tr["duration_months"],
             plan_tr["session_limit"]), (1500000, 12, None))
        updated = services.update_plan(self.conn, plan_k["id"], {
            "price_vnd": "350 nghìn", "session_limit": "20 buổi"})
        self.assertEqual(
            (updated["price_vnd"], updated["session_limit"]),
            (350000, 20))
        # Đơn vị sai trường vẫn chặn.
        with self.assertRaises(services.GymError):
            services.create_plan(self.conn, {
                "name": "Sai Đơn Vị", "price_vnd": "300 tháng",
                "duration_months": 2})
        with self.assertRaises(services.GymError):
            services.create_plan(self.conn, {
                "name": "Sai Đơn Vị 2", "price_vnd": 100000,
                "duration_months": "3 buổi"})

    def test_freeze_units_and_legacy_stored_units(self):
        sub = self.sub()
        frozen = services.freeze_subscription(self.conn, sub["id"], {
            "days": "1 tuần", "reason": "ốm"})
        self.assertEqual(
            frozen["frozen_until"],
            (TODAY + timedelta(days=6)).isoformat())
        services.resume_subscription(self.conn, sub["id"])
        frozen = services.freeze_subscription(self.conn, sub["id"], {
            "days": "7 ngày"})
        self.assertEqual(
            frozen["frozen_until"],
            (TODAY + timedelta(days=6)).isoformat())
        # Giá/thời hạn/buổi đời cũ lưu kèm đơn vị đọc đúng giá trị,
        # đăng ký được, mở DB không về 0.
        self.conn.execute(
            "INSERT INTO plans(name, price_vnd, duration_months,"
            " session_limit, is_active) VALUES (?, ?, ?, ?, 1)",
            ("Gói Cũ Đơn Vị", "300k", "3 tháng", "12 buổi"))
        self.conn.commit()
        legacy = [p for p in services.list_plans(self.conn)
                  if p["name"] == "Gói Cũ Đơn Vị"][0]
        self.assertEqual(
            (legacy["price_vnd"], legacy["duration_months"],
             legacy["session_limit"]), (300000, 3, 12))
        member = self.member()
        sub2 = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": legacy["id"],
            "promotion_id": None})
        self.assertEqual(sub2["sessions_total"], 12)
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        legacy = services.get_plan(self.conn, legacy["id"])
        self.assertEqual(
            (legacy["price_vnd"], legacy["duration_months"],
             legacy["session_limit"]), (300000, 3, 12))


class TestStatusLabels(_Base):
    def test_new_vietnamese_status_legacy(self):
        sub = self.sub()
        cases = [("còn hạn", "active"), ("chưa hết hạn", "active"),
                 ("đang còn hạn", "active"),
                 ("đã hết hạn", "expired"), ("quá hạn", "expired"),
                 ("đã hủy gói", "cancelled"), ("hủy rồi", "cancelled"),
                 ("đã đổi rồi", "changed")]
        for label, want in cases:
            self.conn.execute(
                "UPDATE subscriptions SET status = ? WHERE id = ?",
                (label, sub["id"]))
            self.conn.commit()
            self.assertEqual(
                services.get_subscription(self.conn, sub["id"])["status"],
                want, label)
        # Gói đã hủy ghi tiếng Việt không gia hạn/hủy lại được.
        self.conn.execute(
            "UPDATE subscriptions SET status = 'đã hủy gói' WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.renew_subscription(
                self.conn, sub["id"], {"promotion_id": None})
        with self.assertRaises(services.GymError):
            services.cancel_subscription(self.conn, sub["id"], {})
        # Mở lại DB: migration canonical status tiếng Việt.
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        raw = self.conn.execute(
            "SELECT status FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()[0]
        self.assertEqual(raw, "cancelled")


class TestFillerReason(_Base):
    def test_filler_reason_and_plan_name(self):
        plan = services.create_plan(self.conn, {
            "name": "Gói\u3164A", "price_vnd": 100000,
            "duration_months": 4})
        self.assertEqual(plan["name"], "Gói A")
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        services.freeze_subscription(self.conn, sub["id"], {
            "days": 2, "reason": "\u3164\u3164"})
        services.resume_subscription(self.conn, sub["id"])
        services.cancel_subscription(self.conn, sub["id"], {
            "reason": "\u2800\u3164"})
        details = [row["detail"] for row in
                   services.list_audit_logs(self.conn, 20)]
        for detail in details:
            self.assertNotIn("\u3164", detail)
            self.assertNotIn("\u2800", detail)
        refund_reasons = [row[0] for row in self.conn.execute(
            "SELECT reason FROM refunds").fetchall()]
        for reason in refund_reasons:
            self.assertNotIn("\u3164", reason or "")
            self.assertNotIn("\u2800", reason or "")


if __name__ == "__main__":
    unittest.main()
