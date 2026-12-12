"""Load SOP.md (repo root) so forge_guide / forge_status can hand its rules to any client."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List

SOP_PATH = Path(__file__).resolve().parents[2] / "SOP.md"
NEGATIVE_HEADING = "NEGATIVE RULES"
VIBRANT_HEADING = "Vibrant Visuals"


def load() -> Dict[str, Any]:
    if not SOP_PATH.is_file():
        return {"present": False, "error": "SOP.md is missing; restore it from git before any Bedrock work."}
    text = SOP_PATH.read_text(encoding="utf-8")
    return {"present": True, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "negative_rules": negative_rules(text), "vibrant_visuals": section(text, VIBRANT_HEADING), "text": text}


def section(text: str, heading: str) -> str:
    """The body of the first `## ` section whose heading contains `heading` ('' if absent)."""
    m = re.search(r"^##[^\n]*" + re.escape(heading) + r"[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1).strip() if m else ""


def negative_rules(text: str) -> List[str]:
    m = re.search(r"^##[^\n]*" + NEGATIVE_HEADING + r"[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return [ln[2:].strip() for ln in (m.group(1).splitlines() if m else []) if ln.startswith("- NEVER")] if m else []


def summary() -> Dict[str, Any]:
    d = load()
    if not d["present"]:
        return d
    return {"present": True, "file": "SOP.md", "sha256": d["sha256"], "negative_rule_count": len(d["negative_rules"]),
            "vibrant_visuals_standard": bool(d["vibrant_visuals"])}
