"""Prerequisite ledger: stages are recorded against a model fingerprint and checked later, fail closed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict

STAGES = ("render_rig_views", "visual_gate_check")
LEVELS = {"structural": 1, "visual": 2}


class GateNotPassed(RuntimeError):
    pass


def fingerprint(model: Any) -> str:
    """Order-independent sha256 of a model, so cosmetic JSON re-formatting does not change it."""
    return hashlib.sha256(json.dumps(model, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


class Ledger:
    def __init__(self, project_root: Path):
        self.path = Path(project_root) / ".forge2" / "gates.json"

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError:
            return {}  # a corrupt ledger proves nothing: every gate then fails closed

    def record(self, stage: str, fp: str, level: str = "structural", detail: str = "") -> None:
        if stage not in STAGES or level not in LEVELS:
            raise ValueError(f"unknown stage/level {stage!r}/{level!r}")
        data = self._load()
        data.setdefault(fp, {})[stage] = {"level": level, "detail": detail[:300]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8", newline="\n")

    def require(self, stage: str, fp: str, level: str = "structural") -> None:
        got = self._load().get(fp, {}).get(stage)
        if got is None:
            raise GateNotPassed(f"{stage} has not passed for this exact model version ({fp}); run it first")
        if LEVELS[got["level"]] < LEVELS[level]:
            raise GateNotPassed(f"{stage} passed only at level {got['level']!r}; {level!r} required")
