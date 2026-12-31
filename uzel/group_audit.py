"""Verify proposed group coverage against two trusted SPRs and an optional editor snapshot."""
import argparse
import json
from pathlib import Path

from .compare import compare_meshes
from .groups import (_identity, active_list, caption, fingerprint, group_rows,
                     plane_ids, proposals, save_proof)
from .model import read
from .patterns import assignment_audit, split_examples
from .revision import differences, write_json
from .scad21 import read_spr, sha256


def assess(before, after):
    """Match the original perimeter, validate coverage and distinguish membership from loads."""
    edits, _ = differences(before, after)
    splits = split_examples(before, after, edits)
    audit = assignment_audit(before, after, splits)
    records, proofs = [], {}
    for card in proposals(after):
        key = f"group_elem/{card['key']}"
        previous, current = before.tables.get(key), after.tables[key]
        active, target = active_list(after, card)
        original = set(previous["ids"]) if previous else set()
        matching = [p for p in splits if p["old_element"] in card["retired"]]
        expected = set(card["add"])
        plane = plane_ids(before, (card["rigidity"], card["z_m"]))
        expected_children = {k for p in matching for k in p["new_elements"]}
        tests = {
            "same_group": bool(previous and previous["attrs"] == current["attrs"]),
            "previous_group_covers_entire_plane": bool(original and original == plane
                                                      and len(original) == len(previous["ids"])),
            "same_active_remainder": bool(set(active) == original - set(card["retired"])),
            "all_parents_replaced": (len(matching) == len(card["retired"]) and
                                     {p["old_element"] for p in matching} == set(card["retired"])),
            "children_exactly_cover_gap": (expected_children == expected and
                {p["center"]: sorted(p["new_elements"]) for p in matching}
                == {p["center"]: p["ids"] for p in card["patches"]}),
            "all_perimeters_and_orientations_match": bool(matching and
                all(p["same_perimeter_edges"] and p["same_orientation"] for p in matching)),
            "target_covers_entire_plane": set(target) == plane_ids(after, (card["rigidity"], card["z_m"])),
        }
        force_rows = [r for r in audit["transfers"] if r["old_element"] in card["retired"]
                      and r["table"].startswith(("Load/", "LoadGroup/"))]
        transferred = all(not r["absent_children"] and r["attrs_unchanged"] for r in force_rows)
        companions = []
        for name, row in after.tables.items():
            if name != key and row["domain"] == "element" and len(row["ids"]) >= len(expected):
                ids = set(row["ids"])
                if expected <= ids:
                    companions.append({"table": name, "exact_active_match":
                                       {n for n in ids if after.eindex.get(n) >= 0} == set(target)})
        ok = all(tests.values())
        sentences = []
        if ok:
            sentences.append(f"В ранней версии в группе были все {len(plane):,} КЭ этой сетки.".replace(",", " "))
            sentences.append(f"Разбиений на четыре треугольника по двум SPR — {len(matching)}. "
                             "Порядок узлов контура, ориентация и номера жёсткостей совпали.")
            exact = [r["table"] for r in companions if r["exact_active_match"]]
            if exact:
                labels = {"rigid": "Жёсткость", "concrete": "Группа армирования"}
                sources = [labels[k] + " № " + n for k, n in (s.split("/") for s in exact
                           if s.startswith(("rigid/", "concrete/"))) if k in labels]
                if sources:
                    sentences.append("В сохранённой схеме тот же активный состав имеют " +
                                     " и ".join(s.lower() for s in sources) + ".")
            if force_rows:
                text = (f"Проверено списков нагрузок в двух SPR — {len({r['table'] for r in force_rows})}. "
                        + ("Все ожидаемые дочерние КЭ присутствуют. Считанные параметры записей совпали."
                           if transferred else "Найдены различия. Проверьте перенос нагрузок."))
                sentences.append(text)
            proofs[str(card["key"])] = {"identity": _identity(card), "sentences": sentences,
                                       "caption": caption(current),
                                       "parents": {str(p["center"]): p["old_element"] for p in matching}}
        records.append({"group": card["key"], "name": caption(current), "tests": tests,
                        "verdict": "include_if_group_tracks_whole_plane" if ok else "insufficient_evidence",
                        "active_old": len(original), "diff": _identity(card), "parent_to_children": [
                            {"parent": r["old_element"], "children": r["new_elements"],
                             "center": r["center"], "area_residual_m2": r["area_residual_m2"]} for r in matching],
                        "covered_area_m2": card["area_m2"], "companions": companions,
                        "load_transfers": force_rows, "reasons": sentences, "human_confirmation_required": True})
    return records, proofs


def verify_pair(before_path, after_path, snapshot=None, *, link=False, folder=None):
    before_path, after_path = Path(before_path), Path(after_path)
    if before_path.suffix.lower() != ".spr" or after_path.suffix.lower() != ".spr":
        raise ValueError("Для сверки выберите две сохранённые версии SPR.")
    left, right = read_spr(before_path, inventory=True), read_spr(after_path, inventory=True)
    if any(m.meta.get("messages") or m.meta.get("diagnostic") for m in (left, right)):
        raise ValueError("Для сверки необходимы две схемы, прочитанные без предупреждений SCAD API.")
    if left.digest == right.digest:
        raise ValueError("Укажите две различные версии проекта.")
    records, proofs = assess(left, right)
    live = None
    if snapshot:
        snapshot = Path(snapshot)
        digest = sha256(snapshot)
        editor = read(snapshot)
        if editor.meta.get("adapter") != "SCAD++ JScript v2" or not hasattr(editor, "tables"):
            raise ValueError("Нужен снимок со списками групп с обновлённой кнопки «Узел».")
        live = compare_meshes(editor, right)
        live["group_lists_identical"] = fingerprint(editor) == fingerprint(right)
        live["group_count"] = sum(1 for _ in group_rows(editor))
        live["sha256"] = digest
        if not (live["matches"] and live["group_lists_identical"] and sha256(snapshot) == digest):
            raise ValueError("Состав групп или геометрия открытой схемы отличаются от второго SPR.")
    if sha256(before_path) != left.digest or sha256(after_path) != right.digest:
        raise ValueError("Исходные файлы изменились во время проверки.")
    if link and proofs:
        save_proof(right, proofs, folder)
    return {"schema": "uzel.group-audit.v1", "before_sha256": left.digest, "after_sha256": right.digest,
            "editor_check": live, "groups": records, "project_written": False,
            "solver_run": False, "resultant_verified": False, "linked": bool(link and proofs)}


def main():
    parser = argparse.ArgumentParser(description="Сверить состав групп КЭ с ранней версией SCAD++")
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--link", action="store_true", help="Добавить локальное пояснение к совпадающей схеме")
    args = parser.parse_args()
    try:
        if not args.out.name.endswith(".local.json") or args.out.exists():
            raise ValueError("Укажите новый локальный файл с окончанием .local.json.")
        results = verify_pair(args.before, args.after, args.snapshot, link=args.link)
        write_json(args.out, results)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Групп для проверки — {len(results['groups'])}. Отчёт сохранён локально.")


if __name__ == "__main__":
    main()
