"""Luồng nghiệp vụ quét mặt qua FaceId/ZKTeco 4370 (giả lập socket):
gửi hồ sơ xuống máy, kích hoạt đăng ký mặt, hủy lấy mẫu, xóa mẫu
khi hủy đăng ký/xóa/khóa hội viên; máy từ chối/mất kết nối thì báo
hướng dẫn đăng ký/xóa tay theo mã app cấp, không chặn luồng.
Chưa test máy DAH-1017 thật."""
import sqlite3
import struct
import unittest
from unittest import mock

from app import lan_device, zkteco


class FakeSock:
    """Máy quét giả: trả ACK_OK cho mọi lệnh, ghi lại lệnh đã nhận."""

    def __init__(self, ack=True):
        self.sent = []
        self.ack = ack
        self._reply = b""

    def sendall(self, data):
        command, _session, _reply, payload = zkteco.parse_packet(data)
        self.sent.append((command, payload))
        reply_cmd = zkteco.CMD_ACK_OK if self.ack else 2001
        self._reply = zkteco.build_packet(reply_cmd, 7, 1)

    def recv(self, count):
        chunk, self._reply = self._reply[:count], self._reply[count:]
        return chunk

    def settimeout(self, _timeout):
        pass

    def close(self):
        pass


def device_with(sock):
    dev = zkteco.ZKDevice("192.168.1.50", sock=sock)
    assert dev.connect()
    return dev


class ZktecoEnrollCommandTest(unittest.TestCase):
    def test_set_user_and_start_enroll(self):
        sock = FakeSock()
        dev = device_with(sock)
        self.assertTrue(dev.set_user("0901234567", "Nguyen Van A"))
        self.assertTrue(dev.start_enroll("0901234567"))
        commands = [cmd for cmd, _ in sock.sent]
        self.assertIn(zkteco.CMD_USER_WRQ, commands)
        self.assertIn(zkteco.CMD_STARTENROLL, commands)
        payload = dict(sock.sent)[zkteco.CMD_USER_WRQ]
        self.assertIn(b"Nguyen Van A", payload)
        uid, _priv, _pwd, _name, _card, _grp, _tz, user_id = struct.unpack(
            "<HB8s24sIBxHI", payload)
        self.assertEqual(user_id, 901234567)
        self.assertEqual(uid, zkteco.ZKDevice.uid_for_code("0901234567"))

    def test_delete_user_and_cancel_capture(self):
        sock = FakeSock()
        dev = device_with(sock)
        self.assertTrue(dev.cancel_capture())
        self.assertTrue(dev.delete_user("0901234567"))
        commands = [cmd for cmd, _ in sock.sent]
        self.assertIn(zkteco.CMD_CANCELCAPTURE, commands)
        self.assertIn(zkteco.CMD_DELETE_USER, commands)

    def test_device_refuses_returns_false(self):
        sock = FakeSock(ack=False)
        dev = zkteco.ZKDevice("192.168.1.50", sock=sock)
        dev.session_id = 7
        self.assertFalse(dev.set_user("0901234567", "A"))
        self.assertFalse(dev.start_enroll("0901234567"))
        self.assertFalse(dev.delete_user("0901234567"))

    def test_uid_stable_and_non_numeric_code(self):
        self.assertEqual(zkteco.ZKDevice.uid_for_code("0901234567"),
                         zkteco.ZKDevice.uid_for_code("0901234567"))
        self.assertEqual(zkteco.ZKDevice.uid_for_code("HV001"), 0)


class LanEnrollProfileTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            "CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT)")

    def _set_ip(self, ip):
        self.conn.execute(
            "INSERT OR REPLACE INTO app_settings VALUES('lan_device_ip', ?)",
            (ip,))

    def test_no_device_guides_manual_register_by_code(self):
        result = lan_device.enroll_profile(
            self.conn, "0901234567", "Nguyen Van A")
        self.assertFalse(result["sent"])
        self.assertIn("0901234567", result["message"])

    def test_enroll_success_sends_profile_and_starts(self):
        self._set_ip("192.168.1.50")
        sock = FakeSock()
        with mock.patch.object(
                lan_device, "_zk_device",
                lambda ip: zkteco.ZKDevice(ip, sock=sock)):
            result = lan_device.enroll_profile(
                self.conn, "0901234567", "Nguyen Van A")
        self.assertTrue(result["sent"])
        self.assertTrue(result["enroll_started"])
        self.assertIn("Đã gửi hồ sơ", result["message"])

    def test_delete_profile_cleans_pending(self):
        self._set_ip("192.168.1.50")
        sock = FakeSock()
        with mock.patch.object(
                lan_device, "_zk_device",
                lambda ip: zkteco.ZKDevice(ip, sock=sock)):
            result = lan_device.delete_profile(self.conn, "0901234567")
        self.assertTrue(result["deleted"])
        commands = [cmd for cmd, _ in sock.sent]
        self.assertIn(zkteco.CMD_DELETE_USER, commands)

    def test_disconnect_mid_flow_reports_manual_cleanup(self):
        self._set_ip("192.168.1.50")

        class DeadDevice:
            def connect(self):
                raise ConnectionError("mất kết nối")

            def close(self):
                pass

        with mock.patch.object(lan_device, "_zk_device",
                               lambda ip: DeadDevice()):
            result = lan_device.delete_profile(self.conn, "0901234567")
        self.assertFalse(result["deleted"])
        self.assertIn("xóa tay", result["message"])


if __name__ == "__main__":
    unittest.main()
