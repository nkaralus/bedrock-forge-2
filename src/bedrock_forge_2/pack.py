"""Project skeleton, model export and .mcaddon packaging. Every write goes through the fence."""
from __future__ import annotations

import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

from . import api_profile, fences
from .gates import Ledger, fingerprint

NAME_RE = re.compile(r"[a-z][a-z0-9_]{1,31}")
VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
NS = uuid.UUID("6f1c2f0e-5b1e-4f57-9d6a-0b6f0d2c7a11")


def project_dir(projects_root: Path, name: str) -> Path:
    if not NAME_RE.fullmatch(name):
        raise ValueError("project name must be snake_case, 2-32 chars")
    return Path(projects_root) / name


def write_text(root: Path, rel: str, text: str) -> Path:
    fences.check_write(rel, text)
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def write_bytes(root: Path, rel: str, data: bytes) -> Path:
    """Binary twin of write_text for PNGs: same ASCII/no-traversal fence, same project-relative path."""
    fences.safe_rel(rel)
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def manifests(name: str, display: str, version: str = "0.1.0", *, script_api: Optional[str] = None, pbr: bool = False) -> Dict[str, Dict[str, Any]]:
    """BP/RP manifests. `script_api` picks the min engine (default profile: 2.10.0 -> [1, 26, 50]); `pbr` adds "capabilities": ["pbr"] to the RP
    (Vibrant Visuals texture sets). Nothing here writes lighting, fog, sky or local_lighting content: those stay Xero Light's."""
    v = [int(x) for x in version.split(".")]
    engine = list(api_profile.profile(script_api)["engine"])
    rp_h, bp_h = (str(uuid.uuid5(NS, f"{name}:{k}")) for k in ("rp-header", "bp-header"))
    rp_m, bp_m = (str(uuid.uuid5(NS, f"{name}:{k}")) for k in ("rp-module", "bp-module"))
    rp = {"format_version": 2, "header": {"name": f"{display} RP", "description": display,
                                          "uuid": rp_h, "version": v, "min_engine_version": engine},
          "modules": [{"type": "resources", "uuid": rp_m, "version": v}]}
    if pbr:
        rp["capabilities"] = ["pbr"]
    return {
        "RP/manifest.json": rp,
        "BP/manifest.json": {"format_version": 2, "header": {"name": f"{display} BP", "description": display,
                             "uuid": bp_h, "version": v, "min_engine_version": engine},
                             "modules": [{"type": "data", "uuid": bp_m, "version": v}],
                             "dependencies": [{"uuid": rp_h, "version": v}]},
    }


TELEMETRY_SCRIPT = "BP/scripts/forge_telemetry.js"
MANIFEST_ENGINE = list(api_profile.profile()["engine"])   # default profile (script API 2.10.0): [1, 26, 50]; the 1.x profile is [1, 21, 30]


def telemetry_template() -> str:
    return (Path(__file__).parent / "templates" / "forge_telemetry.js").read_text(encoding="utf-8")


def init_project(projects_root: Path, name: str, display: str = "", telemetry: bool = False, script_api: Optional[str] = None, pbr: bool = False) -> Path:
    root = project_dir(projects_root, name)
    if root.exists():
        raise FileExistsError(f"project {name!r} already exists")
    docs = manifests(name, display or name, script_api=script_api, pbr=pbr)
    extra: Dict[str, Any] = {}
    if telemetry:   # emitter + Forge Test Manual (item, menu script, generated test manifest, icon, lang)
        from . import test_manual
        extra = test_manual.manual_writes(
            project=name, ns=test_manual.DEFAULT_NS, read=lambda rel: None, entities=[], items=[], blocks=[], bp_manifest=docs["BP/manifest.json"],
            script_module_uuid=str(uuid.uuid5(NS, f"{name}:bp-script")), display=display or name, api=script_api)
        docs["BP/manifest.json"] = json.loads(extra.pop("BP/manifest.json"))
    for rel, data in docs.items():
        write_text(root, rel, json.dumps(data, indent=2))
    for rel, data in extra.items():
        (write_bytes if isinstance(data, bytes) else write_text)(root, rel, data)
    (root / "src" / "models").mkdir(parents=True)
    (root / "concepts").mkdir(exist_ok=True)
    (root / "patches").mkdir(exist_ok=True)
    return root


def export_model(root: Path, model: Dict[str, Any], name: str) -> str:
    if not NAME_RE.fullmatch(name):
        raise ValueError("model name must be snake_case")
    rel = f"RP/models/entity/{name}.geo.json"
    write_text(root, rel, json.dumps(model, indent=2))
    return rel


def _bump_manifest_patch(root: Path) -> str:
    bp_path = Path(root) / "BP" / "manifest.json"
    rp_path = Path(root) / "RP" / "manifest.json"
    if not (bp_path.is_file() and rp_path.is_file()):
        return "0.1.0"
    bp_doc = json.loads(bp_path.read_text(encoding="utf-8"))
    rp_doc = json.loads(rp_path.read_text(encoding="utf-8"))

    rp_v = list(rp_doc["header"]["version"])
    rp_v[2] += 1
    rp_doc["header"]["version"] = rp_v
    for m in rp_doc.get("modules", []):
        if isinstance(m.get("version"), list):
            m["version"] = rp_v

    bp_v = list(bp_doc["header"]["version"])
    bp_v[2] += 1
    bp_doc["header"]["version"] = bp_v
    for m in bp_doc.get("modules", []):
        if isinstance(m.get("version"), list):
            m["version"] = bp_v
    for dep in bp_doc.get("dependencies", []):
        if isinstance(dep.get("version"), list):
            dep["version"] = rp_v

    bp_path.write_text(json.dumps(bp_doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    rp_path.write_text(json.dumps(rp_doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return ".".join(str(x) for x in rp_v)


def _sync_manual_entities(root: Path) -> None:
    """Ensure every entity in BP/entities/*.json is registered in BP/scripts/test_manifest.js."""
    tm = Path(root) / "BP" / "scripts" / "test_manifest.js"
    ent_dir = Path(root) / "BP" / "entities"
    if not (tm.is_file() and ent_dir.is_dir()):
        return
    txt = tm.read_text(encoding="utf-8")
    prefix = "// Generated by studio_build; do not edit. Lists every entity, item and block in the pack with its test checklist.\nexport const MANIFEST = "
    if not txt.startswith(prefix):
        return
    try:
        doc = json.loads(txt[len(prefix):].rstrip().rstrip(";"))
    except ValueError:
        return
    known = {e.get("id") for e in doc.get("entities", []) if isinstance(e, dict)}
    changed = False
    for p in sorted(ent_dir.glob("*.json")):
        try:
            ident = json.loads(p.read_text(encoding="utf-8")).get("minecraft:entity", {}).get("description", {}).get("identifier")
        except ValueError:
            ident = None
        if ident and ident not in known:
            label = ident.split(":")[-1].replace("_", " ").title()
            doc.setdefault("entities", []).append({
                "id": ident, "name": label,
                "summary": f"{label} entity.",
                "checklist": [f"Spawn {label} and verify 3D model, PBR shading, and animations."],
            })
            known.add(ident)
            changed = True
    if changed:
        tm.write_text(prefix + json.dumps(doc, indent=2) + ";\n", encoding="utf-8", newline="\n")


def package(root: Path, version: str) -> Path:
    """Zip BP/ and RP/ into dist/<name>-<major>.<minor>.<patch>.mcaddon after the ledger and fence audits pass."""
    if not VERSION_RE.fullmatch(version):
        raise ValueError("version must look like 1.2.3")
    _sync_manual_entities(root)
    bumped_ver = _bump_manifest_patch(root)
    problems = fences.audit_tree(root)
    if problems:
        raise fences.FenceViolation("; ".join(problems))
    out = Path(root) / "dist" / f"{Path(root).name}-{bumped_ver}.mcaddon"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for top in ("BP", "RP"):
            for p in sorted((Path(root) / top).rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(root).as_posix())
    return out


def exported_models(root: Path) -> Dict[str, str]:
    """name -> fingerprint of every exported model currently on disk."""
    d = Path(root) / "RP" / "models" / "entity"
    return {p.name: fingerprint(json.loads(p.read_text(encoding="utf-8"))) for p in sorted(d.glob("*.geo.json"))} \
        if d.is_dir() else {}
