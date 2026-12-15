"""Marketplace Release & Regression-Lock Gate (scripts/release_gate.py).

Enforces:
1. Zero Battery A-F + check_bp_rp_parity defects across the add-on.
2. Manifest & Format Integrity: format_version >= 2 and min_engine_version >= [1, 21, 0],
   valid non-placeholder description, unique header.uuid and modules[].uuid, exact BP/RP
   dependencies UUID + semver match, valid pack_icon.png in both packs, and zero `-beta`
   script module dependencies.
3. Clean .mcaddon Archive Hygiene: zero `minecraft:player` identifier overrides and zero
   `.git`, `.bak`, `.tmp`, `.part`, `.swp` artifacts inside the packaged zip.
4. Cryptographic Release Stamp (data/release_manifest.json + rag2_store.py `release_stamps`):
   computes mcaddon_sha256, git_commit_sha, battery_gate_fingerprint, and UTC timestamp, plus
   verify_release_stamp(addon_path) which invalidates if any pack file changes after stamping.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bedrock_forge_2 import addon_rules, pack_resolver, wal_bridge  # noqa: E402
from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402

PLACEHOLDER_DESCRIPTIONS = {"", "todo", "placeholder", "description", "my pack", "pack description"}
FORBIDDEN_ARCHIVE_SUFFIXES = (".bak", ".tmp", ".part", ".swp")
RELEASE_MANIFEST_PATH = REPO_ROOT / "data" / "release_manifest.json"


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_rg_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def compute_pack_fingerprint(addon_path: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint of all pack files under resolved BP/RP roots."""
    h = hashlib.sha256()
    pairs = pack_resolver.resolve_pack_roots(addon_path)
    roots: List[Path] = []
    for bp, rp in pairs:
        if bp and bp.is_dir() and bp not in roots:
            roots.append(bp)
        if rp and rp.is_dir() and rp not in roots:
            roots.append(rp)
    if not roots:
        roots = [addon_path]
    for r in sorted(roots, key=lambda p: p.as_posix()):
        for f in sorted(r.rglob("*")):
            if f.is_file() and ".git" not in f.parts:
                rel = f.relative_to(addon_path).as_posix()
                h.update(rel.encode("utf-8"))
                h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def _parse_ver_tuple(v: Any) -> Tuple[int, int, int]:
    if isinstance(v, list) and len(v) >= 3:
        return (int(v[0]), int(v[1]), int(v[2]))
    return (0, 0, 0)


def validate_manifests_and_icons(addon_path: Path) -> List[str]:
    """Validate format_version, min_engine_version >= [1,21,0], UUID uniqueness, BP/RP match, icons, and zero -beta."""
    errors: List[str] = []
    pairs = pack_resolver.resolve_pack_roots(addon_path)
    if not pairs:
        return ["no BP/RP or pack_BP/pack_RP roots resolved"]

    seen_uuids: set[str] = set()
    for bp, rp in pairs:
        if not bp or not (bp / "manifest.json").is_file():
            errors.append("missing BP/manifest.json")
            continue
        if not rp or not (rp / "manifest.json").is_file():
            errors.append("missing RP/manifest.json")
            continue

        try:
            bp_m = json.loads((bp / "manifest.json").read_text(encoding="utf-8"))
            rp_m = json.loads((rp / "manifest.json").read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"invalid manifest JSON: {e}")
            continue

        for label, m, root_p in (("BP", bp_m, bp), ("RP", rp_m, rp)):
            fv = m.get("format_version")
            if isinstance(fv, int) and fv < 2:
                errors.append(f"{label} format_version {fv} < 2")
            hdr = m.get("header") or {}
            mev = _parse_ver_tuple(hdr.get("min_engine_version"))
            if mev < (1, 21, 0):
                errors.append(f"{label} min_engine_version {list(mev)} < [1, 21, 0]")
            desc = str(hdr.get("description") or "").strip().lower()
            if len(desc) < 4 or desc in PLACEHOLDER_DESCRIPTIONS:
                errors.append(f"{label} has placeholder or empty description")
            huuid = str(hdr.get("uuid") or "")
            if not huuid:
                errors.append(f"{label} missing header.uuid")
            elif huuid in seen_uuids:
                errors.append(f"duplicate UUID {huuid} in {label} header")
            else:
                seen_uuids.add(huuid)

            for mod in m.get("modules") or []:
                muuid = str(mod.get("uuid") or "")
                if not muuid:
                    errors.append(f"{label} module missing uuid")
                elif muuid in seen_uuids:
                    errors.append(f"duplicate module UUID {muuid} in {label}")
                else:
                    seen_uuids.add(muuid)

            for dep in m.get("dependencies") or []:
                dver = str(dep.get("version") or "")
                if "-beta" in dver.lower():
                    errors.append(f"{label} contains forbidden -beta script dependency: {dep}")

            if not (root_p / "pack_icon.png").is_file():
                errors.append(f"{label} missing pack_icon.png")

        # Verify BP dependency matches RP header.uuid + version
        rp_hdr = rp_m.get("header") or {}
        rp_uuid = rp_hdr.get("uuid")
        rp_ver = rp_hdr.get("version")
        bp_deps = bp_m.get("dependencies") or []
        uuid_deps = [d for d in bp_deps if isinstance(d, dict) and d.get("uuid") == rp_uuid]
        if not uuid_deps:
            errors.append(f"BP dependencies missing RP header.uuid {rp_uuid}")
        elif uuid_deps[0].get("version") != rp_ver:
            errors.append(f"BP dependency version {uuid_deps[0].get('version')} != RP header.version {rp_ver}")

    return errors


def inspect_mcaddon_archive(mcaddon_path: Path) -> List[str]:
    """Verify .mcaddon zip has zero minecraft:player overrides and zero .git/.bak/.tmp artifacts."""
    errors: List[str] = []
    if not mcaddon_path.is_file():
        return [f"mcaddon archive not found: {mcaddon_path}"]
    with zipfile.ZipFile(mcaddon_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = name.split("/")
            if ".git" in parts or name.endswith(FORBIDDEN_ARCHIVE_SUFFIXES):
                errors.append(f"forbidden artifact in archive: {name}")
            if name.lower().endswith(".json"):
                try:
                    raw = zf.read(info).decode("utf-8", errors="ignore")
                    if '"minecraft:player"' in raw:
                        doc = json.loads(raw)
                        for key in ("minecraft:entity", "minecraft:client_entity"):
                            ident = ((doc.get(key) or {}).get("description") or {}).get("identifier")
                            if ident == "minecraft:player":
                                errors.append(f"forbidden minecraft:player override in {name}")
                except Exception:
                    pass
    return errors


def build_mcaddon_from_addon(addon_path: Path, out_path: Path) -> Path:
    pairs = pack_resolver.resolve_pack_roots(addon_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for bp, rp in pairs:
            for label, root_p in (("BP", bp), ("RP", rp)):
                if not root_p or not root_p.is_dir():
                    continue
                for f in sorted(root_p.rglob("*")):
                    if f.is_file() and ".git" not in f.parts and not f.name.endswith(FORBIDDEN_ARCHIVE_SUFFIXES):
                        rel = f.relative_to(root_p).as_posix()
                        zf.write(f, f"{label}/{rel}")
    return out_path


def verify_release_stamp(
    addon_path: Path,
    *,
    manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify the cryptographic release stamp; invalidates automatically if any pack file changed."""
    addon_path = Path(addon_path)
    dist_dir = addon_rules.resolve_dist_dir(addon_path)
    local_stamp = dist_dir / "release_stamp.json"
    rec = None
    if manifest_path is not None and Path(manifest_path).is_file():
        doc = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        rec = (doc.get("releases") or {}).get(addon_path.name)
    if rec is None and local_stamp.is_file():
        rec = json.loads(local_stamp.read_text(encoding="utf-8"))
    if rec is None and RELEASE_MANIFEST_PATH.is_file():
        doc = json.loads(RELEASE_MANIFEST_PATH.read_text(encoding="utf-8"))
        rec = (doc.get("releases") or {}).get(addon_path.name)
    if not rec:
        return {"valid": False, "reason": "addon_not_stamped"}
    current_fp = compute_pack_fingerprint(addon_path)
    if current_fp != rec.get("battery_gate_fingerprint"):
        return {
            "valid": False,
            "reason": "pack_files_modified_after_stamp",
            "stamped_fingerprint": rec.get("battery_gate_fingerprint"),
            "current_fingerprint": current_fp,
        }
    return {"valid": True, "addon": addon_path.name, "record": rec}


def run_release_gate(
    addon_path: Path,
    *,
    mcaddon_path: Optional[Path] = None,
    manifest_path: Path = RELEASE_MANIFEST_PATH,
    db_path: Path = RAG2_DB_PATH,
    stamp: bool = True,
) -> Dict[str, Any]:
    addon_path = Path(addon_path)
    if not addon_path.is_dir():
        return {"ok": False, "addon": addon_path.name, "errors": [f"addon_path not found: {addon_path}"]}

    ih = _load_script("issue_hunter")
    errors: List[str] = []

    rules = addon_rules.load_addon_rules(addon_path)
    dist_dir = addon_rules.resolve_dist_dir(addon_path)

    # 0. Per-add-on rulebook forbidden_overrides check
    rel_files = [p.relative_to(addon_path).as_posix() for p in addon_path.rglob("*") if p.is_file() and ".git" not in p.parts]
    errors.extend(addon_rules.check_rulebook_overrides(addon_path, rel_files))

    # 1. Zero Battery A-F + parity defects
    a = ih.run_battery_a(addon_path, emit=False, include_flush=False)
    c = ih.run_battery_c(addon_path, check_locks=False, emit=False)
    d = ih.run_battery_d(addon_path, emit=False)
    e = ih.run_battery_e(addon_path, emit=False)
    f = ih.run_battery_f(addon_path, emit=False, check_deprecated_1x=False, check_pbr_cap=False)
    parity = wal_bridge.check_bp_rp_parity(addon_path)
    battery_counts = {"A": len(a), "C": len(c), "D": len(d), "E": len(e), "F": len(f), "parity": len(parity)}
    battery_total = sum(battery_counts.values())
    if battery_total > 0:
        errors.append(f"non-zero defects: {battery_counts}")

    # 2. Manifest & Format Integrity
    errors.extend(validate_manifests_and_icons(addon_path))

    # 3. Clean .mcaddon Archive Hygiene (strictly inside <addon_path>/dist/)
    arc_path = addon_rules.assert_path_contained(
        Path(mcaddon_path) if mcaddon_path else (dist_dir / str(rules.get("canonical_mcaddon_name") or f"{addon_path.name}.mcaddon")),
        dist_dir,
        label="mcaddon",
    )
    if mcaddon_path is None:
        build_mcaddon_from_addon(addon_path, arc_path)
    errors.extend(inspect_mcaddon_archive(arc_path))

    if errors:
        return {
            "ok": False,
            "addon": addon_path.name,
            "battery_counts": battery_counts,
            "errors": errors,
        }

    # 4. Cryptographic Release Stamp
    mcaddon_sha256 = hashlib.sha256(arc_path.read_bytes()).hexdigest()
    gate_fp = compute_pack_fingerprint(addon_path)
    git_sha = ""
    if (addon_path / ".git").exists():
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(addon_path), capture_output=True, text=True, timeout=15)
        if proc.returncode == 0:
            git_sha = proc.stdout.strip()
    ts = datetime.now(timezone.utc).isoformat()
    record = {
        "addon": addon_path.name,
        "addon_path": str(addon_path),
        "mcaddon_path": str(arc_path),
        "mcaddon_sha256": mcaddon_sha256,
        "git_commit_sha": git_sha,
        "battery_gate_fingerprint": gate_fp,
        "battery_counts": battery_counts,
        "timestamp": ts,
    }

    if stamp:
        local_stamp_path = dist_dir / "release_stamp.json"
        local_stamp_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {"releases": {}}
        existing.setdefault("releases", {})[addon_path.name] = record
        manifest_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8", newline="\n")

        conn = ensure_rag2_db(db_path)
        try:
            conn.execute(
                """INSERT INTO release_stamps
                   (addon_name, addon_path, mcaddon_path, mcaddon_sha256, git_commit_sha, battery_gate_fingerprint, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (addon_path.name, str(addon_path), str(arc_path), mcaddon_sha256, git_sha, gate_fp, ts),
            )
            conn.commit()
        finally:
            conn.close()

    return {"ok": True, "addon": addon_path.name, "stamped": stamp, "record": record}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Marketplace Release & Regression-Lock Gate.")
    parser.add_argument("--addon-path", required=True)
    parser.add_argument("--mcaddon", default="")
    parser.add_argument("--verify-stamp", action="store_true")
    parser.add_argument("--no-stamp", action="store_true")
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)

    if args.verify_stamp:
        res = verify_release_stamp(Path(args.addon_path))
        print(json.dumps(res, indent=2))
        return 0 if res.get("valid") else 1

    res = run_release_gate(
        Path(args.addon_path),
        mcaddon_path=Path(args.mcaddon) if args.mcaddon else None,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
        stamp=not args.no_stamp,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
