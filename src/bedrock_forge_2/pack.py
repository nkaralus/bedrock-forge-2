"""Project skeleton, model export and .mcaddon packaging. Every write goes through the fence."""
from __future__ import annotations

import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict

from . import fences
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


def manifests(name: str, display: str, version: str = "0.1.0") -> Dict[str, Dict[str, Any]]:
    v = [int(x) for x in version.split(".")]
    rp_h, bp_h = (str(uuid.uuid5(NS, f"{name}:{k}")) for k in ("rp-header", "bp-header"))
    rp_m, bp_m = (str(uuid.uuid5(NS, f"{name}:{k}")) for k in ("rp-module", "bp-module"))
    return {
        "RP/manifest.json": {"format_version": 2, "header": {"name": f"{display} RP", "description": display,
                             "uuid": rp_h, "version": v, "min_engine_version": list(MANIFEST_ENGINE)},
                             "modules": [{"type": "resources", "uuid": rp_m, "version": v}]},
        "BP/manifest.json": {"format_version": 2, "header": {"name": f"{display} BP", "description": display,
                             "uuid": bp_h, "version": v, "min_engine_version": list(MANIFEST_ENGINE)},
                             "modules": [{"type": "data", "uuid": bp_m, "version": v}],
                             "dependencies": [{"uuid": rp_h, "version": v}]},
    }


TELEMETRY_SCRIPT = "BP/scripts/forge_telemetry.js"
MANIFEST_ENGINE = [1, 21, 30]   # PBR texture sets (metalness_emissive_roughness_subsurface) need 1.21.30


def telemetry_template() -> str:
    return (Path(__file__).parent / "templates" / "forge_telemetry.js").read_text(encoding="utf-8")


def init_project(projects_root: Path, name: str, display: str = "", telemetry: bool = False) -> Path:
    root = project_dir(projects_root, name)
    if root.exists():
        raise FileExistsError(f"project {name!r} already exists")
    docs = manifests(name, display or name)
    extra: Dict[str, Any] = {}
    if telemetry:   # emitter + Forge Test Manual (item, menu script, generated test manifest, icon, lang)
        from . import test_manual
        extra = test_manual.manual_writes(
            project=name, ns=test_manual.DEFAULT_NS, read=lambda rel: None, entities=[], items=[], blocks=[], bp_manifest=docs["BP/manifest.json"],
            script_module_uuid=str(uuid.uuid5(NS, f"{name}:bp-script")), display=display or name)
        docs["BP/manifest.json"] = json.loads(extra.pop("BP/manifest.json"))
    for rel, data in docs.items():
        write_text(root, rel, json.dumps(data, indent=2))
    for rel, data in extra.items():
        (write_bytes if isinstance(data, bytes) else write_text)(root, rel, data)
    (root / "src" / "models").mkdir(parents=True)
    return root


def export_model(root: Path, model: Dict[str, Any], name: str) -> str:
    if not NAME_RE.fullmatch(name):
        raise ValueError("model name must be snake_case")
    rel = f"RP/models/entity/{name}.geo.json"
    write_text(root, rel, json.dumps(model, indent=2))
    return rel


def _bump_manifest_patch(root: Path) -> None:
    bps = [Path(root) / "BP" / "manifest.json", Path(root) / "RP" / "manifest.json"]
    if not all(p.is_file() for p in bps):
        return
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in bps]
    v = list(docs[0]["header"]["version"])
    v[2] += 1
    for d in docs:
        d["header"]["version"] = v
        for m in d.get("modules", []):
            if isinstance(m.get("version"), list):
                m["version"] = v
        for dep in d.get("dependencies", []):
            if isinstance(dep.get("version"), list):
                dep["version"] = v
    for p, d in zip(bps, docs):
        p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8", newline="\n")


def package(root: Path, version: str) -> Path:
    """Zip BP/ and RP/ into <name>.mcaddon after the ledger and fence audits pass (caller enforces the ledger)."""
    if not VERSION_RE.fullmatch(version):
        raise ValueError("version must look like 1.2.3")
    dist_dir = Path(root) / "dist"
    if dist_dir.is_dir() and any(dist_dir.glob("*.mcaddon")):
        _bump_manifest_patch(root)
    problems = fences.audit_tree(root)
    if problems:
        raise fences.FenceViolation("; ".join(problems))
    out = Path(root) / "dist" / f"{Path(root).name}-{version}.mcaddon"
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
