"""Deterministic Bedrock ContentLog parser and auto-ticket emitter (Phase 2.6).

Reads a specified ContentLog*.txt (or the newest in %APPDATA%\\Minecraft Bedrock\\logs\\),
groups [Script]/[Scripting], [Animation], [Molang], and [PBR]/[Texture] warnings and errors
by pack/identifier, and emits compact structured JSON auto-tickets + a plain summary.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

_LOG_LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2})\[(?P<category>[^\]]+)\]\[(?P<severity>[^\]]+)\]\s*-?\s*(?P<msg>.*)$"
)
_PACK_PATH_RE = re.compile(
    r"(?:development_behavior_packs|development_resource_packs|behavior_packs|resource_packs)[/\\](?P<pack>[A-Za-z0-9_.-]+)"
)
_BRACKET_PACK_RE = re.compile(r"\[(?P<pack>[A-Za-z0-9_.-]+)\s+(?:BP|RP)\]")
_NS_ID_RE = re.compile(r"\b(?P<ns>[a-z][a-z0-9_]{1,31}):(?P<id>[a-z][a-z0-9_.-]{1,63})\b")
_TELEMETRY_PREFIXES = ("FORGE_TEL ", "[FORGE_TELEMETRY]")

_CATEGORY_MAP = {
    "script": "Script",
    "scripting": "Script",
    "animation": "Animation",
    "molang": "Molang",
    "pbr": "PBR",
    "texture": "Texture",
    "textures": "Texture",
}

_SEVERITY_SET = {"error", "warning", "warn"}


def default_logs_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "Minecraft Bedrock" / "logs"


def find_newest_content_log(logs_dir: Optional[Path] = None) -> Path:
    d = logs_dir or default_logs_dir()
    if not d.is_dir():
        raise FileNotFoundError(f"ContentLog directory not found: {d}")
    candidates = sorted(d.glob("ContentLog*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError(f"No ContentLog*.txt files found in {d}")
    return candidates[0]


def _normalize_category(raw: str) -> Optional[str]:
    return _CATEGORY_MAP.get(raw.strip().lower())


def _normalize_severity(raw: str) -> Optional[str]:
    s = raw.strip().lower()
    if s == "warn":
        return "warning"
    if s in _SEVERITY_SET:
        return s
    return None


def _extract_pack_and_id(msg: str) -> Tuple[str, Optional[str]]:
    m_path = _PACK_PATH_RE.search(msg)
    if m_path:
        pack = m_path.group("pack")
        m_id = _NS_ID_RE.search(msg)
        ident = f"{m_id.group('ns')}:{m_id.group('id')}" if m_id else None
        return pack, ident
    m_brk = _BRACKET_PACK_RE.search(msg)
    if m_brk:
        return m_brk.group("pack"), None
    m_ns = _NS_ID_RE.search(msg)
    if m_ns:
        ns = m_ns.group("ns")
        ident = f"{ns}:{m_ns.group('id')}"
        return ns, ident
    return "unattributed", None


def _diagnose_cause_and_fix(category: str, msg: str) -> Tuple[str, str]:
    low = msg.lower()
    if category == "Animation":
        if "required child" in low and "not found" in low:
            return (
                "Empty or invalid animations list in animation_controller state",
                "Populate a valid animation short name or remove the empty animations array in RP/animation_controllers/*.json",
            )
        return (
            "Animation controller or animation timeline validation fault",
            "Verify animation short names, bone names, and format_version 1.10.0 in RP/animations/ and RP/animation_controllers/",
        )
    if category == "Molang":
        if "friendly name" in low and "not found" in low:
            return (
                "Render controller references an undeclared geometry, texture, or material short name",
                "Declare the missing friendly name in RP/entity/*.entity.json description tables",
            )
        if "unknown variable" in low or "unhandled request" in low:
            return (
                "Uninitialized custom v.* / variable.* Molang variable",
                "Initialize with v.x = v.x ?? 0.0 in creation_expression and pass a complete MolangVariableMap on spawnParticle",
            )
        return (
            "Molang expression or query fault",
            "Use official Bedrock Molang queries only and verify syntax in entity/animation/particle JSON",
        )
    if category == "Script":
        if "-beta" in low or "not found" in low or "cannot read" in low:
            return (
                "Script runtime exception or unsupported API dependency",
                "Pin stable @minecraft/server 2.x APIs (no -beta) and guard nullable entity/world lookups",
            )
        return (
            "Bedrock scripting warning or error",
            "Inspect BP/scripts/*.js stack trace and verify @minecraft/server 2.x stable API usage",
        )
    if category in ("PBR", "Texture"):
        if "normal" in low and "heightmap" in low:
            return (
                "Both normal and heightmap specified in one .texture_set.json",
                "Wire exactly one relief layer (normal or heightmap) in *.texture_set.json",
            )
        return (
            "PBR texture_set or missing texture asset",
            "Ensure color PNG, *_mers.png, and relief map exist and are referenced in *.texture_set.json",
        )
    return ("ContentLog diagnostic", "Inspect referenced pack file")


def parse_content_log_lines(lines: Iterable[str]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for line_no, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r\n")
        m = _LOG_LINE_RE.match(line)
        if not m:
            continue
        category = _normalize_category(m.group("category"))
        severity = _normalize_severity(m.group("severity"))
        if not category or not severity:
            continue
        msg = m.group("msg").strip()
        if any(msg.startswith(pfx) for pfx in _TELEMETRY_PREFIXES):
            continue
        pack, ident = _extract_pack_and_id(msg)
        cause, fix = _diagnose_cause_and_fix(category, msg)
        findings.append({
            "line": line_no,
            "time": m.group("time"),
            "category": category,
            "severity": severity,
            "pack": pack,
            "identifier": ident,
            "message": msg,
            "cause": cause,
            "fix": fix,
        })
    return findings


def analyze_content_log(log_path: Optional[Path] = None, *, logs_dir: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(log_path) if log_path else find_newest_content_log(logs_dir)
    if not target.is_file():
        raise FileNotFoundError(f"ContentLog file not found: {target}")
    text = target.read_text(encoding="utf-8", errors="replace")
    findings = parse_content_log_lines(text.splitlines())

    by_pack: Dict[str, Dict[str, Any]] = {}
    ticket_map: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}

    for f in findings:
        pack = f["pack"]
        entry = by_pack.setdefault(pack, {
            "errors": 0,
            "warnings": 0,
            "categories": defaultdict(int),
            "identifiers": [],
            "items": [],
        })
        if f["severity"] == "error":
            entry["errors"] += 1
        else:
            entry["warnings"] += 1
        entry["categories"][f["category"]] += 1
        if f["identifier"] and f["identifier"] not in entry["identifiers"]:
            entry["identifiers"].append(f["identifier"])
        entry["items"].append({
            "line": f["line"],
            "time": f["time"],
            "category": f["category"],
            "severity": f["severity"],
            "identifier": f["identifier"],
            "message": f["message"],
        })

        tkey = (pack, f["category"], f["severity"], f["cause"])
        if tkey not in ticket_map:
            ticket_map[tkey] = {
                "pack": pack,
                "category": f["category"],
                "severity": f["severity"],
                "count": 0,
                "cause": f["cause"],
                "fix": f["fix"],
                "identifiers": [],
                "sample_line": f["line"],
                "sample_message": f["message"],
            }
        t = ticket_map[tkey]
        t["count"] += 1
        if f["identifier"] and f["identifier"] not in t["identifiers"]:
            t["identifiers"].append(f["identifier"])

    for p_entry in by_pack.values():
        p_entry["categories"] = dict(p_entry["categories"])

    total_errors = sum(1 for f in findings if f["severity"] == "error")
    total_warnings = sum(1 for f in findings if f["severity"] == "warning")
    mtime = datetime.fromtimestamp(target.stat().st_mtime, tz=timezone.utc).isoformat()

    pack_parts = [
        f"{p} ({v['errors']}e/{v['warnings']}w)"
        for p, v in sorted(by_pack.items())
    ]
    summary = (
        f"{target.name}: {total_errors} errors, {total_warnings} warnings across {len(by_pack)} pack(s)"
        + (f" [{', '.join(pack_parts)}]" if pack_parts else " [clean]")
    )

    return {
        "ok": total_errors == 0,
        "source_log": str(target),
        "log_mtime_utc": mtime,
        "total_errors": total_errors,
        "total_warnings": total_warnings,
        "by_pack": by_pack,
        "auto_tickets": list(ticket_map.values()),
        "summary": summary,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Bedrock ContentLog*.txt and emit structured pack-grouped diagnostics.")
    ap.add_argument("--log", type=Path, default=None, help="Path to a specific ContentLog*.txt (defaults to newest in %%APPDATA%%\\Minecraft Bedrock\\logs).")
    ap.add_argument("--plain", action="store_true", help="Print plain-text summary instead of JSON.")
    args = ap.parse_args(argv)

    res = analyze_content_log(args.log)
    if args.plain:
        print(res["summary"])
        for t in res["auto_tickets"]:
            print(f"  - [{t['severity'].upper()}][{t['category']}] {t['pack']} (x{t['count']}): {t['cause']} -> {t['fix']}")
    else:
        print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
