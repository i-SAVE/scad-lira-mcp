"""A local review session and an isolated, authenticated SCAD copy workflow."""

import base64
import hashlib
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
from .review_link import BAD, NO_LINK, ROUTE, ReviewError
from .sidebar import Sidebar, load_review

ASSETS = {"/": ("index.html", "text/html"), "/panel": ("panel.html", "text/html"),
          "/style.css": ("style.css", "text/css"),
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
        script = "'self'"
        if self.path == "/panel" and mime == "text/html":
            # The panel is one file. Authorize exactly its script, including on CRLF checkouts.
            source = data.split(b"<script>", 1)[1].split(b"</script>", 1)[0].replace(b"\r\n", b"\n")
            script = "'sha256-" + base64.b64encode(hashlib.sha256(source).digest()).decode() + "'"
        self.send_header("Content-Security-Policy", f"default-src 'self'; script-src {script}; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def reject_unread(self, status, data, mime="application/json"):
        # Closing a socket with an unread POST body can reset it on Windows
        # before the peer receives the rejection. Never parse an untrusted body.
        if "Transfer-Encoding" not in self.headers and len(self.headers.get_all("Content-Length", [])) == 1:
            try:
                size = int(self.headers["Content-Length"])
                if 0 < size <= 8192:
                    self.connection.settimeout(1)
                    self.rfile.read(size)
            except (OSError, ValueError):
                pass
        self.output(status, data, mime)

    def valid_host(self):
        return self.headers.get("Host") == self.server.host

    def do_GET(self):
        if not self.valid_host() or self.path not in ASSETS:
            return self.output(404, {"error": "Нет такого ресурса."})
        name, mime = ASSETS[self.path]
        self.output(200, (Path(__file__).with_name("static") / name).read_bytes(), mime)

    def editor_post(self):
        # This non-browser channel must not hold the panel lock while awaiting approval.
        server = self.server
        side = server.side
        job = getattr(side, "job", None)
        if (not self.valid_host() or self.headers.get("Origin") is not None
                or self.headers.get("X-Uzel") is not None or not job
                or not job.accepts(self.headers.get("X-Uzel-Editor"))
                or self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding")):
            return self.reject_unread(403, b"STOP", "text/plain")
        op = self.path[len("/editor/"):]
        try:
            if op == "claim":
                return self.output(200, job.claim(), "text/plain")
            if op == "applied":
                job.applied()
            elif op in ("error-snapshot", "error-masses", "error-claim", "error-update",
                        "error-controls", "error-ack"):
                job.abort("SCAD++ прервал правку на этапе " + op[6:] + ". Не сохраняйте рабочую копию.")
            else:
                return self.output(404, b"STOP", "text/plain")
            self.output(200, b"", "text/plain")
        except (ValueError, KeyError, TypeError, IndexError, OSError, ArithmeticError, RecursionError) as exc:
            if not isinstance(exc, ValueError) or op == "applied":
                job.abort("Редактор не подтвердил данные. Не сохраняйте рабочую копию.")
            self.output(409, b"STOP", "text/plain")

    def review_post(self):
        # The stdio client never receives browser or editor credentials.
        server = self.server
        if (not server.sidebar or not self.valid_host() or "Origin" in self.headers
                or "X-Uzel" in self.headers or "X-Uzel-Editor" in self.headers
                or "Transfer-Encoding" in self.headers
                or self.headers.get_content_type() != "application/json"
                or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("X-Uzel-MCP", [])) != 1):
            return self.reject_unread(403, {"error": NO_LINK})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 4096:
                return self.reject_unread(413, {"error": BAD})
            self.connection.settimeout(5)
            raw = self.rfile.read(size)
            if len(raw) != size:
                return self.output(400, {"error": BAD})
            payload = json.loads(raw)
        except (ValueError, RecursionError, OSError):
            return self.output(400, {"error": BAD})
        try:
            with server.lock:
                side = server.side
                if not side or not side.link.accepts(self.headers["X-Uzel-MCP"]):
                    return self.output(403, {"error": NO_LINK})
                result = side.link.call(side, payload)
        except ReviewError as exc:
            return self.output(409, {"error": str(exc)})
        except (ArithmeticError, LookupError, TypeError, ValueError, MemoryError, OSError, RecursionError):
            return self.output(409, {"error": "REVIEW_FAILED · Проверьте состояние схемы в «Узле»."})
        return self.output(200, result)

    def do_POST(self):
        server = self.server
        if self.path == ROUTE:
            return self.review_post()
        if self.path.startswith("/editor/"):
            return self.editor_post()
        if (not self.valid_host() or self.headers.get("Origin") != "http://" + server.host or
                not hmac.compare_digest(self.headers.get("X-Uzel", "").encode(), server.token.encode())):
            return self.reject_unread(403, {"error": "Откройте панель через программу запуска."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= (MAX_BYTES if self.path == "/import" else 80_000):
                return self.output(413, {"error": "Слишком большой файл или сообщение."})
            raw = self.rfile.read(size)
            server.last_used = time.monotonic()
            if self.path == "/ping":
                return self.output(200, {})
            if self.path.startswith("/panel/"):
                return self.output(200, server.panel_post(self.path[7:], json.loads(raw)))
            if self.path == "/import":
                with server.lock:
                    server.replace(Review(parse(raw, self.headers.get("X-Format", ""))), None, "import")
            elif self.path in ("/reload", "/demo"):
                with server.lock:
                    if self.path == "/demo":
                        server.replace(Review(read(DEMO)), DEMO, "frame")
                    else:
                        server.reload()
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
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError, RecursionError, UnicodeError, IndexError):
            self.output(400, {"error": "Неверный формат запроса."})
        except ValueError as exc:
            self.output(400, {"error": str(exc)})
        except (ArithmeticError, MemoryError):
            self.output(400, {"error": "Проверка не завершена. Рабочая копия не подтверждена."})
        except OSError:
            self.output(400, {"error": "Файл недоступен. Проверьте путь и свободное место на диске."})


class Panel(ThreadingHTTPServer):
    def __init__(self, path, port=0, *, review=None, metrics=None, sidebar=False):
        self.path = path
        self.lock = threading.RLock()
        self.sidebar = sidebar
        self.project_hint = None
        if sidebar and review is not None and metrics and os.name == "nt":
            from .native_edit import _project_path
            self.project_hint = _project_path(os.getppid())
        self.example = sidebar and path == DEMO and review is None
        if review is None:
            self.reload()
        else:
            self.replace(review, path, "file")
        self.metrics = metrics
        self.token = secrets.token_urlsafe(32)
        self.last_used = time.monotonic()
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}/#{self.token}"

    def replace(self, review, path, mode):
        if getattr(self, "side", None):
            if self.side.busy_edit():
                raise ValueError("Сначала завершите или отмените правку в SCAD++.")
            self.side.link.stop()
        self.review = review
        self.current_path = path
        self.mode = mode
        self.side = None

    def server_close(self):
        with self.lock:
            if self.side:
                self.side.link.stop()
        super().server_close()

    def reload(self):
        review = load_review(self.path, example=self.example) if self.sidebar else Review(read(self.path))
        mode = "example" if self.example else "frame" if self.path == DEMO else "file"
        self.replace(review, self.path, mode)

    def panel_post(self, command, body):
        if not isinstance(body, dict):
            raise ValueError("Неверный формат запроса.")
        with self.lock:
            if self.side is None:
                self.side = Sidebar(self.review, self.current_path, self.mode)
            if self.sidebar and command in ("mcp-start", "mcp-stop", "mcp-info"):
                self.side.require_current(body)
                link = self.side.link
                if command == "mcp-info":
                    return link.info(touch=True)
                if command == "mcp-start":
                    link.start(self.side, self.server_port, body)
                else:
                    link.stop()
                return self.side.state()
            if command == "stage-spr":
                self.side.project_hint = self.project_hint if self.current_path == self.path else None
                return self.side.stage_project(body, self.server_port)
            if command == "view-spr":
                self.side.require_current(body)
                if self.side.job is None:
                    raise ValueError("Нет проверенной копии.")
                path = self.side.job.verified_file()
                verified = load_review(path)
                if verified.mesh.digest != self.side.job.log["verified_sha256"]:
                    raise ValueError("Копия изменилась.")
                self.replace(verified, path, "file")
                self.path, self.example = path, False
                self.project_hint = self.metrics = None
                self.side = Sidebar(verified, path, "file")
                return self.side.state()
            if command in ("reload", "frame", "example", "check"):
                if self.side.busy_edit():
                    raise ValueError("Дождитесь проверки или отмените правку в SCAD++.")
                self.side.require_current(body)
                previous = self.side
                if command == "reload":
                    self.reload()
                elif command == "check":
                    if previous.cards:
                        previous.source.verify()
                    self.replace(Review(self.review.mesh), self.current_path, self.mode)
                else:
                    self.replace(load_review(DEMO, example=command == "example"), DEMO, command)
                self.side = Sidebar(self.review, self.current_path, self.mode)
                if command == "check":
                    self.side.dismissed = previous.dismissed
                    self.side.saved = previous.saved
                    self.side.link.submissions = previous.link.submissions
                return self.side.state()
            return self.side.handle(command, body)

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
                    subprocess.Popen([str(browser), "--app=" + self.url, "--window-size=396," +
                                      str(max(600, area.bottom - area.top)), "--window-position=" +
                                      f"{max(0, area.right - 396)},{area.top}"])
                    return
        webbrowser.open(self.url)

    def serve(self, mode, no_open):
        if mode == "panel":
            self.url = f"http://{self.host}/panel#{self.token}"
        if no_open:
            print(self.url, flush=True)
        else:
            self.open(mode == "panel")

            def expire():
                while time.monotonic() - self.last_used < 300 or (self.side and self.side.busy_edit()):
                    time.sleep(20)
                self.shutdown()

            threading.Thread(target=expire, daemon=True).start()
        self.serve_forever()
