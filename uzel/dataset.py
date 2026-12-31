"""Build a private, reproducible comparison for two trusted SPR files, entirely offline."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

from .cases import catalog, examples, movement
from .checks import Review
from .handbook import system_guidance
from .patterns import assignment_audit, plate_evidence, split_examples, spring_changes, support_chains
from .revision import differences, read_lines, verify_replay, write_json, write_lines
from .scad21 import read_spr, sha256


def _read_model(path):
    mesh = read_spr(path, inventory=True)
    metadata = {k: mesh.meta[k] for k in ("api_version", "system", "file_bytes")}
    units = {k.split("/")[1]: v["attrs"] for k, v in mesh.tables.items() if k.startswith("units/")}
    return mesh, dict(metadata, filename=path.name, sha256=mesh.digest, units=units)


def _summary(mesh):
    result = Review(mesh).summary()
    result.pop("check_seconds")
    return dict(result, inventory_counts=mesh.tables["counts/1"]["attrs"])


def _changes(rows, before, after):
    return {"total": len(rows),
            "unchanged_snapshot_rules": before["counts"] == after["counts"],
            "restraints_changed_in_common_nodes": sum(r["object"] == "node" and r["before"] is not None
                and r["after"] is not None and r["before"]["bound"] != r["after"]["bound"] for r in rows),
            "changed_tables": [r["key"] for r in rows if r["object"] == "table"]}


def measure(a, b, folder, provenance, note=None):
    """No client, prompt or network request is involved in dataset generation."""
    edits, counts = differences(a, b)
    before, after = _summary(a), _summary(b)
    summary = {"format": "uzel.revisions.v1", "sources": provenance,
               "before": before, "after": after, "counts": counts, "changes": _changes(edits, before, after),
               "movement": movement(edits), "user_context": note or None,
               "context_status": "user_recollection_not_a_verified_label" if note else "not_provided",
               "provenance": "one_project_two_versions", "verified_engineering_corrections": 0,
               "auto_apply": False, "limitations": [
                   "Сравнение по исходным номерам, без автоматического восстановления перенумерации.",
                   "Последовательность команд и причины изменений из двух файлов не восстанавливаются.",
                   "Перечни назначений сравниваются в исходном порядке по номерам списков API.",
                   "Для армирования сравниваются состав групп и первые восемь полей структуры.",
                   "Подбор, формы колебаний, динамические параметры и равнодействующие не проверены.",
                   "Пороговые показатели формы КЭ служат для описания выборки, не являются требованиями норм.",
                   "Все записи относятся к одной паре файлов. Не разбивайте её случайно на обучение и тест."]}
    edit_file = folder / "edits.jsonl"
    write_lines(edit_file, edits)
    summary["replay"] = verify_replay(a, b, edit_file)
    splits = split_examples(a, b, edits)
    springs = spring_changes(a, b)
    chains = support_chains(a, b, springs)
    plates, summary["plate_scope"] = plate_evidence(a, b, edits)
    audit = assignment_audit(a, b, splits)
    cases = list(examples(a, b, edits, summary, splits, springs, chains, audit))
    rules = catalog(before, after, cases)
    files = {"splits.jsonl": splits, "springs.jsonl": springs, "support_chains.jsonl": chains,
             "plates.jsonl": plates, "cases.jsonl": cases}
    summary["rows"] = {"edits.jsonl": len(edits)}
    for name, items in files.items():
        summary["rows"][name] = write_lines(folder / name, items)
    summary["case_counts"] = dict(Counter(case["rule"] for case in cases))
    summary["support"] = {"in_both_with_equal_endpoints": sum(c["same_endpoints_and_assignments"] for c in chains),
                          "chains_with_new_parameters": sum(c["changed_parameters"] for c in chains)}
    summary["assignments"] = {"loads": audit["force_records"],
                              "lists_with_inactive_refs": len(audit["inactive_lists"]),
                              "inactive_refs_after": sum(len(r["inactive_after"]) for r in audit["inactive_lists"]),
                              "missing_successors": sum(len(r["absent_children"]) for r in audit["transfers"])}
    write_json(folder / "assignments.json", audit)
    write_json(folder / "rules.json", rules)
    write_json(folder / "summary.json", summary)
    (folder / "agent-guidance.txt").write_text(system_guidance() + "\n", encoding="utf-8")
    from .research_report import render
    render(folder, a, b, summary, edits, audit, plates, splits, springs, chains, cases, rules)
    return summary


def build(before, after, destination, note=None, *, demo=False):
    destination = Path(destination).resolve()
    if demo:
        if before or after or note:
            raise ValueError("Для демонстрации нельзя передавать пути к проектам или пояснения.")
    else:
        if not before or not after:
            raise ValueError("Укажите --before и --after или выберите --demo.")
        before, after = Path(before).resolve(), Path(after).resolve()
        if (before.suffix.lower() != ".spr" or after.suffix.lower() != ".spr" or
                before.samefile(after) or sha256(before) == sha256(after)):
            raise ValueError("Укажите две различные версии SPR.")
    if not destination.name.endswith(".uzel-private") or destination.exists():
        raise ValueError("Укажите новый локальный каталог с окончанием .uzel-private.")
    if note and len(note) > 4000:
        raise ValueError("Слишком длинная аннотация.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if demo:
        from .research_demo import describe, example
        a, b = example(False), example(True)
        left, right = describe(a, "Демо · до"), describe(b, "Демо · после")
    else:
        a, left = _read_model(before)
        b, right = _read_model(after)
    with tempfile.TemporaryDirectory(prefix="uzel-", suffix=".uzel-private", dir=destination.parent) as tmp:
        folder = Path(tmp) / destination.name
        folder.mkdir()
        stats = measure(a, b, folder, {"before": left, "after": right}, note)
        for file in folder.glob("*.json"):
            json.loads(file.read_bytes())
        for name, count in stats["rows"].items():
            if sum(1 for _ in read_lines(folder / name)) != count:
                raise ValueError("Неполная запись датасета.")
        if not demo and (left["sha256"] != sha256(before) or right["sha256"] != sha256(after)):
            raise ValueError("Исходный SPR изменился во время сравнения. Повторите сравнение.")
        manifest = {f.name: {"bytes": f.stat().st_size, "sha256": sha256(f)}
                    for f in sorted(folder.iterdir()) if f.is_file()}
        write_json(folder / "manifest.json", {"format": stats["format"], "files": manifest,
                                               "source_digests_unchanged": True if not demo else None,
                                               "private": not demo, "synthetic": demo})
        if destination.exists():
            raise FileExistsError(destination)
        folder.rename(destination)
    return stats


def main():
    parser = argparse.ArgumentParser(description="Сравнить две версии SCAD++ в режиме чтения")
    parser.add_argument("--demo", action="store_true", help="Синтетическая пара без SCAD Office")
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="Новая локальная папка *.uzel-private")
    parser.add_argument("--context-file", type=Path, help="Необязательная заметка инженера, UTF-8. Только для отчёта")
    args = parser.parse_args()
    try:
        note = args.context_file.read_text(encoding="utf-8-sig").strip() if args.context_file else None
        stats = build(args.before, args.after, args.out, note, demo=args.demo)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({"rows": stats["rows"], "replay": stats["replay"]}, ensure_ascii=False))
    print(args.out.resolve() / "report.html")


if __name__ == "__main__":
    main()
