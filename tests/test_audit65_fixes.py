"""Vòng rà soát 65 — hội viên/hồ sơ sâu lần hai.

BT1 mã tự sinh va mã tay/mã mặt ở tương lai thì thêm hội viên bị chặn
vĩnh viễn (mã kế tiếp luôn là mã đã có người giữ).
BT2 hồ sơ mất lượt đang trong phòng khi có hơn 30 lượt mới hơn; ngày đi
tập có lượt đóng + lượt mở vẫn báo giờ ra như đã về.
BT3 hội viên bảo lưu/xếp hàng/hết buổi: danh sách + hồ sơ báo "Chưa có
gói" dù gói còn hiệu lực; nút tập thử hiện cả khi đã từng tập thử/có gói.
BT4 SĐT di động Việt thiếu số 0 đầu (901234567) thành số khác, trùng
người với 0901234567.
BT5 ký tự điều khiển trong tên/giới tính/ghi chú/mã mặt lưu nguyên.
BT6 sửa hồ sơ gửi avatar rác làm mất ảnh cũ; thanh toán hồ sơ không
biết thuộc hóa đơn đã hủy.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db, normalize_phone


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit65.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Member65 {self.seq}",
                   "phone": f"09000065{self.seq:02d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def plan(self, months=1, sessions=None):
        self.seq += 1
        payload = {"price_vnd": 300000, "duration_months": months + self.seq}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)


class AutoCodeTest(_Base):
    def test_auto_code_skips_manual_future_code(self):
        services.create_member(self.conn, {
            "full_name": "Manual", "phone": "0900006501", "code": "hv0003"})
        second = services.create_member(self.conn, {
            "full_name": "Auto2", "phone": "0900006502"})
        third = services.create_member(self.conn, {
            "full_name": "Auto3", "phone": "0900006503"})
        self.assertEqual(second["code"], "HV0002")
        self.assertNotEqual(third["code"].lower(), "hv0003")
        fourth = services.create_member(self.conn, {
            "full_name": "Auto4", "phone": "0900006504"})
        self.assertNotIn(fourth["code"].lower(),
                         {"hv0002", "hv0003", third["code"].lower()})

    def test_auto_code_skips_face_code(self):
        services.create_member(self.conn, {
            "full_name": "Face", "phone": "0900006511",
            "face_external_id": "HV0002"})
        auto = services.create_member(self.conn, {
            "full_name": "Auto", "phone": "0900006512"})
        self.assertNotEqual(auto["code"], "HV0002")


class DetailOpenCheckinTest(_Base):
    def test_open_checkin_beyond_30_recent(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result, source) VALUES (?, ?, datetime('now', '-3 hours'),"
            " 'accepted', 'manual')", (member["id"], sub["id"]))
        open_id = self.conn.execute(
            "SELECT last_insert_rowid()").fetchone()[0]
        for i in range(35):
            self.conn.execute(
                "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
                " checkout_at, result, source) VALUES (?, ?,"
                " datetime('now', ?), datetime('now', ?), 'accepted', 'manual')",
                (member["id"], sub["id"], f"-{120 - i} minutes",
                 f"-{119 - i} minutes"))
        self.conn.commit()
        detail = services.member_detail(self.conn, member["id"])
        self.assertIsNotNone(detail["open_checkin"])
        self.assertEqual(detail["open_checkin"]["id"], open_id)
        # Lượt mở -3h có thể thuộc ngày địa phương hôm qua gần nửa đêm.
        self.assertTrue(any(row.get("has_open")
                            for row in detail["attendance"]["dates"]))


class CurrentSubscriptionTest(_Base):
    def _listed(self, member_id):
        return next(m for m in services.list_members(self.conn)
                    if m["id"] == member_id)

    def test_frozen_pending_exhausted_have_current_subscription(self):
        plan = self.plan()
        frozen = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": frozen["id"], "plan_id": plan["id"],
            "promotion_id": None})
        services.freeze_subscription(self.conn, sub["id"], {"days": 5}, 1)

        pending = self.member()
        services.create_subscription(self.conn, {
            "member_id": pending["id"], "plan_id": plan["id"],
            "start_date": (date.today() + timedelta(days=10)).isoformat(),
            "promotion_id": None})

        exhausted = self.member()
        session_plan = self.plan(sessions=2)
        sub2 = services.create_subscription(self.conn, {
            "member_id": exhausted["id"], "plan_id": session_plan["id"],
            "promotion_id": None})
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 2 WHERE id = ?",
            (sub2["id"],))
        self.conn.commit()

        for member, status in ((frozen, "frozen"), (pending, "pending"),
                               (exhausted, "expired")):
            with self.subTest(status=status):
                got = services.get_member(self.conn, member["id"])
                listed = self._listed(member["id"])
                self.assertEqual(got["status"], status)
                self.assertIsNone(got["active_subscription"])
                self.assertIsNotNone(got.get("current_subscription"))
                self.assertEqual(
                    got["current_subscription"]["id"],
                    listed["current_subscription"]["id"])
                self.assertTrue(got["current_subscription"]["plan_name"])


class PhoneNormalizeTest(_Base):
    def test_nine_digit_vn_mobile_gets_trunk_zero(self):
        self.assertEqual(normalize_phone("901234567"), "0901234567")
        self.assertEqual(normalize_phone("84 901 234 567"), "0901234567")
        services.create_member(self.conn, {
            "full_name": "A", "phone": "0901234567"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {
                "full_name": "B", "phone": "901234567"})
        # Mã hội viên dạng thiếu 0 cũng va SĐT đầy đủ của người khác.
        services.create_member(self.conn, {
            "full_name": "C", "phone": "0900006599", "code": "912345678"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {
                "full_name": "D", "phone": "0912345678"})


class ControlCharsTest(_Base):
    def test_control_chars_rejected(self):
        member = self.member()
        for payload in ({"full_name": "A\nB"}, {"full_name": "A\x00B"},
                        {"gender": "X\nY"}, {"note": "a\x00b"},
                        {"address": "a\rb"}):
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.update_member(self.conn, member["id"], payload)
        # Ghi chú nhiều dòng vẫn được.
        updated = services.update_member(
            self.conn, member["id"], {"note": "dòng 1\ndòng 2"})
        self.assertEqual(updated["note"], "dòng 1\ndòng 2")
        for code in ("FACE\n77", "FACE\x0077", "FACE\t77"):
            with self.subTest(code=repr(code)):
                with self.assertRaises(services.GymError):
                    services.set_member_face_code(
                        self.conn, member["id"], {"external_member_id": code})


class AvatarAndPaymentsTest(_Base):
    def test_junk_avatar_update_keeps_existing(self):
        # Vòng 80: tạo mới với avatar /faces/ mất file thì bỏ ảnh; ở đây
        # đặt thẳng DB để kiểm tra đường sửa giữ ảnh cũ khi gửi rác.
        member = self.member()
        self.conn.execute(
            "UPDATE members SET avatar_path = '/faces/abc.jpg' WHERE id = ?",
            (member["id"],))
        self.conn.commit()
        updated = services.update_member(
            self.conn, member["id"], {"avatar_path": "javascript:alert(1)"})
        self.assertEqual(updated["avatar_path"], "/faces/abc.jpg")
        cleared = services.update_member(
            self.conn, member["id"], {"avatar_path": ""})
        self.assertEqual(cleared["avatar_path"], "")

    def test_detail_payment_knows_cancelled_invoice(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000}, 1)
        services.cancel_subscription(self.conn, sub["id"], {}, 1)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["payments"][0]["invoice_code"], invoice["code"])
        self.assertEqual(detail["payments"][0]["invoice_status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
