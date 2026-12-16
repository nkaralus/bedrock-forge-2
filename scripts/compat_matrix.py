"""Cross-Pack Compatibility Matrix (scripts/compat_matrix.py).

Dynamically discovers active flagship add-ons from config/flagship_addons.json AND
the live GDK com.mojang development_behavior_packs / development_resource_packs folders
(or --bundles-dir when specified), then evaluates:
- Pairwise & global collisions across block/item/entity/recipe IDs, loot tables,
  script entrypoints, RP geometries/textures/animations, player overrides, and
  Vibrant Visuals stack compatibility.
- Script compatibility split:
  * CROSS_PACK_SCRIPT_MAJOR_DRIFT (Informational / Advisory): co-loaded packs pin
    different stable @minecraft/* versions (safe in Bedrock when each pack pins a
    valid non-beta release supported by its min_engine_version).
  * INTRA_PACK_SCRIPT_API_MISMATCH / BETA_SCRIPT_DEPENDENCY (Blocking Error):
    a single pack declares @minecraft/server 2.x while calling 1.x APIs
    (runCommandAsync, 4-arg applyKnockback) or depends on a -beta module.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bedrock_forge_2 import addon_rules  # noqa: E402

DEFAULT_COM_MOJANG_DIR = Path(
    r"C:\Users\Nkara\AppData\Roaming\Minecraft Bedrock\Users\1268617288353056345\games\com.mojang"
)

SYMBOL_CATEGORIES = (
    "block_ids",
    "item_ids",
    "entity_ids",
    "recipe_ids",
    "loot_tables",
    "script_entrypoints",
    "rp_geometries",
    "rp_textures",
    "rp_animations",
)

_APPLY_KNOCKBACK_RE = re.compile(r"\bapplyKnockback\s*\(([^()]*)\)")


def _ver_tuple(v: Any) -> Tuple[int, int, int]:
    if isinstance(v, list) and len(v) >= 3:
        return (int(v[0]), int(v[1]), int(v[2]))
    return (1, 21, 0)


def _major_version(ver_str: str) -> Optional[int]:
    m = re.match(r"^\s*(\d+)", str(ver_str or ""))
    return int(m.group(1)) if m else None


def _split_top_level_args(arg_str: str) -> List[str]:
    args: List[str] = []
    cur: List[str] = []
    depth = 0
    for ch in arg_str:
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            part = "".join(cur).strip()
            if part:
                args.append(part)
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def _has_four_arg_knockback(js_text: str) -> bool:
    has_v2_obj_call = False
    has_v1_four_arg = False
    for m in _APPLY_KNOCKBACK_RE.finditer(js_text):
        args = _split_top_level_args(m.group(1))
        if len(args) == 2 and args[0].startswith("{"):
            has_v2_obj_call = True
        elif len(args) >= 4:
            has_v1_four_arg = True
    # Only flag if 4-arg 1.x call is used without a 2.x {x, z} primary call
    return has_v1_four_arg and not has_v2_obj_call


def _extract_from_items(items: Iterable[Tuple[str, bytes]]) -> Dict[str, Any]:
    """Extract Bedrock symbols, script dependencies, and intra-pack script checks from (rel_path, bytes) pairs."""
    syms: Dict[str, Set[str]] = {k: set() for k in SYMBOL_CATEGORIES}
    script_modules: Dict[str, str] = {}
    player_overrides: List[str] = []
    rp_capabilities: List[str] = []
    rp_min_engine: Tuple[int, int, int] = (0, 0, 0)
    min_engine: Tuple[int, int, int] = (1, 21, 0)
    header_uuids: Set[str] = set()
    script_texts: List[Tuple[str, str]] = []

    for raw_name, raw_bytes in items:
        name = raw_name.replace("\\", "/")
        low = name.lower()

        if low in ("bp/manifest.json", "rp/manifest.json"):
            try:
                mdoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                hdr = mdoc.get("header") or {}
                if hdr.get("uuid"):
                    header_uuids.add(str(hdr["uuid"]).lower())
                mev = _ver_tuple(hdr.get("min_engine_version"))
                if mev > min_engine:
                    min_engine = mev
                if low == "rp/manifest.json":
                    rp_capabilities = [str(c).lower() for c in (mdoc.get("capabilities") or [])]
                    rp_min_engine = mev
                if low == "bp/manifest.json":
                    for mod in mdoc.get("modules") or []:
                        if mod.get("type") == "script" and mod.get("entry"):
                            syms["script_entrypoints"].add(str(mod["entry"]))
                    for dep in mdoc.get("dependencies") or []:
                        mn = dep.get("module_name")
                        if isinstance(mn, str) and mn.startswith("@minecraft/"):
                            script_modules[mn] = str(dep.get("version") or "")
            except Exception:
                pass
            continue

        if low.startswith("bp/scripts/") and low.endswith(".js"):
            script_texts.append((name, raw_bytes.decode("utf-8", errors="ignore")))
        elif low.startswith("bp/loot_tables/") and low.endswith(".json"):
            syms["loot_tables"].add(name[3:])
        elif low.startswith("rp/textures/") and low.endswith((".png", ".tga", ".jpg")):
            syms["rp_textures"].add(name[3:])
        elif low.endswith(".geo.json"):
            try:
                gdoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                for g in gdoc.get("minecraft:geometry") or []:
                    gi = (g.get("description") or {}).get("identifier") if isinstance(g, dict) else None
                    if gi:
                        syms["rp_geometries"].add(str(gi))
            except Exception:
                pass
        elif low.endswith(".animation.json"):
            try:
                adoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                syms["rp_animations"].update((adoc.get("animations") or {}).keys())
            except Exception:
                pass
        elif low.startswith("bp/blocks/") and low.endswith(".json"):
            try:
                bdoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                bid = ((bdoc.get("minecraft:block") or {}).get("description") or {}).get("identifier")
                if bid:
                    syms["block_ids"].add(str(bid))
            except Exception:
                pass
        elif low.startswith("bp/items/") and low.endswith(".json"):
            try:
                idoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                iid = ((idoc.get("minecraft:item") or {}).get("description") or {}).get("identifier")
                if iid:
                    syms["item_ids"].add(str(iid))
            except Exception:
                pass
        elif low.startswith("bp/entities/") and low.endswith(".json"):
            try:
                edoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                eid = ((edoc.get("minecraft:entity") or {}).get("description") or {}).get("identifier")
                if eid:
                    syms["entity_ids"].add(str(eid))
                    if eid == "minecraft:player":
                        player_overrides.append(name)
            except Exception:
                pass
        elif low.startswith("bp/recipes/") and low.endswith(".json"):
            try:
                rdoc = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                for k, v in rdoc.items():
                    if k.startswith("minecraft:recipe") and isinstance(v, dict):
                        rid = (v.get("description") or {}).get("identifier")
                        if rid:
                            syms["recipe_ids"].add(str(rid))
            except Exception:
                pass

    # Intra-pack script validation (blocking errors)
    beta_deps = [
        f"BETA_SCRIPT_DEPENDENCY:{mod}:{ver}"
        for mod, ver in sorted(script_modules.items())
        if "beta" in ver.lower()
    ]
    intra_api_mismatches: List[str] = []
    srv_major = _major_version(script_modules.get("@minecraft/server", ""))
    if srv_major is not None and srv_major >= 2:
        for rel, js_text in script_texts:
            if "runCommandAsync(" in js_text:
                intra_api_mismatches.append(f"INTRA_PACK_SCRIPT_API_MISMATCH:{rel}:runCommandAsync_in_v2")
            if _has_four_arg_knockback(js_text):
                intra_api_mismatches.append(f"INTRA_PACK_SCRIPT_API_MISMATCH:{rel}:4arg_applyKnockback_in_v2")

    has_rp = rp_min_engine != (0, 0, 0)
    vv_ready = bool((("pbr" in rp_capabilities) or ("raytraced" in rp_capabilities)) and rp_min_engine >= (1, 21, 120))
    return {
        "min_engine_version": list(min_engine),
        "symbols": {k: sorted(v) for k, v in syms.items()},
        "script_modules": script_modules,
        "beta_script_dependencies": beta_deps,
        "intra_pack_script_api_mismatch": intra_api_mismatches,
        "player_overrides": player_overrides,
        "header_uuids": sorted(header_uuids),
        "has_rp": has_rp,
        "rp_capabilities": rp_capabilities,
        "vibrant_visuals_ready": vv_ready,
        "counts": {k: len(v) for k, v in syms.items()},
    }


def extract_bundle_symbols(mcaddon_path: Path) -> Dict[str, Any]:
    """Extract all Bedrock identifiers and asset keys from a .mcaddon archive."""
    def _iter_zip() -> Iterable[Tuple[str, bytes]]:
        with zipfile.ZipFile(mcaddon_path, "r") as zf:
            for info in zf.infolist():
                if not info.filename.endswith("/"):
                    yield info.filename, zf.read(info)

    return _extract_from_items(_iter_zip())


def extract_pack_dir_symbols(bp_dir: Optional[Path], rp_dir: Optional[Path]) -> Dict[str, Any]:
    """Extract all Bedrock identifiers and asset keys from unzipped BP / RP directories."""
    def _iter_dirs() -> Iterable[Tuple[str, bytes]]:
        for prefix, root in (("BP", bp_dir), ("RP", rp_dir)):
            if root is None or not root.is_dir():
                continue
            for f in sorted(root.rglob("*")):
                if f.is_file():
                    rel = f.relative_to(root).as_posix()
                    yield f"{prefix}/{rel}", f.read_bytes()

    return _extract_from_items(_iter_dirs())


def _recompute_sha256sums(bundle_dir: Path) -> None:
    lines: List[str] = []
    for f in sorted(bundle_dir.rglob("*")):
        if f.is_file() and f.name != "SHA256SUMS.txt":
            rel = f.relative_to(bundle_dir).as_posix()
            lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {rel}")
    (bundle_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _entry_from_extracted(bundle_name: str, bundle_dir: Optional[Path], mcaddon_name: str, extracted: Dict[str, Any], source: str) -> Dict[str, Any]:
    return {
        "bundle": bundle_name,
        "dir": bundle_dir,
        "mcaddon": mcaddon_name,
        "source": source,
        "min_engine_version": extracted["min_engine_version"],
        "symbols": {k: set(v) for k, v in extracted["symbols"].items()},
        "script_modules": extracted.get("script_modules") or {},
        "beta_script_dependencies": extracted.get("beta_script_dependencies") or [],
        "intra_pack_script_api_mismatch": extracted.get("intra_pack_script_api_mismatch") or [],
        "player_overrides": extracted.get("player_overrides") or [],
        "header_uuids": set(extracted.get("header_uuids") or []),
        "has_rp": bool(extracted.get("has_rp", False)),
        "vibrant_visuals_ready": bool(extracted.get("vibrant_visuals_ready", False)),
        "counts": extracted["counts"],
    }


def _discover_com_mojang_entries(com_mojang_dir: Path, seen_uuids: Set[str]) -> List[Dict[str, Any]]:
    """Discover paired *_bp / *_rp development packs in com.mojang not already covered by seen_uuids."""
    dbp = com_mojang_dir / "development_behavior_packs"
    drp = com_mojang_dir / "development_resource_packs"
    if not dbp.is_dir() and not drp.is_dir():
        return []

    bp_map: Dict[str, Path] = {}
    rp_map: Dict[str, Path] = {}
    if dbp.is_dir():
        for d in sorted(dbp.iterdir()):
            if d.is_dir() and d.name.endswith("_bp") and (d / "manifest.json").is_file():
                bp_map[d.name[:-3]] = d
    if drp.is_dir():
        for d in sorted(drp.iterdir()):
            if d.is_dir() and d.name.endswith("_rp") and (d / "manifest.json").is_file():
                rp_map[d.name[:-3]] = d

    entries: List[Dict[str, Any]] = []
    for stem in sorted(set(bp_map) | set(rp_map)):
        bp_dir = bp_map.get(stem)
        rp_dir = rp_map.get(stem)
        extracted = extract_pack_dir_symbols(bp_dir, rp_dir)
        uuids = set(extracted.get("header_uuids") or [])
        if uuids & seen_uuids:
            continue
        seen_uuids.update(uuids)
        entries.append(_entry_from_extracted(stem, None, f"{stem} (com.mojang)", extracted, "com.mojang"))
    return entries


def _collect_flagship_bundle_entries(com_mojang_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    seen_uuids: Set[str] = set()
    cfg_path = REPO_ROOT / "config" / "flagship_addons.json"
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for item in cfg.get("flagships") or []:
            lp = Path(item.get("local_path") or "")
            if not lp.is_dir():
                continue
            rules = addon_rules.load_addon_rules(lp)
            dist_dir = addon_rules.resolve_dist_dir(lp)
            cand = dist_dir / str(rules.get("canonical_mcaddon_name") or f"{lp.name}.mcaddon")
            if not cand.is_file():
                mcaddons = sorted(dist_dir.glob("*.mcaddon"))
                if not mcaddons:
                    continue
                cand = mcaddons[0]
            extracted = extract_bundle_symbols(cand)
            seen_uuids.update(extracted.get("header_uuids") or [])
            entries.append(_entry_from_extracted(lp.name, dist_dir, cand.name, extracted, "flagship_addons"))

    mojang_root = com_mojang_dir
    if mojang_root is None:
        env_mj = os.environ.get("FORGE2_COM_MOJANG", "").strip()
        mojang_root = Path(env_mj) if env_mj else DEFAULT_COM_MOJANG_DIR
    if mojang_root and mojang_root.is_dir():
        entries.extend(_discover_com_mojang_entries(mojang_root, seen_uuids))
    return entries


def build_compat_matrix(
    bundles_dir: Optional[Path] = None,
    *,
    out_matrix_path: Optional[Path] = None,
    com_mojang_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    bundle_entries: List[Dict[str, Any]] = []
    if bundles_dir is not None:
        bundles_dir = Path(bundles_dir)
        if not bundles_dir.is_dir():
            return {"ok": False, "error": f"bundles_dir not found: {bundles_dir}"}
        for sub in sorted(bundles_dir.iterdir()):
            if not sub.is_dir():
                continue
            mcaddons = sorted(sub.glob("*.mcaddon"))
            if not mcaddons:
                continue
            extracted = extract_bundle_symbols(mcaddons[0])
            bundle_entries.append(_entry_from_extracted(sub.name, sub, mcaddons[0].name, extracted, "bundles_dir"))
    else:
        bundle_entries = _collect_flagship_bundle_entries(com_mojang_dir=com_mojang_dir)

    if not bundle_entries:
        return {"ok": True, "bundles_count": 0, "all_compatible": True, "bundles": []}

    tested_world_min_engine = list(max(_ver_tuple(b["min_engine_version"]) for b in bundle_entries))

    pairwise: Dict[str, Dict[str, Any]] = {}
    global_collisions: Dict[str, List[Dict[str, Any]]] = {k: [] for k in SYMBOL_CATEGORIES}
    global_collisions["player_entity_conflict"] = []
    global_collisions["vibrant_visuals_stack_conflict"] = []
    global_collisions["intra_pack_script_api_mismatch"] = []
    global_collisions["beta_script_dependency"] = []
    global_advisories: Dict[str, List[Dict[str, Any]]] = {"cross_pack_script_major_drift": []}

    bundle_conflicts: Dict[str, List[Dict[str, Any]]] = {b["bundle"]: [] for b in bundle_entries}
    bundle_advisories: Dict[str, List[Dict[str, Any]]] = {b["bundle"]: [] for b in bundle_entries}
    bundle_compat: Dict[str, List[str]] = {b["bundle"]: [] for b in bundle_entries}

    # Intra-pack blocking script checks
    for b in bundle_entries:
        intra_errs: Dict[str, List[str]] = {}
        if b.get("beta_script_dependencies"):
            intra_errs["beta_script_dependency"] = list(b["beta_script_dependencies"])
            global_collisions["beta_script_dependency"].append({
                "bundle": b["bundle"],
                "collisions": list(b["beta_script_dependencies"]),
            })
        if b.get("intra_pack_script_api_mismatch"):
            intra_errs["intra_pack_script_api_mismatch"] = list(b["intra_pack_script_api_mismatch"])
            global_collisions["intra_pack_script_api_mismatch"].append({
                "bundle": b["bundle"],
                "collisions": list(b["intra_pack_script_api_mismatch"]),
            })
        if intra_errs:
            bundle_conflicts[b["bundle"]].append({"with": b["bundle"], "collisions": intra_errs})

    # Pairwise checks
    for i in range(len(bundle_entries)):
        b1 = bundle_entries[i]
        for j in range(i + 1, len(bundle_entries)):
            b2 = bundle_entries[j]
            pair_key = f"{b1['bundle']}<->{b2['bundle']}"
            pair_cols: Dict[str, List[str]] = {}
            pair_advs: Dict[str, List[str]] = {}

            for cat in SYMBOL_CATEGORIES:
                s1 = b1["symbols"][cat]
                s2 = b2["symbols"][cat]
                if cat == "script_entrypoints":
                    s1 = {x for x in s1 if x != "scripts/main.js"}
                    s2 = {x for x in s2 if x != "scripts/main.js"}
                overlap = sorted(s1 & s2)
                if overlap:
                    pair_cols[cat] = overlap
                    global_collisions[cat].append({"pair": pair_key, "collisions": overlap})

            m1 = b1.get("script_modules") or {}
            m2 = b2.get("script_modules") or {}
            drift_notes = [
                f"CROSS_PACK_SCRIPT_MAJOR_DRIFT:{mod}:{m1[mod]}!={m2[mod]}"
                for mod in sorted(set(m1) & set(m2))
                if m1[mod] != m2[mod] and "beta" not in m1[mod].lower() and "beta" not in m2[mod].lower()
            ]
            if drift_notes:
                pair_advs["cross_pack_script_major_drift"] = drift_notes
                global_advisories["cross_pack_script_major_drift"].append({
                    "pair": pair_key,
                    "advisories": drift_notes,
                })
                bundle_advisories[b1["bundle"]].append({"with": b2["bundle"], "advisories": pair_advs})
                bundle_advisories[b2["bundle"]].append({"with": b1["bundle"], "advisories": pair_advs})

            p1_ov = b1.get("player_overrides") or []
            p2_ov = b2.get("player_overrides") or []
            if p1_ov and p2_ov:
                p_cols = [f"PLAYER_ENTITY_CONFLICT:{p1_ov[0]}<->{p2_ov[0]}"]
                pair_cols["player_entity_conflict"] = p_cols
                global_collisions["player_entity_conflict"].append({"pair": pair_key, "collisions": p_cols})

            if b1.get("has_rp") and b2.get("has_rp") and (bool(b1.get("vibrant_visuals_ready")) != bool(b2.get("vibrant_visuals_ready"))):
                vv_cols = [
                    f"VIBRANT_VISUALS_STACK_CONFLICT:{b1['bundle']}={b1.get('vibrant_visuals_ready')}<->{b2['bundle']}={b2.get('vibrant_visuals_ready')}"
                ]
                pair_cols["vibrant_visuals_stack_conflict"] = vv_cols
                global_collisions["vibrant_visuals_stack_conflict"].append({"pair": pair_key, "collisions": vv_cols})

            compatible = (
                len(pair_cols) == 0
                and not b1.get("beta_script_dependencies")
                and not b2.get("beta_script_dependencies")
                and not b1.get("intra_pack_script_api_mismatch")
                and not b2.get("intra_pack_script_api_mismatch")
            )
            pairwise[pair_key] = {"compatible": compatible, "collisions": pair_cols, "advisories": pair_advs}
            if compatible:
                bundle_compat[b1["bundle"]].append(b2["bundle"])
                bundle_compat[b2["bundle"]].append(b1["bundle"])
            elif pair_cols:
                bundle_conflicts[b1["bundle"]].append({"with": b2["bundle"], "collisions": pair_cols})
                bundle_conflicts[b2["bundle"]].append({"with": b1["bundle"], "collisions": pair_cols})

    # Update each bundle's STORE_LISTING_SPEC.json + SHA256SUMS.txt (when backed by a dist dir)
    for b in bundle_entries:
        bdir = b.get("dir")
        if bdir is None:
            continue
        spec_p = bdir / "STORE_LISTING_SPEC.json"
        if spec_p.is_file():
            try:
                spec = json.loads(spec_p.read_text(encoding="utf-8"))
            except Exception:
                spec = {}
            spec["compatible_with"] = bundle_compat[b["bundle"]]
            spec["conflicts"] = bundle_conflicts[b["bundle"]]
            spec["advisories"] = bundle_advisories[b["bundle"]]
            spec["tested_world_min_engine"] = tested_world_min_engine
            spec_p.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8", newline="\n")
            _recompute_sha256sums(bdir)

    all_compatible = (
        all(v["compatible"] for v in pairwise.values())
        and not global_collisions["beta_script_dependency"]
        and not global_collisions["intra_pack_script_api_mismatch"]
    )
    matrix = {
        "ok": True,
        "bundles_count": len(bundle_entries),
        "tested_world_min_engine": tested_world_min_engine,
        "vibrant_visuals_ready": all(bool(b.get("vibrant_visuals_ready", False)) for b in bundle_entries),
        "all_compatible": all_compatible,
        "bundles": [
            {
                "bundle": b["bundle"],
                "mcaddon": b["mcaddon"],
                "source": b.get("source", "unknown"),
                "min_engine_version": b["min_engine_version"],
                "vibrant_visuals_ready": bool(b.get("vibrant_visuals_ready", False)),
                "counts": b["counts"],
                "compatible_with": bundle_compat[b["bundle"]],
                "conflicts": bundle_conflicts[b["bundle"]],
                "advisories": bundle_advisories[b["bundle"]],
            }
            for b in bundle_entries
        ],
        "pairwise": pairwise,
        "global_collisions": {k: v for k, v in global_collisions.items() if v},
        "global_advisories": {k: v for k, v in global_advisories.items() if v},
    }
    out_path = Path(out_matrix_path) if out_matrix_path else (
        (bundles_dir / "COMPATIBILITY_MATRIX.json") if bundles_dir is not None else (REPO_ROOT / "data" / "COMPATIBILITY_MATRIX.json")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(matrix, indent=2) + "\n", encoding="utf-8", newline="\n")
    matrix["matrix_path"] = str(out_path)
    return matrix


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-Pack Bedrock Compatibility Matrix.")
    parser.add_argument("--bundles-dir", default="", help="Optional bundles directory; defaults to flagship + com.mojang discovery.")
    parser.add_argument("--com-mojang", default="", help="Optional com.mojang directory override.")
    args = parser.parse_args(argv)
    res = build_compat_matrix(
        Path(args.bundles_dir) if args.bundles_dir else None,
        com_mojang_dir=Path(args.com_mojang) if args.com_mojang else None,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
