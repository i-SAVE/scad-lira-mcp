"""Column storage for a snapshot. All public references are the original object numbers."""
from array import array
from bisect import bisect_left
from collections.abc import Mapping, Sequence
import json
import math

MAX_OBJECTS = 3_000_000
MAX_REFS = 24_000_000
MAX_PER_ELEMENT = 65_535
UNKNOWN = 0xffffffff


def check_counts(nn, ne):
    if any(type(n) is not int or not 0 <= n <= MAX_OBJECTS for n in (nn, ne)):
        raise ValueError(f"Допустимо до {MAX_OBJECTS} узлов и столько же элементов.")


def number(n, minimum=1):
    if type(n) is not int or not minimum <= n <= 0x7fffffff:
        raise ValueError("Недопустимый номер объекта или код в снимке.")
    return n


def nullable(n):
    return None if n == UNKNOWN else n


class Index:
    """Dense IDs take no extra space. Sparse sorted IDs use binary search."""
    def __init__(self, ids):
        self.ids = ids
        self.positions = None
        self.dense = not ids or ids[-1] == len(ids)
        if any(ids[i] <= ids[i - 1] for i in range(1, len(ids))):
            self.positions = {key: i for i, key in enumerate(ids)}
            if len(self.positions) != len(ids):
                raise ValueError("Повтор номера в снимке.")
            self.dense = False

    def get(self, key):
        if type(key) is not int or key <= 0:
            return -1
        ids = self.ids
        if self.dense:
            return key - 1 if key <= len(ids) else -1
        if self.positions is not None:
            return self.positions.get(key, -1)
        if key <= len(ids) and ids[key - 1] == key:
            return key - 1
        i = bisect_left(ids, key)
        return i if i < len(ids) and ids[i] == key else -1


class Rows(Sequence):
    def __init__(self, index, at):
        self.index_by_id = index
        self.at = at

    def __len__(self):
        return len(self.index_by_id.ids)

    def __getitem__(self, idx):
        if isinstance(idx, slice):
            return [self.at(i) for i in range(*idx.indices(len(self)))]
        if idx < 0:
            idx += len(self)
        if idx < 0 or idx >= len(self):
            raise IndexError(idx)
        return self.at(idx)


class Objects(Mapping):
    def __init__(self, rows):
        self.rows = rows
        self.index = rows.index_by_id

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        return iter(self.index.ids)

    def __contains__(self, key):
        return self.index.get(key) >= 0

    def __getitem__(self, key):
        idx = self.index.get(key)
        if idx < 0:
            raise KeyError(key)
        return self.rows.at(idx)

    def values(self):
        return self.rows


class Mesh(Mapping):
    # Private IPC format. No pickle, pointers, or external filenames.
    COLUMNS = {"nid": "I", "xyz": "d", "bound": "I", "eid": "I", "types": "I",
               "rigid": "I", "offset": "I", "refs": "I"}

    def __init__(self, source, **metadata):
        for name, fmt in self.COLUMNS.items():
            setattr(self, name, array(fmt))
        self.offset.append(0)
        self.meta = {"source": source, "units": "m", "selection": {"nodes": [], "elements": []}, **metadata}
        self.ready = False

    def add_node(self, key, x, y, z, bound=None):
        if len(self.nid) >= MAX_OBJECTS:
            raise ValueError("Слишком много узлов.")
        if any(type(a) not in (int, float) or not -1e10 <= a <= 1e10 or not math.isfinite(a)
               for a in (x, y, z)):
            raise ValueError(f"Проверьте координаты узла {key} в метрах.")
        self.nid.append(number(key))
        self.xyz.extend((x, y, z))
        self.bound.append(UNKNOWN if bound is None else number(bound, 0))

    def add_element(self, key, typ, rigidity, refs):
        if (len(self.eid) >= MAX_OBJECTS or not 1 <= len(refs) <= MAX_PER_ELEMENT
                or len(self.refs) + len(refs) > MAX_REFS):
            raise ValueError(f"Проверьте число узлов КЭ {key} или размер схемы.")
        self.eid.append(number(key))
        self.types.append(number(typ))
        self.rigid.append(UNKNOWN if rigidity is None else number(rigidity, 0))
        self.refs.extend(number(n) for n in refs)
        self.offset.append(len(self.refs))

    def point(self, i):
        j = i * 3
        return self.xyz[j], self.xyz[j + 1], self.xyz[j + 2]

    def incidence(self, i):
        return self.refs[self.offset[i]:self.offset[i + 1]].tolist()

    def node(self, i):
        return {"id": self.nid[i], "xyz": list(self.point(i)), "bound": nullable(self.bound[i])}

    def element(self, i):
        return {"id": self.eid[i], "type": self.types[i], "rigidity": nullable(self.rigid[i]),
                "nodes": self.incidence(i)}

    def finish(self):
        if self.ready:
            return self
        self.nindex, self.eindex = Index(self.nid), Index(self.eid)
        self.nodes = Rows(self.nindex, self.node)
        self.elements = Rows(self.eindex, self.element)
        self.meta.setdefault("raw_nodes", len(self.nid))
        self.meta.setdefault("raw_elements", len(self.eid))
        check_counts(self.meta["raw_nodes"], self.meta["raw_elements"])
        if self.meta["raw_nodes"] < len(self.nid) or self.meta["raw_elements"] < len(self.eid):
            raise ValueError("Число активных записей превышает общее число записей.")
        self.ready = True
        return self

    def as_data(self):
        self.finish()
        return dict(self.meta, nodes=self.nodes, elements=self.elements)

    def __getitem__(self, key):
        if key in ("nodes", "elements"):
            return getattr(self.finish(), key)
        return self.meta[key]

    def __iter__(self):
        yield from self.meta
        yield "nodes"
        yield "elements"

    def __len__(self):
        return len(self.meta) + 2

    @classmethod
    def from_data(cls, data):
        if isinstance(data, cls):
            return data.finish()
        mesh = cls(**{k: v for k, v in data.items() if k not in ("nodes", "elements")})
        for row in data["nodes"]:
            mesh.add_node(row["id"], *row["xyz"], bound=row.get("bound"))
        for row in data["elements"]:
            mesh.add_element(row["id"], row["type"], row["rigidity"], row["nodes"])
        return mesh.finish()

    def save_ipc(self, path):
        # Only the native worker writes this format, without a view selection.
        with path.open("xb") as f:
            info = [self.meta, len(self.nid), len(self.eid), len(self.refs)]
            f.write(json.dumps(info, ensure_ascii=True).encode("ascii") + b"\n")
            for name in self.COLUMNS:
                getattr(self, name).tofile(f)

    @classmethod
    def load_ipc(cls, path):
        with path.open("rb") as f:
            info, nn, ne, nr = json.loads(f.readline(4096))
            check_counts(nn, ne)
            if type(nr) is not int or not ne <= nr <= MAX_REFS:
                raise ValueError("Неверное число ссылок на узлы.")
            obj = cls(**info)
            sizes = (nn, nn * 3, nn, ne, ne, ne, ne + 1, nr)
            obj.offset.pop()
            try:
                for name, size in zip(cls.COLUMNS, sizes):
                    getattr(obj, name).fromfile(f, size)
            except (EOFError, ValueError) as exc:
                raise ValueError("Прервано чтение ответа SCAD++.") from exc
            if (f.read(1) or obj.offset[0] or obj.offset[-1] != nr
                    or any(not 1 <= obj.offset[i+1] - obj.offset[i] <= MAX_PER_ELEMENT for i in range(ne))):
                raise ValueError("Неполный ответ SCAD++.")
        return obj.finish()
