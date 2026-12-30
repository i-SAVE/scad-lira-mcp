"""A bounded drawing for the browser. Diagnostics always use the full mesh."""
from collections import defaultdict
from itertools import islice
from math import dist

from .mesh import UNKNOWN

MAX_DISPLAY_NODES = 4000
MAX_DISPLAY_ELEMENTS = 2200
MAX_WIRE_POINTS = 6000


def _straight(a, b, c):
    return abs(dist(a, b) + dist(b, c) - dist(a, c)) < 1e-10


def _polylines(edges, mesh):
    """Trace actual boundary edges. Do not invent lines across openings or separate wings."""
    adjacent = defaultdict(list)
    for a, b in edges:
        adjacent[a].append(b)
        adjacent[b].append(a)
    paths = []
    remaining = MAX_WIRE_POINTS
    for start in sorted(adjacent, key=lambda a: len(adjacent[a]) == 2):
        for other in adjacent[start]:
            key = (min(start, other), max(start, other))
            if key not in edges:
                continue
            edges.remove(key)
            line = [mesh.point(start), mesh.point(other)]
            prev, cur = start, other
            while cur != start and len(adjacent[cur]) == 2:
                left, right = adjacent[cur]
                nxt = right if prev == left else left
                edge = (min(cur, nxt), max(cur, nxt))
                if edge not in edges:
                    break
                edges.remove(edge)
                p = mesh.point(nxt)
                if _straight(line[-2], line[-1], p):
                    line.pop()
                line.append(p)
                prev, cur = cur, nxt
            if len(line) > remaining:
                return paths
            paths.append([[round(x, 6) for x in pt] for pt in line])
            remaining -= len(line)
    return paths


def _outlines(m):
    """Horizontal SCAD triangle/quad boundaries, for orientation only."""
    if (m.meta["source"] != "SCAD++" or not m.nindex.dense or len(m.eid) > 500_000
            or not m.refs or max(m.refs) > len(m.nid)):
        return []
    z = m.xyz[2::3]
    edges = set()
    for i, typ in enumerate(m.types):
        if typ not in (42, 44):
            continue
        a, b = m.offset[i], m.offset[i+1]
        if (typ, b-a) not in ((42, 3), (44, 4)):
            continue
        refs = m.refs[a:b].tolist()
        h = z[refs[0]-1]
        if any(abs(z[n-1] - h) > 1e-6 for n in refs[1:]):
            continue
        if typ == 44:
            refs[2], refs[3] = refs[3], refs[2]
        prev = refs[-1]-1
        for n in refs:
            cur = n-1
            pair = (prev, cur) if prev < cur else (cur, prev)
            if pair in edges:
                edges.remove(pair)
            else:
                edges.add(pair)
            prev = cur
        if len(edges) > 150_000:
            return []
    return _polylines(edges, m)


def preview(review, focus=None):
    """Sample members and include the actual neighbourhood when inspecting a specific ID."""
    m = review.mesh
    small = (len(m.nid) <= MAX_DISPLAY_NODES and len(m.eid) <= MAX_DISPLAY_ELEMENTS
             and len(m.refs) <= 16_000)
    if small:
        return dict(m.meta, nodes=list(m.nodes), elements=list(m.elements), partial=False, outlines=[])
    if not focus and hasattr(review, "_overview"):
        return review._overview
    nodes, elements = {}, {}
    selection = m.meta["selection"]
    refs_left = 16_000

    def node(n):
        if len(nodes) < MAX_DISPLAY_NODES and n not in nodes and n in review.nodes:
            nodes[n] = review.nodes[n]

    def element(k):
        nonlocal refs_left
        if k in elements or len(elements) >= MAX_DISPLAY_ELEMENTS or k not in review.elements:
            return
        i = m.eindex.get(k)
        count = m.offset[i+1] - m.offset[i]
        if count > refs_left:
            return
        item = m.element(i)
        need = {n for n in item["nodes"] if n not in nodes}
        if len(nodes)+len(need) > MAX_DISPLAY_NODES:
            return
        for n in item["nodes"]:
            node(n)
        elements[k] = item
        refs_left -= count

    if focus:
        kind, key = focus
        review.detail(kind, key)
        if kind == "nodes":
            node(key)
        else:
            element(key)
        for n in list(nodes)[:128]:
            for k in review.links.get(n, 50)[0]:
                element(k)
        for issue in review.issues.for_object(kind, key):
            for n in issue["nodes"][:16]:
                node(n)
            for k in issue["elements"]:
                element(k)
        outlines = []
    else:
        for record in [selection, *review.issues[:12]]:
            for n in record["nodes"][:32]:
                node(n)
            for k in record["elements"][:32]:
                element(k)
        for i, mask in enumerate(m.bound):
            if mask not in (0, UNKNOWN):
                node(m.nid[i])
                if len(nodes) >= 300:
                    break
        axes = review.coverage["axes"]
        stride = max(1, (axes + 1599)//1600)
        index = 0
        for i, key in enumerate(m.eid):
            if m.offset[i+1] - m.offset[i] == 2:
                if index % stride == 0:
                    element(key)
                index += 1
        outlines = _outlines(m)
        if not outlines:
            for i in range(0, len(m.eid), max(1, len(m.eid)//800)):
                element(m.eid[i])
        if not nodes:
            for n in islice(m.nid, MAX_DISPLAY_NODES):
                node(n)

    visible = {"nodes": [n for n in selection["nodes"] if n in nodes],
               "elements": [k for k in selection["elements"] if k in elements]}
    data = dict(m.meta, nodes=list(nodes.values()), elements=list(elements.values()),
                partial=True, selection=visible, outlines=outlines)
    if not focus:
        review._overview = data
    return data
