#!/usr/bin/env python3
"""Deterministic Rung-0 Auto-Fixer & Patch Verifier (alpha).

Pure Python (standard library only). Generates deterministic, verifiable patches
for auto-fixable findings emitted by the rung-0 audit triad (`rig_audit_alpha`,
`pbr_audit_alpha`, `bp_contract_audit_alpha`):

  a) `INVALID_MANIFEST_UUID` -> deterministic UUIDv4-compliant replacements
     seeded by pack path + module key, rewriting matching `dependencies` links
     across BP/RP symmetrically in sync.
  b) `DEPRECATED_MOLANG_QUERY` (e.g. `!q.is_first_person` / `q.is_first_person`)
     -> safe replacement (`variable.is_first_person`) with unified diff patch.
  c) `MERS_MATTE_VIOLATION` -> matte-safe MERS channel clamping aligned with
     `pbr_painter` conventions (`MATTE_ROUGH_FLOOR = 168`, `MATTE_METAL_CAP = 112`),
     leaving emissive (G), subsurface (A), and translucent albedo pixels untouched,
     with exact pixel/file delta statistics.
  d) `MISSING_LANG_KEY` -> deterministic draft `.lang` entries appended to
     `en_US.lang` for missing declared block/item/entity/spawn-egg keys.

Safety contract:
  - Strictly dry-run by default (`dry_run=True`).
  - Never mutates the source pack in place; `--out-dir` must point to a distinct
    destination directory (never equal to or inside the source pack).
  - Always verifies before -> after defect counts by re-running
    `rung0_gate_runner` on a patched copy (temporary directory in dry-run mode,
    or `--out-dir` when writing).

Exit codes:
  0 = completed cleanly (patches generated / applied & verified)
  3 = input / IO / safety-boundary error
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import shutil
import struct
import sys
import tempfile
import zlib
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import pbr_audit_alpha as pa  # noqa: E402
import rig_audit_alpha as ra  # noqa: E402
import rung0_gate_runner as r0  # noqa: E402

SCHEMA_VERSION = "rung0_autofix_alpha/v1"

MATTE_ROUGH_FLOOR = pa.MATTE_ROUGH_FLOOR  # 168
MATTE_METAL_CAP = pa.MATTE_METAL_CAP      # 112

DEFAULT_AUTOFIX_CODES: Tuple[str, ...] = (
    "INVALID_MANIFEST_UUID",
    "DEPRECATED_MOLANG_QUERY",
    "MERS_MATTE_VIOLATION",
    "MISSING_LANG_KEY",
)

# Accept short alias `DEPRECATED_MOLANG` on CLI for convenience.
_CODE_ALIASES: Dict[str, str] = {
    "DEPRECATED_MOLANG": "DEPRECATED_MOLANG_QUERY",
}

_MOLANG_SUBDIRS = ("render_controllers", "animations", "animation_controllers", "entity")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Pure-stdlib PNG RGBA encoder (pairs with pbr_audit_alpha._decode_png)
# ---------------------------------------------------------------------------

def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _encode_png_rgba(width: int, height: int, pixels: Sequence[Tuple[int, int, int, int]]) -> bytes:
    if len(pixels) != width * height:
        raise ValueError(f"Expected {width * height} pixels, got {len(pixels)}")
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows: List[bytes] = []
    for y in range(height):
        start = y * width
        row = bytearray(1 + width * 4)
        row[0] = 0  # filter type None (deterministic, lossless)
        pos = 1
        for r, g, b, a in pixels[start:start + width]:
            row[pos] = r & 0xFF
            row[pos + 1] = g & 0xFF
            row[pos + 2] = b & 0xFF
            row[pos + 3] = a & 0xFF
            pos += 4
        rows.append(bytes(row))
    idat = zlib.compress(b"".join(rows), level=9)
    return _PNG_SIG + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


# ---------------------------------------------------------------------------
# Layout & formatting helpers
# ---------------------------------------------------------------------------

def _detect_layout(root: Path) -> Tuple[Optional[Path], Optional[Path], str]:
    if (root / "BP").is_dir() or (root / "RP").is_dir():
        return (
            root / "BP" if (root / "BP").is_dir() else None,
            root / "RP" if (root / "RP").is_dir() else None,
            "BP/RP",
        )
    if (root / "pack_BP").is_dir() or (root / "pack_RP").is_dir():
        return (
            root / "pack_BP" if (root / "pack_BP").is_dir() else None,
            root / "pack_RP" if (root / "pack_RP").is_dir() else None,
            "pack_BP/pack_RP",
        )
    if (root / "manifest.json").is_file() or (root / "textures").is_dir() or (root / "models").is_dir():
        return None, root, "single_dir"
    return None, root, "single_dir"


def _deterministic_uuid4(seed_key: str, used: Set[str]) -> str:
    """Derive a deterministic RFC 4122 UUIDv4 string from `seed_key`, avoiding collisions."""
    attempt = 0
    while True:
        material = seed_key if attempt == 0 else f"{seed_key}#{attempt}"
        digest = bytearray(hashlib.sha256(material.encode("utf-8")).digest()[:16])
        digest[6] = (digest[6] & 0x0F) | 0x40  # version 4
        digest[8] = (digest[8] & 0x3F) | 0x80  # RFC 4122 variant 10xx
        hx = digest.hex()
        cand = f"{hx[0:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"
        if cand not in used:
            used.add(cand)
            return cand
        attempt += 1


def _detect_json_indent(raw_text: str) -> Optional[int]:
    """Infer original JSON indentation (2, 4, or None for single-line JSON)."""
    lines = raw_text.splitlines()
    if len(lines) <= 1:
        return None
    for line in lines[1:]:
        if not line.strip():
            continue
        lead = len(line) - len(line.lstrip(" "))
        if lead > 0:
            return lead
    return 2


def _dumps_matching(raw_text: str, doc: Any) -> str:
    indent = _detect_json_indent(raw_text)
    trailing = "\n" if raw_text.endswith("\n") else ""
    if indent is None:
        return json.dumps(doc) + trailing
    return json.dumps(doc, indent=indent) + trailing


def _unified_diff(old_text: str, new_text: str, rel_path: str) -> str:
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    if old_lines and not old_lines[-1].endswith("\n"):
        old_lines[-1] += "\n"
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"
    return "".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )


def _normalize_codes(codes: Optional[Sequence[str]]) -> Set[str]:
    if codes is None:
        return set(DEFAULT_AUTOFIX_CODES)
    out: Set[str] = set()
    for raw in codes:
        key = raw.strip().upper()
        if not key:
            continue
        out.add(_CODE_ALIASES.get(key, key))
    return out


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_loc_for_layout(loc: str, layout: str) -> str:
    if layout == "pack_BP/pack_RP":
        if loc.startswith("BP/"):
            return "pack_" + loc
        if loc.startswith("RP/"):
            return "pack_" + loc
    return loc


def _stage_bprp_copy(src: Path, dst: Path) -> None:
    """Copy a `pack_BP/pack_RP` tree into a `BP/RP` layout so rung0_gate_runner runs directly."""
    if (src / "pack_BP").is_dir():
        shutil.copytree(src / "pack_BP", dst / "BP")
    if (src / "pack_RP").is_dir():
        shutil.copytree(src / "pack_RP", dst / "RP")


def _run_gate_on_pack(pack_dir: Path, layout: str) -> Dict[str, Any]:
    """Run `rung0_gate_runner.run_rung0_gate`, staging pack_BP/pack_RP into BP/RP when needed."""
    if layout == "pack_BP/pack_RP":
        with tempfile.TemporaryDirectory(prefix="forge2_autofix_stage_") as tmp:
            staged = Path(tmp) / "staged"
            staged.mkdir(parents=True, exist_ok=True)
            _stage_bprp_copy(pack_dir, staged)
            verdict = r0.run_rung0_gate(staged)
            # Rewrite staged paths/locations back to pack_BP/pack_RP conventions.
            for f in verdict["bp_contract_audit"].get("findings", []):
                f["location"] = _normalize_loc_for_layout(str(f.get("location", "")), layout)
            for rep in verdict["rig_audit"].get("reports", []):
                for f in rep.get("findings", []):
                    f["location"] = _normalize_loc_for_layout(str(f.get("location", "")), layout)
            verdict["target"] = str(pack_dir)
            return verdict
    return r0.run_rung0_gate(pack_dir)


def _flatten_findings(verdict: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for rep in verdict.get("rig_audit", {}).get("reports", []):
        for f in rep.get("findings", []):
            out.append({"stage": "rig", **f})
    for f in verdict.get("pbr_audit", {}).get("findings", []):
        out.append({"stage": "pbr", **f})
    for f in verdict.get("bp_contract_audit", {}).get("findings", []):
        out.append({"stage": "bp", **f})
    sev_rank = {"FAIL": 0, "WARN": 1}
    out.sort(key=lambda item: (sev_rank.get(item.get("severity", "WARN"), 9), item.get("stage", ""), item.get("code", ""), item.get("location", "")))
    return out


# ---------------------------------------------------------------------------
# Fixer (a): INVALID_MANIFEST_UUID with bidirectional BP/RP dep sync
# ---------------------------------------------------------------------------

def _is_valid_uuid4(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    return bool(re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", val.strip(), re.IGNORECASE))


def _plan_manifest_uuid_fixes(
    root: Path,
    bp: Optional[Path],
    rp: Optional[Path],
    seed_prefix: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, bytes], Dict[str, str]]:
    """Plan deterministic UUIDv4 replacements for invalid manifest UUIDs + synced deps."""
    manifests: List[Tuple[str, Path, str, str, Dict[str, Any]]] = []
    used_uuids: Set[str] = set()

    for label, pdir in (("BP", bp), ("RP", rp)):
        if pdir is None:
            continue
        mf_path = pdir / "manifest.json"
        if not mf_path.is_file():
            continue
        rel = mf_path.relative_to(root).as_posix()
        try:
            raw_text = mf_path.read_text(encoding="utf-8")
            doc = json.loads(raw_text)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, dict):
            continue
        manifests.append((label, mf_path, rel, raw_text, doc))
        # Seed used set with existing valid UUIDv4s so replacements never collide.
        hdr = doc.get("header")
        if isinstance(hdr, dict) and _is_valid_uuid4(hdr.get("uuid")):
            used_uuids.add(hdr["uuid"].strip().lower())
        for mod in doc.get("modules") or []:
            if isinstance(mod, dict) and _is_valid_uuid4(mod.get("uuid")):
                used_uuids.add(mod["uuid"].strip().lower())

    old_to_new: Dict[str, str] = {}
    patches: List[Dict[str, Any]] = []
    new_bytes_by_rel: Dict[str, bytes] = {}
    diffs_by_rel: Dict[str, str] = {}
    modified_rels: Set[str] = set()

    # Pass 1: header.uuid and modules[i].uuid
    for label, _mf_path, rel, _raw, doc in manifests:
        hdr = doc.get("header")
        if isinstance(hdr, dict) and "uuid" in hdr and not _is_valid_uuid4(hdr.get("uuid")):
            old_val = hdr.get("uuid")
            old_key = str(old_val).strip().lower() if isinstance(old_val, str) else ""
            if old_key and old_key in old_to_new:
                new_val = old_to_new[old_key]
            else:
                new_val = _deterministic_uuid4(f"{seed_prefix}|{rel}|header.uuid", used_uuids)
                if old_key:
                    old_to_new[old_key] = new_val
            hdr["uuid"] = new_val
            modified_rels.add(rel)
            patches.append(
                {
                    "code": "INVALID_MANIFEST_UUID",
                    "stage": "bp",
                    "file": rel,
                    "location": f"{rel}.header.uuid",
                    "op": "replace_manifest_uuid",
                    "safe_rewrite": True,
                    "summary": f"Replaced invalid header.uuid {old_val!r} with deterministic UUIDv4 {new_val!r}.",
                    "details": {
                        "role": "header",
                        "pack": label,
                        "old_uuid": old_val,
                        "new_uuid": new_val,
                        "seed_key": f"{seed_prefix}|{rel}|header.uuid",
                    },
                }
            )

        modules = doc.get("modules")
        if isinstance(modules, list):
            for idx, mod in enumerate(modules):
                if not isinstance(mod, dict) or _is_valid_uuid4(mod.get("uuid")):
                    continue
                old_val = mod.get("uuid")
                mtype = str(mod.get("type", f"idx{idx}"))
                mod_key = f"modules[{idx}]:{mtype}"
                new_val = _deterministic_uuid4(f"{seed_prefix}|{rel}|{mod_key}", used_uuids)
                if isinstance(old_val, str) and old_val.strip():
                    old_to_new.setdefault(old_val.strip().lower(), new_val)
                mod["uuid"] = new_val
                modified_rels.add(rel)
                patches.append(
                    {
                        "code": "INVALID_MANIFEST_UUID",
                        "stage": "bp",
                        "file": rel,
                        "location": f"{rel}.modules[{idx}].uuid",
                        "op": "replace_manifest_uuid",
                        "safe_rewrite": True,
                        "summary": f"Replaced invalid module ({mtype}) uuid {old_val!r} with deterministic UUIDv4 {new_val!r}.",
                        "details": {
                            "role": "module",
                            "pack": label,
                            "module_index": idx,
                            "module_type": mtype,
                            "old_uuid": old_val,
                            "new_uuid": new_val,
                            "seed_key": f"{seed_prefix}|{rel}|{mod_key}",
                        },
                    }
                )

    # Pass 2: dependencies[i].uuid (synced across BP <-> RP)
    for label, _mf_path, rel, _raw, doc in manifests:
        deps = doc.get("dependencies")
        if not isinstance(deps, list):
            continue
        for idx, dep in enumerate(deps):
            if not isinstance(dep, dict) or "uuid" not in dep or dep.get("uuid") is None:
                continue
            old_val = dep.get("uuid")
            if _is_valid_uuid4(old_val):
                continue
            old_key = str(old_val).strip().lower() if isinstance(old_val, str) else ""
            synced = False
            if old_key and old_key in old_to_new:
                new_val = old_to_new[old_key]
                synced = True
            else:
                new_val = _deterministic_uuid4(f"{seed_prefix}|{rel}|dependencies[{idx}].uuid", used_uuids)
                if old_key:
                    old_to_new[old_key] = new_val
            dep["uuid"] = new_val
            modified_rels.add(rel)
            patches.append(
                {
                    "code": "INVALID_MANIFEST_UUID",
                    "stage": "bp",
                    "file": rel,
                    "location": f"{rel}.dependencies[{idx}].uuid",
                    "op": "sync_dependency_uuid" if synced else "replace_manifest_uuid",
                    "safe_rewrite": True,
                    "summary": (
                        f"Synced dependency[{idx}].uuid {old_val!r} -> {new_val!r}."
                        if synced
                        else f"Replaced invalid dependency[{idx}].uuid {old_val!r} -> {new_val!r}."
                    ),
                    "details": {
                        "role": "dependency",
                        "pack": label,
                        "dependency_index": idx,
                        "synced_with_pack_header": synced,
                        "old_uuid": old_val,
                        "new_uuid": new_val,
                    },
                }
            )

    for _label, _mf_path, rel, raw_text, doc in manifests:
        if rel not in modified_rels:
            continue
        new_text = _dumps_matching(raw_text, doc)
        diff = _unified_diff(raw_text, new_text, rel)
        new_bytes_by_rel[rel] = new_text.encode("utf-8")
        diffs_by_rel[rel] = diff

    for p in patches:
        p["unified_diff"] = diffs_by_rel.get(p["file"], "")
    return patches, new_bytes_by_rel, diffs_by_rel


# ---------------------------------------------------------------------------
# Fixer (b): DEPRECATED_MOLANG_QUERY safe rewrite
# ---------------------------------------------------------------------------

def _replace_deprecated_molang_str(expr: str) -> Tuple[str, List[Tuple[str, str]]]:
    changes: List[Tuple[str, str]] = []

    def _sub(match: re.Match[str]) -> str:
        old_tok = match.group(0)
        qname = match.group(1)
        new_tok = ra.DEPRECATED_MOLANG_QUERIES[qname]
        changes.append((old_tok, new_tok))
        return new_tok

    new_expr = ra._RE_DEPRECATED_QUERY.sub(_sub, expr)
    return new_expr, changes


def _rewrite_molang_ast(obj: Any, path: str, hits: List[Tuple[str, str, str, str]]) -> Any:
    if isinstance(obj, str):
        new_s, changes = _replace_deprecated_molang_str(obj)
        if changes:
            for old_tok, new_tok in changes:
                hits.append((path, old_tok, new_tok, obj))
        return new_s
    if isinstance(obj, list):
        return [_rewrite_molang_ast(item, f"{path}[{i}]", hits) for i, item in enumerate(obj)]
    if isinstance(obj, dict):
        return {k: _rewrite_molang_ast(v, f"{path}.{k}" if path else str(k), hits) for k, v in obj.items()}
    return obj


def _plan_molang_fixes(
    root: Path,
    bp: Optional[Path],
    rp: Optional[Path],
) -> Tuple[List[Dict[str, Any]], Dict[str, bytes], Dict[str, str]]:
    patches: List[Dict[str, Any]] = []
    new_bytes_by_rel: Dict[str, bytes] = {}
    diffs_by_rel: Dict[str, str] = {}
    seen_files: Set[Path] = set()

    for pdir in (rp, bp):
        if pdir is None:
            continue
        for sub in _MOLANG_SUBDIRS:
            d = pdir / sub
            if not d.is_dir():
                continue
            for fpath in sorted(d.rglob("*.json")):
                resolved = fpath.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                try:
                    raw_text = fpath.read_text(encoding="utf-8")
                    doc = json.loads(raw_text)
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(doc, dict):
                    continue
                rel = fpath.relative_to(root).as_posix()
                hits: List[Tuple[str, str, str, str]] = []
                new_doc = _rewrite_molang_ast(doc, rel, hits)
                if not hits:
                    continue
                new_text = _dumps_matching(raw_text, new_doc)
                diff = _unified_diff(raw_text, new_text, rel)
                new_bytes_by_rel[rel] = new_text.encode("utf-8")
                diffs_by_rel[rel] = diff

                # Deduplicate identical (location, old, new) pairs deterministically.
                seen_hits: Set[Tuple[str, str, str]] = set()
                for loc, old_tok, new_tok, orig_expr in hits:
                    key = (loc, old_tok, new_tok)
                    if key in seen_hits:
                        continue
                    seen_hits.add(key)
                    patches.append(
                        {
                            "code": "DEPRECATED_MOLANG_QUERY",
                            "stage": "rig",
                            "file": rel,
                            "location": loc,
                            "op": "replace_molang_query",
                            "safe_rewrite": True,
                            "summary": f"Replaced deprecated Molang query '{old_tok}' with '{new_tok}'.",
                            "details": {
                                "old_query": old_tok,
                                "new_query": new_tok,
                                "original_expression": orig_expr,
                            },
                            "unified_diff": diff,
                        }
                    )

    return patches, new_bytes_by_rel, diffs_by_rel


# ---------------------------------------------------------------------------
# Fixer (c): MERS_MATTE_VIOLATION channel clamping with exact delta stats
# ---------------------------------------------------------------------------

def clamp_mers_matte_pixels(
    mers_pixels: Sequence[Tuple[int, int, int, int]],
    albedo_pixels: Optional[Sequence[Tuple[int, int, int, int]]] = None,
    *,
    rough_floor: int = MATTE_ROUGH_FLOOR,
    metal_cap: int = MATTE_METAL_CAP,
) -> Tuple[List[Tuple[int, int, int, int]], Dict[str, Any]]:
    """Clamp opaque MERS pixels to matte bounds (R <= metal_cap, B >= rough_floor).

    Leaves G (emissive), A (subsurface), and translucent pixels (albedo A < 250)
    unchanged. Idempotent by construction.
    """
    out: List[Tuple[int, int, int, int]] = []
    use_al = albedo_pixels is not None and len(albedo_pixels) == len(mers_pixels)

    total_opaque = 0
    pixels_modified = 0
    rough_clamped = 0
    metal_clamped = 0
    sum_abs_delta = 0
    max_r_delta = 0
    max_b_delta = 0
    r_min_b = b_min_b = 255
    r_max_b = b_max_b = 0
    r_min_a = b_min_a = 255
    r_max_a = b_max_a = 0

    for idx, (r, g, b, a) in enumerate(mers_pixels):
        if use_al and albedo_pixels[idx][3] < 250:  # type: ignore[index]
            out.append((r, g, b, a))
            continue
        total_opaque += 1
        r_min_b = min(r_min_b, r)
        r_max_b = max(r_max_b, r)
        b_min_b = min(b_min_b, b)
        b_max_b = max(b_max_b, b)

        nr = min(r, metal_cap)
        nb = max(b, rough_floor)
        dr = abs(nr - r)
        db = abs(nb - b)
        if dr > 0:
            metal_clamped += 1
            max_r_delta = max(max_r_delta, dr)
        if db > 0:
            rough_clamped += 1
            max_b_delta = max(max_b_delta, db)
        if dr > 0 or db > 0:
            pixels_modified += 1
            sum_abs_delta += dr + db

        r_min_a = min(r_min_a, nr)
        r_max_a = max(r_max_a, nr)
        b_min_a = min(b_min_a, nb)
        b_max_a = max(b_max_a, nb)
        out.append((nr, g, nb, a))

    if total_opaque == 0:
        r_min_b = r_max_b = b_min_b = b_max_b = 0
        r_min_a = r_max_a = b_min_a = b_max_a = 0

    stats = {
        "total_opaque_pixels": total_opaque,
        "pixels_modified": pixels_modified,
        "metalness_clamped_pixels": metal_clamped,
        "roughness_clamped_pixels": rough_clamped,
        "matte_rough_floor": rough_floor,
        "matte_metal_cap": metal_cap,
        "r_range_before": [r_min_b, r_max_b],
        "r_range_after": [r_min_a, r_max_a],
        "b_range_before": [b_min_b, b_max_b],
        "b_range_after": [b_min_a, b_max_a],
        "max_r_delta": max_r_delta,
        "max_b_delta": max_b_delta,
        "mean_abs_delta": round(sum_abs_delta / max(1, total_opaque), 4),
    }
    return out, stats


def _plan_mers_matte_fixes(
    root: Path,
    rp: Optional[Path],
    findings: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, bytes], Dict[str, str], List[Dict[str, Any]]]:
    patches: List[Dict[str, Any]] = []
    new_bytes_by_rel: Dict[str, bytes] = {}
    diffs_by_rel: Dict[str, str] = {}
    skipped: List[Dict[str, Any]] = []

    if rp is None:
        return patches, new_bytes_by_rel, diffs_by_rel, skipped

    seen_locs: Set[str] = set()
    for f in findings:
        if f.get("code") != "MERS_MATTE_VIOLATION":
            continue
        loc = str(f.get("location", ""))
        if not loc or loc in seen_locs:
            continue
        seen_locs.add(loc)

        mers_path = rp / loc
        if not mers_path.is_file():
            skipped.append({"code": "MERS_MATTE_VIOLATION", "location": loc, "reason": "file_not_found"})
            continue

        rel = mers_path.relative_to(root).as_posix()
        try:
            mers_info = pa._decode_png(mers_path, load_pixels=True)
        except (OSError, ValueError, zlib.error) as exc:
            skipped.append({"code": "MERS_MATTE_VIOLATION", "location": rel, "reason": f"png_decode_error: {exc}"})
            continue
        if mers_info.pixels is None:
            skipped.append({"code": "MERS_MATTE_VIOLATION", "location": rel, "reason": "unsupported_png_encoding"})
            continue

        # Pair with sibling albedo PNG for translucent pixel masking (matches pbr_audit_alpha).
        al_pixels: Optional[List[Tuple[int, int, int, int]]] = None
        if mers_path.name.endswith("_mers.png"):
            al_path = mers_path.parent / (mers_path.name[: -len("_mers.png")] + ".png")
        elif mers_path.name.endswith("_mer.png"):
            al_path = mers_path.parent / (mers_path.name[: -len("_mer.png")] + ".png")
        else:
            al_path = None
        if al_path is not None and al_path.is_file():
            try:
                al_info = pa._decode_png(al_path, load_pixels=True)
                if al_info.pixels is not None and (al_info.width, al_info.height) == (mers_info.width, mers_info.height):
                    al_pixels = al_info.pixels
            except (OSError, ValueError, zlib.error):
                al_pixels = None

        old_bytes = mers_path.read_bytes()
        clamped_pixels, stats = clamp_mers_matte_pixels(mers_info.pixels, al_pixels)
        if stats["pixels_modified"] == 0:
            continue
        new_bytes = _encode_png_rgba(mers_info.width, mers_info.height, clamped_pixels)
        stats["width"] = mers_info.width
        stats["height"] = mers_info.height
        stats["bytes_before"] = len(old_bytes)
        stats["bytes_after"] = len(new_bytes)
        stats["bytes_delta"] = len(new_bytes) - len(old_bytes)
        stats["sha256_before"] = _sha256_bytes(old_bytes)
        stats["sha256_after"] = _sha256_bytes(new_bytes)

        old_summary = (
            f"mode={mers_info.mode} size={mers_info.width}x{mers_info.height} bytes={len(old_bytes)}\n"
            f"R(metalness)=[{stats['r_range_before'][0]}, {stats['r_range_before'][1]}] "
            f"(over_metal={stats['metalness_clamped_pixels']}/{stats['total_opaque_pixels']})\n"
            f"B(roughness)=[{stats['b_range_before'][0]}, {stats['b_range_before'][1]}] "
            f"(glossy={stats['roughness_clamped_pixels']}/{stats['total_opaque_pixels']})\n"
        )
        new_summary = (
            f"mode=RGBA size={mers_info.width}x{mers_info.height} bytes={len(new_bytes)}\n"
            f"R(metalness)=[{stats['r_range_after'][0]}, {stats['r_range_after'][1]}] "
            f"(cap={MATTE_METAL_CAP}, over_metal=0/{stats['total_opaque_pixels']})\n"
            f"B(roughness)=[{stats['b_range_after'][0]}, {stats['b_range_after'][1]}] "
            f"(floor={MATTE_ROUGH_FLOOR}, glossy=0/{stats['total_opaque_pixels']})\n"
        )
        diff = _unified_diff(old_summary, new_summary, rel)

        new_bytes_by_rel[rel] = new_bytes
        diffs_by_rel[rel] = diff
        patches.append(
            {
                "code": "MERS_MATTE_VIOLATION",
                "stage": "pbr",
                "file": rel,
                "location": rel,
                "op": "clamp_mers_matte",
                "safe_rewrite": True,
                "summary": (
                    f"Clamped {stats['pixels_modified']}/{stats['total_opaque_pixels']} opaque pixels "
                    f"(metal_clamped={stats['metalness_clamped_pixels']}, rough_clamped={stats['roughness_clamped_pixels']}; "
                    f"bytes {len(old_bytes)} -> {len(new_bytes)})."
                ),
                "details": stats,
                "unified_diff": diff,
            }
        )

    return patches, new_bytes_by_rel, diffs_by_rel, skipped


# ---------------------------------------------------------------------------
# Fixer (d): MISSING_LANG_KEY draft .lang entries
# ---------------------------------------------------------------------------

def _humanize_identifier(kind: str, ident: str) -> str:
    local = ident.split(":", 1)[1] if ":" in ident else ident
    title = " ".join(part.capitalize() for part in local.replace("-", "_").split("_") if part) or ident
    if kind == "spawn_egg":
        return f"Spawn {title}"
    return title


def _plan_lang_fixes(
    root: Path,
    rp: Optional[Path],
    findings: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, bytes], Dict[str, str]]:
    patches: List[Dict[str, Any]] = []
    new_bytes_by_rel: Dict[str, bytes] = {}
    diffs_by_rel: Dict[str, str] = {}
    if rp is None:
        return patches, new_bytes_by_rel, diffs_by_rel

    entries: Dict[str, Tuple[str, str, str]] = {}  # key -> (kind, ident, draft_value)
    for f in findings:
        if f.get("code") != "MISSING_LANG_KEY":
            continue
        details = f.get("details") or {}
        candidates = details.get("expected_keys") or []
        if not candidates or not isinstance(candidates[0], str):
            continue
        key = candidates[0]
        kind = str(details.get("kind", "item"))
        ident = str(details.get("identifier", key))
        entries[key] = (kind, ident, _humanize_identifier(kind, ident))

    if not entries:
        return patches, new_bytes_by_rel, diffs_by_rel

    lang_path = rp / "texts" / "en_US.lang"
    rel = lang_path.relative_to(root).as_posix()
    old_text = lang_path.read_text(encoding="utf-8") if lang_path.is_file() else ""
    existing_keys = {
        line.split("=", 1)[0].strip()
        for line in old_text.splitlines()
        if line.strip() and not line.strip().startswith("#") and "=" in line
    }

    lines_to_add: List[str] = []
    added_items: List[Tuple[str, str, str, str]] = []
    for key in sorted(entries):
        if key in existing_keys:
            continue
        kind, ident, draft_val = entries[key]
        lines_to_add.append(f"{key}={draft_val}")
        added_items.append((key, kind, ident, draft_val))

    if not lines_to_add:
        return patches, new_bytes_by_rel, diffs_by_rel

    header = "# Auto-generated draft lang entries (review display names)"
    prefix = old_text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    block_lines = ([header] if header not in prefix else []) + lines_to_add
    new_text = prefix + "\n".join(block_lines) + "\n"
    diff = _unified_diff(old_text, new_text, rel)
    new_bytes_by_rel[rel] = new_text.encode("utf-8")
    diffs_by_rel[rel] = diff

    for key, kind, ident, draft_val in added_items:
        patches.append(
            {
                "code": "MISSING_LANG_KEY",
                "stage": "bp",
                "file": rel,
                "location": f"{rel}:{key}",
                "op": "append_draft_lang_key",
                "safe_rewrite": True,
                "summary": f"Added draft lang entry '{key}={draft_val}' for {kind} '{ident}'.",
                "details": {
                    "kind": kind,
                    "identifier": ident,
                    "key": key,
                    "draft_value": draft_val,
                },
                "unified_diff": diff,
            }
        )

    return patches, new_bytes_by_rel, diffs_by_rel


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _apply_file_map(dest_root: Path, files: Dict[str, bytes]) -> None:
    for rel, content in sorted(files.items()):
        out_path = dest_root / rel
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(content)


def _validate_out_dir(source: Path, out_dir: Path) -> None:
    src_r = source.resolve()
    out_r = out_dir.resolve()
    if out_r == src_r:
        raise ValueError(f"Refusing to mutate source pack in place: --out-dir equals source ({src_r})")
    try:
        out_r.relative_to(src_r)
    except ValueError:
        return
    raise ValueError(f"Refusing to write --out-dir inside source pack ({out_r} is inside {src_r})")


def autofix_pack(
    source_pack: Path,
    *,
    out_dir: Optional[Path] = None,
    dry_run: bool = True,
    apply_codes: Optional[Sequence[str]] = None,
    seed_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """Plan (and optionally write to `out_dir`) deterministic rung-0 autofix patches.

    Always leaves `source_pack` completely unmodified. Re-runs `rung0_gate_runner`
    on the patched copy (temporary directory when `dry_run=True`, or `out_dir`
    when `dry_run=False`) to verify the exact before -> after finding delta.
    """
    if not source_pack.exists() or not source_pack.is_dir():
        raise FileNotFoundError(f"Source pack directory not found: {source_pack}")

    if out_dir is not None and not dry_run:
        _validate_out_dir(source_pack, out_dir)
    if out_dir is None and not dry_run:
        raise ValueError("Explicit --out-dir is required when dry_run=False (never mutates source in place).")

    enabled = _normalize_codes(apply_codes)
    bp, rp, layout = _detect_layout(source_pack)
    seed_basis = seed_prefix if seed_prefix is not None else source_pack.resolve().as_posix()

    # 1. Baseline audit (strictly read-only).
    before_verdict = _run_gate_on_pack(source_pack, layout)
    before_findings = _flatten_findings(before_verdict)
    before_by_code = dict(sorted(Counter(f["code"] for f in before_findings).items()))

    # 2. Plan deterministic patches for enabled auto-fixable codes.
    all_patches: List[Dict[str, Any]] = []
    all_files: Dict[str, bytes] = {}
    all_diffs: Dict[str, str] = {}
    skipped_patches: List[Dict[str, Any]] = []

    if "INVALID_MANIFEST_UUID" in enabled:
        p, fb, df = _plan_manifest_uuid_fixes(source_pack, bp, rp, seed_basis)
        all_patches.extend(p)
        all_files.update(fb)
        all_diffs.update(df)

    if "DEPRECATED_MOLANG_QUERY" in enabled:
        p, fb, df = _plan_molang_fixes(source_pack, bp, rp)
        all_patches.extend(p)
        all_files.update(fb)
        all_diffs.update(df)

    if "MERS_MATTE_VIOLATION" in enabled:
        p, fb, df, sk = _plan_mers_matte_fixes(source_pack, rp, before_findings)
        all_patches.extend(p)
        all_files.update(fb)
        all_diffs.update(df)
        skipped_patches.extend(sk)

    if "MISSING_LANG_KEY" in enabled:
        p, fb, df = _plan_lang_fixes(source_pack, rp, before_findings)
        all_patches.extend(p)
        all_files.update(fb)
        all_diffs.update(df)

    # Sort patches deterministically and assign sequential IDs.
    all_patches.sort(key=lambda x: (x["code"], x["file"], x["location"], x["op"]))
    for idx, patch in enumerate(all_patches, start=1):
        patch["patch_id"] = f"P{idx:04d}"

    # 3. Apply patches to destination copy (real out_dir or ephemeral tempdir) and re-verify.
    written = False
    if not dry_run and out_dir is not None:
        if out_dir.exists():
            shutil.rmtree(out_dir)
        shutil.copytree(source_pack, out_dir)
        _apply_file_map(out_dir, all_files)
        after_verdict = _run_gate_on_pack(out_dir, layout)
        written = True
    else:
        with tempfile.TemporaryDirectory(prefix="forge2_autofix_verify_") as tmp:
            verify_root = Path(tmp) / "copy"
            shutil.copytree(source_pack, verify_root)
            _apply_file_map(verify_root, all_files)
            after_verdict = _run_gate_on_pack(verify_root, layout)

    after_findings = _flatten_findings(after_verdict)
    after_by_code = dict(sorted(Counter(f["code"] for f in after_findings).items()))

    all_codes = sorted(set(before_by_code) | set(after_by_code))
    fixed_by_code: Dict[str, int] = {}
    for code in all_codes:
        delta = before_by_code.get(code, 0) - after_by_code.get(code, 0)
        if delta > 0:
            fixed_by_code[code] = delta

    before_fail = sum(1 for f in before_findings if f.get("severity") == "FAIL")
    before_warn = sum(1 for f in before_findings if f.get("severity") == "WARN")
    after_fail = sum(1 for f in after_findings if f.get("severity") == "FAIL")
    after_warn = sum(1 for f in after_findings if f.get("severity") == "WARN")
    fixed_count = max(0, len(before_findings) - len(after_findings))

    deterministic_payload = {
        "patches": all_patches,
        "diffs_by_file": dict(sorted(all_diffs.items())),
        "before_by_code": before_by_code,
        "after_by_code": after_by_code,
    }
    patch_manifest_sha256 = _sha256_bytes(
        json.dumps(deterministic_payload, sort_keys=True).encode("utf-8")
    )

    return {
        "schema": SCHEMA_VERSION,
        "dry_run": bool(dry_run),
        "written": written,
        "source_pack": str(source_pack),
        "out_dir": str(out_dir) if out_dir is not None else None,
        "layout": layout,
        "seed_basis": seed_basis,
        "enabled_codes": sorted(enabled),
        "patch_manifest_sha256": patch_manifest_sha256,
        "delta": {
            "status_before": before_verdict["status"],
            "status_after": after_verdict["status"],
            "findings_before": len(before_findings),
            "findings_after": len(after_findings),
            "fail_before": before_fail,
            "fail_after": after_fail,
            "warn_before": before_warn,
            "warn_after": after_warn,
            "fixed_count": fixed_count,
            "remaining_count": len(after_findings),
            "patches_generated": len(all_patches),
            "files_modified": len(all_files),
            "fixed_by_code": fixed_by_code,
            "before_by_code": before_by_code,
            "after_by_code": after_by_code,
        },
        "files_modified": sorted(all_files),
        "patches": all_patches,
        "skipped_patches": skipped_patches,
        "diffs_by_file": dict(sorted(all_diffs.items())),
        "remaining_findings": after_findings,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic rung-0 auto-fixer & before/after patch verifier (alpha)."
    )
    parser.add_argument("source_pack", type=Path, help="Source pack directory (never modified in place).")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Destination directory for patched copy (required to write files; source is never mutated).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate & verify patches in a temp copy without writing --out-dir (default when --out-dir is omitted).",
    )
    parser.add_argument(
        "--codes",
        default=None,
        help="Comma-separated subset of defect codes to fix (default: all 4 auto-fixable codes).",
    )
    parser.add_argument(
        "--seed-prefix",
        default=None,
        help="Optional explicit seed prefix for UUIDv4 generation (default: resolved source pack path).",
    )
    parser.add_argument(
        "--manifest-out",
        type=Path,
        default=None,
        help="Optional path to write structured JSON patch manifest.",
    )
    parser.add_argument(
        "--diff-out",
        type=Path,
        default=None,
        help="Optional path to write concatenated unified diff patches.",
    )
    args = parser.parse_args(argv)

    effective_dry_run = True if args.dry_run or args.out_dir is None else False
    apply_codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None

    try:
        manifest = autofix_pack(
            args.source_pack,
            out_dir=args.out_dir,
            dry_run=effective_dry_run,
            apply_codes=apply_codes,
            seed_prefix=args.seed_prefix,
        )
        payload = json.dumps(manifest, indent=2) + "\n"
        if args.manifest_out is not None:
            args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
            args.manifest_out.write_text(payload, encoding="utf-8")
        if args.diff_out is not None:
            args.diff_out.parent.mkdir(parents=True, exist_ok=True)
            diff_text = "\n".join(manifest["diffs_by_file"].values())
            args.diff_out.write_text(diff_text, encoding="utf-8")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(json.dumps({"schema": SCHEMA_VERSION, "status": "ERROR", "error": str(exc)}, indent=2) + "\n")
        return 3

    if args.manifest_out is not None:
        summary = {
            "schema": SCHEMA_VERSION,
            "dry_run": manifest["dry_run"],
            "written": manifest["written"],
            "patch_manifest_sha256": manifest["patch_manifest_sha256"],
            "delta": manifest["delta"],
            "manifest_out": str(args.manifest_out),
        }
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
