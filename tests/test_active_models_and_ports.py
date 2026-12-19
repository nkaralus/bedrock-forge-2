"""Fixed port map (:8080 heavy / :8081 vision / :8082 router) and active_models.json-driven coder/vision resolution."""
import json
from pathlib import Path

import pytest

from bedrock_forge_2 import forge_bus, worker_manager as wm


def _gguf(path: Path, size: int = 2048) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    return path


def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: dict) -> Path:
    reg = tmp_path / "active_models.json"
    reg.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("FORGE2_ACTIVE_MODELS", str(reg))
    return reg


def _inventory(tmp_path: Path) -> dict:
    inv_dir = tmp_path / "inv"
    _gguf(inv_dir / "Qwen_Qwen3-8B-Q4_K_M.gguf")
    _gguf(inv_dir / "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf")
    _gguf(inv_dir / "g" / "google_gemma-4-E2B-it-Q4_K_M.gguf")
    _gguf(inv_dir / "g" / "mmproj-google_gemma.gguf", 512)
    return wm.discover_models(inv_dir)


def test_port_map_is_fixed_and_coder_is_not_the_router_port() -> None:
    assert wm.ROLE_PORTS == {"coder": 8080, "reasoning": 8080, "vision": 8081, "router": 8082}


def test_roles_resolve_to_8080_8081_8082(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    qwen = _gguf(tmp_path / "m" / "qwen-forge-v1-Q4_K_M.gguf")
    gem = _gguf(tmp_path / "m" / "gemma4-inspector-v1-Q8_0.gguf")
    mm = _gguf(tmp_path / "m" / "mmproj-gemma4-inspector-v1-f16.gguf", 512)
    _registry(tmp_path, monkeypatch, {"qwen": {"gguf": [str(qwen)], "promoted": True},
                                      "gemma_inspector": {"gguf": [str(gem), str(mm)], "promoted": True}})
    inv = _inventory(tmp_path)
    c, cp = wm.match_model("coder", inv)
    v, vp = wm.match_model("vision", inv)
    r, rp = wm.match_model("router", inv)
    d, dp = wm.match_model("reasoning", inv)
    assert (cp, vp, rp, dp) == (8080, 8081, 8082, 8080)
    assert c.path == qwen and v.path == gem and v.mmproj == mm
    assert r.name.startswith("Qwen") and d.name.startswith("DeepSeek")      # unpromoted roles keep the deterministic scan


def test_active_models_beats_a_newer_smaller_prev_gguf_in_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    promoted = _gguf(tmp_path / "gguf" / "qwen-forge-v1" / "qwen-forge-v1-Q4_K_M.gguf", 8192)
    inv_dir = tmp_path / "inv"
    prev = _gguf(inv_dir / "qwen-forge-v1-prev" / "qwen-forge-v1-prev-Q4_K_M.gguf", 1024)   # newer + smaller: the old glob's pick
    _registry(tmp_path, monkeypatch, {"qwen": {"gguf": [str(promoted)], "promoted": True}})
    inv = wm.discover_models(inv_dir)
    assert prev.stem in inv
    spec, port = wm.match_model("coder", inv)
    assert spec.path == promoted and port == 8080
    # even with an empty inventory the promoted entry resolves (it does not depend on discovery)
    assert wm.match_model("coder", {})[0].path == promoted


def test_vision_rejects_a_gguf_without_mmproj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gem = _gguf(tmp_path / "m" / "gemma4-inspector-v1-Q8_0.gguf")
    _registry(tmp_path, monkeypatch, {"gemma_inspector": {"gguf": [str(gem)], "promoted": True}})
    with pytest.raises(wm.PromotedModelError, match="mmproj"):
        wm.match_model("vision", {})
    spec, port = wm.match_model("vision", {}, allow_text_only_vision=True)      # explicit opt-in only
    assert spec.path == gem and spec.mmproj is None and port == 8081
    # unpromoted inventory fallback: a gemma without an mmproj is skipped too
    _registry(tmp_path, monkeypatch, {})
    text_only = {"google_gemma-4-E2B-it-Q4_K_M": wm.ModelSpec("google_gemma-4-E2B-it-Q4_K_M", gem, None, 1)}
    with pytest.raises(ValueError, match="mmproj"):
        wm.match_model("vision", text_only)
    assert wm.match_model("vision", text_only, allow_text_only_vision=True)[1] == 8081


def test_missing_promoted_gguf_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fallback = _gguf(tmp_path / "inv" / "Qwen_Qwen3-8B-Q4_K_M.gguf")
    _registry(tmp_path, monkeypatch, {"qwen": {"gguf": [str(tmp_path / "gone" / "qwen-forge-v1-Q4_K_M.gguf")], "promoted": True}})
    inv = wm.discover_models(tmp_path / "inv")
    assert fallback.stem in inv
    with pytest.raises(wm.PromotedModelError, match="missing"):
        wm.match_model("coder", inv)                                            # no silent fall back to the inventory
    _registry(tmp_path, monkeypatch, {"gemma_inspector": {"gguf": [str(_gguf(tmp_path / "ok.gguf")), str(tmp_path / "mmproj-gone.gguf")], "promoted": True}})
    with pytest.raises(wm.PromotedModelError, match="missing"):
        wm.match_model("vision", inv)


def test_unreadable_or_missing_explicit_registry_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg = tmp_path / "active_models.json"
    reg.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("FORGE2_ACTIVE_MODELS", str(reg))
    with pytest.raises(wm.PromotedModelError, match="unreadable"):
        wm.match_model("coder", {})
    monkeypatch.setenv("FORGE2_ACTIVE_MODELS", str(tmp_path / "nope.json"))
    with pytest.raises(wm.PromotedModelError, match="not found"):
        wm.match_model("coder", {})


def test_unpromoted_entry_is_ignored_and_scan_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    q = _gguf(tmp_path / "qwen-forge-v1-Q4_K_M.gguf")
    _registry(tmp_path, monkeypatch, {"qwen": {"gguf": [str(q)], "promoted": False}})
    spec, port = wm.match_model("coder", _inventory(tmp_path))
    assert spec.name.startswith("DeepSeek") and port == 8080


def test_bus_tag_follows_the_loaded_model_and_router_is_not_evicted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    qwen = _gguf(tmp_path / "m" / "qwen-forge-v1-Q4_K_M.gguf")
    _registry(tmp_path, monkeypatch, {"qwen": {"gguf": [str(qwen)], "promoted": True}})
    assert wm.bus_worker_tag(wm.match_model("coder", {})[0]) == "%QwenForgeV1Q4KM"
    stopped_sets: list = []
    acquired: list = []
    monkeypatch.setattr(wm, "stop_other_workers", lambda ports=wm.WORKER_PORTS, keep_port=None: stopped_sets.append(tuple(ports)) or [])
    monkeypatch.setattr(wm, "start_worker", lambda spec, port, **k: None)
    monkeypatch.setattr(wm, "stop_worker", lambda port: None)
    monkeypatch.setattr(wm, "_probe_health", lambda port, timeout=1.0: False)
    monkeypatch.setattr(wm, "try_acquire_heavy_job", lambda job_id, **k: acquired.append((job_id, k)) or {"status": "ACQUIRED"})
    monkeypatch.setattr(wm, "release_heavy_job", lambda job_id: None)
    monkeypatch.setattr(wm, "active_gpu_process_vram_mb", lambda: 0)
    assert wm.run_with_worker("coder", lambda url: url) == "http://127.0.0.1:8080"
    assert stopped_sets[-1] == (8080, 8081)                                     # :8082 never in the eviction set for coder
    assert acquired[-1][0].startswith("%QwenForgeV1Q4KM:8080:")
    assert "%QwenForgeV1Q4KM" in forge_bus.FORGE_BUS.workers


def test_register_worker_rejects_bad_tags() -> None:
    with pytest.raises(ValueError):
        forge_bus.FORGE_BUS.register_worker("no_percent")
    with pytest.raises(ValueError):
        forge_bus.FORGE_BUS.register_worker("%lowercase_first")
    with pytest.raises(ValueError):
        forge_bus.FORGE_BUS.acquire_worker("%never_registered")
