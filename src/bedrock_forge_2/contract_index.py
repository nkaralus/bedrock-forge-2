"""Upsert every tool and studio_build op contract into RAG 2 (domain mcp_tool_contracts) and verify they are searchable.
Uses only /api/rag2/write and /api/rag2/search on the RAG 2 server; it never touches Mule's /api/rag/query."""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import contracts as C

DOMAIN = "mcp_tool_contracts"
Post = Callable[[str, Dict[str, Any]], Dict[str, Any]]


def entry_id(c: C.Contract) -> str:
    return f"{DOMAIN}:forge2-{'tool' if c.kind == 'tool' else 'op'}-{c.name}"


def entries() -> List[Dict[str, Any]]:
    out = []
    for c in C.all_contracts():
        label = f"tool: {c.name}" if c.kind == "tool" else f"studio_build op: {c.name}"
        out.append({"id": entry_id(c), "domain": DOMAIN, "title": f"Forge2 {label}", "when_to_use": c.when,
                    "do_not_use": "; ".join(c.failure_traps)[:500], "payload": C.contract_document(c)})
    return out


def http_post(url: str, body: Dict[str, Any]) -> Dict[str, Any]:
    req = urllib.request.Request(url, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def _find(post: Post, base: str, e: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    res = post(f"{base}/api/rag2/search", {"query": e["title"], "domain": DOMAIN, "limit": 30})
    return next((r for r in res.get("results", []) if r.get("id") == e["id"]), None)


def index(base: str, post: Post = http_post, dry_run: bool = False) -> Dict[str, Any]:
    """Idempotent: unchanged entries are not rewritten, so a second run reports created=updated=0."""
    created: List[str] = []
    updated: List[str] = []
    unchanged: List[str] = []
    for e in entries():
        found = _find(post, base, e)
        if found is not None and found.get("payload") == e["payload"] and found.get("when_to_use") == e["when_to_use"]:
            unchanged.append(e["id"])
            continue
        (updated if found is not None else created).append(e["id"])
        if not dry_run:
            res = post(f"{base}/api/rag2/write", e)
            if not res.get("ok"):
                raise RuntimeError(f"RAG 2 refused {e['id']}: {res}")
    return {"created": created, "updated": updated, "unchanged": unchanged, "dry_run": dry_run}


def _words(text: str, n: int = 7) -> str:
    return " ".join(re.findall(r"[A-Za-z0-9_]+", text)[:n])


def verify(base: str, post: Post = http_post) -> List[str]:
    """Problems (empty = every tool and op is searchable by its name and by its `when` trigger)."""
    problems: List[str] = []
    for c in C.all_contracts():
        want = entry_id(c)
        for how, query in (("name", f"Forge2 {c.name}"), ("when", _words(c.when))):
            res = post(f"{base}/api/rag2/search", {"query": query, "domain": DOMAIN, "limit": 30})
            if want not in [r.get("id") for r in res.get("results", [])]:
                problems.append(f"{want} not found by {how} (query {query!r})")
    return problems
