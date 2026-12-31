"""Convert measured deltas to reviewable cases without assuming that a change fixed a defect."""
from collections import Counter
from statistics import median

from .handbook import HANDBOOK
from .revision import EPS_METRES


def movement(rows):
    exact = [r for r in rows if "delta_m" in r]
    meaningful = [r for r in exact if r["distance_mm"] > EPS_METRES * 1000]
    distances = [r["distance_mm"] for r in meaningful]
    return {"changed": len(exact), "over_epsilon": len(meaningful), "epsilon_m": EPS_METRES,
            "numeric_only": len(exact) - len(meaningful),
            "without_topological_anchor": sum(r["match"] == "check_numbering" for r in meaningful),
            "delta_z_nonzero": sum(r["delta_m"][2] != 0 for r in exact),
            "layers_before_m": dict(Counter(r["before"]["xyz"][2] for r in meaningful)),
            "bound_changed": sum(r["before"]["bound"] != r["after"]["bound"] for r in rows
                                 if r["object"] == "node" and r["before"] and r["after"]),
            "median_mm": median(distances) if distances else None, "max_mm": max(distances, default=None),
            "over_100mm": sum(d > 100 for d in distances)}


def _item(key, code, sources, observation, **values):
    rule = HANDBOOK[code]
    return dict(id=key, rule=code, sources=sources, observation=observation, evidence=values,
                check=rule["check"], action=rule["action"], verify=rule["verify"],
                intent="unconfirmed", label="review_required", auto_apply=False)


def examples(a, b, edits, summary, splits, springs, chains, audit):
    moves = summary["movement"]
    if moves["over_epsilon"]:
        yield _item("mesh/coordinates", "mesh_smoothing", ["edits.jsonl", "plates.jsonl"],
                    "Сопоставлены координаты по номерам узлов. Назначение правок не следует из координат.",
                    movements=moves, plate_scope=summary["plate_scope"])
    if moves["numeric_only"]:
        yield _item("mesh/noise", "numeric_delta", ["edits.jsonl"],
                    "Измерены малые различия. Оставлены для воспроизведения, исключены из целевых смещений.",
                    count=moves["numeric_only"], threshold_m=EPS_METRES)
    for split in splits:
        yield _item(split["id"], "plate_split", ["splits.jsonl", "edits.jsonl"],
                    "По четырём граничным рёбрам и общему внутреннему узлу найдена замена одного КЭ четырьмя.",
                    parent=split["old_element"], children=split["new_elements"], center=split["center"],
                    area_residual_m2=split["area_residual_m2"], center_at_corner_mean=split["center_at_corner_mean"])
    for row in springs:
        yield _item(row["id"], "spring_parameters", ["springs.jsonl", "support_chains.jsonl"],
                    "Изменились параметры определения SPRING. По этим полям нельзя установить причину.",
                    definition=row["rigidity"], affected_after=row["active_after"], fields=row["translation_fields"],
                    before=row["before_parameters"], after=row["after_parameters"],
                    after_over_before=row["after_over_before"], same_targets=row["same_targets"])
    if chains:
        yield _item("support/chains", "support_path", ["support_chains.jsonl"],
                    "Проверена связность КЭ через общие номера узлов. Физические свойства грунта не определялись.",
                    matched=len(chains), same=sum(r["same_endpoints_and_assignments"] for r in chains),
                    offsets_xy_after_mm={r["after"]["rod"]: r["offset_xy_after_mm"] for r in chains
                                         if r["after"] and r["offset_xy_after_mm"] > EPS_METRES * 1000},
                    changed_parameters=sum(r["changed_parameters"] for r in chains))
    for k in sorted({r["table"] for r in audit["transfers"] if r["absent_children"] or not r["attrs_unchanged"]}):
        rows = [r for r in audit["transfers"] if r["table"] == k]
        yield _item("transfer/" + k, "assignment_transfer", ["assignments.json"],
                    "После деления состав или свойства назначения требуют проверки инженером.",
                    table=k, caption=rows[0]["caption"], parents=[r["old_element"] for r in rows],
                    missing_children=sorted({n for r in rows for n in r["absent_children"]}))
    if audit["inactive_lists"]:
        yield _item("targets/inactive", "inactive_reference", ["assignments.json"],
                    "Сырые ссылки API сопоставлены с активными объектами. Поведение решателя не установлено.",
                    lists=len(audit["inactive_lists"]),
                    affected_keys=[r["id"] for r in audit["inactive_lists"]],
                    inactive_after=sum(len(r["inactive_after"]) for r in audit["inactive_lists"]))
    for row in edits:
        if row["object"] != "table" or not row["key"].startswith("concrete/"):
            continue
        key = row["key"]
        yield _item("design/" + key, "reinforcement_group", ["edits.jsonl", "assignments.json"],
                    "Сопоставлены принадлежность элементов и восемь начальных полей группы армирования.",
                    table=key, active_before=_enrolled(a, key), active_after=_enrolled(b, key))


def _enrolled(mesh, key):
    return sum(mesh.eindex.get(n) >= 0 for n in set(mesh.tables.get(key, {}).get("ids", [])))


def catalog(before, after, cases):
    items = []
    matches = Counter(r["rule"] for r in cases)
    for code, rule in HANDBOOK.items():
        if rule["scope"] == "single_snapshot":
            proof = {"before": before["counts"].get(code, 0), "after": after["counts"].get(code, 0),
                     "interpretation": "candidates_only", "verified_corrections": 0}
        else:
            proof = {"examples": matches[code], "interpretation": "comparison_only",
                     "verified_corrections": 0}
        items.append(dict(rule, evidence=proof))
    return {"version": 1, "rules": items, "auto_apply": False, "independent_projects": 1}
