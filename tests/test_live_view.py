"""Hình trực tiếp từ máy quét DAH-1017 qua LAN (2026-12-14).

Giả lập máy quét bằng HTTP server thật trên 127.0.0.1: snapshot
JPEG, MJPEG nhiều khung, máy không cấp hình (404 hết), RTSP
DESCRIBE giả lập, proxy khung hình + chặn chưa đăng nhập/PT.
Không thử mật khẩu nào trong mọi đường dò.
"""
import base64
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import lan_device  # noqa: E402
from app.db import hash_password, init_db  # noqa: E402

# JPEG 1x1 hợp lệ cho khung giả lập.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8U"
    "HRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgN"
    "DRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjL/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQF"
    "BgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEI"
    "I0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNk"
    "ZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLD"
    "xMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEB"
    "AQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJB"
    "UQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZH"
    "SElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaan"
    "qKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oA"
    "DAMBAAIRAxEAPwDkKKKK8U/TD//Z")
JPEG2 = JPEG[:-2] + b"\x00\x00" + JPEG[-2:]  # khung thứ hai khác byte


class _FakeDevice:
    """Máy quét giả lập: routes path -> (status, ctype, body) hoặc
    callable(handler) tự ghi phản hồi (MJPEG/chunked)."""

    def __init__(self, routes):
        self.routes = routes
        self.hits = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                outer.hits.append(self.path)
                route = outer.routes.get(self.path)
                try:
                    if route is None:
                        body = b"not found"
                        self.send_response(404)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif callable(route):
                        route(self)
                    else:
                        status, ctype, body = route
                        self.send_response(status)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05),
            daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def patch_ports(self):
        return mock.patch.multiple(
            lan_device,
            LIVE_HTTP_PORTS=((self.port, "http"),),
            LIVE_PROBE_PORTS=(self.port,),
            LIVE_IMAGE_PORTS=())


def _mjpeg_route(handler):
    handler.send_response(200)
    handler.send_header(
        "Content-Type", "multipart/x-mixed-replace; boundary=frame")
    handler.end_headers()
    for frame in (JPEG, JPEG2, JPEG):
        handler.wfile.write(
            b"--frame\r\nContent-Type: image/jpeg\r\n"
            b"Content-Length: " + str(len(frame)).encode()
            + b"\r\n\r\n" + frame + b"\r\n")
        handler.wfile.flush()


def _chunked_snapshot_route(handler):
    handler.send_response(200)
    handler.send_header("Content-Type", "image/jpeg")
    handler.send_header("Transfer-Encoding", "chunked")
    handler.end_headers()
    half = len(JPEG) // 2
    for part in (JPEG[:half], JPEG[half:]):
        handler.wfile.write(
            f"{len(part):x}\r\n".encode() + part + b"\r\n")
    handler.wfile.write(b"0\r\n\r\n")


class LiveProbeFakeDeviceTest(unittest.TestCase):
    def test_snapshot_detected_and_frame_fetched(self):
        device = _FakeDevice({
            "/cgi-bin/snapshot.cgi?channel=1":
                (200, "image/jpeg", JPEG)})
        try:
            with device.patch_ports():
                result = lan_device.probe_live_image(
                    "127.0.0.1", open_ports=[device.port])
                fetched = lan_device._http_fetch_frame(
                    "127.0.0.1", "http", device.port,
                    "/cgi-bin/snapshot.cgi?channel=1")
        finally:
            device.close()
        self.assertTrue(result["supported"])
        self.assertEqual(result["kind"], "snapshot")
        self.assertEqual(result["source"]["path"],
                         "/cgi-bin/snapshot.cgi?channel=1")
        self.assertEqual(fetched["frame"], JPEG)
        tried = {e["path"]: e["status"] for e in result["http_tried"]}
        self.assertEqual(
            tried["/cgi-bin/snapshot.cgi?channel=1"], 200)
        self.assertEqual(tried["/snapshot.jpg"], 404)

    def test_mjpeg_first_frame_extracted(self):
        device = _FakeDevice({"/mjpeg": _mjpeg_route})
        try:
            with device.patch_ports():
                result = lan_device.probe_live_image(
                    "127.0.0.1", open_ports=[device.port])
                fetched = lan_device._http_fetch_frame(
                    "127.0.0.1", "http", device.port, "/mjpeg")
        finally:
            device.close()
        self.assertTrue(result["supported"])
        self.assertEqual(result["kind"], "mjpeg")
        self.assertEqual(result["source"]["path"], "/mjpeg")
        self.assertEqual(fetched["frame"], JPEG)
        self.assertEqual(fetched["kind"], "mjpeg")

    def test_chunked_snapshot(self):
        device = _FakeDevice({"/snapshot.jpg": _chunked_snapshot_route})
        try:
            fetched = lan_device._http_fetch_frame(
                "127.0.0.1", "http", device.port, "/snapshot.jpg")
        finally:
            device.close()
        self.assertEqual(fetched["frame"], JPEG)
        self.assertEqual(fetched["kind"], "snapshot")

    def test_device_without_live_image_404_everywhere(self):
        device = _FakeDevice({})
        try:
            with device.patch_ports():
                result = lan_device.probe_live_image(
                    "127.0.0.1", open_ports=[device.port])
        finally:
            device.close()
        self.assertFalse(result["supported"])
        self.assertIsNone(result["source"])
        self.assertEqual(len(result["http_tried"]),
                         len(lan_device.SNAPSHOT_PATHS))
        self.assertTrue(all(e["status"] == 404
                            for e in result["http_tried"]))
        self.assertIn("4370 chỉ trả", result["note"])

    def test_auth_required_endpoint_not_brute_forced(self):
        device = _FakeDevice({
            "/cgi-bin/snapshot.cgi?channel=1":
                (401, "text/html", b"login")})
        try:
            with device.patch_ports():
                result = lan_device.probe_live_image(
                    "127.0.0.1", open_ports=[device.port])
        finally:
            device.close()
        self.assertFalse(result["supported"])
        entry = next(e for e in result["http_tried"]
                     if e["path"].startswith("/cgi-bin/snapshot"))
        self.assertEqual(entry["status"], 401)


    @unittest.skipUnless(shutil.which("openssl"),
                         "không có openssl để tạo chứng chỉ tự ký")
    def test_https_self_signed_snapshot(self):
        # Máy nội bộ HTTPS chứng chỉ tự ký: bỏ qua verify chỉ cho
        # IP private đã phát hiện, vẫn lấy được khung JPEG.
        with tempfile.TemporaryDirectory() as tmp:
            cert = str(Path(tmp) / "cert.pem")
            key = str(Path(tmp) / "key.pem")
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048",
                 "-keyout", key, "-out", cert, "-days", "1",
                 "-nodes", "-subj", "/CN=127.0.0.1"],
                check=True, capture_output=True)
            device = _FakeDevice(
                {"/snapshot.jpg": (200, "image/jpeg", JPEG)})
            try:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(cert, key)
                device.httpd.socket = context.wrap_socket(
                    device.httpd.socket, server_side=True)
                with mock.patch.multiple(
                        lan_device,
                        LIVE_HTTP_PORTS=((device.port, "https"),),
                        LIVE_PROBE_PORTS=(device.port,),
                        LIVE_IMAGE_PORTS=()):
                    result = lan_device.probe_live_image(
                        "127.0.0.1", open_ports=[device.port])
            finally:
                device.close()
        self.assertTrue(result["supported"])
        self.assertEqual(result["source"]["scheme"], "https")


class _FakeRtsp:
    def __init__(self):
        self.requests = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            text = data.decode("utf-8", errors="ignore")
            self.requests.append(text)
            first = text.splitlines()[0] if text else ""
            if first.startswith("OPTIONS"):
                conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n"
                             b"Public: OPTIONS, DESCRIBE\r\n\r\n")
            elif "cam/realmonitor?channel=1&subtype=1" in first:
                sdp = (b"v=0\r\nm=video 0 RTP/AVP 96\r\n"
                       b"a=rtpmap:96 H264/90000\r\n")
                conn.sendall(
                    b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n"
                    b"Content-Type: application/sdp\r\n"
                    b"Content-Length: " + str(len(sdp)).encode()
                    + b"\r\n\r\n" + sdp)
            else:
                conn.sendall(b"RTSP/1.0 404 Not Found\r\nCSeq: 1\r\n\r\n")
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


class RtspProbeTest(unittest.TestCase):
    def test_rtsp_describe_codec_recorded_not_viewable(self):
        rtsp = _FakeRtsp()
        try:
            with mock.patch.multiple(
                    lan_device, LIVE_HTTP_PORTS=(),
                    LIVE_PROBE_PORTS=(rtsp.port,),
                    LIVE_IMAGE_PORTS=(rtsp.port,)):
                result = lan_device.probe_live_image(
                    "127.0.0.1", open_ports=[rtsp.port])
        finally:
            rtsp.close()
        self.assertFalse(result["supported"])
        self.assertEqual(result["rtsp_ports_open"], [rtsp.port])
        describe = [e for e in result["rtsp"]
                    if e["method"] == "DESCRIBE"
                    and e["status"] == 200]
        self.assertEqual(len(describe), 1)
        self.assertEqual(describe[0]["codec"], "H264")
        self.assertIn("chưa khẳng định xem được", result["note"])
        self.assertIn("H264", result["note"])
        # Không gửi credential nào trong mọi request RTSP.
        self.assertTrue(all("Authorization" not in request
                            for request in rtsp.requests))


class LiveViewStatusAndDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(str(Path(self.tmp.name) / "test.db"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _set_device(self, port):
        lan_device._set_setting(self.conn, "lan_device_ip", "127.0.0.1")
        lan_device._set_setting(
            self.conn, "lan_device_ports", str(port))
        self.conn.commit()

    def test_status_cached_source_saved_and_frame(self):
        device = _FakeDevice({"/snapshot.jpg": (200, "image/jpeg", JPEG)})
        try:
            self._set_device(device.port)
            with device.patch_ports():
                status = lan_device.live_view_status(self.conn)
                hits_after_probe = len(device.hits)
                again = lan_device.live_view_status(self.conn)
                frame = lan_device.fetch_live_frame(self.conn)
                source = lan_device._live_source(self.conn)
        finally:
            device.close()
        self.assertTrue(status["supported"])
        self.assertEqual(status["kind"], "snapshot")
        self.assertNotIn("127.0.0.1", json.dumps(status))
        self.assertTrue(again["supported"])
        # Cache ngắn: lần hai không dò lại toàn bộ endpoint.
        self.assertEqual(len(device.hits), hits_after_probe + 1)
        self.assertEqual(frame, JPEG)
        self.assertEqual(source["path"], "/snapshot.jpg")

    def test_unsupported_status_and_diagnostics_detail(self):
        device = _FakeDevice({})
        try:
            self._set_device(device.port)
            with device.patch_ports():
                status = lan_device.live_view_status(self.conn)
                text = lan_device.diagnostics_text(self.conn)
        finally:
            device.close()
        self.assertFalse(status["supported"])
        self.assertIn("Máy chưa cấp hình trực tiếp", status["note"])
        self.assertIn("Hình trực tiếp từ máy: không có", text)
        self.assertIn("Nguồn hình đang dùng: (không)", text)
        self.assertIn(f"{device.port} mở", text)
        self.assertIn("/cgi-bin/snapshot.cgi?channel=1 -> 404", text)
        self.assertIn("/onvif/snapshot -> 404", text)
        self.assertIn("RTSP đã thử", text)

    def test_diagnostics_with_live_source(self):
        device = _FakeDevice({"/mjpeg": _mjpeg_route})
        try:
            self._set_device(device.port)
            with device.patch_ports():
                text = lan_device.diagnostics_text(self.conn)
                source = lan_device._live_source(self.conn)
        finally:
            device.close()
        self.assertIn("Hình trực tiếp từ máy: có — mjpeg", text)
        self.assertIn("/mjpeg -> 200", text)
        self.assertIn("[mjpeg]", text)
        self.assertIsNotNone(source)

    def test_no_device_status(self):
        status = lan_device.live_view_status(self.conn)
        self.assertFalse(status["supported"])
        self.assertIn("Chưa thấy máy quét", status["note"])
        self.assertIsNone(lan_device.fetch_live_frame(self.conn))


class LiveFrameRouteTest(unittest.TestCase):
    """Proxy qua server thật: đúng JPEG, chưa đăng nhập/PT bị chặn."""

    def setUp(self):
        from app import server as server_module
        from app import services
        self.server_module = server_module
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "live.db"
        self.conn = init_db(self.db_path)
        services.closing_event().clear()
        server_module.TOKENS.clear()
        self.device = _FakeDevice(
            {"/snapshot.jpg": (200, "image/jpeg", JPEG)})
        lan_device._set_setting(self.conn, "lan_device_ip", "127.0.0.1")
        lan_device._set_setting(
            self.conn, "lan_device_ports", str(self.device.port))
        self.conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role)"
            " VALUES('pt1', ?, 'PT Một', 'trainer')",
            (hash_password("pt123456"),))
        self.conn.commit()
        self.env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        self.env.start()
        self.ports_patch = self.device.patch_ports()
        self.ports_patch.start()
        self.httpd = server_module.ThreadingHTTPServer(
            ("127.0.0.1", 0), server_module.QLGymHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05),
            daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.ports_patch.stop()
        self.env.stop()
        self.device.close()
        self.conn.close()
        self.tmp.cleanup()

    def request(self, path, body=None, headers=None, method="GET"):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=15)
        try:
            conn.request(
                method, path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json",
                         **(headers or {})})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def login(self, username, password):
        status, _headers, raw = self.request(
            "/api/login", {"username": username, "password": password},
            method="POST")
        self.assertEqual(status, 200, raw)
        return json.loads(raw)["token"]

    def test_live_view_and_frame_proxy_and_auth(self):
        # Chưa đăng nhập: cả hai route bị chặn.
        status, _h, _raw = self.request("/api/lan-device/live-view")
        self.assertEqual(status, 401)
        status, _h, _raw = self.request("/api/lan-device/live-frame")
        self.assertEqual(status, 401)

        token = self.login("admin", "admin123")
        auth = {"Authorization": f"Bearer {token}"}
        status, _h, raw = self.request(
            "/api/lan-device/live-view", headers=auth)
        self.assertEqual(status, 200, raw)
        view = json.loads(raw)
        self.assertTrue(view["supported"])
        self.assertEqual(view["kind"], "snapshot")
        self.assertNotIn("127.0.0.1", raw.decode())

        status, headers, raw = self.request(
            "/api/lan-device/live-frame", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertEqual(raw, JPEG)

        # Thẻ <img> chỉ gửi cookie đăng nhập: vẫn xem được khung.
        status, _h, raw = self.request(
            "/api/lan-device/live-frame",
            headers={"Cookie": f"qlgym_token={token}"})
        self.assertEqual(status, 200)
        self.assertEqual(raw, JPEG)

        # PT bị chặn cả trạng thái lẫn khung hình.
        pt_token = self.login("pt1", "pt123456")
        pt_auth = {"Authorization": f"Bearer {pt_token}"}
        status, _h, _raw = self.request(
            "/api/lan-device/live-view", headers=pt_auth)
        self.assertEqual(status, 401)
        status, _h, _raw = self.request(
            "/api/lan-device/live-frame", headers=pt_auth)
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
