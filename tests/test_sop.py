import json
import re

import pytest

from bedrock_forge_2 import server, sop, worker_manager


def test_sop_exists_with_negative_rules() -> None:
    assert sop.SOP_PATH.is_file()
    text = sop.SOP_PATH.read_text(encoding="utf-8")
    assert re.search(r"^## .*NEGATIVE RULES", text, re.M)
    rules = sop.negative_rules(text)
    assert len(rules) >= 8
    for needle in ("rooted_dirt", "electric_spark", "getRedstonePower", "mid-block", "unbumped", "127.0.0.1:8081"):
        assert any(needle in r for r in rules), needle


def test_forge_guide_surfaces_sop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_rag2_search", lambda *a, **k: [])
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn, keep_alive=False, **kw: "plan")
    data = json.loads(server.forge_guide(task="paint bark"))
    assert data["sop"]["present"] and "NEVER" in data["sop"]["text"]
    assert len(data["sop"]["negative_rules"]) >= 8


def test_forge_status_reports_sop() -> None:
    assert sop.summary()["negative_rule_count"] >= 8
