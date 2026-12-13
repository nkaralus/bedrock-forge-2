"""Tests for Tier 1 Forge Scrapyard intake, CLI recorder, and Pure Steel MCP injection."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from bedrock_forge_2 import bus, scrapyard, server


def _read_scrapyard(home: Path) -> list[dict]:
    tdir = home / ".bedrock-forge-2" / "trajectories"
    rows = []
    for p in sorted(tdir.glob("scrapyard_*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def test_ai_family_fail_closed() -> None:
    with pytest.raises(RuntimeError, match="BEDROCK_FORGE_AI_FAMILY"):
        scrapyard.resolve_ai_family({}, fail_closed=True)
    assert scrapyard.resolve_ai_family({"BEDROCK_FORGE_AI_FAMILY": "antigravity"}, fail_closed=True) == "antigravity"


def test_bus_commit_and_rollback_write_unhashed_scrapyard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    b = bus.Bus()

    # PASS commit
    frame_ok = b.frame("env_probe", "%EnvProbe")
    tok = scrapyard.SCRAPYARD_ARGS.set({"project": "demo", "nested": {"x": 42}})
    try:
        b.run(frame_ok, handler=lambda: {"ok": True})
    finally:
        scrapyard.SCRAPYARD_ARGS.reset(tok)

    # ROLLBACK on handler failure
    frame_fail = b.frame("env_probe", "%EnvProbe")
    rolled = []
    with pytest.raises(RuntimeError, match="boom"):
        b.run(
            frame_fail,
            handler=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
            rollback=lambda: rolled.append(True),
        )
    assert rolled == [True]

    rows = _read_scrapyard(tmp_path)
    assert len(rows) >= 2
    assert rows[-2]["outcome"] == "PASS"
    assert rows[-2]["ai_family"] == "antigravity"
    assert rows[-2]["full_args"] == {"project": "demo", "nested": {"x": 42}}
    assert rows[-1]["outcome"] == "ROLLBACK"
    assert rows[-1]["error_code"] == "HANDLER"
    assert "boom" in rows[-1]["error_detail"]


def test_record_cli_step_post_tool_use_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "record_cli_step.py"
    spec = importlib.util.spec_from_file_location("record_cli_step", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rec = mod.record_post_tool_use(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "python tools/gen_content.py --check"},
            "tool_response": {"exit_code": 1, "stderr": "out of date"},
            "cwd": str(tmp_path),
            "session_id": "sess-cli-1",
        },
        ai_family="claude_code",
    )
    assert rec is not None
    assert rec["tool_name"] == "cli:gen_content.py"
    assert rec["outcome"] == "TRAP"
    assert rec["ai_family"] == "claude_code"

    rc = mod.main(["--tool", "cli:validate.py", "--repo", str(tmp_path), "--outcome", "PASS", "--args", '{"strict": true}'])
    assert rc == 0
    rows = _read_scrapyard(tmp_path)
    assert any(r["tool_name"] == "cli:validate.py" and r["outcome"] == "PASS" and r["full_args"] == {"strict": True} for r in rows)


def test_forge_find_pattern_injects_pure_steel_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        server,
        "_refinery_query",
        lambda url, q, limit=5: {
            "pure_steel": [
                {
                    "id": "pure-1234",
                    "tool_name": "studio_build.paint_pbr",
                    "title": "Pure Steel Guard: paint_pbr",
                    "sop_rule": "- NEVER ship missing color png",
                    "root_cause_rule": "Ship color png",
                }
            ],
            "bloom_traps": [],
        },
    )

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return json.dumps({"results": [{"id": "pat-1", "title": "Normal Pattern", "payload": {"status": "approved"}}]}).encode()

    monkeypatch.setattr(server.urllib.request, "urlopen", lambda req, timeout=10: _Resp())
    out = json.loads(server.forge_find_pattern("paint_pbr", domain="distilled_patterns", limit=5))
    assert out[0]["id"] == "pure-1234"
    assert out[0]["payload"]["tier"] == "pure_steel"
    assert out[1]["id"] == "pat-1"
