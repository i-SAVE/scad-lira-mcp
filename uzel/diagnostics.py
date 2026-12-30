"""Distinguish unreadable geometry from a completed review with no findings."""


def diagnostic(meta, nodes, elements):
    if nodes:
        return None
    source = meta.get("source", "SCAD++")
    raw_n = meta.get("raw_nodes", nodes)
    raw_e = meta.get("raw_elements", elements)
    loads = meta.get("load_cases")
    code = "SCAD_EMPTY_SCHEMA" if not (raw_n or raw_e or loads) else "SCAD_NO_ACTIVE_NODES"
    native = "read_code" in meta
    size = meta.get("file_bytes")
    facts = [f"{source} не вернул активных узлов. Проверка не выполнена."]
    if native:
        facts.append(f"ApiReadProject={meta['read_code']}, ApiGetLastError={meta['last_error']}.")
    facts.append(f"Записей узлов {raw_n}, элементов {raw_e}, загружений {loads if loads is not None else 'нет данных'}.")
    if size is not None:
        facts.append(f"Размер файла {size:,} байт.".replace(",", " "))
    if code == "SCAD_NO_ACTIVE_NODES":
        advice = "В проекте есть записи. Проверьте удалённые узлы и состав исходных данных в редакторе."
    elif native:
        advice = ("Откройте тот же файл в SCAD++. Если схема пуста и там, выберите другую версию проекта. "
                  "Если геометрия видна, сверьте версии SCAD++ и API или экспортируйте снимок кнопкой «Узел».")
    else:
        advice = "Откройте нужную модель в редакторе и повторите экспорт."
    return {"code": code, "message": " ".join([*facts, advice]), "advice": advice, "details": facts[1:]}


def describe(issue):
    return f"{issue['code']} · {issue['message']}"


def diagnose_result(report):
    """Treat mismatched original and copy reads as a separate failure."""
    if report.get("same_read") is False:
        return {"code": "SCAD_PATH_MISMATCH",
                "message": "При чтении оригинала и короткой копии получены разные данные. "
                           "Сверьте имена файлов и кодировку пути в SCAD++."}
    meta = report["copy"]
    return diagnostic(dict(meta, file_bytes=report["file_bytes"]), meta["active_nodes"], meta["active_elements"])
