"""Unit tests for scripts/verify_content_log.py (Phase 2.6 deterministic ContentLog parser)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_content_log.py"
_SPEC = importlib.util.spec_from_file_location("verify_content_log", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
_VCL = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VCL)


def test_groups_by_pack_and_ignores_telemetry(tmp_path: Path) -> None:
    log = tmp_path / "ContentLog_test.txt"
    log.write_text(
        "\n".join([
            "17:05:59[Animation][error]-%APPDATA%/Minecraft Bedrock/Users/Shared/games/com.mojang/development_resource_packs/fluid_combat_rp/animation_controllers/fluid_combat.animation_controllers.json | states | idle | animations | Required child  not found",
            "17:05:59[Molang][error]-fluid_combat:reactive_bow | controller.render.bow | Geometries | friendly name 'geometry.bow_pulling_0' not found",
            "17:06:01[PBR][warning]-%APPDATA%/Minecraft Bedrock/Users/Shared/games/com.mojang/development_resource_packs/other_rp/textures/blocks/stone.texture_set.json | both normal and heightmap specified",
            "17:06:07[Scripting][warning]-FORGE_TEL {\"v\":1,\"kind\":\"tick\",\"tick\":13495,\"ms\":50.12}",
            "17:06:08[Scripting][error]-%APPDATA%/Minecraft Bedrock/Users/Shared/games/com.mojang/development_behavior_packs/forge_sentinel_bp/scripts/main.js | TypeError: cannot read property 'x' of undefined",
        ]) + "\n",
        encoding="utf-8",
    )

    res = _VCL.analyze_content_log(log)
    assert res["total_errors"] == 3
    assert res["total_warnings"] == 1
    assert res["ok"] is False

    # fluid_combat_rp and fluid_combat stay isolated from forge_sentinel_bp
    assert "fluid_combat_rp" in res["by_pack"]
    assert res["by_pack"]["fluid_combat_rp"]["errors"] == 1
    assert "fluid_combat" in res["by_pack"]
    assert res["by_pack"]["fluid_combat"]["identifiers"] == ["fluid_combat:reactive_bow"]
    assert res["by_pack"]["other_rp"]["warnings"] == 1
    assert res["by_pack"]["forge_sentinel_bp"]["errors"] == 1

    # Telemetry warning lines are not misclassified as script warnings
    assert res["by_pack"]["forge_sentinel_bp"]["warnings"] == 0
    assert len(res["auto_tickets"]) == 4
