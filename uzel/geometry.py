"""Spatial broad phase and 3D narrow phase for two-node axes, in metres."""

from collections import defaultdict
from itertools import product
from math import dist, floor, frexp, sqrt

EPS = 1e-6
MAX_CANDIDATES = 6_000_000
MAX_AXES = 250_000


def dot(a, b):
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]


def minus(a, b):
    return a[0]-b[0], a[1]-b[1], a[2]-b[2]


def point_inside(p, a, b):
    u = minus(b, a)
    length2 = dot(u, u)
    if length2 <= 4 * EPS**2:
        return False
    s = dot(minus(p, a), u) / length2
    if not 0 < s < 1 or min(s, 1-s)**2 * length2 <= EPS**2:
        return False
    return sum((a[i] + s*u[i] - p[i])**2 for i in range(3)) <= EPS**2


def relation(a, b, c, d):
    """Classify interior crossings and collinear positive-length overlaps."""
    u, v, w = minus(b, a), minus(d, c), minus(a, c)
    uu, uv, vv, uw, vw = dot(u, u), dot(u, v), dot(v, v), dot(u, w), dot(v, w)
    if min(uu, vv) <= EPS**2:
        return None
    det = uu * vv - uv * uv
    if det <= 1e-14 * uu * vv:
        # Parallel axes. Projection alone is insufficient for skew, offset lines.
        start, end = -uw / uu, (uv - uw) / uu
        lo, hi = sorted((start, end))
        if (min(hi, 1) - max(lo, 0)) * sqrt(uu) <= EPS:
            return None
        if all(sum((a[i] + s*u[i] - p[i])**2 for i in range(3)) <= EPS**2
               for p, s in ((c, start), (d, end))):
            return "overlap"
        return None
    s, t = (uv * vw - vv * uw) / det, (uu * vw - uv * uw) / det
    if not (0 < s < 1 and 0 < t < 1):
        return None
    if min(min(s, 1-s)**2 * uu, min(t, 1-t)**2 * vv) <= EPS**2:
        return None
    if sum((w[i] + s*u[i] - t*v[i])**2 for i in range(3)) <= EPS**2:
        return "crossing"
    return None


def intersects(a, b, c, d):
    return relation(a, b, c, d) == "crossing"


def boxes(a, b, size):
    ranges = [range(floor((min(x, y)-EPS) / size), floor((max(x, y)+EPS) / size) + 1)
              for x, y in zip(a, b)]
    return product(*ranges)


def check_axes(mesh, axes, add, budget=MAX_CANDIDATES):
    """Each segment lives in one grid level, so long axes cannot explode the cell count.

    Build coarse levels first. A finer segment queries its own and all coarser grids.
    Points query just one cell per level. Duplicate pair visits are suppressed.
    """
    count = len(axes)
    coverage = {"axes": count, "tested_axes": 0, "candidates": 0, "complete": True, "tolerance_m": EPS}
    if not count:
        return coverage
    candidates = 0

    def stop():
        coverage.update(complete=False, candidates=candidates)
        return coverage

    def segment(i):
        j = mesh.offset[i]
        n, m = mesh.refs[j], mesh.refs[j + 1]
        return n, m, mesh.point(mesh.nindex.get(n)), mesh.point(mesh.nindex.get(m))

    levels = defaultdict(list)
    for i in axes[:MAX_AXES]:
        _, _, a, b = segment(i)
        levels[frexp(max(4 * EPS, dist(a, b)))[1]].append(i)
    grids = {}
    for exponent in sorted(levels, reverse=True):
        size = 2.0**exponent
        grid = grids[size] = defaultdict(list)
        for i in levels[exponent]:
            n, m, a, b = segment(i)
            seen = set()
            for step, cells in grids.items():
                for cell in boxes(a, b, step):
                    for j in cells.get(cell, ()):
                        if j in seen:
                            continue
                        seen.add(j)
                        if candidates >= budget:
                            return stop()
                        candidates += 1
                        k, l, c, d = segment(j)
                        if (n == k and m == l) or (n == l and m == k):
                            continue  # Equal topology is checked independently.
                        code = relation(a, b, c, d)
                        if code:
                            add(code, elements=sorted((mesh.eid[i], mesh.eid[j])))
            for cell in boxes(a, b, size):
                grid[cell].append(i)
            coverage["tested_axes"] += 1
    for pos, key in enumerate(mesh.nid):
        p = mesh.point(pos)
        x, y, z = p
        for size, grid in grids.items():
            bucket = grid.get((floor(x / size), floor(y / size), floor(z / size)))
            if bucket:
                for i in bucket:
                    if candidates >= budget:
                        return stop()
                    candidates += 1
                    j = mesh.offset[i]
                    if key == mesh.refs[j] or key == mesh.refs[j+1]:
                        continue
                    _, _, a, b = segment(i)
                    if point_inside(p, a, b):
                        add("interior_node", nodes=[key], elements=[mesh.eid[i]])
    coverage.update(candidates=candidates, complete=count <= MAX_AXES)
    return coverage
