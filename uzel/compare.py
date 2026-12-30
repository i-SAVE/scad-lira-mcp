"""Compare read-only JScript and ScadAPI views of the same SCAD project."""
import time

from .bridge import elapsed
from .mesh import Mesh
from .model import read

TOLERANCE_M = 1e-9
SCOPE = ("Проверены номера и координаты узлов, связи, номера, типы и состав КЭ, "
         "номера жёсткостей и число загружений. Значения нагрузок и результаты расчёта не сравнивались.")


def compare_meshes(editor, saved):
    if not editor.nid or not saved.nid:
        raise ValueError("SCAD_NO_GEOMETRY. Сравнение невозможно без активных узлов в обоих источниках.")
    if editor.meta["source"] != "SCAD++" or saved.meta["source"] != "SCAD++":
        raise ValueError("Для сверки необходимы два источника SCAD++.")
    tests = {key: editor.meta.get(key) == saved.meta.get(key)
             for key in ("raw_nodes", "raw_elements", "load_cases")}
    if editor.meta.get("load_cases") is None or saved.meta.get("load_cases") is None:
        tests["load_cases"] = None
    tests["active_nodes"] = len(editor.nid) == len(saved.nid)
    tests["active_elements"] = len(editor.eid) == len(saved.eid)
    tests["node_ids"] = editor.nid == saved.nid
    tests["element_ids"] = editor.eid == saved.eid
    max_error = None
    if tests["node_ids"]:
        max_error = max(abs(x-y) for x, y in zip(editor.xyz, saved.xyz))
    tests["coordinates"] = max_error <= TOLERANCE_M if max_error is not None else None
    tests["bounds"] = editor.bound == saved.bound if tests["node_ids"] else None
    for name in ("types", "rigid", "offset", "refs"):
        tests[name] = getattr(editor, name) == getattr(saved, name) if tests["element_ids"] else None
    return {"matches": all(tests.values()), "checks": tests, "max_coordinate_error_m": max_error,
            "tolerance_m": TOLERANCE_M, "snapshot_started_ms": editor.meta.get("started_ms"),
            "nodes": len(editor.nid), "elements": len(editor.eid), "references": len(editor.refs),
            "load_cases": editor.meta.get("load_cases"), "scope": SCOPE}


def compare_reference(snapshot, reference):
    if reference is None or reference.suffix.lower() != ".spr":
        raise ValueError("Укажите доверенный SPR при запуске через --reference.")
    if snapshot.meta.get("adapter") != "SCAD++ JScript v2":
        raise ValueError("Нужен снимок с кнопки «Узел» формата v2. Обновите экспорт в SCAD++.")
    before = reference.stat()
    t = time.perf_counter()
    saved = Mesh.from_data(read(reference))
    read_ms = elapsed(t)
    if saved.meta.get("messages"):
        raise ValueError("SCAD API вернул сообщения при чтении. Сверьте проект в редакторе.")
    start = time.perf_counter()
    result = compare_meshes(snapshot, saved)
    after = reference.stat()
    if (before.st_mtime_ns, before.st_size, before.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
        raise ValueError("Файл SPR изменился во время сравнения. Повторите проверку.")
    return dict(result, native_read_ms=read_ms, compare_ms=elapsed(start), reference_adapter=saved.meta["adapter"])
