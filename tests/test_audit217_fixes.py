"""Vòng rà soát 217 — khuyến mại sâu lần mười lăm (84/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa (probe217.py):
- A Tên khuyến mại chỉ ký hiệu/emoji (⭐/🏋️) bị từ chối, tên đời cũ
  hiện "Khuyến mại không tên", snapshot đăng ký/hóa đơn và dòng bỏ lỡ
  mất tên thật, chương trình gắn gói tên ⭐ hiện "(gói đã xóa)".
- B benefit_type/applies_to tiếng Việt như nhãn giao diện ('giảm phần
  trăm', 'tặng thêm ngày tập', 'hội viên mới', 'gia hạn') hoặc chèn
  dấu tổ hợp bị từ chối/inactive ở payload, dữ liệu lưu, migration, JS.
- C is_active 'đang chạy'/'đang áp dụng'/'đang diễn ra' đọc thành tắt
  (payload bị từ chối), 'đã kết thúc'/'tạm dừng' không nhận là tắt.
- D (JS) status khuyến mại tiếng Việt 'đang chạy'/'sắp chạy'/'hết hạn'
  không vào danh sách chọn tốt nhất, badge hiện nguyên văn.
- E Migration mở lại DB: plan_id chèn dấu tổ hợp bị hạ NULL + tắt
  chương trình, số giảm/suất chèn dấu tổ hợp không chuẩn hóa.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db
from app.services import GymError

TODAY = date.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit217.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        self.months = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self) -> None:
        self.conn.close()
        self.conn = init_db(self.db_path)

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member217 {self.seq}",
            "phone": f"0900217{self.seq:03d}"})

    def plan(self, **kw):
        self.months += 1
        payload = {"price_vnd": 300000, "duration_months": self.months}
        payload.update(kw)
        return services.create_plan(self.conn, payload)

    def promo(self, **kw):
        payload = {
            "name": "KM217", "start_date": day(-5), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all", "usage_limit": None}
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def raw_update(self, promo_id, **fields):
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute("PRAGMA foreign_keys = OFF")
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE promotions SET {assignments} WHERE id = ?",
            (*fields.values(), promo_id))
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")
        self.conn.commit()


class SymbolNameTest(_Base):
    def test_create_symbol_name(self):
        self.assertEqual(self.promo(name="⭐")["name"], "⭐")
        self.assertEqual(self.promo(name="🏋️")["name"], "🏋")

    def test_stored_symbol_name_and_reopen(self):
        promo = self.promo()
        self.raw_update(promo["id"], name="⭐")
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["name"], "⭐")
        self.reopen()
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["name"], "⭐")

    def test_symbol_plan_name_not_deleted(self):
        plan = self.plan(name="⭐")
        promo = self.promo(plan_id=plan["id"])
        self.assertEqual(promo["plan_name"], "⭐")
        self.assertTrue(promo["plan_usable"])

    def test_symbol_snapshot_and_missed(self):
        plan = self.plan()
        promo = self.promo(name="⭐")
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_name"], "⭐")
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["promotion_name"], "⭐")
        self.assertEqual(invoice["promotion_name_snapshot"], "⭐")
        member2 = self.member()
        services.create_subscription(self.conn, {
            "member_id": member2["id"], "plan_id": plan["id"],
            "promotion_id": None})
        rows = services.list_subscriptions(self.conn, member2["id"])
        self.assertEqual(rows[0]["missed_promotions"], ["⭐"])

    def test_legacy_symbol_snapshot_rows(self):
        plan = self.plan()
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.conn.execute(
            "UPDATE subscriptions SET promotion_name_snapshot = '⭐',"
            " missed_promotions_snapshot = ? WHERE id = ?",
            (json.dumps(["⭐", "🏋️", "---"]), sub["id"]))
        self.conn.execute(
            "UPDATE invoices SET promotion_name_snapshot = '⭐'"
            " WHERE subscription_id = ?", (sub["id"],))
        self.conn.commit()
        row = services.list_subscriptions(self.conn, member["id"])[0]
        self.assertEqual(row["promotion_name"], "⭐")
        self.assertEqual(row["missed_promotions"], ["⭐", "🏋"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["promotion_name"], "⭐")
        self.reopen()
        row = services.list_subscriptions(self.conn, member["id"])[0]
        self.assertEqual(row["promotion_name"], "⭐")

    def test_placeholder_name_guard(self):
        with self.assertRaises(GymError):
            self.promo(name="---")
        with self.assertRaises(GymError):
            self.promo(name="́̀")


class VietnameseEnumTest(_Base):
    def test_benefit_vietnamese_payload(self):
        cases = [
            ("giảm phần trăm", {"discount_value": 10}, "discount_percent"),
            ("giam phan tram", {"discount_value": 10}, "discount_percent"),
            ("Giảm theo %", {"discount_value": 10}, "discount_percent"),
            ("giảm tiền cố định", {"discount_value": 50000},
             "discount_fixed"),
            ("tặng thêm ngày tập", {"bonus_days": 7}, "bonus_days"),
            ("tặng ngày", {"bonus_days": 7}, "bonus_days"),
        ]
        for raw, extra, want in cases:
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.promo(benefit_type=raw, **extra)["benefit_type"],
                    want)

    def test_benefit_combining_payload(self):
        self.assertEqual(self.promo(
            benefit_type="discount_percént",
            discount_value=10)["benefit_type"], "discount_percent")
        self.assertEqual(self.promo(
            benefit_type="bonus_dáys",
            bonus_days=7)["benefit_type"], "bonus_days")

    def test_applies_vietnamese_payload(self):
        cases = [
            ("tất cả", "all"), ("mọi đăng ký", "all"),
            ("hội viên mới", "new_member"),
            ("thành viên mới", "new_member"),
            ("người mới", "new_member"),
            ("chỉ thành viên mới đăng ký lần đầu", "new_member"),
            ("gia hạn", "renewal"), ("chỉ thành viên gia hạn", "renewal"),
            ("new_membér", "new_member"), ("renéwal", "renewal"),
        ]
        for raw, want in cases:
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.promo(applies_to=raw)["applies_to"], want)

    def test_stored_vietnamese_enum_active_and_reopen(self):
        promo = self.promo()
        self.raw_update(
            promo["id"], benefit_type="giảm phần trăm",
            applies_to="gia hạn", discount_value=10)
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["benefit_type"], "discount_percent")
        self.assertEqual(got["applies_to"], "renewal")
        self.assertEqual(got["status"], "active")
        self.assertTrue(got["values_valid"])
        self.reopen()
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["benefit_type"], "discount_percent")
        self.assertEqual(got["status"], "active")

    def test_stored_combining_enum(self):
        promo = self.promo()
        self.raw_update(
            promo["id"], benefit_type="discount_percént",
            applies_to="new_membér", discount_value=10)
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["benefit_type"], "discount_percent")
        self.assertEqual(got["applies_to"], "new_member")
        self.assertEqual(got["status"], "active")
        self.reopen()
        self.assertEqual(
            services.get_promotion(self.conn, promo["id"])["status"],
            "active")

    def test_enum_garbage_guard(self):
        with self.assertRaises(GymError):
            self.promo(benefit_type="giảm gì đó")
        with self.assertRaises(GymError):
            self.promo(applies_to="khách VIP")

    def test_best_auto_applies_vietnamese_bonus(self):
        plan = self.plan()
        self.promo(name="⭐", benefit_type="tặng thêm ngày tập",
                   bonus_days=7, applies_to="hội viên mới",
                   is_active="đang chạy")
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_name"], "⭐")
        self.assertEqual(sub["bonus_days_applied"], 7)


class VietnameseActiveTest(_Base):
    def test_payload_running_is_on(self):
        for raw in ("đang chạy", "dang chay", "đang áp dụng",
                    "đang diễn ra", "đang hoạt động"):
            with self.subTest(raw=raw):
                promo = self.promo(is_active=raw)
                self.assertEqual(promo["is_active"], 1)
                self.assertEqual(promo["status"], "active")

    def test_payload_ended_is_off(self):
        for raw in ("đã kết thúc", "ngừng chạy", "tạm dừng", "đã tắt"):
            with self.subTest(raw=raw):
                promo = self.promo(is_active=raw)
                self.assertEqual(promo["is_active"], 0)
                self.assertEqual(promo["status"], "inactive")

    def test_stored_running_and_reopen(self):
        promo = self.promo()
        self.raw_update(promo["id"], is_active="đang chạy")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual((got["is_active"], got["status"]), (1, "active"))
        self.reopen()
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual((got["is_active"], got["status"]), (1, "active"))

    def test_active_garbage_guard(self):
        with self.assertRaises(GymError):
            self.promo(is_active="sắp chạy")


class MigrationCombiningTest(_Base):
    def test_plan_id_and_numbers_combining_reopen(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"], usage_limit=1)
        self.raw_update(
            promo["id"], plan_id=f"{plan['id']}́",
            discount_value="100000️", usage_limit="1́")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["status"], "active")
        self.reopen()
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["plan_id"], plan["id"])
        self.assertEqual(got["discount_value"], 100000)
        self.assertEqual(got["usage_limit"], 1)
        self.assertEqual(got["is_active"], 1)
        self.assertEqual(got["status"], "active")
        raw = self.conn.execute(
            "SELECT plan_id, discount_value, usage_limit FROM promotions"
            " WHERE id = ?", (promo["id"],)).fetchone()
        self.assertEqual(tuple(raw), (plan["id"], 100000, 1))

    def test_fraction_guard_still_inactive(self):
        promo = self.promo()
        self.raw_update(promo["id"], discount_value="100.5́")
        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["status"], "inactive")
        self.assertFalse(got["values_valid"])


if __name__ == "__main__":
    unittest.main()
