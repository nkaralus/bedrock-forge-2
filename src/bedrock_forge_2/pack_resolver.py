"""Universal Pack-Root Resolver for Bedrock repositories.

Discovers and pairs (bp_root, rp_root) across:
- Standard Forge layout: BP/ and RP/
- Standalone add-on layout: pack_BP/ and pack_RP/
- World/com.mojang layout: behavior_packs/* and resource_packs/*

Pairs BP and RP roots via manifest.json header.uuid and dependencies links when multiple packs exist.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _read_manifest(pack_dir: Path) -> Dict:
    mp = pack_dir / "manifest.json"
    if not mp.is_file():
        return {}
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _manifest_uuid(man: Dict) -> str:
    return str((man.get("header") or {}).get("uuid") or "")


def _manifest_dep_uuids(man: Dict) -> List[str]:
    return [
        str(d["uuid"])
        for d in (man.get("dependencies") or [])
        if isinstance(d, dict) and d.get("uuid")
    ]


def resolve_pack_roots(repo_path: Path) -> List[Tuple[Optional[Path], Optional[Path]]]:
    """Return paired (bp_root, rp_root) tuples for any Bedrock repository layout."""
    root = Path(repo_path)
    if not root.is_dir():
        return []

    bp_cands: List[Path] = []
    rp_cands: List[Path] = []

    # 1. Standard Forge layout (BP/ + RP/) and Standalone add-on layout (pack_BP/ + pack_RP/)
    for bp_name, rp_name in (("BP", "RP"), ("pack_BP", "pack_RP")):
        bp_d = root / bp_name
        rp_d = root / rp_name
        if bp_d.is_dir():
            bp_cands.append(bp_d)
        if rp_d.is_dir():
            rp_cands.append(rp_d)

    # 2. World / com.mojang layout (behavior_packs/* + resource_packs/*)
    bp_container = root / "behavior_packs"
    rp_container = root / "resource_packs"
    if bp_container.is_dir():
        bp_cands.extend(sorted(d for d in bp_container.iterdir() if d.is_dir()))
    if rp_container.is_dir():
        rp_cands.extend(sorted(d for d in rp_container.iterdir() if d.is_dir()))

    if not bp_cands and not rp_cands:
        return []

    # Index RP manifests by header.uuid for dependency matching
    rp_by_uuid: Dict[str, Path] = {}
    for rp in rp_cands:
        u = _manifest_uuid(_read_manifest(rp))
        if u:
            rp_by_uuid[u] = rp

    pairs: List[Tuple[Optional[Path], Optional[Path]]] = []
    used_rps: set[Path] = set()

    for bp in bp_cands:
        bp_man = _read_manifest(bp)
        matched_rp: Optional[Path] = None
        for du in _manifest_dep_uuids(bp_man):
            if du in rp_by_uuid:
                matched_rp = rp_by_uuid[du]
                break
        if matched_rp is None and len(bp_cands) == 1 and len(rp_cands) == 1:
            matched_rp = rp_cands[0]
        if matched_rp is not None:
            used_rps.add(matched_rp)
        pairs.append((bp, matched_rp))

    for rp in rp_cands:
        if rp not in used_rps:
            pairs.append((None, rp))

    return pairs
