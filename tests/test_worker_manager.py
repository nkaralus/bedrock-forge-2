from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bedrock_forge_2 import worker_manager


def test_discover_models_pairs_mmproj(tmp_path: Path) -> None:
    gemma_dir = tmp_path / "gemma"
    gemma_dir.mkdir()
    gemma = gemma_dir / "google_gemma-4-E2B-it-Q4_K_M.gguf"
    mmproj = gemma_dir / "mmproj-google_gemma-4-E2B-it-f16.gguf"
    gemma.write_bytes(b"0" * 1024 * 1024)
    mmproj.write_bytes(b"0" * 1024)

    ds_dir = tmp_path / "deepseek"
    ds_dir.mkdir()
    ds = ds_dir / "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf"
    ds.write_bytes(b"0" * 1024 * 1024)

    inv = worker_manager.discover_models(tmp_path)
    assert "google_gemma-4-E2B-it-Q4_K_M" in inv
    assert "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M" in inv
    assert "mmproj-google_gemma-4-E2B-it-f16" not in inv
    assert inv["google_gemma-4-E2B-it-Q4_K_M"].mmproj == mmproj

    spec_v, port_v = worker_manager.match_model("vision", inv)
    assert spec_v.path == gemma
    assert port_v == 8081

    spec_r, port_r = worker_manager.match_model("reasoning", inv)
    assert spec_r.path == ds
    assert port_r == 8080


def test_run_with_worker_swaps_and_stops_in_finally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gemma = tmp_path / "google_gemma-4-E2B-it-Q4_K_M.gguf"
    gemma.write_bytes(b"0" * 1024)
    (tmp_path / "mmproj-google_gemma-4-E2B-it-f16.gguf").write_bytes(b"0" * 512)   # vision requires its mmproj

    old_proc = MagicMock()
    old_proc.poll.return_value = None
    worker_manager._ACTIVE_PROCS.clear()
    worker_manager._ACTIVE_PROCS[8080] = old_proc

    started_ports: list[int] = []
    stopped_ports: list[int] = []

    def fake_start(spec: worker_manager.ModelSpec, port: int, llama_exe=None, wait_timeout: float = 60.0):
        started_ports.append(port)
        proc = MagicMock()
        proc.poll.return_value = None
        worker_manager._ACTIVE_PROCS[port] = proc
        return proc

    orig_stop = worker_manager.stop_worker

    def spy_stop(port: int) -> None:
        stopped_ports.append(port)
        orig_stop(port)

    monkeypatch.setattr(worker_manager, "start_worker", fake_start)
    monkeypatch.setattr(worker_manager, "stop_worker", spy_stop)
    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 8192)
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 0)

    def boom(url: str) -> None:
        assert url == "http://127.0.0.1:8081"
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        worker_manager.run_with_worker("vision", boom, models_dir=tmp_path)

    assert old_proc.terminate.called
    assert started_ports == [8081]
    assert 8080 in stopped_ports
    assert 8081 in stopped_ports
    assert worker_manager._ACTIVE_PROCS == {}
