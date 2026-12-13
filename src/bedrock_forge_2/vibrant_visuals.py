"""Vibrant Visuals (deferred pipeline) resource-pack validator: SOP.md section 6 as code.

Pure CPU, read-only. `validate_rp(path)` returns a list of problem strings (empty = pass).
CLI: python -m bedrock_forge_2.vibrant_visuals <pack_RP> [<pack_BP> ...]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

# Format versions vanilla ships (the engine has no parser for others) and minimums.
PINNED = {"atmospherics": "1.21.40", "color_grading": "1.21.90", "water": "1.21.120"}
MINIMUM = {"lighting": "1.21.80", "local_lighting": "1.21.120", "shadows": "1.21.80", "fogs": "1.16.100", "biomes": "1.21.70"}
ROOT_KEY = {
    "lighting": "minecraft:lighting_settings",
    "color_grading": "minecraft:color_grading_settings",
    "atmospherics": "minecraft:atmosphere_settings",
    "water": "minecraft:water_settings",
    "fogs": "minecraft:fog_settings",
}
# client_biome component -> (inner field, directory the identifier must resolve in)
BIOME_BINDINGS = {
    "minecraft:lighting_identifier": ("lighting_identifier", "lighting"),
    "minecraft:color_grading_identifier": ("color_grading_identifier", "color_grading"),
    "minecraft:atmosphere_identifier": ("atmosphere_identifier", "atmospherics"),
    "minecraft:water_identifier": ("water_identifier", "water"),
    "minecraft:fog_appearance": ("fog_identifier", "fogs"),
}
TONE_MAPPERS = {"reinhard", "reinhard_luma", "reinhard_luminance", "hable", "aces", "generic"}
SHADOW_STYLES = {"soft_shadows", "blocky_shadows"}
LIGHT_TYPES = {"point_light", "static_light"}
POINT_LIGHT_BUDGET = 32
BANNED_IDS = ("electric_spark", "minecraft:rooted_dirt", "getRedstonePower")
KEYFRAME_ONLY = ("moon_mie_strength", "sun_glare_shape")
DEPRECATED = {"point_lights/global.json": "deprecated: use local_lighting/local_lighting.json"}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _ver(v: Any) -> tuple:
    return tuple(int(x) for x in v.split(".")) if isinstance(v, str) and re.fullmatch(r"\d+\.\d+\.\d+", v) else ()


def _load(p: Path, problems: List[str], rel: str) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        problems.append(f"{rel}: invalid JSON ({e})")
        return None


def _is_kf(v: Any) -> bool:
    return isinstance(v, dict) and bool(v) and all(re.fullmatch(r"0(\.\d+)?|1(\.0+)?", k) for k in v)


def _vec3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)


def _check_version(kind: str, doc: Dict[str, Any], rel: str, problems: List[str]) -> None:
    v = doc.get("format_version")
    if not _ver(v):
        problems.append(f"{rel}: format_version missing or not a.b.c")
    elif kind in PINNED and v != PINNED[kind]:
        problems.append(f"{rel}: {kind} format_version must be {PINNED[kind]} (engine has no parser for {v})")
    elif kind in MINIMUM and _ver(v) < _ver(MINIMUM[kind]):
        problems.append(f"{rel}: {kind} needs format_version >= {MINIMUM[kind]}, got {v}")


def _identifiers(rp: Path, kind: str, problems: List[str]) -> Dict[str, str]:
    ids: Dict[str, str] = {}
    for p in sorted((rp / kind).glob("*.json")):
        rel = f"{kind}/{p.name}"
        doc = _load(p, problems, rel)
        if not isinstance(doc, dict):
            continue
        _check_version(kind, doc, rel, problems)
        body = doc.get(ROOT_KEY[kind])
        if not isinstance(body, dict):
            problems.append(f"{rel}: missing {ROOT_KEY[kind]}")
            continue
        ident = (body.get("description") or {}).get("identifier")
        if not isinstance(ident, str) or ":" not in ident:
            problems.append(f"{rel}: description.identifier missing or not namespaced")
            continue
        if ident in ids:
            problems.append(f"{rel}: duplicate identifier {ident} (also {ids[ident]})")
        ids[ident] = rel
        _check_body(kind, body, rel, problems)
    return ids


def _check_body(kind: str, body: Dict[str, Any], rel: str, problems: List[str]) -> None:
    if kind == "color_grading":
        op = (body.get("tone_mapping") or {}).get("operator")
        if op not in TONE_MAPPERS:
            problems.append(f"{rel}: tone_mapping.operator {op!r} not in {sorted(TONE_MAPPERS)}")
        for band, grade in (body.get("color_grading") or {}).items():
            if band == "temperature":
                if grade.get("type") not in ("white_balance", "color_temperature"):
                    problems.append(f"{rel}: temperature.type must be white_balance or color_temperature")
                continue
            for ch in ("contrast", "gain", "gamma", "offset", "saturation"):
                if ch in grade and not _vec3(grade[ch]):
                    problems.append(f"{rel}: {band}.{ch} must be a 3-number array")
    elif kind == "atmospherics":
        for k in KEYFRAME_ONLY:
            if k in body and not _is_kf(body[k]):
                problems.append(f"{rel}: {k} must be a keyframe map")
        for k, v in (body.get("horizon_blend_stops") or {}).items():
            if not _is_kf(v):
                problems.append(f"{rel}: horizon_blend_stops.{k} must be a keyframe map")
    elif kind == "water":
        pc = body.get("particle_concentrations") or {}
        for k, hi in (("cdom", 15), ("chlorophyll", 10), ("suspended_sediment", 300)):
            if k in pc and not (isinstance(pc[k], (int, float)) and 0 <= pc[k] <= hi):
                problems.append(f"{rel}: particle_concentrations.{k} must be 0..{hi}")
    elif kind == "lighting":
        amb = (body.get("ambient") or {}).get("illuminance")
        if isinstance(amb, (int, float)) and not 0 <= amb <= 5:
            problems.append(f"{rel}: ambient.illuminance must be 0..5")
        des = (body.get("emissive") or {}).get("desaturation")
        if des is not None and not (isinstance(des, (int, float)) and 0 <= des <= 1):
            problems.append(f"{rel}: emissive.desaturation must be 0..1")


def _check_shadows(path: Path, rel: str, problems: List[str]) -> None:
    doc = _load(path, problems, rel)
    if not isinstance(doc, dict):
        return
    _check_version("shadows", doc, rel, problems)
    s = doc.get("minecraft:shadow_settings")
    if not isinstance(s, dict):
        problems.append(f"{rel}: missing minecraft:shadow_settings")
        return
    if s.get("shadow_style") not in SHADOW_STYLES:
        problems.append(f"{rel}: shadow_style must be soft_shadows or blocky_shadows")
    if "texel_size" in s and s["texel_size"] not in (16, 32):
        problems.append(f"{rel}: texel_size must be 16 or 32")


_MOLANG_VAR = re.compile(r"\b(?:v|variable)\.([A-Za-z_][A-Za-z0-9_]*)")


def check_particle_molang(rp: Path, problems: List[str]) -> None:
    """SOP: every custom v.* Molang variable in particles/*.json needs a `v.x = v.x ?? 0.0;` default in
    minecraft:particle_initialization.creation_expression (built-in v.particle_* / v.emitter_* are exempt)."""
    for p in sorted((rp / "particles").glob("*.json")) if (rp / "particles").is_dir() else []:
        rel = f"particles/{p.name}"
        doc = _load(p, problems, rel)
        comps = ((doc or {}).get("particle_effect") or {}).get("components") or {}
        init = (comps.get("minecraft:particle_initialization") or {}).get("creation_expression", "")
        body = json.dumps({k: v for k, v in comps.items() if k != "minecraft:particle_initialization"})
        for name in sorted({m for m in _MOLANG_VAR.findall(body) if not m.startswith(("particle_", "emitter_"))}):
            if not re.search(rf"\b(?:v|variable)\.{name}\s*=\s*(?:v|variable)\.{name}\s*\?\?\s*0\.0\s*;", init):
                problems.append(f"{rel}: custom Molang variable v.{name} needs `v.{name} = v.{name} ?? 0.0;` in "
                                "minecraft:particle_initialization.creation_expression (unhandled request for unknown variable)")


def validate_rp(rp_dir: str | Path, extra_dirs: Iterable[str | Path] = ()) -> List[str]:
    rp = Path(rp_dir)
    problems: List[str] = []
    if not (rp / "manifest.json").is_file():
        return [f"{rp}: no manifest.json"]
    manifest = _load(rp / "manifest.json", problems, "manifest.json") or {}
    if "raytraced" in (manifest.get("capabilities") or []):
        problems.append("manifest.json: 'raytraced' (hardware RTX) capability is not Vibrant Visuals")
    if "pbr" not in (manifest.get("capabilities") or []):
        problems.append("manifest.json: capabilities must include 'pbr'")
    if _ver(".".join(map(str, manifest.get("header", {}).get("min_engine_version", [0, 0, 0])))) < (1, 21, 90):
        problems.append("manifest.json: min_engine_version must be >= [1, 21, 90]")
    for rel, why in DEPRECATED.items():
        if (rp / rel).exists():
            problems.append(f"{rel}: {why}")

    ids = {kind: _identifiers(rp, kind, problems) for kind in ROOT_KEY}

    biomes = sorted((rp / "biomes").glob("*.client_biome.json"))
    if (rp / "lighting").is_dir() and not biomes:
        problems.append("biomes/: lighting/ exists but no *.client_biome.json wires it (vanilla per-biome settings win)")
    for p in biomes:
        rel = f"biomes/{p.name}"
        doc = _load(p, problems, rel)
        if not isinstance(doc, dict):
            continue
        _check_version("biomes", doc, rel, problems)
        cb = doc.get("minecraft:client_biome") or {}
        want = p.name[: -len(".client_biome.json")]
        # Vanilla client biomes are `minecraft:<biome>` since the 1.21.100 archive (bare names before that).
        if (cb.get("description") or {}).get("identifier") not in (f"minecraft:{want}", want):
            problems.append(f"{rel}: description.identifier must be 'minecraft:{want}'")
        comps = cb.get("components") or {}
        for comp, (field, kind) in BIOME_BINDINGS.items():
            ref = (comps.get(comp) or {}).get(field)
            if ref is None:
                problems.append(f"{rel}: missing {comp}.{field}")
            elif ref not in ids[kind] and not ref.startswith("minecraft:"):
                problems.append(f"{rel}: {comp} -> {ref!r} resolves to nothing in {kind}/")

    ll = rp / "local_lighting" / "local_lighting.json"
    if ll.is_file():
        doc = _load(ll, problems, "local_lighting/local_lighting.json")
        if isinstance(doc, dict):
            _check_version("local_lighting", doc, "local_lighting/local_lighting.json", problems)
            entries = doc.get("minecraft:local_light_settings") or {}
            points = 0
            for block, e in entries.items():
                if e.get("light_type") not in LIGHT_TYPES:
                    problems.append(f"local_lighting: {block} light_type must be point_light or static_light")
                points += e.get("light_type") == "point_light"
                c = e.get("light_color")
                if not (isinstance(c, str) and HEX.match(c)) and not _vec3(c):
                    problems.append(f"local_lighting: {block} light_color must be #rrggbb or [r,g,b]")
            if points > POINT_LIGHT_BUDGET:
                problems.append(f"local_lighting: {points} point_light entries exceed the budget of {POINT_LIGHT_BUDGET}")

    if (rp / "shadows" / "global.json").is_file():
        _check_shadows(rp / "shadows" / "global.json", "shadows/global.json", problems)
    for sp in manifest.get("subpacks") or []:
        folder = rp / "subpacks" / sp.get("folder_name", "")
        if not folder.is_dir():
            problems.append(f"manifest.json: subpack folder subpacks/{sp.get('folder_name')} missing")
        elif (folder / "shadows" / "global.json").is_file():
            _check_shadows(folder / "shadows" / "global.json", f"subpacks/{sp['folder_name']}/shadows/global.json", problems)

    check_particle_molang(rp, problems)

    for root in [rp, *map(Path, extra_dirs)]:
        for p in sorted(root.rglob("*")):
            if p.suffix in (".json", ".js", ".mjs") and p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")
                for bad in BANNED_IDS:
                    if bad in text:
                        problems.append(f"{p.relative_to(root)}: banned id {bad!r}")
    return problems


def main(argv: List[str]) -> int:
    if not argv:
        print("usage: python -m bedrock_forge_2.vibrant_visuals <pack_RP> [<pack_BP> ...]")
        return 2
    problems = validate_rp(argv[0], argv[1:])
    for p in problems:
        print("FAIL:", p)
    print("OK: Vibrant Visuals pack passes" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
