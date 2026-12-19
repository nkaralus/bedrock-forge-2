#!/usr/bin/env python3
"""Standalone deterministic BP/RP Contract & Animation/Entity Auditor (alpha).

Pure Python (standard library only; reuses Molang helpers from sibling
`rig_audit_alpha.py`). Audits cross-pack Bedrock contracts before packaging or
validation and emits deterministic JSON (`bp_contract_audit_alpha/v1`).

Checks:
  a) `manifest.json` integrity: format_version == 2, UUID v4 syntax, unique UUIDs
     across BP/RP, valid 3-int semver tuples, matching BP->RP dependency UUID +
     version, and stable `@minecraft/server` / `@minecraft/server-ui` versions
     (no `-beta` / pre-release tags).
  b) Entity & animation/controller cross-links: client entity `geometry`,
     `textures`, `render_controllers`, `animations`, `scripts.animate`, and
     `scripts.pre_animation`; empty controller states, dead transitions, and
     invalid `initial_state`.
  c) `render_controllers` syntax & deprecated Molang checks (reusing
     `rig_audit_alpha._audit_render_controllers_doc`).
  d) Lang & identifier hygiene: malformed namespaced identifiers, duplicate
     `texts/*.lang` keys, and missing `RP/texts/en_US.lang` display names for
     declared custom blocks, items, entities, and spawnable spawn eggs.

Exit codes:
  0 = CLEAN
  1 = WARN
  2 = FAIL
  3 = input / IO error
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import rig_audit_alpha as ra  # noqa: E402

SCHEMA_VERSION = "bp_contract_audit_alpha/v1"

_RE_UUID_V4 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_RE_IDENT = re.compile(r"^[a-z0-9_]+:[a-z0-9_]+$")
_RE_STABLE_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _finding(
    code: str,
    severity: str,
    source: str,
    location: str,
    message: str,
    *,
    details: Optional[Dict[str, Any]] = None,
    suggested_fix: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "code": code,
        "severity": severity,
        "source": source,
        "location": location,
        "message": message,
    }
    if details is not None:
        item["details"] = details
    if suggested_fix is not None:
        item["suggested_fix"] = suggested_fix
    return item


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_semver_list(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(_is_int(x) and x >= 0 for x in v)


def _is_uuid_v4(v: Any) -> bool:
    return isinstance(v, str) and bool(_RE_UUID_V4.match(v.strip()))


def _load_json(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top-level JSON must be an object")
    return raw


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _detect_packs(root: Path) -> Tuple[Optional[Path], Optional[Path]]:
    bp = root / "BP" if (root / "BP").is_dir() else None
    rp = root / "RP" if (root / "RP").is_dir() else None
    if bp is None and rp is None:
        # Allow pointing directly at a single pack directory containing manifest.json.
        mf = root / "manifest.json"
        if mf.is_file():
            try:
                data = _load_json(mf)
                mtypes = {
                    str(m.get("type", "")).lower()
                    for m in (data.get("modules") or [])
                    if isinstance(m, dict)
                }
                if "resources" in mtypes:
                    rp = root
                else:
                    bp = root
            except (OSError, ValueError, json.JSONDecodeError):
                bp = root
    return bp, rp


# ---------------------------------------------------------------------------
# (a) manifest.json integrity
# ---------------------------------------------------------------------------

def _audit_manifests(
    root: Path,
    bp: Optional[Path],
    rp: Optional[Path],
    findings: List[Dict[str, Any]],
) -> int:
    packs: List[Tuple[str, Path, Dict[str, Any]]] = []
    scanned = 0
    seen_uuids: Dict[str, str] = {}

    for label, pdir in (("BP", bp), ("RP", rp)):
        if pdir is None:
            continue
        mf_path = pdir / "manifest.json"
        rel = _rel(root, mf_path)
        if not mf_path.is_file():
            findings.append(
                _finding("MISSING_MANIFEST", "FAIL", "manifest", rel, f"Missing {label}/manifest.json.")
            )
            continue
        scanned += 1
        try:
            data = _load_json(mf_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            findings.append(
                _finding("INVALID_MANIFEST", "FAIL", "manifest", rel, f"Invalid JSON: {exc}")
            )
            continue

        packs.append((label, mf_path, data))
        fmt = data.get("format_version")
        if not _is_int(fmt) or fmt != 2:
            findings.append(
                _finding(
                    "INVALID_MANIFEST_FORMAT_VERSION",
                    "FAIL",
                    "manifest",
                    f"{rel}.format_version",
                    f"Expected manifest format_version 2, got {fmt!r}.",
                    details={"format_version": fmt},
                )
            )

        header = data.get("header")
        if not isinstance(header, dict):
            findings.append(
                _finding("INVALID_MANIFEST", "FAIL", "manifest", f"{rel}.header", "Missing 'header' object.")
            )
            continue

        h_uuid = header.get("uuid")
        if not _is_uuid_v4(h_uuid):
            findings.append(
                _finding(
                    "INVALID_MANIFEST_UUID",
                    "FAIL",
                    "manifest",
                    f"{rel}.header.uuid",
                    f"Invalid UUID v4 in header.uuid: {h_uuid!r}.",
                    details={"uuid": h_uuid},
                )
            )
        else:
            key = h_uuid.lower()
            if key in seen_uuids:
                findings.append(
                    _finding(
                        "DUPLICATE_MANIFEST_UUID",
                        "FAIL",
                        "manifest",
                        f"{rel}.header.uuid",
                        f"Duplicate UUID '{h_uuid}' also used at '{seen_uuids[key]}'.",
                        details={"uuid": h_uuid, "first_seen": seen_uuids[key]},
                    )
                )
            else:
                seen_uuids[key] = f"{rel}.header.uuid"

        h_ver = header.get("version")
        if not _is_semver_list(h_ver):
            findings.append(
                _finding(
                    "INVALID_SEMVER",
                    "FAIL",
                    "manifest",
                    f"{rel}.header.version",
                    f"header.version must be a 3-integer array [major, minor, patch], got {h_ver!r}.",
                    details={"version": h_ver},
                )
            )

        eng_ver = header.get("min_engine_version")
        if eng_ver is not None and not _is_semver_list(eng_ver):
            findings.append(
                _finding(
                    "INVALID_SEMVER",
                    "FAIL",
                    "manifest",
                    f"{rel}.header.min_engine_version",
                    f"min_engine_version must be a 3-integer array, got {eng_ver!r}.",
                    details={"min_engine_version": eng_ver},
                )
            )

        modules = data.get("modules")
        if not isinstance(modules, list) or not modules:
            findings.append(
                _finding("INVALID_MANIFEST", "FAIL", "manifest", f"{rel}.modules", "Missing non-empty 'modules' list.")
            )
        else:
            for idx, mod in enumerate(modules):
                mloc = f"{rel}.modules[{idx}]"
                if not isinstance(mod, dict):
                    findings.append(_finding("INVALID_MANIFEST", "FAIL", "manifest", mloc, "Module must be an object."))
                    continue
                m_uuid = mod.get("uuid")
                if not _is_uuid_v4(m_uuid):
                    findings.append(
                        _finding(
                            "INVALID_MANIFEST_UUID",
                            "FAIL",
                            "manifest",
                            f"{mloc}.uuid",
                            f"Invalid UUID v4 in module uuid: {m_uuid!r}.",
                            details={"uuid": m_uuid},
                        )
                    )
                else:
                    key = m_uuid.lower()
                    if key in seen_uuids:
                        findings.append(
                            _finding(
                                "DUPLICATE_MANIFEST_UUID",
                                "FAIL",
                                "manifest",
                                f"{mloc}.uuid",
                                f"Duplicate UUID '{m_uuid}' also used at '{seen_uuids[key]}'.",
                                details={"uuid": m_uuid, "first_seen": seen_uuids[key]},
                            )
                        )
                    else:
                        seen_uuids[key] = f"{mloc}.uuid"

                m_ver = mod.get("version")
                if not _is_semver_list(m_ver):
                    findings.append(
                        _finding(
                            "INVALID_SEMVER",
                            "FAIL",
                            "manifest",
                            f"{mloc}.version",
                            f"Module version must be a 3-integer array, got {m_ver!r}.",
                            details={"version": m_ver},
                        )
                    )
                elif _is_semver_list(h_ver) and str(mod.get("type", "")).lower() in ("data", "resources") and m_ver != h_ver:
                    findings.append(
                        _finding(
                            "MODULE_VERSION_MISMATCH",
                            "WARN",
                            "manifest",
                            f"{mloc}.version",
                            f"Module version {m_ver} does not match header.version {h_ver}.",
                            details={"module_version": m_ver, "header_version": h_ver},
                        )
                    )

    if not packs:
        if bp is None and rp is None:
            findings.append(
                _finding("MISSING_MANIFEST", "FAIL", "manifest", _rel(root, root), "No BP/manifest.json or RP/manifest.json found.")
            )
        return scanned

    # Cross-pack dependency + script module validation.
    rp_header = next((d.get("header") for lbl, _, d in packs if lbl == "RP" and isinstance(d.get("header"), dict)), None)
    bp_entry = next(((p, d) for lbl, p, d in packs if lbl == "BP"), None)

    for label, mf_path, data in packs:
        rel = _rel(root, mf_path)
        deps = data.get("dependencies") or []
        if not isinstance(deps, list):
            findings.append(_finding("INVALID_MANIFEST", "FAIL", "manifest", f"{rel}.dependencies", "'dependencies' must be a list."))
            continue
        for idx, dep in enumerate(deps):
            dloc = f"{rel}.dependencies[{idx}]"
            if not isinstance(dep, dict):
                findings.append(_finding("INVALID_MANIFEST", "FAIL", "manifest", dloc, "Dependency must be an object."))
                continue
            mod_name = dep.get("module_name")
            dep_uuid = dep.get("uuid")
            dep_ver = dep.get("version")

            if isinstance(mod_name, str) and mod_name.startswith("@minecraft/"):
                if isinstance(dep_ver, str):
                    if not _RE_STABLE_SEMVER.match(dep_ver.strip()):
                        findings.append(
                            _finding(
                                "UNSTABLE_SCRIPT_MODULE",
                                "FAIL",
                                "manifest",
                                dloc,
                                f"Script module '{mod_name}' version {dep_ver!r} is not a stable x.y.z release (no -beta).",
                                details={"module_name": mod_name, "version": dep_ver},
                            )
                        )
                elif not _is_semver_list(dep_ver):
                    findings.append(
                        _finding(
                            "INVALID_SEMVER",
                            "FAIL",
                            "manifest",
                            dloc,
                            f"Script module '{mod_name}' has invalid version {dep_ver!r}.",
                            details={"module_name": mod_name, "version": dep_ver},
                        )
                    )
            elif dep_uuid is not None:
                if not _is_uuid_v4(dep_uuid):
                    findings.append(
                        _finding(
                            "INVALID_MANIFEST_UUID",
                            "FAIL",
                            "manifest",
                            f"{dloc}.uuid",
                            f"Invalid dependency UUID v4: {dep_uuid!r}.",
                            details={"uuid": dep_uuid},
                        )
                    )
                    continue
                if not _is_semver_list(dep_ver):
                    findings.append(
                        _finding(
                            "INVALID_SEMVER",
                            "FAIL",
                            "manifest",
                            f"{dloc}.version",
                            f"Dependency version must be a 3-integer array, got {dep_ver!r}.",
                            details={"version": dep_ver},
                        )
                    )
                    continue
                if label == "BP" and rp_header is not None:
                    rp_uuid = rp_header.get("uuid")
                    rp_ver = rp_header.get("version")
                    if isinstance(rp_uuid, str) and dep_uuid.lower() != rp_uuid.lower():
                        findings.append(
                            _finding(
                                "BROKEN_PACK_DEPENDENCY",
                                "FAIL",
                                "manifest",
                                dloc,
                                f"BP dependency UUID '{dep_uuid}' does not match RP header.uuid '{rp_uuid}'.",
                                details={"bp_dep_uuid": dep_uuid, "rp_uuid": rp_uuid},
                            )
                        )
                    elif _is_semver_list(rp_ver) and dep_ver != rp_ver:
                        findings.append(
                            _finding(
                                "BROKEN_PACK_DEPENDENCY",
                                "FAIL",
                                "manifest",
                                dloc,
                                f"BP dependency version {dep_ver} does not match RP header.version {rp_ver}.",
                                details={"bp_dep_version": dep_ver, "rp_version": rp_ver},
                            )
                        )

    if bp_entry is not None and rp_header is not None and isinstance(rp_header.get("uuid"), str):
        bp_path, bp_data = bp_entry
        rp_uuid_low = rp_header["uuid"].lower()
        has_rp_dep = any(
            isinstance(d, dict) and isinstance(d.get("uuid"), str) and d["uuid"].lower() == rp_uuid_low
            for d in (bp_data.get("dependencies") or [])
        )
        if not has_rp_dep:
            findings.append(
                _finding(
                    "MISSING_RP_DEPENDENCY",
                    "WARN",
                    "manifest",
                    f"{_rel(root, bp_path)}.dependencies",
                    f"BP manifest does not declare a dependency on RP header.uuid '{rp_header['uuid']}'.",
                    details={"rp_uuid": rp_header["uuid"]},
                )
            )

    return scanned


# ---------------------------------------------------------------------------
# (b) & (c) Definitions, entities, animations, controllers, render controllers
# ---------------------------------------------------------------------------

def _collect_rp_definitions(
    root: Path,
    rp: Optional[Path],
    bp: Optional[Path],
    findings: List[Dict[str, Any]],
) -> Dict[str, Any]:
    defs: Dict[str, Any] = {
        "geometries": set(),
        "render_controllers": set(),
        "animations": set(),
        "animation_controllers": set(),
        "controller_states": {},  # ctrl_id -> {state_name: state_dict}
        "rc_scanned": 0,
        "anims_scanned": 0,
        "ctrls_scanned": 0,
    }

    if rp is not None:
        models_dir = rp / "models"
        if models_dir.is_dir():
            for p in sorted(models_dir.rglob("*.geo.json")):
                try:
                    data = _load_json(p)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    findings.append(_finding("INVALID_JSON", "FAIL", "geometry", _rel(root, p), str(exc)))
                    continue
                for geo in data.get("minecraft:geometry") or []:
                    if isinstance(geo, dict):
                        ident = (geo.get("description") or {}).get("identifier")
                        if isinstance(ident, str) and ident:
                            defs["geometries"].add(ident)

        rc_dir = rp / "render_controllers"
        if rc_dir.is_dir():
            for p in sorted(rc_dir.rglob("*.json")):
                defs["rc_scanned"] += 1
                rel = _rel(root, p)
                try:
                    data = _load_json(p)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    findings.append(_finding("INVALID_JSON", "FAIL", "render_controller", rel, str(exc)))
                    continue
                rcs = data.get("render_controllers")
                if isinstance(rcs, dict):
                    defs["render_controllers"].update(str(k) for k in rcs)
                # Reuse rig_audit_alpha render_controller Molang auditing cleanly.
                ra._audit_render_controllers_doc(data, rel, findings)

    for pdir in (rp, bp):
        if pdir is None:
            continue
        anim_dir = pdir / "animations"
        if anim_dir.is_dir():
            for p in sorted(anim_dir.rglob("*.json")):
                rel = _rel(root, p)
                try:
                    data = _load_json(p)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    findings.append(_finding("INVALID_JSON", "FAIL", "animation", rel, str(exc)))
                    continue
                anims = data.get("animations")
                if isinstance(anims, dict):
                    defs["anims_scanned"] += len(anims)
                    defs["animations"].update(str(k) for k in anims)
                ra._audit_animation_doc(data, rel, findings)

        ctrl_dir = pdir / "animation_controllers"
        if ctrl_dir.is_dir():
            for p in sorted(ctrl_dir.rglob("*.json")):
                rel = _rel(root, p)
                try:
                    data = _load_json(p)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    findings.append(_finding("INVALID_JSON", "FAIL", "animation_controller", rel, str(exc)))
                    continue
                ctrls = data.get("animation_controllers")
                if not isinstance(ctrls, dict):
                    findings.append(
                        _finding(
                            "INVALID_ANIMATION_CONTROLLER",
                            "FAIL",
                            "animation_controller",
                            rel,
                            "Missing 'animation_controllers' object.",
                        )
                    )
                    continue
                for cid in sorted(ctrls):
                    defs["ctrls_scanned"] += 1
                    defs["animation_controllers"].add(cid)
                    cbody = ctrls[cid]
                    if not isinstance(cbody, dict):
                        findings.append(
                            _finding(
                                "INVALID_ANIMATION_CONTROLLER",
                                "FAIL",
                                "animation_controller",
                                f"{rel}:{cid}",
                                f"Controller '{cid}' must be an object.",
                            )
                        )
                        continue
                    states = cbody.get("states")
                    if not isinstance(states, dict) or not states:
                        findings.append(
                            _finding(
                                "EMPTY_ANIMATION_CONTROLLER",
                                "FAIL",
                                "animation_controller",
                                f"{rel}:{cid}",
                                f"Animation controller '{cid}' has no states.",
                            )
                        )
                        continue
                    defs["controller_states"][cid] = states
                    init_state = cbody.get("initial_state")
                    if isinstance(init_state, str) and init_state not in states:
                        findings.append(
                            _finding(
                                "DEAD_CONTROLLER_TRANSITION",
                                "FAIL",
                                "animation_controller",
                                f"{rel}:{cid}.initial_state",
                                f"initial_state '{init_state}' is not defined in controller '{cid}'.",
                                details={"controller": cid, "initial_state": init_state},
                            )
                        )
                    for sname in sorted(states):
                        sbody = states[sname]
                        sloc = f"{rel}:{cid}.states.{sname}"
                        if not isinstance(sbody, dict) or not sbody:
                            findings.append(
                                _finding(
                                    "EMPTY_CONTROLLER_STATE",
                                    "WARN",
                                    "animation_controller",
                                    sloc,
                                    f"State '{sname}' in controller '{cid}' is empty.",
                                    details={"controller": cid, "state": sname},
                                )
                            )
                            continue
                        for tidx, tr in enumerate(sbody.get("transitions") or []):
                            if not isinstance(tr, dict):
                                continue
                            for target, expr in sorted(tr.items()):
                                if target not in states:
                                    findings.append(
                                        _finding(
                                            "DEAD_CONTROLLER_TRANSITION",
                                            "FAIL",
                                            "animation_controller",
                                            f"{sloc}.transitions[{tidx}].{target}",
                                            f"Transition target '{target}' does not exist in controller '{cid}'.",
                                            details={"controller": cid, "state": sname, "target": target},
                                        )
                                    )
                                if isinstance(expr, str):
                                    ra._audit_molang_expr(
                                        "animation_controller",
                                        f"{sloc}.transitions[{tidx}].{target}",
                                        expr,
                                        findings,
                                    )

    return defs


def _tex_exists_in_rp(rp: Path, ref: str) -> bool:
    clean = ref.replace("\\", "/").strip()
    if not clean:
        return False
    base = rp / clean
    if base.suffix.lower() in (".png", ".tga"):
        return base.is_file()
    return (
        base.with_suffix(".png").is_file()
        or base.with_suffix(".tga").is_file()
        or Path(f"{base}.texture_set.json").is_file()
    )


def _audit_client_entities(
    root: Path,
    rp: Optional[Path],
    defs: Dict[str, Any],
    findings: List[Dict[str, Any]],
) -> int:
    if rp is None or not (rp / "entity").is_dir():
        return 0
    count = 0
    for p in sorted((rp / "entity").rglob("*.json")):
        count += 1
        rel = _rel(root, p)
        try:
            data = _load_json(p)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            findings.append(_finding("INVALID_JSON", "FAIL", "entity", rel, str(exc)))
            continue
        desc = (data.get("minecraft:client_entity") or {}).get("description")
        if not isinstance(desc, dict):
            findings.append(_finding("INVALID_ENTITY_SCHEMA", "FAIL", "entity", rel, "Missing minecraft:client_entity.description."))
            continue
        ident = desc.get("identifier")
        if not isinstance(ident, str) or not _RE_IDENT.match(ident):
            findings.append(
                _finding(
                    "INVALID_IDENTIFIER",
                    "FAIL",
                    "entity",
                    f"{rel}.identifier",
                    f"Malformed namespaced entity identifier: {ident!r}.",
                    details={"identifier": ident},
                )
            )

        # Geometry refs
        for gkey, gid in sorted((desc.get("geometry") or {}).items()):
            if isinstance(gid, str) and gid not in defs["geometries"]:
                findings.append(
                    _finding(
                        "DANGLING_GEOMETRY_REF",
                        "FAIL",
                        "entity",
                        f"{rel}.geometry.{gkey}",
                        f"Geometry '{gid}' (key '{gkey}') not found in RP/models/**/*.geo.json.",
                        details={"key": gkey, "geometry": gid},
                    )
                )

        # Texture refs
        for tkey, tpath in sorted((desc.get("textures") or {}).items()):
            if isinstance(tpath, str) and not _tex_exists_in_rp(rp, tpath):
                findings.append(
                    _finding(
                        "MISSING_ENTITY_TEXTURE",
                        "FAIL",
                        "entity",
                        f"{rel}.textures.{tkey}",
                        f"Entity texture '{tpath}' (key '{tkey}') missing on disk.",
                        details={"key": tkey, "texture": tpath},
                    )
                )

        # Render controller refs
        for ridx, entry in enumerate(desc.get("render_controllers") or []):
            if isinstance(entry, str):
                rc_id, rc_expr = entry, None
            elif isinstance(entry, dict) and entry:
                rc_id, rc_expr = next(iter(entry.items()))
            else:
                continue
            if rc_id not in defs["render_controllers"]:
                findings.append(
                    _finding(
                        "DANGLING_RENDER_CONTROLLER_REF",
                        "FAIL",
                        "entity",
                        f"{rel}.render_controllers[{ridx}]",
                        f"Render controller '{rc_id}' not found in RP/render_controllers/.",
                        details={"render_controller": rc_id},
                    )
                )
            if isinstance(rc_expr, str):
                ra._audit_molang_expr("entity", f"{rel}.render_controllers[{ridx}].{rc_id}", rc_expr, findings)

        # Animation & controller bindings
        anim_map = desc.get("animations") or {}
        if not isinstance(anim_map, dict):
            anim_map = {}
        for akey, aid in sorted(anim_map.items()):
            if not isinstance(aid, str):
                continue
            if aid.startswith("controller.animation."):
                if aid not in defs["animation_controllers"]:
                    findings.append(
                        _finding(
                            "DANGLING_ANIMATION_CONTROLLER_REF",
                            "FAIL",
                            "entity",
                            f"{rel}.animations.{akey}",
                            f"Animation controller '{aid}' (key '{akey}') not found.",
                            details={"key": akey, "controller": aid},
                        )
                    )
            else:
                if aid not in defs["animations"]:
                    findings.append(
                        _finding(
                            "DANGLING_ANIMATION_REF",
                            "FAIL",
                            "entity",
                            f"{rel}.animations.{akey}",
                            f"Animation '{aid}' (key '{akey}') not found.",
                            details={"key": akey, "animation": aid},
                        )
                    )

        # scripts.animate & scripts.pre_animation
        scripts = desc.get("scripts") or {}
        if isinstance(scripts, dict):
            for sidx, entry in enumerate(scripts.get("animate") or []):
                if isinstance(entry, str):
                    skey, sexpr = entry, None
                elif isinstance(entry, dict) and entry:
                    skey, sexpr = next(iter(entry.items()))
                else:
                    continue
                if skey not in anim_map:
                    findings.append(
                        _finding(
                            "DANGLING_SCRIPT_ANIMATE_KEY",
                            "FAIL",
                            "entity",
                            f"{rel}.scripts.animate[{sidx}]",
                            f"scripts.animate key '{skey}' is not declared in description.animations.",
                            details={"key": skey},
                        )
                    )
                if isinstance(sexpr, str):
                    ra._audit_molang_expr("entity", f"{rel}.scripts.animate[{sidx}].{skey}", sexpr, findings)

            for field in ("pre_animation", "initialize"):
                for eidx, expr in enumerate(scripts.get(field) or []):
                    if isinstance(expr, str):
                        ra._audit_molang_expr("entity", f"{rel}.scripts.{field}[{eidx}]", expr, findings)

    return count


# ---------------------------------------------------------------------------
# (d) BP declarations, identifier syntax, and RP/texts/*.lang hygiene
# ---------------------------------------------------------------------------

def _parse_lang_file(path: Path, rel: str, findings: List[Dict[str, Any]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.split("\t#", 1)[0].strip()
        if key in out:
            findings.append(
                _finding(
                    "DUPLICATE_LANG_KEY",
                    "WARN",
                    "lang",
                    f"{rel}:{lineno}",
                    f"Duplicate lang key '{key}' in '{rel}'.",
                    details={"key": key, "line": lineno},
                )
            )
        out[key] = val
    return out


def _audit_bp_declarations_and_lang(
    root: Path,
    bp: Optional[Path],
    rp: Optional[Path],
    findings: List[Dict[str, Any]],
) -> Dict[str, int]:
    counts = {"blocks": 0, "items": 0, "entities": 0, "lang_keys": 0}
    expected_lang: List[Tuple[str, str, List[str]]] = []  # (kind, id, candidate_keys)

    if bp is not None:
        for subdir, root_key, kind in (
            ("blocks", "minecraft:block", "block"),
            ("items", "minecraft:item", "item"),
            ("entities", "minecraft:entity", "entity"),
        ):
            d = bp / subdir
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*.json")):
                rel = _rel(root, p)
                try:
                    data = _load_json(p)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    findings.append(_finding("INVALID_JSON", "FAIL", kind, rel, str(exc)))
                    continue
                desc = (data.get(root_key) or {}).get("description")
                if not isinstance(desc, dict):
                    continue
                ident = desc.get("identifier")
                if kind == "block":
                    counts["blocks"] += 1
                elif kind == "item":
                    counts["items"] += 1
                else:
                    counts["entities"] += 1

                if not isinstance(ident, str) or not _RE_IDENT.match(ident):
                    findings.append(
                        _finding(
                            "INVALID_IDENTIFIER",
                            "FAIL",
                            kind,
                            f"{rel}.identifier",
                            f"Malformed namespaced {kind} identifier: {ident!r}.",
                            details={"identifier": ident},
                        )
                    )
                    continue
                if ident.startswith("minecraft:"):
                    continue
                if kind == "block":
                    expected_lang.append((kind, ident, [f"tile.{ident}.name"]))
                elif kind == "item":
                    expected_lang.append((kind, ident, [f"item.{ident}.name", f"item.{ident}"]))
                else:
                    expected_lang.append((kind, ident, [f"entity.{ident}.name"]))
                    if desc.get("is_spawnable") is True:
                        expected_lang.append(("spawn_egg", ident, [f"item.spawn_egg.entity.{ident}.name"]))

    # Audit all .lang files for duplicates.
    en_us: Optional[Dict[str, str]] = None
    if rp is not None and (rp / "texts").is_dir():
        for lp in sorted((rp / "texts").glob("*.lang")):
            parsed = _parse_lang_file(lp, _rel(root, lp), findings)
            counts["lang_keys"] += len(parsed)
            if lp.name.lower() == "en_us.lang":
                en_us = parsed

    if expected_lang:
        if rp is not None and en_us is None:
            findings.append(
                _finding(
                    "MISSING_LANG_FILE",
                    "WARN",
                    "lang",
                    _rel(root, rp / "texts" / "en_US.lang"),
                    f"Missing RP/texts/en_US.lang for {len(expected_lang)} custom declared name(s).",
                    details={"missing_count": len(expected_lang)},
                )
            )
        elif en_us is not None:
            for kind, ident, candidates in expected_lang:
                if not any(en_us.get(k) for k in candidates):
                    findings.append(
                        _finding(
                            "MISSING_LANG_KEY",
                            "WARN",
                            "lang",
                            f"RP/texts/en_US.lang:{candidates[0]}",
                            f"Missing display name in en_US.lang for {kind} '{ident}' (expected '{candidates[0]}').",
                            details={"kind": kind, "identifier": ident, "expected_keys": candidates},
                        )
                    )

    return counts


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def audit_bp_contracts(root: Path) -> Dict[str, Any]:
    """Audit BP/RP manifests, entity/animation cross-links, render controllers, and lang."""
    if not root.exists():
        raise FileNotFoundError(f"Pack root not found: {root}")

    bp, rp = _detect_packs(root)
    findings: List[Dict[str, Any]] = []

    manifests_scanned = _audit_manifests(root, bp, rp, findings)
    defs = _collect_rp_definitions(root, rp, bp, findings)
    entities_scanned = _audit_client_entities(root, rp, defs, findings)
    decl_counts = _audit_bp_declarations_and_lang(root, bp, rp, findings)

    sev_rank = {"FAIL": 0, "WARN": 1}
    findings.sort(key=lambda f: (sev_rank.get(f["severity"], 9), f["code"], f["location"]))

    fail_count = sum(1 for f in findings if f["severity"] == "FAIL")
    warn_count = sum(1 for f in findings if f["severity"] == "WARN")
    by_code: Dict[str, int] = {}
    for f in findings:
        by_code[f["code"]] = by_code.get(f["code"], 0) + 1

    if fail_count > 0:
        status = "FAIL"
    elif warn_count > 0:
        status = "WARN"
    else:
        status = "CLEAN"

    return {
        "schema": SCHEMA_VERSION,
        "status": status,
        "root": str(root),
        "summary": {
            "total_findings": len(findings),
            "fail_count": fail_count,
            "warn_count": warn_count,
            "by_code": dict(sorted(by_code.items())),
            "primary_code": findings[0]["code"] if findings else "CLEAN",
            "manifests_scanned": manifests_scanned,
            "entities_scanned": entities_scanned,
            "blocks_scanned": decl_counts["blocks"],
            "items_scanned": decl_counts["items"],
            "bp_entities_scanned": decl_counts["entities"],
            "animations_scanned": defs["anims_scanned"],
            "controllers_scanned": defs["ctrls_scanned"],
            "render_controllers_scanned": defs["rc_scanned"],
            "lang_keys_scanned": decl_counts["lang_keys"],
        },
        "findings": findings,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic Bedrock BP/RP contract & animation/entity auditor (alpha)."
    )
    parser.add_argument("pack_root", type=Path, help="Project root containing BP/ and RP/ (or a single pack root).")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    try:
        report = audit_bp_contracts(args.pack_root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err = {"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}
        sys.stderr.write(json.dumps(err, indent=2) + "\n")
        return 3

    payload = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)

    if report["status"] == "CLEAN":
        return 0
    if report["status"] == "WARN":
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
