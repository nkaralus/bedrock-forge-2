from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_scr_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_scr_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_clean_pack_with_geo(root: Path) -> None:
    bp = root / "pack_BP"
    rp = root / "pack_RP"
    (bp / "scripts").mkdir(parents=True)
    (rp / "models" / "entity").mkdir(parents=True)
    (bp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "pack_icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "SC RP", "description": "Showcase RP", "uuid": "1111aaaa-1111-1111-1111-111111111111", "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "resources", "uuid": "2222bbbb-2222-2222-2222-222222222222", "version": [1, 0, 0]}],
    }), encoding="utf-8")
    (bp / "manifest.json").write_text(json.dumps({
        "format_version": 2,
        "header": {"name": "SC BP", "description": "Showcase BP", "uuid": "3333cccc-3333-3333-3333-333333333333", "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "data", "uuid": "4444dddd-4444-4444-4444-444444444444", "version": [1, 0, 0]}],
        "dependencies": [{"uuid": "1111aaaa-1111-1111-1111-111111111111", "version": [1, 0, 0]}],
    }), encoding="utf-8")
    (rp / "models" / "entity" / "hero.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.hero", "texture_width": 64, "texture_height": 64},
            "bones": [{"name": "body", "pivot": [0, 4, 0], "cubes": [{"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]}]}],
        }],
    }), encoding="utf-8")


def test_render_showcase_in_marketplace_bundle_and_chain_release(tmp_path: Path) -> None:
    rg = _load_script("release_gate")
    bmb = _load_script("build_marketplace_bundle")
    re_mod = _load_script("resolve_escalations")

    proj = tmp_path / "hero_addon"
    _make_clean_pack_with_geo(proj)
    # Add a detached pivot escalation that solver_only will fix
    (proj / "pack_RP" / "models" / "entity" / "hero.geo.json").write_text(json.dumps({
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.hero", "texture_width": 128, "texture_height": 128},
            "bones": [
                {"name": "body", "pivot": [0, 4, 0], "cubes": [{"origin": [-4, 0, -4], "size": [8, 8, 8], "uv": [0, 0]}]},
                {"name": "crest", "parent": "body", "pivot": [0, 25, 0], "cubes": [{"origin": [-1, 8, -1], "size": [2, 2, 2], "uv": [64, 0]}]},
            ],
        }],
    }, indent=2) + "\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(proj), check=True, capture_output=True)

    (proj / "patches").mkdir(parents=True, exist_ok=True)
    esc_file = proj / "patches" / "hero_esc.json"
    esc_file.write_text(json.dumps({
        "addon": "hero_addon",
        "escalations": [{"code": "PIVOT_SOCKET_DETACH", "target_file": "pack_RP/models/entity/hero.geo.json"}],
    }), encoding="utf-8")

    dbp = tmp_path / "rag2.sqlite"
    mpath = tmp_path / "release_manifest.json"
    out_root = proj / "dist"

    # Resolve + chain release -> stamps + builds showcase bundle!
    # First stamp? No, chain_release runs release_gate -> build_marketplace_bundle(render_showcase=True)!
    res = re_mod.resolve_addon_escalations(
        proj,
        escalations_file=esc_file,
        solver_only=True,
        dry_run=False,
        db_path=dbp,
        chain_release=True,
        release_manifest_path=mpath,
        bundle_out_root=out_root,
    )
    assert res["ok"] is True
    assert res["resolved"] == 1
    assert res["chained_release"]["release_gate"]["ok"] is True
    mb = res["chained_release"]["marketplace_bundle"]
    assert mb["ok"] is True
    bdir = Path(mb["bundle_dir"])
    media = json.loads((bdir / "MEDIA_CHECKLIST.json").read_text(encoding="utf-8"))
    assert media["missing_items"] == []
    assert media["showcase_renders_found"] >= 1
    assert "showcase/" in (bdir / "SHA256SUMS.txt").read_text(encoding="utf-8")
