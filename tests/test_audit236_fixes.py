"""Vòng 236 — luồng đăng ký mặt: mã +84 cùng UID với 0..., tên dài
không cắt giữa ký tự UTF-8, hai SĐT trùng UID (lệch 60000) không
ghi đè/xóa hồ sơ của nhau trên máy quét."""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import lan_device, services, zkteco
from app.db import init_db
from tests.test_zkteco_enroll_flow import FakeSock, device_with


class Audit236EnrollTest(unittest.TestCase):
    def test_uid_for_plus84_code(self):
        self.assertEqual(zkteco.ZKDevice.uid_for_code("+84901234567"),
                         zkteco.ZKDevice.uid_for_code("0901234567"))
        self.assertGreater(zkteco.ZKDevice.uid_for_code("+84 901 234 567"), 0)

    def test_set_user_name_not_cut_mid_utf8(self):
        sock = FakeSock()
        dev = device_with(sock)
        name = "A" * 23 + "Đặng Văn Long"
        self.assertTrue(dev.set_user("0901234567", name))
        payload = dict(sock.sent)[zkteco.CMD_USER_WRQ]
        _uid, _p, _pwd, raw_name, *_rest = struct.unpack(
            "<HB8s24sIBxHI", payload)
        decoded = raw_name.rstrip(b"\x00").decode("utf-8")  # không lỗi
        self.assertTrue(name.startswith(decoded))
        self.assertGreater(len(decoded), 5)

    def test_uid_collision_refused(self):
        tmp = tempfile.TemporaryDirectory()
        conn = init_db(Path(tmp.name) / "t.db")
        try:
            services.create_member(conn, {
                "full_name": "Người Một", "phone": "0901234567"})
            # SĐT lệch đúng 60000 -> cùng UID 2 byte suy từ SĐT.
            self.assertEqual(
                zkteco.ZKDevice.uid_for_code("0901234567"),
                zkteco.ZKDevice.uid_for_code("0901294567"))
            lan_device._set_setting(conn, "lan_device_ip", "192.168.1.50")
            conn.commit()
            fake = mock.Mock()
            fake.connect.return_value = True
            fake.set_user.return_value = True
            fake.start_enroll.return_value = True
            fake.cancel_capture.return_value = True
            fake.delete_user.return_value = True
            with mock.patch.object(lan_device, "_zk_device",
                                   return_value=fake):
                result = lan_device.enroll_profile(
                    conn, "0901294567", "Người Hai")
                self.assertFalse(result["sent"])
                fake.set_user.assert_not_called()
                deleted = lan_device.delete_profile(conn, "0901294567")
                self.assertFalse(deleted["deleted"])
                fake.delete_user.assert_not_called()
                # Chính chủ vẫn gửi được.
                own = lan_device.enroll_profile(
                    conn, "0901234567", "Người Một")
                self.assertTrue(own["sent"])
        finally:
            conn.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
