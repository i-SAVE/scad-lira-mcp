"""Validate and join local human annotations to the exact pair of SCAD revisions."""
import argparse
import json
from pathlib import Path
import re

from .revision import read_lines, write_lines
from .scad21 import sha256

DECISIONS = ("unreviewed", "repair", "design", "meshing", "noise", "uncertain")
DATASET_FILES = {
    "agent-guidance.txt", "assignments.json", "cases.jsonl", "edits.jsonl", "plates.jsonl",
    "report.html", "rules.json", "splits.jsonl", "springs.jsonl", "summary.json", "support_chains.jsonl",
}


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Повтор поля JSON.")
    return result


def _object(path):
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Файл JSON больше 32 МиБ.")
    obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("Ожидается объект JSON.")
    return obj


def _dataset(folder):
    manifest = _object(folder / "manifest.json")
    files = manifest.get("files")
    if (manifest.get("format") != "uzel.revisions.v1" or not isinstance(files, dict)
            or set(files) != DATASET_FILES):
        raise ValueError("Неполный комплект файлов сравнения.")
    for name in sorted(DATASET_FILES):
        path = folder / name
        info = files[name]
        if (not isinstance(info, dict) or path.is_symlink() or not path.is_file()
                or info.get("bytes") != path.stat().st_size or info.get("sha256") != sha256(path)):
            raise ValueError(f"Файл сравнения изменился или отсутствует. Проверьте {name}.")
    summary = _object(folder / "summary.json")
    try:
        hashes = [summary["sources"][name]["sha256"] for name in ("before", "after")]
        replay = summary["replay"]["match"]
        count = summary["rows"]["cases.jsonl"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Не удалось прочитать сведения о версиях.") from exc
    if (summary.get("format") != manifest["format"] or replay is not True or hashes[0] == hashes[1]
            or any(not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h) for h in hashes)):
        raise ValueError("Сверка версий не пройдена.")
    cases = {}
    for case in read_lines(folder / "cases.jsonl"):
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str)
                or case["id"] in cases or case.get("auto_apply") is not False):
            raise ValueError("Противоречивый пример в датасете.")
        cases[case["id"]] = case
    if len(cases) != count:
        raise ValueError("Число примеров не совпадает с отчётом.")
    return hashes, cases, files["cases.jsonl"]["sha256"]


def join(dataset, labels, output):
    """Preserve raw evidence. A review is neither an engineering check nor write authorization."""
    output = Path(output)
    if not output.name.endswith(".local.jsonl") or output.exists():
        raise ValueError("Для результата нужен новый файл с окончанием .local.jsonl.")
    hashes, cases, case_hash = _dataset(Path(dataset))
    review = _object(Path(labels))
    if (set(review) != {"schema", "source_sha256", "labels", "authorizes_model_edits"}
            or review["schema"] != "uzel.labels.v1" or review["authorizes_model_edits"] is not False
            or not isinstance(review["labels"], list)):
        raise ValueError("Неизвестный формат разметки или попытка разрешить запись.")
    if review["source_sha256"] != hashes:
        raise ValueError("Файлы модели или порядок версий не совпали с разметкой.")
    selected = {}
    for entry in review["labels"]:
        if not isinstance(entry, dict) or set(entry) != {"id", "decision", "comment"}:
            raise ValueError("Ожидаются номер примера, решение и комментарий.")
        key, decision, note = entry["id"], entry["decision"], entry["comment"]
        if not isinstance(key, str) or key not in cases or key in selected:
            raise ValueError("Неизвестный или повторный пример в разметке.")
        if decision not in DECISIONS or not isinstance(note, str) or len(note) > 2000:
            raise ValueError(f"Проверьте решение и комментарий для {key}.")
        if decision == "repair" and not note.strip():
            raise ValueError(f"Укажите основание исправления для {key}.")
        selected[key] = {"decision": decision, "comment": note.strip()}
    if set(selected) != set(cases):
        raise ValueError("Нужна полная выгрузка разметки, включая нерассмотренные примеры.")
    rows = [{"schema": "uzel.reviewed.v1", "source_sha256": hashes, "cases_sha256": case_hash,
             "case": case, "human_label": selected[key], "authorizes_model_edits": False,
             "auto_apply": False, "solver_verified": False}
            for key, case in cases.items() if selected[key]["decision"] != "unreviewed"]
    if not rows:
        raise ValueError("Выгрузка не содержит рассмотренных примеров.")
    return write_lines(output, rows)


def main():
    parser = argparse.ArgumentParser(description="Сверить и присоединить инженерную разметку без изменения проекта")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        count = join(args.dataset, args.labels, args.out)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Размечено примеров — {count}. Исходные данные сохранены без изменений.")


if __name__ == "__main__":
    main()
