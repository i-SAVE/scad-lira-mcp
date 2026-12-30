"""Strict, read-only snapshot loader. IDs keep the host's 1-based numbering."""

import json
import math
import os
import re
from pathlib import Path

# Browser uploads and old JScript snapshots. Native SPR/OPR reads use compact columns.
MAX_BYTES = 16 * 1024 * 1024
MAX_OBJECTS = 100_000
DEMO = Path(__file__).with_name("demo.json")


def live_path(*, test=False) -> Path:
    if "LOCALAPPDATA" not in os.environ:
        raise ValueError("Для подключения SCAD++ запустите помощника в Windows.")
    root = Path(os.environ["LOCALAPPDATA"]) / "UzelFEM"
    return (root / "bridge-test" if test else root) / "snapshot.json"


def integer(value, label="Номер", minimum=1):
    if type(value) is not int or not minimum <= value <= 2**31 - 1:
        raise ValueError(f"{label} должен быть целым числом от {minimum} до 2147483647.")
    return value


def sequence(items, limit=MAX_OBJECTS):
    if not isinstance(items, list) or len(items) > limit:
        raise ValueError(f"Ожидается список длиной до {limit}.")
    return items


def normalize(data):
    if not isinstance(data, dict) or data.get("units") != "m":
        raise ValueError("Нужен снимок JSON с полем units = m (метры).")
    source = data.get("source", "JSON")
    if source not in ("SCAD++", "ЛИРА TXT", "JSON", "Демо"):
        raise ValueError("Неизвестный источник снимка.")
    result = {"source": source, "units": "m", "selection": {}}
    selection = data.get("selection", {})
    if not isinstance(selection, dict):
        raise ValueError("Проверьте поле selection.")
    for kind in ("nodes", "elements"):
        rows = []
        ids = set()
        for row in sequence(data.get(kind)):
            if not isinstance(row, dict):
                raise ValueError("Записи узлов и элементов должны быть объектами.")
            key = integer(row.get("id"))
            if key in ids:
                raise ValueError(f"Повтор номера {key} в {kind}.")
            ids.add(key)
            if kind == "nodes":
                xyz = sequence(row.get("xyz"), 3)
                if len(xyz) != 3 or any(type(x) not in (int, float) or
                                        not -1e10 <= x <= 1e10 or not math.isfinite(x) for x in xyz):
                    raise ValueError(f"Узел {key} — проверьте три координаты в метрах.")
                bound = row.get("bound")
                if bound is not None:
                    integer(bound, "Код связей", 0)
                rows.append({"id": key, "xyz": xyz, "bound": bound})
            else:
                refs = [integer(i) for i in sequence(row.get("nodes"), 128)]
                if not refs:
                    raise ValueError(f"Не задан список узлов КЭ {key}.")
                rows.append({"id": key, "type": integer(row.get("type"), "Тип КЭ"),
                             "rigidity": integer(row.get("rigidity"), "Номер жёсткости", 0),
                             "nodes": refs})
        result[kind] = rows
        selected = sequence(selection.get(kind, []))
        result["selection"][kind] = list(dict.fromkeys(i for i in selected if integer(i) in ids))
    if not result["nodes"] and source != "SCAD++":
        raise ValueError("В снимке нет активных узлов. Откройте расчётную схему.")
    if data.get("load_cases") is not None:
        result["load_cases"] = integer(data["load_cases"], "Число загружений", 0)
    return result


def lira_text(text):
    """Subset of LIRA-SAPR text archives. Never silently skip a geometry row."""
    docs = {}
    pos = 0
    for match in re.finditer(r"\(\s*(\d+)\s*/([^()]*)\)", text):
        number = int(match[1])
        if text[pos:match.start()].strip() or number in docs:
            raise ValueError("Нестандартные или повторяющиеся документы ЛИРА TXT.")
        docs[number] = match[2].strip()
        pos = match.end()
    if text[pos:].strip() or not {0, 1, 4} <= docs.keys():
        raise ValueError("Нужны документы 0, 1 и 4 текстового экспорта ЛИРА.")
    header = [item.strip().upper() for item in docs[0].split("/") if item.strip()]
    if not any(re.fullmatch(r"2\s*;\s*5", line) for line in header):
        raise ValueError("Для ЛИРА TXT доступна пространственная схема 5.")
    units = [line for line in header if re.match(r"33\s*;", line)]
    if len(units) != 1 or not re.match(r"33\s*;\s*[MМ]\s+1(?:[.,]0+)?(?:\s|$)", units[0]):
        raise ValueError("Для ЛИРА TXT укажите метры в поле 33 (M 1).")

    def records(num):
        body = docs.get(num, "")
        if body and not body.endswith("/"):
            raise ValueError(f"В документе {num} отсутствует завершающий /.")
        for i, record in enumerate(body.split("/")[:-1], 1):
            values = record.split()
            if not values or i > MAX_OBJECTS or len(values) > 130:
                raise ValueError(f"Проверьте документ {num}, запись {i}.")
            yield i, values

    nodes, elements = [], []
    try:
        for i, fields in records(4):
            nodes.append({"id": i, "xyz": [float(f.replace(",", ".")) for f in fields], "bound": 0})
        for i, fields in records(1):
            typ, rigid, *refs = map(int, fields)
            if len(refs) != {10: 2, 41: 3, 42: 4, 44: 4, 56: 1}.get(typ):
                raise ValueError(f"Тип или число узлов КЭ {i} не поддерживается.")
            elements.append({"id": i, "type": typ, "rigidity": rigid, "nodes": refs})
        for _, fields in records(5):
            n, *directions = map(int, fields)
            if not 1 <= n <= len(nodes) or not directions or not set(directions) <= set(range(1, 7)):
                raise ValueError("Недопустимая запись связей.")
            for direction in directions:
                nodes[n - 1]["bound"] |= 1 << (direction - 1)
    except ValueError as exc:
        raise ValueError("Проверьте геометрию ЛИРА TXT. Нужны явные записи без сокращений и диапазонов. "
                         "Поддерживаются КЭ 10, 41, 42, 44 и 56.") from exc
    return {"source": "ЛИРА TXT", "units": "m", "nodes": nodes, "elements": elements}


def parse(raw: bytes, suffix: str):
    if len(raw) > MAX_BYTES:
        raise ValueError("Снимок превышает 16 МиБ.")
    try:
        if suffix.lower() == ".txt":
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1251")
            return normalize(lira_text(text))
        if suffix.lower() == ".json":
            return normalize(json.loads(raw))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Не удалось прочитать файл. Проверьте кодировку и формат.") from exc
    raise ValueError("Откройте JSON или TXT ЛИРА. Для SCAD++ используйте кнопку расширения.")


def read(path: Path):
    try:
        if path.suffix.lower() in (".spr", ".opr"):
            from .scad21 import read_spr
            return read_spr(path)
        if path.suffix.lower() == ".json":
            from .bridge import PREFIX, read_snapshot
            with path.open("rb") as stream:
                bridge = stream.read(len(PREFIX)) == PREFIX
            if bridge:
                return read_snapshot(path)
        with path.open("rb") as stream:
            return parse(stream.read(MAX_BYTES + 1), path.suffix)
    except OSError as exc:
        raise ValueError("Снимок недоступен. Проверьте путь или нажмите кнопку «Узел» в SCAD++.") from exc
