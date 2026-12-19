import copy
import json

import pytest

BLOCK = {"format_version": "1.12.0", "minecraft:geometry": [{
    "description": {"identifier": "geometry.test_block", "texture_width": 128, "texture_height": 128},
    "bones": [{"name": "body", "pivot": [0, 0, 0], "cubes":
               [{"origin": [-8, 0, -8], "size": [16, 8, 16], "uv": [0, 0]}] +
               [{"origin": [-8 + 3 * i, 8, -8], "size": [3, 4, 3], "uv": [64, 8 * i]} for i in range(5)]}]}]}


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory, monkeypatch):
    """ai_usage.jsonl and every other home file stay inside a temp dir for ALL tests."""
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path_factory.mktemp("home")))
    # package_pack dev-deploys into com.mojang: keep every test away from the real Minecraft folders
    com = tmp_path_factory.mktemp("com_mojang")
    monkeypatch.setenv("FORGE2_COM_MOJANG", str(com))
    # worker_manager reads mule-protocol's active_models.json: tests never see the real registry (an empty one = nothing promoted)
    reg = tmp_path_factory.mktemp("active_models") / "active_models.json"
    reg.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FORGE2_ACTIVE_MODELS", str(reg))


@pytest.fixture
def block():
    return copy.deepcopy(BLOCK)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path / "home"))  # keep ai_usage.jsonl out of the real home
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("FORGE2_RAG2_URL", "http://127.0.0.1:1")
    return tmp_path


@pytest.fixture
def project(env, block):
    from bedrock_forge_2 import server
    server.project_init("demo_ship")
    root = env / "projects" / "demo_ship"
    (root / "src" / "models" / "ship.geo.json").write_text(json.dumps(block))
    return root
