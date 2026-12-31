"""Read-only checks for general SCAD plate groups after a four-triangle split."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import fsum
import os
from pathlib import Path
import tempfile

from .mesh import UNKNOWN
from .patterns import PERIMETER, point, polygon
from .revision import EPS_METRES, runs

MAX_PARENTS = 128
MAX_CARDS = 32


def group_rows(mesh):
    for key, row in getattr(mesh, "tables", {}).items():
        if key.startswith("group_elem/"):
            yield int(key.split("/")[1]), row


def fingerprint(mesh):
    """Match geometry and all ordered group memberships across the JScript and native readers.

    Captions are not a reliable key. Some Windows COM conversions lose Cyrillic text.
    No name, path or project identifier is sent to a service.
    """
    digest = sha256(b"uzel.group-scope.v1\n")
    for field in ("raw_nodes", "raw_elements", "load_cases"):
        digest.update(str(mesh.meta.get(field)).encode("ascii") + b"\n")
    for name in mesh.COLUMNS:
        values = getattr(mesh, name)
        digest.update(len(values).to_bytes(8, "little"))
        digest.update(memoryview(values).cast("B"))
    for number, row in sorted(group_rows(mesh)):
        digest.update(json.dumps([number, row["ids"]], separators=(",", ":")).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def caption(row):
    name = row["attrs"].get("name", "").strip()
    if "\ufffd" in name or any(ord(ch) < 32 for ch in name):
        return ""
    return name[:160]


def _layer(mesh, key):
    index = mesh.eindex.get(key)
    if index < 0 or mesh.types[index] not in PERIMETER or mesh.rigid[index] in (0, UNKNOWN):
        return None
    ids = mesh.incidence(index)
    if len(ids) != len(PERIMETER[mesh.types[index]]) or any(mesh.nindex.get(n) < 0 for n in ids):
        return None
    z = point(mesh, ids[0])[2]
    if any(abs(point(mesh, n)[2] - z) > EPS_METRES for n in ids):
        return None
    return mesh.rigid[index], z


def plane_ids(mesh, layer):
    rigid, z = layer
    return {key for i, key in enumerate(mesh.eid) if mesh.rigid[i] == rigid
            and mesh.types[i] in PERIMETER and (data := _layer(mesh, key))
            and abs(data[1] - z) <= EPS_METRES}


def _patches(mesh, missing, links=None):
    """Verify a disjoint cover by complete, convex, horizontal fans.

    Removing the centre from each triangle leaves four directed perimeter edges.
    Reject ambiguous centres, flipped triangles, non-planar patches and extra incidences.
    """
    at_node, triangles = defaultdict(list), {}
    for key in sorted(missing):
        i = mesh.eindex.get(key)
        nodes = mesh.incidence(i)
        if mesh.types[i] != 42 or len(nodes) != 3 or len(set(nodes)) != 3:
            return []
        triangles[key] = nodes
        for n in nodes:
            at_node[n].append(key)
    centers = {n for n, items in at_node.items() if len(items) == 4}
    if not centers:
        return []
    degrees = ({n: links.get(n, 0)[1] for n in centers} if links is not None
               else Counter(n for n in mesh.refs if n in centers))
    accepted, used = [], set()
    for center in sorted(centers):
        if degrees[center] != 4:
            continue
        keys = at_node[center]
        edges = {}
        for k in keys:
            t = triangles[k]
            pos = t.index(center)
            edges[t[(pos + 1) % 3]] = t[(pos + 2) % 3]
        if len(edges) != 4 or set(edges.values()) != set(edges):
            continue
        ring = [min(edges)]
        for _ in range(3):
            ring.append(edges[ring[-1]])
        if len(set(ring)) != 4 or edges[ring[-1]] != ring[0]:
            continue
        boundary = polygon(mesh, ring)
        parts = [polygon(mesh, triangles[k]) for k in keys]
        if not boundary or any(not p or p["orientation"] != boundary["orientation"] for p in parts):
            continue
        area = fsum(p["area_m2"] for p in parts)
        if abs(area - boundary["area_m2"]) > max(1e-12, area * 1e-10):
            continue
        if not used.isdisjoint(keys):
            return []
        used.update(keys)
        accepted.append({"center": center, "ring": ring, "ids": keys, "area_m2": area,
                         "points": [list(point(mesh, n)[:2]) for n in ring + [center]]})
    return accepted if used == missing else []


def proposals(mesh, links=None):
    """A missing group assignment is a review candidate, never permission to edit."""
    if (mesh.meta.get("source") != "SCAD++" or mesh.meta.get("messages")
            or mesh.meta.get("diagnostic") or not getattr(mesh, "tables", None)):
        return []
    active = set(mesh.eid) if not mesh.eindex.dense else None
    pending = []
    for number, row in group_rows(mesh):
        raw = set(row["ids"])
        retired = raw - active if active is not None else {n for n in raw if not 0 < n <= len(mesh.eid)}
        if (not 0 < len(retired) <= MAX_PARENTS or len(raw) != len(row["ids"])
                or min(retired) < 1 or max(retired) > mesh.meta["raw_elements"]):
            continue
        members = raw - retired
        if not members:
            continue
        layer = _layer(mesh, min(members))
        if layer is None:
            continue
        rigid, z = layer
        if any(not (p := _layer(mesh, key)) or p[0] != rigid or abs(p[1] - z) > EPS_METRES
               for key in members):
            continue
        pending.append((number, row, retired, members, layer))
    if not pending:
        return []
    sizes = Counter(mesh.rigid)
    result = []
    # One mesh pass, independent of how many groups share each level and property.
    by_rigid = defaultdict(list)
    for candidate in pending:
        _, _, retired, members, (rigid, _) = candidate
        if len(members) + 4 * len(retired) <= sizes[rigid]:
            by_rigid[rigid].append(candidate)
    if not by_rigid:
        return []
    levels = defaultdict(lambda: defaultdict(set))
    for i, key in enumerate(mesh.eid):
        if mesh.rigid[i] not in by_rigid or mesh.types[i] not in PERIMETER:
            continue
        if data := _layer(mesh, key):
            levels[data[0]][round(data[1] / EPS_METRES)].add(key)
    for rigid, group_list in by_rigid.items():
        layers = levels[rigid]
        for number, row, retired, members, (_, z) in group_list:
            bucket = round(z / EPS_METRES)
            plane = {n for k in range(bucket - 2, bucket + 3) for n in layers.get(k, ())
                     if abs(point(mesh, mesh.refs[mesh.offset[mesh.eindex.get(n)]])[2] - z) <= EPS_METRES}
            missing = plane - members
            if len(missing) != 4 * len(retired) or not members <= plane:
                continue
            patches = _patches(mesh, missing, links)
            if len(patches) != len(retired):
                continue
            result.append({"kind": "group", "key": number, "caption": caption(row),
                           "z_m": z, "rigidity": rigid, "before": len(members), "after": len(plane),
                           "raw": len(row["ids"]), "retired": sorted(retired),
                           "add": sorted(missing), "patches": patches, "area_m2": fsum(p["area_m2"] for p in patches)})
            if len(result) == MAX_CARDS:
                return result
    return result


def proof_folder():
    return local_folder() / "group-proof"


def local_folder():
    if "LOCALAPPDATA" in os.environ:
        return Path(os.environ["LOCALAPPDATA"]) / "UzelFEM"
    return Path.home() / ".local" / "share" / "UzelFEM"


def _identity(card):
    return {k: card[k] for k in ("key", "z_m", "rigidity", "before", "after", "retired", "add")}


def save_proof(mesh, proofs, folder=None):
    """Keep only verified observations. Never persist a file path or any write instruction."""
    folder = folder or proof_folder()
    folder.mkdir(parents=True, exist_ok=True)
    tag = fingerprint(mesh)
    target = folder / (tag + ".json")
    payload = {"schema": "uzel.group-proof.v1", "scope": tag, "groups": proofs,
               "saved_file_sha256": getattr(mesh, "digest", None)}
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False, encoding="utf-8") as f:
        temp = Path(f.name)
        json.dump(payload, f, ensure_ascii=False, allow_nan=False)
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def evidence(mesh, cards, folder=None):
    """A cached comparison can explain a fresh suggestion, but cannot create or change one."""
    if not cards:
        return cards
    tag = fingerprint(mesh)
    path = (folder or proof_folder()) / (tag + ".json")
    try:
        if path.stat().st_size > 2_000_000:
            return cards
        data = json.loads(path.read_bytes())
        if data.get("schema") != "uzel.group-proof.v1" or data["scope"] != tag:
            return cards
        # A saved project can have changed loads without a new mesh. JScript only
        # supports historical group context, explicitly labelled as such in the UI.
        if mesh.meta.get("api_version") and data.get("saved_file_sha256") != getattr(mesh, "digest", None):
            return cards
        for card in cards:
            entry = data["groups"].get(str(card["key"]))
            if not entry or entry["identity"] != _identity(card):
                continue
            if card["caption"] and card["caption"] != entry["caption"]:
                continue
            if not isinstance(entry["caption"], str) or not isinstance(entry["sentences"], list):
                continue
            if not all(isinstance(s, str) and len(s) <= 500 for s in entry["sentences"]):
                continue
            card["evidence"] = entry["sentences"][:8]
            card["caption"] = card["caption"] or entry["caption"][:160]
            parents = entry.get("parents")
            if isinstance(parents, dict) and len(parents) == len(card["patches"]):
                matched = [parents.get(str(p["center"])) for p in card["patches"]]
                if all(type(n) is int for n in matched) and sorted(matched) == card["retired"]:
                    for part, parent in zip(card["patches"], matched):
                        part["parent"] = parent
    except (OSError, ValueError, KeyError, TypeError, RecursionError, AttributeError):
        pass
    return cards


def ranges(ids):
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs(sorted(ids)))


def active_list(mesh, card):
    key = f"group_elem/{card['key']}"
    original = mesh.tables[key]["ids"]
    ids = [n for n in original if mesh.eindex.get(n) >= 0]
    projected = sorted(set(ids) | set(card["add"]))
    if (len(ids) != card["before"] or len(projected) != card["after"] or
            set(original) - set(ids) != set(card["retired"]) or
            any(mesh.eindex.get(n) < 0 for n in projected)):
        raise ValueError("Состав группы изменился. Обновите снимок.")
    return ids, projected
