"""Kết nối trực tiếp LAN với máy quét mặt (zero-config, 2026-12-13).

Khách chỉ cắm nguồn + dây LAN cùng mạng với máy tính rồi mở app: app
tự dò subnet /24 của máy tính (song song có trần, timeout ngắn, chỉ
IP private/loopback), probe các cổng thường gặp, nhận diện dấu hiệu
DAH-1017/DAHAHI trong banner/tiêu đề HTTP, tự lưu IP tìm được và dò
lại định kỳ khi IP đổi. Sự kiện quét nhận qua POST /api/face-events
(máy đẩy về) hoặc poll thử các endpoint HTTP thường gặp trên máy.

Chưa có máy DAH-1017 thật để test: đây là khung tự dò + nhận nhiều
giao thức + chẩn đoán từ xa. Chưa khẳng định máy thật chạy cho tới
khi test với máy thật để chốt giao thức (máy đẩy HTTP hay app phải
poll IP/SDK hãng).
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import re
import socket
import sqlite3
import ssl
import threading
import time
import unicodedata
from datetime import datetime, timezone

PROBE_PORTS = (80, 443, 8080, 8000, 5000, 4370, 37777, 554, 8554)
HTTP_PORTS = (80, 8080, 8000, 5000)
POLL_PATHS = ("/api/attendance", "/api/events", "/api/face-events",
              "/attendance", "/events", "/api/logs", "/log")
from .version import APP_VERSION
_PRIVATE_NETS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))


def normalize_ip_text(value: object) -> str:
    """IP tay dán từ trình duyệt/tài liệu: bỏ scheme/cổng/đường dẫn,
    chữ số và dấu chấm toàn giác về ASCII. Chỉ trích đúng một IPv4;
    chuỗi lạ giữ nguyên để is_private_ip từ chối như cũ."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text, flags=re.IGNORECASE)
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.rsplit("@", 1)[-1].strip().strip("[]")
    if ":" in text:
        host, _, port = text.rpartition(":")
        if host and port.isdigit():
            text = host
    return text.strip()


def is_private_ip(value: object) -> bool:
    try:
        ip = ipaddress.ip_address(normalize_ip_text(value))
    except ValueError:
        return False
    return any(ip in net for net in _PRIVATE_NETS)


def local_lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if is_private_ip(ip) and not ip.startswith("127.") \
                    and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                ip = sock.getsockname()[0]
                if is_private_ip(ip) and ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
    return ips or ["127.0.0.1"]


def _tcp_banner(ip: str, port: int, timeout: float) -> str | None:
    """None = cổng đóng/timeout; chuỗi (có thể rỗng) = cổng mở kèm
    banner/tiêu đề HTTP cắt ngắn. Không gửi credential nào."""
    try:
        with socket.create_connection((ip, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            if port in HTTP_PORTS:
                try:
                    sock.sendall(
                        b"GET / HTTP/1.0\r\nHost: " + ip.encode()
                        + b"\r\nConnection: close\r\n\r\n")
                    chunks, total = [], 0
                    while total < 4096:
                        chunk = sock.recv(4096 - total)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    raw = b"".join(chunks)
                except OSError:
                    return ""
                return raw.decode("utf-8", errors="ignore")[:1000]
            return ""
    except OSError:
        return None


def _signature(banner: str) -> bool:
    text = str(banner or "").lower()
    return any(mark in text for mark in (
        "dahahi", "dah-1017", "dah1017", "face recognition",
        "face terminal", "access control"))


def probe_ip(ip: str, *, ports=PROBE_PORTS, timeout: float = 0.35,
             connector=None) -> dict:
    ip = normalize_ip_text(ip)
    if not is_private_ip(ip):
        raise ValueError("Chỉ kiểm tra IP trong mạng nội bộ")
    connect = connector or _tcp_banner
    open_ports: list[int] = []
    banners: dict[str, str] = {}
    for port in ports:
        try:
            banner = connect(ip, int(port), timeout)
        except Exception:
            banner = None
        if banner is None:
            continue
        open_ports.append(int(port))
        if banner:
            title = re.search(
                r"<title[^>]*>(.*?)</title>", str(banner),
                re.IGNORECASE | re.DOTALL)
            first = str(banner).splitlines()[0][:120] if banner else ""
            banners[str(port)] = (
                (title.group(1).strip()[:120] if title else first))
    signature = any(_signature(text) for text in banners.values())
    score = (100 if signature else 0) + sum(
        {4370: 40, 37777: 40, 8080: 20, 8000: 20, 5000: 20,
         80: 5, 443: 5, 554: 2, 8554: 2}.get(port, 1)
        for port in open_ports)
    return {"ip": ip, "open_ports": open_ports, "banners": banners,
            "signature": signature, "score": score}


def discover(prefix: str | None = None, *, connector=None,
             timeout: float = 0.25, max_workers: int = 32,
             deadline_seconds: float = 25.0) -> list[dict]:
    """Quét một subnet /24 (254 host) song song có trần, không treo
    app: quá deadline thì trả phần đã tìm được."""
    if not prefix:
        local = local_lan_ips()[0]
        prefix = ".".join(local.split(".")[:3])
    if not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", str(prefix)) \
            or not is_private_ip(f"{prefix}.1"):
        raise ValueError("Chỉ quét mạng nội bộ")
    hosts = [f"{prefix}.{last}" for last in range(1, 255)]
    found: list[dict] = []
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(int(max_workers), 64))) as pool:
        futures = {
            pool.submit(probe_ip, host, timeout=timeout,
                        connector=connector): host
            for host in hosts}
        try:
            for future in concurrent.futures.as_completed(
                    futures, timeout=max(1.0, deadline_seconds)):
                try:
                    item = future.result()
                except Exception:
                    continue
                if item["open_ports"]:
                    found.append(item)
                if time.monotonic() - started > deadline_seconds:
                    break
        except concurrent.futures.TimeoutError:
            pass
    found.sort(key=lambda item: (-item["score"], item["ip"]))
    return found


def _get_setting(conn: sqlite3.Connection, key: str) -> str:
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (key,)).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0] or "") if row else ""


def _set_setting(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO app_settings(key, value) VALUES(?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)))


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ---------- Hình trực tiếp từ máy quét qua LAN (2026-12-14) ----------
# Sếp lệnh: modal quét hiện hình THẬT từ máy qua LAN, khách không
# nhập gì, không khung minh họa giả. App tự dò trên IP máy quét đã
# phát hiện (chỉ IP private): HTTP(S) snapshot/MJPEG các endpoint
# phổ biến (Dahua trước), RTSP OPTIONS/DESCRIBE ghi SDP/codec vào
# chẩn đoán. KHÔNG thử mật khẩu/credential nào: endpoint đòi đăng
# nhập (401) thì ghi nhận rồi bỏ qua. Tìm được snapshot/MJPEG thì
# lưu nguồn vào app_settings và proxy từng khung JPEG cho modal;
# máy chỉ có RTSP (thường H264) thì báo trung thực chưa xem được
# vì thư viện chuẩn không giải mã H264.
LIVE_IMAGE_PORTS = (554, 8554)
LIVE_HTTP_PORTS = ((80, "http"), (8080, "http"), (8000, "http"),
                   (443, "https"), (5000, "http"))
LIVE_PROBE_PORTS = (80, 8080, 8000, 443, 5000, 554, 8554, 37777)
SNAPSHOT_PATHS = (
    "/cgi-bin/snapshot.cgi?channel=1",
    "/cgi-bin/mjpg/video.cgi?channel=1&subtype=1",
    "/cgi-bin/currentpic.cgi",
    "/snapshot.jpg",
    "/snap.jpg",
    "/jpg/image.jpg",
    "/video",
    "/mjpeg",
    "/stream",
    "/live.jpg",
    "/ISAPI/Streaming/channels/101/picture",
    "/onvif/snapshot",
)
RTSP_PATHS = ("/", "/cam/realmonitor?channel=1&subtype=1",
              "/cam/realmonitor?channel=1&subtype=0",
              "/av0_0", "/live", "/stream1")
LIVE_PROBE_TTL_SECONDS = 30.0
LIVE_REPROBE_MIN_SECONDS = 10.0
_LIVE_FRAME_MAX_BYTES = 3 * 1024 * 1024
_LIVE_STREAM_MAX_BYTES = 4 * 1024 * 1024
_LIVE_PROBE_LOCK = threading.Lock()


def _extract_jpeg(data: bytes) -> bytes | None:
    """Khung JPEG đầu tiên trọn vẹn trong dữ liệu, duyệt theo
    segment: ảnh thu nhỏ EXIF nhúng trong APP1 có SOI/EOI riêng,
    tìm EOI đầu tiên là cắt cụt khung thật (hình vỡ trong modal).
    Dữ liệu nén sau SOS: FF00 là byte FF thật, FFD0-D7 là restart,
    marker khác (quét progressive nhiều lượt) quay lại duyệt segment."""
    start = data.find(b"\xff\xd8")
    if start < 0:
        return None
    pos = start + 2
    size = len(data)
    while pos + 1 < size:
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        while marker == 0xFF:  # byte đệm trước marker
            pos += 1
            if pos + 1 >= size:
                return None
            marker = data[pos + 1]
        if marker == 0xD9:  # EOI
            return data[start:pos + 2]
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        if pos + 3 >= size:
            return None
        seg_len = (data[pos + 2] << 8) | data[pos + 3]
        if seg_len < 2 or pos + 2 + seg_len > size:
            return None
        pos += 2 + seg_len
        if marker != 0xDA:  # không phải SOS: segment thường
            continue
        # Sau SOS là dữ liệu nén tới marker thật tiếp theo.
        while pos + 1 < size:
            if data[pos] != 0xFF:
                pos += 1
                continue
            nxt = data[pos + 1]
            if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                pos += 2
                continue
            break
        else:
            return None
    return None


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _extract_image(data: bytes) -> bytes | None:
    """Một khung hình trọn vẹn JPEG hoặc PNG (máy cấp snapshot PNG
    vẫn hiện được trong modal, không báo chưa cấp hình oan)."""
    frame = _extract_jpeg(data)
    if frame is not None:
        return frame
    start = data.find(_PNG_MAGIC)
    if start < 0:
        return None
    end = data.find(_PNG_IEND, start)
    if end < 0:
        return None
    return data[start:end + len(_PNG_IEND)]


class _BufferedSocket:
    """Đọc socket có đệm + trần thời gian, dùng chung cho HTTP/RTSP."""

    def __init__(self, sock: socket.socket, deadline: float):
        self.sock = sock
        self.deadline = deadline
        self.buf = bytearray()
        self.eof = False

    def _fill(self) -> bool:
        if self.eof:
            return False
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("quá thời gian chờ máy quét")
        self.sock.settimeout(remaining)
        chunk = self.sock.recv(65536)
        if not chunk:
            self.eof = True
            return False
        self.buf.extend(chunk)
        return True

    def read_until(self, sep: bytes, cap: int) -> bytes:
        while True:
            at = self.buf.find(sep)
            if at >= 0:
                out = bytes(self.buf[:at + len(sep)])
                del self.buf[:at + len(sep)]
                return out
            if len(self.buf) > cap:
                raise ValueError("phần đầu phản hồi quá lớn")
            if not self._fill():
                out = bytes(self.buf)
                self.buf.clear()
                return out

    def read_some(self, limit: int) -> bytes:
        if not self.buf and not self._fill():
            return b""
        out = bytes(self.buf[:limit])
        del self.buf[:limit]
        return out

    def read_exact(self, count: int) -> bytes:
        while len(self.buf) < count and self._fill():
            pass
        out = bytes(self.buf[:count])
        del self.buf[:count]
        return out

    def read_line(self, cap: int = 8192) -> bytes:
        return self.read_until(b"\r\n", cap)


def _parse_headers(head: bytes) -> tuple[int, dict]:
    text = head.decode("utf-8", errors="ignore")
    lines = text.split("\r\n")
    match = re.search(r"\s(\d{3})\b", lines[0]) if lines else None
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return (int(match.group(1)) if match else 0), headers


def _body_chunks(reader: _BufferedSocket, headers: dict):
    """Sinh từng mẩu thân phản hồi, tự gỡ chunked/Content-Length."""
    if "chunked" in headers.get("transfer-encoding", "").lower():
        while True:
            size_line = reader.read_line().strip().split(b";")[0]
            try:
                size = int(size_line or b"0", 16)
            except ValueError:
                return
            if size <= 0:
                # Trailer (nếu có) tới dòng trống; không chờ lâu.
                try:
                    while reader.read_line() not in (b"\r\n", b""):
                        pass
                except Exception:
                    pass
                return
            remaining = size
            while remaining > 0:
                chunk = reader.read_some(min(remaining, 65536))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk
            reader.read_exact(2)  # CRLF sau mỗi chunk
        return
    length = headers.get("content-length", "")
    if length.isdigit():
        remaining = int(length)
        while remaining > 0:
            chunk = reader.read_some(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk
        return
    while True:
        chunk = reader.read_some(65536)
        if not chunk:
            return
        yield chunk


def _connect_device(ip: str, scheme: str, port: int,
                    deadline: float) -> socket.socket:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("quá thời gian chờ máy quét")
    sock = socket.create_connection((ip, port), timeout=remaining)
    if scheme == "https":
        # Máy nội bộ chứng chỉ tự ký: bỏ qua verify CHỈ cho IP
        # private đã phát hiện (caller đã kiểm is_private_ip).
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        sock.settimeout(max(0.1, deadline - time.monotonic()))
        sock = context.wrap_socket(sock, server_hostname=ip)
    return sock


def _http_fetch_frame(ip: str, scheme: str, port: int, path: str,
                      timeout: float = 1.5) -> dict:
    """GET một endpoint hình không mật khẩu, trả 1 khung JPEG trọn
    vẹn nếu có. Snapshot: đọc hết thân (trần byte). MJPEG: đọc tới
    hết khung JPEG đầu tiên rồi đóng, không giữ luồng."""
    result = {"status": 0, "content_type": "", "frame": None,
              "kind": "", "error": ""}
    deadline = time.monotonic() + max(0.2, timeout)
    try:
        with _connect_device(ip, scheme, port, deadline) as sock:
            reader = _BufferedSocket(sock, deadline)
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            sock.sendall(
                f"GET {path} HTTP/1.1\r\nHost: {ip}:{port}\r\n"
                "Accept: image/jpeg,multipart/x-mixed-replace\r\n"
                "Connection: close\r\n\r\n".encode())
            head = reader.read_until(b"\r\n\r\n", 16384)
            status, headers = _parse_headers(head)
            result["status"] = status
            result["content_type"] = headers.get(
                "content-type", "").split(";")[0].strip().lower()
            if status != 200:
                return result
            is_mjpeg = "multipart" in result["content_type"]
            cap = (_LIVE_STREAM_MAX_BYTES if is_mjpeg
                   else _LIVE_FRAME_MAX_BYTES)
            body = bytearray()
            declared = headers.get("content-length", "")
            declared = int(declared) if declared.isdigit() else 0
            for chunk in _body_chunks(reader, headers):
                body.extend(chunk)
                if is_mjpeg:
                    frame = _extract_jpeg(bytes(body))
                    if frame is not None:
                        result["frame"] = frame
                        result["kind"] = "mjpeg"
                        return result
                elif declared and len(body) >= declared:
                    # Snapshot đủ Content-Length: lấy nguyên thân
                    # (tránh cắt ở EOI của ảnh thu nhỏ nhúng EXIF).
                    whole = bytes(body[:declared])
                    frame = whole if whole.startswith(b"\xff\xd8") \
                        and whole.rstrip().endswith(b"\xff\xd9") \
                        else _extract_image(whole)
                    if frame is not None:
                        result["frame"] = frame
                        result["kind"] = "snapshot"
                    return result
                elif not declared and len(body) > 4096 \
                        and ((body.startswith(b"\xff\xd8") \
                              and bytes(body).rstrip().endswith(b"\xff\xd9")) \
                             or _extract_image(bytes(body)) is not None):
                    # Không Content-Length mà máy giữ kết nối mở:
                    # thân đã trọn một JPEG thì lấy luôn, không chờ
                    # tới timeout.
                    result["frame"] = _extract_image(bytes(body)) or bytes(body)
                    result["kind"] = "snapshot"
                    return result
                if len(body) > cap:
                    result["error"] = "khung hình quá lớn"
                    return result
                if not is_mjpeg and len(body) > 8192 \
                        and b"\xff\xd8" not in body \
                        and _PNG_MAGIC not in body:
                    # Trang HTML/JSON không phải hình: bỏ sớm.
                    return result
            frame = (_extract_jpeg(bytes(body)) if is_mjpeg
                     else _extract_image(bytes(body)))
            if frame is not None:
                result["frame"] = frame
                result["kind"] = "mjpeg" if is_mjpeg else "snapshot"
            return result
    except Exception as exc:  # cổng đóng, TLS hỏng, timeout...
        result["error"] = str(exc)[:120] or exc.__class__.__name__
        return result


def _rtsp_request(ip: str, port: int, method: str, path: str,
                  timeout: float) -> dict:
    """OPTIONS/DESCRIBE không mật khẩu; ghi mã + codec SDP."""
    entry = {"port": port, "method": method, "path": path,
             "status": 0, "codec": "", "error": ""}
    deadline = time.monotonic() + max(0.2, timeout)
    try:
        with _connect_device(ip, "rtsp", port, deadline) as sock:
            reader = _BufferedSocket(sock, deadline)
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            sock.sendall(
                f"{method} rtsp://{ip}:{port}{path} RTSP/1.0\r\n"
                "CSeq: 1\r\nAccept: application/sdp\r\n"
                "User-Agent: QLGym\r\n\r\n".encode())
            head = reader.read_until(b"\r\n\r\n", 16384)
            status, headers = _parse_headers(head)
            entry["status"] = status
            length = headers.get("content-length", "")
            body = reader.read_exact(
                min(int(length), 32768)) if length.isdigit() else b""
            sdp = body.decode("utf-8", errors="ignore")
            codecs = re.findall(
                r"a=rtpmap:\d+\s+([A-Za-z0-9_-]+)/", sdp)
            if not codecs and "m=video" in sdp:
                codecs = ["(video, chưa rõ codec)"]
            entry["codec"] = ", ".join(dict.fromkeys(codecs))[:80]
            if status == 401:
                entry["error"] = "máy đòi đăng nhập (không thử mật khẩu)"
            return entry
    except Exception as exc:
        entry["error"] = str(exc)[:120] or exc.__class__.__name__
        return entry


def _tcp_open(ip: str, port: int, timeout: float) -> str | None:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return ""
    except OSError:
        return None


def probe_live_image(ip: str, *, open_ports=(), connector=None,
                     fetcher=None, rtsp_prober=None,
                     timeout: float = 1.2) -> dict:
    """Dò hình trực tiếp trên IP máy quét đã phát hiện (chỉ IP
    private, không mật khẩu): cổng 80/8080/8000/443/5000 HTTP(S)
    snapshot/MJPEG, 554/8554 RTSP OPTIONS/DESCRIBE, 37777 chỉ ghi
    mở/đóng. Giao thức FaceId/ZKTeco TCP 4370 chỉ trả mã/log lượt
    quét, không cấp hình; ảnh mặt chỉ có khi máy đẩy kèm sự kiện
    hoặc cấp snapshot/MJPEG như trên."""
    ip = str(ip or "").strip()
    result = {"supported": False, "kind": "", "source": None,
              "snapshot_url": "", "rtsp_ports_open": [],
              "ports": {}, "http_tried": [], "rtsp": [],
              "note": ("Không thấy cổng hình trực tiếp RTSP 554/8554 "
                       "hay endpoint ảnh chụp/MJPEG HTTP không mật "
                       "khẩu; giao thức 4370 chỉ trả mã/log lượt "
                       "quét, ảnh chỉ hiện khi máy đẩy kèm sự kiện.")}
    if not ip or not is_private_ip(ip):
        result["note"] = ("Chưa thấy máy quét nên chưa kiểm tra "
                          "được hình trực tiếp.")
        return result
    known = {int(p) for p in open_ports or ()}
    connect = connector or _tcp_open

    def port_open(port: int) -> bool:
        if port in known:
            return True
        try:
            return connect(ip, port, 0.4) is not None
        except Exception:
            return False

    if connector is None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            opened = list(pool.map(port_open, LIVE_PROBE_PORTS))
    else:
        opened = [port_open(port) for port in LIVE_PROBE_PORTS]
    result["ports"] = {str(port): bool(is_open) for port, is_open
                       in zip(LIVE_PROBE_PORTS, opened)}
    result["rtsp_ports_open"] = [
        port for port in LIVE_IMAGE_PORTS if result["ports"][str(port)]]

    candidates = [(scheme, port, path)
                  for port, scheme in LIVE_HTTP_PORTS
                  if result["ports"][str(port)]
                  for path in SNAPSHOT_PATHS]

    def try_candidate(candidate):
        scheme, port, path = candidate
        entry = {"scheme": scheme, "port": port, "path": path,
                 "status": 0, "content_type": "", "kind": "",
                 "error": ""}
        frame = None
        if fetcher is not None:
            # Bộ đôi test đời cũ: fetcher(ip, port, path) trả
            # (mã, content-type, ít byte đầu).
            try:
                code, ctype, body = fetcher(ip, port, path)
            except Exception as exc:
                entry["error"] = str(exc)[:120]
                return entry, None
            entry["status"] = int(code or 0)
            entry["content_type"] = str(ctype or "").lower()
            body = bytes(body or b"")
            if entry["status"] == 200 and (
                    "multipart" in entry["content_type"]
                    or entry["content_type"].startswith("image/")
                    or body.startswith(b"\xff\xd8")):
                frame = _extract_image(body) or body
                entry["kind"] = ("mjpeg" if "multipart"
                                 in entry["content_type"]
                                 else "snapshot")
            return entry, frame
        fetched = _http_fetch_frame(ip, scheme, port, path,
                                    timeout=timeout)
        entry.update({key: fetched[key] for key in
                      ("status", "content_type", "kind", "error")})
        return entry, fetched["frame"]

    if fetcher is None and len(candidates) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(try_candidate, candidates))
    else:
        outcomes = [try_candidate(candidate)
                    for candidate in candidates]
    port_order = {port: index for index, (port, _scheme)
                  in enumerate(LIVE_HTTP_PORTS)}
    path_order = {path: index for index, path in enumerate(SNAPSHOT_PATHS)}
    outcomes.sort(key=lambda item: (
        port_order[item[0]["port"]], path_order[item[0]["path"]]))
    result["http_tried"] = [entry for entry, _frame in outcomes]
    for entry, frame in outcomes:
        if frame:
            source = {"ip": ip, "scheme": entry["scheme"],
                      "port": entry["port"], "path": entry["path"],
                      "kind": entry["kind"] or "snapshot"}
            result["source"] = source
            result["kind"] = source["kind"]
            result["supported"] = True
            result["snapshot_url"] = (
                f"{source['scheme']}://{ip}:{source['port']}"
                f"{source['path']}")
            break

    # RTSP chỉ dò thật khi không dùng bộ đôi test, hoặc test cấp
    # rtsp_prober riêng: test cũ không được gọi mạng thật.
    if rtsp_prober is not None or (connector is None
                                   and fetcher is None):
        probe_rtsp = rtsp_prober or (
            lambda port: [_rtsp_request(ip, port, "OPTIONS", "/",
                                        timeout)]
            + [_rtsp_request(ip, port, "DESCRIBE", path, timeout)
               for path in RTSP_PATHS])
        for port in result["rtsp_ports_open"]:
            try:
                result["rtsp"].extend(probe_rtsp(port))
            except Exception as exc:
                result["rtsp"].append({
                    "port": port, "method": "DESCRIBE", "path": "/",
                    "status": 0, "codec": "",
                    "error": str(exc)[:120]})

    if result["supported"]:
        result["note"] = (
            f"Máy cấp hình trực tiếp qua {result['kind']} "
            f"{result['snapshot_url']} (không mật khẩu) — modal "
            "quét hiện hình thật từ máy.")
    elif result["rtsp_ports_open"]:
        codecs = sorted({entry["codec"] for entry in result["rtsp"]
                         if entry.get("codec")})
        result["note"] = (
            "Thấy cổng RTSP "
            + ", ".join(str(p) for p in result["rtsp_ports_open"])
            + (f" (codec {', '.join(codecs)})" if codecs else "")
            + " nhưng máy không cấp snapshot/MJPEG HTTP không mật "
              "khẩu; luồng RTSP thường là H264 mà thư viện chuẩn "
              "không giải mã được nên chưa khẳng định xem được "
              "hình trực tiếp.")
    return result


def _save_live_probe(conn: sqlite3.Connection, ip: str,
                     result: dict) -> None:
    stored = {key: result.get(key) for key in (
        "supported", "kind", "source", "snapshot_url",
        "rtsp_ports_open", "ports", "http_tried", "rtsp", "note")}
    stored["ip"] = ip
    _set_setting(conn, "lan_live_probe", json.dumps(
        stored, ensure_ascii=False))
    _set_setting(conn, "lan_live_probe_at", str(time.time()))
    _set_setting(conn, "lan_live_source", json.dumps(
        result["source"], ensure_ascii=False)
        if result.get("source") else "")
    conn.commit()


def _load_live_probe(conn: sqlite3.Connection) -> dict | None:
    try:
        stored = json.loads(_get_setting(conn, "lan_live_probe")
                            or "null")
    except ValueError:
        return None
    return stored if isinstance(stored, dict) else None


def _live_source(conn: sqlite3.Connection) -> dict | None:
    """Nguồn hình đã lưu, chỉ nhận đúng dạng đã dò được: IP private
    trùng IP máy quét hiện tại, cổng/đường dẫn trong danh sách dò
    (cài đặt bị sửa tay không biến proxy thành cầu tới nơi khác)."""
    try:
        source = json.loads(_get_setting(conn, "lan_live_source")
                            or "null")
    except ValueError:
        return None
    if not isinstance(source, dict):
        return None
    ip = str(source.get("ip") or "")
    scheme = str(source.get("scheme") or "")
    path = str(source.get("path") or "")
    kind = str(source.get("kind") or "")
    try:
        port = int(source.get("port") or 0)
    except (TypeError, ValueError):
        return None
    if not is_private_ip(ip) \
            or ip != _get_setting(conn, "lan_device_ip") \
            or (port, scheme) not in LIVE_HTTP_PORTS \
            or path not in SNAPSHOT_PATHS \
            or kind not in ("snapshot", "mjpeg"):
        return None
    return {"ip": ip, "scheme": scheme, "port": port,
            "path": path, "kind": kind}


def _public_live_status(result: dict) -> dict:
    """Trạng thái cho frontend: không lộ IP/nguồn hình của máy."""
    if result.get("supported"):
        return {"supported": True, "kind": result.get("kind") or "",
                "note": "Hình trực tiếp từ máy quét"}
    if result.get("rtsp_ports_open"):
        note = ("Máy chưa cấp hình trực tiếp xem được qua LAN: "
                "có cổng RTSP nhưng không có snapshot/MJPEG HTTP "
                "không mật khẩu.")
    elif result.get("ports"):
        note = ("Máy chưa cấp hình trực tiếp qua LAN (đã dò "
                "snapshot/MJPEG/RTSP không mật khẩu).")
    else:
        note = result.get("note") or "Máy chưa cấp hình trực tiếp."
    return {"supported": False, "kind": "", "note": note}


def live_view_status(conn: sqlite3.Connection, *, force: bool = False,
                     prober=None, now: float | None = None) -> dict:
    """Trạng thái hình trực tiếp cho modal quét: dò lại khi chưa có
    kết quả/hết cache ngắn (30 giây), không dò dồn dập mỗi lần mở
    modal. Nguồn hình lưu app_settings, frontend không thấy IP."""
    ip = _get_setting(conn, "lan_device_ip")
    if not ip or not is_private_ip(ip):
        return {"supported": False, "kind": "",
                "note": ("Chưa thấy máy quét nên chưa có hình "
                         "trực tiếp.")}
    moment = time.time() if now is None else now
    cached = _load_live_probe(conn)
    try:
        probed_at = float(_get_setting(conn, "lan_live_probe_at")
                          or 0)
    except ValueError:
        probed_at = 0.0
    age = moment - probed_at
    if cached and cached.get("ip") == ip and (
            age < LIVE_PROBE_TTL_SECONDS
            or (force and age < 3.0)):
        return _public_live_status(cached)
    with _LIVE_PROBE_LOCK:
        # Luồng khác vừa dò xong trong lúc chờ khóa: dùng luôn.
        cached = _load_live_probe(conn)
        try:
            probed_at = float(
                _get_setting(conn, "lan_live_probe_at") or 0)
        except ValueError:
            probed_at = 0.0
        if cached and cached.get("ip") == ip \
                and moment - probed_at < 3.0:
            return _public_live_status(cached)
        open_ports = [int(p) for p in
                      _get_setting(conn, "lan_device_ports").split(",")
                      if p.strip().isdigit()]
        result = (prober or probe_live_image)(
            ip, open_ports=open_ports)
        _save_live_probe(conn, ip, result)
        return _public_live_status(result)


def fetch_live_frame(conn: sqlite3.Connection, *,
                     timeout: float = 2.5,
                     now: float | None = None) -> bytes | None:
    """Một khung JPEG mới nhất từ nguồn đã dò: snapshot fetch lại,
    MJPEG đọc tới hết một khung. Mất hình thì dò lại nguồn (có
    trần tần suất) rồi thử lại một lần."""
    source = _live_source(conn)
    if source is None:
        live_view_status(conn, now=now)
        source = _live_source(conn)
    if source is not None:
        fetched = _http_fetch_frame(
            source["ip"], source["scheme"], source["port"],
            source["path"], timeout=timeout)
        if fetched["frame"]:
            return fetched["frame"]
    moment = time.time() if now is None else now
    try:
        probed_at = float(_get_setting(conn, "lan_live_probe_at")
                          or 0)
    except ValueError:
        probed_at = 0.0
    if moment - probed_at < LIVE_REPROBE_MIN_SECONDS:
        return None
    live_view_status(conn, force=True, now=moment)
    source = _live_source(conn)
    if source is None:
        return None
    fetched = _http_fetch_frame(
        source["ip"], source["scheme"], source["port"],
        source["path"], timeout=timeout)
    return fetched["frame"]


def device_status(conn: sqlite3.Connection, *, port: int = 8765,
                  include_raw: bool = False) -> dict:
    local_ips = local_lan_ips()
    ip = _get_setting(conn, "lan_device_ip")
    status = _get_setting(conn, "lan_scan_status") or (
        "found" if ip else "not_found")
    live_source = _live_source(conn)
    live_cached = _load_live_probe(conn) or {}
    if live_cached.get("ip") != ip:
        live_cached = {}
    result = {
        "status": status,
        "device_ip": ip,
        "open_ports": [int(p) for p in
                       _get_setting(conn, "lan_device_ports").split(",")
                       if p.strip().isdigit()],
        "signature": _get_setting(conn, "lan_device_signature") == "1",
        "last_scan_at": _get_setting(conn, "lan_last_scan_at"),
        "local_ips": local_ips,
        "subnet": ".".join(local_ips[0].split(".")[:3]) + ".0/24",
        "receive_url": f"http://{local_ips[0]}:{port}/api/face-events",
        "receive_urls": [
            f"http://{local}:{port}/api/face-events"
            for local in local_ips],
        "app_version": APP_VERSION,
        "protocol": "FaceId/ZKTeco TCP 4370",
        "zk_devices": saved_zk_devices(conn),
        "last_ping_at": _get_setting(conn, "zk_last_ping_at"),
        "last_new_logs": _get_setting(conn, "zk_last_new_logs"),
        "clock_skew_seconds": _get_setting(
            conn, "zk_clock_skew_seconds"),
        "live_image": {
            "rtsp_ports_open": live_cached.get("rtsp_ports_open") or [p for p in
                                [int(x) for x in
                                 _get_setting(conn, "lan_device_ports")
                                 .split(",") if x.strip().isdigit()]
                                if p in LIVE_IMAGE_PORTS],
            "supported": live_source is not None,
            "kind": live_source["kind"] if live_source else "",
            "note": ("Máy cấp hình trực tiếp qua LAN; modal quét "
                     "hiện hình thật từ máy."
                     if live_source else
                     "Chưa thấy nguồn hình trực tiếp (snapshot/MJPEG "
                     "HTTP không mật khẩu) trên máy; mở modal quét "
                     "app tự dò lại, hoặc xuất chẩn đoán để xem "
                     "từng cổng/endpoint đã thử."),
        },
        "note": ("Máy FaceId TCP 4370: app tự dò mọi subnet hiện tại, "
                 "chỉ nhập log mới từ mốc đã nhập; chưa test máy thật "
                 "tại phòng khách."),
    }
    if include_raw:
        result["raw_events"] = recent_raw_events(conn)
    return result


def scan_and_save(conn: sqlite3.Connection, ip_override: str = "",
                  *, connector=None, discover_fn=None) -> dict:
    """Tìm máy quét và tự lưu IP. IP tay chỉ là dự phòng nâng cao."""
    _set_setting(conn, "lan_scan_status", "searching")
    conn.commit()
    candidates: list[dict] = []
    try:
        if str(ip_override or "").strip():
            candidates = [probe_ip(str(ip_override).strip(),
                                   connector=connector)]
            candidates = [c for c in candidates if c["open_ports"]]
        else:
            saved = _get_setting(conn, "lan_device_ip")
            if saved and is_private_ip(saved):
                current = probe_ip(saved, connector=connector)
                if current["open_ports"]:
                    candidates = [current]
            if not candidates:
                finder = discover_fn or (
                    lambda: discover(connector=connector))
                candidates = finder()
    except ValueError:
        _set_setting(conn, "lan_scan_status", "not_found")
        _set_setting(conn, "lan_last_scan_at", _now_text())
        conn.commit()
        raise
    best = candidates[0] if candidates else None
    _set_setting(conn, "lan_last_scan_at", _now_text())
    if best:
        _set_setting(conn, "lan_device_ip", best["ip"])
        _set_setting(conn, "lan_device_ports",
                     ",".join(str(p) for p in best["open_ports"]))
        _set_setting(conn, "lan_device_signature",
                     "1" if best["signature"] else "0")
        _set_setting(conn, "lan_scan_status", "found")
    else:
        _set_setting(conn, "lan_scan_status", "not_found")
    try:
        conn.execute(
            "INSERT INTO audit_logs(user_id, action, detail)"
            " VALUES(NULL, 'lan_scan', ?)",
            (json.dumps({
                "found": bool(best),
                "candidates": [
                    {"ip": c["ip"], "open_ports": c["open_ports"],
                     "signature": c["signature"]}
                    for c in candidates[:10]],
            }, ensure_ascii=False)[:1000],))
    except sqlite3.Error:
        pass
    conn.commit()
    result = device_status(conn)
    result["candidates"] = candidates[:10]
    return result


_SECRET_KEY = re.compile(
    r"token|secret|password|passwd|api[_-]?key|app[_-]?key|"
    r"authorization|credential", re.IGNORECASE)


def masked_payload(value: object, *, depth: int = 0) -> object:
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        return {
            str(key)[:80]: ("***" if _SECRET_KEY.search(str(key))
                            else masked_payload(item, depth=depth + 1))
            for key, item in list(value.items())[:50]}
    if isinstance(value, list):
        return [masked_payload(item, depth=depth + 1)
                for item in value[:20]]
    if isinstance(value, str):
        return value[:200] + ("…" if len(value) > 200 else "")
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def log_raw_event(conn: sqlite3.Connection, source_ip: str,
                  payload: object) -> None:
    """Nhật ký payload thô gần nhất cho chẩn đoán từ xa: cắt ngắn,
    che secret/token, không bao giờ làm sập luồng quét."""
    try:
        detail = json.dumps({
            "source_ip": str(source_ip or "")[:64],
            "at": _now_text(),
            "payload": masked_payload(payload),
        }, ensure_ascii=False)[:1000]
        conn.execute(
            "INSERT INTO audit_logs(user_id, action, detail)"
            " VALUES(NULL, 'face_event_raw', ?)", (detail,))
    except Exception:
        pass


def recent_raw_events(conn: sqlite3.Connection,
                      limit: int = 10) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT detail, created_at FROM audit_logs"
            " WHERE action = 'face_event_raw' ORDER BY id DESC"
            " LIMIT ?", (max(1, min(int(limit), 50)),)).fetchall()
    except sqlite3.Error:
        return []
    events = []
    for row in rows:
        try:
            item = json.loads(row[0])
        except (TypeError, ValueError):
            item = {"payload": str(row[0] or "")[:500]}
        item["logged_at"] = str(row[1] or "")
        events.append(item)
    return events


def _http_get(ip: str, port: int, path: str,
              timeout: float = 1.5) -> tuple[int, str]:
    with socket.create_connection((ip, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(
            f"GET {path} HTTP/1.0\r\nHost: {ip}\r\n"
            "Accept: application/json\r\nConnection: close\r\n\r\n"
            .encode())
        chunks = []
        total = 0
        while total < 65536:
            chunk = sock.recv(8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    raw = b"".join(chunks).decode("utf-8", errors="ignore")
    head, _, body = raw.partition("\r\n\r\n")
    match = re.search(r"HTTP/\S+\s+(\d+)", head)
    return (int(match.group(1)) if match else 0), body


def poll_device(conn: sqlite3.Connection, import_callback=None,
                *, fetcher=None) -> dict:
    """Thử poll endpoint HTTP thường gặp trên máy đã tìm thấy. Mọi
    phản hồi lạ ghi log chẩn đoán cắt ngắn thay vì lỗi cứng."""
    status = device_status(conn)
    ip = status["device_ip"]
    if not ip or not is_private_ip(ip):
        return {"polled": False, "reason": "Chưa thấy máy quét"}
    http_ports = [p for p in status["open_ports"] if p in HTTP_PORTS] \
        or [80]
    fetch = fetcher or _http_get
    tried = []
    for port in http_ports:
        for path in POLL_PATHS:
            try:
                code, body = fetch(ip, port, path)
            except Exception as exc:
                tried.append({"port": port, "path": path,
                              "error": str(exc)[:120]})
                continue
            tried.append({"port": port, "path": path, "status": code})
            records = None
            try:
                data = json.loads(body)
                if isinstance(data, list):
                    records = data
                elif isinstance(data, dict):
                    for key in ("records", "data", "events",
                                "attendanceList", "list"):
                        if isinstance(data.get(key), list):
                            records = data[key]
                            break
            except (TypeError, ValueError):
                records = None
            if records:
                log_raw_event(conn, ip, {"poll_path": path,
                                         "records": records[:5]})
                imported = None
                if import_callback is not None:
                    imported = import_callback(records)
                conn.commit()
                return {"polled": True, "port": port, "path": path,
                        "records": len(records), "imported": imported}
            if code and code != 404:
                log_raw_event(conn, ip, {
                    "poll_path": path, "status": code,
                    "body": str(body or "")[:300]})
    conn.commit()
    return {"polled": True, "records": 0, "tried": tried[:20]}


def diagnostics_text(conn: sqlite3.Connection, *,
                     include_raw: bool = False,
                     live_image_probe=None) -> str:
    status = device_status(conn, include_raw=include_raw)
    live = (live_image_probe or probe_live_image)(
        status["device_ip"], open_ports=status["open_ports"])
    if live_image_probe is None and status["device_ip"] \
            and is_private_ip(status["device_ip"]):
        # Chẩn đoán dò tươi: lưu luôn nguồn/cache cho modal quét.
        _save_live_probe(conn, status["device_ip"], live)
    live_ports = live.get("ports") or {}
    live_lines = [
        "Hình trực tiếp từ máy: " + (
            f"có — {live.get('kind') or 'snapshot'} "
            f"{live.get('snapshot_url') or ''}".rstrip()
            if live.get("supported")
            else "không có/không khẳng định được"),
        "Nguồn hình đang dùng: " + (
            live.get("snapshot_url") or "(không)"),
        "Cổng dò hình: " + (", ".join(
            f"{port} {'mở' if live_ports.get(str(port)) else 'đóng'}"
            for port in LIVE_PROBE_PORTS)
            if live_ports else "(chưa dò — chưa thấy máy quét)"),
        f"Cổng RTSP mở: {', '.join(str(p) for p in live.get('rtsp_ports_open') or []) or '(không)'}",
        "Endpoint HTTP(S) hình đã thử (không mật khẩu):",
    ]
    if live.get("http_tried"):
        for entry in live["http_tried"]:
            outcome = (f"-> {entry.get('status') or 'không đáp'}"
                       + (f" ({entry['content_type']})"
                          if entry.get("content_type") else "")
                       + (f" [{entry['kind']}]"
                          if entry.get("kind") else "")
                       + (f" lỗi: {entry['error']}"
                          if entry.get("error") else ""))
            live_lines.append(
                f"  {entry.get('scheme')}://{status['device_ip']}:"
                f"{entry.get('port')}{entry.get('path')} {outcome}")
    else:
        live_lines.append(
            "  (không cổng HTTP(S) nào mở nên chưa thử endpoint)")
    live_lines.append("RTSP đã thử (OPTIONS/DESCRIBE, không mật khẩu):")
    if live.get("rtsp"):
        for entry in live["rtsp"]:
            live_lines.append(
                f"  rtsp://{status['device_ip']}:{entry.get('port')}"
                f"{entry.get('path')} {entry.get('method')} "
                f"-> {entry.get('status') or 'không đáp'}"
                + (f" codec {entry['codec']}"
                   if entry.get("codec") else "")
                + (f" lỗi: {entry['error']}"
                   if entry.get("error") else ""))
    elif live.get("rtsp_ports_open"):
        live_lines.append("  (cổng RTSP mở nhưng chưa dò DESCRIBE)")
    else:
        live_lines.append("  (không cổng RTSP nào mở)")
    live_lines.append(
        f"Ghi chú hình trực tiếp: {live.get('note') or ''}")
    lines = [
        "QLGym — Chẩn đoán kết nối máy quét LAN",
        f"Phiên bản: {APP_VERSION}",
        f"Thời gian xuất (UTC): {_now_text()}",
        f"IP máy tính: {', '.join(status['local_ips'])}",
        f"Subnet quét: {status['subnet']}",
        f"Trạng thái: {status['status']}",
        f"IP máy quét tìm thấy: {status['device_ip'] or '(chưa thấy)'}",
        "Cổng mở: " + (", ".join(str(p) for p in status["open_ports"])
                       or "(không)"),
        f"Dấu hiệu DAHAHI/DAH-1017: {'có' if status['signature'] else 'chưa rõ'}",
        f"Quét gần nhất (UTC): {status['last_scan_at'] or '(chưa quét)'}",
        f"Địa chỉ nhận sự kiện: {status['receive_url']}",
        f"Giao thức máy quét: {status['protocol']}",
        "Máy FaceId tìm thấy: " + (
            ", ".join(f"{d.get('ip')}:4370 ID={d.get('device_id') or '?'}"
                      for d in status["zk_devices"]) or "(chưa thấy)"),
        f"Ping gần nhất (UTC): {status['last_ping_at'] or '(chưa)'}",
        f"Số log mới lần đồng bộ gần nhất: {status['last_new_logs'] or '0'}",
        f"Lệch giờ máy (giây): {status['clock_skew_seconds'] or '(chưa rõ)'}",
        *live_lines,
        "Mốc log: chỉ nhập log mới từ mốc đã nhập theo ID máy; lần đầu chỉ lấy 10 phút gần nhất.",
        "",
        "Lưu ý: chưa test với máy DAH-1017 thật; cần máy thật để chốt",
        "giao thức trước khi giao khách hàng loạt.",
    ]
    if include_raw:
        lines += ["", "Payload thô gần nhất (đã cắt ngắn/lọc secret):"]
        for event in status.get("raw_events", []):
            lines.append(json.dumps(event, ensure_ascii=False)[:1000])
        if not status.get("raw_events"):
            lines.append("(chưa có payload nào)")
    return "\n".join(lines) + "\n"


# ---------- FaceId/ZKTeco TCP 4370 ----------
def all_subnet_prefixes() -> list[str]:
    """Mọi subnet /24 private của máy tính (đổi mạng/phòng vẫn tự tìm)."""
    prefixes = []
    for ip in local_lan_ips():
        prefix = ".".join(ip.split(".")[:3])
        if prefix not in prefixes and is_private_ip(f"{prefix}.1"):
            prefixes.append(prefix)
    return prefixes


def discover_zk(prefixes=None, *, prober=None, max_workers: int = 32,
                deadline_seconds: float = 30.0) -> list[dict]:
    from . import zkteco
    probe = prober or zkteco.probe_zk
    hosts = []
    for prefix in (prefixes or all_subnet_prefixes()):
        if re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", str(prefix)) \
                and is_private_ip(f"{prefix}.1"):
            hosts.extend(f"{prefix}.{last}" for last in range(1, 255))
    found = []
    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(int(max_workers), 128))) as pool:
        futures = {pool.submit(probe, host): host for host in hosts}
        try:
            for future in concurrent.futures.as_completed(
                    futures, timeout=max(1.0, deadline_seconds)):
                try:
                    item = future.result()
                except Exception:
                    continue
                if item:
                    found.append(item)
        except concurrent.futures.TimeoutError:
            pass
    found.sort(key=lambda item: item["ip"])
    return found


def saved_zk_devices(conn: sqlite3.Connection) -> list[dict]:
    try:
        devices = json.loads(_get_setting(conn, "zk_devices") or "[]")
    except ValueError:
        return []
    return [d for d in devices if isinstance(d, dict)
            and is_private_ip(d.get("ip", ""))]


def scan_zk_and_save(conn: sqlite3.Connection, *, prober=None,
                     prefixes=None) -> list[dict]:
    devices = discover_zk(prefixes, prober=prober)
    if devices:
        _set_setting(conn, "zk_devices", json.dumps(devices))
        _set_setting(conn, "lan_device_ip", devices[0]["ip"])
        _set_setting(conn, "lan_device_ports", "4370")
        _set_setting(conn, "lan_device_signature", "1")
        _set_setting(conn, "lan_scan_status", "found")
        _set_setting(conn, "lan_last_scan_at", _now_text())
        _set_setting(conn, "zk_last_ping_at", _now_text())
        conn.commit()
    return devices


def sync_zk(conn: sqlite3.Connection, import_callback=None, *,
            device_factory=None, now=None) -> dict:
    """Kết nối mọi máy FaceId đã dò, lấy log mới từ mốc breakpoint
    theo ID máy; lần đầu chỉ lấy cửa sổ 10 phút gần nhất, không đổ
    lịch sử cũ vào điểm danh hôm nay."""
    from . import zkteco
    from datetime import datetime as _dt, timedelta as _td
    factory = device_factory or (
        lambda ip: zkteco.ZKDevice(ip, timeout=5.0))
    now_local = now or _dt.now()
    total_new = 0
    results = []
    for saved in saved_zk_devices(conn):
        ip = saved["ip"]
        device = factory(ip)
        try:
            if not device.connect():
                results.append({"ip": ip, "connected": False})
                continue
            device_id = device.device_id() or saved.get("device_id") \
                or ip
            device.register_events()
            device_moment = device.device_time()
            skew = (round((device_moment - now_local).total_seconds())
                    if device_moment else None)
            records = device.attendance()
        except Exception as exc:
            results.append({"ip": ip, "connected": False,
                            "error": str(exc)[:160]})
            continue
        finally:
            device.close()
        key = f"zk_breakpoint_{re.sub(r'[^A-Za-z0-9_.-]', '_', device_id)}"
        breakpoint_text = _get_setting(conn, key)
        try:
            breakpoint = _dt.fromisoformat(breakpoint_text)
        except ValueError:
            breakpoint = now_local - _td(minutes=10)
        fresh = [r for r in records if r["timestamp"] > breakpoint]
        fresh.sort(key=lambda r: r["timestamp"])
        payloads = [{
            "personcode": r["user_id"],
            "attenTime": r["timestamp"].strftime("%Y-%m-%d %H:%M:%S"),
            "attenId": (f"zk:{device_id}:{r['user_id']}:"
                        f"{r['timestamp'].isoformat()}:{r['punch']}"),
            "direction": r["punch"],
        } for r in fresh]
        imported = None
        if payloads and import_callback is not None:
            imported = import_callback(payloads, device_id)
        if fresh:
            _set_setting(conn, key, fresh[-1]["timestamp"].isoformat())
        _set_setting(conn, "zk_last_ping_at", _now_text())
        _set_setting(conn, "zk_last_new_logs", str(len(fresh)))
        if skew is not None:
            _set_setting(conn, "zk_clock_skew_seconds", str(skew))
        log_raw_event(conn, ip, {
            "protocol": "FaceId/ZKTeco TCP 4370",
            "device_id": device_id, "new_logs": len(fresh),
            "clock_skew_seconds": skew,
            "records": payloads[:5]})
        conn.commit()
        total_new += len(fresh)
        results.append({"ip": ip, "device_id": device_id,
                        "connected": True, "new_logs": len(fresh),
                        "clock_skew_seconds": skew,
                        "imported": imported})
    return {"devices": results, "new_logs": total_new}


def _zk_device(ip: str):
    from . import zkteco
    return zkteco.ZKDevice(ip, timeout=3.0)


def _uid_collision_code(conn: sqlite3.Connection, code: str) -> str:
    """Mã của hội viên khác trùng UID 2 byte suy từ SĐT (hai SĐT
    lệch bội 60000): gửi hồ sơ/xóa theo UID sẽ ghi đè hoặc xóa
    mẫu mặt của người kia trên máy, nên phải chặn và báo rõ."""
    from . import zkteco
    uid = zkteco.ZKDevice.uid_for_code(code)
    if not uid:
        return ""
    own = "".join(ch for ch in str(code) if ch.isdigit())
    if len(own) == 11 and own.startswith("84"):
        own = "0" + own[2:]
    try:
        rows = conn.execute(
            "SELECT phone, '' FROM members WHERE deleted_at IS NULL "
            "UNION ALL SELECT '', external_member_id "
            "FROM member_face_enrollments "
            "WHERE status != 'disabled'").fetchall()
    except Exception:
        return ""
    for row in rows:
        for value in (row[0], row[1]):
            other = "".join(ch for ch in str(value or "")
                            if ch.isdigit())
            if len(other) == 11 and other.startswith("84"):
                other = "0" + other[2:]
            if other and other != own and \
                    zkteco.ZKDevice.uid_for_code(other) == uid:
                return str(value)
    return ""


def enroll_profile(conn: sqlite3.Connection, code: str,
                   name: str) -> dict:
    """Gửi hồ sơ xuống máy quét + kích hoạt đăng ký mặt cho đúng mã
    app cấp (mã trên máy = SĐT). Best-effort theo giao thức 4370:
    máy chưa thấy/từ chối lệnh thì trả hướng dẫn đăng ký trên máy
    theo mã, luồng lễ tân vẫn tiếp tục chờ kết quả quét. Chưa test
    máy DAH-1017 thật."""
    code = str(code or "").strip()
    collision = _uid_collision_code(conn, code)
    if collision:
        return {"ok": False, "sent": False, "enroll_started": False,
                "message": f"Mã {code} trùng vị trí trên máy quét "
                           f"với hội viên {collision}: đăng ký mặt "
                           f"trên máy theo mã riêng khác, không gửi "
                           f"đè hồ sơ người kia."}
    ip = _get_setting(conn, "lan_device_ip")
    if not ip or not is_private_ip(ip):
        return {"ok": False, "sent": False, "enroll_started": False,
                "message": f"Chưa thấy máy quét: đăng ký mặt trên máy "
                           f"theo mã {code} khi máy nối lại."}
    device = _zk_device(ip)
    try:
        if not device.connect():
            return {"ok": False, "sent": False,
                    "enroll_started": False,
                    "message": f"Máy quét chưa nhận lệnh: đăng ký mặt "
                               f"trên máy theo mã {code}."}
        sent = device.set_user(code, name)
        started = device.start_enroll(code) if sent else False
        if sent and started:
            message = (f"Đã gửi hồ sơ mã {code} xuống máy quét, "
                       f"bảo khách nhìn thẳng vào máy lấy mẫu mặt.")
        elif sent:
            message = (f"Đã gửi hồ sơ mã {code} xuống máy quét. "
                       f"Máy chưa tự mở đăng ký mặt: bấm đăng ký "
                       f"trên máy cho mã {code} rồi bảo khách nhìn máy.")
        else:
            message = (f"Máy quét chưa nhận hồ sơ: đăng ký mặt trên "
                       f"máy theo mã {code}.")
        return {"ok": bool(sent), "sent": bool(sent),
                "enroll_started": bool(started), "message": message}
    except (OSError, ConnectionError):
        return {"ok": False, "sent": False, "enroll_started": False,
                "message": f"Mất kết nối máy quét: đăng ký mặt trên "
                           f"máy theo mã {code} khi máy nối lại."}
    finally:
        device.close()


def delete_profile(conn: sqlite3.Connection, code: str) -> dict:
    """Xóa/vô hiệu mẫu mặt trên máy: hủy đăng ký dở, xóa/khóa hội
    viên. Best-effort; máy không nhận thì báo rõ để lễ tân xóa tay
    trên máy, không để người rác âm thầm."""
    code = str(code or "").strip()
    collision = _uid_collision_code(conn, code)
    if collision:
        return {"ok": False, "deleted": False,
                "message": f"Mã {code} trùng vị trí trên máy quét "
                           f"với hội viên {collision}: xóa tay đúng "
                           f"mẫu của mã {code} trên máy, app không "
                           f"xóa nhầm mẫu người kia."}
    ip = _get_setting(conn, "lan_device_ip")
    if not ip or not is_private_ip(ip):
        return {"ok": False, "deleted": False,
                "message": f"Chưa thấy máy quét để xóa mẫu mã {code}; "
                           f"xóa tay trên máy khi máy nối lại."}
    device = _zk_device(ip)
    try:
        if not device.connect():
            return {"ok": False, "deleted": False,
                    "message": f"Máy quét chưa nhận lệnh xóa mã {code}; "
                               f"xóa tay trên máy."}
        device.cancel_capture()
        deleted = device.delete_user(code)
        return {"ok": bool(deleted), "deleted": bool(deleted),
                "message": (f"Đã xóa mẫu mặt mã {code} trên máy quét."
                            if deleted else
                            f"Máy quét chưa xóa được mã {code}; "
                            f"xóa tay trên máy.")}
    except (OSError, ConnectionError):
        return {"ok": False, "deleted": False,
                "message": f"Mất kết nối máy quét khi xóa mã {code}; "
                           f"xóa tay trên máy khi máy nối lại."}
    finally:
        device.close()
