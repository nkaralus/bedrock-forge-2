import json
import urllib.request
from pathlib import Path

import pytest

from bedrock_forge_2 import distill_usage, server, usage_log, worker_manager
from bedrock_forge_2.bus import Rejected


def test_usage_logging_on_pass_and_reject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    monkeypatch.setenv("FORGE2_PROJECTS", str(tmp_path / "projects"))

    server.project_init("demo_pack", "Demo Pack")
    with pytest.raises(Rejected):
        server.model_validate("demo_pack", "../escape.json")

    log_file = tmp_path / "logs" / "ai_usage.jsonl"
    assert log_file.is_file()
    rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) >= 2
    assert rows[-2]["tool"] == "project_init" and rows[-2]["ok"] is True
    assert rows[-1]["tool"] == "model_validate" and rows[-1]["ok"] is False
    assert rows[-1]["gate_code"] in ("GI_2", "GI_3", "H_PATH")

    status = json.loads(server.forge_status())
    assert status["recent_usage_summary"]["total"] >= 2
    assert status["recent_usage_summary"]["failed"] >= 1


def test_forge_guide_reads_usage_and_stages_to_review_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    usage_log.append_event("model_validate", False, 12.5, "demo_pack", "GI_3", "PATH_TRAVERSAL")
    usage_log.append_event("model_validate", False, 10.0, "demo_pack", "GI_3", "PATH_TRAVERSAL")

    posted: list[dict] = []

    class FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return self._payload

    def fake_urlopen(req, timeout=120):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url.endswith("/api/rag2/write"):
            posted.append(json.loads(req.data.decode("utf-8")))
            return FakeResp(b'{"ok": true}')
        return FakeResp(json.dumps({"choices": [{"message": {"content": "Fix path traversal."}}]}).encode())

    monkeypatch.setattr(server, "_rag2_search", lambda *a, **kw: [])
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, **kw: fn("http://127.0.0.1:8080"))
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    out = json.loads(server.forge_guide(task="validate model", stage_lessons=True))
    assert out["recent_usage_summary"]["repeated_rejections"]["GI_3"] == 2
    assert out["staged_lessons"]["staged"] == ["model_validate:GI_3"]
    assert len(posted) == 1
    assert posted[0]["domain"] == "review_staging"
    assert set(out["distilled_traps"]) == {"candidates", "staged", "errors"}   # wrap-up hook always runs
