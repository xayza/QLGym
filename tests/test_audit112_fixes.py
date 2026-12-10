"""Vòng rà soát 112 — khuyến mại sâu lần sáu.

DN1 Khuyến mại biến thể chèn lúc app đang chạy (deleted_at 'false'/vô
    hình, tên/ngày/gói/loại/đối tượng/số liệu BLOB/toàn giác/nhóm
    nghìn) biến mất khỏi danh sách/dashboard, không tự áp dụng, API
    trả raw/BLOB, gói áp dụng hiện đã xóa oan.
DN2 Số liệu/loại/đối tượng rác thật vẫn inactive, chương trình đã xóa
    thật vẫn bị loại, gói đã xóa thật vẫn không usable.
DN3 Tạo/sửa/xóa khuyến mại nhận biến thể toàn giác, sửa từng phần giữ
    chương trình biến thể và tăng version từ giá trị thật.
DN4 Suất giới hạn biến thể vẫn giữ suất, dòng bỏ lỡ hiện tên sạch và
    không báo bỏ lỡ khi suất đã hết.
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
        self.db_path = Path(self.tmp.name) / "audit112.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member112 {self.seq}",
            "phone": f"09000112{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def promo(self, name="Promo112", **kw):
        payload = {
            "name": name, "start_date": day(-1), "end_date": day(30),
            "benefit_type": "discount_fixed", "discount_value": 100000,
            "applies_to": "all", "usage_limit": 5,
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def raw_update_promo(self, promo_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE promotions SET {assignments} WHERE id = ?",
            (*fields.values(), promo_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")


class PromotionRuntimeVariantTest(_Base):
    def test_variant_promotion_normalized_and_auto_applies(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"])
        self.conn.execute(
            "UPDATE plans SET name = ?, deleted_at = 'false' WHERE id = ?",
            (" Ｇｏｉ ＶＩＰ ", plan["id"]))
        self.conn.commit()
        self.raw_update_promo(
            promo["id"],
            name=" Ｋｈａｉ\u200b ｔｒｕｏｎｇ ",
            start_date=legacy_day(-1), end_date=legacy_day(30),
            plan_id=fullwidth(plan["id"]),
            benefit_type=" Ｄｉｓｃｏｕｎｔ＿Ｆｉｘｅｄ ",
            discount_value="１０００００", bonus_days=b"0",
            applies_to=" Ａｌｌ ", usage_limit="５",
            is_active="ｙｅｓ", version="３", deleted_at="false")

        listed = services.list_promotions(self.conn)
        self.assertEqual([item["id"] for item in listed], [promo["id"]])
        for got in (listed[0], services.get_promotion(self.conn, promo["id"])):
            json.dumps(got)
            self.assertEqual(got["name"], "Khai truong")
            self.assertEqual(got["start_date"], day(-1))
            self.assertEqual(got["end_date"], day(30))
            self.assertEqual(got["plan_id"], plan["id"])
            self.assertEqual(got["plan_name"], "Goi VIP")
            self.assertTrue(got["plan_usable"])
            self.assertEqual(got["benefit_type"], "discount_fixed")
            self.assertEqual(got["discount_value"], 100000)
            self.assertEqual(got["bonus_days"], 0)
            self.assertEqual(got["applies_to"], "all")
            self.assertEqual(got["usage_limit"], 5)
            self.assertEqual(got["used_count"], 0)
            self.assertFalse(got["usage_exhausted"])
            self.assertEqual(got["is_active"], 1)
            self.assertEqual(got["version"], 3)
            self.assertIsNone(got["deleted_at"])
            self.assertEqual(got["status"], "active")
            self.assertTrue(got["values_valid"])

        dashboard_names = [
            item["name"] for item in
            services.dashboard(self.conn)["active_promotions"]]
        self.assertEqual(dashboard_names, ["Khai truong"])

        member = self.member()
        best = services.best_promotion(self.conn, plan["id"], member["id"])
        self.assertEqual(best["id"], promo["id"])
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])
        self.assertEqual(sub["promotion_name"], "Khai truong")
        invoice = next(
            item for item in services.list_invoices(self.conn)
            if item["subscription_id"] == sub["id"])
        self.assertEqual(invoice["discount_vnd"], 100000)
        self.assertEqual(invoice["promotion_name"], "Khai truong")
        self.assertEqual(invoice["debt_vnd"], 200000)

    def test_variant_bonus_usage_limit_and_missed_names(self):
        plan = self.plan()
        promo = self.promo(
            "Bonus112", benefit_type="bonus_days", bonus_days=7,
            discount_value=0, applies_to="new_member", usage_limit=1)
        self.raw_update_promo(
            promo["id"], name=" Ｔａｎｇ\u200b ７ ｎｇａｙ ",
            benefit_type="Ｂｏｎｕｓ＿Ｄａｙｓ", bonus_days=b"7",
            applies_to="Ｎｅｗ＿Ｍｅｍｂｅｒ", usage_limit="１",
            deleted_at="\u200b")

        first = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": first["id"], "plan_id": plan["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])
        self.assertEqual(sub["bonus_days_applied"], 7)
        expected_end = services.subscription_end(TODAY, 1) + timedelta(days=7)
        self.assertEqual(sub["end_date"], expected_end.isoformat())

        got = services.get_promotion(self.conn, promo["id"])
        self.assertEqual(got["used_count"], 1)
        self.assertTrue(got["usage_exhausted"])

        second = self.member()
        self.assertIsNone(
            services.best_promotion(self.conn, plan["id"], second["id"]))
        with self.assertRaises(services.GymError):
            services.validate_promotion_for_subscription(
                self.conn, promo["id"], plan["id"], second["id"])
        second_sub = services.create_subscription(self.conn, {
            "member_id": second["id"], "plan_id": plan["id"],
            "promotion_id": None})
        row = next(
            item for item in services.list_subscriptions(
                self.conn, second["id"])
            if item["id"] == second_sub["id"])
        self.assertEqual(row["missed_promotions"], [])

        # Chương trình còn suất bị bỏ lỡ: snapshot và tính động đều
        # hiện tên đã làm sạch, không hiện toàn giác/vô hình.
        missed_promo = self.promo(
            "Missed112", benefit_type="discount_percent",
            discount_value=10, usage_limit=None)
        self.raw_update_promo(
            missed_promo["id"], name=" Ｇｉａｍ\u200b １０ ",
            benefit_type="Ｄｉｓｃｏｕｎｔ＿Ｐｅｒｃｅｎｔ",
            discount_value="１０", applies_to="Ａｌｌ")
        third = self.member()
        third_sub = services.create_subscription(self.conn, {
            "member_id": third["id"], "plan_id": plan["id"],
            "promotion_id": None})
        rows = services.list_subscriptions(self.conn, third["id"])
        self.assertEqual(rows[0]["missed_promotions"], ["Giam 10"])
        self.conn.execute(
            "UPDATE subscriptions SET missed_promotions_snapshot = NULL"
            " WHERE id = ?", (third_sub["id"],))
        self.conn.commit()
        rows = services.list_subscriptions(self.conn, third["id"])
        self.assertEqual(rows[0]["missed_promotions"], ["Giam 10"])


class PromotionInvalidVariantTest(_Base):
    def test_garbage_stays_inactive_and_deleted_stays_deleted(self):
        plan = self.plan()
        percent = self.promo(
            "Percent150", benefit_type="discount_percent",
            discount_value=20, usage_limit=None)
        bonus = self.promo(
            "BonusHuge", benefit_type="bonus_days", bonus_days=7,
            discount_value=0, usage_limit=None)
        garbage = self.promo("Garbage", usage_limit=None)
        deleted = self.promo("Deleted", usage_limit=None)
        self.raw_update_promo(
            percent["id"], name="\u200b", discount_value=150)
        self.raw_update_promo(bonus["id"], bonus_days=99999)
        self.raw_update_promo(
            garbage["id"], benefit_type="gift_plan", applies_to="vip",
            plan_id="abc", discount_value=b"abc")
        self.raw_update_promo(
            deleted["id"], deleted_at="2026-12-10 00:00:00")

        promos = {
            item["id"]: item for item in services.list_promotions(self.conn)}
        self.assertNotIn(deleted["id"], promos)
        for promo_id in (percent["id"], bonus["id"], garbage["id"]):
            json.dumps(promos[promo_id])
            self.assertEqual(promos[promo_id]["status"], "inactive")
            self.assertFalse(promos[promo_id]["values_valid"])
        self.assertEqual(
            promos[percent["id"]]["name"], "Khuyến mại không tên")
        self.assertEqual(promos[garbage["id"]]["plan_name"], "(gói không hợp lệ)")
        with self.assertRaises(services.GymError):
            services.get_promotion(self.conn, deleted["id"])
        self.assertNotEqual(
            services.promotion_status({
                "deleted_at": "false", "is_active": 1,
                "start_date": day(-1), "end_date": day(1),
                "benefit_type": "discount_percent",
                "discount_value": 10, "applies_to": "all",
            }), "deleted")
        member = self.member()
        self.assertIsNone(
            services.best_promotion(self.conn, plan["id"], member["id"]))

    def test_deleted_plan_variant_still_not_usable(self):
        plan = self.plan()
        promo = self.promo(plan_id=plan["id"], usage_limit=None)
        self.conn.execute(
            "UPDATE plans SET name = ?, deleted_at = ? WHERE id = ?",
            (b"Goi cu", "2026-12-10 00:00:00", plan["id"]))
        self.conn.commit()
        got = services.get_promotion(self.conn, promo["id"])
        json.dumps(got)
        self.assertEqual(got["plan_name"], "Goi cu (đã xóa)")
        self.assertFalse(got["plan_usable"])
        self.assertEqual(
            services.dashboard(self.conn)["active_promotions"], [])


class PromotionCrudVariantTest(_Base):
    def test_create_partial_update_and_delete_variants(self):
        plan = self.plan()
        promo = services.create_promotion(self.conn, {
            "name": " Ｋｈａｉ ｔｒｕｏｎｇ ",
            "start_date": day(-1), "end_date": day(30),
            "plan_id": fullwidth(plan["id"]),
            "benefit_type": " Ｄｉｓｃｏｕｎｔ＿Ｐｅｒｃｅｎｔ ",
            "discount_value": "２０",
            "applies_to": " Ａｌｌ ",
            "usage_limit": "５",
            "is_active": "ｙｅｓ",
        })
        self.assertEqual(promo["name"], "Khai truong")
        self.assertEqual(promo["plan_id"], plan["id"])
        self.assertEqual(promo["benefit_type"], "discount_percent")
        self.assertEqual(promo["discount_value"], 20)
        self.assertEqual(promo["applies_to"], "all")
        self.assertEqual(promo["usage_limit"], 5)
        self.assertEqual(promo["is_active"], 1)
        self.assertEqual(promo["status"], "active")

        self.raw_update_promo(
            promo["id"], benefit_type="Ｄｉｓｃｏｕｎｔ＿Ｐｅｒｃｅｎｔ",
            discount_value=b"20", plan_id=fullwidth(plan["id"]),
            usage_limit="５", version="３", deleted_at="false")
        updated = services.update_promotion(self.conn, promo["id"], {
            "name": "Ten moi", "expected_version": "３"})
        self.assertEqual(updated["name"], "Ten moi")
        self.assertEqual(updated["benefit_type"], "discount_percent")
        self.assertEqual(updated["discount_value"], 20)
        self.assertEqual(updated["plan_id"], plan["id"])
        self.assertEqual(updated["usage_limit"], 5)
        self.assertEqual(updated["version"], 4)
        self.assertEqual(updated["status"], "active")

        services.delete_promotion(self.conn, promo["id"])
        row = self.conn.execute(
            "SELECT version, deleted_at FROM promotions WHERE id = ?",
            (promo["id"],)).fetchone()
        self.assertEqual(row["version"], 5)
        self.assertTrue(row["deleted_at"])
        self.assertEqual(services.list_promotions(self.conn), [])


if __name__ == "__main__":
    unittest.main()
