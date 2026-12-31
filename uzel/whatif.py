"""Read-only reasoning tools. Only the coordinate column of a hypothetical mesh is copied."""
from copy import copy
from math import dist, isfinite
from threading import Lock

from .checks import Review

_PREVIEW = Lock()


def trace_support(review, element):
    """Trace 51 -> 5 -> 42/44 by common node IDs, without assuming a soil model."""
    review.require_geometry()
    spring = review.elements.get(element)
    if (review.mesh.meta["source"] != "SCAD++" or not spring or spring["type"] != 51
            or len(spring["nodes"]) != 1):
        raise ValueError("Укажите активный одноузловой КЭ 51 из SCAD++.")
    bottom = spring["nodes"][0]
    if bottom not in review.nodes:
        raise ValueError("Не найден узел опоры.")
    attached, degree = review.links.get(bottom, 256)
    complete = degree == len(attached)
    routes = []
    for key in attached:
        rod = review.elements[key]
        if rod["type"] != 5 or len(rod["nodes"]) != 2 or len(set(rod["nodes"])) != 2:
            continue
        top = next(n for n in rod["nodes"] if n != bottom)
        if top not in review.nodes:
            complete = False
            continue
        end, size = review.links.get(top, 256)
        complete &= size == len(end)
        plates = [i for i in end if review.mesh.types[review.mesh.eindex.get(i)] in (42, 44)]
        if plates:
            if len(routes) >= 20:
                complete = False
                break
            routes.append({"rod": rod, "plate_node": review.nodes[top], "plate_count": len(plates),
                           "plate_ids": plates[:50], "plate_ids_truncated": len(plates) > 50})
    status = ("partial" if not complete else "unresolved" if not routes else
              "unique" if len(routes) == 1 else "ambiguous")
    return {"spring": spring, "spring_node": review.nodes[bottom], "routes": routes,
            "status": status, "snapshot_started_ms": review.mesh.meta.get("started_ms"),
            "scope": "Связность по общим узлам. Параметры грунта и динамика не проверяются."}


def _xyz(values):
    if (not isinstance(values, (tuple, list)) or len(values) != 3 or
            any(type(n) not in (int, float) or not -1e10 <= n <= 1e10 or not isfinite(n) for n in values)):
        raise ValueError("Ожидаются три конечные координаты в метрах.")
    return tuple(values)


def preview_node_move(review, node, expected_xyz_m, proposed_xyz_m):
    review.require_geometry()
    if review.mesh.meta["source"] not in ("SCAD++", "Демо"):
        raise ValueError("Предпросмотр доступен только на снимках SCAD++ и демонстрационной схеме.")
    old, new = _xyz(expected_xyz_m), _xyz(proposed_xyz_m)
    idx = review.mesh.nindex.get(node)
    if idx < 0:
        raise ValueError("Не найден узел.")
    if review.mesh.point(idx) != old:
        raise ValueError("Исходные координаты не совпали. Повторно запросите узел через uzel_inspect.")
    if old == new:
        raise ValueError("Координаты не изменились.")
    if not _PREVIEW.acquire(blocking=False):
        raise ValueError("Уже выполняется предварительная проверка. Повторите позже.")
    try:
        # Keep every connectivity column immutable. Rebind the row accessors to the isolated view.
        candidate = copy(review.mesh)
        candidate.xyz = candidate.xyz[:]
        for j, value in enumerate(new):
            candidate.xyz[3 * idx + j] = value
        candidate.ready = False
        proposed = Review(candidate.finish())
        before, after = review.summary(), proposed.summary()
        links, count = review.links.get(node, 50)
        types = sorted({review.mesh.types[review.mesh.eindex.get(key)] for key in links})
        return {"mode": "preview_only", "model_written": False, "editable": False,
                "snapshot_started_ms": review.mesh.meta.get("started_ms"), "node": node,
                "before": review.nodes[node], "after": proposed.nodes[node], "distance_m": dist(old, new),
                "affected": {"total": count, "elements": links, "types_on_page": types, "truncated": count > len(links)},
                "checks": {"before": before["counts"], "after": after["counts"],
                           "before_status": before["status"], "after_status": after["status"],
                           "counts_unchanged": (before["elements"], before["nodes"], before["load_cases"]) ==
                                               (after["elements"], after["nodes"], after["load_cases"]),
                           "load_signs_verified": False, "resultant_verified": False, "solver_run": False},
                "scope": ("Только сравнение снимков в памяти. Проверены правила геометрии и осей. "
                          "Форма пластин, значения нагрузок, динамика и прочность не проверялись."),
                "requires": ["Проверить предложение и получить подтверждение инженера.",
                             "Создать резервную копию до первой записи.",
                             "После изменения сверить число записей, знаки, равнодействующие и выполнить расчёт."]}
    finally:
        _PREVIEW.release()
