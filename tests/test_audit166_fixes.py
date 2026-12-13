"""Vòng 166: tìm kiếm/CSV/cài đặt sâu lần mười một.

Lỗi tái hiện trước khi sửa:
- Tìm kiếm mã hội viên gõ liền bỏ số 0 đầu ("hv1"/"hv001" so với mã
  lưu HV0001) và mã ngăn bằng dấu chấm ("hv.001"/"face.001") không ra
  người; mã lưu dạng HV.003/HV/004 gõ liền "hv003"/"hv004" cũng trượt.
- Trạng thái DAHAHI chứa địa chỉ trần dạng IP/localhost/tên máy một
  nhãn/IPv6 kèm ?token= hoặc user:pass@ lọt nguyên cho nhân viên/PT
  (vòng 136 chỉ rút gọn dạng host có dấu chấm).
- Khóa payload/khóa cài đặt/khóa bản ghi chèn dấu tổ hợp (Mn/Me,
  vd "ba\u0301nk") bị bỏ qua lặng lẽ dù là cùng khóa chuẩn.
- CSV: khóa bằng test giữ hành vi đã đúng (tiền tố công thức sau ký
  tự điều khiển lạ, surrogate lẻ, container khóa hỗn hợp).
"""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db
from app.server import QLGymHandler


class Audit166Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA foreign_keys=OFF")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def seed_members(self):
        self.conn.executemany(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES (?, ?, ?, ?)",
            [
                ("HV0001", "Nguyễn Văn Đức", "0901234567", "duc@gmail.com"),
                ("HV0002", "Trần An", "0902222222", ""),
                ("HV.003", "Lê Bình", "0903333333", ""),
                ("HV/004", "Phạm Chi", "0904444444", ""),
            ],
        )
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            " (member_id, external_member_id, status)"
            " VALUES (1, 'FACE001', 'enrolled')"
        )
        self.conn.commit()


class SearchCodeTest(Audit166Base):
    def test_code_ignores_leading_zeros(self):
        hay = "nguyen van duc 0901234567 hv0001 duc@gmail.com face001"
        self.assertTrue(services._matches_search("hv1", hay))
        self.assertTrue(services._matches_search("hv001", hay))
        self.assertTrue(services._matches_search("hv00001", hay))
        self.assertTrue(services._matches_search("face1", hay))
        self.assertFalse(services._matches_search("hv2", hay))
        self.assertFalse(services._matches_search("hv0002", hay))
        self.assertFalse(services._matches_search("hv101", hay))
        self.assertFalse(services._matches_search("hv0101", hay))
        # Số điện thoại không được coi là mã: "901" là một phần của SĐT
        # nhưng không phải mã HV nên "hv901" không được khớp oan.
        self.assertFalse(services._matches_search("hv901", hay))

    def test_code_dot_separator(self):
        hay = "nguyen van duc 0901234567 hv0001 duc@gmail.com face001"
        self.assertTrue(services._matches_search("hv.001", hay))
        self.assertTrue(services._matches_search("face.001", hay))
        self.assertTrue(services._matches_search("hv-001", hay))
        self.assertTrue(services._matches_search("hv_001", hay))

    def test_list_members_code_variants(self):
        self.seed_members()
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "hv1")],
            ["HV0001"])
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "hv.001")],
            ["HV0001"])
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "hv2")],
            ["HV0002"])
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "face1")],
            ["HV0001"])
        # Mã lưu có dấu chấm/gạch chéo, gõ liền vẫn ra đúng người.
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "hv003")],
            ["HV.003"])
        self.assertEqual(
            [m["code"] for m in services.list_members(self.conn, "hv004")],
            ["HV/004"])
        self.assertEqual(services.list_members(self.conn, "hv5"), [])

    def test_list_checkins_code_variants(self):
        self.seed_members()
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, source)"
            " VALUES (1, '2026-12-11 08:00:00', 'manual')")
        self.conn.commit()
        found = services.list_checkins(self.conn, query="hv1")
        self.assertEqual([c["member_id"] for c in found], [1])
        found = services.list_checkins(self.conn, query="hv.001")
        self.assertEqual([c["member_id"] for c in found], [1])


class DahahiStatusRedactionTest(Audit166Base):
    def test_bare_ip_localhost_single_label_ipv6_redacted(self):
        cases = [
            "không kết nối được tới 192.168.1.10:8080/api?token=secret123",
            "lỗi ở localhost:8080/api?token=abc",
            "lỗi ở scanner:8080/api?token=abc",
            "lỗi ở user:pass@192.168.1.10/api?token=abc",
            "lỗi ở [::1]:8080/api?token=abc",
            "lỗi ở 10.0.0.5/api?token=abc",
            "lỗi ở scanner/api?token=abc",
        ]
        for text in cases:
            with self.subTest(text=text):
                out = services._dahahi_public_status(text)
                self.assertNotIn("secret123", out)
                self.assertNotIn("?token=", out)
                self.assertNotIn("pass@", out)
                self.assertNotIn("user:pass", out)

    def test_dotted_and_scheme_hosts_still_redacted(self):
        self.assertEqual(
            services._dahahi_public_status(
                "lỗi ở scanner.local/api?token=abc"),
            "lỗi ở https://scanner.local")
        self.assertEqual(
            services._dahahi_public_status(
                "lỗi ở https://user:pass@host.local/api?token=abc"),
            "lỗi ở https://host.local")

    def test_plain_status_text_unchanged(self):
        self.assertEqual(
            services._dahahi_public_status(
                "Không đồng bộ được DAHAHI: HTTP 500"),
            "Không đồng bộ được DAHAHI: HTTP 500")
        self.assertEqual(
            services._dahahi_public_status("Đồng bộ lúc 10:30 ngày 12/2026"),
            "Đồng bộ lúc 10:30 ngày 12/2026")
        self.assertEqual(
            services._dahahi_public_status("lỗi ở v2/transactions"),
            "lỗi ở v2/transactions")
        # Địa chỉ email trong câu không phải địa chỉ máy quét: giữ
        # nguyên, không viết lại thành https://gmail.com.
        self.assertEqual(
            services._dahahi_public_status("liên hệ duc@gmail.com để hỏi"),
            "liên hệ duc@gmail.com để hỏi")
        # Số phiên bản/tham chiếu ngoặc không phải địa chỉ IP.
        self.assertEqual(
            services._dahahi_public_status("phiên bản 999.999.999.999 lỗi"),
            "phiên bản 999.999.999.999 lỗi")
        self.assertEqual(
            services._dahahi_public_status("xem mục [1234] trong log"),
            "xem mục [1234] trong log")

    def test_staff_view_hides_token_in_legacy_status(self):
        self.conn.execute(
            "INSERT INTO app_settings(key, value) VALUES"
            " ('dahahi_domain', 'scanner.local'),"
            " ('dahahi_last_status',"
            " 'không kết nối được tới 192.168.1.10:8080/api?token=secret123')")
        self.conn.commit()
        settings = services.get_dahahi_settings(self.conn, for_role="staff")
        self.assertNotIn("secret123", settings["last_status"])
        self.assertNotIn("?token=", settings["last_status"])
        self.assertIn("192.168.1.10", settings["last_status"])


class PayloadKeyCombiningTest(Audit166Base):
    def test_vietqr_payload_key_with_combining_mark(self):
        result = services.update_vietqr_settings(self.conn, {
            "ba\u0301nk": "MB",
            "account": "123456",
            "account_name": "NGUYEN VAN A",
        })
        self.assertEqual(result["bank"], "MB")
        self.assertEqual(result["account"], "123456")

    def test_dahahi_payload_key_with_combining_mark(self):
        result = services.update_dahahi_settings(self.conn, {
            "doma\u0301in": "scanner.local",
        })
        self.assertEqual(result["domain"], "scanner.local")

    def test_legacy_setting_key_with_combining_mark(self):
        self.conn.execute(
            "INSERT INTO app_settings(key, value) VALUES"
            " ('vietqr_ba\u0301nk', 'MB')")
        self.conn.commit()
        self.assertEqual(
            services.get_setting(self.conn, "vietqr_bank"), "MB")

    def test_record_key_with_combining_mark(self):
        self.assertEqual(
            services._norm_record_key("employe\u0301e_no"), "employeeno")
        self.assertEqual(
            services._norm_record_key("member\u0301_id"), "memberid")


class CsvGuardTest(unittest.TestCase):
    def _export_cell(self, value):
        class Fake:
            def __init__(self):
                self.buf = io.BytesIO()
                self.wfile = self.buf

            def send_response(self, code):
                pass

            def send_header(self, key, val):
                pass

            def end_headers(self):
                pass

        fake = Fake()
        QLGymHandler.send_csv(fake, "t.csv", [{"a": value}], ["a"])
        body = fake.buf.getvalue().decode("utf-8-sig", errors="replace")
        lines = body.splitlines()
        return lines[1] if len(lines) > 1 else ""

    def test_formula_after_exotic_prefix_neutralized(self):
        for prefix in ["\u0085", "\u180e", "\U000e0001", "\ufeff",
                       "\u00a0", "\t", "\u2065"]:
            with self.subTest(prefix=repr(prefix)):
                cell = self._export_cell(prefix + "=cmd")
                self.assertTrue(cell.startswith("'"),
                                f"cell {cell!r} chưa trung hòa công thức")

    def test_surrogate_and_mixed_key_container_export(self):
        self.assertEqual(self._export_cell("\ud800=cmd"), "'=cmd")
        self.assertEqual(self._export_cell("ab\ud800cd"), "abcd")
        cell = self._export_cell({1: "x", "a": 2, (1, 2): "y"})
        self.assertIn("x", cell)
        self.assertIn("y", cell)


if __name__ == "__main__":
    unittest.main(verbosity=2)
