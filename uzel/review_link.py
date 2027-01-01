"""Short-lived, local handoff between a stdio client and one reviewed sidebar.

This module deliberately has no MCP SDK dependency. The existing SCAD
launcher can keep using the system Python while the client uses the project venv.
"""
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import secrets
import tempfile
import time

from .checks import Review
from .findings import INTERSECTIONS
from .groups import MAX_CARDS, local_folder, proposals

CLIENTS = {"claude": "Claude", "chatgpt": "ChatGPT / Codex", "gemini": "Gemini",
           "qwen": "Qwen", "other": "Другой клиент", "local": "Локальный тест"}
LIFETIME = 15 * 60
HEARTBEAT = 95
ROUTE = "/review-mcp"
NO_LINK = ("MCP_DISCONNECTED · Откройте схему в «Узле», нажмите MCP и разрешите доступ "
           "нужному профилю на время проверки.")
STALE = "STALE_REVIEW · Схема изменилась. Обновите её в «Узле» и подключитесь заново."
UNAVAILABLE = "GROUP_DATA_UNAVAILABLE · Нужен свежий снимок SCAD++ с группами или сохранённый SPR."
BAD = "INVALID_REQUEST · Проверьте аргументы команды MCP."
AXIS_SCOPE = "Пересечения проверяются только между осями двухузловых КЭ, без поверхностей и объёмов."
GROUP_SCOPE = "Только возможные пропуски при разбиении пластин. Назначение группы проверяет инженер."
KEY = re.compile(r"[a-f0-9]{32}")
PAGES = ("find_group_gaps", "uzel_issues", "find_intersections")
# The only non-read operation records a review request in panel memory.
OPERATIONS = {
    "read_model": set(), "run_check": set(),
    **{op: {"offset", "limit"} for op in PAGES},
    "inspect_group": {"group", "elements"},
    "propose_group_edit": {"group", "candidate_id"},
    "get_proposal_status": {"proposal_id"},
}


class ReviewError(ValueError):
    """Only these curated errors are safe to send over the review channel."""


def require(condition, message=BAD):
    if not condition:
        raise ReviewError(message)


def _path():
    return local_folder() / "mcp" / "active.json"


def _ticket():
    path = _path()
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 1024:
        return None
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or set(data) != {"port", "secret", "client"}:
        return None
    if (type(data["port"]) is not int or not 1 <= data["port"] <= 65535
            or not isinstance(data["secret"], str) or not re.fullmatch(r"[a-f0-9]{64}", data["secret"])
            or not isinstance(data["client"], str) or data["client"] not in CLIENTS):
        return None
    return data


def _write_ticket(ticket):
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    require(path.parent.resolve() == path.parent.absolute(), "Ожидалась локальная папка «Узла».")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = out.name
        out.write(json.dumps(ticket).encode("ascii"))
    try:
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def request(client, op, **args):
    """Client side. Never follow redirects, consult proxies or accept a URL from a tool."""
    try:
        ticket = _ticket()
        if not ticket or ticket["client"] != client:
            raise ValueError(NO_LINK)
        conn = HTTPConnection("127.0.0.1", ticket["port"], timeout=75)
        try:
            body = json.dumps({"op": op, "args": args}, allow_nan=False).encode("ascii")
            conn.request("POST", ROUTE, body, {"Content-Type": "application/json",
                                             "X-Uzel-MCP": ticket["secret"]})
            response = conn.getresponse()
            raw = response.read(256_001)
            if response.status not in (200, 409) or len(raw) > 256_000:
                raise ValueError(NO_LINK)
            result = json.loads(raw)
        finally:
            conn.close()
    except (OSError, HTTPException, ValueError, RecursionError):
        raise ValueError(NO_LINK) from None
    if not isinstance(result, dict):
        raise ValueError(NO_LINK)
    if response.status == 409:
        raise ValueError(result.get("error", BAD))
    return result


def _check_args(op, args):
    require(isinstance(op, str) and op in OPERATIONS and isinstance(args, dict)
            and set(args) == OPERATIONS[op])
    for key in ("candidate_id", "proposal_id"):
        if key in args:
            require(isinstance(args[key], str) and KEY.fullmatch(args[key]))
    if "group" in args:
        require(type(args["group"]) is int and 1 <= args["group"] <= 100_000)
    if "elements" in args:
        ids = args["elements"]
        require(isinstance(ids, list) and len(ids) <= 50
                and all(type(n) is int and 1 <= n <= 3_000_000 for n in ids)
                and len(set(ids)) == len(ids))
    if op in PAGES:
        require(type(args["limit"]) is int and 1 <= args["limit"] <= 50
                and type(args["offset"]) is int and 0 <= args["offset"] <= 3_000_000)


def _delta(card):
    return {"group": card["key"], "active_before": card["before"], "active_after": card["after"],
            "add": card["add"], "preserve_inactive": card["retired"], "remove": [],
            "rigidity": card["rigidity"], "patch_count": len(card["patches"])}


def _scan(side, fresh):
    review = Review(side.review.mesh) if fresh else side.review
    mesh = review.mesh
    if fresh and not review.diagnostic:
        found = proposals(mesh, review.links)
        require([_delta(c) for c in found] == [_delta(c) for c in side.cards.values()], STALE)
    summary = review.summary()
    # Do not forward file names, arbitrary captions, local notes or provider settings.
    return {**{k: summary[k] for k in ("status", "nodes", "elements", "load_cases",
                                      "issue_count", "counts", "coverage", "check_seconds")},
            "source": "demo" if side.mode in ("frame", "example") else
                      "editor_snapshot" if "started_ms" in mesh.meta else "saved_spr",
            "snapshot_started_ms": mesh.meta.get("started_ms"),
            "group_count": len(side.groups) if side.known_groups else None,
            "group_candidates": len(side.cards) if side.known_groups and not review.diagnostic else None,
            "group_limit_reached": len(side.cards) >= MAX_CARDS,
            "intersection_scope": AXIS_SCOPE, "group_scope": GROUP_SCOPE,
            "diagnostic_code": (review.diagnostic or {}).get("code"),
            "editable": False, "solver_run": False, "approval": "uzel_only"}


class ReviewLink:
    """One grant per panel revision. All operations run under the panel lock."""

    def __init__(self):
        self.ticket = None
        self.expires = self.heartbeat = 0.
        self.candidates = {}
        self.submissions = {}
        self.version = 0
        self.last_action = None

    def stop(self):
        old, self.ticket = self.ticket, None
        self.candidates.clear()
        self.last_action = None
        if old is not None:
            self.version += 1
            try:
                if _ticket() == old:
                    _path().unlink(missing_ok=True)
            except (OSError, ValueError, RecursionError):
                pass

    @staticmethod
    def supports(side):
        return side.mode in ("example", "frame") or bool(
            side.mode == "file" and side.path and (side.path.suffix.lower() == ".spr"
            or side.review.mesh.meta.get("adapter") == "SCAD++ JScript v2"))

    def start(self, side, port, body):
        side.require_current(body)
        client = body.get("client")
        require(set(body) == {"revision", "client", "consent"} and body["consent"] is True
                and isinstance(client, str) and client in CLIENTS,
                "Подтвердите доступ выбранному профилю MCP.")
        require(not side.busy_edit() and not side.pending and not side.job,
                "Для нового подключения сначала откройте нужную схему.")
        require(self.supports(side), UNAVAILABLE)
        side.source.verify()
        self.stop()
        ticket = {"secret": secrets.token_hex(32), "port": port, "client": client}
        _write_ticket(ticket)
        self.ticket = ticket
        self.heartbeat = time.monotonic()
        self.expires = self.heartbeat + LIFETIME
        self.version += 1

    def active(self):
        if not self.ticket:
            return False
        now = time.monotonic()
        try:
            if now < self.expires and now - self.heartbeat <= HEARTBEAT and _ticket() == self.ticket:
                return True
        except (OSError, ValueError, RecursionError):
            pass
        self.stop()
        return False

    def info(self, *, touch=False):
        live = self.active()
        if live and touch:
            self.heartbeat = time.monotonic()
        return {"active": live, "version": self.version, "last_action": self.last_action,
                "client": self.ticket["client"] if live else None,
                "seconds": max(0, int(self.expires - time.monotonic())) if live else 0,
                "last_group": next(reversed(self.submissions), None)}

    def accepts(self, token):
        return (isinstance(token, str) and self.ticket is not None
                and hmac.compare_digest(token.encode(), self.ticket["secret"].encode()) and self.active())

    def _verify_source(self, side):
        try:
            side.source.verify()
        except (OSError, ValueError):
            self.stop()
            raise ReviewError(STALE) from None

    def _status(self, side, key):
        entry = self.submissions[key]
        phase = entry["state"]
        if phase == "awaiting_engineer":
            if key in side.dismissed:
                phase = "declined"
            elif key in side.saved:
                phase = "list_only"
            elif side.job and side.job.card["key"] == key:
                phase = side.job.state()["phase"]
            if phase in ("declined", "list_only", "verified", "cancelled", "failed"):
                entry["state"] = phase
        result = {"proposal_id": entry["id"], "group": key, "status": phase,
                  "verified_copy": phase == "verified", "original_written": False,
                  "approval": "uzel_only"}
        if phase == "verified" and side.job and side.job.card["key"] == key:
            side.job.verified_file()
            checks = side.job.log["checks"]
            result.update(active_after=checks["active_after"], added=len(checks["added"]),
                          removed=len(checks["removed"]), issue_count=checks["review"]["issue_count"],
                          load_records=checks["balance"]["records"], solver_run=False)
        return result

    def _inspect(self, side, group, elements):
        require(side.known_groups, UNAVAILABLE)
        row = side.groups.get(group)
        require(row is not None, "UNKNOWN_GROUP · В текущем снимке нет такой группы КЭ.")
        mesh = side.review.mesh
        raw = row["ids"]
        members = set(raw)
        active = {n for n in members if mesh.eindex.get(n) >= 0}
        result = {"group": group, "records": len(raw), "active": len(active),
                  "inactive": len(members - active), "duplicates": len(raw) - len(members),
                  "present": [n for n in elements if n in active],
                  "retired": [n for n in elements if n in members and n not in active],
                  "absent": [n for n in elements if n not in members], "candidate": None}
        card = side.cards.get(group)
        if group in self.submissions and group not in self.candidates:
            result["already_reviewed_or_pending"] = True
        elif card and group not in side.dismissed and group not in side.saved and not side.job:
            if group not in self.candidates:
                self.candidates[group] = secrets.token_hex(16)
            result["candidate"] = dict(_delta(card), candidate_id=self.candidates[group],
                                       rule="assignment_transfer", requires_engineer=True,
                                       condition="Только если группа охватывает всё перекрытие с этой жёсткостью.")
        return result

    def _submit(self, side, group, candidate_id):
        require(self.candidates.get(group) == candidate_id,
                "STALE_CANDIDATE · Вызовите inspect_group для текущей группы.")
        if group in self.submissions:
            return self._status(side, group)
        require(not side.job and not side.pending and group not in side.dismissed and group not in side.saved,
                "Эта карточка уже рассмотрена или занята.")
        card = side.cards.get(group)
        fresh = next((c for c in proposals(side.review.mesh, side.review.links) if c["key"] == group), None)
        require(card and fresh and _delta(fresh) == _delta(card), STALE)
        self._verify_source(side)
        require(self.active(), NO_LINK)
        self.submissions[group] = {"id": secrets.token_hex(16), "state": "awaiting_engineer",
                                   "label": CLIENTS[self.ticket["client"]]}
        self.version += 1
        return self._status(side, group)

    def call(self, side, payload):
        result = self._dispatch(side, payload)
        require(self.active(), NO_LINK)
        self.last_action = payload["op"]
        return result

    def _dispatch(self, side, payload):
        require(self.active(), NO_LINK)
        require(isinstance(payload, dict) and set(payload) == {"op", "args"})
        op, args = payload["op"], payload["args"]
        _check_args(op, args)
        self._verify_source(side)
        if op in ("read_model", "run_check"):
            result = _scan(side, fresh=op == "run_check")
            if op == "run_check":
                self._verify_source(side)
            require(self.active(), NO_LINK)
            return result
        require(not side.review.diagnostic, "SCAD_UNAVAILABLE · Проверьте источник через read_model.")
        if op in ("uzel_issues", "find_intersections"):
            codes = INTERSECTIONS if op == "find_intersections" else ()
            result = side.review.issues.page(**args, codes=codes)
            for item in result["items"]:
                item["truncated"] = any(len(item[k]) > 50 for k in ("nodes", "elements"))
                for key in ("nodes", "elements"):
                    item[key] = item[key][:50]
            return dict(result, coverage=side.review.coverage, intersection_scope=AXIS_SCOPE)
        if op == "find_group_gaps":
            require(side.known_groups, UNAVAILABLE)
            start, limit = args["offset"], args["limit"]
            cards = list(side.cards.values())
            rows = [{"group": c["key"], "active": c["before"], "missing": len(c["add"]),
                     "patch_count": len(c["patches"]), "requires_engineer": True}
                    for c in cards[start:start+limit]]
            more = start + limit < len(cards)
            return {"items": rows, "total_count": len(cards), "has_more": more, "scope": GROUP_SCOPE,
                    "next_offset": start + limit if more else None, "group_limit_reached": len(cards) >= MAX_CARDS}
        if op == "inspect_group":
            return self._inspect(side, **args)
        if op == "propose_group_edit":
            return self._submit(side, **args)
        if op == "get_proposal_status":
            for key, entry in self.submissions.items():
                if entry["id"] == args["proposal_id"] and key in self.candidates:
                    return self._status(side, key)
            raise ReviewError("UNKNOWN_PROPOSAL · Нет предложения в этом сеансе.")
        raise ReviewError(BAD)
