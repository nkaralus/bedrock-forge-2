"""Deployable-kit planning and the slice-and-clearance audit (clean-room, pure CPU).

Cells are block-grid integers (x, y, z); the bow faces -z. A kit is modules (boxes in cells) plus optional blocks
([x, y, z, id]). Contracts: build_grid, slice_grid, render_slice, check_continuity, envelope_cells, auto_clearances,
check_clearance, slice_and_clearance_audit, audit_world_cells, forge_build_deployable_kit."""
from __future__ import annotations

import string
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import rig as rigmod
from . import spatial

Cell = Tuple[int, int, int]
AXES = ("x", "y", "z")
CLEARANCE_KINDS = ("headroom", "chain_drop", "propeller_swing")
DEFAULT_REQUIRED = ("engine_core", "deck")


def _cell(v: Any) -> Cell:
    if not (isinstance(v, (list, tuple)) and len(v) >= 3 and all(isinstance(c, int) and not isinstance(c, bool) for c in v[:3])):
        raise ValueError(f"a cell needs 3 integer coordinates, got {v!r}")
    return (v[0], v[1], v[2])


def build_grid(modules: Sequence[Dict[str, Any]], blocks: Optional[Sequence[Sequence[Any]]] = None
               ) -> Tuple[Dict[Cell, str], Dict[str, List[Cell]]]:
    """(occupancy cell -> owner, expected owner -> cells). Later writers win a contested cell, so the loser's
    cells show up as missing in check_continuity."""
    ids = [m.get("id") for m in modules]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"duplicate module ids {dup}")
    occ: Dict[Cell, str] = {}
    expected: Dict[str, List[Cell]] = {}
    for m in modules:
        o, s = _cell(m["rel"]), _cell(m["size"])
        if min(s) <= 0:
            raise ValueError(f"module {m['id']!r}: size must be positive")
        cells = [(o[0] + i, o[1] + j, o[2] + k) for i in range(s[0]) for j in range(s[1]) for k in range(s[2])]
        expected[m["id"]] = cells
        for c in cells:
            occ[c] = m["id"]
    for n, b in enumerate(blocks or []):
        c = _cell(b)
        bid = str(b[3]) if len(b) > 3 else ""
        key = f"block:{n}:{bid}"
        occ[c] = key
        expected[key] = [c]
    return occ, expected


def slice_grid(occ: Dict[Cell, str], axis: str) -> Dict[int, Dict[Tuple[int, int], str]]:
    if axis not in AXES:
        raise ValueError(f"axis must be one of {AXES}")
    a = AXES.index(axis)
    out: Dict[int, Dict[Tuple[int, int], str]] = {}
    for c, owner in occ.items():
        rest = tuple(c[i] for i in range(3) if i != a)
        out.setdefault(c[a], {})[rest] = owner  # type: ignore[assignment]
    return out


def render_slice(occ: Dict[Cell, str], axis: str, layer: int) -> List[str]:
    """ASCII slice: owners as letters (legend appended), empty cells as dots; '?' past 26 owners."""
    layers = slice_grid(occ, axis)
    if layer not in layers:
        return ["(empty layer)"]
    cells = layers[layer]
    owners = sorted(set(cells.values()))
    sym = {o: (string.ascii_uppercase[i] if i < 26 else "?") for i, o in enumerate(owners)}
    us = [k[0] for k in cells]
    vs = [k[1] for k in cells]
    rows = ["".join(sym[cells[(u, v)]] if (u, v) in cells else "." for u in range(min(us), max(us) + 1))
            for v in range(min(vs), max(vs) + 1)]
    return rows + [f"{s} = {o}" for o, s in sym.items()]


def _islands(cells: Set[Tuple[int, int]]) -> int:
    seen: Set[Tuple[int, int]] = set()
    n = 0
    for c in cells:
        if c in seen:
            continue
        n += 1
        stack = [c]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (cur[0] + d[0], cur[1] + d[1])
                if nb in cells and nb not in seen:
                    stack.append(nb)
    return n


def check_continuity(occ: Dict[Cell, str], expected: Dict[str, List[Cell]], missing_world: Set[Cell],
                     required_prefixes: Sequence[str] = DEFAULT_REQUIRED, warn_split: bool = True) -> Dict[str, Any]:
    """Every expected cell of a module with a required prefix must be present and placed; each axis' layers between
    its extremes must be contiguous (no missing_layer / empty_layer); split islands inside a layer warn."""
    errors: List[str] = []
    warnings: List[str] = []
    missing: List[List[int]] = []
    for owner, cells in sorted(expected.items()):
        if not any(owner.startswith(p) for p in required_prefixes):
            continue  # modules outside the required set are skipped (documented trap)
        lost = [c for c in cells if occ.get(c) != owner]
        refused = [c for c in cells if c in missing_world]
        if refused:
            errors.append(f"{owner}: {len(refused)} cell(s) world refused")
            missing += [list(c) for c in refused]
        if lost:
            errors.append(f"{owner}: {len(lost)} cell(s) overwritten or absent")
            missing += [list(c) for c in lost if c not in missing_world]
        mine = {c for c in cells if occ.get(c) == owner}
        for axis in AXES:
            a = AXES.index(axis)
            layers = slice_grid({c: owner for c in mine}, axis)
            if not layers:
                continue
            for lv in range(min(layers), max(layers) + 1):
                if lv not in layers:
                    errors.append(f"{owner}: missing_layer {axis}={lv}")
                elif warn_split and _islands(set(layers[lv])) > 1:
                    warnings.append(f"{owner}: split_layer {axis}={lv}")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "missing_cells": missing}


def auto_clearances(blocks: Sequence[Sequence[Any]]) -> List[Dict[str, Any]]:
    """helm/seat -> headroom (2 cells), propeller -> propeller_swing (radius 2); other blocks add nothing."""
    out: List[Dict[str, Any]] = []
    for b in blocks:
        anchor = list(_cell(b))
        bid = str(b[3]) if len(b) > 3 else ""
        if "helm" in bid or "seat" in bid:
            out.append({"kind": "headroom", "anchor": anchor, "height": 2, "id": bid})
        elif "propeller" in bid:
            out.append({"kind": "propeller_swing", "anchor": anchor, "radius": 2, "id": bid})
    return out


def envelope_cells(spec: Dict[str, Any], occ: Dict[Cell, str]) -> List[Cell]:
    """Cells that must stay empty for a clearance spec. headroom: above the anchor. chain_drop: straight down from
    the anchor to the lowest occupied layer. propeller_swing: a disc in the x/y plane at the anchor's z."""
    kind = spec.get("kind")
    if kind not in CLEARANCE_KINDS:
        raise ValueError(f"clearance kind must be one of {CLEARANCE_KINDS}, got {kind!r}")
    if "region" in spec:
        lo, hi = _cell(spec["region"][0]), _cell(spec["region"][1])
        return [(x, y, z) for x in range(lo[0], hi[0] + 1) for y in range(lo[1], hi[1] + 1) for z in range(lo[2], hi[2] + 1)]
    ax, ay, az = _cell(spec["anchor"])
    if kind == "headroom":
        return [(ax, ay + d, az) for d in range(1, int(spec.get("height", 2)) + 1)]
    if kind == "chain_drop":
        return [(ax, ay - d, az) for d in range(1, int(spec.get("depth", 3)) + 1)]
    r = int(spec.get("radius", 2))
    return [(ax + dx, ay + dy, az) for dx in range(-r, r + 1) for dy in range(-r, r + 1)
            if 0 < dx * dx + dy * dy <= r * r]


def check_clearance(spec: Dict[str, Any], occ: Dict[Cell, str]) -> Dict[str, Any]:
    if "kind" not in spec:
        raise ValueError("clearance spec needs 'kind'")
    if "anchor" not in spec and "region" not in spec:
        raise ValueError("clearance spec needs 'anchor' or 'region'")
    allowed = tuple(spec.get("allow", ()))
    own = occ.get(_cell(spec["anchor"])) if "anchor" in spec else None
    blocked = [{"cell": list(c), "owner": occ[c]} for c in envelope_cells(spec, occ)
               if c in occ and occ[c] != own and not occ[c].startswith(allowed)]
    return {"kind": spec["kind"], "ok": not blocked, "blocked": blocked, "id": spec.get("id", "")}


def slice_and_clearance_audit(modules: Sequence[Dict[str, Any]], blocks: Optional[Sequence[Sequence[Any]]] = None,
                              clearances: Optional[Sequence[Dict[str, Any]]] = None,
                              world_cells: Optional[Sequence[Sequence[Any]]] = None,
                              required_prefixes: Sequence[str] = DEFAULT_REQUIRED, auto: bool = True,
                              warn_split: bool = True) -> Dict[str, Any]:
    occ, expected = build_grid(modules, blocks)
    missing_world = {_cell(c) for c in (world_cells or [])}
    cont = check_continuity(occ, expected, missing_world, required_prefixes, warn_split)
    specs = list(clearances or []) + (auto_clearances(blocks or []) if auto else [])
    checks = [check_clearance(s, occ) for s in specs]
    return {"ok": cont["ok"] and all(c["ok"] for c in checks), "continuity": cont, "clearances": checks,
            "cells": len(occ), "owners": len(expected)}


def audit_world_cells(rows: Sequence[Sequence[Any]], required_prefixes: Sequence[str] = DEFAULT_REQUIRED,
                      clearances: Optional[Sequence[Dict[str, Any]]] = None, auto: bool = True,
                      warn_split: bool = True) -> Dict[str, Any]:
    """rows: [x, y, z, owner, placed?]. Only placed cells are valid; unplaced planned cells are 'world refused'."""
    occ: Dict[Cell, str] = {}
    expected: Dict[str, List[Cell]] = {}
    refused: Set[Cell] = set()
    blocks: List[Sequence[Any]] = []
    for r in rows:
        c, owner = _cell(r), str(r[3])
        expected.setdefault(owner, []).append(c)
        if len(r) > 4 and not r[4]:
            refused.add(c)
        else:
            occ[c] = owner
            blocks.append(r)
    cont = check_continuity(occ, expected, refused, required_prefixes, warn_split)
    specs = list(clearances or []) + (auto_clearances(blocks) if auto else [])
    checks = [check_clearance(s, occ) for s in specs]
    return {"ok": cont["ok"] and all(c["ok"] for c in checks), "continuity": cont, "clearances": checks, "placed": len(occ)}


# ------------------------------------------------------------------ kit -> rig

def kit_rig(name: str, modules: Sequence[Dict[str, Any]], scale: float = 16.0,
            roots: Optional[Sequence[str]] = None) -> rigmod.CanonicalRig:
    """One part per module (cells * scale px). Non-root modules hang off the first root so the tree is valid."""
    if not (isinstance(scale, (int, float)) and 0 < scale <= 64):
        raise ValueError("scale must be within (0, 64] px per cell")
    ids = [m["id"] for m in modules]
    root_ids = list(roots) if roots else [i for i in ids if i.startswith(("engine_core", "helm"))] or ids[:1]
    if not root_ids or any(r not in ids for r in root_ids):
        raise ValueError(f"kit roots {root_ids} must be module ids")
    parts = []
    for m in modules:
        o, s = _cell(m["rel"]), _cell(m["size"])
        part = {"id": m["id"], "min": [c * scale for c in o], "size": [c * scale for c in s]}
        if m["id"] != root_ids[0]:
            part["parent"] = m.get("parent", root_ids[0])
        parts.append(part)
    return rigmod.load_rig({"name": name, "parts": parts})


def build_deployable_kit(name: str, modules: Sequence[Dict[str, Any]], blocks: Optional[Sequence[Sequence[Any]]] = None,
                         clearances: Optional[Sequence[Dict[str, Any]]] = None, allow_overlap: Optional[Sequence[Any]] = None,
                         baseline: Optional[rigmod.CanonicalRig] = None, modified: Optional[Sequence[str]] = None,
                         required_prefixes: Sequence[str] = DEFAULT_REQUIRED, scale: float = 16.0,
                         world_cells: Optional[Sequence[Sequence[Any]]] = None) -> Tuple[rigmod.CanonicalRig, Dict[str, Any]]:
    """Fail closed unless: slice/clearance audit passes; every module is flush (0 px gap) with a neighbour; the contact
    graph reaches every module from the engine core/helm; and, given a baseline rig, nothing outside `modified`
    changed (residual invariance). Returns (rig, report)."""
    audit = slice_and_clearance_audit(modules, blocks, clearances, world_cells, required_prefixes)
    rig = kit_rig(name, modules, scale)
    roots = [p.id for p in rig.parts if p.parent is None]
    contact = spatial.contact_graph_audit([{"id": p.id, "parent": p.parent, "min": p.min, "size": p.size} for p in rig.parts],
                                          gap_threshold=1e-9, overlap_tolerance=1e-9, roots=roots, allow_overlap=allow_overlap)
    errors: List[str] = []
    if not audit["ok"]:
        errors.append("slice/clearance audit failed: " + "; ".join(
            audit["continuity"]["errors"] + [f"{c['kind']} blocked by {c['blocked'][0]['owner']}" for c in audit["clearances"] if not c["ok"]]))
    if contact["floating"]:
        errors.append(f"modules not flush with the engine core/helm contact graph: {contact['floating']}")
    boxes = [(p.id, rigmod.box_of(p)) for p in rig.parts]
    overlaps = [[x[0], y[0]] for i, x in enumerate(boxes) for y in boxes[i + 1:]
                if spatial.overlap_depths(x[1], y[1]) and not spatial._allowed(allow_overlap or [], x[0], y[0])]
    if contact["penetrations"] or overlaps:  # kit modules may not nest, even parent into child
        errors.append(f"modules interpenetrate: {overlaps or contact['penetrations']}")
    residual: Optional[Dict[str, Any]] = None
    if baseline is not None:
        residual = spatial.residual_invariance_guard(spatial.snapshot_rig(baseline), spatial.snapshot_rig(rig),
                                                     modified=[f"part:{m}" for m in (modified or [])])
        if not residual["ok"]:
            errors.append(f"residual invariance violated: {residual['drift'] + residual['unexpected_added'] + residual['unexpected_removed']}")
    if errors:
        raise ValueError("; ".join(errors))
    return rig, {"audit": audit, "contact": contact, "residual": residual}
