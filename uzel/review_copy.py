"""Write a reviewed member list only. No native or simulated structural model writes."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile

from .groups import active_list, local_folder, plane_ids
from .scad21 import sha256 as file_digest

STALE = "Снимок изменился. Обновите схему и проверьте предложение заново."


def demo_bytes(mesh):
    """Preserve the exact synthetic input, including group and load assignments."""
    return json.dumps(dict(mesh.meta, nodes=list(mesh.nodes), elements=list(mesh.elements),
                           tables=mesh.tables), ensure_ascii=False, sort_keys=True,
                      allow_nan=False).encode("utf-8")


class Source:
    """Bind the copy operation to the trusted input loaded at launch, never a browser path."""
    def __init__(self, path, mesh, *, synthetic=False):
        self.path = path
        self.original = demo_bytes(mesh) if synthetic else None
        self.digest = (sha256(self.original).hexdigest() if synthetic else getattr(mesh, "digest", None))

    def verify(self):
        if not self.digest:
            raise ValueError("Для сверки заново откройте исходную схему.")
        if self.original is None:
            if not self.path or file_digest(self.path) != self.digest:
                raise ValueError(STALE)

    def backup(self, folder):
        suffix = ".json" if self.original is not None else self.path.suffix.lower()
        target = folder / ("source" + suffix + ".bak")
        if self.original is not None:
            target.write_bytes(self.original)
        else:
            shutil.copyfile(self.path, target)
        if file_digest(target) != self.digest:
            raise ValueError("Контрольная сумма резервной копии не совпала. Список не сохранён.")
        return target


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def verify_copy(folder, mesh, card, before, after):
    """Re-open both representations and independently check the full set and delta."""
    group = json.loads((folder / "group.local.json").read_bytes())
    ids = group["elements"]
    text_ids = [int(n) for n in (folder / "elements.local.txt").read_text(encoding="ascii").split()]
    current = set(before)
    expected = plane_ids(mesh, (card["rigidity"], card["z_m"]))
    if not (group["schema"] == "uzel.active-list.v1" and group["native_project_written"] is False
            and group["group"] == card["key"] and ids == text_ids == after == sorted(expected)
            and all(type(n) is int for n in ids)
            and len(ids) == group["count"] == card["after"] and len(current) == card["before"]
            and current <= expected and sorted(expected - current) == card["add"]
            and set(card["retired"]).isdisjoint(expected)):
        raise ValueError("Сверка состава не прошла. Рабочая копия не опубликована.")
    return {"readback_matches": True, "active_before": len(current), "active_after": len(ids),
            "added": len(expected - current), "removed_active": 0, "matches_plane": True}


def save_list(mesh, source, card):
    """Publish a complete folder atomically, after backing up and verifying the input."""
    source.verify()
    before, after = active_list(mesh, card)
    raw = mesh.tables[f"group_elem/{card['key']}"]["ids"]
    root = local_folder() / "reviews"
    root.mkdir(exist_ok=True, parents=True)
    name = f"group-{card['key']}-{secrets.token_hex(8)}"
    target = root / name
    with tempfile.TemporaryDirectory(dir=root, prefix=".draft-") as temp:
        staging = Path(temp) / name
        staging.mkdir()
        backup = source.backup(staging)
        write_json(staging / "before.local.json", {"group": card["key"], "raw": raw,
                                                   "active": before, "inactive": card["retired"]})
        write_json(staging / "group.local.json", {"schema": "uzel.active-list.v1", "group": card["key"],
                   "count": len(after), "elements": after, "native_project_written": False})
        text = "\n".join(" ".join(map(str, after[i:i + 20])) for i in range(0, len(after), 20)) + "\n"
        (staging / "elements.local.txt").write_text(text, encoding="ascii", newline="\n")
        verification = verify_copy(staging, mesh, card, before, after)
        if file_digest(backup) != source.digest:
            raise ValueError(STALE)
        log = {"schema": "uzel.list-review.v1", "scope": "active_member_list_only",
               "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "group": card["key"], "add": card["add"], "retired": card["retired"],
               "source_sha256": source.digest, "backup": backup.name,
               "files": {p.name: file_digest(p) for p in staging.iterdir()},
               "checks": verification, "native_project_written": False, "solver_run": False,
               "load_records_edited": False, "load_signs_verified": False, "load_resultant_verified": False}
        write_json(staging / "review.local.json", log)
        source.verify()
        staging.rename(target)
    return {"directory": str(target), "backup": backup.name, "checks": verification, "can_open": os.name == "nt",
            "native_project_written": False}


def prior_folders(key):
    """Use only the app's local folders, never filenames supplied by the page or a log."""
    root = local_folder() / "reviews"
    if not root.is_dir():
        return []
    try:
        paths = [p for p in root.glob(f"group-{key}-????????????????")
                 if p.is_dir() and p.resolve() == p.absolute()]
        return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)[:12]
    except OSError:
        return []


def export_content(path):
    """Ignore only timing fields in the footer of this app's compact JScript v2 export."""
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        tail = min(size, 2048)
        f.seek(size - tail)
        end = f.read(tail)
        i = end.rfind(b',"completed":')
        if i < 0:
            raise ValueError(STALE)
        footer = json.loads(b"{" + end[i+1:])["completed"]
        for key in ("started_ms", "nodes_ms", "elements_ms", "groups_ms"):
            footer.pop(key, None)
        remaining = size - tail + i
        f.seek(0)
        digest = sha256()
        while remaining:
            block = f.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError(STALE)
            digest.update(block)
            remaining -= len(block)
        return digest.digest(), footer


def verified_previous(mesh, source, card, *, chosen=None):
    """Reuse an existing *list*, never its approval, only after a new read-only verification."""
    source.verify()
    before, after = active_list(mesh, card)
    suffix = ".json" if source.original is not None else source.path.suffix.lower()
    backup = "source" + suffix + ".bak"
    names = (backup, "elements.local.txt", "group.local.json", "before.local.json")
    active_export = None
    for target in prior_folders(card["key"]):
        if chosen is not None and target != chosen:
            continue
        try:
            log_path = target / "review.local.json"
            if (log_path.stat().st_size > 128_000 or
                    any((target / n).is_symlink() for n in (*names, log_path.name))):
                continue
            log = json.loads(log_path.read_bytes())
            if (log.get("schema") != "uzel.list-review.v1" or log["scope"] != "active_member_list_only"
                    or log["native_project_written"] is not False or log["group"] != card["key"]
                    or log["backup"] != backup or log["add"] != card["add"] or log["retired"] != card["retired"]
                    or log["files"][backup] != log["source_sha256"]):
                continue
            if log["source_sha256"] != source.digest:
                if mesh.meta.get("adapter") != "SCAD++ JScript v2":
                    continue
                if abs((target / backup).stat().st_size - source.path.stat().st_size) > 2048:
                    continue
                if active_export is None:
                    active_export = export_content(source.path)
                if export_content(target / backup) != active_export:
                    continue
            if any(file_digest(target / n) != log["files"][n] for n in names):
                continue
            if any((target / n).stat().st_size > card["after"] * 64 + 65536 for n in names[1:]):
                continue
            original = json.loads((target / "before.local.json").read_bytes())
            raw = mesh.tables[f"group_elem/{card['key']}"]["ids"]
            if original != {"group": card["key"], "raw": raw, "active": before, "inactive": card["retired"]}:
                continue
            verification = verify_copy(target, mesh, card, before, after)
            if verification != log["checks"]:
                continue
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OSError):
            continue
        source.verify()
        return {"directory": str(target), "backup": backup, "checks": verification, "can_open": os.name == "nt",
                "native_project_written": False, "reopened": True}
    raise ValueError("Нет проверенной копии для этого снимка. Список или исходные данные изменились.")
