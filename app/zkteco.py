"""Client giao thức FaceId/ZKTeco TCP cổng 4370 (stdlib socket).

Máy quét của khách kết nối TCP/IP trực tiếp trong LAN cổng 4370
(chuẩn ZKTeco), không HTTP push/cloud. Tự viết theo mô tả giao thức
công khai: khung TCP magic 50 50 82 7D + độ dài, header 8 byte
(command/checksum/session/reply, little-endian), CMD_CONNECT,
CMD_AUTH comm key mặc định 0, CMD_ATTLOG qua CMD_DATA_WRRQ,
CMD_REG_EVENT realtime, CMD_GET_TIME kiểm tra lệch giờ.
Chưa test máy thật: giả lập socket local trong tests.
"""
from __future__ import annotations

import socket
import struct
from datetime import datetime

CMD_CONNECT = 1000
CMD_EXIT = 1001
CMD_AUTH = 1102
CMD_GET_TIME = 201
CMD_REG_EVENT = 500
CMD_DATA_WRRQ = 1503
CMD_PREPARE_DATA = 1500
CMD_DATA = 1501
CMD_ACK_OK = 2000
CMD_ACK_UNAUTH = 2005
CMD_OPTIONS_RRQ = 11
# Lệnh ghi hồ sơ/đăng ký mặt theo mô tả giao thức ZKTeco công khai
# (pyzk): CMD_USER_WRQ gửi hồ sơ user xuống máy, CMD_STARTENROLL
# kích hoạt lấy mẫu cho đúng uid, CMD_CANCELCAPTURE hủy lấy mẫu,
# CMD_DELETE_USER xóa user + mẫu trên máy. Máy mặt DAH-1017 có thể
# không hỗ trợ một phần (đặc biệt STARTENROLL vốn cho vân tay):
# mọi lệnh đều best-effort, máy từ chối thì app hiện hướng dẫn
# đăng ký trên máy theo mã app cấp, không chặn luồng lễ tân.
# CHƯA test máy thật.
CMD_USER_WRQ = 8
CMD_DELETE_USER = 18
CMD_STARTENROLL = 61
CMD_CANCELCAPTURE = 62
EF_ATTLOG = 1
TCP_MAGIC = b"\x50\x50\x82\x7d"
ATTLOG_REQUEST = bytes([1, 13, 0, 0, 0, 0, 0, 0, 0, 0, 0])


def checksum(data: bytes) -> int:
    total = 0
    padded = data + (b"\x00" if len(data) % 2 else b"")
    for (word,) in struct.iter_unpack("<H", padded):
        total += word
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def build_packet(command: int, session_id: int, reply_id: int,
                 payload: bytes = b"") -> bytes:
    header = struct.pack("<HHHH", command, 0, session_id, reply_id)
    header = struct.pack(
        "<HHHH", command, checksum(header + payload),
        session_id, reply_id)
    body = header + payload
    return TCP_MAGIC + struct.pack("<I", len(body)) + body


def parse_packet(frame: bytes) -> tuple[int, int, int, bytes]:
    if frame.startswith(TCP_MAGIC):
        frame = frame[8:]
    command, _chk, session_id, reply_id = struct.unpack(
        "<HHHH", frame[:8])
    return command, session_id, reply_id, frame[8:]


def decode_time(value: int) -> datetime:
    seconds = value % 60
    value //= 60
    minutes = value % 60
    value //= 60
    hours = value % 24
    value //= 24
    day = value % 31 + 1
    value = (value - (day - 1)) // 31
    month = value % 12 + 1
    year = value // 12 + 2000
    return datetime(year, month, day, hours, minutes, seconds)


def encode_time(moment: datetime) -> int:
    return (((((moment.year - 2000) * 12 + (moment.month - 1)) * 31
              + (moment.day - 1)) * 24 + moment.hour) * 60
            + moment.minute) * 60 + moment.second


def make_commkey(key: int, session_id: int, ticks: int = 50) -> bytes:
    reversed_key = 0
    for i in range(32):
        reversed_key = (reversed_key << 1) | (1 if key & (1 << i) else 0)
    raw = struct.pack("<I", (reversed_key + session_id) & 0xFFFFFFFF)
    raw = raw[::-1]
    raw = bytes(byte ^ 0x5A for byte in raw)
    low, high = struct.unpack("<HH", raw)
    return struct.pack("<HH", low ^ ticks, high ^ ticks)


def parse_attendance(data: bytes) -> list[dict]:
    """Parse bảng log: 4 byte tổng kích thước (tùy máy) + bản ghi
    40/16/8 byte. Giờ là giờ địa phương của máy."""
    if len(data) >= 4:
        declared = struct.unpack("<I", data[:4])[0]
        if declared == len(data) - 4:
            data = data[4:]
    size = next((s for s in (40, 16, 8)
                 if len(data) and len(data) % s == 0), 0)
    if not size:
        return []
    records = []
    for offset in range(0, len(data), size):
        rec = data[offset:offset + size]
        try:
            if size == 40:
                user_id = rec[2:11].split(b"\x00")[0].decode(
                    "ascii", errors="ignore").strip()
                status = rec[26]
                stamp = struct.unpack("<I", rec[27:31])[0]
                punch = rec[31]
            elif size == 16:
                user_id = rec[2:8].split(b"\x00")[0].decode(
                    "ascii", errors="ignore").strip()
                status, punch = rec[8], rec[9]
                stamp = struct.unpack("<I", rec[10:14])[0]
            else:
                user_id = str(struct.unpack("<H", rec[:2])[0])
                status, punch = rec[2], rec[3]
                stamp = struct.unpack("<I", rec[4:8])[0]
            moment = decode_time(stamp)
        except (ValueError, struct.error):
            continue
        if user_id:
            records.append({"user_id": user_id, "timestamp": moment,
                            "status": status, "punch": punch})
    return records


class ZKDevice:
    def __init__(self, ip: str, port: int = 4370, timeout: float = 3.0,
                 comm_key: int = 0, sock=None):
        self.ip, self.port, self.timeout = ip, port, timeout
        self.comm_key = comm_key
        self.sock = sock
        self.session_id = 0
        self.reply_id = 0

    def _recv_exact(self, count: int) -> bytes:
        chunks = []
        while count > 0:
            chunk = self.sock.recv(count)
            if not chunk:
                raise ConnectionError("Máy quét đóng kết nối")
            chunks.append(chunk)
            count -= len(chunk)
        return b"".join(chunks)

    def _recv_packet(self) -> tuple[int, bytes]:
        prefix = self._recv_exact(8)
        if prefix.startswith(TCP_MAGIC):
            length = struct.unpack("<I", prefix[4:8])[0]
            if length < 8 or length > 10_000_000:
                raise ConnectionError("Khung dữ liệu máy quét không hợp lệ")
            frame = self._recv_exact(length)
        else:
            frame = prefix
        command, session_id, _reply, payload = parse_packet(frame)
        if session_id:
            self.session_id = session_id
        return command, payload

    def _send(self, command: int, payload: bytes = b"") -> tuple[int, bytes]:
        self.reply_id = (self.reply_id + 1) & 0xFFFF
        self.sock.sendall(build_packet(
            command, self.session_id, self.reply_id, payload))
        return self._recv_packet()

    def connect(self) -> bool:
        if self.sock is None:
            self.sock = socket.create_connection(
                (self.ip, self.port), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
        command, _ = self._send(CMD_CONNECT)
        if command == CMD_ACK_UNAUTH:
            command, _ = self._send(
                CMD_AUTH, make_commkey(self.comm_key, self.session_id))
        return command == CMD_ACK_OK

    def device_id(self) -> str:
        for option in (b"~SerialNumber\x00", b"SerialNumber\x00"):
            try:
                command, payload = self._send(CMD_OPTIONS_RRQ, option)
            except (OSError, ConnectionError):
                break
            if command == CMD_ACK_OK and payload:
                text = payload.split(b"\x00")[0].decode(
                    "ascii", errors="ignore").strip()
                if "=" in text:
                    text = text.split("=", 1)[1].strip()
                if text:
                    return text[:64]
        return ""

    def device_time(self) -> datetime | None:
        try:
            command, payload = self._send(CMD_GET_TIME)
            if command == CMD_ACK_OK and len(payload) >= 4:
                return decode_time(struct.unpack("<I", payload[:4])[0])
        except (OSError, ConnectionError, ValueError):
            pass
        return None

    def register_events(self) -> bool:
        try:
            command, _ = self._send(
                CMD_REG_EVENT, struct.pack("<I", EF_ATTLOG))
            return command == CMD_ACK_OK
        except (OSError, ConnectionError):
            return False

    def attendance(self) -> list[dict]:
        command, payload = self._send(CMD_DATA_WRRQ, ATTLOG_REQUEST)
        if command == CMD_PREPARE_DATA and len(payload) >= 4:
            total = struct.unpack("<I", payload[:4])[0]
            data = b""
            while len(data) < total:
                cmd, chunk = self._recv_packet()
                if cmd == CMD_DATA:
                    data += chunk
                elif cmd == CMD_ACK_OK:
                    break
            return parse_attendance(data[:total])
        if command == CMD_ACK_OK and payload:
            return parse_attendance(payload)
        return []

    @staticmethod
    def uid_for_code(code: str) -> int:
        """UID nội bộ 2 byte suy ổn định từ mã trên máy (SĐT):
        cùng mã luôn cùng uid để gửi hồ sơ/xóa đúng một người.
        Phòng gym quy mô nhỏ, trùng uid do băm là hiếm; máy thật
        cần kiểm chứng cách máy cấp uid."""
        text = str(code or "").strip()
        # Chỉ mã dạng số điện thoại (chữ số, +, khoảng trắng, chấm,
        # gạch) mới suy UID; mã chữ kiểu HV001 giữ 0 như trước.
        if not text or any(not (ch.isdigit() or ch in "+ .-")
                           for ch in text):
            return 0
        digits = "".join(ch for ch in text if ch.isdigit())
        # Mã +84... là cùng một người với 0...: chuẩn hóa trước khi
        # suy UID, không thì uid 0 và máy không mở đăng ký mặt.
        if len(digits) == 11 and digits.startswith("84"):
            digits = "0" + digits[2:]
        if not digits:
            return 0
        return int(digits) % 60000 + 1

    def set_user(self, code: str, name: str) -> bool:
        """Gửi hồ sơ (mã trên máy + tên) xuống máy quét."""
        digits = "".join(ch for ch in str(code) if ch.isdigit())
        if len(digits) == 11 and digits.startswith("84"):
            digits = "0" + digits[2:]
        if not digits:
            return False
        user_id = int(digits)
        if user_id > 0xFFFFFFFF:
            return False
        payload = struct.pack(
            "<HB8s24sIBxHI",
            self.uid_for_code(code), 0, b"",
            # Cắt theo byte nhưng không cắt giữa ký tự UTF-8 (tên
            # tiếng Việt dài hiện ký tự hỏng trên màn hình máy).
            str(name or "").encode("utf-8", errors="ignore")[:24]
            .decode("utf-8", errors="ignore").encode("utf-8"),
            0, 0, 0, user_id)
        try:
            command, _ = self._send(CMD_USER_WRQ, payload)
            return command == CMD_ACK_OK
        except (OSError, ConnectionError):
            return False

    def start_enroll(self, code: str) -> bool:
        """Kích hoạt đăng ký/lấy mẫu mặt cho đúng mã trên máy."""
        uid = self.uid_for_code(code)
        if not uid:
            return False
        try:
            # temp_id 0, flag 1 = ghi đè mẫu cũ (đăng ký lại mặt).
            command, _ = self._send(
                CMD_STARTENROLL, struct.pack("<HBB", uid, 0, 1))
            return command == CMD_ACK_OK
        except (OSError, ConnectionError):
            return False

    def cancel_capture(self) -> bool:
        try:
            command, _ = self._send(CMD_CANCELCAPTURE)
            return command == CMD_ACK_OK
        except (OSError, ConnectionError):
            return False

    def delete_user(self, code: str) -> bool:
        """Xóa user + mẫu mặt trên máy (hủy đăng ký/xóa/khóa HV)."""
        uid = self.uid_for_code(code)
        if not uid:
            return False
        try:
            command, _ = self._send(
                CMD_DELETE_USER, struct.pack("<H", uid))
            return command == CMD_ACK_OK
        except (OSError, ConnectionError):
            return False

    def close(self) -> None:
        try:
            if self.sock is not None:
                self._send(CMD_EXIT)
        except Exception:
            pass
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass
        self.sock = None


def probe_zk(ip: str, timeout: float = 0.6) -> dict | None:
    """Handshake nhận diện FaceId/ZKTeco ở cổng 4370."""
    device = ZKDevice(ip, timeout=timeout)
    try:
        if not device.connect():
            return None
        return {"ip": ip, "port": 4370, "device_id": device.device_id(),
                "protocol": "FaceId/ZKTeco TCP 4370"}
    except (OSError, ConnectionError):
        return None
    finally:
        device.close()
