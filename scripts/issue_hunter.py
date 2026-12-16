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
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import animation_compiler, branch_telemetry, geometry, joint_limits, os_profile, pack_resolver, scrapyard, spatial, wal_bridge  # noqa: E402


def _iter_pack_roots(project_root: Path) -> Tuple[List[Path], List[Path]]:
    pairs = pack_resolver.resolve_pack_roots(project_root)
    bps: List[Path] = []
    rps: List[Path] = []
    for bp, rp in pairs:
        if bp is not None and bp not in bps:
            bps.append(bp)
        if rp is not None and rp not in rps:
            rps.append(rp)
    if not bps and (project_root / "BP").is_dir():
        bps.append(project_root / "BP")
    if not rps and (project_root / "RP").is_dir():
        rps.append(project_root / "RP")
    return bps, rps

POSE_ANGLES = (-180, -135, -90, -45, 0, 45, 90, 135, 180)
SCALE_FACTORS = (0.5, 1.0, 2.0)
Z_FIGHT_EPS = 0.001
ORPHAN_SUFFIXES = (".tmp", ".bak", ".part", ".swp")
VANILLA_SYMBOLS_PATH = REPO_ROOT / "data" / "bedrock_vanilla_symbols.json"
_VANILLA_CACHE: Optional[Dict[str, Any]] = None


def load_vanilla_symbols() -> Dict[str, Any]:
    global _VANILLA_CACHE
    if _VANILLA_CACHE is None:
        if VANILLA_SYMBOLS_PATH.is_file():
            try:
                _VANILLA_CACHE = json.loads(VANILLA_SYMBOLS_PATH.read_text(encoding="utf-8"))
            except Exception:
                _VANILLA_CACHE = {}
        else:
            _VANILLA_CACHE = {}
    return _VANILLA_CACHE


def is_vanilla_symbol(category: str, value: str) -> bool:
    if not value:
        return False
    sym = load_vanilla_symbols()
    if value in (sym.get(category) or []):
        return True
    prefix_key = {
        "geometries": "geometry_prefixes",
        "textures": "texture_prefixes",
        "animations": "animation_prefixes",
        "animation_controllers": "animation_controller_prefixes",
        "entities": "entity_prefixes",
        "items": "entity_prefixes",
    }.get(category)
    if prefix_key:
        for pfx in sym.get(prefix_key) or []:
            if value.startswith(pfx):
                return True
    return False


def _normalize_ref_pattern(raw: str) -> str:
    s = re.sub(r"@scale=[0-9.]+", "", str(raw or ""))
    s = re.sub(r"<->.*$", "", s)
    s = re.sub(r"[_-]?\d+$", "", s)
    return s.strip() or "root"


def deduplicate_findings(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse raw findings by canonical root-cause signature (code, normalized_ref_or_bone_pattern, target_dir)."""
    grouped: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for f in findings:
        code = str(f.get("code") or (f.get("fault") or {}).get("code") or "SPATIAL_DEFECT")
        target = str(f.get("target") or f.get("target_file") or (f.get("locus") or {}).get("target_file") or "")
        target_dir = Path(target).parent.as_posix() if target else ""
        raw_ref = str(
            f.get("bone")
            or f.get("ref")
            or f.get("identifier")
            or f.get("icon")
            or f.get("loot_table")
            or f.get("link")
            or (f.get("locus") or {}).get("entity_or_bone")
            or ""
        )
        sig = (code, _normalize_ref_pattern(raw_ref), target_dir)
        if sig not in grouped:
            entry = copy.deepcopy(f)
            entry["root_cause_signature"] = f"{sig[0]}|{sig[1]}|{sig[2]}"
            entry["occurrence_count"] = 1
            entry["affected_files"] = [target] if target else []
            grouped[sig] = entry
        else:
            g = grouped[sig]
            g["occurrence_count"] = int(g.get("occurrence_count", 1)) + 1
            if target and target not in g["affected_files"]:
                g["affected_files"].append(target)
    out = list(grouped.values())
    for g in out:
        g["affected_files"] = sorted(g.get("affected_files") or [])
        if isinstance(g.get("locus"), dict):
            measured = g["locus"].get("measured")
            g["locus"]["measured"] = {
                "occurrence_count": g["occurrence_count"],
                "affected_files": g["affected_files"][:20],
                "sample": measured,
            }
    return out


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
    computed_valid_patch: Optional[Dict[str, Any]] = None,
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
            computed_valid_patch=computed_valid_patch,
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


def _bone_aabbs_from_corners(rows: List[Tuple[str, Dict[str, Any], List[Tuple[float, float, float]]]]) -> Dict[str, Tuple[float, float, float, float, float, float]]:
    grouped: Dict[str, List[Tuple[float, float, float]]] = {}
    for bname, _, pts in rows:
        if pts:
            grouped.setdefault(bname, []).extend(pts)
    return {bn: geometry.aabb_of_corners(pts) for bn, pts in grouped.items()}


def sweep_animation_kinematics(
    model: Dict[str, Any],
    anim_doc: Dict[str, Any],
    *,
    fps: float = 15.0,
    target_file: str = "",
    project_root: Optional[Path] = None,
    emit: bool = True,
) -> List[Dict[str, Any]]:
    """Step through compiled animation timelines at 15 FPS and emit L3_VISUAL AABB_INTERSECTION tickets
    if moving parts clip into the hull/other bones or sink below y = 0.
    """
    findings: List[Dict[str, Any]] = []
    geo_entries = animation_compiler._geo_entries(model)
    if not geo_entries:
        return findings
    fp = hashlib.sha256((Path(project_root) / target_file).read_bytes()).hexdigest()[:16] if (project_root and target_file and (Path(project_root) / target_file).is_file()) else "anim-sweep"

    for geo in geo_entries:
        rest_aabbs = _bone_aabbs_from_corners(animation_compiler.posed_cube_world_corners(geo, None, 0.0))
        rest_min_y = {bn: ab[1] for bn, ab in rest_aabbs.items()}
        rest_overlaps = set()
        rest_names = sorted(rest_aabbs)
        for i, ba in enumerate(rest_names):
            for bb in rest_names[i + 1:]:
                if geometry._overlap_vol(rest_aabbs[ba], rest_aabbs[bb]) > 0.05:
                    rest_overlaps.add((ba, bb))

        for anim_name, anim_body in (anim_doc.get("animations") or {}).items():
            if not isinstance(anim_body, dict):
                continue
            anim_bones = set((anim_body.get("bones") or {}).keys()) & set(rest_aabbs.keys())
            if not anim_bones:
                continue
            duration = max(0.05, min(60.0, float(anim_body.get("animation_length") or 1.0)))
            n_steps = max(1, int(math.ceil(duration * fps)))
            reported_ground: set = set()
            reported_pairs: set = set()

            for step in range(n_steps + 1):
                t = min(duration, round(step / fps, 4))
                posed = animation_compiler.posed_cube_world_corners(geo, anim_body, t)
                aabbs = _bone_aabbs_from_corners(posed)

                for bname in sorted(anim_bones):
                    ab = aabbs.get(bname)
                    if ab is not None and bname not in reported_ground and ab[1] < -0.05 and rest_min_y.get(bname, 0.0) >= -0.01:
                        reported_ground.add(bname)
                        measured = {"animation": anim_name, "bone": bname, "timestamp": t, "min_y": round(ab[1], 4), "reason": "ground_clip_below_y0"}
                        expected = {"min_y": 0.0, "fps": fps}
                        msg = f"Animation {anim_name} bone '{bname}' clips below y=0 (min_y={ab[1]:.3f}) at t={t:.3f}s"
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                            message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                            entity_or_bone=bname, measured=measured, expected_bound=expected, model_fingerprint=fp,
                        ) if emit else {"code": "AABB_INTERSECTION", "bone": bname, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})

                bnames = sorted(aabbs)
                for i, ba in enumerate(bnames):
                    for bb in bnames[i + 1:]:
                        if ba not in anim_bones and bb not in anim_bones:
                            continue
                        if (ba, bb) in rest_overlaps or (ba, bb) in reported_pairs:
                            continue
                        ov = geometry._overlap_vol(aabbs[ba], aabbs[bb])
                        if ov > 0.05:
                            reported_pairs.add((ba, bb))
                            moving = ba if ba in anim_bones else bb
                            other = bb if moving == ba else ba
                            measured = {"animation": anim_name, "bone": moving, "other_bone": other, "timestamp": t, "overlap_vol": round(ov, 4), "reason": "hull_clip"}
                            expected = {"max_overlap_vol": 0.05, "fps": fps}
                            msg = f"Animation {anim_name} bone '{moving}' clips '{other}' (vol={ov:.3f}) at t={t:.3f}s"
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                                message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                                entity_or_bone=moving, measured=measured, expected_bound=expected, model_fingerprint=fp,
                            ) if emit else {"code": "AABB_INTERSECTION", "bone": moving, "other_bone": other, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})
    return findings


_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _err_key(err: str) -> str:
    """Error text with its numbers masked, so a rest-pose fault matches the same fault seen at another pose."""
    return _NUM_RE.sub("#", err)


def _scale_model(model: Dict[str, Any], scale: float) -> Dict[str, Any]:
    if scale == 1.0:
        return model
    m = copy.deepcopy(model)
    for geo in m.get("minecraft:geometry") or []:
        desc = geo.get("description")
        if isinstance(desc, dict) and scale > 1.0:
            if isinstance(desc.get("texture_width"), int):
                desc["texture_width"] = max(1, int(round(desc["texture_width"] * scale)))
            if isinstance(desc.get("texture_height"), int):
                desc["texture_height"] = max(1, int(round(desc["texture_height"] * scale)))
            if isinstance(desc.get("visible_bounds_width"), (int, float)):
                desc["visible_bounds_width"] = float(desc["visible_bounds_width"]) * scale
            if isinstance(desc.get("visible_bounds_height"), (int, float)):
                desc["visible_bounds_height"] = float(desc["visible_bounds_height"]) * scale
            if isinstance(desc.get("visible_bounds_offset"), list):
                desc["visible_bounds_offset"] = [float(v) * scale for v in desc["visible_bounds_offset"]]
        for bone in geo.get("bones") or []:
            if isinstance(bone.get("pivot"), list):
                bone["pivot"] = [float(v) * scale for v in bone["pivot"]]
            for c in bone.get("cubes") or []:
                if isinstance(c.get("origin"), list):
                    c["origin"] = [float(v) * scale for v in c["origin"]]
                if isinstance(c.get("size"), list):
                    c["size"] = [float(v) * scale for v in c["size"]]
                if isinstance(c.get("pivot"), list):
                    c["pivot"] = [float(v) * scale for v in c["pivot"]]
                if scale > 1.0 and isinstance(c.get("uv"), list) and len(c["uv"]) == 2 and all(isinstance(v, int) for v in c["uv"]):
                    c["uv"] = [int(round(v * scale)) for v in c["uv"]]
    return m


def run_battery_a(project_root: Path, *, emit: bool = True, include_flush: bool = True) -> List[Dict[str, Any]]:
    """Battery A: Boundary & Pose Fuzzing across exported .geo.json models."""
    findings: List[Dict[str, Any]] = []
    _, rps = _iter_pack_roots(project_root)
    model_dirs: List[Tuple[Path, str]] = []
    for rp in rps:
        if (rp / "models" / "entity").is_dir():
            model_dirs.append((rp / "models" / "entity", "entity"))
        if (rp / "models" / "blocks").is_dir():
            model_dirs.append((rp / "models" / "blocks", "block"))
    if not model_dirs:
        return findings
    joint_rules = joint_limits.load_rules(project_root)

    for model_dir, base_kind in model_dirs:
      for geo_path in sorted(model_dir.glob("*.geo.json")):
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
        geo_entries = geos if (isinstance(geos, list) and len(geos) > 1) else [None]
        for g_entry in geo_entries:
            sub_model = (
                {"format_version": model.get("format_version", "1.12.0"), "minecraft:geometry": [g_entry]}
                if g_entry is not None else model
            )
            sub_geos = sub_model.get("minecraft:geometry") or []
            bones = sub_geos[0].get("bones", []) if sub_geos and isinstance(sub_geos[0], dict) else []

            # 1. Coplanar z-fighting check (< 0.001 px across 0.5x / 1.0x / 2.0x scales, including flush)
            zf_hit = geometry.inspect_coplanar_z_fight(sub_model, scales=SCALE_FACTORS, eps=Z_FIGHT_EPS, include_flush=include_flush)
            if zf_hit:
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_A", code="COPLANAR_Z_FIGHT",
                    message=zf_hit["message"],
                    project_root=project_root, target_file=rel, entity_or_bone=zf_hit["bone"],
                    measured=zf_hit["measured"], expected_bound=zf_hit["expected_bound"],
                    model_fingerprint=fp, computed_valid_patch=zf_hit["computed_valid_patch"],
                ) if emit else {
                    "code": "COPLANAR_Z_FIGHT",
                    "target": rel,
                    "measured": zf_hit["measured"],
                    "expected_bound": zf_hit["expected_bound"],
                    "computed_valid_patch": zf_hit["computed_valid_patch"],
                })

            # 2. Scale sweep (0.5x, 1.0x, 2.0x) + Pose sweep ([-180..+180] in 45 deg steps)
            is_atlas = len(geo_entries) > 1
            for scale in SCALE_FACTORS:
                scaled = _scale_model(sub_model, scale)
                if not is_atlas:
                    vp_clip = geometry.inspect_viewport_bounds_clip(scaled, scale=scale)
                    if vp_clip:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_A", code="VIEWPORT_BOUNDS_CLIP",
                            message=vp_clip["message"],
                            project_root=project_root, target_file=rel,
                            entity_or_bone=f"{vp_clip['bone']}@scale={scale}",
                            measured=vp_clip["measured"], expected_bound=vp_clip["expected_bound"],
                            model_fingerprint=fp, computed_valid_patch=vp_clip["computed_valid_patch"],
                        ) if emit else {
                            "code": "VIEWPORT_BOUNDS_CLIP",
                            "scale": scale,
                            "target": rel,
                            "measured": vp_clip["measured"],
                            "expected_bound": vp_clip["expected_bound"],
                            "computed_valid_patch": vp_clip["computed_valid_patch"],
                        })
                if base_kind == "entity":
                    rep = geometry.validate(scaled, "entity")
                    errs_s = [
                        e for e in rep.errors
                        if not (is_atlas and (e == "model has no cubes" or e.startswith("UV boxes ")))
                    ]
                    if errs_s:
                        for err in errs_s[:3]:
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="BATTERY_A", code="SCALE_BOUND_FAIL",
                                message=f"Scale {scale}x failed geometry.validate: {err}",
                                project_root=project_root, target_file=rel, entity_or_bone=f"{geo_path.stem}@scale={scale}",
                                measured={"scale": scale, "error": err}, expected_bound="valid entity bounds & UVs",
                                model_fingerprint=fp,
                            ) if emit else {"code": "SCALE_BOUND_FAIL", "scale": scale, "error": err, "target": rel})

            # Pose sweep (entity rigs). Each bone is swept inside its own envelope: explicit `joint_limits` (bone metadata or
            # FORGE_RULES.json) first, then a name-inferred hinge/head envelope, else the legacy full +-180 sweep. Only errors
            # the pose itself introduces count: a fault already present at rest (a UV overlap, an over-size model) is
            # reported by the scale/validate gates and must not be re-blamed on every joint.
            if base_kind == "entity":
              rest_keys = {_err_key(e) for e in geometry.validate(sub_model, "entity").errors}
              for bone in bones:
                bname = str(bone.get("name") or "bone")
                jl = joint_limits.limits_for_bone(bone, joint_rules)
                limit_source = "explicit"
                if jl is None:
                    inferred = spatial.default_limits(bname)
                    if inferred != spatial.default_limits("_"):
                        jl = {"role": "inferred", "axes": list("xyz"), "min": inferred["min"], "max": inferred["max"], "explicit": False}
                        limit_source = "inferred"
                    else:
                        limit_source = "none"
                if jl is not None:
                    poses = joint_limits.sweep_rotations(jl)
                else:
                    poses = [{"rotation": [float(a)] * 3, "angle": float(a)} for a in POSE_ANGLES]
                for pose in poses:
                    angle, rot = pose["angle"], pose["rotation"]
                    posed = copy.deepcopy(sub_model)
                    for pb in posed["minecraft:geometry"][0]["bones"]:
                        if pb.get("name") == bname:
                            pb["rotation"] = list(rot)
                            break
                    rep_p = geometry.validate(posed, "entity")
                    pose_errs = [
                        e for e in rep_p.errors
                        if not e.startswith("floating parts:")
                        and _err_key(e) not in rest_keys
                        and not (is_atlas and (e == "model has no cubes" or e.startswith("UV boxes ")))
                    ]
                    if pose_errs:
                        p_corners = geometry.cube_world_corners(posed["minecraft:geometry"][0])
                        p_aabbs = [(bn, geometry.aabb_of_corners(pts)) for bn, _c, pts in p_corners if pts]
                        max_ov = 0.0
                        pen_pairs: List[Dict[str, Any]] = []
                        for i_a, (bn_a, ab_a) in enumerate(p_aabbs):
                            for bn_b, ab_b in p_aabbs[i_a + 1:]:
                                if bn_a == bn_b or (bn_a != bname and bn_b != bname):
                                    continue
                                ov = geometry._overlap_vol(ab_a, ab_b)
                                if ov > 0.0:
                                    max_ov = max(max_ov, ov)
                                    pen_pairs.append({"bone_a": bn_a, "bone_b": bn_b, "overlap_vol": round(ov, 4)})
                        safe_limit = max(0, abs(int(angle)) - 45)
                        measured_pose = {
                            "bone": bname,
                            "angle_deg": angle,
                            "rotation": list(rot),
                            "error": pose_errs[0],
                            "posed_bounds": rep_p.bounds,
                            "aabb_penetration_vol": round(max_ov, 4),
                            "aabb_penetration_pairs": pen_pairs[:3],
                            "joint_limits_source": limit_source,
                            "joint_role": jl["role"] if jl else None,
                            "joint_limits_required": limit_source != "explicit",
                        }
                        expected_pose = {
                            "rotation_range_deg": [-safe_limit, safe_limit],
                            "max_aabb_penetration": 0.0,
                        }
                        if jl is not None:
                            expected_pose["joint_limits"] = {"axes": jl["axes"], "min": jl["min"], "max": jl["max"]}
                        if limit_source != "explicit":
                            expected_pose["declare"] = f"add joint_limits to bone {bname!r} in the .geo.json or FORGE_RULES.json"
                        patch_pose = {
                            "op": "clamp_rotation_limit",
                            "args": {
                                "bone": bname,
                                "min_deg": -safe_limit,
                                "max_deg": safe_limit,
                                "rotation": [0.0, 0.0, 0.0],
                            },
                        }
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_A", code="POSE_FUZZ_FAIL",
                            message=f"Pose {angle} deg on bone {bname} failed: {pose_errs[0]}"
                                    + ("" if limit_source == "explicit" else " (no explicit joint_limits declared)"),
                            project_root=project_root, target_file=rel, entity_or_bone=bname,
                            measured=measured_pose,
                            expected_bound=expected_pose, model_fingerprint=fp,
                            computed_valid_patch=patch_pose,
                        ) if emit else {
                            "code": "POSE_FUZZ_FAIL",
                            "bone": bname,
                            "angle": angle,
                            "target": rel,
                            "measured": measured_pose,
                            "expected_bound": expected_pose,
                            "computed_valid_patch": patch_pose,
                        })
                        break
    return findings


def _bone_aabbs_from_corners(rows: List[Tuple[str, Dict[str, Any], List[Tuple[float, float, float]]]]) -> Dict[str, Tuple[float, float, float, float, float, float]]:
    grouped: Dict[str, List[Tuple[float, float, float]]] = {}
    for bname, _, pts in rows:
        if pts:
            grouped.setdefault(bname, []).extend(pts)
    return {bn: geometry.aabb_of_corners(pts) for bn, pts in grouped.items()}


def sweep_animation_kinematics(
    model: Dict[str, Any],
    anim_doc: Dict[str, Any],
    *,
    fps: float = 15.0,
    target_file: str = "",
    project_root: Optional[Path] = None,
    emit: bool = True,
) -> List[Dict[str, Any]]:
    """Step through compiled animation timelines at 15 FPS and emit L3_VISUAL AABB_INTERSECTION tickets
    if moving parts clip into the hull/other bones or sink below y = 0.
    """
    findings: List[Dict[str, Any]] = []
    geo_entries = animation_compiler._geo_entries(model)
    if not geo_entries:
        return findings
    fp = hashlib.sha256((Path(project_root) / target_file).read_bytes()).hexdigest()[:16] if (project_root and target_file and (Path(project_root) / target_file).is_file()) else "anim-sweep"

    for geo in geo_entries:
        rest_aabbs = _bone_aabbs_from_corners(animation_compiler.posed_cube_world_corners(geo, None, 0.0))
        rest_min_y = {bn: ab[1] for bn, ab in rest_aabbs.items()}
        rest_overlaps = set()
        rest_names = sorted(rest_aabbs)
        for i, ba in enumerate(rest_names):
            for bb in rest_names[i + 1:]:
                if geometry._overlap_vol(rest_aabbs[ba], rest_aabbs[bb]) > 0.05:
                    rest_overlaps.add((ba, bb))

        for anim_name, anim_body in (anim_doc.get("animations") or {}).items():
            if not isinstance(anim_body, dict):
                continue
            anim_bones = set((anim_body.get("bones") or {}).keys()) & set(rest_aabbs.keys())
            if not anim_bones:
                continue
            duration = max(0.05, min(60.0, float(anim_body.get("animation_length") or 1.0)))
            n_steps = max(1, int(math.ceil(duration * fps)))
            reported_ground: set = set()
            reported_pairs: set = set()

            for step in range(n_steps + 1):
                t = min(duration, round(step / fps, 4))
                posed = animation_compiler.posed_cube_world_corners(geo, anim_body, t)
                aabbs = _bone_aabbs_from_corners(posed)

                for bname in sorted(anim_bones):
                    ab = aabbs.get(bname)
                    if ab is not None and bname not in reported_ground and ab[1] < -0.05 and rest_min_y.get(bname, 0.0) >= -0.01:
                        reported_ground.add(bname)
                        measured = {"animation": anim_name, "bone": bname, "timestamp": t, "min_y": round(ab[1], 4), "reason": "ground_clip_below_y0"}
                        expected = {"min_y": 0.0, "fps": fps}
                        msg = f"Animation {anim_name} bone '{bname}' clips below y=0 (min_y={ab[1]:.3f}) at t={t:.3f}s"
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                            message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                            entity_or_bone=bname, measured=measured, expected_bound=expected, model_fingerprint=fp,
                        ) if emit else {"code": "AABB_INTERSECTION", "bone": bname, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})

                bnames = sorted(aabbs)
                for i, ba in enumerate(bnames):
                    for bb in bnames[i + 1:]:
                        if ba not in anim_bones and bb not in anim_bones:
                            continue
                        if (ba, bb) in rest_overlaps or (ba, bb) in reported_pairs:
                            continue
                        ov = geometry._overlap_vol(aabbs[ba], aabbs[bb])
                        if ov > 0.05:
                            reported_pairs.add((ba, bb))
                            moving = ba if ba in anim_bones else bb
                            other = bb if moving == ba else ba
                            measured = {"animation": anim_name, "bone": moving, "other_bone": other, "timestamp": t, "overlap_vol": round(ov, 4), "reason": "hull_clip"}
                            expected = {"max_overlap_vol": 0.05, "fps": fps}
                            msg = f"Animation {anim_name} bone '{moving}' clips '{other}' (vol={ov:.3f}) at t={t:.3f}s"
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                                message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                                entity_or_bone=moving, measured=measured, expected_bound=expected, model_fingerprint=fp,
                            ) if emit else {"code": "AABB_INTERSECTION", "bone": moving, "other_bone": other, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})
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
    _, rps = _iter_pack_roots(project_root)
    entity_dirs = [rp / "models" / "entity" for rp in rps]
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

    has_git = (project_root / ".git").exists()
    for entity_dir in entity_dirs:
        if entity_dir.is_dir():
            for geo in sorted(entity_dir.glob("*.geo.json")):
                rel = geo.relative_to(project_root).as_posix()
                committed = any(rel in s or "export_model" in s for s in committed_summaries)
                if not committed and not db_path.is_file() and has_git:
                    try:
                        gp = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=str(project_root), capture_output=True, text=True, timeout=5)
                        if gp.returncode == 0:
                            gdoc = json.loads(geo.read_text(encoding="utf-8"))
                            geos_c = gdoc.get("minecraft:geometry") or []
                            if isinstance(geos_c, list) and len(geos_c) > 1:
                                committed = all(
                                    not [
                                        e for e in geometry.validate({"format_version": gdoc.get("format_version", "1.12.0"), "minecraft:geometry": [g]}, "entity").errors
                                        if e != "model has no cubes" and not e.startswith("UV boxes ")
                                    ]
                                    for g in geos_c
                                )
                            elif geometry.validate(gdoc, "entity").ok:
                                committed = True
                    except Exception:
                        pass
                if not committed:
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
                project_root=project_root, target_file=rel, entity_or_bone=rel,
                measured="unlocked", expected_bound="icacls DENY write lock intact",
            ) if emit else {"code": "LOCK_MISSING", "target": rel})

    return findings


def run_battery_d(project_root: Path, *, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery D: PBR Surface-Law, UV-Bleed, and Mirror/Inflate checks emitting L3_VISUAL ShopTickets."""
    findings: List[Dict[str, Any]] = []
    _, rps = _iter_pack_roots(project_root)
    for rp in rps:
      tex_root = rp / "textures"
      if tex_root.is_dir():
        for ts_path in sorted(tex_root.rglob("*.texture_set.json")):
            rel = ts_path.relative_to(project_root).as_posix()
            try:
                ts_doc = json.loads(ts_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            ts_body = ts_doc.get("minecraft:texture_set") or {}
            if ts_body.get("normal") and ts_body.get("heightmap"):
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_D", code="PBR_RELIEF_CONFLICT",
                    message=f"Texture set {rel} names both normal and heightmap (Bedrock ignores entire set)",
                    project_root=project_root, target_file=rel, entity_or_bone=ts_path.stem,
                    measured={"normal": ts_body.get("normal"), "heightmap": ts_body.get("heightmap")},
                    expected_bound="at most one relief layer (normal OR heightmap)",
                ) if emit else {"code": "PBR_RELIEF_CONFLICT", "target": rel})
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_D", code="PBR_DUAL_NORMAL_HEIGHT_CONFLICT",
                    message=f"Texture set {rel} names both normal and heightmap (Vibrant Visuals rejects dual relief)",
                    project_root=project_root, target_file=rel, entity_or_bone=ts_path.stem,
                    measured={"normal": ts_body.get("normal"), "heightmap": ts_body.get("heightmap")},
                    expected_bound="at most one relief layer (normal XOR heightmap)",
                ) if emit else {"code": "PBR_DUAL_NORMAL_HEIGHT_CONFLICT", "target": rel})
            color_stem = str(ts_body.get("color") or ts_path.name.replace(".texture_set.json", ""))
            color_png = ts_path.parent / (color_stem if color_stem.endswith(".png") else f"{color_stem}.png")
            if not color_png.is_file():
                findings.append(_emit_hunter_ticket(
                    layer="L3_VISUAL", gate="BATTERY_D", code="PBR_MISSING_COLOR",
                    message=f"Texture set {rel} missing companion color PNG {color_png.name}",
                    project_root=project_root, target_file=rel, entity_or_bone=color_stem,
                    measured={"missing": color_png.name}, expected_bound="companion color PNG present",
                ) if emit else {"code": "PBR_MISSING_COLOR", "target": rel})
            else:
                try:
                    from PIL import Image
                    from bedrock_forge_2 import pbr_compiler
                    with Image.open(color_png) as cim:
                        lum_err = pbr_compiler.check_albedo_luminance(cim)
                    if lum_err is not None:
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_D", code="PBR_ALBEDO_LUMINANCE_CLAMP",
                            message=f"{color_png.name}: {lum_err['message']}",
                            project_root=project_root, target_file=color_png.relative_to(project_root).as_posix(),
                            entity_or_bone=color_stem, measured=lum_err["measured"],
                            expected_bound=lum_err["expected_bound"],
                        ) if emit else {"code": "PBR_ALBEDO_LUMINANCE_CLAMP", "target": color_png.relative_to(project_root).as_posix()})
                except Exception:
                    pass

            mers_ref = str(ts_body.get("metalness_emissive_roughness_subsurface") or ts_body.get("metalness_emissive_roughness") or "")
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

    for rp in rps:
      for vv_sub in ("lighting", "water", "color_grading"):
        vv_dir = rp / vv_sub
        if vv_dir.is_dir():
          for vp in sorted(vv_dir.rglob("*.json")):
            rel = vp.relative_to(project_root).as_posix()
            try:
              vdoc = json.loads(vp.read_text(encoding="utf-8"))
              if not isinstance(vdoc, dict) or not vdoc.get("format_version"):
                raise ValueError("missing format_version")
            except Exception as e:
              findings.append(_emit_hunter_ticket(
                  layer="L3_VISUAL", gate="BATTERY_D", code="SHADER_CONFIG_INVALID",
                  message=f"Invalid Vibrant Visuals {vv_sub} config {rel}: {e}",
                  project_root=project_root, target_file=rel, entity_or_bone=vp.stem,
                  measured=str(e), expected_bound="valid JSON with format_version",
              ) if emit else {"code": "SHADER_CONFIG_INVALID", "target": rel})
      entity_dir = rp / "models" / "entity"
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


def _bone_aabbs_from_corners(rows: List[Tuple[str, Dict[str, Any], List[Tuple[float, float, float]]]]) -> Dict[str, Tuple[float, float, float, float, float, float]]:
    grouped: Dict[str, List[Tuple[float, float, float]]] = {}
    for bname, _, pts in rows:
        if pts:
            grouped.setdefault(bname, []).extend(pts)
    return {bn: geometry.aabb_of_corners(pts) for bn, pts in grouped.items()}


def sweep_animation_kinematics(
    model: Dict[str, Any],
    anim_doc: Dict[str, Any],
    *,
    fps: float = 15.0,
    target_file: str = "",
    project_root: Optional[Path] = None,
    emit: bool = True,
) -> List[Dict[str, Any]]:
    """Step through compiled animation timelines at 15 FPS and emit L3_VISUAL AABB_INTERSECTION tickets
    if moving parts clip into the hull/other bones or sink below y = 0.
    """
    findings: List[Dict[str, Any]] = []
    geo_entries = animation_compiler._geo_entries(model)
    if not geo_entries:
        return findings
    fp = hashlib.sha256((Path(project_root) / target_file).read_bytes()).hexdigest()[:16] if (project_root and target_file and (Path(project_root) / target_file).is_file()) else "anim-sweep"

    for geo in geo_entries:
        rest_aabbs = _bone_aabbs_from_corners(animation_compiler.posed_cube_world_corners(geo, None, 0.0))
        rest_min_y = {bn: ab[1] for bn, ab in rest_aabbs.items()}
        rest_overlaps = set()
        rest_names = sorted(rest_aabbs)
        for i, ba in enumerate(rest_names):
            for bb in rest_names[i + 1:]:
                if geometry._overlap_vol(rest_aabbs[ba], rest_aabbs[bb]) > 0.05:
                    rest_overlaps.add((ba, bb))

        for anim_name, anim_body in (anim_doc.get("animations") or {}).items():
            if not isinstance(anim_body, dict):
                continue
            anim_bones = set((anim_body.get("bones") or {}).keys()) & set(rest_aabbs.keys())
            if not anim_bones:
                continue
            duration = max(0.05, min(60.0, float(anim_body.get("animation_length") or 1.0)))
            n_steps = max(1, int(math.ceil(duration * fps)))
            reported_ground: set = set()
            reported_pairs: set = set()

            for step in range(n_steps + 1):
                t = min(duration, round(step / fps, 4))
                posed = animation_compiler.posed_cube_world_corners(geo, anim_body, t)
                aabbs = _bone_aabbs_from_corners(posed)

                for bname in sorted(anim_bones):
                    ab = aabbs.get(bname)
                    if ab is not None and bname not in reported_ground and ab[1] < -0.05 and rest_min_y.get(bname, 0.0) >= -0.01:
                        reported_ground.add(bname)
                        measured = {"animation": anim_name, "bone": bname, "timestamp": t, "min_y": round(ab[1], 4), "reason": "ground_clip_below_y0"}
                        expected = {"min_y": 0.0, "fps": fps}
                        msg = f"Animation {anim_name} bone '{bname}' clips below y=0 (min_y={ab[1]:.3f}) at t={t:.3f}s"
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                            message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                            entity_or_bone=bname, measured=measured, expected_bound=expected, model_fingerprint=fp,
                        ) if emit else {"code": "AABB_INTERSECTION", "bone": bname, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})

                bnames = sorted(aabbs)
                for i, ba in enumerate(bnames):
                    for bb in bnames[i + 1:]:
                        if ba not in anim_bones and bb not in anim_bones:
                            continue
                        if (ba, bb) in rest_overlaps or (ba, bb) in reported_pairs:
                            continue
                        ov = geometry._overlap_vol(aabbs[ba], aabbs[bb])
                        if ov > 0.05:
                            reported_pairs.add((ba, bb))
                            moving = ba if ba in anim_bones else bb
                            other = bb if moving == ba else ba
                            measured = {"animation": anim_name, "bone": moving, "other_bone": other, "timestamp": t, "overlap_vol": round(ov, 4), "reason": "hull_clip"}
                            expected = {"max_overlap_vol": 0.05, "fps": fps}
                            msg = f"Animation {anim_name} bone '{moving}' clips '{other}' (vol={ov:.3f}) at t={t:.3f}s"
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="KINEMATIC_SWEEP_15FPS", code="AABB_INTERSECTION",
                                message=msg, project_root=project_root or REPO_ROOT, target_file=target_file,
                                entity_or_bone=moving, measured=measured, expected_bound=expected, model_fingerprint=fp,
                            ) if emit else {"code": "AABB_INTERSECTION", "bone": moving, "other_bone": other, "timestamp": t, "animation": anim_name, "measured": measured, "expected_bound": expected, "message": msg})
    return findings


def run_battery_e(project_root: Path, *, emit: bool = True) -> List[Dict[str, Any]]:
    """Battery E: Multi-Bone Kinematic & Molang Jigs across .geo.json, .animation.json, and BP/entities/*.json."""
    findings: List[Dict[str, Any]] = []
    _, rps = _iter_pack_roots(project_root)
    for rp in rps:
      entity_dir = rp / "models" / "entity"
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
                    parent_cubes = by_name[par]["cubes"]
                    best_pc = parent_cubes[0]
                    dist = float("inf")
                    for pc in parent_cubes:
                        po, ps = pc.get("origin", [0, 0, 0]), pc.get("size", [0, 0, 0])
                        d_pc = max(0.0, *(max(float(po[k]) - float(piv[k]), float(piv[k]) - (float(po[k]) + float(ps[k]))) for k in range(3)))
                        if d_pc < dist:
                            dist = d_pc
                            best_pc = pc
                    if dist > 4.0:
                        po, ps = best_pc.get("origin", [0, 0, 0]), best_pc.get("size", [0, 0, 0])
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_E", code="PIVOT_SOCKET_DETACH",
                            message=f"Bone {bname} pivot {piv} detached by {dist:.2f} px from parent {par}",
                            project_root=project_root, target_file=rel, entity_or_bone=bname,
                            measured={"pivot": piv, "distance_px": round(dist, 3)},
                            expected_bound={"parent_socket": [float(po[k]) + float(ps[k]) / 2.0 for k in range(3)]},
                        ) if emit else {"code": "PIVOT_SOCKET_DETACH", "bone": bname, "target": rel})

    anim_ids: set[str] = set()
    for rp in rps:
      anim_dir = rp / "animations"
      if anim_dir.is_dir():
        for ap in sorted(anim_dir.rglob("*.animation.json")):
            rel = ap.relative_to(project_root).as_posix()
            try:
                adoc = json.loads(ap.read_text(encoding="utf-8"))
            except Exception:
                continue
            for aname, abody in (adoc.get("animations") or {}).items():
                anim_ids.add(aname)
                anim_bones_map = abody.get("bones") or {}
                is_humanoid_anim = any(b in ("waist", "rightArm", "leftArm", "rightLeg", "leftLeg") for b in anim_bones_map)
                for bname, bdata in anim_bones_map.items():
                    if not isinstance(bdata, dict):
                        continue
                    # PLAYER_RIG_TORSO_DETACH: waist or body in humanoid/player animations must not have non-zero position translations
                    if (bname == "waist" or (bname == "body" and is_humanoid_anim)) and "position" in bdata:
                        pos_raw = bdata.get("position")
                        pos_items = list(pos_raw.items()) if isinstance(pos_raw, dict) else ([("0.0", pos_raw)] if isinstance(pos_raw, list) else [])
                        bad_pos = None
                        for pts, pval in pos_items:
                            vec = pval.get("post", pval.get("pre")) if isinstance(pval, dict) else pval
                            if isinstance(vec, list) and len(vec) == 3 and any(isinstance(v, (int, float)) and abs(float(v)) > 1e-6 for v in vec):
                                bad_pos = (pts, vec)
                                break
                        if bad_pos is not None:
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="BATTERY_E", code="PLAYER_RIG_TORSO_DETACH",
                                message=f"Humanoid/player animation {aname} bone '{bname}' has non-zero position {bad_pos[1]} at {bad_pos[0]}s in {rel}; rotate around [0, 12, 0] / [0, 24, 0] only",
                                project_root=project_root, target_file=rel, entity_or_bone=bname,
                                measured={"bone": bname, "animation": aname, "time": bad_pos[0], "position": bad_pos[1]},
                                expected_bound="zero waist/body position translation (rotation only)",
                            ) if emit else {"code": "PLAYER_RIG_TORSO_DETACH", "bone": bname, "animation": aname, "target": rel, "position": bad_pos[1]})
                    rot_raw = bdata.get("rotation")
                    rot_items = list(rot_raw.items()) if isinstance(rot_raw, dict) else ([("0.0", rot_raw)] if isinstance(rot_raw, list) else [])
                    is_spin_loop = False
                    if bool(abody.get("loop")) and len(rot_items) >= 2:
                        vecs = [r for _, r in rot_items if isinstance(r, list) and len(r) == 3 and all(isinstance(x, (int, float)) for x in r)]
                        if len(vecs) == len(rot_items):
                            nz_axes = [ax for ax in range(3) if any(abs(float(v[ax])) > 1e-6 for v in vecs)]
                            if len(nz_axes) == 1:
                                ax = nz_axes[0]
                                seq = [float(v[ax]) for v in vecs]
                                if (seq == sorted(seq) or seq == sorted(seq, reverse=True)) and abs(seq[-1] - seq[0]) >= 359.0:
                                    is_spin_loop = True
                    for ts, rot in rot_items:
                        if isinstance(rot, list):
                            if not is_spin_loop and any(isinstance(v, (int, float)) and abs(float(v)) >= 90.0 for v in rot):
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
    for rp in rps:
      rp_ent = rp / "entity"
      if rp_ent.is_dir() and anim_ids:
        for ep in sorted(rp_ent.rglob("*.json")):
            rel = ep.relative_to(project_root).as_posix()
            try:
                edoc = json.loads(ep.read_text(encoding="utf-8"))
            except Exception:
                continue
            desc = (edoc.get("minecraft:client_entity") or {}).get("description") or {}
            for short_k, anim_ref in (desc.get("animations") or {}).items():
                if isinstance(anim_ref, str) and anim_ref.startswith("animation.") and anim_ref not in anim_ids and not is_vanilla_symbol("animations", anim_ref):
                    findings.append(_emit_hunter_ticket(
                        layer="L2_GATE", gate="BATTERY_E", code="MOLANG_QUERY_OR_LINK_BROKEN",
                        message=f"Entity {rel} links missing animation {anim_ref!r} ({short_k})",
                        project_root=project_root, target_file=rel, entity_or_bone=short_k,
                        measured={"missing_animation": anim_ref}, expected_bound="existing animation ID",
                    ) if emit else {"code": "MOLANG_QUERY_OR_LINK_BROKEN", "link": anim_ref, "target": rel})

    # 5. Check RP/particles/*.json (format_version, basic_render_parameters, emitter rate/lifetime, Molang)
    for rp in rps:
      p_dir = rp / "particles"
      if p_dir.is_dir():
        for pp in sorted(p_dir.rglob("*.json")):
          rel = pp.relative_to(project_root).as_posix()
          try:
            pdoc = json.loads(pp.read_text(encoding="utf-8"))
          except Exception as e:
            findings.append(_emit_hunter_ticket(
                layer="L2_GATE", gate="BATTERY_E", code="PARTICLE_SPEC_INVALID",
                message=f"Invalid particle JSON {rel}: {e}",
                project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                measured=str(e), expected_bound="valid particle JSON",
            ) if emit else {"code": "PARTICLE_SPEC_INVALID", "target": rel})
            continue
          peff = pdoc.get("particle_effect") or {}
          pdesc = peff.get("description") or {}
          brp = pdesc.get("basic_render_parameters") or {}
          pcomps = peff.get("components") or {}
          if not pdoc.get("format_version") or not pdesc.get("identifier"):
            findings.append(_emit_hunter_ticket(
                layer="L2_GATE", gate="BATTERY_E", code="PARTICLE_SPEC_INVALID",
                message=f"Particle {rel} missing format_version or description.identifier",
                project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                measured={"format_version": pdoc.get("format_version")}, expected_bound="valid format_version and identifier",
            ) if emit else {"code": "PARTICLE_SPEC_INVALID", "target": rel})
          ptex = str(brp.get("texture") or "")
          if not brp.get("material") or not ptex:
            findings.append(_emit_hunter_ticket(
                layer="L3_VISUAL", gate="BATTERY_E", code="PARTICLE_SPEC_INVALID",
                message=f"Particle {rel} missing basic_render_parameters material or texture",
                project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                measured=brp, expected_bound="material and texture in basic_render_parameters",
            ) if emit else {"code": "PARTICLE_SPEC_INVALID", "target": rel})
          elif not is_vanilla_symbol("textures", ptex):
            tbase = rp / ptex
            if not tbase.is_file() and not any(tbase.with_suffix(ext).is_file() for ext in (".png", ".tga", ".jpg")):
              findings.append(_emit_hunter_ticket(
                  layer="L3_VISUAL", gate="BATTERY_E", code="DANGLING_RESOURCE_REF",
                  message=f"Particle {rel} references missing texture {ptex!r}",
                  project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                  measured={"missing_texture": ptex}, expected_bound="existing RP particle texture",
              ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": ptex, "target": rel})
          has_rate = any(k.startswith("minecraft:emitter_rate_") for k in pcomps)
          has_life = any(k.startswith("minecraft:emitter_lifetime_") for k in pcomps)
          if not (has_rate and has_life):
            findings.append(_emit_hunter_ticket(
                layer="L2_GATE", gate="BATTERY_E", code="PARTICLE_SPEC_INVALID",
                message=f"Particle {rel} missing emitter_rate_* or emitter_lifetime_* component",
                project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                measured={"has_rate": has_rate, "has_life": has_life}, expected_bound="emitter rate + lifetime components",
            ) if emit else {"code": "PARTICLE_SPEC_INVALID", "target": rel})
          init_expr = ((pcomps.get("minecraft:particle_initialization") or {}).get("creation_expression") or "")
          if isinstance(init_expr, str) and init_expr.count("(") != init_expr.count(")"):
            findings.append(_emit_hunter_ticket(
                layer="L2_GATE", gate="BATTERY_E", code="MOLANG_QUERY_OR_LINK_BROKEN",
                message=f"Malformed Molang parentheses in particle {rel} creation_expression",
                project_root=project_root, target_file=rel, entity_or_bone=pp.stem,
                measured={"expr": init_expr}, expected_bound="balanced Molang expression",
            ) if emit else {"code": "MOLANG_QUERY_OR_LINK_BROKEN", "target": rel})

    return findings


def run_battery_f(
    project_root: Path,
    *,
    emit: bool = True,
    check_deprecated_1x: bool = True,
    check_pbr_cap: bool = True,
) -> List[Dict[str, Any]]:
    """Battery F: Cross-File Bedrock Reference & Identifier Graph across resolved (bp_root, rp_root) pairs."""
    findings: List[Dict[str, Any]] = []
    pairs = pack_resolver.resolve_pack_roots(project_root)
    if not pairs:
        bp_fb = project_root / "BP" if (project_root / "BP").is_dir() else None
        rp_fb = project_root / "RP" if (project_root / "RP").is_dir() else None
        if bp_fb or rp_fb:
            pairs = [(bp_fb, rp_fb)]

    for bp_root, rp_root in pairs:
        geo_ids: set[str] = set()
        anim_ids: set[str] = set()
        ac_ids: set[str] = set()
        rc_docs: List[Tuple[str, Dict[str, Any]]] = []
        rp_entities: Dict[str, Dict[str, Any]] = {}

        if rp_root and rp_root.is_dir():
            for gp in sorted(rp_root.rglob("*.geo.json")):
                try:
                    gdoc = json.loads(gp.read_text(encoding="utf-8"))
                    for g in gdoc.get("minecraft:geometry") or []:
                        ident = ((g.get("description") or {}).get("identifier") if isinstance(g, dict) else None)
                        if ident:
                            geo_ids.add(str(ident))
                    for k in gdoc:
                        if isinstance(k, str) and k.startswith("geometry."):
                            geo_ids.add(k)
                except Exception:
                    pass
            for ap in sorted(rp_root.rglob("*.animation.json")):
                try:
                    adoc = json.loads(ap.read_text(encoding="utf-8"))
                    anim_ids.update((adoc.get("animations") or {}).keys())
                except Exception:
                    pass
            for acp in sorted(rp_root.rglob("*.animation_controllers.json")):
                try:
                    acdoc = json.loads(acp.read_text(encoding="utf-8"))
                    ac_ids.update((acdoc.get("animation_controllers") or {}).keys())
                except Exception:
                    pass
            rc_dir = rp_root / "render_controllers"
            if rc_dir.is_dir():
                for rcp in sorted(rc_dir.rglob("*.json")):
                    try:
                        rc_docs.append((rcp.relative_to(project_root).as_posix(), json.loads(rcp.read_text(encoding="utf-8"))))
                    except Exception:
                        pass

            rp_ent_dir = rp_root / "entity"
            if rp_ent_dir.is_dir():
                for ep in sorted(rp_ent_dir.rglob("*.json")):
                    rel = ep.relative_to(project_root).as_posix()
                    try:
                        edoc = json.loads(ep.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    desc = (edoc.get("minecraft:client_entity") or {}).get("description") or {}
                    eid = str(desc.get("identifier") or "")
                    if eid:
                        rp_entities[eid] = {"rel": rel, "desc": desc}
                    # 1. DANGLING_RESOURCE_REF
                    for gkey, gref in (desc.get("geometry") or {}).items():
                        if isinstance(gref, str) and geo_ids and gref not in geo_ids and not is_vanilla_symbol("geometries", gref):
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                message=f"Client entity {rel} references missing geometry {gref!r} ({gkey})",
                                project_root=project_root, target_file=rel, entity_or_bone=f"{eid or rel}:{gkey}",
                                measured={"missing_geometry": gref}, expected_bound="existing .geo.json identifier",
                            ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": gref, "target": rel})
                    for tkey, tref in (desc.get("textures") or {}).items():
                        if isinstance(tref, str) and tref.startswith("textures/") and not is_vanilla_symbol("textures", tref):
                            tex_base = rp_root / tref
                            if not any((tex_base.with_suffix(ext)).is_file() for ext in (".png", ".tga", ".jpg")) and not tex_base.is_file():
                                findings.append(_emit_hunter_ticket(
                                    layer="L3_VISUAL", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                    message=f"Client entity {rel} references missing texture {tref!r} ({tkey})",
                                    project_root=project_root, target_file=rel, entity_or_bone=f"{eid or rel}:{tkey}",
                                    measured={"missing_texture": tref}, expected_bound="existing RP texture file",
                                ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": tref, "target": rel})
                    for akey, aref in (desc.get("animations") or {}).items():
                        if isinstance(aref, str):
                            if aref.startswith("animation.") and anim_ids and aref not in anim_ids and not is_vanilla_symbol("animations", aref):
                                findings.append(_emit_hunter_ticket(
                                    layer="L2_GATE", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                    message=f"Client entity {rel} references missing animation {aref!r} ({akey})",
                                    project_root=project_root, target_file=rel, entity_or_bone=f"{eid or rel}:{akey}",
                                    measured={"missing_animation": aref}, expected_bound="existing animation ID",
                                ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": aref, "target": rel})
                            if aref.startswith("controller.animation.") and ac_ids and aref not in ac_ids and not is_vanilla_symbol("animation_controllers", aref):
                                findings.append(_emit_hunter_ticket(
                                    layer="L2_GATE", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                    message=f"Client entity {rel} references missing animation_controller {aref!r} ({akey})",
                                    project_root=project_root, target_file=rel, entity_or_bone=f"{eid or rel}:{akey}",
                                    measured={"missing_controller": aref}, expected_bound="existing animation_controller ID",
                                ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": aref, "target": rel})

                    # 3. RENDER_CONTROLLER_MISMATCH
                    decl_geos = set((desc.get("geometry") or {}).keys())
                    decl_texs = set((desc.get("textures") or {}).keys())
                    rc_refs = set()
                    for rc_item in desc.get("render_controllers") or []:
                        if isinstance(rc_item, str):
                            rc_refs.add(rc_item)
                        elif isinstance(rc_item, dict):
                            rc_refs.update(rc_item.keys())
                    for rc_rel, rcdoc in rc_docs:
                        for rc_id, rc_body in (rcdoc.get("render_controllers") or {}).items():
                            if rc_id not in rc_refs or not isinstance(rc_body, dict):
                                continue
                            g_val = rc_body.get("geometry")
                            g_list = [g_val] if isinstance(g_val, str) else (g_val if isinstance(g_val, list) else [])
                            for gexpr in g_list:
                                if isinstance(gexpr, str) and gexpr.startswith("Geometry.") and decl_geos:
                                    gkey = gexpr.split(".", 1)[1]
                                    if gkey.isidentifier() and gkey not in decl_geos:
                                        findings.append(_emit_hunter_ticket(
                                            layer="L3_VISUAL", gate="BATTERY_F", code="RENDER_CONTROLLER_MISMATCH",
                                            message=f"Render controller {rc_id} uses undeclared {gexpr} for {eid or rel}",
                                            project_root=project_root, target_file=rc_rel, entity_or_bone=rc_id,
                                            measured={"undeclared": gexpr, "declared": sorted(decl_geos)},
                                            expected_bound="Geometry.<key> declared in client_entity",
                                        ) if emit else {"code": "RENDER_CONTROLLER_MISMATCH", "ref": gexpr, "target": rc_rel})
                            for texpr in (rc_body.get("textures") or []):
                                if isinstance(texpr, str) and texpr.startswith("Texture.") and decl_texs:
                                    tkey = texpr.split(".", 1)[1]
                                    if tkey.isidentifier() and tkey not in decl_texs:
                                        findings.append(_emit_hunter_ticket(
                                            layer="L3_VISUAL", gate="BATTERY_F", code="RENDER_CONTROLLER_MISMATCH",
                                            message=f"Render controller {rc_id} uses undeclared {texpr} for {eid or rel}",
                                            project_root=project_root, target_file=rc_rel, entity_or_bone=rc_id,
                                            measured={"undeclared": texpr, "declared": sorted(decl_texs)},
                                            expected_bound="Texture.<key> declared in client_entity",
                                        ) if emit else {"code": "RENDER_CONTROLLER_MISMATCH", "ref": texpr, "target": rc_rel})

        # 2. BROKEN_ENTITY_BRIDGE (BP <-> RP entity identifiers & loot tables)
        if bp_root and bp_root.is_dir():
            bp_ent_dir = bp_root / "entities"
            if bp_ent_dir.is_dir():
                for bep in sorted(bp_ent_dir.rglob("*.json")):
                    rel = bep.relative_to(project_root).as_posix()
                    try:
                        bdoc = json.loads(bep.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    ment = bdoc.get("minecraft:entity") or {}
                    bdesc = ment.get("description") or {}
                    bid = str(bdesc.get("identifier") or "")
                    if bid and rp_entities and bid not in rp_entities and not is_vanilla_symbol("entities", bid):
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="BROKEN_ENTITY_BRIDGE",
                            message=f"BP entity {bid} ({rel}) has no matching RP client_entity identifier",
                            project_root=project_root, target_file=rel, entity_or_bone=bid,
                            measured={"bp_identifier": bid}, expected_bound="matching RP client_entity identifier",
                        ) if emit else {"code": "BROKEN_ENTITY_BRIDGE", "identifier": bid, "target": rel})
                    loot_comp = (ment.get("components") or {}).get("minecraft:loot") or {}
                    lt_path = loot_comp.get("table") if isinstance(loot_comp, dict) else None
                    if isinstance(lt_path, str) and not (bp_root / lt_path).is_file():
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="BROKEN_ENTITY_BRIDGE",
                            message=f"BP entity {bid or rel} references missing loot table {lt_path!r}",
                            project_root=project_root, target_file=rel, entity_or_bone=bid or rel,
                            measured={"missing_loot_table": lt_path}, expected_bound="existing BP loot_tables/*.json",
                        ) if emit else {"code": "BROKEN_ENTITY_BRIDGE", "loot_table": lt_path, "target": rel})

            # 4. SCRIPT_OR_ITEM_REF_ORPHAN (item_texture.json vs BP items)
            item_tex_keys: set[str] = set()
            if rp_root and (rp_root / "textures" / "item_texture.json").is_file():
                try:
                    itdoc = json.loads((rp_root / "textures" / "item_texture.json").read_text(encoding="utf-8"))
                    item_tex_keys = set((itdoc.get("texture_data") or {}).keys())
                except Exception:
                    pass
            bp_items_dir = bp_root / "items"
            if bp_items_dir.is_dir() and item_tex_keys:
                for ip in sorted(bp_items_dir.rglob("*.json")):
                    rel = ip.relative_to(project_root).as_posix()
                    try:
                        idoc = json.loads(ip.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    mitem = idoc.get("minecraft:item") or {}
                    iid = str((mitem.get("description") or {}).get("identifier") or ip.stem)
                    icon_comp = (mitem.get("components") or {}).get("minecraft:icon")
                    icon_name = None
                    if isinstance(icon_comp, str):
                        icon_name = icon_comp
                    elif isinstance(icon_comp, dict):
                        icon_name = (icon_comp.get("textures") or {}).get("default") or icon_comp.get("texture")
                    if isinstance(icon_name, str) and icon_name not in item_tex_keys and not is_vanilla_symbol("items", iid) and not is_vanilla_symbol("textures", icon_name):
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="SCRIPT_OR_ITEM_REF_ORPHAN",
                            message=f"BP item {iid} ({rel}) references orphan icon {icon_name!r} missing in item_texture.json",
                            project_root=project_root, target_file=rel, entity_or_bone=iid,
                            measured={"missing_icon": icon_name}, expected_bound="registered in RP/textures/item_texture.json",
                        ) if emit else {"code": "SCRIPT_OR_ITEM_REF_ORPHAN", "icon": icon_name, "target": rel})

            # 5. Off-hand / Attachable geometry & texture bindings
            if rp_root and (rp_root / "attachables").is_dir():
                for atp in sorted((rp_root / "attachables").rglob("*.json")):
                    arel = atp.relative_to(project_root).as_posix()
                    try:
                        adoc = json.loads(atp.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    adesc = (adoc.get("minecraft:attachable") or {}).get("description") or {}
                    aid = str(adesc.get("identifier") or atp.stem)
                    for gk, gv in (adesc.get("geometry") or {}).items():
                        if isinstance(gv, str) and geo_ids and gv not in geo_ids and not is_vanilla_symbol("geometries", gv):
                            findings.append(_emit_hunter_ticket(
                                layer="L3_VISUAL", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                message=f"Attachable {arel} references missing geometry {gv!r} ({gk})",
                                project_root=project_root, target_file=arel, entity_or_bone=f"{aid}:{gk}",
                                measured={"missing_geometry": gv}, expected_bound="existing .geo.json identifier",
                            ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": gv, "target": arel})
                    for tk, tv in (adesc.get("textures") or {}).items():
                        if isinstance(tv, str) and tv.startswith("textures/") and not is_vanilla_symbol("textures", tv):
                            tbase = rp_root / tv
                            if not tbase.is_file() and not any(tbase.with_suffix(ext).is_file() for ext in (".png", ".tga", ".jpg")):
                                findings.append(_emit_hunter_ticket(
                                    layer="L3_VISUAL", gate="BATTERY_F", code="DANGLING_RESOURCE_REF",
                                    message=f"Attachable {arel} references missing texture {tv!r} ({tk})",
                                    project_root=project_root, target_file=arel, entity_or_bone=f"{aid}:{tk}",
                                    measured={"missing_texture": tv}, expected_bound="existing RP texture file",
                                ) if emit else {"code": "DANGLING_RESOURCE_REF", "ref": tv, "target": arel})

            # 6. Block selection_box schema check (array-typed selection_box fails Bedrock parser)
            if bp_root and (bp_root / "blocks").is_dir():
                for blkp in sorted((bp_root / "blocks").rglob("*.json")):
                    brel = blkp.relative_to(project_root).as_posix()
                    try:
                        bdoc = json.loads(blkp.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    mb = bdoc.get("minecraft:block") or {}
                    bid = str((mb.get("description") or {}).get("identifier") or blkp.stem)
                    comp_sets = [mb.get("components") or {}]
                    for perm in mb.get("permutations") or []:
                        if isinstance(perm, dict) and isinstance(perm.get("components"), dict):
                            comp_sets.append(perm["components"])
                    for comps in comp_sets:
                        sb = comps.get("minecraft:selection_box")
                        if isinstance(sb, list):
                            findings.append(_emit_hunter_ticket(
                                layer="L2_GATE", gate="BATTERY_F", code="INVALID_SELECTION_BOX_SCHEMA",
                                message=f"Block {bid} ({brel}) has array-typed minecraft:selection_box; Bedrock requires an object or boolean",
                                project_root=project_root, target_file=brel, entity_or_bone=bid,
                                measured={"selection_box_type": "list", "len": len(sb)},
                                expected_bound="single object {origin, size} or boolean",
                            ) if emit else {"code": "INVALID_SELECTION_BOX_SCHEMA", "target": brel, "identifier": bid})
                            break

            # 7. Duplicate shapeless crafting_table recipe ingredient signatures
            if bp_root and (bp_root / "recipes").is_dir():
                seen_shapeless: Dict[Tuple[Tuple[str, int, int], ...], str] = {}
                for rcp in sorted((bp_root / "recipes").rglob("*.json")):
                    rrel = rcp.relative_to(project_root).as_posix()
                    try:
                        rdoc = json.loads(rcp.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    rs = rdoc.get("minecraft:recipe_shapeless")
                    if not isinstance(rs, dict):
                        continue
                    tags = [str(t) for t in (rs.get("tags") or [])]
                    if "crafting_table" not in tags:
                        continue
                    rid = str((rs.get("description") or {}).get("identifier") or rcp.stem)
                    sig = tuple(sorted(
                        (str(ing.get("item") or ing.get("tag") or ""), int(ing.get("data", 0)), int(ing.get("count", 1)))
                        for ing in (rs.get("ingredients") or [])
                        if isinstance(ing, dict)
                    ))
                    if not sig:
                        continue
                    if sig in seen_shapeless:
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="DUPLICATE_SHAPELESS_RECIPE",
                            message=f"Shapeless crafting_table recipe {rid} ({rrel}) duplicates ingredients of {seen_shapeless[sig]}",
                            project_root=project_root, target_file=rrel, entity_or_bone=rid,
                            measured={"ingredients": [list(x) for x in sig], "conflicts_with": seen_shapeless[sig]},
                            expected_bound="unique crafting_table shapeless ingredient signature or stonecutter tag",
                        ) if emit else {"code": "DUPLICATE_SHAPELESS_RECIPE", "target": rrel, "identifier": rid, "conflicts_with": seen_shapeless[sig]})
                    else:
                        seen_shapeless[sig] = rrel

            # 8. DEPRECATED_SCRIPT_API_1X & UNSAFE_BEFORE_EVENT_MUTATION
            if check_deprecated_1x and bp_root and (bp_root / "manifest.json").is_file():
                try:
                    bm = json.loads((bp_root / "manifest.json").read_text(encoding="utf-8"))
                    for dep in bm.get("dependencies") or []:
                        mn = str(dep.get("module_name") or "")
                        mv = str(dep.get("version") or "")
                        if mn in ("@minecraft/server", "@minecraft/server-ui") and mv.startswith("1."):
                            findings.append(_emit_hunter_ticket(
                                layer="L2_GATE", gate="BATTERY_F", code="DEPRECATED_SCRIPT_API_1X",
                                message=f"BP manifest depends on legacy 1.x {mn}@{mv} (upgrade to 2.x)",
                                project_root=project_root, target_file=(bp_root / "manifest.json").relative_to(project_root).as_posix(),
                                entity_or_bone=f"{mn}@{mv}", measured={"module": mn, "version": mv},
                                expected_bound=">= 2.0.0",
                            ) if emit else {"code": "DEPRECATED_SCRIPT_API_1X", "module": mn, "version": mv, "target": (bp_root / "manifest.json").relative_to(project_root).as_posix()})
                except Exception:
                    pass

            if bp_root and (bp_root / "scripts").is_dir():
                _mut_rx = re.compile(r"\.(?:setType|setBlockType|setPermutation|spawnEntity|spawnItem|runCommand|setDynamicProperty|addEffect|applyDamage|teleport|kill|triggerEvent)\s*\(")
                _1x_rx = re.compile(r"\b(?:world\.beforeEvents\.worldInitialize|world\.events\.)")
                for js in sorted((bp_root / "scripts").rglob("*.js")):
                    jrel = js.relative_to(project_root).as_posix()
                    txt = js.read_text(encoding="utf-8", errors="ignore")
                    if _1x_rx.search(txt):
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="DEPRECATED_SCRIPT_API_1X",
                            message=f"Script {jrel} uses legacy @minecraft/server 1.x API",
                            project_root=project_root, target_file=jrel, entity_or_bone=js.stem,
                            measured={"file": jrel}, expected_bound="@minecraft/server 2.x API",
                        ) if emit else {"code": "DEPRECATED_SCRIPT_API_1X", "target": jrel})
                    for m in re.finditer(r"world\.beforeEvents\.[A-Za-z0-9_]+\.subscribe\s*\(", txt):
                        snippet = txt[m.start():m.start() + 500]
                        if _mut_rx.search(snippet) and "system.run(" not in snippet and "system.runTimeout(" not in snippet:
                            findings.append(_emit_hunter_ticket(
                                layer="L2_GATE", gate="BATTERY_F", code="UNSAFE_BEFORE_EVENT_MUTATION",
                                message=f"Script {jrel} mutates world/entity state inside world.beforeEvents without system.run(...) deferral",
                                project_root=project_root, target_file=jrel, entity_or_bone=js.stem,
                                measured={"file": jrel}, expected_bound="defer mutations with system.run(...)",
                            ) if emit else {"code": "UNSAFE_BEFORE_EVENT_MUTATION", "target": jrel})
                            break

            # 9. MISSING_PROPERTY_CLIENT_SYNC & PLAYER_ENTITY_CONFLICT
            bp_props: Dict[str, bool] = {}
            if bp_root and (bp_root / "entities").is_dir():
                for ep in sorted((bp_root / "entities").rglob("*.json")):
                    erel = ep.relative_to(project_root).as_posix()
                    try:
                        edoc = json.loads(ep.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    desc = (edoc.get("minecraft:entity") or {}).get("description") or {}
                    if desc.get("identifier") == "minecraft:player":
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="PLAYER_ENTITY_CONFLICT",
                            message=f"BP entity {erel} overrides vanilla minecraft:player",
                            project_root=project_root, target_file=erel, entity_or_bone="minecraft:player",
                            measured={"override": erel}, expected_bound="no minecraft:player override",
                        ) if emit else {"code": "PLAYER_ENTITY_CONFLICT", "target": erel})
                    for pname, pval in (desc.get("properties") or {}).items():
                        cs = bool(pval.get("client_sync", False)) if isinstance(pval, dict) else False
                        bp_props[str(pname)] = bp_props.get(str(pname), False) or cs

            rot_anims: set[str] = set()
            fp_anim_z: Dict[str, List[float]] = {}
            if rp_root and (rp_root / "animations").is_dir():
                for ap in sorted((rp_root / "animations").rglob("*.json")):
                    arel = ap.relative_to(project_root).as_posix()
                    txt = ap.read_text(encoding="utf-8", errors="ignore")
                    for prop in re.findall(r"q(?:uery)?\.property\(\s*['\"]([^'\"]+)['\"]\s*\)", txt):
                        if prop not in bp_props or not bp_props[prop]:
                            findings.append(_emit_hunter_ticket(
                                layer="L2_GATE", gate="BATTERY_F", code="MISSING_PROPERTY_CLIENT_SYNC",
                                message=f"Animation {arel} queries q.property({prop!r}) missing BP definition or client_sync:true",
                                project_root=project_root, target_file=arel, entity_or_bone=prop,
                                measured={"property": prop, "defined": prop in bp_props, "client_sync": bp_props.get(prop, False)},
                                expected_bound="BP entity property with client_sync: true",
                            ) if emit else {"code": "MISSING_PROPERTY_CLIENT_SYNC", "property": prop, "target": arel})
                    try:
                        adoc = json.loads(txt)
                    except Exception:
                        continue
                    for aname, abody in (adoc.get("animations") or {}).items():
                        if not isinstance(abody, dict):
                            continue
                        for _bn, bdata in (abody.get("bones") or {}).items():
                            if not isinstance(bdata, dict):
                                continue
                            if "rotation" in bdata:
                                rot_anims.add(aname)
                            pos = bdata.get("position")
                            if "first_person" in aname.lower() and isinstance(pos, list) and len(pos) == 3 and isinstance(pos[2], (int, float)):
                                fp_anim_z.setdefault(aname, []).append(float(pos[2]))

            # 10. ATTACHABLE_EYE_CLIP (first_person z <= -2.5)
            for aname, zs in fp_anim_z.items():
                bad_z = [z for z in zs if z > -2.5]
                if bad_z:
                    findings.append(_emit_hunter_ticket(
                        layer="L3_VISUAL", gate="BATTERY_F", code="ATTACHABLE_EYE_CLIP",
                        message=f"First-person animation {aname} has Z offset {bad_z[0]} > -2.5 (camera near-plane clip)",
                        project_root=project_root, target_file=f"RP/animations/{aname}", entity_or_bone=aname,
                        measured={"z": bad_z[0]}, expected_bound="z <= -2.5",
                    ) if emit else {"code": "ATTACHABLE_EYE_CLIP", "animation": aname, "z": bad_z[0]})

            if rp_root and (rp_root / "attachables").is_dir():
                for atp in sorted((rp_root / "attachables").rglob("*.json")):
                    arel = atp.relative_to(project_root).as_posix()
                    try:
                        adoc = json.loads(atp.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    adesc = (adoc.get("minecraft:attachable") or {}).get("description") or {}
                    aid = str(adesc.get("identifier") or atp.stem)
                    for ak, av in (adesc.get("animations") or {}).items():
                        if "first_person" in str(ak).lower() and isinstance(av, str) and av in fp_anim_z:
                            bad_z = [z for z in fp_anim_z[av] if z > -2.5]
                            if bad_z:
                                findings.append(_emit_hunter_ticket(
                                    layer="L3_VISUAL", gate="BATTERY_F", code="ATTACHABLE_EYE_CLIP",
                                    message=f"Attachable {aid} ({arel}) first-person pose {av} has Z={bad_z[0]} > -2.5",
                                    project_root=project_root, target_file=arel, entity_or_bone=aid,
                                    measured={"z": bad_z[0], "animation": av}, expected_bound="z <= -2.5",
                                ) if emit else {"code": "ATTACHABLE_EYE_CLIP", "target": arel, "z": bad_z[0]})

            # 11. MISSING_SHORTEST_PATH_BLEND in RP/animation_controllers/*.json
            if rp_root and (rp_root / "animation_controllers").is_dir():
                for acp in sorted((rp_root / "animation_controllers").rglob("*.json")):
                    acrel = acp.relative_to(project_root).as_posix()
                    txt = acp.read_text(encoding="utf-8", errors="ignore")
                    for prop in re.findall(r"q(?:uery)?\.property\(\s*['\"]([^'\"]+)['\"]\s*\)", txt):
                        if prop not in bp_props or not bp_props[prop]:
                            findings.append(_emit_hunter_ticket(
                                layer="L2_GATE", gate="BATTERY_F", code="MISSING_PROPERTY_CLIENT_SYNC",
                                message=f"Animation controller {acrel} queries q.property({prop!r}) missing BP definition or client_sync:true",
                                project_root=project_root, target_file=acrel, entity_or_bone=prop,
                                measured={"property": prop}, expected_bound="BP entity property with client_sync: true",
                            ) if emit else {"code": "MISSING_PROPERTY_CLIENT_SYNC", "property": prop, "target": acrel})
                    try:
                        acdoc = json.loads(txt)
                    except Exception:
                        continue
                    for cname, cbody in (acdoc.get("animation_controllers") or {}).items():
                        for sname, sbody in (cbody.get("states") or {}).items():
                            if not isinstance(sbody, dict):
                                continue
                            bound_anims = []
                            for aitem in sbody.get("animations") or []:
                                if isinstance(aitem, str):
                                    bound_anims.append(aitem)
                                elif isinstance(aitem, dict):
                                    bound_anims.extend(aitem.keys())
                            has_rot = any(a in rot_anims for a in bound_anims) or not rot_anims
                            if has_rot and (sbody.get("transitions") or []) and sbody.get("blend_via_shortest_path") is not True:
                                findings.append(_emit_hunter_ticket(
                                    layer="L2_GATE", gate="BATTERY_F", code="MISSING_SHORTEST_PATH_BLEND",
                                    message=f"Controller {cname} state {sname} ({acrel}) has transitions without blend_via_shortest_path: true",
                                    project_root=project_root, target_file=acrel, entity_or_bone=f"{cname}.{sname}",
                                    measured={"blend_via_shortest_path": sbody.get("blend_via_shortest_path")},
                                    expected_bound={"blend_via_shortest_path": True},
                                ) if emit else {"code": "MISSING_SHORTEST_PATH_BLEND", "target": acrel, "state": f"{cname}.{sname}"})
                    # 11b. BONE_CHANNEL_OVERLAP
                    rp_anim_docs: Dict[str, Dict[str, Any]] = {}
                    if (rp_root / "animations").is_dir():
                        for af in sorted((rp_root / "animations").rglob("*.json")):
                            try:
                                rp_anim_docs[af.name] = json.loads(af.read_text(encoding="utf-8"))
                            except Exception:
                                pass
                    for ov in animation_compiler.check_bone_channel_overlap(acdoc, rp_anim_docs):
                        findings.append(_emit_hunter_ticket(
                            layer="L3_VISUAL", gate="BATTERY_F", code="BONE_CHANNEL_OVERLAP",
                            message=f"Controller {ov['controller']}.{ov['state']} ({acrel}) activates {ov['anim_a']} and {ov['anim_b']} writing to shared bone(s) {ov['bones']} without additive blending",
                            project_root=project_root, target_file=acrel, entity_or_bone=f"{ov['controller']}.{ov['state']}",
                            measured=ov, expected_bound="separate bone channels (base vs upper_action) or explicit additive blending",
                        ) if emit else {"code": "BONE_CHANNEL_OVERLAP", "target": acrel, **ov})

            # 12. MISSING_PBR_CAPABILITY in RP/manifest.json
            if check_pbr_cap and rp_root and (rp_root / "manifest.json").is_file():
                rrel = (rp_root / "manifest.json").relative_to(project_root).as_posix()
                try:
                    rm = json.loads((rp_root / "manifest.json").read_text(encoding="utf-8"))
                    if "modules" not in rm:
                        raise ValueError("stub manifest")
                    caps = [str(c).lower() for c in (rm.get("capabilities") or [])]
                    raw_mev = (rm.get("header") or {}).get("min_engine_version") or [0, 0, 0]
                    mev = tuple(int(x) for x in raw_mev[:3]) if len(raw_mev) >= 3 else (0, 0, 0)
                    has_pbr = ("pbr" in caps) or ("raytraced" in caps)
                    if not has_pbr or mev < (1, 21, 120):
                        target_mev = [1, 21, 120] if mev < (1, 21, 120) else list(mev)
                        patch_pbr = {
                            "op": "add_pbr_capability",
                            "args": {
                                "manifest": rrel,
                                "capabilities": ["pbr"],
                                "min_engine_version": target_mev,
                            },
                        }
                        findings.append(_emit_hunter_ticket(
                            layer="L2_GATE", gate="BATTERY_F", code="MISSING_PBR_CAPABILITY",
                            message=f"RP manifest {rrel} missing PBR capability or min_engine_version >= [1,21,120] (Vibrant Visuals risk)",
                            project_root=project_root, target_file=rrel, entity_or_bone="RP/manifest.json",
                            measured={"capabilities": caps, "min_engine_version": list(mev)},
                            expected_bound={"capabilities": ["pbr"], "min_engine_version": ">= [1, 21, 120]"},
                            computed_valid_patch=patch_pbr,
                        ) if emit else {
                            "code": "MISSING_PBR_CAPABILITY",
                            "target": rrel,
                            "measured": {"capabilities": caps, "min_engine_version": list(mev)},
                            "computed_valid_patch": patch_pbr,
                        })
                except Exception:
                    pass

    return findings


def parse_content_logs(
    log_dir: Path | str = Path(r"C:\Users\Nkara\AppData\Roaming\Minecraft Bedrock\logs"),
    *,
    max_files: int = 3,
    project_root: Optional[Path] = None,
    emit: bool = False,
) -> List[Dict[str, Any]]:
    """Parse newest ContentLog*.txt files and emit mule.shop_ticket/v1 tickets for engine errors/downgrades."""
    ldir = Path(log_dir)
    if not ldir.is_dir():
        return []
    logs = sorted(ldir.glob("ContentLog*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)[:max_files]
    proot = Path(project_root) if project_root else REPO_ROOT
    tickets: List[Dict[str, Any]] = []
    seen_sigs: set[str] = set()

    for lp in logs:
        try:
            lines = lp.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
        for line in lines:
            low = line.lower()
            if "[error]" not in low and "[warning]" not in low:
                continue
            code = ""
            target = lp.name
            patch: Optional[Dict[str, Any]] = None
            if ("vibrant visuals" in low or "deferred" in low) and ("fancy" in low or "downgrad" in low or "capabilit" in low):
                code = "VIBRANT_VISUALS_STACK_CONFLICT"
                patch = {"op": "add_pbr_capability", "args": {"capabilities": ["pbr"], "min_engine_version": [1, 21, 120]}}
            elif "minecraft:selection_box" in low or "block definition parsing failed" in low:
                code = "INVALID_SELECTION_BOX_SCHEMA"
            elif "adding duplicate crafting_table recipe" in low or "has the same ingredients as" in low:
                code = "DUPLICATE_SHAPELESS_RECIPE"
            elif "unhandled request for unknown variable" in low:
                code = "MOLANG_QUERY_OR_LINK_BROKEN"
            if not code:
                continue
            sig = f"{code}|{line[:120]}"
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            if emit:
                tickets.append(_emit_hunter_ticket(
                    layer="L2_GATE", gate="CONTENT_LOG", code=code,
                    message=line[:400], project_root=proot, target_file=target,
                    entity_or_bone=code, measured={"log_file": lp.name, "line": line[:240]},
                    expected_bound="clean Minecraft Bedrock ContentLog",
                    computed_valid_patch=patch,
                ))
            else:
                tickets.append(wal_bridge.build_shop_ticket(
                    layer="L2_GATE", gate="CONTENT_LOG", code=code,
                    message=line[:400], root=proot, target_file=target,
                    entity_or_bone=code, measured={"log_file": lp.name, "line": line[:240]},
                    expected_bound="clean Minecraft Bedrock ContentLog",
                    computed_valid_patch=patch,
                ))
    return tickets


def check_noop_zero_delta_patch(patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Reject zero-delta geometry/patch operations that mutate nothing (NOOP_ZERO_DELTA_PATCH)."""
    if not isinstance(patch, dict) or not patch:
        return {"code": "NOOP_ZERO_DELTA_PATCH", "reason": "empty patch"}
    op = str(patch.get("op") or "")
    args = patch.get("args") if isinstance(patch.get("args"), dict) else patch
    if op == "offset_coplanar_face" and abs(float(args.get("delta", 0.0))) == 0.0:
        return {"code": "NOOP_ZERO_DELTA_PATCH", "reason": "offset_coplanar_face delta == 0.0"}
    if op == "clamp_uv_origin" and args.get("uv_old") is not None and args.get("uv_new") == args.get("uv_old"):
        return {"code": "NOOP_ZERO_DELTA_PATCH", "reason": "clamp_uv_origin uv_new == uv_old"}
    if op == "clamp_cube_origin" and args.get("origin_old") is not None and args.get("origin_new") == args.get("origin_old"):
        return {"code": "NOOP_ZERO_DELTA_PATCH", "reason": "clamp_cube_origin origin_new == origin_old"}
    return None


def _timed_battery(root: Path, letter: str, run: Any) -> List[Dict[str, Any]]:
    """Run one battery and log it to branch_telemetry (ai_family issue_hunter) when the project already has a bus DB."""
    t0 = time.monotonic()
    findings = run()
    if (root / branch_telemetry.DB_NAME).is_file():
        code = str(findings[0].get("code") or (findings[0].get("fault") or {}).get("code") or "FINDINGS") if findings else ""
        branch_telemetry.record(root, f"issue_hunter_battery_{letter}", ok=not findings, latency_ms=(time.monotonic() - t0) * 1000,
                                fault_code=code, outcome="PASS" if not findings else "FAIL", ai_family="issue_hunter",
                                branch_id=f"issue_hunter:{root.name}")
    return findings


def hunt_project(project_root: Path, *, check_locks: bool = False, emit: bool = True) -> Dict[str, Any]:
    root = Path(project_root)
    a = _timed_battery(root, "a", lambda: run_battery_a(root, emit=emit))
    c = _timed_battery(root, "c", lambda: run_battery_c(root, check_locks=check_locks, emit=emit))
    d = _timed_battery(root, "d", lambda: run_battery_d(root, emit=emit))
    e = _timed_battery(root, "e", lambda: run_battery_e(root, emit=emit))
    f = _timed_battery(root, "f", lambda: run_battery_f(root, emit=emit))
    combined = a + c + d + e + f
    deduped = deduplicate_findings(combined)
    return {
        "project": root.name,
        "battery_a_count": len(a),
        "battery_c_count": len(c),
        "battery_d_count": len(d),
        "battery_e_count": len(e),
        "battery_f_count": len(f),
        "raw_total_issues": len(combined),
        "total_issues": len(deduped),
        "issues": deduped[:10],
        "all_issues": deduped,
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
    parser.add_argument("--addon-path", default="", help="Direct path to an add-on repository.")
    parser.add_argument("--all", action="store_true", help="Scan all projects under FORGE2_PROJECTS.")
    parser.add_argument("--check-locks", action="store_true", help="Enforce icacls write-lock check.")
    args = parser.parse_args(argv)

    prof = os_profile.detect()
    if args.addon_path:
        res = hunt_project(Path(args.addon_path), check_locks=args.check_locks, emit=False)
    elif args.project:
        res = hunt_project(prof.projects_root / args.project, check_locks=args.check_locks)
    else:
        res = hunt_all(prof.projects_root, check_locks=args.check_locks)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
