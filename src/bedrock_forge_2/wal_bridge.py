"""Bridge between bedrock-forge-2 projects and subnetbus v1.1.0 (WAL state, scene_sha256 drift, 3D Registry.sync_nodes, and rag_remediation)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from subnetbus import Registry
from subnetbus.wal_bus import SubnetBusWAL


def compute_scene_sha256(root: Path) -> str:
    """Deterministic SHA-256 over all files under BP/ and RP/."""
    h = hashlib.sha256()
    root = Path(root)
    for top in ("BP", "RP"):
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                h.update(rel.encode("utf-8"))
                h.update(b"\0")
                h.update(p.read_bytes())
                h.update(b"\0")
    return h.hexdigest()


def _ensure_forge_meta(db_path: Path) -> sqlite3.Connection:
    # Ensure SubnetBusWAL initializes its WAL schema first
    wal = SubnetBusWAL(str(db_path), str(db_path.parent / "BP" / "manifest.json"))
    if hasattr(wal, "close"):
        wal.close()
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS forge_checkpoints ("
        "revision_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "op TEXT NOT NULL, "
        "scene_sha256 TEXT NOT NULL, "
        "summary TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.commit()
    return conn


def check_drift(root: Path) -> Dict[str, Any]:
    """Compare on-disk BP/+RP/ scene_sha256 against the latest recorded WAL checkpoint."""
    root = Path(root)
    db_path = root / ".forge_bus.sqlite"
    actual = compute_scene_sha256(root)
    if not db_path.is_file():
        return {"drifted": False, "revision_id": 0, "expected_sha256": actual, "actual_sha256": actual}
    conn = _ensure_forge_meta(db_path)
    try:
        row = conn.execute(
            "SELECT revision_id, scene_sha256 FROM forge_checkpoints ORDER BY revision_id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return {"drifted": False, "revision_id": 0, "expected_sha256": actual, "actual_sha256": actual}
    rev_id, expected = int(row[0]), str(row[1])
    return {
        "drifted": expected != actual,
        "revision_id": rev_id,
        "expected_sha256": expected,
        "actual_sha256": actual,
    }


def record_checkpoint(root: Path, op: str, status: str = "OK", summary: str = "", slot: str = "") -> Dict[str, Any]:
    """Increment revision_id and record scene_sha256 + checkpoint in <project>/.forge_bus.sqlite."""
    root = Path(root)
    db_path = root / ".forge_bus.sqlite"
    sha = compute_scene_sha256(root)
    conn = _ensure_forge_meta(db_path)
    try:
        meta_summary = json.dumps({"status": status, "slot": slot, "summary": summary})
        cur = conn.execute(
            "INSERT INTO forge_checkpoints (op, scene_sha256, summary) VALUES (?, ?, ?)",
            (op, sha, meta_summary),
        )
        conn.commit()
        rev_id = int(cur.lastrowid)
    finally:
        conn.close()
    return {"revision_id": rev_id, "scene_sha256": sha, "op": op, "status": status, "slot": slot}


def record_mutation(root: Path, op: str, summary: str = "") -> Dict[str, Any]:
    """Increment revision_id and record scene_sha256 + checkpoint in <project>/.forge_bus.sqlite."""
    return record_checkpoint(root, op, status="OK", summary=summary)


def sync_geo_nodes(model: Dict[str, Any]) -> Dict[str, Any]:
    """Sync .geo.json bone/cube 3D AABB bounds through subnetbus.Registry.sync_nodes(...)."""
    reg = Registry()
    nodes: List[Dict[str, Any]] = []
    geo_list = model.get("minecraft:geometry") or []
    bones = geo_list[0].get("bones", []) if geo_list and isinstance(geo_list[0], dict) else []
    for bone in bones:
        bname = bone.get("name", "bone")
        cubes = bone.get("cubes") or []
        if not cubes:
            continue
        xs, ys, zs = [], [], []
        for c in cubes:
            o = c.get("origin", [0, 0, 0])
            s = c.get("size", [0, 0, 0])
            xs.extend([float(o[0]), float(o[0]) + float(s[0])])
            ys.extend([float(o[1]), float(o[1]) + float(s[1])])
            zs.extend([float(o[2]), float(o[2]) + float(s[2])])
        nodes.append({
            "name": bname,
            "subnet": "forge_geo",
            "bounds": [[min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]],
        })
    if hasattr(reg, "sync_nodes"):
        try:
            reg.sync_nodes(nodes)
        except TypeError:
            pass
    return {"synced": len(nodes), "subnet": "10.2.2.0/24"}


def build_rag_remediation(gate: str, error: str) -> Dict[str, Any]:
    """Build a structured subnetbus-compatible rag_remediation envelope for gate failures."""
    err_l = error.lower()
    if "floating" in err_l:
        rule = "all cubes must form one connected body (>= 0.5px overlap with parent)"
        formula = "shift child origin toward parent face by >= 0.5 px"
        patch = {"action": "overlap_parent", "min_overlap_px": 0.5}
    elif "flat" in err_l or "albedo" in err_l:
        rule = "entity textures must have >= 30 distinct colors and <= 10% single-color dominance"
        formula = "run pbr_painter.paint_entity_pbr(geo_path, out_dir, stem)"
        patch = {"action": "paint_entity_pbr", "min_distinct_colors": 30}
    else:
        rule = "model must satisfy Bedrock geometry, UV, and texture_set 1.21.30 contracts"
        formula = "fix reported validation error and re-run model_validate -> render_rig_views -> visual_gate_check"
        patch = {"action": "revalidate", "gate": gate}
    return {
        "gate": gate,
        "rule": rule,
        "fix_formula": formula,
        "golden_example": "pbr_painter.paint_entity_pbr(geo_path, out_dir, stem, preset='dragon')",
        "computed_valid_patch": patch,
    }
