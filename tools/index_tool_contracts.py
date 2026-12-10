"""Index all tool and studio_build op contracts into RAG 2 (domain mcp_tool_contracts) and verify they are searchable.
Idempotent. Exit 0 = every contract indexed and found by name and `when`; 1 = a problem; 2 = RAG 2 unreachable."""
import argparse
import json
import os
import sys
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bedrock_forge_2 import contract_index  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("FORGE2_RAG2_URL", "http://127.0.0.1:8768"))
    ap.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args()
    try:
        report = None if a.verify_only else contract_index.index(a.url, dry_run=a.dry_run)
        problems = [] if a.dry_run else contract_index.verify(a.url)
    except (urllib.error.URLError, OSError) as e:
        print(f"RAG 2 unreachable at {a.url}: {e}")
        return 2
    if report is not None:
        print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in report.items()}))
    for p in problems:
        print("PROBLEM:", p)
    print("OK: every contract is indexed and searchable" if not problems and not a.dry_run else "")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
