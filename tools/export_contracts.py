"""Regenerate schemas/ (tool and op contracts, GBNF grammars) and docs/TOOL_CONTRACTS.md. `--check` exits 1 if stale."""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bedrock_forge_2 import contract_export  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if generated files differ from the registry")
    a = ap.parse_args()
    if a.check:
        bad = contract_export.stale(ROOT)
        print("stale: " + ", ".join(bad) if bad else "up to date")
        return 1 if bad else 0
    written = contract_export.write_all(ROOT)
    print(f"wrote {len(written)} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
