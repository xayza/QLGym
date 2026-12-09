from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import socket
import sqlite3
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import services
from .db import DEFAULT_DB_PATH, auto_backup_db, database_health, db_session, init_db, optimize_database

STATIC_DIR = Path(__file__).resolve().parent / "static"
# token -> {"user": ..., "created_at": epoch}. Token hết hạn sau 24h:
# token cũ rò rỉ không dùng được mãi.
TOKEN_TTL_SECONDS = 24 * 3600
TOKENS: dict[str, dict] = {}
# Đang đóng cửa: từ lúc bấm Đóng cửa tới lúc server tắt hẳn (1 giây chờ)
# không nhận ghi mới nữa, nếu không lượt quét lọt vào cửa sổ đó tạo lượt
# mở còn sót sau khi đã check-out hết.
_CLOSING = threading.Event()


def get_token_user(token: str) -> dict | None:
    """Trả về user của token còn hạn; token hết hạn thì xóa và trả None.

    Vai trò/trạng thái tra cứu mới từ DB mỗi lần dùng: đổi quyền, khóa tài
    khoản hay đổi mật khẩu thì phiên cũ bị đá ra ngay, không chờ hết 24 giờ.
    """
    entry = TOKENS.get(token)
    if entry is None or not isinstance(entry, dict) or "user_id" not in entry:
        TOKENS.pop(token, None)
        return None
    if time.time() - float(entry.get("created_at") or 0) > TOKEN_TTL_SECONDS:
        TOKENS.pop(token, None)
        return None
    try:
        with db_session() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (entry["user_id"],)).fetchone()
    except Exception:
        return None
    if row is None or not row["is_active"]:
        TOKENS.pop(token, None)
        return None
    current_version = int(row["session_version"] or 0) if "session_version" in row.keys() else 0
    if current_version != int(entry.get("session_version") or 0):
        TOKENS.pop(token, None)
        return None
    user = dict(row)
    user.pop("password_hash", None)
    return user


def json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                ip = sock.getsockname()[0]
                if ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
    return ips or ["127.0.0.1"]


class QLGymHandler(BaseHTTPRequestHandler):
    server_version = "QLGym/0.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_json(self, payload: object, status: int = 200, headers: dict | None = None) -> None:
        body = json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        # Phiên cũ chỉ có token trong localStorage: gắn cookie kèm theo để
        # <img src="/faces/..."> (không gửi được Authorization) vẫn xem được
        # ảnh mặt sau khi /faces bắt đăng nhập. Token sai thì get_token_user
        # ở đường /faces tự loại, cookie này không tự cấp quyền gì thêm.
        auth = self.headers.get("Authorization", "")
        if not (headers or {}).get("Set-Cookie") and auth.startswith("Bearer "):
            token = auth.removeprefix("Bearer ").strip()
            cookie_token = ""
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == "qlgym_token":
                    cookie_token = value.strip()
            # Cookie cũ hỏng/khác phiên (máy dùng chung, phiên trước đã đăng
            # xuất) không được chặn gắn cookie của phiên hiện tại; ngược lại
            # Bearer hỏng cũng không được ghi đè cookie đang tốt.
            if token and token != cookie_token and get_token_user(token) is not None:
                self.send_header(
                    "Set-Cookie",
                    f"qlgym_token={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL_SECONDS}",
                )
        self.end_headers()
        self.wfile.write(body)

    def send_csv(self, filename: str, rows: list[dict]) -> None:
        import csv
        import io

        output = io.StringIO()
        if rows:
            writer = csv.DictWriter(output, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            # Ô bắt đầu bằng =,+,-,@ mở bằng Excel sẽ chạy như công thức
            # (tên hội viên/ghi chú do người nhập): chèn dấu ' phía trước
            # để Excel hiểu là chữ. Số âm thật là kiểu số, không bị đụng.
            def _safe(value: object) -> object:
                if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
                    return "'" + value
                return value

            writer.writerows({k: _safe(v) for k, v in row.items()} for row in rows)
        body = ("\ufeff" + output.getvalue()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, allow_list: bool = False) -> dict | list:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            raise services.GymError("Dữ liệu gửi lên không hợp lệ")
        if length <= 0:
            return {}
        if length > 5_000_000:
            raise services.GymError("Dữ liệu gửi lên quá lớn")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            raise services.GymError("Dữ liệu gửi lên không hợp lệ")
        if isinstance(data, dict):
            return data
        # Webhook SePay có thể gửi 1 danh sách giao dịch: chỉ cho list qua
        # ở đường đó, các đường khác vẫn chỉ nhận object để khỏi vỡ 500.
        if allow_list and isinstance(data, list):
            return data
        return {}

    def current_user(self) -> dict | None:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        return get_token_user(header.removeprefix("Bearer ").strip())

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
        except (ValueError, TypeError):
            # Dữ liệu sai kiểu (số thành chữ, null thay số...) báo 400 rõ ràng, không 500.
            self.send_json({"error": "Dữ liệu nhập không hợp lệ, kiểm tra lại số và ngày tháng"}, 400)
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
            payload = self.read_json(allow_list=(path == "/api/webhooks/sepay")) if method in {"POST", "PUT"} else {}
            if path == "/api/webhooks/sepay" and method == "POST":
                with db_session() as conn:
                    result = services.apply_sepay_webhook(conn, payload, self.headers.get("X-Webhook-Token"))
                self.send_json(result)
                return
            if path == "/api/logout" and method == "POST":
                TOKENS.pop(self.headers.get("Authorization", "").removeprefix("Bearer ").strip(), None)
                self.send_json(
                    {"ok": True},
                    headers={"Set-Cookie": "qlgym_token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
                )
                return
            if path == "/api/login" and method == "POST":
                with db_session() as conn:
                    user = services.authenticate(conn, str(payload.get("username", "")), str(payload.get("password", "")))
                token = secrets.token_urlsafe(32)
                TOKENS[token] = {
                    "user_id": user["id"],
                    "session_version": int(user.get("session_version") or 0),
                    "created_at": time.time(),
                }
                self.send_json(
                    {"token": token, "user": user},
                    headers={
                        "Set-Cookie": f"qlgym_token={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL_SECONDS}"
                    },
                )
                return
            device_token = os.environ.get("QLGYM_FACE_TOKEN", "")
            client_ip = self.client_address[0] if self.client_address else ""
            try:
                client_is_local = ipaddress.ip_address(client_ip).is_private or ipaddress.ip_address(client_ip).is_loopback
            except ValueError:
                client_is_local = False
            if path == "/api/face-events" and method == "POST" and (
                (device_token and self.headers.get("X-Device-Token") == device_token)
                or (not device_token and client_is_local)
            ):
                user = {"id": None, "role": "device"}
            else:
                user = self.require_user()
            if _CLOSING.is_set() and path != "/api/shutdown":
                raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
            # Điểm danh/đóng cửa xét cờ đóng cửa ngay trong khóa ghi: lượt
            # check-in đã qua cửa kiểm tra cờ mà phải chờ khóa thì đóng cửa
            # chạy trước, lượt đó phải bị chặn chứ không tạo lượt mở sót.
            if path in {"/api/checkins", "/api/face-events", "/api/shutdown"} or (
                path.startswith("/api/checkins/") and path.endswith("/checkout")
            ):
                with services.write_lock():
                    if _CLOSING.is_set() and path != "/api/shutdown":
                        raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
                    with db_session() as conn:
                        result = self.route_write(conn, method, path, payload, user)
            else:
                with db_session() as conn:
                    result = self.route_write(conn, method, path, payload, user)
            self.send_json(result)
        except PermissionError as exc:
            self.send_json({"error": str(exc)}, 401)
        except services.GymError as exc:
            self.send_json({"error": str(exc)}, 400)
        except (ValueError, TypeError):
            # Dữ liệu sai kiểu (số thành chữ, null thay số...) báo 400 rõ ràng, không 500.
            self.send_json({"error": "Dữ liệu nhập không hợp lệ, kiểm tra lại số và ngày tháng"}, 400)
        except Exception as exc:  # pragma: no cover - server guard
            self.send_json({"error": f"Lỗi hệ thống: {exc}"}, 500)

    def _shutdown_soon(self) -> None:
        time.sleep(1)
        # Đóng nốt lượt nào lọt vào trước khi cờ đóng cửa bật, rồi mới tắt.
        try:
            with db_session() as conn:
                services.close_all_open_checkins(conn)
        except Exception:
            pass
        self.server.shutdown()

    def handle_api_get(self, path: str, query: dict) -> None:
        user = self.require_user()
        finance_paths = {"/api/invoices", "/api/payments", "/api/reports", "/api/expenses", "/api/reports/export", "/api/sales", "/api/products", "/api/backup", "/api/vietqr", "/api/vietqr/status"}
        if user.get("role") == "trainer" and path in finance_paths:
            raise PermissionError("PT không có quyền xem tài chính")
        if path in {"/api/users", "/api/audit-logs", "/api/expenses"} and user.get("role") != "admin":
            raise PermissionError("Chỉ quản trị viên mới có quyền này")
        with db_session() as conn:
            if path == "/api/dashboard":
                result = services.strip_dashboard_financials(services.dashboard(conn), user.get("role", ""))
            elif path == "/api/members":
                result = services.list_members(conn, query.get("q", ""))
                result = services.strip_member_list_financials(result, user.get("role", ""))
            elif re.fullmatch(r"/api/members/\d+/detail", path):
                result = services.member_detail(conn, int(path.split("/")[3]))
                result = services.strip_member_detail_financials(result, user.get("role", ""))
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
                result = services.list_face_events(conn, since_id=query.get("since_id", 0))
            elif path == "/api/data/health":
                if user.get("role") != "admin":
                    raise PermissionError("Chỉ quản trị viên mới xem chẩn đoán dữ liệu")
                result = database_health(conn)
            elif path == "/api/reports":
                result = services.report_summary(conn, query.get("from", ""), query.get("to", ""))
            elif path == "/api/expenses":
                result = services.list_expenses(conn)
            elif path == "/api/trainers":
                result = services.strip_trainer_financials(services.list_trainers(conn), user.get("role", ""))
            elif path == "/api/pt-sessions":
                result = services.strip_pt_session_financials(services.list_pt_sessions(conn), user.get("role", ""))
            elif path == "/api/classes":
                result = services.list_class_sessions(conn)
            elif re.fullmatch(r"/api/classes/\d+", path):
                result = services.get_class_session(conn, int(path.split("/")[3]))
            elif path == "/api/products":
                result = services.list_products(conn)
            elif path == "/api/sales":
                result = services.list_sales(conn)
            elif path == "/api/backup":
                if user.get("role") != "admin":
                    raise PermissionError("Chỉ quản trị viên mới tải bản sao lưu")
                import sqlite3
                import tempfile
                from datetime import datetime as _dt

                with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                    tmp_path = tmp.name
                try:
                    target = sqlite3.connect(tmp_path)
                    try:
                        conn.backup(target)
                    finally:
                        target.close()
                    body = Path(tmp_path).read_bytes()
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="qlgym-backup-{_dt.now().strftime("%Y%m%d-%H%M%S")}.db"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif path == "/api/users":
                result = services.list_users(conn)
            elif path == "/api/audit-logs":
                result = services.list_audit_logs(conn)
            elif path == "/api/reports/export":
                kind = query.get("kind", "members")
                if kind == "members":
                    rows = [{k: m.get(k, "") for k in ("code", "full_name", "phone", "email", "status", "debt_vnd")} for m in services.list_members(conn)]
                elif kind == "payments":
                    rows = services.list_payments(conn)
                elif kind == "checkins":
                    rows = services.list_checkins(conn)
                elif kind == "subscriptions":
                    rows = services.list_subscriptions(conn)
                else:
                    raise services.GymError("Loại xuất dữ liệu không hợp lệ")
                from datetime import datetime as _dt

                self.send_csv(f"qlgym-{kind}-{_dt.now().strftime('%Y%m%d')}.csv", rows)
                return
            elif path == "/api/settings/dahahi":
                result = services.get_dahahi_settings(conn, for_role=user.get("role", ""))
            elif path == "/api/notifications":
                result = services.get_notifications(conn, user.get("role", ""))
            elif path == "/api/settings/vietqr":
                result = services.get_vietqr_settings(conn, for_role=user.get("role", ""))
            elif path == "/api/vietqr/status":
                result = services.check_sepay_payment(conn, int(query.get("invoice_id", 0)))
            elif path == "/api/vietqr":
                invoice = services.get_invoice(conn, int(query.get("invoice_id", 0)))
                amount = int(query.get("amount", 0) or services.invoice_debt(invoice))
                result = {"url": services.vietqr_url(conn, invoice, amount), "code": invoice["code"]}
            elif path == "/api/device-info":
                port = self.server.server_address[1]
                result = {
                    "webhook_urls": [f"http://{ip}:{port}/api/face-events" for ip in local_ips()],
                    "token_required": bool(os.environ.get("QLGYM_FACE_TOKEN", "")),
                }
            else:
                self.send_json({"error": "Không tìm thấy API"}, 404)
                return
        self.send_json(result)

    def route_write(self, conn, method: str, path: str, payload: dict, user: dict) -> object:
        member_match = re.fullmatch(r"/api/members/(\d+)", path)
        member_face_match = re.fullmatch(r"/api/members/(\d+)/face-code", path)
        plan_match = re.fullmatch(r"/api/plans/(\d+)", path)
        promotion_match = re.fullmatch(r"/api/promotions/(\d+)", path)
        renew_match = re.fullmatch(r"/api/subscriptions/(\d+)/renew", path)
        change_match = re.fullmatch(r"/api/subscriptions/(\d+)/change", path)
        freeze_match = re.fullmatch(r"/api/subscriptions/(\d+)/freeze", path)
        resume_match = re.fullmatch(r"/api/subscriptions/(\d+)/resume", path)
        cancel_match = re.fullmatch(r"/api/subscriptions/(\d+)/cancel", path)
        transfer_match = re.fullmatch(r"/api/subscriptions/(\d+)/transfer", path)
        checkout_match = re.fullmatch(r"/api/checkins/(\d+)/checkout", path)
        expense_match = re.fullmatch(r"/api/expenses/(\d+)", path)
        face_event_match = re.fullmatch(r"/api/face-events/(\d+)", path)
        restore_member_match = re.fullmatch(r"/api/members/(\d+)/restore", path)
        payment_match = re.fullmatch(r"/api/payments/(\d+)", path)
        sale_match = re.fullmatch(r"/api/sales/(\d+)", path)
        trainer_match = re.fullmatch(r"/api/trainers/(\d+)", path)
        pt_session_match = re.fullmatch(r"/api/pt-sessions/(\d+)", path)
        user_match = re.fullmatch(r"/api/users/(\d+)", path)
        member_trial_match = re.fullmatch(r"/api/members/(\d+)/trial", path)
        member_measurement_match = re.fullmatch(r"/api/members/(\d+)/measurements", path)
        class_book_match = re.fullmatch(r"/api/classes/(\d+)/book", path)
        class_booking_match = re.fullmatch(r"/api/class-bookings/(\d+)/cancel", path)
        product_match = re.fullmatch(r"/api/products/(\d+)", path)

        # PT chỉ được ghi điểm danh. Lịch PT/lớp học chỉ đọc với PT: tài khoản PT
        # không gắn với hồ sơ PT nào (form Thêm PT không có ô chọn tài khoản),
        # nên không biết "lịch của ai" để chặn PT tạo lịch cho PT khác với giá
        # tùy ý rồi tự chấm hoàn thành để ghi hoa hồng. Admin/nhân viên vẫn tạo
        # và chấm lịch PT bình thường.
        if user.get("role") == "trainer" and not path.startswith("/api/checkins"):
            raise PermissionError("PT chỉ thao tác được điểm danh")
        if (path.startswith("/api/users") or path.startswith("/api/expenses")) and user.get("role") != "admin":
            raise PermissionError("Chỉ quản trị viên mới có quyền này")
        if path.startswith("/api/settings/") and method == "PUT" and user.get("role") != "admin":
            # Ghi lại cả lần thử đổi bị chặn: đổi tài khoản nhận tiền là thao
            # tác nhạy cảm, admin cần biết ai đã thử. Commit ngay vì khối
            # `with init_db()` sẽ rollback khi PermissionError thoát ra.
            services.audit(conn, int(user["id"]) if user.get("id") is not None else None,
                           "settings_change_denied",
                           f"Tài khoản {user.get('username')} thử đổi cài đặt {path}")
            conn.commit()
            raise PermissionError("Chỉ quản trị viên mới được đổi cài đặt (tài khoản nhận tiền, kết nối máy quét)")

        if path == "/api/members" and method == "POST":
            return services.create_member(conn, payload, int(user["id"]) if user.get("id") is not None else None)
        if member_match and method == "PUT":
            return services.update_member(conn, int(member_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if member_match and method == "DELETE":
            return services.delete_member(conn, int(member_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if member_face_match and method == "POST":
            return services.set_member_face_code(conn, int(member_face_match.group(1)), payload)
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
            return services.create_subscription(conn, payload, created_by=int(user["id"]) if user.get("id") is not None else None)
        if renew_match and method == "POST":
            return services.renew_subscription(conn, int(renew_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if change_match and method == "POST":
            return services.change_subscription(conn, int(change_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if freeze_match and method == "POST":
            return services.freeze_subscription(conn, int(freeze_match.group(1)), payload, int(user["id"]))
        if resume_match and method == "POST":
            return services.resume_subscription(conn, int(resume_match.group(1)), int(user["id"]))
        if cancel_match and method == "POST":
            return services.cancel_subscription(conn, int(cancel_match.group(1)), payload, int(user["id"]))
        if transfer_match and method == "POST":
            return services.transfer_subscription(conn, int(transfer_match.group(1)), payload, int(user["id"]))
        if path == "/api/expenses" and method == "POST":
            return services.create_expense(conn, payload, int(user["id"]))
        if expense_match and method == "DELETE":
            return services.delete_expense(conn, int(expense_match.group(1)), int(user["id"]))
        if face_event_match and method == "DELETE":
            return services.delete_face_event(conn, int(face_event_match.group(1)))
        if restore_member_match and method == "POST":
            return services.restore_member(conn, int(restore_member_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if payment_match and method == "DELETE":
            # Xóa phiếu thu/hủy đơn bán là xóa dấu tiền đã thu (giao diện
            # không có nút này, xóa chi phí cũng chỉ admin): nhân viên thu
            # tiền mặt rồi xóa phiếu thì quỹ hụt mà không ai biết.
            if user.get("role") != "admin":
                raise PermissionError("Chỉ quản trị viên mới xóa được phiếu thu")
            return services.delete_payment(conn, int(payment_match.group(1)), int(user["id"]))
        if sale_match and method == "DELETE":
            if user.get("role") != "admin":
                raise PermissionError("Chỉ quản trị viên mới hủy được đơn bán hàng")
            return services.cancel_sale(conn, int(sale_match.group(1)), int(user["id"]))
        if path == "/api/trainers" and method == "POST":
            return services.create_trainer(conn, payload, int(user["id"]))
        if trainer_match and method == "DELETE":
            return services.delete_trainer(conn, int(trainer_match.group(1)), int(user["id"]))
        if path == "/api/pt-sessions" and method == "POST":
            return services.create_pt_session(conn, payload, int(user["id"]))
        if pt_session_match and method == "PUT":
            return services.update_pt_session_status(conn, int(pt_session_match.group(1)), payload, int(user["id"]))
        if path == "/api/users" and method == "POST":
            return services.create_user(conn, payload, int(user["id"]))
        if user_match and method == "PUT":
            return services.update_user(conn, int(user_match.group(1)), payload, int(user["id"]))
        if member_trial_match and method == "POST":
            return services.start_trial(conn, int(member_trial_match.group(1)), int(payload.get("days") or 1))
        if member_measurement_match and method == "POST":
            return services.add_measurement(conn, int(member_measurement_match.group(1)), payload)
        if path == "/api/classes" and method == "POST":
            return services.create_class_session(conn, payload)
        if class_book_match and method == "POST":
            return services.book_class(conn, int(class_book_match.group(1)), int(payload.get("member_id") or 0))
        if class_booking_match and method == "POST":
            return services.cancel_class_booking(conn, int(class_booking_match.group(1)))
        if path == "/api/products" and method == "POST":
            return services.create_product(conn, payload)
        if product_match and method == "PUT":
            return services.update_product(conn, int(product_match.group(1)), payload)
        if product_match and method == "DELETE":
            return services.delete_product(conn, int(product_match.group(1)))
        if path == "/api/sales" and method == "POST":
            return services.create_sale(conn, payload, int(user["id"]))
        if path == "/api/payments" and method == "POST":
            return services.record_payment(conn, payload, int(user["id"]))
        if path == "/api/checkins" and method == "POST":
            return services.check_in(conn, payload, int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/data/optimize" and method == "POST":
            if user.get("role") != "admin":
                raise PermissionError("Chỉ quản trị viên mới có quyền tối ưu dữ liệu")
            # Khóa ghi: dọn file ảnh mồ côi không được chạy xen giữa lúc
            # lượt quét vừa ghi file ảnh mà chưa kịp ghi tham chiếu vào DB.
            with services.write_lock():
                res = optimize_database(conn)
                services.audit(conn, int(user["id"]), "optimize_database", f"Dọn nhẹ dữ liệu & tạo bản sao lưu {res.get('backup_file', '')}")
                conn.commit()
            return res
        if path == "/api/shutdown" and method == "POST":
            if user.get("role") == "trainer":
                raise PermissionError("PT không được đóng cửa")
            _CLOSING.set()
            result = services.close_all_open_checkins(conn)
            try:
                auto_backup_db(force=True)
            except Exception:
                pass
            threading.Thread(target=self._shutdown_soon, daemon=True).start()
            return result
        if checkout_match and method == "POST":
            return services.check_out(conn, int(checkout_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/face-events" and method == "POST":
            return services.face_scan(conn, payload)
        if path == "/api/settings/dahahi" and method == "PUT":
            return services.update_dahahi_settings(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/settings/vietqr" and method == "PUT":
            return services.update_vietqr_settings(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/dahahi/sync" and method == "POST":
            return services.sync_dahahi(conn)
        if path == "/api/dahahi/import" and method == "POST":
            records = payload.get("records", [])
            if not isinstance(records, list):
                raise services.GymError("Dữ liệu DAHAHI phải là danh sách")
            settings = services.get_dahahi_settings(conn)
            return services.import_dahahi_records(conn, records, settings["device_code"])
        raise services.GymError("Không tìm thấy API")

    def serve_static(self, path: str) -> None:
        if path.startswith("/faces/"):
            # Ảnh mặt là dữ liệu cá nhân: phải đăng nhập mới xem được (Bearer
            # hoặc cookie qlgym_token gắn lúc đăng nhập cho thẻ <img>).
            cookie_token = ""
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == "qlgym_token":
                    cookie_token = value.strip()
            if self.current_user() is None and get_token_user(cookie_token) is None:
                self.send_json({"error": "Chưa đăng nhập"}, 401)
                return
            db_root = Path(os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve().parent
            faces_dir = (db_root / "faces").resolve()
            file_path = (faces_dir / path.removeprefix("/faces/").lstrip("/")).resolve()
            if faces_dir not in file_path.parents or not file_path.is_file():
                self.send_json({"error": "Không tìm thấy ảnh"}, 404)
                return
            body = file_path.read_bytes()
            content_type = mimetypes.guess_type(file_path.name)[0] or "image/jpeg"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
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
        if file_path.suffix in {".html", ".css", ".js"}:
            self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def dahahi_poll_loop() -> None:
    while True:
        try:
            with db_session() as conn:
                settings = services.get_dahahi_settings(conn)
                if settings["enabled"] and (settings["domain"] or settings["api_url"]):
                    last_sync = settings["last_sync_at"]
                    due = True
                    if last_sync:
                        try:
                            due = datetime.strptime(last_sync[:19], "%Y-%m-%d %H:%M:%S") + timedelta(minutes=int(settings["poll_minutes"])) <= datetime.now()
                        except ValueError:
                            due = True
                    if due:
                        services.sync_dahahi(conn)
        except Exception:
            pass
        time.sleep(30)


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    _CLOSING.clear()
    try:
        init_db().close()
    except sqlite3.OperationalError as exc:
        # OperationalError là con của DatabaseError nên phải bắt trước.
        if "locked" in str(exc):
            print("Cơ sở dữ liệu đang bị khóa: có thể QLGym đang chạy ở một cửa sổ khác.", file=sys.stderr)
            print("Tắt cửa sổ QLGym kia rồi mở lại app.", file=sys.stderr)
        else:
            print(f"Không mở được dữ liệu QLGym: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except sqlite3.DatabaseError:
        print("Không mở được dữ liệu QLGym: file dữ liệu bị hỏng (không phải file SQLite).", file=sys.stderr)
        print("Khôi phục từ file sao lưu qlgym-backup-*.db: chép đè lên data/qlgym.db rồi mở lại app.", file=sys.stderr)
        raise SystemExit(1) from None
    except OSError as exc:
        print(f"Không mở được thư mục dữ liệu QLGym: {exc}", file=sys.stderr)
        print("Kiểm tra quyền ghi thư mục data/ (hoặc đường dẫn QLGYM_DB) rồi mở lại app.", file=sys.stderr)
        raise SystemExit(1) from None
    try:
        if auto_backup_db() is None:
            print("Cảnh báo: không tạo được bản sao lưu tự động hôm nay (đĩa đầy/thiếu quyền thư mục backups). App vẫn chạy bình thường.", file=sys.stderr)
    except Exception as exc:  # sao lưu là việc phụ, không chặn khởi động
        print(f"Cảnh báo: sao lưu tự động lỗi ({exc}). App vẫn chạy bình thường.", file=sys.stderr)
    try:
        server = ThreadingHTTPServer((host, port), QLGymHandler)
    except OSError as exc:
        print(f"Không mở được cổng {port}: đã có ứng dụng khác dùng rồi? ({exc})", file=sys.stderr)
        print("Tắt ứng dụng kia rồi mở lại QLGym, hoặc chạy với cổng khác: python run.py --port 8766", file=sys.stderr)
        raise SystemExit(1) from exc
    threading.Thread(target=dahahi_poll_loop, daemon=True).start()
    print(f"QLGym đang chạy tại http://127.0.0.1:{port}")
    print(f"Máy quét mặt trong LAN gọi webhook tới http://<IP-may-tinh>:{port}/api/face-events")
    server.serve_forever()
