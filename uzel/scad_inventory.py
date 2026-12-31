"""Optional extra tables for offline research, never included in a sidebar or MCP response.

ABI: SCAD Office 21.1.9.7 x64, API/Include/{ScadApiSchema,ScadStructHelpAPI}.hxx,
API/Doc/SCAD++ API pp. 5-6, 17, 19, 24, 29-30, 34-40, 45-47, 52.
All pointers are borrowed and copied before the next SDK call.
"""
import ctypes as c
from hashlib import sha256
from math import isfinite

from .mesh import MAX_OBJECTS

U, W, B, D, P, ref = c.c_uint, c.c_ushort, c.c_ubyte, c.c_double, c.POINTER, c.byref
COUNT_ONLY = ("Block", "Insert", "UnificationRsu", "ArmElemRod", "ArmElemPlate", "Steel", "LoadDyn")
TABLES = ("Rigid", "GroupElem", "GroupNode", "BoundUnite", "SystemCoordElem", "SystemCoordEffors",
          "Bed", "Load", "LoadGroup", "Comb", "Concrete")


class Units(c.Structure):
    _pack_ = 1
    _fields_ = [("name", c.c_char * 10), ("coefficient", c.c_float)]


class ConcretePrefix(c.Structure):
    # Only the documented first eight bytes. No guesses about the remaining design fields.
    _pack_ = 1
    _fields_ = [(name, B) for name in ("Modul", "Type", "CrackResisting", "MinArmatur", "YesExpert",
                                       "YesLengthOfFactor", "NbCalc", "OldCode")]


def _check(code):
    if code:
        raise ValueError(f"SCAD table read failed with status {code}")


def _digest(value):
    return sha256(value or b"").hexdigest()


def _text(value):
    # SDK-provided strings are data. Never include these in agent instructions.
    try:
        return value.decode("utf-8")
    except UnicodeError:
        return value.decode("cp1251", "backslashreplace")


def _copy(ptr, size):
    if not 0 <= size <= MAX_OBJECTS or (size and not ptr):
        raise ValueError("Invalid pointer or size in SCAD inventory")
    items = ptr[:size] if size else []
    if any(isinstance(v, float) and not isfinite(v) for v in items):
        raise ValueError("Invalid numeric value in SCAD inventory")
    return items


def collect_tables(api, obj):
    """Call only read functions in the existing isolated native worker."""
    def bind(name, result=U, *args):
        method = getattr(api, name)
        method.restype, method.argtypes = result, [c.c_void_p, *args]
        return lambda *values: method(obj, *values)

    rows = {}
    remaining = 30_000_000

    def add(key, attrs, domain=None, ids=None):
        nonlocal remaining
        remaining -= len(ids or []) + 1
        if key in rows or remaining < 0:
            raise ValueError("SCAD inventory is inconsistent or too large")
        rows[key] = {"attrs": attrs, "domain": domain, "ids": ids or []}

    # ApiGetQuantityLoadGroup is documented on p. 40 and exported by this x64 DLL.
    counts = {key: bind("ApiGetQuantity" + key)() for key in COUNT_ONLY + TABLES}
    if sum(counts.values()) > MAX_OBJECTS:
        raise ValueError("Too many SCAD records")
    add("counts/1", counts)
    units = bind("ApiGetUnits", P(Units))()
    if not units:
        raise ValueError("Missing SCAD units")
    for i, label in enumerate(("geometry", "section", "force")):
        add("units/" + label, {"name": _text(units[i].name), "coefficient": units[i].coefficient})

    rigid = bind("ApiGetRigid", W, U, P(c.c_char), U, P(U), P(P(U)))
    for i in range(1, counts["Rigid"] + 1):
        buf, n, ids = c.create_string_buffer(65536), U(), P(U)()
        _check(rigid(i, buf, len(buf), ref(n), ref(ids)))
        if len(buf.value) >= len(buf) - 1:
            raise ValueError("Truncated rigidity description")
        add(f"rigid/{i}", {"text": _text(buf.value), "sha256": _digest(buf.value)},
            "element", _copy(ids, n.value))

    for kind in ("Elem", "Node"):
        if not counts["Group" + kind]:
            continue
        extra = (P(U),) if kind == "Elem" else ()
        get = bind("ApiGetGroup" + kind, W, U, *extra, P(U), P(P(U)), P(c.c_char_p))
        for i in range(1, counts["Group" + kind] + 1):
            t, n, ids, name = U(), U(), P(U)(), c.c_char_p()
            args = (ref(t),) if kind == "Elem" else ()
            _check(get(i, *args, ref(n), ref(ids), ref(name)))
            add(f"group_{kind.lower()}/{i}", {"type": t.value, "name_sha256": _digest(name.value),
                                               "name": _text(name.value or b"")},
                "element" if kind == "Elem" else "node", _copy(ids, n.value))

    unite = bind("ApiGetBoundUnite", W, U, P(W), P(U), P(P(U)))
    for i in range(1, counts["BoundUnite"] + 1):
        mask, n, ids = W(), U(), P(U)()
        _check(unite(i, ref(mask), ref(n), ref(ids)))
        add(f"unite/{i}", {"mask": mask.value}, "node", _copy(ids, n.value))

    for kind in ("SystemCoordElem", "SystemCoordEffors", "Bed"):
        if not counts[kind]:
            continue
        get = bind("ApiGet" + kind, c.c_int, U, P(B), P(U), P(P(D)), P(U), P(P(U)))
        for i in range(1, counts[kind] + 1):
            t, size, data, n, ids = B(), U(), P(D)(), U(), P(U)()
            if not get(i, ref(t), ref(size), ref(data), ref(n), ref(ids)):
                raise ValueError(f"Missing {kind} record")
            add(f"{kind}/{i}", {"type": t.value, "data": _copy(data, size.value)},
                "element", _copy(ids, n.value))

    for kind, suffix in (("Load", ""), ("LoadGroup", "LoadGroup")):
        if not counts[kind]:
            continue
        for target in ("Node", "Elem", "Area"):
            # Some 21.1.9.7 builds declare LoadGroup methods that are absent from the DLL.
            if not hasattr(api, "ApiGetQuantityForce" + target + suffix):
                raise ValueError(f"Unsupported SCAD inventory table: {target}{suffix}")
            count = bind("ApiGetQuantityForce" + target + suffix, U, U)
            get = bind("ApiGetForce" + target + suffix, W, U, U, P(B), P(B), P(U), P(P(D)), P(U), P(P(U)))
            for case in range(1, counts[kind] + 1):
                batches = count(case)
                if batches > MAX_OBJECTS:
                    raise ValueError("Too many load records")
                for j in range(1, 1 + batches):
                    qw, qn, size, data, n, ids = B(), B(), U(), P(D)(), U(), P(U)()
                    _check(get(case, j, ref(qw), ref(qn), ref(size), ref(data), ref(n), ref(ids)))
                    domain = {"Node": "node", "Elem": "element", "Area": "area"}[target]
                    add(f"{kind}/{case}/{target}/{j}",
                        {"kind": qw.value, "direction": qn.value, "values": _copy(data, size.value)},
                        domain, _copy(ids, n.value))

    comb = bind("ApiGetComb", W, U, P(U), P(P(D)))
    for i in range(1, counts["Comb"] + 1):
        n, data = U(), P(D)()
        _check(comb(i, ref(n), ref(data)))
        add(f"comb/{i}", {"factors": _copy(data, n.value)})

    concrete = bind("ApiGetConcrete", W, U, P(P(ConcretePrefix)), P(U), P(P(U)))
    for i in range(1, counts["Concrete"] + 1):
        data, n, ids = P(ConcretePrefix)(), U(), P(U)()
        _check(concrete(i, ref(data), ref(n), ref(ids)))
        if not data:
            raise ValueError("Missing reinforcement group")
        add(f"concrete/{i}", {key: getattr(data.contents, key) for key, _ in ConcretePrefix._fields_},
            "element", _copy(ids, n.value))
    return rows
