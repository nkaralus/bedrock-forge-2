"""Auto-generated crystallized regression tests (scripts/crystallize_tests.py). Do not edit manually."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from bedrock_forge_2 import addon_rules, wal_bridge


def _load_ih():
    p = Path(__file__).resolve().parent.parent / "scripts" / "issue_hunter.py"
    spec = importlib.util.spec_from_file_location("_cr_ih", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_cr_ih"] = mod
    spec.loader.exec_module(mod)
    return mod


def _setup_pack(root: Path, rel: str, doc: dict) -> None:
    (root / "pack_BP").mkdir(parents=True, exist_ok=True)
    (root / "pack_RP").mkdir(parents=True, exist_ok=True)
    (root / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-cr", "version": [1, 0, 0]}}), encoding="utf-8")
    (root / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-cr", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-cr", "version": [1, 0, 0]}]}), encoding="utf-8")
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

def test_crystallized_path_invention_trap_and_addon_rule_violation(tmp_path: Path) -> None:
    import pytest
    addon = tmp_path / "my_addon"
    (addon / "patches").mkdir(parents=True)
    (addon / "dist").mkdir(parents=True)
    (addon / "FORGE_RULES.json").write_text(json.dumps({
        "patches_dir": "patches",
        "dist_dir": "dist",
        "forbidden_overrides": ["pack_RP/textures/blocks/stone.png"],
    }), encoding="utf-8")
    with pytest.raises(addon_rules.PathInventionTrap, match="PATH_INVENTION_TRAP"):
        addon_rules.resolve_patches_dir(addon, tmp_path / "outside_patches")
    with pytest.raises(addon_rules.PathInventionTrap, match="PATH_INVENTION_TRAP"):
        addon_rules.resolve_dist_dir(addon, tmp_path / "outside_dist")
    errs = addon_rules.check_rulebook_overrides(addon, ["pack_RP/textures/blocks/stone.png"])
    assert errs and "ADDON_RULE_VIOLATION" in errs[0]
    assert addon_rules.check_rulebook_overrides(addon, ["pack_RP/textures/blocks/xero_light/stone.png"]) == []
