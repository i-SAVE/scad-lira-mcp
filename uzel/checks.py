"""Deterministic snapshot checks. Findings are candidates for an engineer to inspect."""
from array import array
from collections import Counter
from math import dist
import struct
from time import perf_counter

from .findings import Findings, RULES
from .diagnostics import diagnostic, describe
from .geometry import EPS, check_axes
from .mesh import Mesh, Objects, UNKNOWN

DISCLAIMER = "Замечания требуют проверки инженером. Прочность и устойчивость не оценивались."


class Links:
    """Compressed sparse row node incidence, in source element order."""
    def __init__(self, mesh):
        self.mesh = mesh
        self.start = array("I", [0]) * (len(mesh.nid) + 1)
        self.numbers = array("I")

    def build(self, positions):
        start = self.start
        for i in range(1, len(start)):
            start[i] += start[i-1]
        numbers = self.numbers = array("I", [0]) * start[-1]
        cursor = start[:]
        j = 0
        for i, key in enumerate(self.mesh.eid):
            end = self.mesh.offset[i+1]
            while j < end:
                pos = positions[j]
                if pos != UNKNOWN:
                    numbers[cursor[pos]] = key
                    cursor[pos] += 1
                j += 1

    def get(self, key, limit=100):
        i = self.mesh.nindex.get(key)
        if i < 0:
            return [], 0
        a, b = self.start[i], self.start[i+1]
        return self.numbers[a:min(b, a+limit)].tolist(), b-a

    def __getitem__(self, key):
        return self.get(key, len(self.numbers))[0]


class Review:
    def __init__(self, data, progress=None):
        started = perf_counter()
        self.mesh = m = Mesh.from_data(data)
        self.data = m.as_data()
        self.nodes, self.elements = Objects(m.nodes), Objects(m.elements)
        self.links = Links(m)
        self.issues = Findings()
        self.counts = self.issues.counts
        self.notes = []
        self.types = dict(Counter(m.types))
        self.restrained = (len(m.bound) - m.bound.count(0)) if m.nid and UNKNOWN not in m.bound else None
        self.diagnostic = diagnostic(m.meta, len(m.nid), len(m.eid))
        if self.diagnostic:
            self.notes.append(describe(self.diagnostic))
            self.coverage = {"axes": 0, "tested_axes": 0, "candidates": 0, "complete": False, "tolerance_m": EPS}
        else:
            self._scan(progress or (lambda text: None))
        self.seconds = round(perf_counter() - started, 3)

    def _scan(self, progress):
        m, add = self.mesh, self.issues.add
        if m.meta.get("messages"):
            self.notes.append("SCAD API вернул сообщения при чтении. Сверьте проект в редакторе. Правки отключены.")
        progress("Проверяю связи и состав элементов")
        axes = array("I")
        positions = array("I")
        counts = self.links.start
        node_index = m.nindex.get
        seen = {}
        for i, key in enumerate(m.eid):
            refs = m.refs[m.offset[i]:m.offset[i+1]]
            unique = set(refs) if len(refs) > 1 else None
            repeat = unique is not None and len(unique) != len(refs)
            missing = []
            if repeat:
                unique.clear()
            for n in refs:
                if repeat:
                    if n in unique:
                        positions.append(UNKNOWN)
                        continue
                    unique.add(n)
                pos = node_index(n)
                if pos >= 0:
                    counts[pos+1] += 1
                    positions.append(pos)
                else:
                    positions.append(UNKNOWN)
                    missing.append(n)
            if missing:
                add("missing_node", missing, [key])
            if not m.rigid[i]:
                add("no_rigidity", elements=[key])
            if repeat:
                add("repeated_node", elements=[key])
            # Two-node members are orientation-independent. Retain the full order otherwise.
            if len(refs) == 2 and refs[0] > refs[1]:
                refs.reverse()
            signature = struct.pack("=I", m.types[i]) + refs.tobytes()
            previous = seen.setdefault(signature, key)
            if previous != key:
                add("duplicate_element", elements=[previous, key])
            if len(refs) == 2 and not missing:
                if m.point(node_index(refs[0])) == m.point(node_index(refs[1])):
                    add("zero_length", elements=[key])
                else:
                    axes.append(i)
        del seen
        self.links.build(positions)
        del positions
        progress("Сверяю координаты и узловые связи")
        points = {}
        for i, key in enumerate(m.nid):
            x, y, z = m.point(i)
            # Normalize signed zero before packing the exact coordinates.
            signature = struct.pack("=ddd", x or 0., y or 0., z or 0.)
            previous = points.setdefault(signature, i)
            if previous != i:
                pair = [m.nid[previous], key]
                add("coincident", nodes=pair)
                if m.bound[i] != m.bound[previous] and UNKNOWN not in (m.bound[i], m.bound[previous]):
                    add("different_bounds", nodes=pair)
            if counts[i+1] == counts[i]:
                add("isolated", [key])
        del points
        progress("Ищу пересечения осей в пространстве")
        self.coverage = check_axes(m, axes, add)
        if not self.coverage["complete"]:
            self.notes.append("Поиск по осям неполный. Достигнут лимит объёма или числа сравнений.")
        if self.counts.total() > len(self.issues):
            self.notes.append(f"Сохранены первые {len(self.issues)} замечаний. Счётчики учитывают все найденные.")
        if m.meta["source"] == "ЛИРА TXT":
            self.notes.append("TXT содержит геометрию, номера жёсткостей и узловые связи. Нагрузки не прочитаны.")
        if m.meta["source"] == "ФОРУМ":
            self.notes.append("ФОРУМ содержит конструктивные объекты. Номер жёсткости 0 требует сверки в ФОРУМ.")
        if UNKNOWN in m.rigid:
            self.notes.append("Для части КЭ нет сведений о жёсткости. Эти записи пропущены при проверке жёсткостей.")
        self.notes.extend(m.meta.get("notes", []))

    def summary(self):
        meta = self.mesh.meta
        return {"source": meta["source"], "units": "m", "nodes": len(self.nodes),
                "elements": len(self.elements), "types": self.types, "restrained": self.restrained,
                "load_cases": meta.get("load_cases"), "raw_nodes": meta["raw_nodes"],
                "raw_elements": meta["raw_elements"], "adapter": meta.get("adapter"),
                "snapshot_started_ms": meta.get("started_ms"),
                "selected": {k: len(v) for k, v in meta["selection"].items()},
                "status": "unavailable" if self.diagnostic else "checked" if self.coverage["complete"] else "partial",
                "diagnostic": self.diagnostic,
                "issue_count": None if self.diagnostic else self.counts.total(), "counts": dict(self.counts),
                "rules": {code: RULES[code][0] for code in self.counts}, "coverage": self.coverage,
                "notes": self.notes, "notice": DISCLAIMER, "check_seconds": self.seconds}

    def require_geometry(self):
        if self.diagnostic:
            raise ValueError(describe(self.diagnostic))

    def detail(self, kind, key):
        self.require_geometry()
        if kind == "nodes" and key in self.nodes:
            linked, degree = self.links.get(key)
            return dict(self.nodes[key], connected=linked, degree=degree)
        if kind == "elements" and key in self.elements:
            e = self.elements[key]
            coords = [self.nodes.get(i, {}).get("xyz") for i in e["nodes"]]
            length = dist(*coords) if len(coords) == 2 and None not in coords else None
            return dict(e, xyz=coords, length_m=length)
        raise ValueError("Такого объекта нет в активном снимке. Проверьте его номер.")

    def objects(self, kind, selected_only=False, offset=0, limit=20):
        self.require_geometry()
        rows = self.data[kind]
        if selected_only:
            ids = self.data["selection"][kind]
            mapping = self.nodes if kind == "nodes" else self.elements
            items = [mapping[i] for i in ids[offset:offset+limit]]
            total = len(ids)
        else:
            items = rows[offset:offset+limit]
            total = len(rows)
        end = offset+limit
        return {"items": items, "total_count": total, "has_more": end < total,
                "next_offset": end if end < total else None}

    def packet(self):
        from .preview import preview
        return {"model": preview(self), "summary": self.summary(), "issues": self.issues[:12]}


def label(issue):
    parts = []
    for key, name in (("elements", "КЭ"), ("nodes", "Узлы" if len(issue["nodes"]) > 1 else "Узел")):
        if issue[key]:
            parts.append(name + " " + ", ".join(map(str, issue[key])))
    return " · ".join(parts)


def report(review, limit=5000):
    s = review.summary()
    if review.diagnostic:
        return f"Диагностика чтения · {s['source']}\n{describe(review.diagnostic)}"
    c = s["coverage"]
    lines = [f"Проверка схемы · {s['source']}",
             f"Узлов {s['nodes']} из {s['raw_nodes']} · Элементов {s['elements']} из {s['raw_elements']}",
             f"Замечаний {s['issue_count']} · Двухузловых осей {c['axes']}",
             "Поиск пересечений осей в 3D с допуском 0,000001 м. Пересечения поверхностей не проверялись."]
    lines.extend(f"{RULES[code][0]} — {count}" for code, count in review.counts.items())
    for i, issue in enumerate(review.issues[:limit], 1):
        lines.extend(["", f"{i}. {label(issue)} — {issue['title']}", issue["action"]])
    if len(review.issues) > limit:
        lines.append(f"В отчёте приведены первые {limit} замечаний. Остальные доступны через uzel_issues.")
    return "\n".join([*lines, "", *review.notes, DISCLAIMER])
