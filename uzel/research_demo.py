"""Small invented topology for demonstrations on machines without SCAD Office.

Dimensionless placeholder parameters and illustrative coordinates, not a design.
No vendor software, input projects or local project observations are used.
"""
from hashlib import sha256
import json
from math import sin, cos

from .mesh import Mesh


def example(revised):
    width, height = 13, 9
    mesh = Mesh("SCAD++", adapter="Синтетический пример", load_cases=1, api_version=None, system=5)
    supports = [(x, y) for x in (1, 4, 8, 11) for y in (1, 4, 7)]
    old_quads = {21, 54, 80}
    tables = {}

    def member(key, attrs, ids=None):
        tables[key] = {"domain": None if ids is None else "element", "attrs": attrs,
                       "ids": list(ids) if ids is not None else []}

    def num(x, y):
        return y * width + x + 1

    for y in range(height):
        for x in range(width):
            amp = .04 if revised else .24
            if (x, y) in supports or x in (0, width - 1) or y in (0, height - 1):
                amp = 0
            mesh.add_node(num(x, y), x + amp * sin(2 * y + x), y + amp * cos(2 * x - y), 0, 0)
    for i, (x, y) in enumerate(supports):
        mesh.add_node(width * height + i + 1, x, y, -2., 0)
    plane, kids = [], []
    for y in range(height - 1):
        for x in range(width - 1):
            k = y * (width - 1) + x + 1
            q = [num(x, y), num(x+1, y), num(x, y+1), num(x+1, y+1)]
            plane.append(k)
            if revised and k in old_quads:
                pt = [sum(mesh.point(n-1)[j] for n in q)/4 for j in range(3)]
                center = len(mesh.nid) + 1
                mesh.add_node(center, *pt, bound=0)
                ring = [q[0], q[1], q[3], q[2]]
                for i, n in enumerate(ring):
                    kids.append((300 + len(kids), [n, ring[(i+1) % 4], center]))
            else:
                mesh.add_element(k, 44, 1, q)
    for i, (x, y) in enumerate(supports):
        mesh.add_element(100 + i, 5, 2, [num(x, y), width * height + i + 1])
    for i in range(len(supports)):
        mesh.add_element(200 + i, 51, 3 + i % 2, [width * height + i + 1])
    for k, ids in kids:
        mesh.add_element(k, 42, 1, ids)
    mesh.meta.update(raw_elements=mesh.eid[-1], raw_nodes=len(mesh.nid))
    active = [k for k in plane if not revised or k not in old_quads] + [k for k, _ in kids]
    member("counts/1", {"Rigid": 4, "Load": 1, "LoadDyn": 0, "Comb": 0, "Concrete": int(revised)})
    member("units/geometry", {"name": "m", "coefficient": 1.0})
    member("Load/1/Elem/1", {"kind": 16, "direction": 3, "values": [-1.]}, active)
    member("group_elem/1", {"type": 2}, plane)
    member("rigid/1", {"text": "DEMO_PLATE"}, active)
    member("rigid/2", {"text": "DEMO_ROD"}, range(100, 100 + len(supports)))
    for i in (0, 1):
        z = (150 + i * 50) if revised else 175
        member(f"rigid/{3+i}", {"text": f"SPRING 50 50 {z}"}, range(200 + i, 200 + len(supports), 2))
    if revised:
        member("concrete/1", {"Modul": 103}, active)
    mesh.tables = tables
    return mesh.finish()


def describe(mesh, name):
    """Fingerprint synthetic fields as canonical JSON, not a fictitious SPR file."""
    rep = json.dumps([list(mesh.nodes), list(mesh.elements), mesh.tables],
                     sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"filename": name, "synthetic": True, "sha256": sha256(rep).hexdigest(),
            "hash_scope": "synthetic_fields", "file_bytes": len(rep)}
