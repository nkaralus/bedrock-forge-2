#!/usr/bin/env python3
"""Read-Only Diagnosis & Minimal Verified Fix Proposal for Mining Mech ContentLog Warnings.

Never modifies the target add-on (`C:\\Users\\Nkara\\air-ship-mincraft-addon`).
Writes `.forge2/mining_mech_molang_fix_proposal.{json,diff,md}` inside `bedrock-forge-2`.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import rig_audit_alpha as ra  # noqa: E402

SCHEMA_VERSION = "mining_mech_molang_fix_proposal/v1"
DEFAULT_ADDON_ROOT = Path(r"C:\Users\Nkara\air-ship-mincraft-addon")
DEFAULT_OUT_DIR = _REPO_ROOT / ".forge2"

TARGET_RC_REL = "pack_RP/render_controllers/mining_mech.render_controllers.json"
TARGET_ENTITY_REL = "pack_RP/entity/mining_mech.entity.json"
BAD_EXPR = "!v.is_first_person"
FIXED_EXPR = "!(c.is_first_person ?? 0.0)"


def build_proposal(
    addon_root: Path = DEFAULT_ADDON_ROOT,
    out_dir: Optional[Path] = DEFAULT_OUT_DIR,
) -> Dict[str, Any]:
    rc_path = addon_root / TARGET_RC_REL
    entity_path = addon_root / TARGET_ENTITY_REL
    if not rc_path.is_file():
        raise FileNotFoundError(f"Render controller not found: {rc_path}")

    old_text = rc_path.read_text(encoding="utf-8")
    rc_doc = json.loads(old_text)
    ctrls = rc_doc.get("render_controllers", {})
    ctrl_name = "controller.render.airship_mining_mech"
    ctrl = ctrls.get(ctrl_name, {})

    entity_has_init = False
    if entity_path.is_file():
        ent_doc = json.loads(entity_path.read_text(encoding="utf-8"))
        scripts = ent_doc.get("minecraft:client_entity", {}).get("description", {}).get("scripts", {})
        init_exprs = scripts.get("initialize") or []
        entity_has_init = any("is_first_person" in str(e) for e in init_exprs)

    found_bad = BAD_EXPR in old_text
    if not found_bad:
        raise ValueError(f"Expected expression {BAD_EXPR!r} not found in {rc_path}")

    new_text = old_text.replace(f'"{BAD_EXPR}"', f'"{FIXED_EXPR}"', 1)
    diff_text = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{TARGET_RC_REL}",
            tofile=f"b/{TARGET_RC_REL}",
        )
    )

    # Verify patched render controller in an ephemeral temp file with rig_audit_alpha
    with tempfile.TemporaryDirectory(prefix="forge2_mech_rc_verify_") as tmp:
        tmp_rc = Path(tmp) / "mining_mech.render_controllers.json"
        tmp_rc.write_text(new_text, encoding="utf-8")
        geo_path = addon_root / "pack_RP" / "models" / "entity" / "mining_mech.geo.json"
        if geo_path.is_file():
            audit = ra.audit_files(geo_path, render_controller_paths=[tmp_rc])
        else:
            # Fallback: validate render controller Molang syntax directly
            findings = []
            ra._audit_render_controllers_doc(json.loads(new_text), tmp_rc.name, findings)
            audit = {
                "status": "FAIL" if any(f["severity"] == "FAIL" for f in findings) else ("WARN" if findings else "CLEAN"),
                "summary": {"total_findings": len(findings)},
                "findings": findings,
            }

    rc_molang_findings = [
        f for f in audit.get("findings", [])
        if "MOLANG" in f.get("code", "") and "render_controllers" in f.get("file", "")
    ]

    proposal = {
        "schema": SCHEMA_VERSION,
        "read_only_source": str(addon_root),
        "target_file": TARGET_RC_REL,
        "controller": ctrl_name,
        "entity_initializes_is_first_person": entity_has_init,
        "contentlog_signature": (
            "[error]-render_controllers/mining_mech.render_controllers.json | "
            "controller.render.airship_mining_mech | partVisibility | !v.is_first_person | "
            "Error: unhandled request for unknown variable 'variable.is_first_person'"
        ),
        "root_cause": (
            "Bedrock render controllers evaluate `v.is_first_person` as a custom entity "
            "`variable.is_first_person`, which is neither a built-in Molang variable nor "
            "initialized in `mining_mech.entity.json` (`scripts.initialize`). Every rendered "
            "frame for every mining_mech logs an unknown-variable error."
        ),
        "expression_before": BAD_EXPR,
        "expression_after": FIXED_EXPR,
        "part_visibility_before": ctrl.get("part_visibility"),
        "verified_rc_molang_findings_after": len(rc_molang_findings),
        "unified_diff": diff_text,
    }

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "mining_mech_molang_fix_proposal.json").write_text(
            json.dumps(proposal, indent=2) + "\n", encoding="utf-8"
        )
        (out_dir / "mining_mech_molang_fix_proposal.diff").write_text(diff_text, encoding="utf-8")
        md = "\n".join([
            "# Mining Mech ContentLog Molang Fix Proposal",
            "",
            f"- **Target (read-only):** `{TARGET_RC_REL}`",
            f"- **Controller:** `{ctrl_name}` (`part_visibility`)",
            f"- **Entity `scripts.initialize` sets `v.is_first_person`:** `{entity_has_init}`",
            f"- **ContentLog error:** `{proposal['contentlog_signature']}`",
            f"- **Fix:** `{BAD_EXPR}` -> `{FIXED_EXPR}` (uses built-in Bedrock `context.is_first_person` with `?? 0.0` guard)",
            f"- **Verified RC Molang findings after patch:** `{len(rc_molang_findings)}`",
            "",
            "```diff",
            diff_text.rstrip("\n"),
            "```",
            "",
        ])
        (out_dir / "mining_mech_molang_fix_proposal.md").write_text(md, encoding="utf-8")

    return proposal


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate & verify Mining Mech render_controller Molang fix proposal.")
    parser.add_argument("--addon-root", type=Path, default=DEFAULT_ADDON_ROOT)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)
    prop = build_proposal(addon_root=args.addon_root, out_dir=args.out_dir)
    print(json.dumps({
        "schema": prop["schema"],
        "target_file": prop["target_file"],
        "expression_before": prop["expression_before"],
        "expression_after": prop["expression_after"],
        "entity_initializes_is_first_person": prop["entity_initializes_is_first_person"],
        "verified_rc_molang_findings_after": prop["verified_rc_molang_findings_after"],
    }, indent=2))
    return 0 if prop["verified_rc_molang_findings_after"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
