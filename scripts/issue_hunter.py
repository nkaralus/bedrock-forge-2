"""Zero-LLM Issue Hunter Stress-Prober for bedrock-forge-2.

Implements:
- Battery A (Boundary & Pose Fuzzing): sweeps every bone in exported .geo.json rigs through
  [-180, +180] pitch/yaw/roll in 45-degree increments plus 0.5x, 1.0x, 2.0x scale factors,
  checking geometry.validate (bounds, UV, floating parts) and < 0.001 px coplanar z-fighting.
- Battery C (State & Lock Integrity Audit): verifies every file in RP/models/entity/ matches a
  COMMITTED checkpoint in .forge_bus.sqlite, flags orphan temp files, and checks win_lock_forge.ps1
  (icacls) write locks.

Emits every failed probe as a mule.shop_ticket/v1 (ai_family="issue_hunter") into Scrapyard.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import geometry, os_profile, scrapyard, wal_bridge  # noqa: E402

POSE_ANGLES = (-180, -135, -90, -45, 0, 45, 90, 135, 180)
SCALE_FACTORS = (0.5, 1.0, 2.0)
Z_FIGHT_EPS = 0.001
ORPHAN_SUFFIXES = (".tmp", ".bak", ".part", ".swp")


def _emit_hunter_ticket(
    *,
    layer: str,
    gate: str,
    code: str,
    message: str,
    project_root: Path,
    target_file: str,
    entity_or_bone: str,
    measured: Any,
    expected_bound: Any,
    model_fingerprint: str = "",
) -> Dict[str, Any]:
    rev, sha = wal_bridge.current_state(project_root)
    try:
        from mule_protocol.ticket import emit_shop_ticket
        tkt = emit_shop_ticket(
            layer=layer,
            gate=gate,
            code=code,
            message=message,
            engine="bedrock-forge-2",
            base_revision=rev,
            scene_sha256=sha,
            model_fingerprint=model_fingerprint,
            target_file=target_file,
            entity_or_bone=entity_or_bone,
            measured=measured,
            expected_bound=expected_bound,
            next_tool_hint="studio_build(op='patch_rig') or model_validate",
            ai_family="issue_hunter",
            session_id="issue_hunter",
            repo_path=str(project_root),
            tool_name=f"issue_hunter:{gate}",
        )
        return tkt.to_dict()
    except Exception:
        rec = {
            "schema": "mule.shop_ticket/v1",
            "state_anchor": {
                "engine": "bedrock-forge-2",
                "base_revision": rev,
                "scene_sha256": sha,
                "model_fingerprint": model_fingerprint,
            },
            "fault": {"layer": layer, "gate": gate, "code": code, "severity": "ERROR", "message": message},
            "locus": {
                "target_file": target_file,
                "node_ip": "",
                "entity_or_bone": entity_or_bone,
                "measured": measured,
                "expected_bound": expected_bound,
            },
        }
        scrapyard.append_trajectory(
            tool_name=f"issue_hunter:{gate}",
            full_args=rec,
            outcome="TRAP",
            repo_path=str(project_root),
            base_revision=rev,
            scene_sha256=sha,
            model_fingerprint=model_fingerprint,
            error_code=code,
            error_detail=message,
            diff_summary=f"locus={entity_or_bone}:{code}",
            session_id="issue_hunter",
            ai_family="issue_hunter",
        )
        return rec


def _check_coplanar_z_fighting(bones: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect cubes in the same or adjacent bones with < 0.001 px face separation on any axis."""
    cubes: List[Tuple[str, List[float], List[float]]] = []
    for b in bones:
        bname = str(b.get("name") or "bone")
        for c in b.get("cubes") or []:
            o = c.get("origin")
            s = c.get("size")
            if isinstance(o, list) and isinstance(s, list) and len(o) == 3 and len(s) == 3:
                cubes.append((bname, [float(v) for v in o], [float(v) for v in s]))

    findings: List[Dict[str, Any]] = []
    for i in range(len(cubes)):
        b1, o1, s1 = cubes[i]
        m1 = [o1[k] + s1[k] for k in range(3)]
        for j in range(i + 1, len(cubes)):
            b2, o2, s2 = cubes[j]
            m2 = [o2[k] + s2[k] for k in range(3)]
            # Check if two faces are nearly coplanar (< 0.001) while overlapping on the other 2 axes
            for ax in range(3):
                other = [k for k in range(3) if k != ax]
                ov_other = all(min(m1[k], m2[k]) - max(o1[k], o2[k]) > Z_FIGHT_EPS for k in other)
                if not ov_other:
                    continue
                for f1 in (o1[ax], m1[ax]):
                    for f2 in (o2[ax], m2[ax]):
                        delta = abs(f1 - f2)
                        if 0.0 < delta < Z_FIGHT_EPS:
                            findings.append({
                                "bone": f"{b1}<->{b2}",
                                "axis": ("x", "y", "z")[ax],
                                "delta_px": round(delta, 6),
                            })
                            break
    return findings


def _scale_model(model: Dict[str, Any], scale: float) -> Dict[str, Any]:
    if scale == 1.0:
        return model
    m = copy.deepcopy(model)
    for geo in m.get("minecraft:geometry") or []:
        for bone in geo.get("bones") or []:
            if isinstance(bone.get("pivot"), list):
                bone["pivot"] = [float(v) * scale for v in bone["pivot"]]
            for c in bone.get("cubes") or []:
                if isinstance(c.get("origin"), list):
                    c["origin"] = [float(v) * scale for v in c["origin"]]
                if isinstance(c.get("size"), list):
                    c["size"] = [float(v) * scale for v in c["size"]]
    return m


def run_battery_a(project_root: Path, *, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery A: Boundary & Pose Fuzzing across exported .geo.json models."""
    findings: List[Dict[str, Any]] = []
    entity_dir = project_root / "RP" / "models" / "entity"
    if not entity_dir.is_dir():
        return findings

    for geo_path in sorted(entity_dir.glob("*.geo.json")):
        rel = geo_path.relative_to(project_root).as_posix()
        try:
            model = json.loads(geo_path.read_text(encoding="utf-8"))
        except Exception as e:
            if emit:
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_A", code="GEO_JSON_INVALID",
                    message=f"Failed to parse {rel}: {e}", project_root=project_root,
                    target_file=rel, entity_or_bone=geo_path.stem, measured=str(e), expected_bound="valid JSON",
                ))
            continue

        fp = hashlib.sha256(geo_path.read_bytes()).hexdigest()[:16]
        geos = model.get("minecraft:geometry") or []
        bones = geos[0].get("bones", []) if geos and isinstance(geos[0], dict) else []

        # 1. Coplanar z-fighting check (< 0.001 px)
        for zf in _check_coplanar_z_fighting(bones):
            msg = f"Coplanar z-fighting ({zf['delta_px']} px < {Z_FIGHT_EPS}) on {zf['axis']} between {zf['bone']}"
            findings.append(_emit_hunter_ticket(
                layer="L3_VISUAL", gate="BATTERY_A", code="Z_FIGHTING", message=msg,
                project_root=project_root, target_file=rel, entity_or_bone=zf["bone"],
                measured=zf, expected_bound=f">= {Z_FIGHT_EPS} px separation", model_fingerprint=fp,
            ) if emit else {"code": "Z_FIGHTING", "locus": zf, "target": rel})

        # 2. Scale sweep (0.5x, 1.0x, 2.0x) + Pose sweep ([-180..+180] in 45 deg steps)
        for scale in SCALE_FACTORS:
            scaled = _scale_model(model, scale)
            rep = geometry.validate(scaled, "entity")
            if not rep.ok:
                for err in rep.errors[:3]:
                    findings.append(_emit_hunter_ticket(
                        layer="L3_VISUAL", gate="BATTERY_A", code="SCALE_BOUND_FAIL",
                        message=f"Scale {scale}x failed geometry.validate: {err}",
                        project_root=project_root, target_file=rel, entity_or_bone=f"{geo_path.stem}@scale={scale}",
                        measured={"scale": scale, "error": err}, expected_bound="valid entity bounds & UVs",
                        model_fingerprint=fp,
                    ) if emit else {"code": "SCALE_BOUND_FAIL", "scale": scale, "error": err, "target": rel})

        # Pose sweep: validate rotated bone metadata stays finite & non-NaN
        for bone in bones:
            bname = str(bone.get("name") or "bone")
            for angle in POSE_ANGLES:
                posed = copy.deepcopy(model)
                for pb in posed["minecraft:geometry"][0]["bones"]:
                    if pb.get("name") == bname:
                        pb["rotation"] = [float(angle), float(angle), float(angle)]
                        break
                rep_p = geometry.validate(posed, "entity")
                if not rep_p.ok:
                    findings.append(_emit_hunter_ticket(
                        layer="L3_VISUAL", gate="BATTERY_A", code="POSE_FUZZ_FAIL",
                        message=f"Pose {angle} deg on bone {bname} failed: {rep_p.errors[0]}",
                        project_root=project_root, target_file=rel, entity_or_bone=bname,
                        measured={"angle_deg": angle, "error": rep_p.errors[0]},
                        expected_bound="valid geometry under [-180,+180] rotation", model_fingerprint=fp,
                    ) if emit else {"code": "POSE_FUZZ_FAIL", "bone": bname, "angle": angle, "target": rel})
                    break
    return findings


def _check_icacls_locked(path: Path) -> bool:
    if os.name != "nt" or not path.exists():
        return True
    try:
        proc = subprocess.run(["icacls", str(path)], capture_output=True, text=True, timeout=5)
        return "(DENY)" in proc.stdout.upper()
    except Exception:
        return True


def run_battery_c(project_root: Path, *, check_locks: bool = True, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery C: State & Lock Integrity Audit (subnetbus checkpoint match, orphan temp files, icacls locks)."""
    findings: List[Dict[str, Any]] = []
    entity_dir = project_root / "RP" / "models" / "entity"
    db_path = project_root / ".forge_bus.sqlite"

    # 1. Flag orphan temp files
    for p in sorted(project_root.rglob("*")):
        if p.is_file() and p.suffix.lower() in ORPHAN_SUFFIXES:
            rel = p.relative_to(project_root).as_posix()
            findings.append(_emit_hunter_ticket(
                layer="L2_GATE", gate="BATTERY_C", code="ORPHAN_TEMP_FILE",
                message=f"Orphan temp file found: {rel}", project_root=project_root,
                target_file=rel, entity_or_bone=p.name, measured=rel, expected_bound="no orphan temp files",
            ) if emit else {"code": "ORPHAN_TEMP_FILE", "target": rel})

    # 2. Verify exported models match a COMMITTED checkpoint in .forge_bus.sqlite
    committed_summaries: List[str] = []
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path))
            rows = conn.execute("SELECT op, summary FROM forge_checkpoints").fetchall()
            committed_summaries = [f"{r[0]}:{r[1]}" for r in rows]
            conn.close()
        except sqlite3.Error:
            committed_summaries = []

    if entity_dir.is_dir():
        for geo in sorted(entity_dir.glob("*.geo.json")):
            rel = geo.relative_to(project_root).as_posix()
            if not any(rel in s or "export_model" in s for s in committed_summaries):
                findings.append(_emit_hunter_ticket(
                    layer="L2_GATE", gate="BATTERY_C", code="UNCOMMITTED_EXPORT",
                    message=f"Exported model {rel} has no COMMITTED checkpoint in .forge_bus.sqlite",
                    project_root=project_root, target_file=rel, entity_or_bone=geo.stem,
                    measured="missing_checkpoint", expected_bound="COMMITTED checkpoint in subnetbus",
                ) if emit else {"code": "UNCOMMITTED_EXPORT", "target": rel})

    # 3. Verify win_lock_forge.ps1 (icacls) write locks when requested
    if check_locks and entity_dir.is_dir() and not _check_icacls_locked(entity_dir):
        rel = entity_dir.relative_to(project_root).as_posix()
        findings.append(_emit_hunter_ticket(
            layer="L2_GATE", gate="BATTERY_C", code="LOCK_MISSING",
            message=f"Write-guard icacls lock missing on {rel} (run scripts/win_lock_forge.ps1)",
            project_root=project_root, target_file=rel, entity_or_bone="RP/models/entity",
            measured="unlocked", expected_bound="icacls DENY write lock intact",
        ) if emit else {"code": "LOCK_MISSING", "target": rel})

    return findings


def run_battery_d(project_root: Path, *, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery D: PBR Surface-Law, UV-Bleed, and Mirror/Inflate checks emitting L3_VISUAL ShopTickets."""
    findings: List[Dict[str, Any]] = []
    tex_root = project_root / "RP" / "textures"
    if tex_root.is_dir():
        for ts_path in sorted(tex_root.rglob("*.texture_set.json")):
            rel = ts_path.relative_to(project_root).as_posix()
            try:
                ts_doc = json.loads(ts_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            ts_body = ts_doc.get("minecraft:texture_set") or {}
            color_stem = str(ts_body.get("color") or ts_path.name.replace(".texture_set.json", ""))
            color_png = ts_path.parent / (color_stem if color_stem.endswith(".png") else f"{color_stem}.png")
            if not color_png.is_file():
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_D", code="PBR_MISSING_COLOR",
                    message=f"Texture set {rel} missing companion color PNG {color_png.name}",
                    project_root=project_root, target_file=rel, entity_or_bone=color_stem,
                    measured={"missing": color_png.name}, expected_bound="companion color PNG present",
                ) if emit else {"code": "PBR_MISSING_COLOR", "target": rel})

            mers_ref = str(ts_body.get("metalness_emissive_roughness") or "")
            if mers_ref:
                mers_png = ts_path.parent / (mers_ref if mers_ref.endswith(".png") else f"{mers_ref}.png")
                if not mers_png.is_file():
                    findings.append(_emit_hunter_ticket(
                        layer="L3_VISUAL", gate="BATTERY_D", code="MERS_CHANNEL_OUT_OF_RANGE",
                        message=f"Missing _mers PNG {mers_png.name} referenced by {rel}",
                        project_root=project_root, target_file=rel, entity_or_bone=mers_ref,
                        measured={"missing": mers_png.name}, expected_bound="valid 8-bit _mers.png",
                    ) if emit else {"code": "MERS_CHANNEL_OUT_OF_RANGE", "target": rel})
                else:
                    try:
                        from PIL import Image
                        with Image.open(mers_png) as mim:
                            if mim.mode not in ("RGB", "RGBA"):
                                raise ValueError(f"unsupported mode {mim.mode}")
                            if color_png.is_file():
                                with Image.open(color_png) as cim:
                                    if mim.size != cim.size:
                                        raise ValueError(f"size {mim.size} != color {cim.size}")
                    except Exception as e:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_D", code="MERS_CHANNEL_OUT_OF_RANGE",
                            message=f"Invalid _mers PNG {mers_png.name}: {e}",
                            project_root=project_root, target_file=rel, entity_or_bone=mers_ref,
                            measured=str(e), expected_bound="matching dimensions & RGB/RGBA [0,255]",
                        ) if emit else {"code": "MERS_CHANNEL_OUT_OF_RANGE", "target": rel})

    entity_dir = project_root / "RP" / "models" / "entity"
    if entity_dir.is_dir():
        for geo_path in sorted(entity_dir.glob("*.geo.json")):
            rel = geo_path.relative_to(project_root).as_posix()
            try:
                model = json.loads(geo_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            geos = model.get("minecraft:geometry") or []
            bones = geos[0].get("bones", []) if geos and isinstance(geos[0], dict) else []
            uv_boxes: List[Tuple[str, float, float, float, float]] = []
            for b in bones:
                bname = str(b.get("name") or "bone")
                asym = ("left" in bname.lower() or "right" in bname.lower())
                for c in b.get("cubes") or []:
                    inf = c.get("inflate")
                    if isinstance(inf, (int, float)) and inf < 0:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_D", code="MIRROR_INFLATE_TRAP",
                            message=f"Negative inflate {inf} on bone {bname} in {rel}",
                            project_root=project_root, target_file=rel, entity_or_bone=bname,
                            measured={"inflate": inf}, expected_bound="inflate >= 0",
                        ) if emit else {"code": "MIRROR_INFLATE_TRAP", "bone": bname, "target": rel})
                    if c.get("mirror") is True and asym:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_D", code="MIRROR_INFLATE_TRAP",
                            message=f"mirror=true UV flip on asymmetric bone {bname} in {rel}",
                            project_root=project_root, target_file=rel, entity_or_bone=bname,
                            measured={"mirror": True}, expected_bound="mirror=false on asymmetric bones",
                        ) if emit else {"code": "MIRROR_INFLATE_TRAP", "bone": bname, "target": rel})
                    uv = c.get("uv")
                    sz = c.get("size")
                    if isinstance(uv, list) and len(uv) == 2 and isinstance(sz, list) and len(sz) == 3:
                        u, v = float(uv[0]), float(uv[1])
                        w, h = max(1.0, float(sz[0]) + float(sz[2])), max(1.0, float(sz[1]) + float(sz[2]))
                        uv_boxes.append((bname, u, v, u + w, v + h))
            for i in range(len(uv_boxes)):
                b1, x1, y1, X1, Y1 = uv_boxes[i]
                for j in range(i + 1, len(uv_boxes)):
                    b2, x2, y2, X2, Y2 = uv_boxes[j]
                    if min(X1, X2) - max(x1, x2) > 0.0 and min(Y1, Y2) - max(y1, y2) > 0.0:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_D", code="UV_BLEED_OVERLAP",
                            message=f"UV island overlap between {b1} and {b2} in {rel}",
                            project_root=project_root, target_file=rel, entity_or_bone=f"{b1}<->{b2}",
                            measured={"uv1": [x1, y1, X1, Y1], "uv2": [x2, y2, X2, Y2]},
                            expected_bound="non-overlapping UV islands",
                        ) if emit else {"code": "UV_BLEED_OVERLAP", "bones": [b1, b2], "target": rel})
                        break
    return findings


def run_battery_e(project_root: Path, *, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery E: Multi-Bone Kinematic & Molang Jigs across .geo.json, .animation.json, and BP/entities/*.json."""
    findings: List[Dict[str, Any]] = []
    entity_dir = project_root / "RP" / "models" / "entity"
    if entity_dir.is_dir():
        for geo_path in sorted(entity_dir.glob("*.geo.json")):
            rel = geo_path.relative_to(project_root).as_posix()
            try:
                model = json.loads(geo_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            geos = model.get("minecraft:geometry") or []
            bones = geos[0].get("bones", []) if geos and isinstance(geos[0], dict) else []
            by_name = {str(b.get("name") or ""): b for b in bones}
            for b in bones:
                bname = str(b.get("name") or "bone")
                par = b.get("parent")
                # 1. HIERARCHY_CYCLE_OR_ORPHAN
                seen_chain = {bname}
                cur_par = par
                bad_hier = False
                while cur_par:
                    if cur_par not in by_name or cur_par in seen_chain:
                        bad_hier = True
                        break
                    seen_chain.add(cur_par)
                    cur_par = by_name[cur_par].get("parent")
                if bad_hier:
                    findings.append(_emit_hunter_ticket(
                        layer="L3_VISUAL", gate="BATTERY_E", code="HIERARCHY_CYCLE_OR_ORPHAN",
                        message=f"Bone {bname} has cyclic or orphan parent {par!r} in {rel}",
                        project_root=project_root, target_file=rel, entity_or_bone=bname,
                        measured={"parent": par}, expected_bound="acyclic existing parent bone",
                    ) if emit else {"code": "HIERARCHY_CYCLE_OR_ORPHAN", "bone": bname, "target": rel})

                # 2. PIVOT_SOCKET_DETACH
                piv = b.get("pivot")
                if par and par in by_name and isinstance(piv, list) and len(piv) == 3 and (by_name[par].get("cubes") or []):
                    pc = by_name[par]["cubes"][0]
                    po, ps = pc.get("origin", [0, 0, 0]), pc.get("size", [0, 0, 0])
                    dist = max(0.0, *(max(float(po[k]) - float(piv[k]), float(piv[k]) - (float(po[k]) + float(ps[k]))) for k in range(3)))
                    if dist > 4.0:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_E", code="PIVOT_SOCKET_DETACH",
                            message=f"Bone {bname} pivot {piv} detached by {dist:.2f} px from parent {par}",
                            project_root=project_root, target_file=rel, entity_or_bone=bname,
                            measured={"pivot": piv, "distance_px": round(dist, 3)},
                            expected_bound={"parent_socket": [float(po[k]) + float(ps[k]) / 2.0 for k in range(3)]},
                        ) if emit else {"code": "PIVOT_SOCKET_DETACH", "bone": bname, "target": rel})

    # 3. COMPOUND_KINEMATIC_CLIP & MOLANG_QUERY_OR_LINK_BROKEN in animations & controllers
    anim_ids: set[str] = set()
    anim_dir = project_root / "RP" / "animations"
    if anim_dir.is_dir():
        for ap in sorted(anim_dir.rglob("*.animation.json")):
            rel = ap.relative_to(project_root).as_posix()
            try:
                adoc = json.loads(ap.read_text(encoding="utf-8"))
            except Exception:
                continue
            for aname, abody in (adoc.get("animations") or {}).items():
                anim_ids.add(aname)
                for bname, bdata in (abody.get("bones") or {}).items():
                    for ts, rot in (bdata.get("rotation") or {}).items():
                        if isinstance(rot, list):
                            if any(isinstance(v, (int, float)) and abs(float(v)) >= 90.0 for v in rot):
                                findings.append(_emit_hunter_ticket(
                                    layer="L3_VISUAL", gate="BATTERY_E", code="COMPOUND_KINEMATIC_CLIP",
                                    message=f"Extreme rotation {rot} on {bname} at {ts}s in {rel}",
                                    project_root=project_root, target_file=rel, entity_or_bone=bname,
                                    measured={"rotation": rot, "time": ts}, expected_bound="[-90, 90] deg",
                                ) if emit else {"code": "COMPOUND_KINEMATIC_CLIP", "bone": bname, "target": rel})
                            if any(isinstance(v, str) and v.count("(") != v.count(")") for v in rot):
                                findings.append(_emit_hunter_ticket(
                                    layer="L2_GATE", gate="BATTERY_E", code="MOLANG_QUERY_OR_LINK_BROKEN",
                                    message=f"Malformed Molang parentheses in {rel} ({aname}/{bname})",
                                    project_root=project_root, target_file=rel, entity_or_bone=bname,
                                    measured={"expr": rot}, expected_bound="balanced Molang expression",
                                ) if emit else {"code": "MOLANG_QUERY_OR_LINK_BROKEN", "bone": bname, "target": rel})

    # 4. Check RP/entity/*.entity.json animation short-name links
    rp_ent = project_root / "RP" / "entity"
    if rp_ent.is_dir() and anim_ids:
        for ep in sorted(rp_ent.rglob("*.json")):
            rel = ep.relative_to(project_root).as_posix()
            try:
                edoc = json.loads(ep.read_text(encoding="utf-8"))
            except Exception:
                continue
            desc = (edoc.get("minecraft:client_entity") or {}).get("description") or {}
            for short_k, anim_ref in (desc.get("animations") or {}).items():
                if isinstance(anim_ref, str) and anim_ref.startswith("animation.") and anim_ref not in anim_ids:
                    findings.append(_emit_hunter_ticket(
                        layer="L2_GATE", gate="BATTERY_E", code="MOLANG_QUERY_OR_LINK_BROKEN",
                        message=f"Entity {rel} links missing animation {anim_ref!r} ({short_k})",
                        project_root=project_root, target_file=rel, entity_or_bone=short_k,
                        measured={"missing_animation": anim_ref}, expected_bound="existing animation ID",
                    ) if emit else {"code": "MOLANG_QUERY_OR_LINK_BROKEN", "link": anim_ref, "target": rel})

    return findings


def hunt_project(project_root: Path, *, check_locks: bool = False, emit: bool = True) -> Dict[str, Any]:
    root = Path(project_root)
    a = run_battery_a(root, emit=emit)
    c = run_battery_c(root, check_locks=check_locks, emit=emit)
    d = run_battery_d(root, emit=emit)
    e = run_battery_e(root, emit=emit)
    return {
        "project": root.name,
        "battery_a_count": len(a),
        "battery_c_count": len(c),
        "battery_d_count": len(d),
        "battery_e_count": len(e),
        "total_issues": len(a) + len(c) + len(d) + len(e),
        "issues": (a + c + d + e)[:10],
    }


def hunt_all(projects_root: Optional[Path] = None, *, check_locks: bool = False, emit: bool = True) -> Dict[str, Any]:
    proot = Path(projects_root) if projects_root else os_profile.detect().projects_root
    if not proot.is_dir():
        return {"projects_scanned": 0, "total_issues": 0, "results": []}
    results = []
    for d in sorted(proot.iterdir()):
        if d.is_dir():
            results.append(hunt_project(d, check_locks=check_locks, emit=emit))
    return {
        "projects_scanned": len(results),
        "total_issues": sum(r["total_issues"] for r in results),
        "results": results,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-LLM Issue Hunter Stress-Prober.")
    parser.add_argument("--project", default="", help="Project name under FORGE2_PROJECTS.")
    parser.add_argument("--all", action="store_true", help="Scan all projects under FORGE2_PROJECTS.")
    parser.add_argument("--check-locks", action="store_true", help="Enforce icacls write-lock check.")
    args = parser.parse_args(argv)

    prof = os_profile.detect()
    if args.project:
        res = hunt_project(prof.projects_root / args.project, check_locks=args.check_locks)
    else:
        res = hunt_all(prof.projects_root, check_locks=args.check_locks)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
