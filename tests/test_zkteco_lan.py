"""Giả lập máy FaceId/ZKTeco TCP 4370: handshake, log 8/16/40 byte,
resume breakpoint không trùng, đổi subnet/IP dò lại, máy im lặng
không treo app. Chưa test máy thật tại phòng khách."""
import json
import socket
import struct
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import lan_device, zkteco  # noqa: E402
from app.db import init_db  # noqa: E402


def record40(user_id, moment, punch=0, status=15):
    rec = bytearray(40)
    struct.pack_into("<H", rec, 0, 1)
    rec[2:2 + len(user_id)] = user_id.encode()
    rec[26] = status
    struct.pack_into("<I", rec, 27, zkteco.encode_time(moment))
    rec[31] = punch
    return bytes(rec)


class MockZK(threading.Thread):
    def __init__(self, records):
        super().__init__(daemon=True)
        self.records = records
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]

    def run(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,),
                             daemon=True).start()

    def handle(self, conn):
        session = 4242
        try:
            while True:
                prefix = self._exact(conn, 8)
                if not prefix:
                    return
                length = struct.unpack("<I", prefix[4:8])[0]
                frame = self._exact(conn, length)
                command, _s, reply, payload = zkteco.parse_packet(frame)
                if command == zkteco.CMD_CONNECT:
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply)
                elif command == zkteco.CMD_OPTIONS_RRQ:
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply,
                               b"~SerialNumber=MOCKFACE1\x00")
                elif command == zkteco.CMD_GET_TIME:
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply,
                               struct.pack("<I", zkteco.encode_time(
                                   datetime.now())))
                elif command == zkteco.CMD_DATA_WRRQ:
                    data = b"".join(self.records)
                    blob = struct.pack("<I", len(data)) + data
                    self._send(conn, zkteco.CMD_PREPARE_DATA, session,
                               reply, struct.pack("<I", len(blob)))
                    self._send(conn, zkteco.CMD_DATA, session, reply, blob)
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply)
                elif command == zkteco.CMD_EXIT:
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply)
                    return
                else:
                    self._send(conn, zkteco.CMD_ACK_OK, session, reply)
        except (OSError, struct.error):
            pass
        finally:
            conn.close()

    @staticmethod
    def _exact(conn, count):
        chunks = []
        while count > 0:
            chunk = conn.recv(count)
            if not chunk:
                return b""
            chunks.append(chunk)
            count -= len(chunk)
        return b"".join(chunks)

    @staticmethod
    def _send(conn, command, session, reply, payload=b""):
        conn.sendall(zkteco.build_packet(command, session, reply, payload))


class ZKTecoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(str(Path(self.tmp.name) / "zk.db"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_parse_8_16_40(self):
        moment = datetime(2026, 12, 13, 9, 30, 5)
        rec40 = record40("HV001", moment, punch=1)
        rec16 = bytearray(16)
        rec16[2:7] = b"HV002"
        rec16[8], rec16[9] = 15, 0
        struct.pack_into("<I", rec16, 10, zkteco.encode_time(moment))
        rec8 = struct.pack("<HBBI", 7, 15, 1,
                           zkteco.encode_time(moment))
        for blob, user in ((rec40, "HV001"), (bytes(rec16), "HV002"),
                           (rec8, "7")):
            parsed = zkteco.parse_attendance(
                struct.pack("<I", len(blob)) + blob)
            self.assertEqual(parsed[0]["user_id"], user)
            self.assertEqual(parsed[0]["timestamp"], moment)

    def test_mock_handshake_resume_no_duplicate(self):
        now = datetime.now().replace(microsecond=0)
        old = record40("HV001", now - timedelta(days=2))
        fresh = record40("HV001", now - timedelta(minutes=1))
        mock = MockZK([old, fresh])
        mock.start()
        lan_device._set_setting(self.conn, "zk_devices", json.dumps(
            [{"ip": "127.0.0.1", "port": 4370, "device_id": ""}]))
        self.conn.commit()
        imported = []
        factory = lambda ip: zkteco.ZKDevice(  # noqa: E731
            ip, port=mock.port, timeout=3)
        result = lan_device.sync_zk(
            self.conn,
            lambda records, device_id: imported.extend(records),
            device_factory=factory, now=now)
        # Lần đầu: lịch sử 2 ngày trước không đổ vào, chỉ log mới.
        self.assertEqual(result["new_logs"], 1)
        self.assertEqual(len(imported), 1)
        self.assertIn("MOCKFACE1", imported[0]["attenId"])
        # Resume: chạy lại không nhập trùng.
        result2 = lan_device.sync_zk(
            self.conn,
            lambda records, device_id: imported.extend(records),
            device_factory=factory, now=now)
        self.assertEqual(result2["new_logs"], 0)
        self.assertEqual(len(imported), 1)
        mock.server.close()

    def test_subnet_change_rediscover_and_silent_device(self):
        def prober(ip):
            if ip == "10.0.5.20":
                return {"ip": ip, "port": 4370, "device_id": "M1",
                        "protocol": "FaceId/ZKTeco TCP 4370"}
            return None
        found = lan_device.discover_zk(["10.0.5"], prober=prober)
        self.assertEqual([d["ip"] for d in found], ["10.0.5.20"])
        self.assertEqual(
            lan_device.discover_zk(["192.168.9"],
                                   prober=lambda ip: None), [])
        # Máy không trả lời: probe trả None nhanh, không treo.
        self.assertIsNone(zkteco.probe_zk("127.0.0.1", timeout=0.2))


if __name__ == "__main__":
    unittest.main()
