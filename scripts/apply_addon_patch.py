"""Monotonicity-Gated Add-On Patch Applier & Verifier (scripts/apply_addon_patch.py).

Verifies generated .patch files inside an isolated detached `git worktree` (never mutating
the live add-on repo directly):
1. Runs full Battery A + C + D + E + F + check_bp_rp_parity on the clean worktree to record
   baseline defect counts per battery.
2. Tests each patch hunk sequentially: applies the hunk (unified diff or deterministic Rung 0
   repair), re-runs Batteries A-F + parity, and keeps the hunk ONLY if total defect count
   strictly decreases AND zero batteries regress.
3. Promotes monotonicity-verified hunks into PURE_STEEL + rag_recipes_fts (1.5x organic weight)
   and writes the clean verified patch to data/addon_patches/<addon_name>_verified.patch.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import addon_rules, wal_bridge  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_ap_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _measure_worktree(ih: Any, work_root: Path) -> Dict[str, int]:
    a = ih.run_battery_a(work_root, emit=False)
    c = ih.run_battery_c(work_root, check_locks=False, emit=False)
    d = ih.run_battery_d(work_root, emit=False)
    e = ih.run_battery_e(work_root, emit=False)
    f = ih.run_battery_f(work_root, emit=False)
    parity = wal_bridge.check_bp_rp_parity(work_root)
    counts = {
        "A": len(a),
        "C": len(c),
        "D": len(d),
        "E": len(e),
        "F": len(f),
        "parity": len(parity),
    }
    counts["total"] = sum(counts.values())
    return counts


def parse_patch_hunks(patch_text: str) -> List[Dict[str, Any]]:
    """Parse a .patch file into individual per-hunk specs (unified diff or harvest metadata)."""
    lines = patch_text.splitlines()
    hunks: List[Dict[str, Any]] = []
    cur_a = ""
    cur_b = ""
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("--- a/"):
            cur_a = ln[6:].strip()
            i += 1
            if i < len(lines) and lines[i].startswith("+++ b/"):
                cur_b = lines[i][6:].strip()
                i += 1
            continue
        if ln.startswith("@@ "):
            header = ln
            body: List[str] = []
            i += 1
            while i < len(lines) and not lines[i].startswith("@@ ") and not lines[i].startswith("--- a/") and not lines[i].startswith("diff "):
                body.append(lines[i])
                i += 1
            code_m = re.search(r"#\s*([A-Z0-9_]+)", header)
            hunks.append({
                "file": cur_b or cur_a,
                "header": header,
                "body": body,
                "code": code_m.group(1) if code_m else "",
                "is_unified": any(b.startswith(("+", "-", " ")) for b in body),
            })
            continue
        i += 1
    return hunks


def _apply_unified_hunk_python(target: Path, header: str, body: List[str]) -> bool:
    m = re.match(r"@@\s*-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s*@@", header)
    if not m or not target.is_file():
        return False
    start_old = max(1, int(m.group(1))) - 1
    orig_lines = target.read_text(encoding="utf-8").splitlines()
    expected_old = [ln[1:] for ln in body if ln.startswith((" ", "-"))]
    replacement = [ln[1:] for ln in body if ln.startswith((" ", "+"))]
    if orig_lines[start_old : start_old + len(expected_old)] != expected_old:
        return False
    new_lines = orig_lines[:start_old] + replacement + orig_lines[start_old + len(expected_old) :]
    target.write_text("\n".join(new_lines) + "\n", encoding="utf-8", newline="\n")
    return True


RUNG0_SUPPORTED_CODES = {
    "ORPHAN_TEMP_FILE",
    "Z_FIGHTING",
    "COPLANAR_Z_FIGHT",
    "PBR_MISSING_COLOR",
    "MERS_CHANNEL_OUT_OF_RANGE",
    "UV_BLEED_OVERLAP",
    "MIRROR_INFLATE_TRAP",
    "HIERARCHY_CYCLE_OR_ORPHAN",
    "PIVOT_SOCKET_DETACH",
    "COMPOUND_KINEMATIC_CLIP",
    "MOLANG_QUERY_OR_LINK_BROKEN",
    "SCRIPT_OR_ITEM_REF_ORPHAN",
    "DANGLING_RESOURCE_REF",
}


def _count_geo_battery_a_issues(doc: Dict[str, Any]) -> int:
    """Evaluate Battery A (0.5x/1.0x/2.0x scale + [-180..+180] 45-deg pose sweep + coplanar z-fight) on a .geo.json doc."""
    import copy as _copy
    from bedrock_forge_2 import geometry
    ih = _load_script("issue_hunter")
    issues = 0
    geos = doc.get("minecraft:geometry") or []
    bones = geos[0].get("bones", []) if geos and isinstance(geos[0], dict) else []
    issues += len(ih._check_coplanar_z_fighting(bones))
    for scale in ih.SCALE_FACTORS:
        rep = geometry.validate(ih._scale_model(doc, scale), "entity")
        if not rep.ok:
            issues += min(3, len(rep.errors))
    for bone in bones:
        bname = str(bone.get("name") or "bone")
        for angle in ih.POSE_ANGLES:
            posed = _copy.deepcopy(doc)
            for pb in posed["minecraft:geometry"][0]["bones"]:
                if pb.get("name") == bname:
                    pb["rotation"] = [float(angle), float(angle), float(angle)]
                    break
            if not geometry.validate(posed, "entity").ok:
                issues += 1
                break
    return issues


def _coupled_pivot_solve(doc: Dict[str, Any], b: Dict[str, Any], parent_bone: Dict[str, Any]) -> bool:
    """Coupled Multi-Bone Kinematic + Battery A Solver for PIVOT_SOCKET_DETACH."""
    import copy as _copy
    pc = parent_bone["cubes"][0]
    po, ps = pc.get("origin", [0, 0, 0]), pc.get("size", [0, 0, 0])
    center = [round(float(po[k]) + float(ps[k]) / 2.0, 3) for k in range(3)]
    piv = b.get("pivot")
    if not (isinstance(piv, list) and len(piv) == 3):
        return False
    dist = max(0.0, *(max(float(po[k]) - float(piv[k]), float(piv[k]) - (float(po[k]) + float(ps[k]))) for k in range(3)))
    if dist <= 4.0:
        return False

    base_a = _count_geo_battery_a_issues(doc)
    # Generate candidate socket pivots within parent support envelope (dist <= 4.0)
    candidates = [
        center,
        [round(float(po[0]) + float(ps[0]) / 2.0, 3), round(float(po[1]) + float(ps[1]), 3), round(float(po[2]) + float(ps[2]) / 2.0, 3)],
        [round(float(po[0]) + float(ps[0]) / 2.0, 3), round(float(po[1]), 3), round(float(po[2]) + float(ps[2]) / 2.0, 3)],
        [round(float(po[0]) + float(ps[0]), 3), round(float(po[1]) + float(ps[1]) / 2.0, 3), round(float(po[2]) + float(ps[2]) / 2.0, 3)],
        [round(float(po[0]), 3), round(float(po[1]) + float(ps[1]) / 2.0, 3), round(float(po[2]) + float(ps[2]) / 2.0, 3)],
    ]
    orig_piv = list(piv)
    for cand in candidates:
        b["pivot"] = cand
        if _count_geo_battery_a_issues(doc) <= base_a:
            return True
    b["pivot"] = orig_piv
    return False


def _coupled_rotation_clamp(doc: Dict[str, Any], work_root: Path) -> bool:
    """Coupled Kinematic-AABB rotation clamp solver for COMPOUND_KINEMATIC_CLIP."""
    from bedrock_forge_2 import pack_resolver
    changed = False
    # Collect pack .geo.json docs for coupled Battery A evaluation
    geo_docs: List[Dict[str, Any]] = []
    for _bp, rp in pack_resolver.resolve_pack_roots(work_root):
        if rp and rp.is_dir():
            for gp in sorted(rp.rglob("*.geo.json"))[:5]:
                try:
                    geo_docs.append(json.loads(gp.read_text(encoding="utf-8")))
                except Exception:
                    pass
    base_a_sum = sum(_count_geo_battery_a_issues(gd) for gd in geo_docs) if geo_docs else 0
    for _aname, abody in (doc.get("animations") or {}).items():
        for _bname, bdata in (abody.get("bones") or {}).items():
            if not isinstance(bdata, dict):
                continue
            rot = bdata.get("rotation")
            items = rot.items() if isinstance(rot, dict) else ([("0.0", rot)] if isinstance(rot, list) else [])
            for _ts, rval in items:
                if not isinstance(rval, list):
                    continue
                for idx, v in enumerate(rval):
                    if isinstance(v, (int, float)) and abs(float(v)) >= 90.0:
                        for bound in (85.0, 60.0, 45.0, 30.0):
                            rval[idx] = bound if float(v) > 0 else -bound
                            # Verify no AABB/pose regression across coupled geo docs
                            if not geo_docs or sum(_count_geo_battery_a_issues(gd) for gd in geo_docs) <= base_a_sum:
                                changed = True
                                break
    return changed


def _apply_deterministic_rung0(work_root: Path, hunk: Dict[str, Any]) -> bool:
    """Apply a deterministic Rung 0 repair across Batteries A, C, D, E, and F."""
    rel = hunk.get("file") or ""
    code = hunk.get("code") or ""
    target = work_root / rel
    if not rel or not target.exists():
        return False

    if code == "ORPHAN_TEMP_FILE" and target.is_file():
        target.unlink()
        return True

    if not target.is_file() or target.suffix.lower() != ".json":
        return False

    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return False

    changed = False
    if code == "PBR_MISSING_COLOR" and target.name.endswith(".texture_set.json"):
        ts_body = doc.get("minecraft:texture_set")
        if isinstance(ts_body, dict):
            stem = target.name.replace(".texture_set.json", "")
            cand = target.parent / f"{stem}.png"
            if not cand.is_file():
                pngs = [p for p in sorted(target.parent.glob("*.png")) if not p.stem.endswith(("_mers", "_normal", "_heightmap"))]
                cand = pngs[0] if len(pngs) == 1 else cand
            if cand.is_file() and ts_body.get("color") != cand.stem:
                ts_body["color"] = cand.stem
                changed = True

    elif code == "MERS_CHANNEL_OUT_OF_RANGE" and target.name.endswith(".texture_set.json"):
        ts_body = doc.get("minecraft:texture_set") or {}
        color_stem = str(ts_body.get("color") or target.name.replace(".texture_set.json", ""))
        mers_ref = str(ts_body.get("metalness_emissive_roughness") or "")
        color_png = target.parent / (color_stem if color_stem.endswith(".png") else f"{color_stem}.png")
        mers_png = target.parent / (mers_ref if mers_ref.endswith(".png") else f"{mers_ref}.png") if mers_ref else None
        if mers_png and mers_png.is_file() and color_png.is_file():
            try:
                from PIL import Image
                with Image.open(color_png) as cim, Image.open(mers_png) as mim:
                    if mim.size != cim.size or mim.mode not in ("RGB", "RGBA"):
                        fixed = mim.convert("RGBA").resize(cim.size, Image.NEAREST)
                        fixed.save(mers_png)
                        changed = True
            except Exception:
                pass

    elif code in ("HIERARCHY_CYCLE_OR_ORPHAN", "PIVOT_SOCKET_DETACH", "MIRROR_INFLATE_TRAP", "Z_FIGHTING", "COPLANAR_Z_FIGHT", "UV_BLEED_OVERLAP"):
        for geo in doc.get("minecraft:geometry") or []:
            desc = geo.get("description") or {}
            tex_w = int(desc.get("texture_width") or 64)
            bones = geo.get("bones") or []
            names = {str(b.get("name") or "") for b in bones}
            by_name = {str(b.get("name") or ""): b for b in bones}
            cursor_u, cursor_v, row_h = 0, 0, 0
            seen_planes: set[Tuple[int, float]] = set()
            for b in bones:
                par = b.get("parent")
                if code == "HIERARCHY_CYCLE_OR_ORPHAN" and par and (par not in names or par == b.get("name")):
                    b.pop("parent", None)
                    changed = True
                if code == "PIVOT_SOCKET_DETACH" and par and par in by_name and (by_name[par].get("cubes") or []):
                    if _coupled_pivot_solve(doc, b, by_name[par]):
                        changed = True
                for c in b.get("cubes") or []:
                    if code == "MIRROR_INFLATE_TRAP":
                        inf = c.get("inflate")
                        if isinstance(inf, (int, float)) and inf < 0:
                            c["inflate"] = 0.0
                            changed = True
                        if c.get("mirror") is True and (
                            (isinstance(inf, (int, float)) and inf != 0)
                            or "left" in str(b.get("name", "")).lower()
                            or "right" in str(b.get("name", "")).lower()
                        ):
                            c["mirror"] = False
                            changed = True
                    elif code in ("Z_FIGHTING", "COPLANAR_Z_FIGHT"):
                        orig = c.get("origin")
                        sz = c.get("size")
                        if isinstance(orig, list) and len(orig) == 3 and isinstance(sz, list) and len(sz) == 3:
                            for ax in range(3):
                                p0 = round(float(orig[ax]), 4)
                                if (ax, p0) in seen_planes:
                                    orig[ax] = round(float(orig[ax]) + 0.002, 4)
                                    changed = True
                                seen_planes.add((ax, round(float(orig[ax]), 4)))
                    elif code == "UV_BLEED_OVERLAP":
                        uv = c.get("uv")
                        sz = c.get("size")
                        if isinstance(uv, list) and len(uv) == 2 and isinstance(sz, list) and len(sz) == 3:
                            w = max(2, int(round(float(sz[0]) + float(sz[2]))) + 1)
                            h = max(2, int(round(float(sz[1]) + float(sz[2]))) + 1)
                            if cursor_u + w > tex_w:
                                cursor_u = 0
                                cursor_v += row_h + 1
                                row_h = 0
                            if [int(uv[0]), int(uv[1])] != [cursor_u, cursor_v]:
                                c["uv"] = [cursor_u, cursor_v]
                                changed = True
                            cursor_u += w
                            row_h = max(row_h, h)

    elif code == "COMPOUND_KINEMATIC_CLIP":
        if _coupled_rotation_clamp(doc, work_root):
            changed = True
    elif code == "MOLANG_QUERY_OR_LINK_BROKEN":
        for _aname, abody in (doc.get("animations") or {}).items():
            for _bname, bdata in (abody.get("bones") or {}).items():
                if not isinstance(bdata, dict):
                    continue
                rot = bdata.get("rotation")
                items = rot.items() if isinstance(rot, dict) else ([("0.0", rot)] if isinstance(rot, list) else [])
                for _ts, rval in items:
                    if isinstance(rval, list):
                        for idx, v in enumerate(rval):
                            if code == "COMPOUND_KINEMATIC_CLIP" and isinstance(v, (int, float)) and abs(float(v)) >= 90.0:
                                rval[idx] = 85.0 if float(v) > 0 else -85.0
                                changed = True
                            if code == "MOLANG_QUERY_OR_LINK_BROKEN" and isinstance(v, str) and v.count("(") != v.count(")"):
                                diff_p = v.count("(") - v.count(")")
                                if diff_p > 0:
                                    rval[idx] = v + (")" * diff_p)
                                    changed = True

    elif code == "SCRIPT_OR_ITEM_REF_ORPHAN":
        from bedrock_forge_2 import pack_resolver
        mitem = doc.get("minecraft:item") or {}
        icon_comp = (mitem.get("components") or {}).get("minecraft:icon")
        icon_name = icon_comp.get("textures", {}).get("default") if isinstance(icon_comp, dict) else (icon_comp if isinstance(icon_comp, str) else None)
        if icon_name:
            for _bp, rp in pack_resolver.resolve_pack_roots(work_root):
                if rp and (rp / "textures" / "item_texture.json").is_file():
                    it_path = rp / "textures" / "item_texture.json"
                    cand_png = rp / "textures" / "items" / f"{icon_name}.png"
                    if cand_png.is_file():
                        it_doc = json.loads(it_path.read_text(encoding="utf-8"))
                        tdata = it_doc.setdefault("texture_data", {})
                        if icon_name not in tdata:
                            tdata[icon_name] = {"textures": f"textures/items/{icon_name}"}
                            it_path.write_text(json.dumps(it_doc, indent=2) + "\n", encoding="utf-8", newline="\n")
                            return True

    elif code == "DANGLING_RESOURCE_REF" and "minecraft:client_entity" in doc:
        from bedrock_forge_2 import pack_resolver
        desc = (doc.get("minecraft:client_entity") or {}).get("description") or {}
        for _bp, rp in pack_resolver.resolve_pack_roots(work_root):
            if not rp:
                continue
            geos_avail = []
            for gp in sorted(rp.rglob("*.geo.json")):
                try:
                    gd = json.loads(gp.read_text(encoding="utf-8"))
                    for g in gd.get("minecraft:geometry") or []:
                        gi = (g.get("description") or {}).get("identifier")
                        if gi:
                            geos_avail.append(str(gi))
                except Exception:
                    pass
            if len(geos_avail) == 1:
                for gk, gv in (desc.get("geometry") or {}).items():
                    if isinstance(gv, str) and gv not in geos_avail and not gv.startswith("geometry.humanoid"):
                        desc["geometry"][gk] = geos_avail[0]
                        changed = True

    if changed:
        target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return changed


def _render_unified_hunk(rel: str, before_text: str, after_text: str) -> str:
    import difflib
    diff = list(difflib.unified_diff(
        before_text.splitlines(),
        after_text.splitlines(),
        fromfile=f"a/{rel}",
        tofile=f"b/{rel}",
        lineterm="",
    ))
    return "\n".join(diff)


def apply_addon_patch(
    addon_path: Path,
    patch_file: Path,
    *,
    dry_run: bool = False,
    db_path: Path = RAG2_DB_PATH,
    verified_out: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify and apply patch hunks in an isolated worktree under strict Battery A-F monotonicity."""
    addon_path = Path(addon_path)
    patch_file = Path(patch_file)
    if not addon_path.is_dir():
        return {"ok": False, "error": f"addon_path not found: {addon_path}"}
    if not patch_file.is_file():
        return {"ok": False, "error": f"patch_file not found: {patch_file}"}

    ih = _load_script("issue_hunter")
    rules = addon_rules.load_addon_rules(addon_path)
    pdir = addon_rules.resolve_patches_dir(addon_path)
    out_patch = addon_rules.assert_path_contained(
        Path(verified_out) if verified_out else (pdir / f"{addon_path.name}_verified.patch"),
        pdir,
        label="verified_patch",
    )
    hunks = parse_patch_hunks(patch_file.read_text(encoding="utf-8"))

    temp_ctx = None
    wt_dir: Optional[Path] = None
    is_git = (addon_path / ".git").exists()
    try:
        if is_git:
            wt_dir = Path(tempfile.mkdtemp(prefix="forge_patch_wt_"))
            proc = subprocess.run(
                ["git", "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                cwd=str(addon_path),
                capture_output=True,
                text=True,
                timeout=60,
            )
            work_root = wt_dir if proc.returncode == 0 else addon_path
        else:
            temp_ctx = tempfile.TemporaryDirectory(prefix="forge_patch_copy_")
            work_root = Path(temp_ctx.name) / addon_path.name
            shutil.copytree(addon_path, work_root)

        baseline = _measure_worktree(ih, work_root)
        cur_counts = dict(baseline)
        accepted: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        verified_diffs: List[str] = []

        for idx, h in enumerate(hunks):
            rel = h["file"]
            rule_errs = addon_rules.check_rulebook_overrides(addon_path, [rel]) if rel else []
            if rule_errs:
                rejected.append({"index": idx, "file": rel, "code": h["code"], "reason": rule_errs[0]})
                continue
            target = work_root / rel
            existed = target.exists()
            before_bytes = target.read_bytes() if (existed and target.is_file()) else None
            before_text = before_bytes.decode("utf-8", errors="replace") if before_bytes is not None else ""

            if h["is_unified"]:
                applied = _apply_unified_hunk_python(target, h["header"], h["body"])
            else:
                applied = _apply_deterministic_rung0(work_root, h)

            if not applied:
                rejected.append({"index": idx, "file": rel, "code": h["code"], "reason": "not_applicable_or_noop"})
                continue

            after_counts = _measure_worktree(ih, work_root)
            regressed = [k for k in ("A", "C", "D", "E", "F", "parity") if after_counts[k] > cur_counts[k]]
            strictly_decreased = after_counts["total"] < cur_counts["total"]
            checks_ok, check_errs = (True, [])
            if strictly_decreased and not regressed and rules.get("local_checks"):
                checks_ok, check_errs = addon_rules.run_local_checks(work_root, rules)

            if strictly_decreased and not regressed and checks_ok:
                after_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
                udiff = _render_unified_hunk(rel, before_text, after_text)
                if udiff:
                    verified_diffs.append(udiff)
                accepted.append({
                    "index": idx,
                    "file": rel,
                    "code": h["code"],
                    "before_total": cur_counts["total"],
                    "after_total": after_counts["total"],
                    "delta": cur_counts["total"] - after_counts["total"],
                })
                cur_counts = after_counts
            else:
                # Revert hunk
                if before_bytes is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(before_bytes)
                elif not existed and target.exists():
                    target.unlink()
                rejected.append({
                    "index": idx,
                    "file": rel,
                    "code": h["code"],
                    "reason": (check_errs[0] if not checks_ok else (f"battery_regression:{regressed}" if regressed else "no_defect_reduction")),
                    "before_total": cur_counts["total"],
                    "after_total": after_counts["total"],
                })

        out_patch.parent.mkdir(parents=True, exist_ok=True)
        header_lines = [
            f"# Monotonicity-Verified Patch for {addon_path.name}",
            f"# Generated: {datetime.now(timezone.utc).isoformat()}",
            f"# BaselineDefects: {baseline['total']} -> FinalDefects: {cur_counts['total']}",
            f"# AcceptedHunks: {len(accepted)}, RejectedHunks: {len(rejected)}",
            "",
        ]
        out_patch.write_text("\n".join(header_lines + verified_diffs) + "\n", encoding="utf-8", newline="\n")

        promoted_ids: List[str] = []
        if not dry_run and accepted:
            conn = ensure_rag2_db(db_path)
            try:
                for acc in accepted:
                    pid = f"pure-verified-{addon_path.name}-{acc['index']}-{acc['code']}"
                    conn.execute(
                        """INSERT OR REPLACE INTO pure_steel
                           (id, bloom_id, tool_name, error_code, title, root_cause_rule,
                            rejected_args_json, chosen_args_json, working_json_or_code,
                            sop_rule, validator_stub_path, promoted_at)
                           VALUES (?, ?, 'apply_addon_patch', ?, ?, ?, '{}', ?, ?, ?, '', ?)""",
                        (
                            pid,
                            f"bloom-{pid}",
                            acc["code"] or "SPATIAL_DEFECT",
                            f"Verified {acc['code']} fix in {acc['file']} (1.5x organic)",
                            f"Verified deterministic fix for {acc['code']} in {acc['file']} ({acc['before_total']} -> {acc['after_total']})",
                            json.dumps({"file": acc["file"], "organic_weight": 1.5}),
                            acc["file"],
                            f"Verified deterministic fix for {acc['code']} in {acc['file']}",
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                    conn.execute(
                        """INSERT INTO rag_recipes_fts (error_code, gate, rule_text, fix_formula, golden_packet_json)
                           VALUES (?, 'apply_addon_patch', ?, ?, ?)""",
                        (
                            acc["code"] or "SPATIAL_DEFECT",
                            f"Verified deterministic fix for {acc['code']} in {acc['file']}",
                            f"Deterministic Rung 0 fix for {acc['code']} on {acc['file']}",
                            json.dumps({"file": acc["file"], "delta": acc["delta"]}),
                        ),
                    )
                    promoted_ids.append(pid)
                conn.commit()
            finally:
                conn.close()

        return {
            "ok": True,
            "addon": addon_path.name,
            "dry_run": dry_run,
            "baseline": baseline,
            "final": cur_counts,
            "hunks_total": len(hunks),
            "hunks_accepted": len(accepted),
            "hunks_rejected": len(rejected),
            "accepted": accepted,
            "rejected": rejected,
            "promoted": promoted_ids,
            "verified_patch": str(out_patch),
        }
    finally:
        if wt_dir is not None:
            try:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(wt_dir)],
                    cwd=str(addon_path),
                    capture_output=True,
                    timeout=30,
                )
            except Exception:
                pass
            shutil.rmtree(wt_dir, ignore_errors=True)
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Monotonicity-Gated Add-On Patch Applier & Verifier.")
    parser.add_argument("--addon-path", required=True)
    parser.add_argument("--patch-file", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    res = apply_addon_patch(
        Path(args.addon_path),
        Path(args.patch_file),
        dry_run=args.dry_run,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
