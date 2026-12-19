"""Tests for tools/mining_mech_molang_fix_proposal.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import mining_mech_molang_fix_proposal as mm  # noqa: E402


def _make_sample_addon(root: Path) -> None:
    rc_dir = root / "pack_RP" / "render_controllers"
    ent_dir = root / "pack_RP" / "entity"
    rc_dir.mkdir(parents=True, exist_ok=True)
    ent_dir.mkdir(parents=True, exist_ok=True)
    (rc_dir / "mining_mech.render_controllers.json").write_text(
        json.dumps(
            {
                "format_version": "1.8.0",
                "render_controllers": {
                    "controller.render.airship_mining_mech": {
                        "geometry": "Geometry.default",
                        "materials": [{"canopy": "Material.glass"}, {"*": "Material.default"}],
                        "part_visibility": [{"canopy": "!v.is_first_person"}],
                        "textures": ["Texture.default"],
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (ent_dir / "mining_mech.entity.json").write_text(
        json.dumps(
            {
                "format_version": "1.10.0",
                "minecraft:client_entity": {
                    "description": {
                        "identifier": "airship:mining_mech",
                        "render_controllers": ["controller.render.airship_mining_mech"],
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_mining_mech_fix_proposal_pinpoints_and_verifies_readonly(tmp_path: Path):
    addon = tmp_path / "addon"
    out_dir = tmp_path / "out"
    _make_sample_addon(addon)
    before_rc = (addon / mm.TARGET_RC_REL).read_text(encoding="utf-8")

    prop = mm.build_proposal(addon_root=addon, out_dir=out_dir)

    assert prop["entity_initializes_is_first_person"] is False
    assert prop["expression_before"] == "!v.is_first_person"
    assert prop["expression_after"] == "!(c.is_first_person ?? 0.0)"
    assert prop["verified_rc_molang_findings_after"] == 0
    assert '-          "!v.is_first_person"' in prop["unified_diff"] or '-          "canopy": "!v.is_first_person"' in prop["unified_diff"]
    assert '!(c.is_first_person ?? 0.0)' in prop["unified_diff"]

    # Source add-on is never mutated
    assert (addon / mm.TARGET_RC_REL).read_text(encoding="utf-8") == before_rc
    assert (out_dir / "mining_mech_molang_fix_proposal.json").is_file()
    assert (out_dir / "mining_mech_molang_fix_proposal.diff").is_file()
    assert (out_dir / "mining_mech_molang_fix_proposal.md").is_file()
