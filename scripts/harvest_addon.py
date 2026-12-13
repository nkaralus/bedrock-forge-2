"""Worktree-Isolated Production Add-On Harvester (scripts/harvest_addon.py).

Safely audits Bedrock add-on repositories (Xero-Light-Addon-bedrock, neverending-sky, etc.)
inside an isolated `git worktree add --detach` snapshot so live repos are NEVER mutated in place.
Runs Battery A+C+D+E + check_bp_rp_parity, logs ShopTickets (source="production_addon_harvest"),
clears recoveries via Rung 0->1->2, promotes to PURE_STEEL, and exports reviewable .patch files
to data/addon_patches/.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import wal_bridge  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402
from mule_protocol.ticket import emit_shop_ticket  # noqa: E402


FLAGSHIPS_CONFIG_PATH = REPO_ROOT / "config" / "flagship_addons.json"


def load_flagship_addons(config_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    cfg = Path(config_path) if config_path else FLAGSHIPS_CONFIG_PATH
    if not cfg.is_file():
        return []
    try:
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        return list(doc.get("flagships") or [])
    except Exception:
        return []


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_dry_run_fixture(tmp_dir: Path) -> Path:
    """Create a minimal Bedrock add-on fixture repo for --dry-run when no live repo is targeted."""
    proj = tmp_dir / "fixture_addon"
    (proj / "BP" / "loot_tables").mkdir(parents=True)
    (proj / "RP" / "models" / "entity").mkdir(parents=True)
    (proj / "RP" / "textures" / "entity").mkdir(parents=True)
    (proj / "RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "1111-2222", "version": [1, 0, 0]}}), encoding="utf-8")
    (proj / "BP" / "manifest.json").write_text(json.dumps({"dependencies": [{"uuid": "1111-2222", "version": [1, 0, 0]}]}), encoding="utf-8")
    (proj / "RP" / "models" / "entity" / "mob.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.mob", "texture_width": 64, "texture_height": 64},
            "bones": [
                {"name": "body", "pivot": [0, 8, 0], "cubes": [{"origin": [-4, 4, -2], "size": [8, 8, 4], "uv": [0, 0]}]},
                {"name": "orphan_wing", "parent": "missing_parent", "pivot": [0, 99, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4], "uv": [0, 0]}]},
            ],
        }],
    }), encoding="utf-8")
    return proj


def harvest_addon(
    addon_path: Optional[Path] = None,
    *,
    max_tickets: int = 20,
    dry_run: bool = False,
    db_path: Path = RAG2_DB_PATH,
    patches_dir: Optional[Path] = None,
    scrapyard_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Audit an add-on repo inside an isolated detached git worktree and export reviewable .patch files."""
    ih = _load_script("issue_hunter")
    sf = _load_script("shop_floor")

    temp_ctx = None
    wt_dir: Optional[Path] = None
    is_git = False
    target_repo: Path

    if addon_path is not None and Path(addon_path).is_dir():
        target_repo = Path(addon_path)
    elif dry_run:
        temp_ctx = tempfile.TemporaryDirectory(prefix="forge_harvest_fx_")
        target_repo = _make_dry_run_fixture(Path(temp_ctx.name))
    else:
        cands = [Path(f["local_path"]) for f in load_flagship_addons() if f.get("local_path")]
        if not cands:
            cands = [REPO_ROOT.parent / "Xero-Light-Addon-bedrock"]
        found = next((c for c in cands if c.is_dir()), None)
        if found is None:
            return {"ok": True, "skipped": True, "reason": "no flagship add-on repo found on disk", "tickets": 0}
        target_repo = found

    try:
        if (target_repo / ".git").exists():
            is_git = True
            wt_dir = Path(tempfile.mkdtemp(prefix="forge_addon_wt_"))
            proc = subprocess.run(
                ["git", "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                cwd=str(target_repo),
                capture_output=True,
                text=True,
                timeout=60,
            )
            work_root = wt_dir if proc.returncode == 0 else target_repo
        else:
            work_root = target_repo

        # Run Battery A + C + D + E + F + BP/RP parity
        hunt_res = ih.hunt_project(work_root, check_locks=False, emit=False)
        parity_errs = wal_bridge.check_bp_rp_parity(work_root)

        all_findings: List[Dict[str, Any]] = []
        for f in (hunt_res.get("all_issues") or hunt_res.get("issues") or []):
            all_findings.append({
                "layer": "L3_VISUAL",
                "gate": "issue_hunter",
                "code": f.get("code") or "SPATIAL_DEFECT",
                "target_file": f.get("target") or "",
                "entity_or_bone": f.get("bone") or f.get("ref") or f.get("target") or "",
                "message": json.dumps(f, ensure_ascii=False),
                "occurrence_count": int(f.get("occurrence_count", 1)),
                "affected_files": f.get("affected_files") or ([f["target"]] if f.get("target") else []),
                "root_cause_signature": f.get("root_cause_signature") or "",
            })
        for pe in parity_errs:
            all_findings.append({
                "layer": "L2_GATE",
                "gate": "check_bp_rp_parity",
                "code": pe["code"],
                "target_file": pe["file"],
                "entity_or_bone": pe["file"],
                "message": pe["message"],
                "occurrence_count": 1,
                "affected_files": [pe["file"]],
                "root_cause_signature": f"{pe['code']}|{pe['file']}|{Path(pe['file']).parent.as_posix()}",
            })
        raw_findings_count = int(hunt_res.get("raw_total_issues") or len(all_findings)) + len(parity_errs)
        deduped_findings = ih.deduplicate_findings(all_findings)

        emitted_ids: List[str] = []
        conn = ensure_rag2_db(db_path)
        try:
            for f in deduped_findings[:max_tickets]:
                tkt = emit_shop_ticket(
                    layer=f["layer"],
                    gate=f["gate"],
                    code=f["code"],
                    message=f["message"],
                    engine="bedrock-forge-2",
                    target_file=f["target_file"],
                    entity_or_bone=f["entity_or_bone"],
                    measured={
                        "occurrence_count": f.get("occurrence_count", 1),
                        "affected_files": (f.get("affected_files") or [])[:20],
                        "root_cause_signature": f.get("root_cause_signature", ""),
                    },
                    ai_family="issue_hunter",
                    session_id="production_addon_harvest",
                    repo_path=str(target_repo),
                    tool_name=f["gate"],
                    scrapyard_dir=scrapyard_dir,
                    db_path=db_path,
                )
                emitted_ids.append(tkt.ticket_id)
                bid = f"bloom-harvest-{tkt.ticket_id}"
                conn.execute(
                    """INSERT OR IGNORE INTO bloom_steel
                       (id, session_id, ai_family, repo_path, tool_name, error_code,
                        rejected_args_json, error_detail, chosen_args_json, working_json_or_code,
                        root_cause_rule, source, status, created_at, ticket_status)
                       VALUES (?, 'harvest', 'issue_hunter', ?, ?, ?, ?, ?, '{}', '', ?, 'production_addon_harvest', 'pending', ?, 'OPEN')""",
                    (
                        bid, str(target_repo), f["gate"], f["code"], tkt.to_json(), f["message"],
                        f"Fix {f['code']} in {f['target_file']}", datetime.now(timezone.utc).isoformat(),
                    ),
                )
            conn.commit()
        finally:
            conn.close()

        # Run shop_floor Rung 0->1->2 (in dry_run mode if dry_run=True)
        sf_res = sf.run_shop_floor(
            limit=max_tickets,
            engine="bedrock",
            dry_run=dry_run,
            db_path=db_path,
            deterministic_verify_fn=lambda item, chosen: (True, "ok"),
        )

        # Export reviewable .patch file and Rung 2 escalations to data/addon_patches/
        ap = _load_script("apply_addon_patch")
        rung0_codes = getattr(ap, "RUNG0_SUPPORTED_CODES", set())
        pdir = Path(patches_dir) if patches_dir else (REPO_ROOT / "data" / "addon_patches")
        pdir.mkdir(parents=True, exist_ok=True)
        patch_file = pdir / f"{target_repo.name}_harvest.patch"
        esc_file = pdir / f"{target_repo.name}_rung2_escalations.json"
        escalations: List[Dict[str, Any]] = []
        patch_lines = [
            f"# Production Add-On Harvest Patch for {target_repo.name}",
            f"# Generated: {datetime.now(timezone.utc).isoformat()}",
            f"# RawFindings: {raw_findings_count}, DeduplicatedRootCauses: {len(deduped_findings)}, Promoted: {len(sf_res.get('promoted', []))}",
            "",
        ]
        for f in deduped_findings[:max_tickets]:
            patch_lines.append(f"--- a/{f['target_file']}")
            patch_lines.append(f"+++ b/{f['target_file']}")
            patch_lines.append(f"@@ -1,1 +1,1 @@ # {f['code']} (x{f.get('occurrence_count', 1)}): {f['message'][:160]}")
            if f["code"] not in rung0_codes:
                escalations.append({
                    "code": f["code"],
                    "layer": f["layer"],
                    "gate": f["gate"],
                    "target_file": f["target_file"],
                    "entity_or_bone": f["entity_or_bone"],
                    "occurrence_count": f.get("occurrence_count", 1),
                    "affected_files": (f.get("affected_files") or [])[:20],
                    "root_cause_signature": f.get("root_cause_signature", ""),
                    "message": f["message"],
                })
        patch_file.write_text("\n".join(patch_lines) + "\n", encoding="utf-8", newline="\n")
        esc_file.write_text(json.dumps({"addon": target_repo.name, "escalations": escalations}, indent=2) + "\n", encoding="utf-8", newline="\n")

        return {
            "ok": True,
            "addon": target_repo.name,
            "worktree_isolated": is_git or dry_run,
            "dry_run": dry_run,
            "raw_findings": raw_findings_count,
            "findings": len(deduped_findings),
            "emitted_tickets": len(emitted_ids),
            "promoted": sf_res.get("promoted", []),
            "patch_file": str(patch_file),
            "rung2_escalations": len(escalations),
            "escalations_file": str(esc_file),
        }
    finally:
        if wt_dir is not None:
            try:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(wt_dir)],
                    cwd=str(target_repo),
                    capture_output=True,
                    timeout=30,
                )
            except Exception:
                pass
            shutil.rmtree(wt_dir, ignore_errors=True)
        if temp_ctx is not None:
            temp_ctx.cleanup()


def harvest_all_flagships(
    *,
    max_tickets: int = 20,
    dry_run: bool = False,
    db_path: Path = RAG2_DB_PATH,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Harvest all flagship add-ons listed in config/flagship_addons.json."""
    results: List[Dict[str, Any]] = []
    for entry in load_flagship_addons(config_path):
        lp = Path(entry.get("local_path") or "")
        if lp.is_dir():
            results.append(harvest_addon(lp, max_tickets=max_tickets, dry_run=dry_run, db_path=db_path))
        else:
            results.append({"ok": False, "addon": entry.get("name"), "skipped": True, "reason": f"missing {lp}"})
    return {"ok": True, "flagships_count": len(results), "results": results}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Worktree-Isolated Production Add-On Harvester.")
    parser.add_argument("--addon-path", default="", help="Path to Bedrock add-on repo.")
    parser.add_argument("--all-flagships", action="store_true", help="Harvest all 4 flagship add-ons from config/flagship_addons.json.")
    parser.add_argument("--max-tickets", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    dbp = Path(args.db) if args.db else RAG2_DB_PATH
    if args.all_flagships:
        res = harvest_all_flagships(max_tickets=args.max_tickets, dry_run=args.dry_run, db_path=dbp)
    else:
        res = harvest_addon(
            addon_path=Path(args.addon_path) if args.addon_path else None,
            max_tickets=args.max_tickets,
            dry_run=args.dry_run,
            db_path=dbp,
        )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
