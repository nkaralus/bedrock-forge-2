"""Resolve every machine-specific path at runtime. No drive letters or user names live in source."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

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
    if not com and e.get("APPDATA"):
        gdk_shared = Path(e["APPDATA"]) / "Minecraft Bedrock" / "Users" / "Shared" / "games" / "com.mojang"
        if gdk_shared.is_dir():
            com = str(gdk_shared)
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


def gdk_com_mojang_roots(env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Dynamically discover GDK com.mojang roots under %APPDATA%\\Minecraft Bedrock\\<users>\\*\\games\\com.mojang."""
    e = os.environ if env is None else env
    appdata = e.get("APPDATA")
    if not appdata:
        return []
    users_dir = Path(appdata) / "Minecraft Bedrock" / "Users"
    if not users_dir.is_dir():
        return []
    roots: List[Path] = []
    for entry in sorted(users_dir.iterdir(), key=lambda p: (0 if p.name.lower() == "shared" else 1, p.name)):
        if entry.is_dir():
            cand = entry / "games" / "com.mojang"
            if cand.is_dir():
                roots.append(cand)
    return roots


def all_com_mojang_roots(env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Return all existing UWP and GDK com.mojang roots (deduplicated)."""
    seen: Set[Path] = set()
    out: List[Path] = []
    uwp = detect(env).com_mojang
    for cand in ([uwp] if uwp else []) + gdk_com_mojang_roots(env):
        if cand is not None and cand.is_dir() and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def find_duplicate_pack_uuids(
    roots: Optional[Sequence[Path]] = None,
    *,
    filter_uuids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Detect pack header.uuid collisions across com.mojang roots (e.g. Shared 0.1.1 shadowing user 0.2.1)."""
    scan_roots = list(roots) if roots is not None else all_com_mojang_roots()
    by_uuid: Dict[str, List[Dict[str, Any]]] = {}
    folders = ("development_behavior_packs", "development_resource_packs", "behavior_packs", "resource_packs")
    for r in scan_roots:
        if not r.is_dir():
            continue
        for folder in folders:
            fdir = r / folder
            if not fdir.is_dir():
                continue
            for mf in sorted(fdir.glob("*/manifest.json")):
                try:
                    doc = json.loads(mf.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                hdr = doc.get("header") if isinstance(doc, dict) else None
                if not isinstance(hdr, dict):
                    continue
                uid = hdr.get("uuid")
                if not isinstance(uid, str) or (filter_uuids is not None and uid not in filter_uuids):
                    continue
                by_uuid.setdefault(uid, []).append({
                    "path": str(mf.parent),
                    "version": hdr.get("version"),
                })
    return [{"uuid": uid, "entries": entries} for uid, entries in sorted(by_uuid.items()) if len(entries) >= 2]
