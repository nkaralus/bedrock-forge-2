"""Tests for Tier 1 Forge Scrapyard intake, SQLite WAL receipts, secret scrubbing, and top-3 MCP injection."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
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


def test_bus_commit_rollback_verify_failed_and_wal_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE2_HOME", str(tmp_path))
    monkeypatch.setenv("BEDROCK_FORGE_AI_FAMILY", "antigravity")
    proj = tmp_path / "demo_proj"
    (proj / "BP").mkdir(parents=True)
    (proj / "BP" / "manifest.json").write_text('{"format_version": 2}', encoding="utf-8")

    b = bus.Bus()

    # PASS commit with secret scrubbing & WAL receipt
    frame_ok = b.frame("env_probe", "%EnvProbe")
    tok = scrapyard.SCRAPYARD_ARGS.set({"project": "demo_proj", "api_key": "supersecret123", "nested": {"x": 42}})
    try:
        b.run(frame_ok, handler=lambda: {"ok": True}, fs_root=proj)
    finally:
        scrapyard.SCRAPYARD_ARGS.reset(tok)

    # VERIFY_FAILED on verify() exception -> ROLLBACK
    frame_ver = b.frame("env_probe", "%EnvProbe")
    rolled = []
    with pytest.raises(ValueError, match="bad verify"):
        b.run(
            frame_ver,
            handler=lambda: {"ok": True},
            verify=lambda r: (_ for _ in ()).throw(ValueError("bad verify")),
            rollback=lambda: rolled.append(True),
            fs_root=proj,
        )
    assert rolled == [True]

    rows = _read_scrapyard(tmp_path)
    assert len(rows) >= 2
    assert rows[-2]["outcome"] == "PASS"
    assert rows[-2]["error_code"] is None
    assert rows[-2]["full_args"]["api_key"] == "<redacted>"
    assert rows[-2]["scene_sha256"]
    assert rows[-1]["outcome"] == "ROLLBACK"
    assert rows[-1]["error_code"] == "VERIFY_FAILED"

    # Verify SQLite WAL receipt was written to .forge_bus.sqlite
    conn = sqlite3.connect(str(proj / ".forge_bus.sqlite"))
    wal_rows = conn.execute("SELECT outcome, error_code FROM scrapyard_telemetry ORDER BY id").fetchall()
    conn.close()
    assert len(wal_rows) == 2
    assert wal_rows[0] == ("PASS", None)
    assert wal_rows[1] == ("ROLLBACK", "VERIFY_FAILED")


def test_record_cli_step_base_revision_and_post_tool_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        base_revision=7,
    )
    assert rec is not None
    assert rec["tool_name"] == "cli:gen_content.py"
    assert rec["outcome"] == "TRAP"
    assert rec["base_revision"] == 7

    rc = mod.main([
        "--tool", "cli:validate.py", "--repo", str(tmp_path),
        "--base-revision", "8", "--outcome", "PASS", "--args", '{"strict": true}',
    ])
    assert rc == 0
    rows = _read_scrapyard(tmp_path)
    assert any(r["tool_name"] == "cli:validate.py" and r["base_revision"] == 8 for r in rows)


def test_forge_find_pattern_injects_top3_pure_steel_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        server,
        "_refinery_query",
        lambda url, q, limit=3: {
            "pure_steel": [
                {
                    "id": f"pure-{i}",
                    "tool_name": "studio_build.paint_pbr",
                    "title": f"Pure Steel Guard {i}",
                    "sop_rule": "- NEVER ship missing color png",
                    "root_cause_rule": "Ship color png",
                }
                for i in range(4)
            ],
            "bloom_traps": [],
            "recipes": [],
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
    pure_ids = [x["id"] for x in out if x["id"].startswith("pure-")]
    assert len(pure_ids) == 3
    assert out[0]["id"] == "pure-0"
