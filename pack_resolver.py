"""Root-level re-export of Universal Pack-Root Resolver."""
from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bedrock_forge_2.pack_resolver import resolve_pack_roots  # noqa: E402,F401

__all__ = ["resolve_pack_roots"]
