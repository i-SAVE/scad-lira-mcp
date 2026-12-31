"""Measured patterns in horizontal SCAD plates, support chains and assignment lists."""
from collections import Counter, defaultdict
from math import atan2, degrees, dist, fsum, hypot, isclose, isfinite
from statistics import median

from .revision import EPS_METRES

# SCAD corner sequence matched against the boundary edges of replacement triangles.
PERIMETER = {42: (0, 1, 2), 44: (0, 1, 3, 2)}


def point(mesh, node):
    i = mesh.nindex.get(node)
    if i < 0:
        raise ValueError(f"В элементе указан отсутствующий узел {node}.")
    return mesh.point(i)


def _edges(ids):
    return [tuple(sorted((ids[i - 1], n))) for i, n in enumerate(ids)]


def _outline(element):
    order = PERIMETER.get(element["type"])
    if order and len(element["nodes"]) == len(order):
        return [element["nodes"][j] for j in order]
    return []


def polygon(mesh, ids):
    """XY measures, only for horizontal, nondegenerate, convex 3/4-corner contours."""
    pts = [point(mesh, n) for n in ids]
    if len(pts) not in (3, 4) or max(p[2] for p in pts) - min(p[2] for p in pts) > EPS_METRES:
        return None
    lengths, angles, turns = [], [], []
    for i, (x, y, _) in enumerate(pts):
        prev, nxt = pts[i - 1], pts[(i + 1) % len(pts)]
        ax, ay, bx, by = nxt[0] - x, nxt[1] - y, prev[0] - x, prev[1] - y
        lengths.append(hypot(ax, ay))
        turns.append(ax * by - ay * bx)
        angles.append(degrees(atan2(abs(turns[-1]), ax * bx + ay * by)))
    if not (min(turns) > 0 or max(turns) < 0):
        return None
    # For a quad the sum of corner cross products is four times its signed area.
    area = fsum(turns) / (6 if len(ids) == 3 else 4)
    return dict(z_m=pts[0][2], area_m2=abs(area), orientation=1 if area > 0 else -1,
                min_angle_deg=min(angles), max_angle_deg=max(angles), edge_ratio=max(lengths) / min(lengths))


def _plate(mesh, i):
    return _outline(mesh.element(i))


def split_examples(a, b, edits):
    """Accept only four new 42s with a unique added centre and exactly the old perimeter."""
    new_nodes = {r["key"] for r in edits if r["action"] == "add_node"}
    triangles, at_edge = defaultdict(list), defaultdict(set)
    for row in edits:
        f = row["after"]
        if row["action"] != "add_element" or f["type"] != 42 or not _outline(f):
            continue
        interior = new_nodes.intersection(f["nodes"])
        if len(interior) == 1 and len(set(f["nodes"])) == 3:
            center = next(iter(interior))
            edge = tuple(sorted(set(f["nodes"]) - interior))
            triangles[center].append(f)
            at_edge[edge].add(center)
    degree = Counter(n for n in b.refs if n in new_nodes)
    result = []
    for row in edits:
        el = row["before"]
        if row["action"] != "remove_element" or el["type"] != 44:
            continue
        contour = _outline(el)
        if len(set(contour)) != 4 or any(b.nindex.get(n) < 0 for n in contour):
            continue
        candidates = set.intersection(*(at_edge[e] for e in _edges(contour)))
        if len(candidates) != 1:
            continue
        center = next(iter(candidates))
        fan = triangles[center]
        if len(fan) != 4 or degree[center] != 4 or any(f["rigidity"] != el["rigidity"] for f in fan):
            continue
        old, projected = polygon(a, contour), polygon(b, contour)
        parts = [polygon(b, f["nodes"]) for f in fan]
        if not old or not projected or not all(parts):
            continue
        center_pt = point(b, center)
        mean = [fsum(point(b, n)[i] for n in contour) / 4 for i in range(3)]
        gap = dist(center_pt, mean)
        area_error = abs(projected["area_m2"] - fsum(t["area_m2"] for t in parts))
        ok = (all(t["orientation"] == projected["orientation"] == old["orientation"] for t in parts)
              and isclose(area_error, 0, abs_tol=max(1e-12, projected["area_m2"] * 1e-10)))
        if not ok:
            continue
        result.append(dict(id=f"split/{el['id']}", rule="plate_split", old_element=el["id"],
                           new_elements=[f["id"] for f in fan], center=center, perimeter=contour,
                           rigidity=el["rigidity"], before=old, original_outline_after_move=projected,
                           after=parts, same_perimeter_edges=True, same_orientation=True,
                           corner_mean_error_m=gap, center_at_corner_mean=gap <= EPS_METRES,
                           area_residual_m2=area_error, intent="unconfirmed", auto_apply=False))
    return result


def _plane_mesh(mesh, target_groups):
    rows, skipped = {}, Counter()
    for i, k in enumerate(mesh.eid):
        if mesh.rigid[i] not in target_groups or mesh.types[i] not in PERIMETER:
            continue
        ids = _plate(mesh, i)
        shape = polygon(mesh, ids) if ids else None
        if not shape:
            skipped[mesh.rigid[i]] += 1
            continue
        rows[k] = dict(type=mesh.types[i], rigidity=mesh.rigid[i], perimeter=ids, **shape)
    return rows, dict(skipped)


def _shape_summary(rows):
    if not rows:
        return {"count": 0}
    edges = Counter(edge for row in rows for edge in _edges(row["perimeter"]))
    return dict(count=len(rows), nodes=len({n for r in rows for n in r["perimeter"]}),
                area_m2=fsum(r["area_m2"] for r in rows),
                boundary_edges=sum(v == 1 for v in edges.values()),
                nonmanifold_edges=sum(v > 2 for v in edges.values()),
                edge_ratio_over_2=sum(r["edge_ratio"] > 2 for r in rows),
                by_type={str(t): _type_stats([r for r in rows if r["type"] == t])
                         for t in sorted({r["type"] for r in rows})})


def _type_stats(rows):
    return dict(count=len(rows), smallest_angle_deg=min(r["min_angle_deg"] for r in rows),
                largest_angle_deg=max(r["max_angle_deg"] for r in rows),
                median_min_angle_deg=median(r["min_angle_deg"] for r in rows),
                min_angle_under_30=sum(r["min_angle_deg"] < 30 for r in rows),
                max_angle_over_135=sum(r["max_angle_deg"] > 135 for r in rows),
                max_edge_ratio=max(r["edge_ratio"] for r in rows),
                edge_ratio_over_2=sum(r["edge_ratio"] > 2 for r in rows))


def _boundaries(rows):
    edges = Counter(edge for row in rows for edge in _edges(row["perimeter"]))
    return {e for e, v in edges.items() if v == 1}


def plate_evidence(a, b, edits):
    moves = {r["key"] for r in edits if r["object"] == "node" and r["action"] != "numeric_delta"}
    changed = {r["key"] for r in edits if r["object"] == "element"}
    groups = set()
    for mesh in (a, b):
        for i, k in enumerate(mesh.eid):
            if mesh.types[i] in PERIMETER and (k in changed or not moves.isdisjoint(mesh.incidence(i))):
                groups.add(mesh.rigid[i])
    old, skip_a = _plane_mesh(a, groups)
    new, skip_b = _plane_mesh(b, groups)
    pairs = []
    for k in sorted(old.keys() | new.keys()):
        left, right = old.get(k), new.get(k)
        stable = bool(left and right and left["perimeter"] == right["perimeter"])
        status = "both" if stable else ("added" if left is None else "removed" if right is None else "remeshed")
        pairs.append(dict(element=k, before=left, after=right, match=status,
                          moved_nodes=sorted(moves.intersection((right or left)["perimeter"]))))
    planes = defaultdict(lambda: ([], []))
    for j, data in enumerate((old, new)):
        for f in data.values():
            planes[(f["rigidity"], f["z_m"])][j].append(f)
    summary = []
    for (rigid, z), (left, right) in sorted(planes.items()):
        bounds = _boundaries(left)
        same = bounds == _boundaries(right)
        boundary_nodes = set(n for e in bounds for n in e)
        shift = (max((dist(point(a, n), point(b, n)) for n in boundary_nodes), default=0.)
                 if same and left and right else None)
        summary.append(dict(rigidity=rigid, z_m=z, before=_shape_summary(left), after=_shape_summary(right),
                            same_boundary_edges=same, boundary_max_delta_m=shift))
    return pairs, {"planes": summary, "skipped_before": skip_a, "skipped_after": skip_b,
                   "orientation_flips": sum(r["match"] == "both" and
                                            r["before"]["orientation"] != r["after"]["orientation"] for r in pairs),
                   "scope": "horizontal_convex_42_44_in_affected_rigidity_groups"}


def _numbers(fields):
    values = []
    for token in fields:
        try:
            value = float(token.replace(",", "."))
        except ValueError:
            break
        if not isfinite(value):
            raise ValueError("Недопустимый параметр жёсткости.")
        values.append(value)
    return values


def _spring(attrs):
    fields = attrs.get("text", "").split()
    if not fields or fields[0].upper() != "SPRING":
        return None
    return _numbers(fields[1:])


def _directions(mesh, group, record, values):
    # SCADX1049.chm, documents 0 (table 2) and 3 (table 7). FEMLib1049.chm, FE51.
    # Only the translational prefix is named. Leave variants and other systems unlabeled.
    fields = record["attrs"]["text"].upper().split()
    offset = 1 + len(values)
    if (mesh.meta.get("system") != 5 or not 3 <= len(values) <= 6
            or fields[offset:offset+2] != ["TYPE", "51"]):
        return []
    if not record["ids"] or any(
        mesh.types[i] != 51 or mesh.rigid[i] != group
        for n in record["ids"] if (i := mesh.eindex.get(n)) >= 0
    ):
        return []
    if not any(mesh.eindex.get(k) >= 0 for k in record["ids"]):
        return []
    return ["EX", "EY", "EZ"]


def _section(mesh, chain):
    """Document 3, table 2: S6 E, D, d. Keep the two diameters distinct, even when d is small."""
    if not chain or chain["section_token"] != "S6":
        return None
    text = mesh.tables[f"rigid/{chain['rod_rigidity']}"]["attrs"]["text"]
    params = _numbers(text.split()[1:4])
    units = mesh.tables.get("units/section", {}).get("attrs", {})
    if len(params) != 3 or units.get("coefficient") != 1:
        return None
    return {"type": "S6", "E_project": params[0], "D_m": params[1], "d_m": params[2]}


def spring_changes(a, b):
    changes = []
    for key in sorted(a.tables.keys() & b.tables.keys()):
        if not key.startswith("rigid/"):
            continue
        left, right = a.tables[key], b.tables[key]
        old, new = _spring(left["attrs"]), _spring(right["attrs"])
        if not old or not new or old == new:
            continue
        group = int(key.split("/")[1])
        labels = _directions(a, group, left, old)
        if labels != _directions(b, group, right, new):
            labels = []
        changes.append(dict(id=f"spring/{group}", rule="spring_parameters", rigidity=group,
                            translation_fields=labels,
                            before_parameters=old, after_parameters=new,
                            after_over_before=[y / x if x else None for x, y in zip(old, new)],
                            same_targets=left["ids"] == right["ids"],
                            active_before=sum(k == group for k in a.rigid),
                            active_after=sum(k == group for k in b.rigid),
                            intent="unconfirmed", auto_apply=False))
    return sorted(changes, key=lambda row: row["rigidity"])


def _chains(mesh):
    springs, links, plates = defaultdict(list), defaultdict(list), defaultdict(set)
    for i, t in enumerate(mesh.types):
        if t == 51:
            nodes = mesh.incidence(i)
            if len(nodes) == 1:
                springs[nodes[0]].append(i)
        elif t in PERIMETER:
            for n in mesh.incidence(i):
                plates[n].add(mesh.rigid[i])
    for i, t in enumerate(mesh.types):
        if t != 5:
            continue
        ids = mesh.incidence(i)
        if len(ids) != 2 or ids[0] == ids[1]:
            continue
        for n, other in (ids, ids[::-1]):
            if n in springs and other in plates:
                links[n].append((i, other))
    for n, indices in springs.items():
        if len(indices) != 1 or len(links[n]) != 1:
            continue
        i = indices[0]
        rod, tip = links[n][0]
        attrs = mesh.tables.get(f"rigid/{mesh.rigid[rod]}", {}).get("attrs", {})
        shape = attrs.get("text", "").split()
        yield mesh.eid[i], {"spring_node": n, "spring_rigidity": mesh.rigid[i], "rod": mesh.eid[rod],
                            "rod_rigidity": mesh.rigid[rod], "section_token": shape[0] if shape else None,
                            "plate_node": tip, "plate_rigidities": sorted(plates[tip]),
                            "spring_xyz_m": list(point(mesh, n)), "plate_xyz_m": list(point(mesh, tip)),
                            "spring_mask": mesh.bound[mesh.nindex.get(n)], "plate_mask": mesh.bound[mesh.nindex.get(tip)]}


def support_chains(a, b, springs):
    def offset(chain):
        if not chain:
            return None
        return dist(chain["spring_xyz_m"][:2], chain["plate_xyz_m"][:2]) * 1000

    changed = {s["rigidity"] for s in springs}
    old, new = dict(_chains(a)), dict(_chains(b))
    result = []
    for k in sorted(old.keys() | new.keys()):
        before, after = old.get(k), new.get(k)
        active = (after or before)["spring_rigidity"]
        result.append(dict(id=f"chain/{k}", spring=k, before=before, after=after,
                           section_before=_section(a, before), section_after=_section(b, after),
                           offset_xy_before_mm=offset(before), offset_xy_after_mm=offset(after),
                           same_endpoints_and_assignments=before == after,
                           changed_parameters=active in changed, group=active,
                           evidence="connectivity_only", auto_apply=False))
    return result


def assignment_audit(a, b, splits):
    """Retain stale references independently from raw list changes, never infer solver behavior."""
    flagged, transfers = [], []
    force_values = Counter()
    active = {kind: (set(x), set(y)) for kind, x, y in
              (("element", a.eid, b.eid), ("node", a.nid, b.nid))}
    successors = {r["old_element"]: set(r["new_elements"]) for r in splits}
    for key in sorted(a.tables.keys() | b.tables.keys()):
        left, right = a.tables.get(key), b.tables.get(key)
        label = (left or right)["domain"]
        if key.startswith(("Load/", "LoadGroup/")):
            force_values["before"] += int(bool(left))
            force_values["after"] += int(bool(right))
            if left and right and left["attrs"] == right["attrs"]:
                force_values["same_values_kind_direction"] += 1
                force_values["same_numeric_entries"] += len(right["attrs"]["values"])
                force_values["equal_negative_entries"] += sum(v < 0 for v in right["attrs"]["values"])
                force_values["equal_positive_entries"] += sum(v > 0 for v in right["attrs"]["values"])
            if left and right and left["ids"] != right["ids"]:
                force_values["changed_lists"] += 1
        if label not in active:
            continue
        ids_a, ids_b = set((left or {}).get("ids", [])), set((right or {}).get("ids", []))
        invalid_a, invalid_b = (ids_a - active[label][0], ids_b - active[label][1])
        # Captions are private project data and are never part of agent instructions.
        caption = (right or left)["attrs"].get("name")
        if invalid_a or invalid_b:
            flagged.append(dict(id=key, domain=label, inactive_before=sorted(invalid_a),
                                active_before=len(ids_a)-len(invalid_a), active_after=len(ids_b)-len(invalid_b),
                                caption=caption,
                                inactive_after=sorted(invalid_b), rule="inactive_reference",
                                verdict="verify_in_editor", auto_apply=False))
        if label != "element":
            continue
        for parent, kids in successors.items():
            if parent not in ids_a:
                continue
            missing = sorted(kids - ids_b)
            transfers.append(dict(table=key, caption=caption, old_element=parent, children=sorted(kids),
                                  old_reference_retained=parent in ids_b, absent_children=missing,
                                  attrs_unchanged=bool(right and left["attrs"] == right["attrs"]),
                                  rule="assignment_transfer", auto_apply=False))
    return {"force_records": dict(force_values), "inactive_lists": flagged, "transfers": transfers,
            "resultants_compared": False, "dynamics_compared": False, "solver_run": False}
