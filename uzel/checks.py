"""Candidate issues only. No FE solver and no edits."""

from collections import Counter, defaultdict
from itertools import combinations
from math import dist

RULES = {
    "missing_node": ("Ссылка на отсутствующий узел", "Сверьте нумерацию и состав КЭ в исходной схеме."),
    "zero_length": ("Нулевая длина", "Сравните координаты концов и назначение элемента. Проверьте специальные связи."),
    "repeated_node": ("Повтор узла в элементе", "Сверьте порядок узлов с описанием типа КЭ."),
    "no_rigidity": ("Не задана жёсткость", "Проверьте тип КЭ, сечение и материал. Сравните с соседними элементами и проектом."),
    "duplicate_element": ("Совпадают элементы", "Проверьте дублирование и нагрузки. Наложение может быть намеренным."),
    "coincident": ("Совпадают координаты узлов", "Сравните примыкающие КЭ и связи. Проверьте, предусмотрен ли здесь шов или шарнир."),
    "isolated": ("Узел без элементов", "Проверьте нагрузки, объединения перемещений и назначение узла до любых правок."),
    "crossing": ("Пересечение без общего узла", "Сверьте узел сопряжения с чертежом. Пересечение осей не всегда означает соединение."),
}
DISCLAIMER = "Замечания требуют проверки инженером. Прочность и устойчивость не оценивались."


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _minus(a, b):
    return [x - y for x, y in zip(a, b)]


def intersects(a, b, c, d):
    """Interior closest points on two nonparallel segments in 3D, in metres."""
    u, v, w = _minus(b, a), _minus(d, c), _minus(a, c)
    uu, uv, vv, uw, vw = _dot(u, u), _dot(u, v), _dot(v, v), _dot(u, w), _dot(v, w)
    det = uu * vv - uv * uv
    if det <= 1e-12 * uu * vv:
        return False
    s, t = (uv * vw - vv * uw) / det, (uu * vw - uv * uw) / det
    if not (0 < s < 1 and 0 < t < 1):
        return False
    p = [x + s * y for x, y in zip(a, u)]
    q = [x + t * y for x, y in zip(c, v)]
    return dist(p, q) <= 1e-6 and min(dist(p, a), dist(p, b), dist(q, c), dist(q, d)) > 1e-6


class Review:
    def __init__(self, data):
        self.data = data
        self.nodes = {n["id"]: n for n in data["nodes"]}
        self.elements = {e["id"]: e for e in data["elements"]}
        self.links = defaultdict(list)
        self.issues = []
        self.counts = Counter()
        self.notes = []
        if not self.nodes:
            self.notes.append("SCAD++ не вернул активных узлов. Проверьте содержимое проекта и повторите экспорт.")
        self._scan()

    def add(self, code, nodes=(), elements=()):
        self.counts[code] += 1
        if len(self.issues) < 5000:
            title, action = RULES[code]
            self.issues.append({"code": code, "title": title, "action": action,
                                "nodes": list(nodes), "elements": list(elements)})

    def _scan(self):
        points, seen, bars = {}, {}, []
        for e in self.elements.values():
            num, refs = e["id"], e["nodes"]
            missing = []
            for n in dict.fromkeys(refs):
                if n in self.nodes:
                    self.links[n].append(num)
                else:
                    missing.append(n)
            if missing:
                self.add("missing_node", missing, [num])
            if not e["rigidity"]:
                self.add("no_rigidity", elements=[num])
            if len(set(refs)) < len(refs):
                self.add("repeated_node", elements=[num])
            # Compare full incidence for two-node members and ordered lists for other FE types.
            key = e["type"], tuple(sorted(refs) if len(refs) == 2 else refs)
            if key in seen:
                self.add("duplicate_element", elements=[seen[key], num])
            else:
                seen[key] = num
            if len(refs) == 2 and not missing:
                a, b = [self.nodes[i]["xyz"] for i in refs]
                if a == b:
                    self.add("zero_length", elements=[num])
                elif e["type"] == 10:
                    bars.append((num, a, b, set(refs)))
        for n in self.nodes.values():
            xyz, key = tuple(n["xyz"]), n["id"]
            if xyz in points:
                self.add("coincident", [points[xyz], key])
            else:
                points[xyz] = key
            if not self.links[key]:
                self.add("isolated", [key])
        if len(bars) <= 400:
            for (i, a, b, left), (j, c, d, right) in combinations(bars, 2):
                if left.isdisjoint(right) and intersects(a, b, c, d):
                    self.add("crossing", elements=[i, j])
        else:
            self.notes.append("Пересечения пропущены — больше 400 стержней типа 10.")
        if self.counts.total() > len(self.issues):
            self.notes.append("Показаны первые 5000 замечаний. Счётчики учитывают все.")
        if self.data["source"] == "ЛИРА TXT":
            self.notes.append("TXT — только геометрия, номера жёсткостей и узловые связи. Нагрузки не прочитаны.")

    def summary(self):
        flags = [node["bound"] for node in self.nodes.values()]
        selected = self.data["selection"]
        return {"source": self.data["source"], "units": "m", "nodes": len(self.nodes),
                "elements": len(self.elements), "types": dict(Counter(e["type"] for e in self.elements.values())),
                "restrained": sum(bool(f) for f in flags) if flags and None not in flags else None,
                "load_cases": self.data.get("load_cases"),
                "selected": {k: len(v) for k, v in selected.items()},
                "issue_count": self.counts.total(), "counts": dict(self.counts),
                "notes": self.notes, "notice": DISCLAIMER}

    def detail(self, kind, key):
        if kind == "nodes" and key in self.nodes:
            return dict(self.nodes[key], connected=self.links[key][:100], degree=len(self.links[key]))
        if kind == "elements" and key in self.elements:
            e = self.elements[key]
            coords = [self.nodes.get(i, {}).get("xyz") for i in e["nodes"]]
            length = dist(*coords) if len(coords) == 2 and None not in coords else None
            return dict(e, xyz=coords, length_m=length)
        raise ValueError("Такого объекта нет в активном снимке. Проверьте его номер.")

    def packet(self):
        return {"model": self.data, "summary": self.summary(), "issues": self.issues}


def label(issue):
    parts = []
    for key, name in (("elements", "КЭ"), ("nodes", "Узлы" if len(issue["nodes"]) > 1 else "Узел")):
        if issue[key]:
            parts.append(name + " " + ", ".join(map(str, issue[key])))
    return " · ".join(parts)


def report(review):
    s = review.summary()
    lines = [f"Проверка схемы · {s['source']}", f"Узлов {s['nodes']} · КЭ {s['elements']} · Замечаний {s['issue_count']}"]
    for i, issue in enumerate(review.issues, 1):
        lines.extend(["", f"{i}. {label(issue)} — {issue['title']}", issue["action"]])
    return "\n".join([*lines, "", *review.notes, DISCLAIMER])
