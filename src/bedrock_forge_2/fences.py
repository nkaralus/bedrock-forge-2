"""Write fences: nothing may override minecraft:player or escape the project."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List

from subnetbus import lexical_segments

PROTECTED_IDS = frozenset({"minecraft:player"})
SKIP_DIRS = frozenset({".forge2", ".git", ".venv"})


class FenceViolation(RuntimeError):
    pass


def safe_rel(rel: str) -> str:
    """ASCII relative path with no traversal (same lexical rule GI_2 applies)."""
    lexical_segments(rel)
    return rel


def _walk_ids(node: Any) -> List[str]:
    out: List[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "identifier" and isinstance(v, str):
                out.append(v)
            out += _walk_ids(v)
    elif isinstance(node, list):
        for v in node:
            out += _walk_ids(v)
    return out


def player_override_problems(rel: str, text: str) -> List[str]:
    problems: List[str] = []
    parts = [p.lower() for p in Path(rel).parts]
    if "entities" in parts or "entity" in parts:
        if Path(rel).name.lower().split(".")[0] == "player":
            problems.append(f"{rel}: player entity file name is fenced")
    try:
        ids = _walk_ids(json.loads(text))
    except ValueError:
        return problems
    problems += [f"{rel}: identifier {i!r} is fenced" for i in ids if i in PROTECTED_IDS]
    return problems


def check_write(rel: str, text: str) -> None:
    safe_rel(rel)
    problems = player_override_problems(rel, text)
    if problems:
        raise FenceViolation("; ".join(problems))


def audit_tree(root: Path) -> List[str]:
    problems: List[str] = []
    for p in sorted(Path(root).rglob("*")):
        rel = p.relative_to(root)
        if not p.is_file() or any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.suffix.lower() in {".json", ".js", ".mcfunction", ".lang"}:
            problems += player_override_problems(rel.as_posix(), p.read_text(encoding="utf-8", errors="replace"))
    return problems
