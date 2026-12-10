import json
import urllib.request
from pathlib import Path

import pytest

from bedrock_forge_2 import server, worker_manager


def test_forge_guide_injects_rag2_and_shuts_down_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_rag2(rag2_url: str, query: str, domain: str, limit: int = 3):
        return [{"id": f"{domain}:1", "title": "test_pattern", "when_to_use": "always", "do_not_use": "never"}]

    def fake_run_with_worker(role_or_model: str, fn, keep_alive: bool = False, **kwargs):
        calls.append(f"start:{role_or_model}")
        try:
            return fn("http://127.0.0.1:8080")
        finally:
            calls.append(f"stop:{role_or_model}")

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return json.dumps({"choices": [{"message": {"content": "1. Call model_validate\n2. Call render_rig_views"}}]}).encode()

    monkeypatch.setattr(server, "_rag2_search", fake_rag2)
    monkeypatch.setattr(worker_manager, "run_with_worker", fake_run_with_worker)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=120: FakeResp())

    raw = server.forge_guide(task="build a steampunk compass", repo_path="skyforge_core", model_role="coder")
    data = json.loads(raw)

    assert data["model_role"] == "coder"
    assert len(data["patterns"]) == 1
    assert len(data["contracts"]) == 1
    assert "model_validate" in data["guidance"]
    assert calls[0] == "start:coder" and calls[-1] == "stop:coder"
    assert [c.split(":")[0] for c in calls].count("start") == [c.split(":")[0] for c in calls].count("stop")
    assert data["briefing"]["tokens"] <= 1500 and "drafted_specs" in data
