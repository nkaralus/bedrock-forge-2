"""R&D Step 1 contract tests: archetypes/parts, rotated-cube parity, turntable/held_pose, RAM/VRAM tripwire, telemetry."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from bedrock_forge_2 import geometry, mesh_compiler, server, telemetry_collector, worker_manager


def test_compile_geo_archetype_and_part(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("arch_demo")

    arch = json.loads(server.studio_build(
        "compile_geo_archetype",
        {"name": "scout", "archetype": "biped", "kind": "entity"},
        "arch_demo",
    ))
    assert arch["archetype"] == "biped"
    assert arch["file"] == "src/models/scout.geo.json"
    assert (tmp_path / "arch_demo" / "src" / "models" / "scout.geo.json").is_file()

    part = json.loads(server.studio_build(
        "compile_geo_part",
        {"model": "scout", "bone": "crest", "parent": "head", "origin": [-1.0, 28.0, -1.0], "size": [2.0, 3.0, 2.0], "pivot": [0.0, 28.0, 0.0]},
        "arch_demo",
    ))
    assert part["bone"] == "crest"
    assert part["cubes"] >= 7


def test_rotated_cube_parity_between_validate_and_render(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("rot_demo")
    # Rotated cube whose unrotated origin/size fits in visible_bounds=1.0 ([-8, 8]),
    # but when rotated 45 deg around Y its corners exceed [-8, 8] -> VIEWPORT_BOUNDS_CLIP.
    doc = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {
                "identifier": "geometry.rot_box",
                "texture_width": 64,
                "texture_height": 64,
                "visible_bounds_width": 1.0,
                "visible_bounds_height": 1.0,
                "visible_bounds_offset": [0.0, 0.5, 0.0],
            },
            "bones": [{
                "name": "body",
                "pivot": [0, 8, 0],
                "rotation": [0, 45, 0],
                "cubes": [{"origin": [-6, 2, -6], "size": [12, 12, 12], "uv": [1, 1]}],
            }],
        }],
    }
    assert geometry.inspect_viewport_bounds_clip(doc) is not None
    rb = mesh_compiler.clamp_render_box(doc)
    assert rb["clamped"] is True
    assert geometry.inspect_viewport_bounds_clip(doc) is None


def test_render_rig_views_turntable_and_held_pose(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("view_demo")
    server.studio_build("compile_geo_archetype", {"name": "hero", "archetype": "biped", "kind": "entity"}, "view_demo")

    tt4 = json.loads(server.render_rig_views("view_demo", "src/models/hero.geo.json", kind="entity", mode="turntable", frames=4))
    assert tt4["frames"] == 4
    assert tt4["elevation_deg"] == 25.0
    assert len(tt4["views"]) == 4
    assert tt4["som_legend"]
    assert (tmp_path / "view_demo" / tt4["sheet"]).is_file()

    tt8 = json.loads(server.render_rig_views("view_demo", "src/models/hero.geo.json", kind="entity", mode="turntable", frames=8))
    assert tt8["frames"] == 8 and len(tt8["views"]) == 8

    # First-person held_pose enforces z <= -2.5 eye-relief
    with pytest.raises(ValueError, match="EYE_RELIEF_VIOLATION"):
        server.render_rig_views("view_demo", "src/models/hero.geo.json", kind="entity", mode="held_pose", hand="main_hand", view="first_person")

    # A weapon positioned at z <= -2.5 passes first_person held_pose
    server.studio_build("compile_geo_part", {
        "model": "blade", "bone": "blade", "origin": [-1.0, 0.0, -10.0], "size": [2.0, 2.0, 6.0], "pivot": [0.0, 1.0, -7.0],
    }, "view_demo")
    hp = json.loads(server.render_rig_views("view_demo", "src/models/blade.geo.json", kind="entity", mode="held_pose", hand="off_hand", view="first_person"))
    assert hp["hand"] == "off_hand" and hp["view"] == "first_person" and hp["eye_relief_z_max"] <= -2.5
    assert (tmp_path / "view_demo" / hp["sheet"]).is_file()


def test_worker_manager_ram_vram_tripwire_and_zero_delta(tmp_path, monkeypatch):
    # Low RAM triggers RAM_TRIPWIRE
    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 2048)
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 0)
    with pytest.raises(worker_manager.ResourceTripwireError, match="RAM_TRIPWIRE"):
        worker_manager.check_preflight_resources("tkt-low-ram")

    # High active GPU process VRAM triggers VRAM_TRIPWIRE
    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 8192)
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 1024)
    with pytest.raises(worker_manager.ResourceTripwireError, match="VRAM_TRIPWIRE"):
        worker_manager.check_preflight_resources("tkt-high-vram")

    # Non-zero post-job VRAM delta raises VRAM_DELTA_NONZERO in finally
    gguf = tmp_path / "deepseek-r1-14b.gguf"
    gguf.write_bytes(b"GGUF")
    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 8192)
    vram_seq = iter([0, 0, 250])  # preflight=0, before=0, after=250
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: next(vram_seq))

    class _DummyProc:
        pid = 99999
        returncode = 0
        def poll(self):
            return 0
        def terminate(self):
            pass
        def wait(self, timeout=None):
            pass

    monkeypatch.setattr(worker_manager, "start_worker", lambda spec, port, llama_exe=None: _DummyProc())
    monkeypatch.setattr(worker_manager, "stop_worker", lambda port: None)
    with pytest.raises(worker_manager.ResourceTripwireError, match="VRAM_DELTA_NONZERO"):
        worker_manager.run_with_worker("reasoning", lambda url: "ok", models_dir=tmp_path)


def test_telemetry_reporter_and_forge_telemetry_ingest(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    server.project_init("tel_demo")

    log_rel = "telemetry/content.log"
    (tmp_path / "tel_demo" / "telemetry").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tel_demo" / log_rel).write_text(
        '[Scripting] [FORGE_TELEMETRY]{"v":1,"kind":"tick","tick":20,"tick_ms":1.2,"entities":14,"players":1}\n'
        '[Scripting] [FORGE_TELEMETRY]{"v":1,"kind":"friction","tick":40,"signal":"stuck","value":1,"player":"SecretPlayerName","uuid":"1234-5678"}\n',
        encoding="utf-8",
    )
    out = json.loads(server.studio_build(
        "collect_telemetry",
        {"source": log_rel, "emit_reporter": True},
        "tel_demo",
    ))
    assert out["frames"] == 2
    assert out["bus"]["subnet"] == "10.2.2.0/24"
    assert out["bus"]["node"] == "%TelemetryCollector"

    js_path = tmp_path / "tel_demo" / "BP" / "scripts" / "telemetry_reporter.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert "@minecraft/server" in js_text and "-beta" not in js_text
    assert "[FORGE_TELEMETRY]" in js_text
    assert "NOMINAL_TICK_MS = 50.0" in js_text
    assert "WALL_TICK_LAG_MS = 55.0" in js_text
    assert "SCRIPT_WARN_MS = 5.0" in js_text
    assert "wall_tick_ms: wallTickMs" in js_text
    assert "script_ms: scriptMs" in js_text
    assert "BACKOFF_MS" not in js_text

    frames_text = (tmp_path / "tel_demo" / "telemetry" / "frames.jsonl").read_text(encoding="utf-8")
    assert "SecretPlayerName" not in frames_text
    assert "1234-5678" not in frames_text

    from bedrock_forge_2 import telemetry_collector
    split_frame = telemetry_collector.normalize(
        {"v": 1, "kind": "tick", "tick": 60, "script_ms": 1.8, "wall_tick_ms": 50.2, "entities": 12}
    )
    assert split_frame == {"kind": "tick", "tick": 60, "ms": 1.8, "script_ms": 1.8, "wall_tick_ms": 50.2, "entities": 12}
