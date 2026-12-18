"""Forge 2 deploy loop: bump (+ optionally mint UUIDs), deploy to the dev folders, pin a world, verify the Content Log.

    python scripts/deploy_pack.py <project> --bump [--mint-uuids] [--pin-world <world dir>] [--dry-run]
    python scripts/deploy_pack.py <project> --verify-log [--log <ContentLog.txt>]

Exit code 0 = every requested step passed; 1 = refused or failed (an unbumped build, a missing banner, ...)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from bedrock_forge_2 import deploy, os_profile  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="project folder name under FORGE2_PROJECTS (or a path)")
    ap.add_argument("--bump", action="store_true", help="bump the patch version of BP and RP before deploying")
    ap.add_argument("--mint-uuids", action="store_true", help="with --bump: also mint a fresh BP/RP UUID pair")
    ap.add_argument("--no-deploy", action="store_true", help="skip the dev-folder deploy")
    ap.add_argument("--pin-world", type=Path, default=None, help="world folder whose world_behavior_packs.json / world_resource_packs.json to re-pin")
    ap.add_argument("--dry-run", action="store_true", help="print the deploy and pin plan without writing")
    ap.add_argument("--verify-log", action="store_true", help="verify the newest ContentLog against the project manifest")
    ap.add_argument("--log", type=Path, default=None)
    a = ap.parse_args(argv)
    root = Path(a.project)
    if not root.is_dir():
        root = os_profile.detect().projects_root / a.project
    if not root.is_dir():
        print(json.dumps({"ok": False, "error": f"project not found: {a.project}"}))
        return 1
    out = {}
    try:
        if a.bump:
            out["bump"] = deploy.bump_and_mint(root, mint_uuids=a.mint_uuids) if not a.dry_run else {"dry_run": True, "current": deploy.pair_of(root)}
        if not a.no_deploy and not a.verify_log:
            out["deploy"] = deploy.deploy_project(root, dry_run=a.dry_run)
        if a.pin_world is not None:
            out["pin_world"] = deploy.pin_world(a.pin_world, root, dry_run=a.dry_run)
        if a.verify_log:
            out["verify_log"] = deploy.verify_log(root, a.log)
    except deploy.DeployError as e:
        out["ok"] = False
        out["error"] = str(e)
        print(json.dumps(out, indent=2))
        return 1
    ok = out.get("verify_log", {}).get("ok", True)
    out["ok"] = ok
    print(json.dumps(out, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
