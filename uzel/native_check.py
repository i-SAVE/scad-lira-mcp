"""Independent, read-only verification of a single reviewed SCAD group edit.

Force vectors are comparative integrals in the SDK input sign convention.
They are not structural analysis, reactions, or dynamic response.
"""
from array import array
from collections import Counter
import hashlib
import json
import math
import struct

from .checks import Review
from .groups import active_list, group_rows, plane_ids, proposals
from .patterns import PERIMETER, point
from .scad21 import VERSION


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_native(mesh):
    meta = mesh.meta
    require(meta.get("api_version") == meta.get("executable_version") == VERSION
            and meta.get("schema") == 1 and meta.get("source") == "SCAD++"
            and meta.get("read_code") == meta.get("last_error") == meta.get("messages") == 0
            and not meta.get("diagnostic") and "counts/1" in getattr(mesh, "tables", {}),
            "Нужны полные таблицы SPR без ошибок ScadAPI 21.1.9.7.")
    counts = mesh.tables["counts/1"]["attrs"]
    require(counts["Load"] == meta["load_cases"] and counts["Rigid"] == meta["rigidities"]
            and counts["GroupElem"] == sum(1 for _ in group_rows(mesh))
            and counts["Rigid"] == sum(k.startswith("rigid/") for k in mesh.tables),
            "Неполная ведомость проекта SCAD++.")
    require(not any(counts.get(k) for k in ("Insert", "Block", "LoadGroup", "UnificationRsu",
                                              "ArmElemRod", "ArmElemPlate", "Steel")),
            "Есть таблицы вне области проверки. Доступен только список КЭ.")


def validate_card(mesh, card):
    """Re-derive the exact delta from trusted input, never a browser member list."""
    check_native(mesh)
    match = next((p for p in proposals(mesh) if p["key"] == card["key"]), None)
    keys = ("before", "after", "add", "raw", "retired", "z_m", "rigidity")
    require(match and all(match[k] == card[k] for k in keys),
            "Карточка больше не соответствует проекту. Обновите схему.")
    # The 21.1 editor needs a native SAFEARRAY. It must include every retained
    # inactive reference as well as the approved active members, with no extras.
    raw = mesh.tables[f"group_elem/{card['key']}"]["ids"]
    section = mesh.tables.get(f"rigid/{card['rigidity']}")
    require(section and sorted(section["ids"]) == sorted(raw + card["add"]),
            "Список КЭ жёсткости не совпадает с полным составом группы. Доступен только список КЭ.")
    _, projected = active_list(mesh, card)
    require(projected == sorted(plane_ids(mesh, (card["rigidity"], card["z_m"]))),
            "Не совпадает состав перекрытия.")


def _cross_length(u, v):
    x, y, z = u
    a, b, c = v
    return math.hypot(y*c-z*b, z*a-x*c, x*b-y*a)


def _diff(p, q):
    return p[0]-q[0], p[1]-q[1], p[2]-q[2]


def _measure(coords):
    a, b, *rest = coords
    if not rest:
        return math.dist(a, b)
    c = rest[0]
    area = _cross_length(_diff(b, a), _diff(c, a))
    if len(rest) == 2:
        d = rest[1]
        area += _cross_length(_diff(c, d), _diff(b, d))
    return area / 2


def _pressure(coords, values):
    """Integrate nodal intensities on a T3 or bilinear Q4 (SDK order 00,10,01,11)."""
    require(len(coords) == len(values) in (3, 4), "Неизвестный формат переменной нагрузки.")
    if len(coords) == 3:
        return _measure(coords) * math.fsum(values) / 3
    a, b, c, d = coords
    ab, ac, cd, bd = _diff(b, a), _diff(c, a), _diff(d, c), _diff(d, b)
    samples = (.5 - .5/math.sqrt(3), .5 + .5/math.sqrt(3))
    total = 0.
    for r in samples:
        for s in samples:
            dr = tuple((1-s)*x + s*y for x, y in zip(ab, cd))
            ds = tuple((1-r)*x + r*y for x, y in zip(ac, bd))
            value = ((1-s)*((1-r)*values[0] + r*values[1])
                     + s*((1-r)*values[2] + r*values[3]))
            total += _cross_length(dr, ds)*value/4
    return total


def _weight(mesh, rigid, typ):
    """Weight per metre or square metre, for explicit S0 and GE sections only."""
    tokens = mesh.tables[f"rigid/{rigid}"]["attrs"]["text"].upper().split()
    require(len(tokens) >= 6 and "RO" in tokens and tokens.index("RO")+1 < len(tokens)
            and ((typ == 5 and tokens[0] == "S0") or (typ in PERIMETER and tokens[0] == "GE")),
            "Неизвестное сечение для проверки собственного веса.")
    dims = [float(tokens[3]), float(tokens[tokens.index("RO")+1])]
    if typ == 5:
        dims.append(float(tokens[2]))
    require(all(math.isfinite(x) and x > 0 for x in dims), "Неверные параметры собственного веса.")
    return math.prod(dims)


def load_balance(mesh):
    """Audit signed static assignments. Include inactive references in the digest.

    Kind numbers come from ApiForceType in ScadStructHelpAPI.hxx. A line load's first
    two numbers are local node positions, not intensities. Dynamic response is out of scope.
    """
    check_native(mesh)
    cases = [{"case": i, "records": 0, "node_records": 0, "element_records": 0,
              "active": 0, "inactive": 0,
              "positive": 0, "negative": 0, "zero": 0, "terms": [[], [], []]}
             for i in range(1, mesh.meta["load_cases"]+1)]
    factors, kinds = {}, Counter()
    measures = array("d", [0.]) * len(mesh.eid)
    signature = hashlib.sha256()
    for key, row in mesh.tables.items():
        if not key.startswith(("Load/", "LoadGroup/")):
            continue
        _, case, target, _ = key.split("/")
        require(0 < int(case) <= len(cases), "Неизвестный номер загружения.")
        line = cases[int(case)-1]
        attrs, ids = row["attrs"], row["ids"]
        kind, direction, values = attrs["kind"], attrs["direction"], attrs["values"]
        require(row["domain"] == {"Node": "node", "Elem": "element"}.get(target)
                and 1 <= direction <= 3 and all(math.isfinite(v) for v in values) and (
            (target == "Node" and kind == 0 and len(values) == 1) or
            (target == "Elem" and ((kind in (16, 96) and len(values) == 1)
                                  or (kind == 19 and len(values) == 3)
                                  or (kind == 17 and len(values) in (3, 4))))),
            f"Нагрузка {key} вида {kind} вне области проверки равнодействующих.")
        signature.update(json.dumps([key, kind, direction, row["domain"], len(values), len(ids)]).encode())
        signature.update(struct.pack(f"<{len(values)}d", *values))
        signature.update(array("I", ids).tobytes())
        kinds[str(kind)] += 1
        line["records"] += 1
        line[row["domain"] + "_records"] += 1
        for v in values[2:] if kind == 19 else values:
            line["positive" if v > 0 else "negative" if v < 0 else "zero"] += 1
        amounts = []
        for n in ids:
            if target == "Node":
                require(mesh.nindex.get(n) >= 0, "Нагрузка назначена отсутствующему узлу.")
                amounts.append(values[0])
                continue
            i = mesh.eindex.get(n)
            if i < 0:
                require(0 < n <= mesh.meta["raw_elements"], "Ссылка нагрузки вне схемы.")
                line["inactive"] += 1
                continue
            typ = mesh.types[i]
            require(typ in PERIMETER or (kind == 96 and typ == 5), "Неизвестный тип нагруженного КЭ.")
            if kind in (17, 19) or not measures[i]:
                coords = [point(mesh, node) for node in mesh.incidence(i)]
                require(len(coords) == (2 if typ == 5 else len(PERIMETER[typ])),
                        "Неизвестная топология нагруженного КЭ.")
                if not measures[i]:
                    measures[i] = _measure(coords)
                    require(measures[i] > 0, "Вырожденный нагруженный КЭ.")
            if kind == 17:
                amounts.append(_pressure(coords, values))
            elif kind == 19:
                a, b, q = values
                require(a != b and all(1 <= j <= len(coords) and int(j) == j for j in (a, b)),
                        "Непонятная нумерация концов линейной нагрузки.")
                amounts.append(q * math.dist(coords[int(a)-1], coords[int(b)-1]))
            else:
                amount = values[0] * measures[i]
                if kind == 96:
                    section = (mesh.rigid[i], typ)
                    if section not in factors:
                        factors[section] = _weight(mesh, *section)
                    amount *= factors[section]
                amounts.append(amount)
        line["active"] += len(amounts)
        line["terms"][direction-1].append(math.fsum(amounts))
    for line in cases:
        vector = [math.fsum(terms) for terms in line.pop("terms")]
        require(all(map(math.isfinite, vector)), "Недопустимая равнодействующая.")
        line["xyz"] = vector if line["records"] else None
    return {"record_sha256": signature.hexdigest(), "records": sum(kinds.values()),
            "kinds": dict(sorted(kinds.items())), "cases": cases,
            "active_assignments": sum(row["active"] for row in cases),
            "inactive_references": sum(row["inactive"] for row in cases),
            "dynamic_cases": mesh.tables["counts/1"]["attrs"]["LoadDyn"]}


def verify_change(before, after, card, baseline=None):
    """Require the approved group addition to be the only observed native change."""
    validate_card(before, card)
    check_native(after)
    if baseline is None:
        baseline = load_balance(before)
    for k in ("schema", "system", "raw_nodes", "raw_elements", "rigidities", "load_cases"):
        require(before.meta[k] == after.meta[k], f"Изменились параметры схемы ({k}).")
    for name in before.COLUMNS:
        require(memoryview(getattr(before, name)).cast("B") == memoryview(getattr(after, name)).cast("B"),
                f"Изменились данные узлов или КЭ ({name}).")
    require(before.tables.keys() == after.tables.keys(), "Изменился набор записей проекта.")
    key = f"group_elem/{card['key']}"
    for name, old in before.tables.items():
        if name != key:
            require(old == after.tables[name], f"Постороннее изменение в таблице {name}.")
    old, new = before.tables[key], after.tables[key]
    require(old.keys() == new.keys() and old["attrs"] == new["attrs"] and old["domain"] == new["domain"],
            "Изменились имя или тип группы.")
    active, projected = active_list(before, card)
    actual = new["ids"]
    require(len(actual) == len(set(actual)) and sorted(actual) == sorted(old["ids"] + card["add"])
            and sorted(n for n in actual if after.eindex.get(n) >= 0) == projected
            and sorted(set(actual) - set(old["ids"])) == card["add"],
            "В составе группы обнаружено отклонение от карточки.")
    balance = load_balance(after)
    require(balance == baseline, "Не совпали записи, знаки или контрольные равнодействующие.")
    review = Review(after)
    require(not review.diagnostic and review.coverage["complete"], "Повторная проверка схемы не завершена.")
    remaining = proposals(after, review.links)
    require(all(c["key"] != card["key"] for c in remaining), "После сохранения осталось то же замечание.")
    return {"group": card["key"], "added": card["add"], "removed": [],
            "raw_before": len(old["ids"]), "raw_after": len(actual),
            "active_before": len(active), "active_after": len(projected),
            "inactive_preserved": card["retired"], "unchanged_tables": len(before.tables)-1,
            "other_groups": sum(1 for _ in group_rows(after))-1, "readback_matches": True,
            "load_signs_verified": True, "load_resultant_verified": True,
            "balance": balance, "review": review.summary(), "remaining_proposals": len(remaining),
            "solver_run": False}
