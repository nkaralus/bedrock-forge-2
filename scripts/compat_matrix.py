"""Cross-Pack Compatibility Matrix (scripts/compat_matrix.py).

Inspects every stamped .mcaddon bundle under --bundles-dir (e.g. dist/marketplace)
when loaded together in a single Bedrock world:
- Pairwise & global collisions across block IDs, item IDs, entity IDs, recipe IDs,
  loot table paths, script entrypoints, and RP geometry/texture/animation short-names.
- min_engine_version compatibility across all co-loaded packs.
- Outputs COMPATIBILITY_MATRIX.json and updates each bundle's STORE_LISTING_SPEC.json
  (compatible_with, conflicts, tested_world_min_engine) + SHA256SUMS.txt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bedrock_forge_2 import addon_rules  # noqa: E402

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


def _ver_tuple(v: Any) -> Tuple[int, int, int]:
    if isinstance(v, list) and len(v) >= 3:
        return (int(v[0]), int(v[1]), int(v[2]))
    return (1, 21, 0)


def extract_bundle_symbols(mcaddon_path: Path) -> Dict[str, Any]:
    """Extract all Bedrock identifiers and asset keys from a .mcaddon archive."""
    syms: Dict[str, Set[str]] = {k: set() for k in SYMBOL_CATEGORIES}
    script_modules: Dict[str, str] = {}
    player_overrides: List[str] = []
    rp_capabilities: List[str] = []
    rp_min_engine: Tuple[int, int, int] = (0, 0, 0)
    min_engine: Tuple[int, int, int] = (1, 21, 0)

    with zipfile.ZipFile(mcaddon_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            low = name.lower()

            if low in ("bp/manifest.json", "rp/manifest.json"):
                try:
                    mdoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    mev = _ver_tuple((mdoc.get("header") or {}).get("min_engine_version"))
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

            if low.startswith("bp/loot_tables/") and low.endswith(".json"):
                syms["loot_tables"].add(name[3:])  # strip BP/
            elif low.startswith("rp/textures/") and low.endswith((".png", ".tga", ".jpg")):
                syms["rp_textures"].add(name[3:])  # strip RP/
            elif low.endswith(".geo.json"):
                try:
                    gdoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    for g in gdoc.get("minecraft:geometry") or []:
                        gi = (g.get("description") or {}).get("identifier") if isinstance(g, dict) else None
                        if gi:
                            syms["rp_geometries"].add(str(gi))
                except Exception:
                    pass
            elif low.endswith(".animation.json"):
                try:
                    adoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    syms["rp_animations"].update((adoc.get("animations") or {}).keys())
                except Exception:
                    pass
            elif low.startswith("bp/blocks/") and low.endswith(".json"):
                try:
                    bdoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    bid = ((bdoc.get("minecraft:block") or {}).get("description") or {}).get("identifier")
                    if bid:
                        syms["block_ids"].add(str(bid))
                except Exception:
                    pass
            elif low.startswith("bp/items/") and low.endswith(".json"):
                try:
                    idoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    iid = ((idoc.get("minecraft:item") or {}).get("description") or {}).get("identifier")
                    if iid:
                        syms["item_ids"].add(str(iid))
                except Exception:
                    pass
            elif low.startswith("bp/entities/") and low.endswith(".json"):
                try:
                    edoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    eid = ((edoc.get("minecraft:entity") or {}).get("description") or {}).get("identifier")
                    if eid:
                        syms["entity_ids"].add(str(eid))
                        if eid == "minecraft:player":
                            player_overrides.append(name)
                except Exception:
                    pass
            elif low.startswith("bp/recipes/") and low.endswith(".json"):
                try:
                    rdoc = json.loads(zf.read(info).decode("utf-8", errors="ignore"))
                    for k, v in rdoc.items():
                        if k.startswith("minecraft:recipe") and isinstance(v, dict):
                            rid = (v.get("description") or {}).get("identifier")
                            if rid:
                                syms["recipe_ids"].add(str(rid))
                except Exception:
                    pass

    has_rp = rp_min_engine != (0, 0, 0)
    vv_ready = bool((("pbr" in rp_capabilities) or ("raytraced" in rp_capabilities)) and rp_min_engine >= (1, 21, 120))
    return {
        "min_engine_version": list(min_engine),
        "symbols": {k: sorted(v) for k, v in syms.items()},
        "script_modules": script_modules,
        "player_overrides": player_overrides,
        "has_rp": has_rp,
        "rp_capabilities": rp_capabilities,
        "vibrant_visuals_ready": vv_ready,
        "counts": {k: len(v) for k, v in syms.items()},
    }


def _recompute_sha256sums(bundle_dir: Path) -> None:
    lines: List[str] = []
    for f in sorted(bundle_dir.rglob("*")):
        if f.is_file() and f.name != "SHA256SUMS.txt":
            rel = f.relative_to(bundle_dir).as_posix()
            lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {rel}")
    (bundle_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _collect_flagship_bundle_entries() -> List[Dict[str, Any]]:
    cfg_path = REPO_ROOT / "config" / "flagship_addons.json"
    if not cfg_path.is_file():
        return []
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    entries: List[Dict[str, Any]] = []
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
        entries.append({
            "bundle": lp.name,
            "dir": dist_dir,
            "mcaddon": cand.name,
            "min_engine_version": extracted["min_engine_version"],
            "symbols": {k: set(v) for k, v in extracted["symbols"].items()},
            "script_modules": extracted.get("script_modules") or {},
            "player_overrides": extracted.get("player_overrides") or [],
            "has_rp": bool(extracted.get("has_rp", False)),
            "vibrant_visuals_ready": bool(extracted.get("vibrant_visuals_ready", False)),
            "counts": extracted["counts"],
        })
    return entries


def build_compat_matrix(bundles_dir: Optional[Path] = None, *, out_matrix_path: Optional[Path] = None) -> Dict[str, Any]:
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
            bundle_entries.append({
                "bundle": sub.name,
                "dir": sub,
                "mcaddon": mcaddons[0].name,
                "min_engine_version": extracted["min_engine_version"],
                "symbols": {k: set(v) for k, v in extracted["symbols"].items()},
                "script_modules": extracted.get("script_modules") or {},
            "player_overrides": extracted.get("player_overrides") or [],
            "has_rp": bool(extracted.get("has_rp", False)),
            "vibrant_visuals_ready": bool(extracted.get("vibrant_visuals_ready", False)),
                "counts": extracted["counts"],
            })
    else:
        bundle_entries = _collect_flagship_bundle_entries()

    if not bundle_entries:
        return {"ok": True, "bundles_count": 0, "all_compatible": True, "bundles": []}

    tested_world_min_engine = list(max(_ver_tuple(b["min_engine_version"]) for b in bundle_entries))

    # Pairwise collision detection
    pairwise: Dict[str, Dict[str, Any]] = {}
    global_collisions: Dict[str, List[Dict[str, Any]]] = {k: [] for k in SYMBOL_CATEGORIES}
    global_collisions["script_api_mismatch"] = []
    global_collisions["player_entity_conflict"] = []
    global_collisions["vibrant_visuals_stack_conflict"] = []
    bundle_conflicts: Dict[str, List[Dict[str, Any]]] = {b["bundle"]: [] for b in bundle_entries}
    bundle_compat: Dict[str, List[str]] = {b["bundle"]: [] for b in bundle_entries}

    for i in range(len(bundle_entries)):
        b1 = bundle_entries[i]
        for j in range(i + 1, len(bundle_entries)):
            b2 = bundle_entries[j]
            pair_key = f"{b1['bundle']}<->{b2['bundle']}"
            pair_cols: Dict[str, List[str]] = {}
            for cat in SYMBOL_CATEGORIES:
                # Standard BP/scripts/main.js per-pack entrypoint is isolated per pack UUID in Bedrock;
                # only flag non-main shared script files or duplicate identifiers/paths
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
            api_mismatches = [
                f"SCRIPT_API_MISMATCH:{mod}:{m1[mod]}!={m2[mod]}"
                for mod in sorted(set(m1) & set(m2))
                if m1[mod] != m2[mod]
            ]
            if api_mismatches:
                pair_cols["script_api_mismatch"] = api_mismatches
                global_collisions["script_api_mismatch"].append({"pair": pair_key, "collisions": api_mismatches})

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

            compatible = len(pair_cols) == 0
            pairwise[pair_key] = {"compatible": compatible, "collisions": pair_cols}
            if compatible:
                bundle_compat[b1["bundle"]].append(b2["bundle"])
                bundle_compat[b2["bundle"]].append(b1["bundle"])
            else:
                bundle_conflicts[b1["bundle"]].append({"with": b2["bundle"], "collisions": pair_cols})
                bundle_conflicts[b2["bundle"]].append({"with": b1["bundle"], "collisions": pair_cols})

    # Update each bundle's STORE_LISTING_SPEC.json + SHA256SUMS.txt
    for b in bundle_entries:
        spec_p = b["dir"] / "STORE_LISTING_SPEC.json"
        if spec_p.is_file():
            try:
                spec = json.loads(spec_p.read_text(encoding="utf-8"))
            except Exception:
                spec = {}
            spec["compatible_with"] = bundle_compat[b["bundle"]]
            spec["conflicts"] = bundle_conflicts[b["bundle"]]
            spec["tested_world_min_engine"] = tested_world_min_engine
            spec_p.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8", newline="\n")
            _recompute_sha256sums(b["dir"])

    all_compatible = all(v["compatible"] for v in pairwise.values())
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
                "min_engine_version": b["min_engine_version"],
                "vibrant_visuals_ready": bool(b.get("vibrant_visuals_ready", False)),
                "counts": b["counts"],
                "compatible_with": bundle_compat[b["bundle"]],
                "conflicts": bundle_conflicts[b["bundle"]],
            }
            for b in bundle_entries
        ],
        "pairwise": pairwise,
        "global_collisions": {k: v for k, v in global_collisions.items() if v},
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
    parser.add_argument("--bundles-dir", default="", help="Optional bundles directory; defaults to canonical flagship dist/ folders.")
    args = parser.parse_args(argv)
    res = build_compat_matrix(Path(args.bundles_dir) if args.bundles_dir else None)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
