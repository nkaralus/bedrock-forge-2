import re
from pathlib import Path

import pytest

from bedrock_forge_2 import fences, os_profile
from bedrock_forge_2.bus import Bus, Rejected

SRC = Path(__file__).resolve().parents[1] / "src"


def test_no_hardcoded_drives_or_user_names_in_source():
    bad = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/](?![\\/])|Users[\\/]|Nkara", re.I)
    hits = [f.name for f in SRC.rglob("*.py") if bad.search(f.read_text(encoding="utf-8"))]
    assert hits == []


def test_os_profile_resolves_from_env_only(tmp_path):
    p = os_profile.detect({"FORGE2_HOME": str(tmp_path), "FORGE2_COM_MOJANG": str(tmp_path / "cm")})
    assert p.projects_root == tmp_path / "forge2_projects" and p.com_mojang == tmp_path / "cm"
    assert os_profile.detect({"FORGE2_HOME": str(tmp_path)}).com_mojang is None


def test_frame_is_single_line_ascii_mule_valid():
    f = Bus().frame("project_init", "%ProjectRoot")
    assert "\n" not in f.raw and f.raw.isascii() and f.block["subnet"] == "10.2.2.0/24"
    assert f.block["frame_id"].startswith("0x")


def test_bus_rejects_bad_node_traversal_and_rolls_back(tmp_path):
    b = Bus()
    with pytest.raises(Rejected):
        b.frame("x_op", "%Missing")
    with pytest.raises(Rejected):
        b.frame("Bad-Op", "%ProjectRoot")
    f = b.frame("project_init", "%ProjectRoot")
    with pytest.raises(Rejected) as e:
        b.run(f, handler=lambda: 1, paths=("../x",), fs_op="write", fs_root=tmp_path)
    assert e.value.stage.startswith("GI_")
    hit = []
    with pytest.raises(ValueError):
        b.run(b.frame("env_probe", "%EnvProbe"), handler=lambda: 1,
              verify=lambda r: (_ for _ in ()).throw(ValueError("no")), rollback=lambda: hit.append(1))
    assert hit == [1]


def test_fence_blocks_player_override_everywhere():
    with pytest.raises(fences.FenceViolation):
        fences.check_write("BP/entities/player.json", "{}")
    with pytest.raises(fences.FenceViolation):
        fences.check_write("BP/entities/hero.json",
                           '{"minecraft:entity": {"description": {"identifier": "minecraft:player"}}}')
    fences.check_write("BP/entities/hero.json", '{"minecraft:entity": {"description": {"identifier": "demo:hero"}}}')
    with pytest.raises(Exception):
        fences.check_write("../escape.json", "{}")
