"""Deterministic dev-folder deploy, version bump / UUID mint, world pack pins and Content Log verification for a Forge 2 project.

Everything here is pure file work (no Minecraft, no network). The gates are mechanical:
  * deploy refuses a BP/RP (uuid, version) pair that is not strictly newer than what is already deployed (stale-build guard);
  * the dev folder is replaced atomically (stage next to it, swap, delete the old copy) and every other copy of the same
    UUID in the com.mojang folders is removed, so no stale version can shadow the new one;
  * world pack pins are only rewritten after a timestamped backup, with the exact before / after text returned;
  * verify_log fails unless the newest ContentLog shows the exact new uuid_version in BOTH `Plugin Discovered` and the FORGE_TEL banner.
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import os_profile, outer_loop, pack

PACK_FOLDERS = ("behavior_packs", "resource_packs", "development_behavior_packs", "development_resource_packs")
DEV = (("BP", "development_behavior_packs"), ("RP", "development_resource_packs"))


class DeployError(ValueError):
    pass


def _load(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _manifests(root: Path) -> Dict[str, Dict[str, Any]]:
    out = {}
    for sub in ("BP", "RP"):
        mf = Path(root) / sub / "manifest.json"
        if not mf.is_file():
            raise DeployError(f"{sub}/manifest.json not found in {root}")
        out[sub] = _load(mf)
    return out


def pair_of(root: Path) -> Dict[str, Dict[str, Any]]:
    """{'BP': {'uuid','version'}, 'RP': {...}} straight from the project manifests."""
    return {k: {"uuid": m["header"]["uuid"], "version": list(m["header"]["version"])} for k, m in _manifests(root).items()}


def bump_and_mint(root: Path, *, mint_uuids: bool = False) -> Dict[str, Any]:
    """(a) Bump the patch version of BP and RP (header, modules, BP->RP dependency) exactly like package_pack and refresh the generated
    build banner. With mint_uuids, BP and RP also get fresh header and module UUIDs and the dependency is re-pointed at the new RP."""
    root = Path(root)
    before = pair_of(root)
    new_version = pack._bump_manifest_patch(root)
    if mint_uuids:
        docs = _manifests(root)
        bp, rp = docs["BP"], docs["RP"]
        rp["header"]["uuid"] = str(uuid.uuid4())
        bp["header"]["uuid"] = str(uuid.uuid4())
        for m in rp.get("modules", []) + bp.get("modules", []):
            m["uuid"] = str(uuid.uuid4())
        for d in bp.get("dependencies", []):
            if "uuid" in d:
                d["uuid"] = rp["header"]["uuid"]
        for sub, doc in (("BP", bp), ("RP", rp)):
            (root / sub / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        pack.sync_build_info(root)
    after = pair_of(root)
    return {"version": new_version, "before": before, "after": after, "minted": mint_uuids}


def _installed(com_roots: Sequence[Path], uuids: Dict[str, str]) -> List[Tuple[Path, Dict[str, Any]]]:
    """Every installed pack folder (any com.mojang root, any pack folder) whose header.uuid is one of `uuids`."""
    found = []
    for r in com_roots:
        for folder in PACK_FOLDERS:
            d = Path(r) / folder
            if not d.is_dir():
                continue
            for entry in sorted(d.iterdir()):
                mf = entry / "manifest.json"
                if not (entry.is_dir() and mf.is_file()):
                    continue
                try:
                    hdr = _load(mf)["header"]
                except (OSError, ValueError, KeyError):
                    continue
                if hdr.get("uuid") in uuids.values():
                    found.append((entry, hdr))
    return found


def _swap(src: Path, dst: Path) -> None:
    """Atomic-as-possible directory replace: copy to a stage folder next to dst, move the old copy aside, move the stage in."""
    stage, old = dst.with_name(f".{dst.name}.stage"), dst.with_name(f".{dst.name}.old")
    for tmp in (stage, old):
        if tmp.exists():
            shutil.rmtree(tmp)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, stage)
    if dst.exists():
        dst.rename(old)
    try:
        stage.rename(dst)
    except OSError:
        if old.exists():
            old.rename(dst)   # put the previous copy back; never leave the slot empty
        raise
    if old.exists():
        shutil.rmtree(old)


def deploy_project(root: Path, *, com_mojang: Optional[Path] = None, roots: Optional[Sequence[Path]] = None, dry_run: bool = False,
                   allow_duplicate_folder: bool = True) -> Dict[str, Any]:
    """(b) Deploy BP/ and RP/ into <com.mojang>/development_behavior_packs|development_resource_packs/<project>_bp|rp.

    Refuses when a deployed copy has the same UUID and a version that is not strictly lower than the project's (an unbumped build).
    Removes every other installed copy of the same UUIDs, in every com.mojang root, and returns what it removed."""
    root = Path(root)
    project = root.name
    dups = outer_loop.find_duplicate_projects(root)
    if dups and not allow_duplicate_folder:
        raise DeployError("duplicate project folder outside forge2_projects: " + ", ".join(dups) + " (archive or delete it, or pass --allow-duplicate-folder)")
    com = Path(com_mojang) if com_mojang else os_profile.detect().com_mojang
    if com is None or not Path(com).is_dir():
        raise DeployError("no com.mojang folder found (set FORGE2_COM_MOJANG or install Minecraft Bedrock)")
    all_roots = [Path(r) for r in (roots if roots is not None else os_profile.all_com_mojang_roots())]
    if Path(com) not in all_roots:
        all_roots.insert(0, Path(com))
    cur = pair_of(root)
    uuids = {k: v["uuid"] for k, v in cur.items()}
    installed = _installed(all_roots, uuids)
    for entry, hdr in installed:
        sub = "BP" if hdr["uuid"] == uuids["BP"] else "RP"
        if list(hdr.get("version") or []) >= cur[sub]["version"]:
            raise DeployError(
                f"unbumped build refused: {entry} already holds {sub} {hdr['uuid']} version {hdr.get('version')} and the project is "
                f"{cur[sub]['version']}; bump first (deploy_pack.py --bump or package_pack)")
    plan = [(sub, Path(root) / sub, Path(com) / folder / f"{project}_{sub.lower()}") for sub, folder in DEV]
    removed = [str(e) for e, _ in installed if all(Path(e) != dst for _, _, dst in plan)]
    replaced = [str(dst) for _, _, dst in plan if dst.exists()]
    res: Dict[str, Any] = {"project": project, "dry_run": dry_run, "versions": {k: v["version"] for k, v in cur.items()},
                           "deployed": [str(dst) for _, _, dst in plan], "replaced": replaced, "removed_stale": removed}
    if dry_run:
        return res
    for e, _ in installed:
        if all(Path(e) != dst for _, _, dst in plan):
            shutil.rmtree(e, ignore_errors=True)
    for _, src, dst in plan:
        _swap(src, dst)
    for _, _, dst in plan:   # verify what landed is what the project holds
        want = _load(Path(root) / dst.name.rsplit("_", 1)[1].upper() / "manifest.json")["header"]
        got = _load(dst / "manifest.json")["header"]
        if (got["uuid"], got["version"]) != (want["uuid"], want["version"]):
            raise DeployError(f"post-deploy check failed for {dst}")
    return res


def _pin_entries(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8") or "[]")
    if not isinstance(data, list):
        raise DeployError(f"{path.name} is not a JSON list")
    return data


def pin_world(world_dir: Path, root: Path, *, now: Optional[datetime] = None, dry_run: bool = False) -> Dict[str, Any]:
    """Point a world's world_behavior_packs.json / world_resource_packs.json at the project's current BP / RP version.

    Existing entries for the same pack_id get the new version (other packs and keys are left alone); a missing entry is appended.
    Each file is first copied to <name>.bak-<timestamp>; the exact before and after text is returned."""
    world, cur = Path(world_dir), pair_of(root)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    out: Dict[str, Any] = {"world": str(world), "files": []}
    for sub, fname in (("BP", "world_behavior_packs.json"), ("RP", "world_resource_packs.json")):
        path = world / fname
        before_text = path.read_text(encoding="utf-8") if path.is_file() else ""
        entries = _pin_entries(path)
        hit = False
        for e in entries:
            if isinstance(e, dict) and e.get("pack_id") == cur[sub]["uuid"]:
                e["version"] = cur[sub]["version"]
                hit = True
        if not hit:
            entries.append({"pack_id": cur[sub]["uuid"], "version": cur[sub]["version"]})
        after_text = json.dumps(entries, indent=2) + "\n"
        rec = {"file": str(path), "backup": None, "before": before_text, "after": after_text, "changed": before_text != after_text}
        if not dry_run and rec["changed"]:
            if path.is_file():
                bak = path.with_name(f"{fname}.bak-{stamp}")
                shutil.copy2(path, bak)
                rec["backup"] = str(bak)
            path.write_text(after_text, encoding="utf-8", newline="\n")
        out["files"].append(rec)
    return out


_DISCOVERED = re.compile(r"\[Scripting\]\[[^\]]*\]-?\s*Plugin Discovered \[(?P<name>[^\]]*)\] PackId \[(?P<id>[0-9a-f-]{36})_(?P<ver>[0-9.]+)\]")
_PROMOTED = re.compile(r"Plugin \[(?P<name>[^\]]*)\] - promoted \[(?P<mod>@minecraft/[a-z-]+)\] from \[(?P<a>[0-9.]+)\] to \[(?P<b>[0-9.]+)\]")
_TEL = re.compile(r"\[Scripting\]\[[^\]]*\]-?\s*FORGE_TEL (?P<json>\{.*\})")
_LEVEL = re.compile(r"^\d{2}:\d{2}:\d{2}\[(?P<cat>[^\]]+)\]\[(?P<sev>[^\]]+)\]")


def newest_content_log(logs_dir: Optional[Path] = None) -> Path:
    import os
    d = Path(logs_dir) if logs_dir else Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Minecraft Bedrock" / "logs"
    found = sorted(d.glob("ContentLog*.txt"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []
    if not found:
        raise DeployError(f"no ContentLog*.txt in {d}")
    return found[0]


def verify_log(root: Path, log_path: Optional[Path] = None, *, logs_dir: Optional[Path] = None) -> Dict[str, Any]:
    """(c) Verify the newest ContentLog against the project's BP manifest. ok is True only when the exact BP uuid_version appears in a
    `Plugin Discovered` line AND in a FORGE_TEL banner. Lists every [error] / [warning] / [Scripting] line and the API promotions."""
    target = Path(log_path) if log_path else newest_content_log(logs_dir)
    want = pair_of(root)["BP"]
    want_ver = ".".join(str(x) for x in want["version"])
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    discovered, banners, promoted, flagged, tel = [], [], [], [], []
    for n, line in enumerate(lines, 1):
        m = _DISCOVERED.search(line)
        if m:
            discovered.append({"line": n, "name": m["name"], "uuid": m["id"], "version": m["ver"]})
        m = _PROMOTED.search(line)
        if m:
            promoted.append({"line": n, "plugin": m["name"], "module": m["mod"], "from": m["a"], "to": m["b"]})
        m = _TEL.search(line)
        if m:
            try:
                rec = json.loads(m["json"])
            except ValueError:
                rec = None
            if isinstance(rec, dict) and rec.get("kind") == "banner":
                banners.append({"line": n, **{k: rec.get(k) for k in ("pack", "version", "uuid", "api")}})
            if isinstance(rec, dict) and len(tel) < 200:
                tel.append({"line": n, "kind": rec.get("kind"), "tag": rec.get("tag"), "level": rec.get("level")})
            continue   # FORGE_TEL lines are listed separately, not as warnings
        lv = _LEVEL.match(line)
        if lv and (lv["sev"].lower() in ("error", "warning", "warn") or lv["cat"].lower() == "scripting" and "Plugin" not in line):
            flagged.append({"line": n, "category": lv["cat"], "severity": lv["sev"], "text": line.strip()[:300]})
    d_ok = [d for d in discovered if d["uuid"] == want["uuid"] and d["version"] == want_ver]
    b_ok = [b for b in banners if b["uuid"] == want["uuid"] and b["version"] == want_ver]
    problems = []
    if not d_ok:
        seen = sorted({f"{d['uuid']}_{d['version']}" for d in discovered if d["uuid"] == want["uuid"]})
        problems.append(f"Plugin Discovered does not show {want['uuid']}_{want_ver}" + (f" (log has {', '.join(seen)})" if seen else " (pack not discovered at all)"))
    if not b_ok:
        seen = sorted({f"{b['uuid']}_{b['version']}" for b in banners})
        problems.append(f"no FORGE_TEL banner for {want['uuid']} {want_ver}" + (f" (banners seen: {', '.join(seen)})" if seen else " (no banner in the log)"))
    errs = [f for f in flagged if f["severity"].lower() == "error"]
    return {"ok": not problems, "clean": not problems and not errs, "source_log": str(target), "expected": {"uuid": want["uuid"], "version": want_ver},
            "problems": problems, "plugin_discovered": discovered, "banners": banners, "api_promotions": promoted,
            "forge_tel_lines": tel, "flagged_lines": flagged, "error_count": len(errs)}
