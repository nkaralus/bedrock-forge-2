"""Post-session trap distillation from ai_usage.jsonl into RAG 2 review_staging ONLY."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections import Counter
from typing import Any, Dict, List, Optional

from . import os_profile, usage_log


def stage_lessons_to_rag2(rag2_url: Optional[str] = None, min_repeats: int = 2) -> Dict[str, Any]:
    url = rag2_url or os_profile.detect().rag2_url
    rows = usage_log.read_recent(200)
    failures = [r for r in rows if not r.get("ok")]
    counts = Counter((r.get("tool", "unknown"), r.get("gate_code", "ERR")) for r in failures)

    staged: List[str] = []
    errors: List[str] = []
    for (tool, gate_code), count in counts.items():
        if count < min_repeats:
            continue
        sample = next((r.get("error_summary", "") for r in reversed(failures)
                       if r.get("tool") == tool and r.get("gate_code") == gate_code), "")
        candidate = {
            "domain": "review_staging",
            "title": f"{tool}:{gate_code}",
            "when_to_use": f"When calling {tool} and encountering {gate_code} rejections.",
            "do_not_use": f"Do not repeat {tool} without fixing {gate_code}: {sample[:120]}",
            "payload": {
                "id": f"usage-{tool}-{gate_code}".lower(),
                "tool": tool,
                "gate_code": gate_code,
                "count": count,
                "sample_error": sample[:200],
                "status": "pending_review",
            },
        }
        try:
            candidate["id"] = candidate["payload"]["id"]
            req = urllib.request.Request(
                f"{url}/api/rag2/write",
                json.dumps(candidate).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5):
                staged.append(candidate["title"])
        except (OSError, urllib.error.URLError) as e:
            errors.append(f"{candidate['title']}: {e}")
    return {"staged": staged, "errors": errors}


def main() -> None:
    print(json.dumps(stage_lessons_to_rag2(), indent=2))


if __name__ == "__main__":
    main()
