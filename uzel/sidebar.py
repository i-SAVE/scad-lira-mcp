"""Small, authenticated UI packets. The renderer never receives the entire project."""
import os
from pathlib import Path
import re
import secrets
import time

from .assistant import answer, options
from .bridge import matching_metrics
from .checks import Review, label, report
from .group_report import floor_plan, group_html
from .groups import MAX_CARDS, active_list, caption, evidence, group_rows, proposals, ranges
from .model import DEMO, read
from .native_edit import NativeEdit, TERMINAL
from .patterns import PERIMETER, point
from .review_copy import Source, prior_folders, save_list, verified_previous
from .review_link import CLIENTS, ReviewLink
from .revision import EPS_METRES
from .scad21 import sha256

RELOAD = "Схема или карточка изменилась. Обновите панель."
LOCAL_SCOPE = "Рабочая копия списка КЭ. Проект SCAD++ и нагрузки не изменяются."
CONDITION = "Если группа охватывает всё перекрытие с этой жёсткостью, включите недостающие КЭ."


def load_review(path, *, example=False):
    """The dedicated panel demo exercises the real matcher without an installed CAD system."""
    if example:
        from .research_demo import example as fixture
        return Review(fixture(True))
    if path.suffix.lower() == ".spr":
        from .scad21 import read_spr
        try:
            return Review(read_spr(path, inventory=True))
        except ValueError as exc:
            if "SCAD_READ_ERROR" not in str(exc):
                raise
            mesh = read_spr(path)
            mesh.meta.setdefault("notes", []).append("Таблицы групп недоступны. Проверена только геометрия.")
            return Review(mesh)
    return Review(read(path))


def neighbourhood(review, card, part):
    """Adjacent plate outlines for one actual patch, in the same XY coordinates as its fan."""
    mesh = review.mesh
    nearby = {k for n in part["ring"] for k in review.links.get(n, 64)[0]} - set(card["add"])
    result = []
    for key in sorted(nearby):
        i = mesh.eindex.get(key)
        order = PERIMETER.get(mesh.types[i])
        ids = mesh.incidence(i)
        if not order or len(order) != len(ids) or any(mesh.nindex.get(n) < 0 for n in ids):
            continue
        coords = [point(mesh, ids[j]) for j in order]
        if all(abs(p[2] - card["z_m"]) <= EPS_METRES for p in coords):
            result.append([p[:2] for p in coords])
        if len(result) == 40:
            break
    return result


def card_packet(card):
    return {**card, "added": ranges(card["add"]), "removed": ranges(card["retired"]),
            "patches": [dict(p, members=ranges(p["ids"])) for p in card["patches"]]}


def number(body, name="key", minimum=1):
    value = body.get(name)
    if type(value) is not int or not minimum <= value <= 3_000_000:
        raise ValueError("Проверьте номер объекта.")
    return value


class Sidebar:
    def __init__(self, review, path, mode):
        self.review, self.path, self.mode = review, path, mode
        mesh = review.mesh
        self.source = Source(path, mesh, synthetic=mode == "example")
        if mode == "frame" and path == DEMO:
            self.source.digest = sha256(path)
        self.link = ReviewLink()
        self.metrics = matching_metrics(path, review) if path else None
        self.groups = dict(group_rows(mesh))
        self.known_groups = (bool(self.groups) or "group_count" in mesh.meta
                             or "counts/1" in getattr(mesh, "tables", {}))
        self.revision = secrets.token_urlsafe(16)
        self.pending = {}
        self.job = self.project_hint = None
        self.saved = {}
        self.dismissed = set()
        start = time.monotonic()
        items = proposals(mesh, review.links) if not review.diagnostic else []
        if mode == "example":
            for item in items:
                item["caption"] = "Демонстрационное перекрытие"
        elif items:
            evidence(mesh, items)
        self.cards = {item["key"]: item for item in items}
        self.group_ms = round(1000 * (time.monotonic() - start), 2)

    def supports_editor(self):
        return bool(self.mode == "file" and self.path and os.name == "nt" and self.cards and (
            self.path.suffix.lower() == ".spr" or self.review.mesh.meta.get("adapter") == "SCAD++ JScript v2"))

    def busy_edit(self):
        return self.job is not None and self.job.state()["phase"] not in TERMINAL

    def stage_project(self, body, port):
        self.require_current(body)
        key = number(body)
        if (not self.supports_editor() or self.busy_edit() or key in self.dismissed or key not in self.cards
                or set(body) != {"revision", "key", "scope"} or body["scope"] != "spr-copy"
                or self.job and self.job.phase == "verified"):
            raise ValueError("Откройте свежий SPR и проверьте карточку.")
        self.pending.clear()
        self.job = NativeEdit.open(self, self.cards[key], port)
        return self.state()

    def state(self):
        title = {"example": "Демо · Перекрытие", "frame": "Демо · Рама",
                 "import": "Импортированная схема"}.get(self.mode)
        if not title:
            title = ("Снимок SCAD++" if self.review.mesh.meta.get("started_ms")
                     else self.path.name if self.path else self.review.mesh.meta["source"])
        summary = self.review.summary()
        issues = [dict(issue, label=label(issue)) for issue in self.review.issues[:12]]
        cards = []
        for key, card in self.cards.items():
            status = "saved" if key in self.saved else "dismissed" if key in self.dismissed else "pending"
            submission = self.link.submissions.get(key)
            if submission and status == "pending" and submission["state"] in ("declined", "cancelled"):
                submission = None
            cards.append(dict(card_packet(card), status=status, result=self.saved.get(key),
                              requested_by=submission["label"] if submission else None,
                              prior=status == "pending" and bool(prior_folders(key))))
        return {"revision": self.revision, "title": title, "mode": self.mode, "summary": summary,
                "supports_editor": self.supports_editor(), "edit": self.job.state() if self.job else None,
                "mcp": self.link.info(), "mcp_clients": CLIENTS if self.link.supports(self) else {},
                "groups": len(self.groups) if self.known_groups else None,
                "cards": cards, "more_possible": len(cards) >= MAX_CARDS, "issues": issues,
                "providers": options(), "metrics": self.metrics, "group_ms": self.group_ms}

    def require_current(self, body):
        if body.get("revision") != self.revision:
            raise ValueError(RELOAD)

    def find(self, kind, key, selection=None):
        self.review.require_geometry()
        if kind == "groups":
            if not self.known_groups:
                raise ValueError("Этот источник не передал списки групп КЭ.")
            row = self.groups.get(key)
            if row is None:
                raise ValueError("Группа КЭ с таким номером не найдена.")
            active = [n for n in row["ids"] if self.review.mesh.eindex.get(n) >= 0]
            card = self.cards.get(key)
            title = f"Группа № {key}"
            name = card["caption"] if card else caption(row)
            lines = [title + (f" · {name}" if name else ""),
                     f"Записей {len(row['ids'])}, активных КЭ {len(active)}."]
            if selection:
                ids = set(row["ids"])
                members = set(active)
                for subset, suffix in ((selection & members, "в активном составе"),
                                       (selection & (ids - members), "записаны, но неактивны"),
                                       (selection - ids, "отсутствуют в списке")):
                    if subset:
                        lines.append(f"КЭ {ranges(subset)} — {suffix}.")
            if card:
                if selection != set(card["add"]):
                    lines.append(f"Вне группы КЭ {ranges(card['add'])}.")
                if self.job and self.job.card["key"] == key and self.job.phase == "verified":
                    lines.append(f"Выше показан источник. В проверенной копии КЭ {ranges(card['add'])} включены.")
                else:
                    lines += [CONDITION, *card.get("evidence", [])]
            elif active:
                lines.append(f"Первые номера КЭ — {ranges(active[:20])}.")
            return {"text": "\n".join(lines), "card": key if card else None}
        if kind not in ("nodes", "elements"):
            raise ValueError("Неизвестный тип объекта.")
        result = self.review.detail(kind, key)
        word = "Узел" if kind == "nodes" else "КЭ"
        text = answer(self.review, {"text": f"{word} {key}"})
        if kind == "elements":
            groups = [n for n, row in self.groups.items() if key in row["ids"]]
            if self.known_groups:
                text += "\nГруппы КЭ в источнике — " + (ranges(groups[:40]) or "нет") + "."
            for n, card in self.cards.items():
                if key in card["add"]:
                    if self.job and self.job.card["key"] == n and self.job.phase == "verified":
                        text += f"\nВ проверенной копии КЭ входит в группу № {n}."
                    else:
                        text += f"\nПредложено включить в группу № {n}."
        return {"text": text, "detail": result}

    def chat(self, body):
        text = body["text"].strip()
        if len(text) > 4000:
            raise ValueError("Сократите вопрос до 4000 символов.")
        if body.get("share") is not True or body.get("provider", "local") == "local":
            match = re.search(r"\bгрупп[а-я]*\s*(?:кэ\s*)?№?\s*(\d{1,8})\b", text.lower())
            if match:
                query = text[:match.start()] + " " + text[match.end():]
                items = re.finditer(r"\bкэ\s*№?\s*(\d{1,8})(?:\s*[-–—]\s*(\d{1,8}))?\b", query.lower())
                selection = set()
                for fe in items:
                    first, last = int(fe[1]), int(fe[2] or fe[1])
                    if not 1 <= first <= last <= 3_000_000 or last - first >= 5000:
                        raise ValueError("Укажите диапазон до 5000 КЭ по возрастанию.")
                    selection.update(range(first, last + 1))
                    if len(selection) > 5000:
                        raise ValueError("За один раз можно сверить до 5000 КЭ.")
                return self.find("groups", int(match[1]), selection)
        # Never pass the local evidence cache, saved lists or previous messages to an API.
        request = {k: body[k] for k in ("text", "provider", "share", "key", "model") if k in body}
        return {"text": answer(self.review, request)}

    def make_report(self):
        lines = [self.state()["title"], report(self.review)]
        if self.known_groups and not self.review.diagnostic:
            lines += ["", f"Групп КЭ в источнике — {len(self.groups)}.",
                      "Проверены признаки пропуска после разбиения пластины на четыре треугольника."]
        for key, card in self.cards.items():
            native = self.job if self.job and self.job.card["key"] == key else None
            verified = native and native.phase == "verified"
            action = "Включены в копию SPR" if verified else "Добавить в список"
            lines.extend(["", f"Группа № {key} · {card['caption']}",
                          f"Отметка {card['z_m']:.3f} м, № жёсткости {card['rigidity']}.",
                          f"Активных КЭ {card['before']} → {card['after']}.",
                          f"Неактивные записи — {ranges(card['retired'])}.",
                          f"{action} — {ranges(card['add'])}."])
            if not verified:
                lines.append(CONDITION)
            for patch in card["patches"]:
                old = f"КЭ {patch['parent']} → " if "parent" in patch else ""
                lines.append(f"{old}КЭ {ranges(patch['ids'])} · узел {patch['center']} · {patch['area_m2']:.6f} м²")
            lines.extend(card.get("evidence", []))
            if native:
                lines.append("Копия SPR проверена." if verified else
                             native.error or "Правка в SCAD++ ещё не проверена.")
                continue
            lines.append("Список сохранён." if key in self.saved else
                         "Предложение отменено." if key in self.dismissed else "Ожидает решения.")
        if self.job and self.job.phase == "verified":
            job = self.job
            path = job.verified_file()
            checks = job.log["checks"]
            lines += ["", "Проверенная копия SCAD++", str(path),
                      f"Группа № {checks['group']} · {checks['active_before']} → {checks['active_after']} КЭ.",
                      f"Включены КЭ {ranges(checks['added'])}. Удалений нет.",
                      f"Прочие группы без изменений · {checks['other_groups']}.",
                      f"Записей нагрузок {checks['balance']['records']}. Знаки и контрольные суммы сил совпали.",
                      f"Бэкап исходного SPR · {job.backup}",
                      "Коэффициенты масс в редакторе совпали. Решатель не запускался.",
                      "Отклик на динамические нагрузки не проверялся.",
                      "SHA-256 копии " + job.log["verified_sha256"], "SHA-256 бэкапа " + job.log["backup_sha256"]]
        elif self.job:
            lines += ["", "Копия SPR не подтверждена. Решатель не запускался."]
        elif self.cards:
            lines += ["", LOCAL_SCOPE, "Решатель не запускался. Знаки и равнодействующие нагрузок не проверялись."]
        if len(self.cards) >= MAX_CARDS:
            lines.append(f"Выведено не более {MAX_CARDS} предложений.")
        return {"text": "\n".join(lines)}

    def handle(self, command, body):
        if command == "state":
            return self.state()
        self.require_current(body)
        if command == "find":
            return self.find(body["kind"], number(body))
        if command == "chat":
            return self.chat(body)
        if command == "report":
            return self.make_report()
        key = number(body)
        card = self.cards.get(key)
        if not card:
            raise ValueError(RELOAD)
        if command in ("approve-spr", "stop-spr", "folder-spr"):
            if not self.job or self.job.card["key"] != key:
                raise ValueError(RELOAD)
            if command == "approve-spr":
                try:
                    self.source.verify()
                except (ValueError, OSError):
                    self.job.abort("Изменился исходный файл. Правка отклонена.")
                    raise
                self.job.approve(body)
            elif command == "stop-spr":
                self.job.abort("Правка отменена. Состав группы не менялся.", cancel=True)
                if key in self.link.submissions:
                    self.link.submissions[key]["state"] = "cancelled"
            else:
                folder = self.job.verified_file().parent
                if os.name == "nt":
                    os.startfile(str(folder))
                return {}
            return self.state()
        if (self.busy_edit() or self.job and self.job.phase == "verified") and command not in (
                "plan", "patch", "group-report"):
            raise ValueError("В SCAD++ уже открыта рабочая копия.")
        if command == "plan":
            return {"lines": floor_plan(self.review.mesh, card)}
        if command == "group-report":
            if self.job and self.job.phase == "verified" and self.job.card["key"] == key:
                job = self.job
                job.verified_file()
                return {"html": group_html(card, floor_plan(job.before, card), job.log["checks"]["review"],
                                           job.source.path.name, digest=job.source.digest, verified=job.log)}
            self.source.verify()
            if key in self.saved:
                verified_previous(self.review.mesh, self.source, card, chosen=Path(self.saved[key]["directory"]))
            html = group_html(card, floor_plan(self.review.mesh, card), self.review.summary(),
                              self.state()["title"], digest=self.source.digest, saved=key in self.saved)
            return {"html": html}
        if command == "patch":
            idx = number(body, "index", 0)
            if idx >= len(card["patches"]):
                raise ValueError("Участок не найден.")
            return {"outlines": neighbourhood(self.review, card, card["patches"][idx])}
        if command in ("list", "folder") and key in self.saved:
            verified_previous(self.review.mesh, self.source, card, chosen=Path(self.saved[key]["directory"]))
        if command == "list" and key in self.saved:
            return {"text": " ".join(map(str, active_list(self.review.mesh, card)[1]))}
        if command == "folder" and key in self.saved and os.name == "nt":
            folder = Path(self.saved[key]["directory"])
            if folder.is_dir() and folder.resolve() == folder.absolute():
                os.startfile(str(folder))
                return {}
            raise ValueError("Папка со списком недоступна.")
        if key in self.saved:
            raise ValueError("Для этой группы уже сохранён отдельный список.")
        if command == "restore":
            self.dismissed.discard(key)
            self.pending.pop(key, None)
        elif command == "cancel":
            self.pending.pop(key, None)
            self.dismissed.add(key)
            if key in self.link.submissions:
                self.link.submissions[key]["state"] = "declined"
        elif key in self.dismissed:
            raise ValueError(RELOAD)
        elif command == "reopen":
            self.pending.pop(key, None)
            self.saved[key] = verified_previous(self.review.mesh, self.source, card)
        elif command == "prepare":
            self.source.verify()
            nonce = secrets.token_urlsafe(24)
            self.pending[key] = (nonce, time.monotonic() + 120)
            return {"nonce": nonce, "scope": LOCAL_SCOPE, "key": key, "before": card["before"],
                    "after": card["after"], "added": ranges(card["add"])}
        elif command in ("discard", "apply"):
            pending = self.pending.get(key)
            if not pending or pending[0] != body.get("nonce"):
                raise ValueError("Требуется новое подтверждение карточки.")
            del self.pending[key]
            if command == "discard":
                return {}
            if (body.get("confirmed") is not True or pending[1] < time.monotonic() or
                    set(body) != {"revision", "key", "nonce", "confirmed"}):
                raise ValueError("Подтвердите состав рабочей копии ещё раз.")
            self.saved[key] = save_list(self.review.mesh, self.source, card)
            if key in self.link.submissions:
                self.link.submissions[key]["state"] = "list_only"
        else:
            raise ValueError("Неизвестная команда панели.")
        return self.state()
