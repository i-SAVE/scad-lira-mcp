"""Read a completed SCAD JScript snapshot without building a second JSON object graph."""
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import tempfile
import time

from .checks import Review
from .mesh import Mesh, check_counts, number
from .stream import Cursor

PREFIX = b'{"format":"uzel.scad.v2",'
MAX_BRIDGE_BYTES = 512 * 1024**2
FIELDS = ("format", "units", "source", "selection", "raw_nodes", "raw_elements",
          "load_cases", "nodes", "elements", "completed")
GROUP_FIELDS = (*FIELDS[:-1], "groups", "completed")


def _read_groups(rows):
    """Unpack inclusive ranges without losing inactive numbers, repeats or order."""
    groups, total = {}, 0
    for row in rows:
        if (not isinstance(row, dict) or number(row["id"]) != len(groups) + 1 or len(groups) >= 100_000
                or not isinstance(row["name"], str) or len(row["name"]) > 4096
                or not isinstance(row["runs"], list) or number(row["count"], 0) > 3_000_000):
            raise ValueError("Некорректная запись группы КЭ.")
        name = row["name"]
        name.encode("utf-8")
        ids = []
        total += row["count"]
        if total > 12_000_000:
            raise ValueError("Слишком много назначений в группах.")
        for ends in row["runs"]:
            if not isinstance(ends, list) or len(ends) != 2:
                raise ValueError("Недопустимый диапазон в группе КЭ.")
            low, high = map(number, ends)
            if not low <= high <= 3_000_000 or len(ids) + high - low + 1 > row["count"]:
                raise ValueError("Нарушена нумерация в группе КЭ.")
            ids.extend(range(low, high + 1))
        if len(ids) != row["count"]:
            raise ValueError("Неполный список группы КЭ.")
        groups[f"group_elem/{row['id']}"] = {"domain": "element", "attrs": {"name": name}, "ids": ids}
    return groups


def _parse(stream):
    mesh = Mesh("SCAD++", adapter="SCAD++ JScript v2")
    fields = {}
    seen = []
    for name, value in Cursor(stream).snapshot():
        seen.append(name)
        if tuple(seen) not in (FIELDS[:len(seen)], GROUP_FIELDS[:len(seen)]):
            raise ValueError("Нарушена структура снимка SCAD++. Обновите расширение.")
        if name == "nodes":
            check_counts(fields["raw_nodes"], fields["raw_elements"])
            for row in value:
                if not isinstance(row, dict) or not isinstance(row.get("xyz"), list) or len(row["xyz"]) != 3:
                    raise ValueError("Некорректная запись узла SCAD++.")
                key = number(row["id"])
                if (mesh.nid and key <= mesh.nid[-1]) or key > fields["raw_nodes"]:
                    raise ValueError("Нарушена нумерация узлов SCAD++.")
                mesh.add_node(key, *row["xyz"], bound=number(row["bound"], 0))
        elif name == "elements":
            for row in value:
                if not isinstance(row, dict) or not isinstance(row.get("nodes"), list):
                    raise ValueError("Некорректная запись элемента SCAD++.")
                key = number(row["id"])
                if (mesh.eid and key <= mesh.eid[-1]) or key > fields["raw_elements"]:
                    raise ValueError("Нарушена нумерация элементов SCAD++.")
                mesh.add_element(key, row["type"], number(row["rigidity"], 0), row["nodes"])
        elif name == "groups":
            mesh.tables = _read_groups(value)
        else:
            fields[name] = value

    if (tuple(seen) not in (FIELDS, GROUP_FIELDS) or fields["format"] != "uzel.scad.v2"
            or fields["units"] != "m" or fields["source"] != "SCAD++"):
        raise ValueError("Не получен полный снимок SCAD++ в метрах.")
    footer = fields["completed"]
    if (not isinstance(footer, dict) or number(footer["nodes"], 0) != len(mesh.nid)
            or number(footer["elements"], 0) != len(mesh.eid)):
        raise ValueError("Количество записей не совпало с итогом экспорта. Повторите экспорт.")
    stamp = footer["started_ms"]
    if type(stamp) is not int or not 1 <= stamp < 2**53:
        raise ValueError("Некорректное время начала экспорта SCAD++.")
    if "groups" in seen:
        if number(footer["groups"], 0) != len(mesh.tables):
            raise ValueError("Число групп не совпало с итогом экспорта.")
        mesh.meta["group_count"] = len(mesh.tables)
    elif footer.get("groups") is not None:
        raise ValueError("Отсутствует таблица групп КЭ.")
    elif "groups" in footer:
        mesh.meta["notes"] = ["Состав групп КЭ недоступен. Проверьте проект через ScadAPI."]
    if "loading" in footer:
        raw = footer["loading"]
        if not isinstance(raw, str) or not raw.isascii() or len(raw) > 500_000:
            raise ValueError("Повреждена контрольная запись загружений.")
        mesh.meta["editor_loading_sha256"] = hashlib.sha256(raw.encode("ascii")).hexdigest()
    if "groups_ms" in footer:
        mesh.meta["groups_ms"] = number(footer["groups_ms"], 0)
    mesh.meta.update(raw_nodes=fields["raw_nodes"], raw_elements=fields["raw_elements"],
                     load_cases=number(fields["load_cases"], 0), started_ms=stamp,
                     nodes_ms=number(footer["nodes_ms"], 0), elements_ms=number(footer["elements_ms"], 0))
    mesh.finish()
    for name, index in (("nodes", mesh.nindex), ("elements", mesh.eindex)):
        keys = fields["selection"][name]
        mesh.meta["selection"][name] = list(dict.fromkeys(i for i in keys if index.get(i) >= 0))
    return mesh


def read_snapshot(path):
    try:
        with path.open("rb") as source:
            if os.fstat(source.fileno()).st_size > MAX_BRIDGE_BYTES:
                raise ValueError("Снимок расширения SCAD++ превышает 512 МиБ.")
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            source.seek(0)
            with io.TextIOWrapper(source, encoding="ascii") as stream:
                mesh = _parse(stream)
            mesh.digest = digest
            return mesh
    except (KeyError, TypeError, RecursionError, UnicodeError, OverflowError) as exc:
        raise ValueError("Передача SCAD++ прервана или повреждена. Повторите экспорт.") from exc


def receipt_path(path):
    return path.with_name("last-run.json")


def matching_metrics(path, review):
    """Expose only timing numbers from the matching local export, never a path or arbitrary JSON."""
    meta = review.mesh.meta
    if path.name != "snapshot.json" or "started_ms" not in meta:
        return None
    try:
        with receipt_path(path).open("rb") as f:
            data = json.loads(f.read(8192))
        if (not isinstance(data, dict) or data.get("format") != "uzel.scad.v2"
                or data.get("started_ms") != meta["started_ms"] or data.get("bytes") != path.stat().st_size
                or data.get("nodes") != len(review.nodes) or data.get("elements") != len(review.elements)):
            return None
        keys = ("started_ms", "nodes_ms", "elements_ms", "export_ms", "launch_ms", "parse_ms",
                "check_ms", "through_check_ms")
        if any(type(data.get(k)) not in (int, float) or not math.isfinite(data[k]) or data[k] < 0 for k in keys):
            return None
        result = {key: data[key] for key in keys}
        if ("group_count" in meta and data.get("groups") == meta["group_count"]
                and data.get("groups_ms") == meta.get("groups_ms") and type(data.get("groups_ms")) is int):
            result["groups_ms"] = data["groups_ms"]
        return result
    except (OSError, ValueError, OverflowError, RecursionError):
        return None


def _replace(source, destination):
    # On Windows, a concurrent reader may still have the previous file open.
    deadline = time.monotonic() + 15
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)


def _write_receipt(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as out:
        temp = Path(out.name)
        json.dump(data, out, ensure_ascii=False, indent=2)
    try:
        _replace(temp, receipt_path(path))
    finally:
        temp.unlink(missing_ok=True)


def elapsed(start):
    return round((time.perf_counter() - start) * 1000, 2)


def receive(incoming, *, closed_ms=None, entered_ms=None):
    """Publish only after a full parse and scan. Never use a destination from a web request."""
    from .model import MAX_BYTES, live_path, parse
    temp = incoming.resolve()
    normal, test = live_path(), live_path(test=True)
    by_folder = {p.parent.resolve(): p for p in (normal, test)}
    if (temp.parent not in by_folder or temp.suffix.lower() != ".tmp" or incoming.is_symlink()
            or temp.parent != incoming.absolute().parent.resolve()):
        raise ValueError("Ожидался временный файл расширения SCAD++ в локальном каталоге «Узел».")
    path = by_folder[temp.parent]
    entered_ms = entered_ms if entered_ms is not None else time.time_ns() // 1_000_000
    start = time.perf_counter()
    try:
        size = temp.stat().st_size
        with temp.open("rb") as f:
            v2 = f.read(len(PREFIX)) == PREFIX
            if not v2:
                if closed_ms is not None:
                    raise ValueError("Повреждён заголовок или неизвестна версия снимка SCAD++.")
                f.seek(0)
                data = parse(f.read(MAX_BYTES + 1), ".json")
                if data["source"] != "SCAD++":
                    raise ValueError("Недопустимый источник снимка.")
        if v2:
            data = read_snapshot(temp)
        parsed = elapsed(start)
        checked_at = time.perf_counter()
        review = Review(data)
        checked = elapsed(checked_at)
        meta = review.mesh.meta
        started = meta.get("started_ms")
        duration = None
        if started and closed_ms is not None:
            duration = closed_ms - started
            if duration < meta["nodes_ms"] + meta["elements_ms"] or closed_ms > entered_ms + 1000:
                raise ValueError("Часы Windows изменились при передаче. Повторите замер.")
        summary = review.summary()
        metrics = {
            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "format": "uzel.scad.v2" if v2 else "legacy", "bytes": size, "started_ms": started,
            "nodes_ms": meta.get("nodes_ms"), "elements_ms": meta.get("elements_ms"), "export_ms": duration,
            "groups_ms": meta.get("groups_ms"), "groups": meta.get("group_count"),
            "launch_ms": max(0, entered_ms - closed_ms) if closed_ms is not None else None,
            "parse_ms": parsed, "check_ms": checked,
            "through_check_ms": time.time_ns() // 1_000_000 - started if duration is not None else None,
            **{name: summary[name] for name in ("raw_nodes", "raw_elements", "nodes", "elements",
                                                 "selected", "load_cases", "status", "issue_count", "coverage")},
        }
        # The source and target share a volume. Readers can observe only a whole generation.
        _replace(temp, path)
        _write_receipt(path, metrics)
        if path == test:
            (normal.parent / "bridge-test.once").unlink(missing_ok=True)
        return path, review, metrics
    finally:
        temp.unlink(missing_ok=True)
