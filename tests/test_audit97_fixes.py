"""Vòng rà soát 97 — khuyến mại sâu lần năm.

CY1 Đổi gói chọn rõ không áp dụng: dòng "có khuyến mại nhưng chưa áp
    dụng" bỏ mất chính chương trình người mới của gói cũ (đổi gói được
    giữ lại như CX4) nên hồ sơ báo ngày thường.
CY2 Số liệu khuyến mại đời cũ còn cứu được (BLOB, chữ nhóm nghìn/toàn
    giác, benefit_type/applies_to viết hoa thừa khoảng trắng, plan_id
    BLOB) bị coi rác inactive vĩnh viễn.
CY3 Tên khuyến mại/snapshot chỉ ký tự vô hình hiện dòng trống trong
    bảng/hồ sơ/hóa đơn; missed snapshot chứa tên vô hình/xuống dòng/trùng.
CY4 Dashboard active_promotions giữ chương trình gắn gói đã xóa/ngừng
    bán, chiếm chỗ top 3 của chương trình áp dụng được.
"""

from __future__ import annotations

import json
import sqlite3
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


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit97.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member97 {self.seq}",
            "phone": f"09000097{self.seq:02d}",
        })

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": months})

    def promo(self, name, **kw):
        payload = {
            "name": name, "start_date": day(-1), "end_date": day(30),
            "benefit_type": "bonus_days", "bonus_days": 7,
            "applies_to": "new_member", "usage_limit": 1,
        }
        payload.update(kw)
        return services.create_promotion(self.conn, payload)

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class TestAudit97(_Base):
    def test_change_explicit_none_missed_lists_own_new_member_promo(self):
        member = self.member()
        plan1 = self.plan(1)
        plan2 = self.plan(3, 400000)
        promo = self.promo("OwnBonus")
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan1["id"]})
        self.assertEqual(sub["promotion_id"], promo["id"])
        changed = services.change_subscription(
            self.conn, sub["id"],
            {"plan_id": plan2["id"], "promotion_id": None})
        self.assertIsNone(changed["promotion_id"])
        rows = services.list_subscriptions(self.conn, member["id"])
        changed_row = next(r for r in rows if r["id"] == changed["id"])
        self.assertEqual(changed_row["missed_promotions"], ["OwnBonus"])

    def test_legacy_promotion_recoverable_values_reactivate(self):
        # DB đời cũ: bảng promotions chưa có CHECK benefit/applies,
        # số lưu BLOB/chữ nhóm nghìn/toàn giác như import từ bảng tính.
        self.conn.close()
        raw = sqlite3.connect(self.db_path)
        raw.execute("DROP TABLE promotions")
        raw.execute(
            "CREATE TABLE promotions (id INTEGER PRIMARY KEY, name TEXT,"
            " start_date TEXT, end_date TEXT, plan_id, benefit_type TEXT,"
            " discount_value, bonus_days, applies_to TEXT, usage_limit,"
            " is_active INTEGER, created_at TEXT, updated_at TEXT,"
            " deleted_at TEXT, version INTEGER)")
        raw.execute(
            "INSERT INTO promotions VALUES (1,'LegacyBonus',?, ?,NULL,"
            " ' Bonus_Days ',0,?,' New_Member ',?,1,"
            " CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,NULL,0)",
            (day(-1), day(30), b"7", b"5"))
        raw.execute(
            "INSERT INTO promotions VALUES (2,'LegacyPct',?, ?,?,"
            " 'discount_percent',?,0,'all',NULL,1,"
            " CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,NULL,0)",
            (day(-1), day(30), b"1", b"20"))
        raw.execute(
            "INSERT INTO promotions VALUES (3,'LegacyFixed',?, ?,NULL,"
            " 'discount_fixed','300.000',0,'all','５',1,"
            " CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,NULL,0)",
            (day(-1), day(30)))
        raw.commit()
        raw.close()
        self.conn = init_db(self.db_path)
        plan = self.plan(1)  # id 1, khớp plan_id BLOB của LegacyPct
        promos = {p["name"]: p for p in services.list_promotions(self.conn)}
        bonus = promos["LegacyBonus"]
        self.assertEqual(bonus["status"], "active")
        self.assertEqual(bonus["benefit_type"], "bonus_days")
        self.assertEqual(bonus["applies_to"], "new_member")
        self.assertEqual(bonus["bonus_days"], 7)
        self.assertEqual(bonus["usage_limit"], 5)
        pct = promos["LegacyPct"]
        self.assertEqual(pct["status"], "active")
        self.assertEqual(pct["plan_id"], plan["id"])
        self.assertEqual(pct["discount_value"], 20)
        fixed = promos["LegacyFixed"]
        self.assertEqual(fixed["status"], "active")
        self.assertEqual(fixed["discount_value"], 300000)
        self.assertEqual(fixed["usage_limit"], 5)
        member = self.member()
        best = services.best_promotion(self.conn, plan["id"], member["id"])
        self.assertIsNotNone(best)
        # Tặng 7 ngày gói 300k/1 tháng quy đổi 70k, giảm cố định 300k
        # kẹp theo giá gói thắng.
        self.assertEqual(best["name"], "LegacyFixed")

    def test_invisible_promotion_and_snapshot_names_fallback(self):
        plan = self.plan(1)
        self.conn.execute(
            "INSERT INTO promotions(name,start_date,end_date,benefit_type,"
            "discount_value,applies_to,is_active) VALUES (?,?,?,?,?,?,1)",
            ("\u200b\u202e", day(-1), day(30), "discount_percent", 50, "all"))
        self.conn.commit()
        member = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        promo_id = self.conn.execute(
            "SELECT id FROM promotions").fetchone()[0]
        self.conn.execute(
            "UPDATE subscriptions SET promotion_id=?,"
            " promotion_name_snapshot=?,"
            " missed_promotions_snapshot=? WHERE id=?",
            (promo_id, "\u200b",
             json.dumps(["\u200b", "A\nB", "A\nB", 123, "  "]),
             sub["id"]))
        self.conn.execute(
            "UPDATE invoices SET promotion_id=?,"
            " promotion_name_snapshot=?"
            " WHERE subscription_id=?", (promo_id, "\u200b", sub["id"]))
        self.conn.commit()
        self.reopen()
        promos = services.list_promotions(self.conn)
        self.assertEqual(promos[0]["name"], "Khuyến mại không tên")
        rows = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(rows[0]["promotion_name"], "Khuyến mại không tên")
        self.assertEqual(rows[0]["missed_promotions"], ["A B"])
        invoice = next(
            i for i in services.list_invoices(self.conn)
            if i["subscription_id"] == sub["id"])
        self.assertEqual(invoice["promotion_name"], "Khuyến mại không tên")

    def test_dashboard_excludes_dead_or_inactive_plan_promotions(self):
        usable_plan = self.plan(1)
        dead_plan = self.plan(3)
        inactive_plan = self.plan(6)
        for i in range(3):
            self.promo(f"Usable{i}", applies_to="all", usage_limit=None,
                       plan_id=usable_plan["id"])
        for i in range(3):
            self.promo(f"Dead{i}", applies_to="all", usage_limit=None,
                       plan_id=dead_plan["id"])
        self.promo("InactivePlan", applies_to="all", usage_limit=None,
                   plan_id=inactive_plan["id"])
        services.delete_plan(self.conn, dead_plan["id"])
        services.update_plan(
            self.conn, inactive_plan["id"], {"is_active": 0})
        names = [p["name"] for p in
                 services.dashboard(self.conn)["active_promotions"]]
        self.assertEqual(
            sorted(names), ["Usable0", "Usable1", "Usable2"])


if __name__ == "__main__":
    unittest.main()
