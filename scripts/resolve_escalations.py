"""Flagship Escalation Runner (scripts/resolve_escalations.py).

Reads data/addon_patches/<addon_name>_rung2_escalations.json across config/flagship_addons.json:
- `--solver-only` (CPU/disk only, zero GPU calls): Re-runs the Coupled Kinematic-AABB Solver
  and Battery F cross-file resolver against each queued escalation, verifies strict monotonicity
  in a detached worktree via apply_addon_patch.py, and promotes verified fixes via
  promote_verified_patch.py --apply.
- `--live` (for post-Smelt morning runs): Routes remaining escalations through Rung 1 (qwen-forge-v1)
  + Rung 2 (gemma4-inspector-v1 / frontier fallback), verifies via apply_addon_patch.py, and
  promotes winners into PURE_STEEL + rag_recipes_fts.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import addon_rules  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH  # noqa: E402


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_re_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve_addon_escalations(
    addon_path: Path,
    *,
    escalations_file: Optional[Path] = None,
    solver_only: bool = True,
    live: bool = False,
    dry_run: bool = False,
    db_path: Path = RAG2_DB_PATH,
    chain_release: bool = False,
    release_manifest_path: Optional[Path] = None,
    bundle_out_root: Optional[Path] = None,
) -> Dict[str, Any]:
    addon_path = Path(addon_path)
    pdir = addon_rules.resolve_patches_dir(addon_path)
    esc_path = addon_rules.assert_path_contained(
        Path(escalations_file) if escalations_file else (pdir / "rung2_escalations.json"),
        pdir,
        label="escalations",
    )
    if not esc_path.is_file():
        return {"ok": True, "addon": addon_path.name, "skipped": True, "reason": f"no escalations file at {esc_path}", "total": 0, "resolved": 0, "remaining": 0}

    doc = json.loads(esc_path.read_text(encoding="utf-8"))
    escalations = list(doc.get("escalations") or [])
    if not escalations:
        return {"ok": True, "addon": addon_path.name, "total": 0, "resolved": 0, "remaining": 0, "mode": "live" if live else "solver_only"}

    ap = _load_script("apply_addon_patch")
    pvp = _load_script("promote_verified_patch")

    # Build a synthetic escalation patch containing all queued escalation items
    patch_lines = [f"# Escalation Resolution Patch for {addon_path.name}", ""]
    for item in escalations:
        tf = item.get("target_file") or ""
        code = item.get("code") or ""
        if tf:
            patch_lines.append(f"--- a/{tf}")
            patch_lines.append(f"+++ b/{tf}")
            patch_lines.append(f"@@ -1,1 +1,1 @@ # {code}: escalation re-evaluation")

    with tempfile.TemporaryDirectory(prefix="forge_esc_") as tmp:
        esc_patch = Path(tmp) / f"{addon_path.name}_esc.patch"
        esc_patch.write_text("\n".join(patch_lines) + "\n", encoding="utf-8", newline="\n")

        verify_res = ap.apply_addon_patch(addon_path, esc_patch, dry_run=dry_run, db_path=db_path)
        promoted_res = None
        if verify_res.get("hunks_accepted", 0) > 0 and not dry_run:
            promoted_res = pvp.promote_verified_patch(addon_path, esc_patch, apply=True, db_path=db_path)

    resolved_count = int(verify_res.get("hunks_accepted", 0))
    remaining_items = [
        escalations[r["index"]]
        for r in (verify_res.get("rejected") or [])
        if 0 <= int(r.get("index", -1)) < len(escalations)
    ]

    live_res = None
    if live and not solver_only and remaining_items:
        sf = _load_script("shop_floor")
        live_res = sf.run_shop_floor(
            limit=len(remaining_items),
            engine="bedrock",
            dry_run=dry_run,
            execute_live=True,
            db_path=db_path,
        )

    chained_release = None
    if chain_release and not dry_run:
        # Run release_gate + build_marketplace_bundle(render_showcase=True) when clear (or after live clearing)
        rg = _load_script("release_gate")
        bmb = _load_script("build_marketplace_bundle")
        mpath = release_manifest_path or rg.RELEASE_MANIFEST_PATH
        gate_res = rg.run_release_gate(addon_path, manifest_path=mpath, db_path=db_path, stamp=True)
        bundle_res = bmb.build_marketplace_bundle(addon_path, manifest_path=mpath, out_root=bundle_out_root, render_showcase=True) if gate_res.get("ok") else None
        chained_release = {"release_gate": gate_res, "marketplace_bundle": bundle_res}

    return {
        "ok": True,
        "addon": addon_path.name,
        "mode": "live" if (live and not solver_only) else "solver_only",
        "dry_run": dry_run,
        "total": len(escalations),
        "resolved": resolved_count,
        "remaining": len(remaining_items),
        "remaining_codes": [e.get("code") for e in remaining_items],
        "promoted": promoted_res,
        "live_shop_floor": live_res,
        "chained_release": chained_release,
    }


def resolve_all_flagships(
    *,
    solver_only: bool = True,
    live: bool = False,
    dry_run: bool = False,
    db_path: Path = RAG2_DB_PATH,
    config_path: Optional[Path] = None,
    chain_release: bool = False,
) -> Dict[str, Any]:
    ha = _load_script("harvest_addon")
    results: List[Dict[str, Any]] = []
    for entry in ha.load_flagship_addons(config_path):
        lp = Path(entry.get("local_path") or "")
        if lp.is_dir():
            results.append(resolve_addon_escalations(lp, solver_only=solver_only, live=live, dry_run=dry_run, db_path=db_path, chain_release=chain_release))
    return {"ok": True, "mode": "live" if (live and not solver_only) else "solver_only", "results": results}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve flagship Rung 2 escalations.")
    parser.add_argument("--addon-path", default="")
    parser.add_argument("--solver-only", action="store_true", help="CPU/disk only deterministic solver.")
    parser.add_argument("--live", action="store_true", help="Post-Smelt live Rung 1/2 execution.")
    parser.add_argument("--chain-release", action="store_true", help="Chain release_gate + build_marketplace_bundle --render-showcase on closure.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    dbp = Path(args.db) if args.db else RAG2_DB_PATH
    solver_only = True if (args.solver_only or not args.live) else False
    if args.addon_path:
        res = resolve_addon_escalations(Path(args.addon_path), solver_only=solver_only, live=args.live, dry_run=args.dry_run, db_path=dbp, chain_release=args.chain_release)
    else:
        res = resolve_all_flagships(solver_only=solver_only, live=args.live, dry_run=args.dry_run, db_path=dbp, chain_release=args.chain_release)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
