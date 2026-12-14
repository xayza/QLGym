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
import time
from datetime import datetime, timezone

PROBE_PORTS = (80, 443, 8080, 8000, 5000, 4370, 37777, 554, 8554)
HTTP_PORTS = (80, 8080, 8000, 5000)
POLL_PATHS = ("/api/attendance", "/api/events", "/api/face-events",
              "/attendance", "/events", "/api/logs", "/log")
from .version import APP_VERSION
_PRIVATE_NETS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))


def is_private_ip(value: object) -> bool:
    try:
        ip = ipaddress.ip_address(str(value or "").strip())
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
    ip = str(ip or "").strip()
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


LIVE_IMAGE_PORTS = (554, 8554)
SNAPSHOT_PATHS = ("/snapshot.jpg", "/cgi-bin/snapshot.cgi",
                  "/ISAPI/Streaming/channels/101/picture",
                  "/onvif/device_service", "/snap.jpg",
                  "/cgi-bin/currentpic.cgi")


def _http_get_head(ip: str, port: int, path: str,
                   timeout: float = 0.8) -> tuple[int, str, bytes]:
    """GET cắt ngắn cho chẩn đoán ảnh chụp: trả mã, content-type và
    ít byte đầu để nhận diện JPEG/PNG, không tải ảnh lớn."""
    with socket.create_connection((ip, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(
            f"GET {path} HTTP/1.0\r\nHost: {ip}\r\n"
            "Accept: image/jpeg,image/png\r\nConnection: close\r\n\r\n"
            .encode())
        chunks = []
        total = 0
        while total < 8192:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    text = head.decode("utf-8", errors="ignore")
    match = re.search(r"HTTP/\S+\s+(\d+)", text)
    ctype = re.search(r"content-type:\s*([^\r\n;]+)", text,
                      re.IGNORECASE)
    return (int(match.group(1)) if match else 0,
            ctype.group(1).strip().lower() if ctype else "", body[:64])


def probe_live_image(ip: str, *, open_ports=(), connector=None,
                     fetcher=None) -> dict:
    """Kiểm tra máy có luồng hình/ảnh chụp trực tiếp qua LAN không:
    cổng RTSP 554/8554 và endpoint ảnh chụp HTTP thường gặp. Giao
    thức FaceId/ZKTeco TCP 4370 chỉ trả mã/log lượt quét, không cấp
    hình soi gương màn hình máy; ảnh mặt chỉ có khi máy đẩy kèm sự
    kiện (attenImage) qua HTTP/ADMS."""
    ip = str(ip or "").strip()
    result = {"rtsp_ports_open": [], "snapshot_url": "",
              "supported": False,
              "note": ("Không thấy cổng hình trực tiếp RTSP 554/8554 "
                       "hay endpoint ảnh chụp; giao thức 4370 chỉ trả "
                       "mã/log lượt quét, ảnh chỉ hiện khi máy đẩy "
                       "kèm sự kiện.")}
    if not ip or not is_private_ip(ip):
        result["note"] = "Chưa thấy máy quét nên chưa kiểm tra được hình trực tiếp."
        return result
    connect = connector or _tcp_banner
    known = {int(p) for p in open_ports or ()}
    for port in LIVE_IMAGE_PORTS:
        if port in known:
            result["rtsp_ports_open"].append(port)
            continue
        try:
            banner = connect(ip, port, 0.5)
        except Exception:
            banner = None
        if banner is not None:
            result["rtsp_ports_open"].append(port)
    fetch = fetcher or _http_get_head
    http_ports = [p for p in known if p in HTTP_PORTS] or [80]
    for port in http_ports:
        for path in SNAPSHOT_PATHS:
            try:
                code, ctype, body = fetch(ip, port, path)
            except Exception:
                continue
            is_image = ctype.startswith("image/") or body.startswith(
                (b"\xff\xd8\xff", b"\x89PNG"))
            if code == 200 and is_image:
                result["snapshot_url"] = f"http://{ip}:{port}{path}"
                break
        if result["snapshot_url"]:
            break
    if result["snapshot_url"]:
        result["supported"] = True
        result["note"] = ("Máy có endpoint ảnh chụp trực tiếp: "
                          + result["snapshot_url"])
    elif result["rtsp_ports_open"]:
        result["note"] = (
            "Thấy cổng RTSP "
            + ", ".join(str(p) for p in result["rtsp_ports_open"])
            + " nhưng chưa có tài khoản/đường dẫn luồng của hãng nên "
              "chưa khẳng định xem được hình trực tiếp.")
    return result


def device_status(conn: sqlite3.Connection, *, port: int = 8765,
                  include_raw: bool = False) -> dict:
    local_ips = local_lan_ips()
    ip = _get_setting(conn, "lan_device_ip")
    status = _get_setting(conn, "lan_scan_status") or (
        "found" if ip else "not_found")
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
            "rtsp_ports_open": [p for p in
                                [int(x) for x in
                                 _get_setting(conn, "lan_device_ports")
                                 .split(",") if x.strip().isdigit()]
                                if p in LIVE_IMAGE_PORTS],
            "supported": False,
            "note": ("Giao thức FaceId/ZKTeco TCP 4370 chỉ trả mã/log "
                     "lượt quét, không cấp hình trực tiếp soi gương "
                     "màn hình máy; ảnh mặt chỉ hiện khi máy đẩy kèm "
                     "sự kiện. Xuất chẩn đoán để dò cổng RTSP/endpoint "
                     "ảnh chụp trên máy thật."),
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
        "Hình trực tiếp từ máy: " + (
            live["snapshot_url"] if live["supported"]
            else "không có/không khẳng định được"),
        f"Cổng RTSP mở: {', '.join(str(p) for p in live['rtsp_ports_open']) or '(không)'}",
        f"Ghi chú hình trực tiếp: {live['note']}",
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


def enroll_profile(conn: sqlite3.Connection, code: str,
                   name: str) -> dict:
    """Gửi hồ sơ xuống máy quét + kích hoạt đăng ký mặt cho đúng mã
    app cấp (mã trên máy = SĐT). Best-effort theo giao thức 4370:
    máy chưa thấy/từ chối lệnh thì trả hướng dẫn đăng ký trên máy
    theo mã, luồng lễ tân vẫn tiếp tục chờ kết quả quét. Chưa test
    máy DAH-1017 thật."""
    code = str(code or "").strip()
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
