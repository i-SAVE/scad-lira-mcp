"""Evidence retained as consecutive IDs. Text is formatted only for the requested page."""
from array import array
from collections import Counter, defaultdict
from collections.abc import Sequence

RULES = {
    "missing_node": ("Ссылка на отсутствующий узел", "Сверьте нумерацию и состав КЭ в исходной схеме."),
    "zero_length": ("Нулевая длина", "Сравните координаты концов и назначение элемента. Проверьте специальные связи."),
    "repeated_node": ("Повтор узла в элементе", "Сверьте порядок узлов с описанием типа КЭ."),
    "no_rigidity": ("Не задана жёсткость", "В данных КЭ номер жёсткости равен нулю. Проверьте тип КЭ, сечение и материал по проекту."),
    "duplicate_element": ("Совпадают элементы", "Проверьте дублирование и нагрузки. Наложение может быть намеренным."),
    "coincident": ("Совпадают координаты узлов", "Сравните примыкающие КЭ и связи. Проверьте, предусмотрен ли здесь шов или шарнир."),
    "different_bounds": ("Разные связи в одной точке", "Сравните маски связей у совпадающих узлов. Независимые узлы могут быть предусмотрены проектом."),
    "isolated": ("Узел без элементов", "Проверьте нагрузки, объединения перемещений и назначение узла до любых правок."),
    "crossing": ("Пересечение без общего узла", "Оси пересекаются внутри обоих отрезков в 3D. Сверьте узел сопряжения с чертежом."),
    "overlap": ("Оси частично или полностью наложены", "Есть общий отрезок ненулевой длины. Проверьте назначение обоих элементов."),
    "interior_node": ("Узел на оси двухузлового КЭ", "Точка лежит внутри отрезка, но не входит в список узлов КЭ. Проверьте, требуется ли сопряжение."),
}
INTERSECTIONS = ("crossing", "overlap", "interior_node")
NAMES = tuple(RULES)
CODES = {name: i for i, name in enumerate(NAMES)}
LIMIT = 250_000


class Findings(Sequence):
    def __init__(self):
        self.counts = Counter()
        self.index = defaultdict(lambda: array("I"))
        self.offset = array("I", [0])
        self.values = array("I")

    def add(self, code, nodes=(), elements=()):
        self.counts[code] += 1
        if len(self) >= LIMIT or len(self.values) > 4_000_000:
            return
        self.index[code].append(len(self))
        self.values.extend((CODES[code], len(nodes)))
        self.values.extend(nodes)
        self.values.extend(elements)
        self.offset.append(len(self.values))

    def __len__(self):
        return len(self.offset)-1

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError(i)
        start, end = self.offset[i:i+2]
        code, size = self.values[start:start+2]
        name = NAMES[code]
        title, action = RULES[name]
        p = start + 2
        return {"code": name, "title": title, "action": action,
                "nodes": self.values[p:p+size].tolist(), "elements": self.values[p+size:end].tolist()}

    def page(self, offset=0, limit=20, codes=()):
        if not codes:
            total, detected = len(self), self.counts.total()
            items = self[offset:offset+limit]
        else:
            if not set(codes).issubset(RULES):
                raise ValueError("Неизвестное правило проверки.")
            total = sum(len(self.index.get(code, ())) for code in codes)
            detected = sum(self.counts[code] for code in codes)
            items = []
            skip = offset
            for code in codes:
                ids = self.index.get(code, ())
                items.extend(self[i] for i in ids[skip:skip+limit-len(items)])
                skip = max(0, skip - len(ids))
                if len(items) == limit:
                    break
        more = offset + limit < total
        return {"items": items, "total_count": total, "detected": detected,
                "has_more": more, "next_offset": offset + limit if more else None}

    def for_object(self, kind, key, limit=5):
        found = []
        for i in range(len(self)):
            start, end = self.offset[i], self.offset[i+1]
            p = start + 2
            mid = p + self.values[start+1]
            if key in (self.values[p:mid] if kind == "nodes" else self.values[mid:end]):
                found.append(self[i])
                if len(found) == limit:
                    break
        return found
