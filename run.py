from __future__ import annotations

import argparse
import webbrowser

from app.server import run


def main() -> None:
    parser = argparse.ArgumentParser(description="Chạy QLGym local")
    parser.add_argument("--host", default="0.0.0.0", help="0.0.0.0 để máy quét mặt trong LAN gọi được app")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt")
    args = parser.parse_args()
    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{args.port}")
    run(args.host, args.port)


if __name__ == "__main__":
    main()
