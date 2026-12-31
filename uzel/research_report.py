"""Render an offline review page. Model text is never interpolated into markup or executable JS."""
import json
from pathlib import Path

from .patterns import point


def _scene(a, b, plates, edits):
    relevant, frames = set(), []
    for key, mesh in (("before", a), ("after", b)):
        rows, points = [], {}
        for pair in plates:
            row = pair[key]
            if not row:
                continue
            ids = row["perimeter"]
            for n in ids:
                relevant.add(n)
                if n not in points:
                    points[n] = [round(x, 9) for x in point(mesh, n)[:2]]
            rows.append([pair["element"], row["rigidity"], row["z_m"], ids])
        frames.append({"nodes": points, "plates": rows})
    changed = [[r["key"], r["distance_mm"]] for r in edits
               if "distance_mm" in r and r["key"] in relevant and r["action"] != "numeric_delta"]
    return {"a": frames[0], "b": frames[1], "moved": sorted(changed, key=lambda x: -x[1])}


def render(folder, a, b, summary, edits, audit, plates, splits, springs, chains, cases, rules):
    source = (Path(__file__).parent / "static" / "research.html").read_text(encoding="utf-8")
    payload = {"summary": summary, "map": _scene(a, b, plates, edits), "assignments": audit, "splits": splits,
               "springs": springs, "chains": chains, "cases": cases, "rules": rules["rules"]}
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    data = data.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    if source.count("__PRIVATE_DATA__") != 1:
        raise ValueError("Invalid report template")
    (folder / "report.html").write_text(source.replace("__PRIVATE_DATA__", data), encoding="utf-8")
