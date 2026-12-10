"""Exact spatial and failure facts computed in Python before a reasoning model runs, so DeepSeek reads numbers
instead of doing coordinate arithmetic in-weights."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import rig as rigmod, spatial


def _gaps_and_overlaps(rig: rigmod.CanonicalRig) -> Dict[str, Any]:
    boxes = {p.id: spatial._box({"min": p.min, "size": p.size}) for p in rig.parts}
    ids = [p.id for p in rig.parts]
    parent = {p.id: p.parent for p in rig.parts}
    pairs = []
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            gap = spatial.box_gap(boxes[a], boxes[b])
            depths = spatial.overlap_depths(boxes[a], boxes[b])
            rel = "parent_child" if parent[a] == b or parent[b] == a else "other"
            if gap > 0 and gap <= 8:
                pairs.append({"a": a, "b": b, "gap_px": round(gap, 4), "relation": rel})
            elif depths is not None:
                pairs.append({"a": a, "b": b, "overlap_px": [round(d, 4) for d in depths], "min_overlap_px": round(min(depths), 4), "relation": rel})
    return {"pairs": pairs[:40], "pair_count": len(pairs)}


def rig_facts(rig: rigmod.CanonicalRig) -> Dict[str, Any]:
    lo, hi = rigmod.rig_bounds(rig)
    contact = spatial.contact_graph_of_rig(rig)
    return {"rig": rig.name, "revision": rig.revision, "parts": len(rig.parts), "part_ids": [p.id for p in rig.parts],
            "bounds_min": [round(v, 4) for v in lo], "bounds_max": [round(v, 4) for v in hi],
            "size_px": [round(hi[i] - lo[i], 4) for i in range(3)], "floating": contact["floating"],
            "penetrations": contact["penetrations"][:20], "motion_points": len(rig.motion_points),
            "axes": "+X east, +Y up, +Z south (FRONT faces -Z); every number is px", **_gaps_and_overlaps(rig)}


def spatial_context(root: Optional[Path], rig: Optional[str] = None, limit: int = 3) -> Dict[str, Any]:
    """Facts for the named rig, or the first `limit` rigs under src/rigs. Unreadable rigs are reported, not skipped silently."""
    if root is None or not (Path(root) / "src" / "rigs").is_dir():
        return {"rigs": [], "errors": []}
    files = [Path(root) / "src" / "rigs" / f"{rig}.rig.json"] if rig else sorted((Path(root) / "src" / "rigs").glob("*.rig.json"))[:limit]
    rigs, errors = [], []
    for f in files:
        try:
            rigs.append(rig_facts(rigmod.load_rig(json.loads(f.read_text(encoding="utf-8")))))
        except (OSError, ValueError, rigmod.RigError) as e:
            errors.append(f"{f.name}: {str(e)[:120]}")
    return {"rigs": rigs, "errors": errors}


def known_ids(ctx: Dict[str, Any]) -> Dict[str, List[str]]:
    return {r["rig"]: r["part_ids"] for r in ctx.get("rigs", [])}


def failure_counts(rows: Sequence[Dict[str, Any]], flags: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """Exact counts over the usage log window; DeepSeek never counts rows itself."""
    rows = list(rows)
    failed = [r for r in rows if not r.get("ok")]
    by = Counter((r.get("tool", "?"), r.get("gate_code") or "ERR") for r in failed)
    return {"rows": len(rows), "failed": len(failed), "passed": len(rows) - len(failed),
            "by_tool_code": [{"tool": t, "code": c, "count": n} for (t, c), n in by.most_common(8)],
            "flagged": [{"tool": f.get("tool"), "code": f.get("gate_code"), "count": f.get("count"), "kind": f.get("kind")} for f in flags]}


def audit_context(root: Optional[Path], rows: Sequence[Dict[str, Any]], rig: Optional[str] = None) -> str:
    return json.dumps({"precomputed_spatial_facts": spatial_context(root, rig), "failure_counts": failure_counts(rows)}, separators=(",", ":"))
