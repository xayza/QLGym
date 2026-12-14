"""Vòng rà soát 232 — khuyến mại sâu lần mười sáu
(99/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Khóa payload tiếng Việt/đồng nghĩa khi tạo/sửa khuyến mại
  (ten_khuyen_mai/ngay_bat_dau/loai_uu_dai/so_ngay_tang/doi_tuong/
  gioi_han_suat/dang_chay, phien_ban/version khi sửa) bị bỏ qua
  lặng lẽ: tạo báo thiếu tên, khóa lạc quan không chặn bản sửa cũ.
- B Số kèm đơn vị đúng trường (giảm 100k/10%/10 phần trăm, tặng
  7 ngày/1 tuần, 50 suất/không giới hạn, tặng tay 1 tuần) bị từ
  chối; số đời cũ lưu 10%/1tuan/50suat thành inactive/hiện 0.
  Đơn vị sai trường (giảm cố định 7 ngày, giảm % 10k) vẫn chặn.
- C Enum/nhãn tiếng Việt mới (giảm giá phần trăm/giảm trực tiếp/
  cộng thêm ngày/thêm ngày tập; khách hàng mới/hội viên cũ/gia
  hạn gói/mọi người) không canonical: chương trình inactive.
- D is_active nhãn mới (còn hiệu lực/đang còn hiệu lực/đang mở
  chương trình là bật; hết hiệu lực/tạm tắt/chưa bật/đã dừng/
  chưa kích hoạt là tắt) bị từ chối/đọc thành tắt oan.
- E Alias tặng tay so_ngay_tang/bonus_days_manual khi gia hạn/
  đổi gói bị bỏ qua lặng lẽ thành 0 (đăng ký mới đã nhận).
- F Preview gia hạn tính hết hạn từ hôm nay thay vì ngày sau hạn
  gói cũ còn chạy; tặng khuyến mại 3650 + tặng tay 365 vượt trần
  preview làm mất ngày hết hạn (JS, harness riêng).
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()
START = (TODAY - timedelta(days=1)).isoformat()
END = (TODAY + timedelta(days=30)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit232.db"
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
            "full_name": f"Member232 {self.seq}",
            "phone": f"0915232{self.seq:03d}"})

    def plan(self, months=None, price=400000):
        self.seq += 1
        return services.create_plan(self.conn, {
            "name": f"Gói232 {self.seq}", "price_vnd": price,
            "duration_months": months or self.seq})

    def promotion(self, **extra):
        self.seq += 1
        payload = {
            "name": f"KM232 {self.seq}", "start_date": START,
            "end_date": END, "benefit_type": "bonus_days",
            "bonus_days": 7, "applies_to": "all", "is_active": True}
        payload.update(extra)
        return services.create_promotion(self.conn, payload)

    def sub(self, member=None, plan=None, **extra):
        member = member or self.member()
        plan = plan or self.plan()
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)


class TestPayloadAliases(_Base):
    def test_create_vietnamese_keys(self):
        promo = services.create_promotion(self.conn, {
            "ten_khuyen_mai": "KM VN", "ngay_bat_dau": START,
            "ngay_ket_thuc": END, "loai_uu_dai": "tang_ngay",
            "so_ngay_tang": 5, "doi_tuong": "tat_ca",
            "gioi_han_suat": 50, "dang_chay": True})
        self.assertEqual(
            (promo["name"], promo["start_date"], promo["end_date"],
             promo["benefit_type"], promo["bonus_days"],
             promo["applies_to"], promo["usage_limit"],
             promo["is_active"], promo["status"]),
            ("KM VN", START, END, "bonus_days", 5, "all", 50, 1,
             "active"))

    def test_update_version_alias_blocks_stale(self):
        promo = self.promotion()
        with self.assertRaises(services.GymError):
            services.update_promotion(self.conn, promo["id"], {
                "ten_khuyen_mai": "Tên mới", "version": 999})
        with self.assertRaises(services.GymError):
            services.update_promotion(self.conn, promo["id"], {
                "name": "Tên mới", "phien_ban": 999})
        updated = services.update_promotion(self.conn, promo["id"], {
            "ten_khuyen_mai": "Tên mới", "so_ngay_tang": 9,
            "version": promo["version"]})
        self.assertEqual(
            (updated["name"], updated["bonus_days"]), ("Tên mới", 9))


class TestUnitNumbers(_Base):
    def test_payload_units(self):
        fixed = self.promotion(
            benefit_type="discount_fixed", discount_value="100k",
            bonus_days=0)
        percent = self.promotion(
            benefit_type="discount_percent", discount_value="10%",
            bonus_days=0)
        percent2 = self.promotion(
            benefit_type="discount_percent",
            discount_value="10 phần trăm", bonus_days=0)
        bonus = self.promotion(bonus_days="1 tuần")
        usage = self.promotion(usage_limit="50 suất")
        unlimited = self.promotion(usage_limit="không giới hạn")
        self.assertEqual(fixed["discount_value"], 100000)
        self.assertEqual(percent["discount_value"], 10)
        self.assertEqual(percent2["discount_value"], 10)
        self.assertEqual(bonus["bonus_days"], 7)
        self.assertEqual(usage["usage_limit"], 50)
        self.assertIsNone(unlimited["usage_limit"])

    def test_wrong_unit_rejected(self):
        for extra in (
                {"benefit_type": "discount_fixed",
                 "discount_value": "7 ngày", "bonus_days": 0},
                {"benefit_type": "discount_percent",
                 "discount_value": "10k", "bonus_days": 0},
                {"bonus_days": "100k"},
                {"usage_limit": "7 ngày"}):
            with self.assertRaises(services.GymError):
                self.promotion(**extra)

    def test_manual_bonus_units(self):
        sub = self.sub(manual_bonus_days="1 tuần")
        self.assertEqual(sub["manual_bonus_days"], 7)
        with self.assertRaises(services.GymError):
            self.sub(manual_bonus_days="100k")

    def test_stored_legacy_units_active(self):
        rows = [
            ("discount_percent", "10%", 0, None, 10, 0, None),
            ("bonus_days", 0, "1tuan", None, 0, 7, None),
            ("discount_fixed", "100k", 0, "50suat", 100000, 0, 50),
        ]
        for benefit, discount, bonus, usage, want_d, want_b, want_u \
                in rows:
            cur = self.conn.execute(
                "INSERT INTO promotions(name, start_date, end_date,"
                " benefit_type, discount_value, bonus_days,"
                " applies_to, is_active, usage_limit)"
                " VALUES (?, ?, ?, ?, ?, ?, 'all', 1, ?)",
                (f"Legacy {benefit}", START, END, benefit, discount,
                 bonus, usage))
            self.conn.commit()
            got = services.get_promotion(
                self.conn, int(cur.lastrowid))
            self.assertEqual(
                (got["status"], got["values_valid"],
                 got["discount_value"], got["bonus_days"],
                 got["usage_limit"]),
                ("active", True, want_d, want_b, want_u))

    def test_stored_units_survive_reopen(self):
        cur = self.conn.execute(
            "INSERT INTO promotions(name, start_date, end_date,"
            " benefit_type, discount_value, bonus_days, applies_to,"
            " is_active, usage_limit)"
            " VALUES ('Legacy reopen', ?, ?, 'bonus_days', 0,"
            " '2 tuần', 'all', 'còn hiệu lực', '50 suất')",
            (START, END))
        self.conn.commit()
        promo_id = int(cur.lastrowid)
        self.conn.close()
        self.conn = init_db(self.db_path)
        got = services.get_promotion(self.conn, promo_id)
        self.assertEqual(
            (got["status"], got["bonus_days"], got["usage_limit"],
             got["is_active"]),
            ("active", 14, 50, 1))


class TestEnumLabels(_Base):
    def test_benefit_labels(self):
        cases = {
            "giảm giá phần trăm": "discount_percent",
            "phần trăm giảm": "discount_percent",
            "giảm trực tiếp": "discount_fixed",
            "số tiền giảm": "discount_fixed",
            "cộng thêm ngày": "bonus_days",
            "thêm ngày tập": "bonus_days",
        }
        for label, want in cases.items():
            self.assertEqual(
                services._promotion_benefit_type(label), want, label)
        promo = self.promotion(benefit_type="cộng thêm ngày")
        self.assertEqual(promo["status"], "active")

    def test_applies_labels(self):
        cases = {
            "khách hàng mới": "new_member",
            "chỉ khách mới": "new_member",
            "khách đăng ký mới": "new_member",
            "hội viên cũ": "renewal",
            "gia hạn gói": "renewal",
            "chỉ gia hạn gói": "renewal",
            "mọi người": "all",
            "tất cả khách hàng": "all",
        }
        for label, want in cases.items():
            self.assertEqual(
                services._promotion_applies_to(label), want, label)


class TestActiveLabels(_Base):
    def test_bool_labels(self):
        for label in ("còn hiệu lực", "đang còn hiệu lực",
                      "đang mở chương trình"):
            self.assertEqual(services._bool_value(label), 1, label)
            self.assertEqual(
                services._legacy_active_value(label), 1, label)
        for label in ("hết hiệu lực", "tạm tắt", "chưa bật",
                      "đã dừng", "chưa kích hoạt"):
            self.assertEqual(services._bool_value(label), 0, label)
            self.assertEqual(
                services._legacy_active_value(label), 0, label)
        promo = self.promotion(is_active="còn hiệu lực")
        self.assertEqual(
            (promo["is_active"], promo["status"]), (1, "active"))
        off = self.promotion(is_active="hết hiệu lực")
        self.assertEqual(
            (off["is_active"], off["status"]), (0, "inactive"))


class TestManualAliases(_Base):
    def test_renew_change_aliases(self):
        plan_a, plan_b = self.plan(), self.plan()
        sub = self.sub(plan=plan_a)
        renewed = services.renew_subscription(self.conn, sub["id"], {
            "promotion_id": None, "so_ngay_tang": 5})
        self.assertEqual(renewed["manual_bonus_days"], 5)
        sub2 = self.sub(plan=plan_a)
        changed = services.change_subscription(
            self.conn, sub2["id"], {
                "plan_id": plan_b["id"], "promotion_id": None,
                "bonus_days_manual": 6})
        self.assertEqual(changed["manual_bonus_days"], 6)


if __name__ == "__main__":
    unittest.main()
