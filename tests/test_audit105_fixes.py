"""Vòng 105: báo cáo/dashboard/chuông sâu lần năm.

Lỗi tái hiện trước khi sửa:
- Doanh thu theo phương thức tách dòng theo biến thể hoa/toàn giác/
  BLOB của method, bytes làm JSON báo cáo vỡ; tên gói snapshot toàn
  giác tách dòng với tên thường cùng gói.
- Lượt vào result biến thể, buổi PT/lớp status biến thể không vào
  lượt vào/giờ cao điểm/đang trong phòng/PT hôm nay/số đã đặt chỗ.
- Hội viên is_locked='false'/deleted_at='' và gói status biến thể
  biến mất khỏi sắp hết hạn/at-risk; gói deleted_at='' mất khỏi gói
  phổ biến; tên hội viên BLOB làm JSON dashboard vỡ.
- Chuông mặt lạ bỏ lượt rejected biến thể và đếm trùng mã toàn giác
  với mã thường của cùng một mặt.
- Mở lại DB phá is_locked/is_active toàn giác 'ｙｅｓ' thành 0 (hội
  viên khóa thành mở, gói đang bán thành ngưng bán); source quét
  mặt toàn giác không canonical.
- Dashboard trả nguyên BLOB ở danh sách trong phòng/lớp hôm nay
  làm JSON vỡ, tên PT vô hình hiện dòng trống.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit105Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self._phone = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội viên"):
        self._phone += 1
        return services.create_member(self.conn, {
            "full_name": f"{name} {self._phone}",
            "phone": f"090800{self._phone:04d}",
        })

    def plan(self, months=1, name=None):
        return services.create_plan(self.conn, {
            "name": name or f"{months} tháng",
            "price_vnd": 300000 * months,
            "duration_months": months,
        })

    def subscribe(self, member, plan, **extra):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)


class ReportGroupingTest(Audit105Base):
    def test_by_method_and_by_plan_variants_grouped(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        for amount, method in ((100000, " Cash "), (50000, "ＣＡＳＨ"),
                               (30000, b"cash"), (20000, "transfer\u200b")):
            self.conn.execute(
                "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
                " VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                (invoice["id"], amount, method))
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot = '１ tháng'"
            " WHERE id = ?", (sub["id"],))
        self.conn.commit()

        report = services.report_summary(self.conn)
        json.dumps(report)
        by_method = {row["method"]: row for row in report["by_method"]}
        self.assertEqual(by_method["cash"]["total_count"], 3)
        self.assertEqual(by_method["cash"]["total_vnd"], 180000)
        self.assertEqual(by_method["transfer"]["total_vnd"], 20000)
        plan_rows = [r for r in report["by_plan"]
                     if r["plan_name"] == "1 tháng"]
        self.assertEqual(len(plan_rows), 1)
        self.assertEqual(plan_rows[0]["revenue_vnd"], 200000)
        self.assertIsInstance(plan_rows[0]["revenue_vnd"], int)


class StatusVariantCountsTest(Audit105Base):
    def test_checkin_pt_class_status_variants_counted(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        today = services.today().isoformat()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, CURRENT_TIMESTAMP,"
            " ' Accepted ', 'ｆａｃｅ')", (member["id"], sub["id"]))
        self.conn.execute("INSERT INTO trainers(full_name) VALUES ('PT A')")
        trainer_id = self.conn.execute(
            "SELECT max(id) FROM trainers").fetchone()[0]
        self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at,"
            " status) VALUES (?, ?, ?, ' Scheduled ')",
            (trainer_id, member["id"], f"{today} 10:00:00"))
        self.conn.execute(
            "INSERT INTO class_sessions(title, trainer_id, starts_at,"
            " capacity) VALUES ('Yoga', ?, ?, 20)",
            (trainer_id, f"{today} 18:00:00"))
        class_id = self.conn.execute(
            "SELECT max(id) FROM class_sessions").fetchone()[0]
        self.conn.execute(
            "INSERT INTO class_bookings(session_id, member_id, status)"
            " VALUES (?, ?, ' Booked ')", (class_id, member["id"]))
        self.conn.commit()

        report = services.report_summary(self.conn)
        self.assertEqual(report["checkins"], 1)
        self.assertEqual(report["inside_now"], 1)
        self.assertEqual(sum(r["total"] for r in report["peak_hours"]), 1)
        dash = services.dashboard(self.conn)
        json.dumps(dash)
        self.assertEqual(dash["checkins_today"], 1)
        self.assertEqual(dash["inside_now"], 1)
        self.assertEqual(dash["inside_list"][0]["source"], "face")
        self.assertEqual(dash["pt_sessions_today"], 1)
        self.assertEqual(dash["classes_today"][0]["booked_count"], 1)


class LegacyFlagsDashboardTest(Audit105Base):
    def test_expiring_at_risk_popular_legacy_flags(self):
        plan = self.plan()
        today = services.today()
        expiring_ids = []
        for sql, target in (
            ("UPDATE members SET is_locked = 'false' WHERE id = ?", "member"),
            ("UPDATE members SET deleted_at = '' WHERE id = ?", "member"),
            ("UPDATE subscriptions SET status = ' Active ' WHERE id = ?", "sub"),
        ):
            member = self.member()
            sub = self.subscribe(member, plan)
            self.conn.execute(
                "UPDATE subscriptions SET end_date = ? WHERE id = ?",
                ((today + timedelta(days=5)).isoformat(), sub["id"]))
            self.conn.execute(
                sql, (member["id"] if target == "member" else sub["id"],))
            expiring_ids.append(member["id"])
        # Tên BLOB không được làm vỡ JSON dashboard/chuông.
        blob_member = self.member()
        blob_sub = self.subscribe(blob_member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((today + timedelta(days=3)).isoformat(), blob_sub["id"]))
        self.conn.execute(
            "UPDATE members SET full_name = ? WHERE id = ?",
            (b"An Blob", blob_member["id"]))
        expiring_ids.append(blob_member["id"])
        # At-risk: is_locked dạng chữ + tên vô hình vẫn liệt kê có tên.
        risk = self.member()
        self.subscribe(
            risk, plan,
            start_date=(today - timedelta(days=20)).isoformat())
        self.conn.execute(
            "UPDATE members SET is_locked = 'false', full_name = ?"
            " WHERE id = ?", ("\u200b", risk["id"]))
        # Gói phổ biến: deleted_at rỗng là chưa xóa.
        ghost_plan = self.plan(months=2, name="Gói ma")
        self.conn.execute(
            "UPDATE plans SET deleted_at = '' WHERE id = ?",
            (ghost_plan["id"],))
        self.conn.commit()

        dash = services.dashboard(self.conn)
        json.dumps(dash)
        json.dumps(services.get_notifications(self.conn))
        found = {row["member_id"] for row in dash["expiring_soon"]}
        self.assertTrue(set(expiring_ids) <= found, found)
        self.assertIn(ghost_plan["id"],
                      {row["id"] for row in dash["popular_plans"]})
        report = services.report_summary(self.conn)
        json.dumps(report)
        risk_rows = [r for r in report["at_risk"] if r["id"] == risk["id"]]
        self.assertEqual(len(risk_rows), 1)
        self.assertTrue(risk_rows[0]["full_name"].strip("\u200b "))


class UnknownFaceBellTest(Audit105Base):
    def test_rejected_variant_and_fullwidth_code_deduped(self):
        for code, result in (("ＦＡＣＥ9", " Rejected "),
                             ("FACE9", "rejected"),
                             ("FACE10", "ＲＥＪＥＣＴＥＤ")):
            self.conn.execute(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result, occurred_at) VALUES (NULL, ?, ?,"
                " CURRENT_TIMESTAMP)", (code, result))
        self.conn.commit()
        face = [n for n in services.get_notifications(self.conn)
                if n["kind"] == "face"]
        self.assertEqual(len(face), 1)
        self.assertTrue(face[0]["title"].startswith("2 "), face)


class ReopenLegacyFlagsTest(Audit105Base):
    def test_fullwidth_yes_flags_survive_reopen(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE members SET is_locked = 'ｙｅｓ' WHERE id = ?",
            (member["id"],))
        self.conn.execute(
            "UPDATE plans SET is_active = 'ｙｅｓ' WHERE id = ?",
            (plan["id"],))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, CURRENT_TIMESTAMP,"
            " 'accepted', 'ｆａｃｅ')", (member["id"], sub["id"]))
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.assertEqual(self.conn.execute(
            "SELECT is_locked FROM members WHERE id = ?",
            (member["id"],)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT is_active FROM plans WHERE id = ?",
            (plan["id"],)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT source FROM checkins").fetchone()[0], "face")


class DashboardRawBlobTest(Audit105Base):
    def test_inside_and_classes_blob_fields_json_safe(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        today = services.today().isoformat()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source, note) VALUES (?, ?, CURRENT_TIMESTAMP,"
            " 'accepted', ?, ?)",
            (member["id"], sub["id"], b"face", b"note"))
        self.conn.execute(
            "INSERT INTO trainers(full_name) VALUES (?)", ("\u200b",))
        trainer_id = self.conn.execute(
            "SELECT max(id) FROM trainers").fetchone()[0]
        self.conn.execute(
            "INSERT INTO class_sessions(title, trainer_id, starts_at,"
            " capacity, note) VALUES (?, ?, ?, '２０', ?)",
            (b"Yoga Blob", trainer_id, f"{today} 18:00:00", b"n"))
        self.conn.commit()

        dash = services.dashboard(self.conn)
        json.dumps(dash)
        self.assertEqual(dash["inside_list"][0]["source"], "face")
        cls = dash["classes_today"][0]
        self.assertEqual(cls["title"], "Yoga Blob")
        self.assertEqual(cls["capacity"], 20)
        self.assertTrue(cls["trainer_name"].strip("\u200b "))


if __name__ == "__main__":
    unittest.main()
