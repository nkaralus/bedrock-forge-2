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


def current_state(root: Optional[Path]) -> tuple[int, str]:
    """Return (revision_id, scene_sha256) for a project root without mutating it."""
    if root is None:
        return (0, "")
    root = Path(root)
    if not root.is_dir():
        return (0, "")
    sha = compute_scene_sha256(root)
    db_path = root / ".forge_bus.sqlite"
    if not db_path.is_file():
        return (0, sha)
    conn = _ensure_forge_meta(db_path)
    try:
        row = conn.execute(
            "SELECT revision_id FROM forge_checkpoints ORDER BY revision_id DESC LIMIT 1"
        ).fetchone()
        rev = int(row[0]) if row else 0
    finally:
        conn.close()
    return (rev, sha)


def record_scrapyard_receipt(db_path: Path, record: Dict[str, Any]) -> None:
    """Write a structured scrapyard trajectory receipt into SQLite WAL using BEGIN IMMEDIATE."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS scrapyard_telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                session_id TEXT NOT NULL,
                ai_family TEXT NOT NULL,
                engine TEXT NOT NULL,
                repo_path TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                base_revision INTEGER NOT NULL,
                scene_sha256 TEXT NOT NULL,
                model_fingerprint TEXT NOT NULL,
                error_code TEXT,
                outcome TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )"""
        )
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """INSERT INTO scrapyard_telemetry
               (timestamp, session_id, ai_family, engine, repo_path, tool_name,
                base_revision, scene_sha256, model_fingerprint, error_code, outcome, payload_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(record.get("timestamp") or ""),
                str(record.get("session_id") or ""),
                str(record.get("ai_family") or ""),
                str(record.get("engine") or "bedrock-forge-2"),
                str(record.get("repo_path") or ""),
                str(record.get("tool_name") or ""),
                int(record.get("base_revision") or 0),
                str(record.get("scene_sha256") or ""),
                str(record.get("model_fingerprint") or ""),
                record.get("error_code"),
                str(record.get("outcome") or "PASS"),
                json.dumps(record, ensure_ascii=False),
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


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


def build_rag_remediation(gate: str, error: str, rag2_url: str = "") -> Dict[str, Any]:
    """Build a structured subnetbus-compatible rag_remediation envelope (top 3 verified fixes first)."""
    top_fixes: List[Dict[str, Any]] = []
    if rag2_url:
        try:
            import urllib.parse
            import urllib.request
            qs = urllib.parse.urlencode({"q": f"{gate} {error}"[:160], "limit": 3})
            with urllib.request.urlopen(f"{rag2_url}/api/refinery/query?{qs}", timeout=2) as r:
                data = json.loads(r.read())
                for rec in (data.get("recipes") or data.get("pure_steel") or [])[:3]:
                    top_fixes.append({
                        "gate": rec.get("gate", gate),
                        "rule": rec.get("rule_text") or rec.get("root_cause_rule", ""),
                        "fix_formula": rec.get("fix_formula") or rec.get("sop_rule", ""),
                        "golden_example": rec.get("golden_packet_json") or rec.get("working_json_or_code", ""),
                    })
        except Exception:
            pass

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
    out = {
        "gate": gate,
        "rule": rule,
        "fix_formula": formula,
        "golden_example": "pbr_painter.paint_entity_pbr(geo_path, out_dir, stem, preset='dragon')",
        "computed_valid_patch": patch,
    }
    if top_fixes:
        out["verified_recipes"] = top_fixes[:3]
    return out


def build_shop_ticket(
    *,
    layer: str,
    gate: str,
    code: str,
    message: str,
    root: Optional[Path] = None,
    target_file: str = "",
    entity_or_bone: str = "",
    measured: Any = None,
    expected_bound: Any = None,
    model_fingerprint: str = "",
    rag2_url: str = "",
    next_tool_hint: str = "",
    computed_valid_patch: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a canonical mule.shop_ticket/v1 rejection payload for bedrock-forge-2."""
    rev, sha = current_state(root)
    rem = build_rag_remediation(gate, message, rag2_url=rag2_url)
    tid = "tkt-" + hashlib.sha256(f"{layer}|{code}|{entity_or_bone}|{target_file}|{message[:160]}".encode()).hexdigest()[:16]
    return {
        "schema": "mule.shop_ticket/v1",
        "ticket_id": tid,
        "state_anchor": {
            "engine": "bedrock-forge-2",
            "base_revision": rev,
            "scene_sha256": sha,
            "model_fingerprint": model_fingerprint,
        },
        "fault": {
            "layer": layer,
            "gate": gate,
            "code": code,
            "severity": "ERROR",
            "message": message[:600],
        },
        "locus": {
            "target_file": target_file,
            "node_ip": "",
            "entity_or_bone": entity_or_bone,
            "measured": measured,
            "expected_bound": expected_bound,
        },
        "remediation": {
            "computed_valid_patch": computed_valid_patch if computed_valid_patch is not None else rem.get("computed_valid_patch"),
            "top_rag_recipes": rem.get("verified_recipes", [])[:3],
            "next_tool_hint": next_tool_hint,
        },
    }


def check_bp_rp_parity(root: Path) -> List[Dict[str, Any]]:
    """Verify BP/RP manifest UUID/version links, loot_tables IDs, and @minecraft/server script parity."""
    import re
    from .pack_resolver import resolve_pack_roots

    root = Path(root)
    errors: List[Dict[str, Any]] = []
    pairs = resolve_pack_roots(root)
    if not pairs:
        pairs = [(root / "BP", root / "RP")]

    for bp_root, rp_root in pairs:
        bp_man_p = (bp_root / "manifest.json") if bp_root else None
        rp_man_p = (rp_root / "manifest.json") if rp_root else None

        bp_man: Dict[str, Any] = {}
        rp_man: Dict[str, Any] = {}
        if bp_man_p and bp_man_p.is_file():
            try:
                bp_man = json.loads(bp_man_p.read_text(encoding="utf-8"))
            except Exception as e:
                errors.append({"code": "BP_MANIFEST_INVALID", "file": bp_man_p.relative_to(root).as_posix(), "message": str(e)})
        if rp_man_p and rp_man_p.is_file():
            try:
                rp_man = json.loads(rp_man_p.read_text(encoding="utf-8"))
            except Exception as e:
                errors.append({"code": "RP_MANIFEST_INVALID", "file": rp_man_p.relative_to(root).as_posix(), "message": str(e)})

        # 1. BP <-> RP UUID / version dependency link
        rp_hdr = rp_man.get("header") or {}
        rp_uuid = rp_hdr.get("uuid")
        rp_ver = rp_hdr.get("version")
        bp_deps = bp_man.get("dependencies") or []
        bp_rel = bp_man_p.relative_to(root).as_posix() if bp_man_p else "BP/manifest.json"
        if rp_uuid and isinstance(bp_deps, list):
            for dep in bp_deps:
                if isinstance(dep, dict) and "uuid" in dep:
                    if dep["uuid"] != rp_uuid:
                        errors.append({
                            "code": "BP_RP_UUID_MISMATCH",
                            "file": bp_rel,
                            "message": f"BP dependency uuid {dep['uuid']} != RP header.uuid {rp_uuid}",
                        })
                    elif rp_ver and dep.get("version") != rp_ver:
                        errors.append({
                            "code": "BP_RP_VERSION_MISMATCH",
                            "file": bp_rel,
                            "message": f"BP dependency version {dep.get('version')} != RP header.version {rp_ver}",
                        })

        # 2. BP/loot_tables/*.json identifier validation
        if bp_root and (bp_root / "loot_tables").is_dir():
            lt_dir = bp_root / "loot_tables"
            id_re = re.compile(r"^[a-z0-9_]+:[a-z0-9_./-]+$")

            def _walk_lt(obj: Any, rel: str) -> None:
                if isinstance(obj, dict):
                    if "name" in obj and obj.get("type") in ("item", "loot_table", None) and isinstance(obj["name"], str):
                        nm = obj["name"]
                        if nm == "minecraft:rooted_dirt" or (":" in nm and not id_re.fullmatch(nm)):
                            errors.append({
                                "code": "LOOT_TABLE_INVALID_ID",
                                "file": rel,
                                "message": f"Invalid Bedrock loot_table identifier {nm!r}",
                            })
                    for v in obj.values():
                        _walk_lt(v, rel)
                elif isinstance(obj, list):
                    for v in obj:
                        _walk_lt(v, rel)

            for ltp in sorted(lt_dir.rglob("*.json")):
                try:
                    _walk_lt(json.loads(ltp.read_text(encoding="utf-8")), ltp.relative_to(root).as_posix())
                except Exception as e:
                    errors.append({"code": "LOOT_TABLE_JSON_ERROR", "file": ltp.relative_to(root).as_posix(), "message": str(e)})

        # 3. BP/scripts/*.js @minecraft/server & @minecraft/server-ui import parity
        if bp_root and (bp_root / "scripts").is_dir():
            sc_dir = bp_root / "scripts"
            pinned = {
                d.get("module_name"): str(d.get("version") or "")
                for d in bp_deps if isinstance(d, dict) and d.get("module_name")
            }
            imp_re = re.compile(r"""from\s+["'](@minecraft/server(?:-ui)?)["']""")
            for js in sorted(sc_dir.rglob("*.js")):
                rel = js.relative_to(root).as_posix()
                txt = js.read_text(encoding="utf-8", errors="replace")
                for mod in set(imp_re.findall(txt)):
                    if mod not in pinned:
                        errors.append({
                            "code": "SCRIPT_MODULE_UNPINNED",
                            "file": rel,
                            "message": f"Script imports {mod} without matching dependency in {bp_rel}",
                        })
                    elif "-beta" in pinned[mod].lower():
                        errors.append({
                            "code": "SCRIPT_BETA_FORBIDDEN",
                            "file": rel,
                            "message": f"Pinned module {mod} uses forbidden -beta version {pinned[mod]}",
                        })
    return errors


def build_session_grammar_context(
    geo_path: Path | str,
    bus_db_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Extract exact valid bone_names, cube_identifiers, bounds, and free subnetbus IPs for GBNF compilation."""
    gp = Path(geo_path)
    bone_names: List[str] = []
    cube_identifiers: List[str] = []
    tw = th = 0
    vb_w = vb_h = 0.0
    if gp.is_file():
        try:
            doc = json.loads(gp.read_text(encoding="utf-8"))
            geos = doc.get("minecraft:geometry") or []
            if isinstance(geos, list) and geos and isinstance(geos[0], dict):
                desc = geos[0].get("description") or {}
                tw = int(desc.get("texture_width") or 0)
                th = int(desc.get("texture_height") or 0)
                vb_w = float(desc.get("visible_bounds_width") or 0.0)
                vb_h = float(desc.get("visible_bounds_height") or 0.0)
                for b in geos[0].get("bones") or []:
                    bname = str(b.get("name") or "").strip()
                    if bname and bname not in bone_names:
                        bone_names.append(bname)
                    for idx, _c in enumerate(b.get("cubes") or []):
                        if bname:
                            cube_identifiers.append(f"{bname}[{idx}]")
        except Exception:
            pass

    used_ips: set[str] = set()
    if bus_db_path is not None and Path(bus_db_path).is_file():
        try:
            conn = sqlite3.connect(str(bus_db_path))
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "node_registry" in tables:
                    for (ip,) in conn.execute("SELECT ip FROM node_registry WHERE ip IS NOT NULL").fetchall():
                        used_ips.add(str(ip))
            finally:
                conn.close()
        except Exception:
            pass
    pool = [f"10.2.2.{i}" for i in range(10, 26)]
    free_ips = [ip for ip in pool if ip not in used_ips][:8]
    return {
        "geo_path": str(gp),
        "bone_names": bone_names,
        "cube_identifiers": cube_identifiers,
        "texture_width": tw,
        "texture_height": th,
        "visible_bounds_width": vb_w,
        "visible_bounds_height": vb_h,
        "available_subnetbus_ips": free_ips,
    }
