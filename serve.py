"""Run with Python 3.9+. A local fixture is optional. No Facebook login or image relay."""

import argparse
import hashlib
import json
import re
import secrets
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
HOST = "127.0.0.1"
APP = "http://127.0.0.1:8112"
FILES = "http://127.0.0.1:8113"
secret = secrets.token_hex(16)
photos = {}
manifest = []
extract_enabled = False
extract_lock = threading.Lock()
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", help="Local ZIP for replay")
    parser.add_argument(
        "--extract",
        action="store_true",
        help="Enable the local anonymous Facebook gallery experiment",
    )
    args = parser.parse_args()
    extract_enabled = args.extract
if __name__ == "__main__" and args.archive:
    with zipfile.ZipFile(args.archive) as archive:
        members = archive.infolist()
        if (
            not 1 <= len(members) <= 300
            or sum(m.file_size for m in members) > 250_000_000
        ):
            raise ValueError("Expected 1 to 300 images, up to 250 MB total")
        for info in members:
            match = re.fullmatch(r"[0-9]+_([0-9]{1,24})\.jpg", info.filename)
            if not match or info.file_size > 15_000_000:
                raise ValueError(
                    "Expected entries like 001_123456.jpg, up to 15 MB each"
                )
            pid = match.group(1)
            path = f"/{secret}/{pid}.jpg"
            if path in photos:
                raise ValueError("Repeated photo ID")
            data = archive.read(info)
            photos[path] = data
            manifest.append(
                {
                    "id": pid,
                    "url": FILES + path,
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, payload, status=200):
        self.reply(
            json.dumps(payload, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
            status=status,
        )

    def do_POST(self):
        if (
            not extract_enabled
            or self.path != "/api/extract"
            or self.server.server_port != 8112
        ):
            return self.send_error(404)
        if (
            self.headers.get("Host") != f"{HOST}:8112"
            or self.headers.get("Origin", APP) != APP
            or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
        ):
            return self.send_error(403)
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,4}", length) or not 1 <= int(length) <= 4096:
            return self.send_error(413)
        from extract import ExtractionError, extract

        if not extract_lock.acquire(blocking=False):
            return self.send_json({"error": "กำลังอ่านอัลบั้มอื่นอยู่"}, 429)
        try:
            data = json.loads(self.rfile.read(int(length)))
            if not isinstance(data, dict) or not isinstance(data.get("url"), str):
                return self.send_json({"error": "กรุณาระบุลิงก์โพสต์"}, 400)
            result = extract(data["url"].strip())
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return self.send_json({"error": "ข้อมูล JSON ไม่ถูกต้อง"}, 400)
        except ValueError:
            return self.send_json(
                {"error": "รองรับลิงก์แชร์ /share/p/ หรือลิงก์อัลบั้มของโพสต์แบบ pcb บน Facebook"},
                400,
            )
        except ExtractionError as error:
            return self.send_json({"error": str(error)}, 422)
        except Exception:  # noqa: BLE001
            # Never return browser diagnostics or signed links on unexpected errors.
            return self.send_json({"error": "อ่านโพสต์ไม่สำเร็จ"}, 502)
        finally:
            extract_lock.release()
        self.send_json(result)

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host") != f"{HOST}:{port}":
            return self.send_error(403)
        if port == 8113:
            if self.headers.get("Origin") != APP or self.path not in photos:
                return self.send_error(403)
            return self.reply(photos[self.path], "image/jpeg", True)
        if self.path == "/fixture.json" and photos:
            return self.reply(json.dumps(manifest).encode(), "application/json")
        path = {
            "/": "index.html",
            "/index.html": "index.html",
            "/album.js": "album.js",
            "/zip-native.min.js": "zip-native.min.js",
            "/check.js": "check.js",
        }.get(self.path)
        if not path:
            return self.send_error(404)
        data = (WEB / path).read_bytes()
        if path == "index.html" and extract_enabled:
            data = data.replace(
                b'<fieldset id="extractor" hidden', b'<fieldset id="extractor"'
            )
        if path == "index.html" and photos:
            data = data.replace(b'<main id="app"', b'<main data-demo="1" id="app"')
        self.reply(
            data,
            "text/html; charset=utf-8"
            if path.endswith("html")
            else "text/javascript; charset=utf-8",
        )

    def reply(self, data, media, cors=False, status=200):
        self.send_response(status)
        self.send_header("X-Frame-Options", "DENY")
        if cors:
            self.send_header("Access-Control-Allow-Origin", APP)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    site = ThreadingHTTPServer((HOST, 8112), Handler)
    if photos:
        image_server = ThreadingHTTPServer((HOST, 8113), Handler)
        threading.Thread(target=image_server.serve_forever, daemon=True).start()
        print(f"Replay enabled for {len(photos)} local photos", flush=True)
    print("Open " + APP + " then press Ctrl+C here to stop.", flush=True)
    try:
        site.serve_forever()
    except KeyboardInterrupt:
        pass
