"""Resolve every machine-specific path at runtime. No drive letters or user names live in source."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

MOJANG_PKG = Path("Packages") / "Microsoft.MinecraftUWP_8wekyb3d8bbwe" / "LocalState" / "games" / "com.mojang"


@dataclass(frozen=True)
class OsProfile:
    home: Path
    projects_root: Path
    com_mojang: Optional[Path]
    repos_base: Path
    python_exe: Path
    eyes_url: str
    rag2_url: str
    invoker_url: str = "http://127.0.0.1:9090"

    def to_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Path) else v) for k, v in self.__dict__.items()}


def detect(env: Optional[Mapping[str, str]] = None) -> OsProfile:
    e = os.environ if env is None else env
    home = Path(e.get("FORGE2_HOME") or Path.home())
    com = e.get("FORGE2_COM_MOJANG")
    if not com and e.get("LOCALAPPDATA"):
        cand = Path(e["LOCALAPPDATA"]) / MOJANG_PKG
        com = str(cand) if cand.is_dir() else None
    return OsProfile(
        home=home,
        projects_root=Path(e.get("FORGE2_PROJECTS") or home / "forge2_projects"),
        com_mojang=Path(com) if com else None,
        repos_base=Path(e.get("FORGE2_REPOS_BASE") or home),
        python_exe=Path(sys.executable),
        eyes_url=e.get("FORGE2_EYES_URL", "http://127.0.0.1:8081"),
        rag2_url=e.get("FORGE2_RAG2_URL", "http://127.0.0.1:8768"),
        invoker_url=e.get("FORGE2_INVOKER_URL", "http://127.0.0.1:9090"),
    )
