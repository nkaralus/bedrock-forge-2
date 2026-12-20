"""review_staging trap harness-package_pack-tool-handler: a banned id (minecraft:rooted_dirt) must fail package_pack's preflight early,
without relying on the opt-in Vibrant Visuals gate. CPU only."""
from __future__ import annotations

from pathlib import Path

from bedrock_forge_2 import preflight


def _pack_with_banned_script(root: Path) -> None:
    (root / "RP").mkdir(parents=True)
    (root / "RP" / "manifest.json").write_text('{"format_version": 2, "header": {"min_engine_version": [1, 21, 90]}}', encoding="utf-8")
    (root / "RP" / "scripts").mkdir()
    (root / "RP" / "scripts" / "hull_capture.js").write_text("const dirt = 'minecraft:rooted_dirt';\n", encoding="utf-8")


def test_rooted_dirt_in_a_script_fails_first_and_without_vibrant_opt_in(tmp_path: Path) -> None:
    _pack_with_banned_script(tmp_path)
    assert preflight.check_vibrant_visuals(tmp_path) == []          # not opted in: the old gate never looked
    errs = preflight.run_preflight(tmp_path)
    assert errs, "the banned id must fail preflight"
    assert errs[0].startswith("banned_ids: RP:") and "hull_capture.js" in errs[0] and "'minecraft:rooted_dirt'" in errs[0], errs[0]
    assert not any(e.startswith("vibrant_visuals:") and "banned id" in e for e in errs), "no duplicate report from the late gate"


def test_clean_pack_has_no_banned_id_errors(tmp_path: Path) -> None:
    _pack_with_banned_script(tmp_path)
    (tmp_path / "RP" / "scripts" / "hull_capture.js").write_text("const dirt = 'minecraft:dirt';\n", encoding="utf-8")
    assert preflight.check_banned_ids(tmp_path) == []
