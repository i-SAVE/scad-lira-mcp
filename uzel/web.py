"""One local UI session, serving a fixed asset list and a read-only model."""

import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .assistant import answer, options
from .bridge import matching_metrics
from .checks import Review, report
from .model import MAX_BYTES, DEMO, parse, read

ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/view.js": ("view.js", "text/javascript"),
          "/mark.svg": ("mark.svg", "image/svg+xml")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Keep requests, filenames and keys out of logs.

    def output(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host") == self.server.host

    def do_GET(self):
        if not self.valid_host() or self.path not in ASSETS:
            return self.output(404, {"error": "Нет такого ресурса."})
        name, mime = ASSETS[self.path]
        self.output(200, (Path(__file__).with_name("static") / name).read_bytes(), mime)

    def do_POST(self):
        server = self.server
        if (not self.valid_host() or self.headers.get("Origin") != "http://" + server.host or
                not hmac.compare_digest(self.headers.get("X-Uzel", "").encode(), server.token.encode())):
            return self.output(403, {"error": "Откройте панель через программу запуска."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= (MAX_BYTES if self.path == "/import" else 80_000):
                return self.output(413, {"error": "Слишком большой файл или сообщение."})
            raw = self.rfile.read(size)
            server.last_used = time.monotonic()
            if self.path == "/ping":
                return self.output(200, {})
            if self.path == "/import":
                review = Review(parse(raw, self.headers.get("X-Format", "")))
                server.review = review
            elif self.path in ("/reload", "/demo"):
                review = Review(read(DEMO if self.path == "/demo" else server.path))
                server.review = review
            elif self.path == "/chat":
                return self.output(200, {"text": answer(server.review, json.loads(raw))})
            elif self.path == "/report":
                return self.output(200, {"text": report(server.review)})
            elif self.path != "/state":
                return self.output(404, {"error": "Нет такой команды."})
            filename = server.path.name if server.review.mesh.meta.get("api_version") else None
            metrics = server.metrics
            if not metrics or metrics.get("started_ms") != server.review.mesh.meta.get("started_ms"):
                metrics = matching_metrics(server.path, server.review)
            self.output(200, dict(server.review.packet(), providers=options(), origin=server.path != DEMO,
                                  filename=filename, bridge=metrics))
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError, RecursionError, UnicodeError):
            self.output(400, {"error": "Неверный формат запроса."})
        except ValueError as exc:
            self.output(400, {"error": str(exc)})


class Panel(ThreadingHTTPServer):
    def __init__(self, path, port=0, *, review=None, metrics=None):
        self.path = path
        self.review = review if review is not None else Review(read(path))
        self.metrics = metrics
        self.token = secrets.token_urlsafe(32)
        self.last_used = time.monotonic()
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}/#{self.token}"

    def open(self, sidebar):
        if os.name == "nt" and sidebar:
            import ctypes
            from ctypes.wintypes import RECT
            area = RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0)
            for env, path in (("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
                              ("ProgramFiles", "Google/Chrome/Application/chrome.exe")):
                browser = Path(os.environ.get(env, "C:/Program Files")) / path
                if browser.is_file():
                    subprocess.Popen([str(browser), "--app=" + self.url, "--window-size=490," +
                                      str(max(600, area.bottom - area.top)), "--window-position=" +
                                      f"{max(0, area.right - 490)},{area.top}"])
                    return
        webbrowser.open(self.url)

    def serve(self, mode, no_open):
        if no_open:
            print(self.url, flush=True)
        else:
            self.open(mode == "panel")

            def expire():
                while time.monotonic() - self.last_used < 300:
                    time.sleep(20)
                self.shutdown()

            threading.Thread(target=expire, daemon=True).start()
        self.serve_forever()
