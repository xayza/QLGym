from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import services
from .db import init_db

STATIC_DIR = Path(__file__).resolve().parent / "static"
TOKENS: dict[str, dict] = {}


def json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class QLGymHandler(BaseHTTPRequestHandler):
    server_version = "QLGym/0.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_json(self, payload: object, status: int = 200) -> None:
        body = json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8") or "{}")

    def current_user(self) -> dict | None:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        return TOKENS.get(header.removeprefix("Bearer ").strip())

    def require_user(self) -> dict:
        user = self.current_user()
        if user is None:
            raise PermissionError("Chưa đăng nhập")
        return user

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            if path.startswith("/api/"):
                self.handle_api_get(path, query)
            else:
                self.serve_static(path)
        except PermissionError as exc:
            self.send_json({"error": str(exc)}, 401)
        except services.GymError as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception as exc:  # pragma: no cover - server guard
            self.send_json({"error": f"Lỗi hệ thống: {exc}"}, 500)

    def do_POST(self) -> None:
        self.handle_write("POST")

    def do_PUT(self) -> None:
        self.handle_write("PUT")

    def do_DELETE(self) -> None:
        self.handle_write("DELETE")

    def handle_write(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            payload = self.read_json() if method in {"POST", "PUT"} else {}
            if path == "/api/login" and method == "POST":
                with init_db() as conn:
                    user = services.authenticate(conn, str(payload.get("username", "")), str(payload.get("password", "")))
                token = secrets.token_urlsafe(32)
                TOKENS[token] = user
                self.send_json({"token": token, "user": user})
                return
            device_token = os.environ.get("QLGYM_FACE_TOKEN", "")
            if path == "/api/face-events" and method == "POST" and device_token and self.headers.get("X-Device-Token") == device_token:
                user = {"id": None, "role": "device"}
            else:
                user = self.require_user()
            with init_db() as conn:
                result = self.route_write(conn, method, path, payload, user)
            self.send_json(result)
        except PermissionError as exc:
            self.send_json({"error": str(exc)}, 401)
        except services.GymError as exc:
            self.send_json({"error": str(exc)}, 400)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"error": f"Dữ liệu không hợp lệ: {exc}"}, 400)
        except Exception as exc:  # pragma: no cover - server guard
            self.send_json({"error": f"Lỗi hệ thống: {exc}"}, 500)

    def handle_api_get(self, path: str, query: dict) -> None:
        self.require_user()
        with init_db() as conn:
            if path == "/api/dashboard":
                result = services.dashboard(conn)
            elif path == "/api/members":
                result = services.list_members(conn, query.get("q", ""))
            elif path == "/api/plans":
                result = services.list_plans(conn)
            elif path == "/api/promotions":
                result = services.list_promotions(conn)
            elif path == "/api/subscriptions":
                member_id = int(query["member_id"]) if query.get("member_id") else None
                result = services.list_subscriptions(conn, member_id)
            elif path == "/api/invoices":
                member_id = int(query["member_id"]) if query.get("member_id") else None
                result = services.list_invoices(conn, member_id)
            elif path == "/api/payments":
                result = services.list_payments(conn)
            elif path == "/api/checkins":
                result = services.list_checkins(conn, query.get("q", ""), query.get("date", ""))
            elif path == "/api/face-events":
                result = services.list_face_events(conn)
            else:
                self.send_json({"error": "Không tìm thấy API"}, 404)
                return
        self.send_json(result)

    def route_write(self, conn, method: str, path: str, payload: dict, user: dict) -> object:
        member_match = re.fullmatch(r"/api/members/(\d+)", path)
        plan_match = re.fullmatch(r"/api/plans/(\d+)", path)
        promotion_match = re.fullmatch(r"/api/promotions/(\d+)", path)
        renew_match = re.fullmatch(r"/api/subscriptions/(\d+)/renew", path)
        change_match = re.fullmatch(r"/api/subscriptions/(\d+)/change", path)
        checkout_match = re.fullmatch(r"/api/checkins/(\d+)/checkout", path)

        if path == "/api/members" and method == "POST":
            return services.create_member(conn, payload)
        if member_match and method == "PUT":
            return services.update_member(conn, int(member_match.group(1)), payload)
        if member_match and method == "DELETE":
            return services.delete_member(conn, int(member_match.group(1)))
        if path == "/api/plans" and method == "POST":
            return services.create_plan(conn, payload)
        if plan_match and method == "PUT":
            return services.update_plan(conn, int(plan_match.group(1)), payload)
        if plan_match and method == "DELETE":
            return services.delete_plan(conn, int(plan_match.group(1)))
        if path == "/api/promotions" and method == "POST":
            return services.create_promotion(conn, payload)
        if promotion_match and method == "PUT":
            return services.update_promotion(conn, int(promotion_match.group(1)), payload)
        if promotion_match and method == "DELETE":
            return services.delete_promotion(conn, int(promotion_match.group(1)))
        if path == "/api/subscriptions" and method == "POST":
            return services.create_subscription(conn, payload)
        if renew_match and method == "POST":
            return services.renew_subscription(conn, int(renew_match.group(1)), payload)
        if change_match and method == "POST":
            return services.change_subscription(conn, int(change_match.group(1)), payload)
        if path == "/api/payments" and method == "POST":
            return services.record_payment(conn, payload, int(user["id"]))
        if path == "/api/checkins" and method == "POST":
            return services.check_in(conn, payload)
        if checkout_match and method == "POST":
            return services.check_out(conn, int(checkout_match.group(1)))
        if path == "/api/face-events" and method == "POST":
            return services.face_scan(conn, payload)
        raise services.GymError("Không tìm thấy API")

    def serve_static(self, path: str) -> None:
        if path in {"/", ""}:
            file_path = STATIC_DIR / "index.html"
        else:
            file_path = (STATIC_DIR / path.lstrip("/")).resolve()
            if STATIC_DIR.resolve() not in file_path.parents and file_path != STATIC_DIR.resolve():
                self.send_json({"error": "Không tìm thấy file"}, 404)
                return
        if not file_path.is_file():
            self.send_json({"error": "Không tìm thấy file"}, 404)
            return
        body = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if file_path.suffix in {".html", ".css", ".js"}:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    init_db().close()
    server = ThreadingHTTPServer((host, port), QLGymHandler)
    print(f"QLGym đang chạy tại http://{host}:{port}")
    server.serve_forever()
