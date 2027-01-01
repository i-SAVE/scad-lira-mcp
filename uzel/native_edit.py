"""One reviewed general-group edit in a dedicated copy opened by SCAD++.

Only a fresh, session-bound JScript invocation may call Editor. Undo, replay,
snapshot exports and ordinary HTTP clients cannot claim a pending change.
"""
from datetime import datetime, timezone
import ctypes as c
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time

from .bridge import read_snapshot
from .group_report import floor_plan, group_html
from .groups import fingerprint, local_folder
from .native_check import load_balance, require, validate_card, verify_change
from .review_copy import Source
from .scad21 import check_version, read_spr, sha256

TERMINAL = {"verified", "failed", "cancelled"}
SESSION_SECONDS = 600
CONFIRM_SECONDS = 120
STALE = "Файл, бэкап или открытая копия изменились. Требуется новая сверка."


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _bin():
    return Path(os.environ.get("UZEL_SCAD_BIN", r"C:\SCAD Soft\SCAD Office\64")).resolve()


def _project_path(pid):
    """Read-only identity guard. SCAD 21.1.9.7 titles include the full path in brackets.

    Never send keystrokes or issue a Save command. Reject a shortened, ambiguous
    or modified project title instead of identifying files by their basenames.
    """
    if os.name != "nt":
        return None
    from ctypes import wintypes as w
    kernel, user = c.WinDLL("kernel32"), c.WinDLL("user32")
    kernel.OpenProcess.restype = w.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    buf = c.create_unicode_buffer(32768)
    try:
        size = w.DWORD(len(buf))
        if (not kernel.QueryFullProcessImageNameW(w.HANDLE(handle), 0, buf, c.byref(size))
                or Path(buf.value) != _bin() / "SCADX.exe"):
            return None
    finally:
        kernel.CloseHandle(w.HANDLE(handle))
    found = set()

    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def inspect(hwnd, unused):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(owner))
        if owner.value == pid and user.GetWindowTextW(w.HWND(hwnd), buf, len(buf)):
            match = re.fullmatch(r"SCAD\+\+.*? - \[([A-Za-z]:\\[^\r\n]*?\.spr)\]", buf.value, re.I)
            if match:
                found.add(Path(match[1]))
        return True

    if user.EnumWindows(inspect, 0) and len(found) == 1:
        return found.pop()
    return None


def _local_file(path):
    if os.name != "nt" or not path or path.suffix.lower() != ".spr":
        return False
    # Avoid network and removable projects in the editable workflow.
    return (re.fullmatch(r"[a-zA-Z]:", path.drive) is not None
            and c.WinDLL("kernel32").GetDriveTypeW(path.anchor) == 3
            and path.resolve() == path.absolute() and path.is_file())


def choose_project():
    """Only the local Windows file picker may bind an unpaired SCAD snapshot."""
    import tkinter as tk
    from tkinter.filedialog import askopenfilename
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        name = askopenfilename(parent=root, title="Узел · Исходный SPR для создания копии",
                               filetypes=[("Проект SCAD++", "*.spr")])
    finally:
        root.destroy()
    if not name:
        raise ValueError("Выбор SPR отменён. Изменений нет.")
    return Path(name)


def _environment_ok():
    require(os.name == "nt" and c.sizeof(c.c_void_p) == 8,
            "Для изменения копии нужен SCAD Office 21.1.9.7 x64.")
    exe = _bin() / "SCADX.exe"
    check_version(str(exe))
    check_version(str(_bin() / "SCADAPIX.dll"))
    plugin = Path(os.environ["ProgramData"]) / "SCAD Soft/Plugins/PreProcessor/UzelFEM/Plugin.js"
    reference = Path(__file__).resolve().parents[1] / "scad/Plugin.js"
    require(plugin.is_file() and plugin.read_text(encoding="ascii") == reference.read_text(encoding="ascii"),
            "Обновите расширение «Узел» через python install_scad.py и откройте копию повторно.")
    return exe


def _owned(folder, path):
    return (folder == folder.resolve() and path.parent == folder and path == path.resolve()
            and path.is_file() and path.stat().st_nlink == 1)


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def _copy(source, target, digest):
    with source.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024*1024)
        dst.flush()
        os.fsync(dst.fileno())
    require(_owned(target.parent, target) and sha256(target) == digest, STALE)


def _stamp(path):
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _check_load_rows(rows, baseline):
    message = "В редакторе и SPR различается состав загружений или коэффициентов масс."
    cases = baseline["cases"]
    require(isinstance(rows, list) and len(rows) == len(cases), message)
    for row, case in zip(rows, cases):
        require(isinstance(row, list) and len(row) == 4 and isinstance(row[0], str)
                and all(type(v) is int for v in row[1:3])
                and row[1:3] == [case["node_records"], case["element_records"]]
                and isinstance(row[3], list)
                and all(type(v) in (float, int) and math.isfinite(v) for v in row[3]), message)
    require(sum(bool(r[3]) for r in rows) == baseline["dynamic_cases"], message)


def _init_input(side, project, card):
    side.source.verify()
    require(_local_file(project), "Выберите локальный SPR на диске компьютера.")
    mesh = side.review.mesh
    if side.path.suffix.lower() != ".spr":
        native = read_spr(project, inventory=True)
        require(fingerprint(mesh) == fingerprint(native),
                "Снимок и SPR отличаются. Сохраните схему и снова нажмите «Узел».")
        mesh = native
    else:
        require(project == side.path.absolute(), STALE)
    validate_card(mesh, card)
    return mesh


class NativeEdit:
    """One-use capability. The panel and the editor never share a bearer token."""

    @classmethod
    def open(cls, side, card, port):
        exe = _environment_ok()
        project = side.path.absolute() if side.path.suffix.lower() == ".spr" else side.project_hint
        if not project:
            project = choose_project()
        mesh = _init_input(side, project, card)
        job = cls(mesh, project, card)
        side.source.verify()
        job.start(exe, port)
        return job

    def __init__(self, mesh, project, card):
        self.before = mesh
        self.source = Source(project, mesh)
        self.card = card
        self.baseline = load_balance(mesh)
        self.fingerprint = fingerprint(mesh)
        self.secret = secrets.token_hex(32)
        self.proof = secrets.token_hex(32)
        self.tag = secrets.token_hex(16)
        self.folder = local_folder().absolute() / "edits" / self.tag
        self.copy = self.folder / f"Uzel-{card['key']}-{self.tag[:6]}.spr"
        self.backup = self.folder / "source.spr.bak"
        self.result = self.folder / "verified" / self.copy.name
        self.phase, self.error = "opening", ""
        self.log = {"schema": "uzel.spr-edit.v1", "group": card["key"], "add": card["add"],
                    "before": card["before"], "after": card["after"], "source": project.name,
                    "source_sha256": self.source.digest, "backup": self.backup.name, "working": self.copy.name,
                    "solver_run": False, "native_project_verified": False, "events": []}
        self.lock = threading.RLock()
        self.decision = threading.Event()
        self.deadline = time.monotonic() + SESSION_SECONDS
        self.nonce = None
        self.process = None

    def start(self, exe, port):
        self.source.verify()
        self.folder.mkdir(parents=True, exist_ok=False)
        require(self.folder.resolve() == self.folder, "Папка для копии недоступна.")
        _copy(self.source.path, self.backup, self.source.digest)
        _copy(self.backup, self.copy, self.source.digest)
        self._unchanged()
        self.initial_stamp = _stamp(self.copy)
        self.log["backup_sha256"] = sha256(self.backup)
        self._record("opening")
        (self.folder / "armed").touch(exist_ok=False)
        env = dict(os.environ, UZEL_EDIT_SESSION=self.tag, UZEL_EDIT_SECRET=self.secret,
                   UZEL_EDIT_PORT=str(port), UZEL_EDIT_PROOF=self.proof)
        try:
            self.process = subprocess.Popen([str(exe), str(self.copy)], cwd=exe.parent, env=env,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
        except OSError:
            self.abort("Не удалось открыть рабочую копию в SCAD++.")
            raise

    def _record(self, phase):
        self.log["events"].append({"at": _now(), "phase": phase})
        _save(self.folder / "review.local.json", self.log)
        self.phase = phase

    def _unchanged(self, *, saved=False):
        self.source.verify()
        require(_owned(self.folder, self.backup) and sha256(self.backup) == self.source.digest
                and _owned(self.folder, self.copy)
                and (saved or sha256(self.copy) == self.source.digest), STALE)

    def _identity(self):
        require(self.process is not None and self.process.poll() is None
                and _project_path(self.process.pid) == self.copy,
                "SCAD++ не подтвердил полный путь к рабочей копии. Изменение заблокировано.")

    def accepts(self, token):
        return isinstance(token, str) and hmac.compare_digest(token.encode(), self.secret.encode())

    def abort(self, message="", *, cancel=False):
        with self.lock:
            if self.phase in TERMINAL:
                return
            require(not cancel or self.phase in ("opening", "matching", "ready"),
                    "Команда уже передана в SCAD++. Проверьте копию в редакторе.")
            self.log["native_project_verified"] = False
            self.error = self.log["message"] = message
            self.nonce = None
            self.decision.set()
            phase = "cancelled" if cancel else "failed"
            self.phase = phase
            try:
                (self.folder / "armed").unlink(missing_ok=True)
                self._record(phase)
            except OSError:
                pass

    def _expire(self):
        if self.phase not in TERMINAL and self.phase != "checking":
            if time.monotonic() >= self.deadline:
                self.abort("Время ожидания истекло. Эта копия не прошла проверку.")
            elif self.phase == "opening" and self.process.poll() is not None:
                self.abort("Окно копии закрыто. Изменений через «Узел» нет.")

    def state(self):
        with self.lock:
            self._expire()
            info = {"phase": self.phase, "key": self.card["key"], "file": self.copy.name,
                    "source": self.source.path.name, "message": self.error, "tag": self.tag[:6]}
            if self.phase == "ready":
                info["nonce"] = self.nonce
            if self.phase == "verified":
                result = self.log["checks"]
                info.update(sha256=self.log["verified_sha256"], report=result["review"]["issue_count"],
                            records=result["balance"]["records"], groups=result["other_groups"]+1,
                            seconds=self.log["verify_seconds"])
            return info

    def claim(self):
        """Keep SCAD's documented Plugin_Execute context until the engineer decides."""
        with self.lock:
            self._expire()
            require(self.phase == "opening", "Сеанс уже использован.")
            self._record("matching")
        try:
            self._identity()
            self._unchanged()
            path = self.folder / "editor.local.json"
            require(_owned(self.folder, path), STALE)
            live = read_snapshot(path)
            require(fingerprint(live) == self.fingerprint,
                    "В редакторе открыта другая схема или изменены группы КЭ.")
            self.log["editor_before_sha256"] = live.digest
            self.log["editor_loading_sha256"] = self._check_loading()
            del live
            path.unlink()
            with self.lock:
                require(self.phase == "matching", "Сверка отменена.")
                self._identity()
                self._unchanged()
                self.nonce = secrets.token_urlsafe(24)
                self.deadline = time.monotonic() + CONFIRM_SECONDS
                self._record("ready")
            self.decision.wait(CONFIRM_SECONDS + 1)
            with self.lock:
                if self.phase != "authorised":
                    self.abort("Подтверждение не получено вовремя. Проект не изменён.")
                    return b"STOP"
                self._identity()
                self._unchanged()
                card = self.card
                raw = self.before.tables[f"group_elem/{card['key']}"]["ids"]
                self.deadline = time.monotonic() + 90
                require(self._check_loading() == self.log["editor_loading_sha256"], STALE)
                self._record("writing")
                return "|".join((self.proof, str(card["key"]), str(card["rigidity"]),
                                 ",".join(map(str, raw)), ",".join(map(str, card["add"])))).encode("ascii")
        except (ValueError, OSError) as exc:
            self.abort(str(exc) if isinstance(exc, ValueError) else STALE)
            return b"STOP"

    def approve(self, body):
        with self.lock:
            self._expire()
            require(self.phase == "ready" and self.nonce and body.get("nonce") == self.nonce
                    and type(body.get("key")) is int
                    and body.get("confirmed") is True and body.get("key") == self.card["key"]
                    and set(body) == {"revision", "key", "nonce", "confirmed"},
                    "Подтвердите текущую карточку в этом окне.")
            self.nonce = None
            try:
                self._identity()
                self._unchanged()
                self.deadline = time.monotonic() + 90
                self._record("authorised")
            except (OSError, ValueError):
                self.abort(STALE)
                raise
            self.decision.set()

    def _check_loading(self):
        stamp = self.folder / "masses.local.json"
        require(_owned(self.folder, stamp) and stamp.stat().st_size <= 16_000_000, STALE)
        raw = stamp.read_bytes()
        _check_load_rows(json.loads(raw), self.baseline)
        return hashlib.sha256(raw).hexdigest()

    def applied(self):
        with self.lock:
            self._expire()
            require(self.phase == "writing", "Редактор не ожидал изменения.")
            require(self._check_loading() == self.log["editor_loading_sha256"], STALE)
            self.log["editor_loads_and_mass_coefficients_unchanged"] = True
            self.deadline = time.monotonic() + SESSION_SECONDS
            self._record("save")
            threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        last, original = None, self.initial_stamp
        try:
            while True:
                time.sleep(.65)
                with self.lock:
                    self._expire()
                    if self.phase != "save":
                        return
                try:
                    stamp = _stamp(self.copy)
                    if stamp == original:
                        if self.process.poll() is not None:
                            self.abort("SCAD++ закрыт без сохранения правки. Бэкап сохранён.")
                            return
                    elif last == stamp and stamp[1]:
                        if sha256(self.copy) != self.source.digest:
                            break
                        original = stamp
                    last = stamp
                except (FileNotFoundError, PermissionError):
                    last = None
            self.verify()
        except (OSError, ValueError, ArithmeticError, KeyError, TypeError, IndexError, MemoryError) as exc:
            self.abort(str(exc) if isinstance(exc, ValueError) else "Не удалось проверить сохранённую копию.")

    def verify(self):
        """Freeze the actual saved bytes. Publish only a fully checked, independent SPR."""
        with self.lock:
            require(self.phase == "save", "Нет ожидаемого сохранения.")
            self._record("checking")
        start = time.monotonic()
        self._unchanged(saved=True)
        digest = sha256(self.copy)
        require(digest != self.source.digest, "SCAD++ ещё не сохранил изменения.")
        staged = self.folder / "readback.spr"
        _copy(self.copy, staged, digest)
        after = read_spr(staged, inventory=True)
        require(after.digest == digest, STALE)
        checks = verify_change(self.before, after, self.card, self.baseline)
        self._unchanged(saved=True)
        require(sha256(staged) == sha256(self.copy) == digest, STALE)
        verified = dict(self.log, native_project_verified=True, verified_sha256=digest, checks=checks,
                        verified_file=str(self.result.relative_to(self.folder)),
                        balance_before=self.baseline, verify_seconds=round(time.monotonic()-start, 3))
        html = group_html(self.card, floor_plan(self.before, self.card), checks["review"],
                          self.source.path.name, digest=self.source.digest, verified=verified)
        draft = self.folder / "result.tmp"
        draft.mkdir()
        with (draft / "verification.local.html").open("x", encoding="utf-8") as file:
            file.write(html)
        pending = draft / self.result.name
        staged.rename(pending)
        self._unchanged(saved=True)
        require(self._check_loading() == self.log["editor_loading_sha256"], STALE)
        require(sha256(pending) == sha256(self.copy) == digest, STALE)
        with self.lock:
            require(self.phase == "checking", STALE)
            draft.rename(self.result.parent)
            self.log = verified
            try:
                self._record("verified")
            except (OSError, TypeError, ValueError):
                self.log["native_project_verified"] = False
                self.result.parent.rename(draft)
                raise

    def verified_file(self):
        with self.lock:
            require(self.phase == "verified" and _owned(self.result.parent, self.result)
                    and sha256(self.result) == self.log["verified_sha256"]
                    and _owned(self.folder, self.backup) and sha256(self.backup) == self.source.digest,
                    "Проверенная копия или бэкап недоступны либо изменились.")
            return self.result
