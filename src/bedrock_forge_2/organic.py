"""Organic mesh builder (clean-room): Gaussian density field -> surface nets -> Taubin smoothing -> cuboid compile.

Bedrock geometry is cuboids, so the smooth mesh is the sculpting/analysis surface and `field_cubes` compiles the
same field into per-bone greedy-merged boxes. Pure Python; the grid is capped so a build stays interactive."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence, Tuple

from . import rig as rigmod

MAX_GRID_POINTS = 120_000
Vec = Tuple[float, float, float]


class OrganicError(ValueError):
    pass


def _dist_outside(pt: Sequence[float], lo: Sequence[float], hi: Sequence[float]) -> float:
    return math.sqrt(sum(max(lo[i] - pt[i], pt[i] - hi[i], 0.0) ** 2 for i in range(3)))


def build_field(rig: rigmod.CanonicalRig, cell: float, sigma: float) -> Dict[str, Any]:
    """Density 1 inside any part box, falling off as exp(-(d/sigma)^2) outside (union by max). The grid is padded
    by 3 sigma so the field is ~0 on the border and the iso-surface is closed."""
    if not (isinstance(cell, (int, float)) and cell > 0 and math.isfinite(cell)):
        raise OrganicError("cell must be a positive finite number")
    if not (isinstance(sigma, (int, float)) and sigma > 0 and math.isfinite(sigma)):
        raise OrganicError("sigma must be a positive finite number")
    if sigma < 0.5 * cell:
        raise OrganicError(f"sigma {sigma} is below half the cell size {cell}: the field would be under-sampled and "
                           "the surface not watertight; raise sigma or cell")
    lo, hi = rigmod.rig_bounds(rig)
    pad = 3 * sigma + cell
    origin = [lo[i] - pad for i in range(3)]
    n = [int(math.ceil((hi[i] + pad - origin[i]) / cell)) + 1 for i in range(3)]
    if n[0] * n[1] * n[2] > MAX_GRID_POINTS:
        raise OrganicError(f"grid {n} exceeds {MAX_GRID_POINTS} points; increase cell")
    boxes = [layer for p in rig.parts for layer in rigmod.part_layers(p)]    # tapered parts contribute their stepped layers
    inv = 1.0 / (sigma * sigma)
    f = [[[0.0] * n[2] for _ in range(n[1])] for _ in range(n[0])]
    for i in range(n[0]):
        for j in range(n[1]):
            for k in range(n[2]):
                pt = (origin[0] + i * cell, origin[1] + j * cell, origin[2] + k * cell)
                best = 0.0
                for blo, bhi in boxes:
                    d = _dist_outside(pt, blo, bhi)
                    v = 1.0 if d == 0 else math.exp(-d * d * inv)
                    if v > best:
                        best = v
                        if best == 1.0:
                            break
                f[i][j][k] = best
    return {"origin": origin, "cell": cell, "n": n, "f": f}


def surface_net(field: Dict[str, Any], level: float = 0.5) -> Tuple[List[Vec], List[Tuple[int, int, int]]]:
    """Closed triangle mesh of the iso-surface at `level` (naive surface nets: one vertex per crossing cell)."""
    f, n, o, h = field["f"], field["n"], field["origin"], field["cell"]
    corners = [(a, b, c) for a in (0, 1) for b in (0, 1) for c in (0, 1)]
    edges = [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)]
    vid: Dict[Tuple[int, int, int], int] = {}
    verts: List[Vec] = []
    for i in range(n[0] - 1):
        for j in range(n[1] - 1):
            for k in range(n[2] - 1):
                vals = [f[i + a][j + b][k + c] - level for a, b, c in corners]
                if all(v >= 0 for v in vals) or all(v < 0 for v in vals):
                    continue
                acc, cnt = [0.0, 0.0, 0.0], 0
                for e0, e1 in edges:
                    v0, v1 = vals[e0], vals[e1]
                    if (v0 >= 0) != (v1 >= 0):
                        t = v0 / (v0 - v1)
                        p0, p1 = corners[e0], corners[e1]
                        for ax in range(3):
                            acc[ax] += p0[ax] + t * (p1[ax] - p0[ax])
                        cnt += 1
                vid[(i, j, k)] = len(verts)
                verts.append((o[0] + (i + acc[0] / cnt) * h, o[1] + (j + acc[1] / cnt) * h, o[2] + (k + acc[2] / cnt) * h))
    faces: List[Tuple[int, int, int]] = []

    def quad(cells: List[Tuple[int, int, int]], flip: bool) -> None:
        ids = [vid[c] for c in cells]
        a, b, c, d = ids if not flip else ids[::-1]
        faces.append((a, b, c))
        faces.append((a, c, d))
    for i in range(1, n[0] - 1):
        for j in range(1, n[1] - 1):
            for k in range(1, n[2] - 1):
                s0 = f[i][j][k] >= level
                for ax in range(3):
                    nxt = [i, j, k]
                    nxt[ax] += 1
                    if nxt[0] >= n[0] or nxt[1] >= n[1] or nxt[2] >= n[2]:
                        continue
                    s1 = f[nxt[0]][nxt[1]][nxt[2]] >= level
                    if s0 == s1:
                        continue
                    u, v = (ax + 1) % 3, (ax + 2) % 3
                    cells = []
                    for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        c = [i, j, k]
                        c[u] -= 1 - du
                        c[v] -= 1 - dv
                        cells.append(tuple(c))
                    if all(c in vid for c in cells):
                        quad(cells, flip=not s0)  # type: ignore[arg-type]
    return verts, faces


def mesh_stats(verts: Sequence[Vec], faces: Sequence[Tuple[int, int, int]]) -> Dict[str, Any]:
    """Watertight check: every edge is shared by exactly two faces; Euler characteristic V-E+F; volume."""
    edge_count: Dict[Tuple[int, int], int] = {}
    for a, b, c in faces:
        for e in ((a, b), (b, c), (c, a)):
            key = (min(e), max(e))
            edge_count[key] = edge_count.get(key, 0) + 1
    closed = bool(faces) and all(v == 2 for v in edge_count.values())
    used = {i for f in faces for i in f}
    parent = {i: i for i in used}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, c in faces:
        parent[find(a)] = find(b)
        parent[find(b)] = find(c)
    comps = len({find(i) for i in used})
    vol = 0.0
    for a, b, c in faces:
        pa, pb, pc = verts[a], verts[b], verts[c]
        vol += (pa[0] * (pb[1] * pc[2] - pb[2] * pc[1]) - pa[1] * (pb[0] * pc[2] - pb[2] * pc[0]) + pa[2] * (pb[0] * pc[1] - pb[1] * pc[0])) / 6
    return {"vertices": len(used), "edges": len(edge_count), "faces": len(faces), "watertight": closed,
            "euler": len(used) - len(edge_count) + len(faces), "components": comps, "volume": round(vol, 6)}


def taubin_smooth(verts: List[Vec], faces: Sequence[Tuple[int, int, int]], passes: int = 5, lam: float = 0.5,
                  mu: float = -0.53) -> List[Vec]:
    """Volume-preserving smoothing: alternate a shrinking (lam) and an inflating (mu) Laplacian step."""
    if passes <= 0:
        return list(verts)
    nbr: Dict[int, set] = {}
    for a, b, c in faces:
        for x, y in ((a, b), (b, c), (c, a)):
            nbr.setdefault(x, set()).add(y)
            nbr.setdefault(y, set()).add(x)
    cur = [list(v) for v in verts]
    for _ in range(passes):
        for factor in (lam, mu):
            nxt = [list(v) for v in cur]
            for i, ns in nbr.items():
                avg = [sum(cur[j][ax] for j in ns) / len(ns) for ax in range(3)]
                for ax in range(3):
                    nxt[i][ax] = cur[i][ax] + factor * (avg[ax] - cur[i][ax])
            cur = nxt
    return [tuple(v) for v in cur]  # type: ignore[misc]


def build_organic_mesh(rig: rigmod.CanonicalRig, cell: float = 0, sigma: float = 0, level: float = 0.5,
                       detail_level: int = 1) -> Dict[str, Any]:
    """detail_level 0..3: 0 raw surface nets, then 5/10/15 Taubin passes. cell/sigma default from the rig extent."""
    if not (isinstance(detail_level, int) and not isinstance(detail_level, bool) and 0 <= detail_level <= 3):
        raise OrganicError("detail_level must be an int within 0..3")
    if not (0 < level < 1):
        raise OrganicError("level must be within (0, 1)")
    lo, hi = rigmod.rig_bounds(rig)
    extent = max(hi[i] - lo[i] for i in range(3))
    cell = cell or max(0.5, extent / 32)
    sigma = sigma or max(cell, 0.75)
    field = build_field(rig, cell, sigma)
    verts, faces = surface_net(field, level)
    if not faces:
        raise OrganicError("no surface at this level; the field is empty or entirely above/below it")
    raw = mesh_stats(verts, faces)
    smooth = taubin_smooth(verts, faces, passes=5 * detail_level)
    stats = mesh_stats(smooth, faces)
    if not stats["watertight"]:
        raise OrganicError(f"mesh is not watertight (euler {stats['euler']}); raise sigma or lower detail")
    return {"params": {"cell": cell, "sigma": sigma, "level": level, "detail_level": detail_level},
            "stats": {**stats, "raw_volume": raw["volume"]},
            "vertices": [[round(c, 4) for c in v] for v in smooth], "faces": [list(f) for f in faces]}


# ------------------------------------------------------------------ cuboid compile

def field_cubes(rig: rigmod.CanonicalRig, cell: float, sigma: float, level: float = 0.5,
                max_cubes: int = 400) -> Dict[str, List[Dict[str, List[float]]]]:
    """Occupied field voxels -> greedy-merged boxes grouped by the nearest part (bone name)."""
    field = build_field(rig, cell, sigma)
    f, n, o, h = field["f"], field["n"], field["origin"], field["cell"]
    boxes = {p.id: rigmod.part_layers(p) for p in rig.parts}
    owner: Dict[Tuple[int, int, int], str] = {}
    for i in range(n[0]):
        for j in range(n[1]):
            for k in range(n[2]):
                if f[i][j][k] >= level:
                    c = (o[0] + i * h, o[1] + j * h, o[2] + k * h)
                    owner[(i, j, k)] = min(boxes, key=lambda pid: (min(_dist_outside(c, *b) for b in boxes[pid]), pid))
    done: set = set()
    out: Dict[str, List[Dict[str, List[float]]]] = {}
    total = 0
    for key in sorted(owner):
        if key in done:
            continue
        who = owner[key]
        i, j, k = key

        def free(a: int, b: int, c: int) -> bool:
            return owner.get((a, b, c)) == who and (a, b, c) not in done
        ei = 1
        while free(i + ei, j, k):
            ei += 1
        ek = 1
        while all(free(i + d, j, k + ek) for d in range(ei)):
            ek += 1
        ej = 1
        while all(free(i + d, j + ej, k + e) for d in range(ei) for e in range(ek)):
            ej += 1
        for d in range(ei):
            for e in range(ek):
                for g in range(ej):
                    done.add((i + d, j + g, k + e))
        out.setdefault(who, []).append({"origin": [round(o[0] + (i - 0.5) * h, 4), round(o[1] + (j - 0.5) * h, 4),
                                                   round(o[2] + (k - 0.5) * h, 4)],
                                        "size": [round(ei * h, 4), round(ej * h, 4), round(ek * h, 4)]})
        total += 1
        if total > max_cubes:
            raise OrganicError(f"organic compile needs more than {max_cubes} cubes; increase cell")
    return out
