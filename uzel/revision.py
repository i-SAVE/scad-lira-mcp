"""Stable-ID comparison of SCAD snapshots and exact offline replay of measured changes.

There are no SCAD setters here. Replay reads two meshes and a patch stream, without
mutating either mesh. This validates the exported evidence, not a structural design.
"""
from collections import Counter
import json
import math
from pathlib import Path

from .mesh import MAX_OBJECTS

EPS_METRES = 1e-9
DOMAINS = ("node", "element", "table")


def write_json(path, obj):
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.write("\n")


def write_lines(path, rows):
    count = 0
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        for record in rows:
            f.write(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
            count += 1
    return count


def read_lines(path):
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def runs(ids):
    """Inclusive runs in input order. Even duplicate targets are retained."""
    result = []
    for n in ids:
        if result and result[-1][1] + 1 == n:
            result[-1][1] = n
        else:
            result.append([n, n])
    return result


def pack(row):
    if row is None:
        return None
    return {"attrs": row["attrs"], "domain": row["domain"], "runs": runs(row["ids"])}


def unpack(row):
    if row is None:
        return None
    ids = []
    for lo, hi in row["runs"]:
        if (type(lo) is not int or type(hi) is not int or not 0 <= lo <= hi <= 0xffffffff
                or len(ids) + hi - lo + 1 > MAX_OBJECTS):
            raise ValueError("Повреждён диапазон номеров в наборе правок.")
        ids.extend(range(lo, hi + 1))
    return {"attrs": row["attrs"], "domain": row["domain"], "ids": ids}


def validate_sources(a, b):
    for mesh in (a, b):
        meta = mesh.meta
        if (not mesh.nid or not mesh.eid or meta.get("source") != "SCAD++" or meta.get("messages")
                or meta.get("diagnostic") or meta.get("units") != "m"):
            raise ValueError("Нужны две непустые модели SCAD++ в метрах без сообщений API.")
        if mesh.nindex.positions is not None or mesh.eindex.positions is not None:
            raise ValueError("Для сравнения нужны упорядоченные номера объектов SCAD++.")
        units = mesh.tables["units/geometry"]["attrs"]
        if units["coefficient"] != 1:
            raise ValueError("Для этого сравнения размерность координат должна быть в метрах.")
    if (a.meta.get("system") != b.meta.get("system") or
            any(a.tables[k] != b.tables.get(k) for k in a.tables if k.startswith("units/"))):
        raise ValueError("Не совпадают единицы или тип системы. Автоматическая разметка остановлена.")


def _records(mesh, kind):
    if kind == "node":
        return zip(mesh.nid, mesh.nodes)
    if kind == "element":
        return zip(mesh.eid, mesh.elements)
    return ((k, mesh.tables[k]) for k in sorted(mesh.tables))


def pairs(a, b, kind):
    left, right = _records(a, kind), _records(b, kind)
    old, new = next(left, None), next(right, None)
    while old is not None or new is not None:
        if new is None or (old is not None and old[0] < new[0]):
            yield old[0], old[1], None
            old = next(left, None)
        elif old is None or new[0] < old[0]:
            yield new[0], None, new[1]
            new = next(right, None)
        else:
            yield old[0], old[1], new[1]
            old, new = next(left, None), next(right, None)


def _action(kind, key, old, new):
    if not old or not new:
        return ("add_" if new else "remove_") + kind
    if kind == "node":
        if old["xyz"] == new["xyz"]:
            return "change_restraint"
        if old["bound"] != new["bound"]:
            return "move_and_change_restraint"
        if math.dist(old["xyz"], new["xyz"]) <= EPS_METRES:
            return "numeric_delta"
        return "move_node"
    if kind == "element":
        return "change_element"
    if key.startswith("rigid/") and old["attrs"] != new["attrs"]:
        return "change_rigidity_definition"
    if old["attrs"] == new["attrs"] and old["domain"] == new["domain"]:
        return "change_targets"
    return "change_table"


def differences(a, b):
    """Return all deltas including machine-precision differences, before learning filters."""
    validate_sources(a, b)
    rows, counts = [], {}
    moved, anchored = {}, Counter()
    for kind in DOMAINS:
        stats = Counter(common_equal=0, added=0, removed=0, changed=0)
        for key, old, new in pairs(a, b, kind):
            if old == new:
                stats["common_equal"] += 1
                if kind == "element":
                    for n in old["nodes"]:
                        if n in moved:
                            anchored[n] += 1
                continue
            stats["added" if old is None else "removed" if new is None else "changed"] += 1
            action = _action(kind, key, old, new)
            row = {"id": f"{kind}/{key}", "object": kind, "key": key, "action": action,
                   "before": pack(old) if kind == "table" else old,
                   "after": pack(new) if kind == "table" else new,
                   "evidence": "measured", "intent": "unconfirmed", "auto_apply": False}
            if kind == "node" and old and new and old["xyz"] != new["xyz"]:
                delta = [y - x for x, y in zip(old["xyz"], new["xyz"])]
                row.update(delta_m=delta, distance_mm=math.hypot(*delta) * 1000)
                moved[key] = row
            rows.append(row)
        counts[kind] = dict(stats)
    for n, item in moved.items():
        item.update(unchanged_incident_elements=anchored[n],
                    match="stable_incidence" if anchored[n] else "check_numbering")
    counts["matched_moves"] = sum(bool(anchored[n]) for n in moved)
    counts["unanchored_moves"] = len(moved) - counts["matched_moves"]
    counts["actions"] = dict(Counter(r["action"] for r in rows))
    return rows, counts


def verify_replay(a, b, path):
    """Compare every reconstructed row with version B, including unchanged rows and assignment order."""
    pending = {kind: {} for kind in DOMAINS}
    for row in read_lines(path):
        kind, key = row["object"], row["key"]
        if (kind not in pending or key in pending[kind] or row["id"] != f"{kind}/{key}"
                or row["before"] == row["after"] or row.get("auto_apply") is not False):
            raise ValueError("Повторная или противоречивая запись в датасете.")
        pending[kind][key] = row
    totals = {}
    for kind in DOMAINS:
        compared = used = 0
        for key, current, expected in pairs(a, b, kind):
            delta = pending[kind].pop(key, None)
            if delta is not None:
                old, new = delta["before"], delta["after"]
                if kind == "table":
                    old, new = unpack(old), unpack(new)
                if old != current or new != expected or _action(kind, key, old, new) != delta["action"]:
                    raise ValueError(f"Состояния или операция не совпали для {kind}/{key}.")
                current = new
                used += 1
            if current != expected:
                raise ValueError(f"Итог воспроизведения не совпал для {kind}/{key}.")
            compared += int(expected is not None)
        if pending[kind]:
            raise ValueError("Датасет ссылается на отсутствующий объект.")
        totals[kind] = {"verified": compared, "applied_in_memory": used}
    return {"match": True, "scope": "active_geometry_and_extracted_tables", "by_object": totals,
            "project_written": False, "solver_run": False, "resultant_verified": False}
