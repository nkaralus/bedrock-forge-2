"""Pack-wide preflight checks run by package_pack before any .mcaddon is built (pure, read-only).

Checks: (a) readable display names in RP/texts/en_US.lang, (b) referenced textures exist on disk,
(c) custom items declare a valid menu_category, (d) script module versions are stable and consistent
with the manifest min_engine_version, (e) 4-channel MERS texture sets declare format_version >= 1.21.30, (f) client entities that use
controller.render.default declare materials.default and only known materials, (g) every custom entity is spawnable with a spawn egg.
"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import addon_rules, entity_wiring, os_profile, vibrant_visuals

MENU_CATEGORIES = {"construction", "equipment", "items", "nature", "none"}
MIN_SCRIPT_ENGINE = (1, 21, 0)
# Optional lower bounds: {(module, "x.y.z"): (engine major, minor, patch)}. Seed with values verified against
# the Mojang script-API release notes; unknown pairs are not an error.
API_MIN_ENGINE: Dict[Tuple[str, str], Tuple[int, int, int]] = {
    ("@minecraft/server", "2.0.0"): (1, 21, 90),
    ("@minecraft/server", "2.1.0"): (1, 21, 100),
    ("@minecraft/server", "2.2.0"): (1, 21, 110),
    ("@minecraft/server", "2.3.0"): (1, 21, 120),
    ("@minecraft/server", "2.4.0"): (1, 21, 130),
    ("@minecraft/server", "2.5.0"): (1, 26, 0),
    ("@minecraft/server", "2.6.0"): (1, 26, 10),
    ("@minecraft/server", "2.7.0"): (1, 26, 20),
    ("@minecraft/server", "2.8.0"): (1, 26, 30),
    ("@minecraft/server", "2.9.0"): (1, 26, 40),
    ("@minecraft/server", "2.10.0"): (1, 26, 50),
    ("@minecraft/server-ui", "2.0.0"): (1, 21, 90),
    ("@minecraft/server-ui", "2.1.0"): (1, 26, 30),
    ("@minecraft/server-ui", "2.2.0"): (1, 26, 50),
}
STABLE_VER = re.compile(r"^\d+\.\d+\.\d+$")
SCRIPT_MODULES = ("@minecraft/server", "@minecraft/server-ui")
TEX_EXTS = (".png", ".tga")


def _load(p: Path) -> Optional[Dict[str, Any]]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def parse_lang(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("##")[0].rstrip() if "##" in line else line.rstrip()
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _descs(root: Path, folder: str, key: str) -> Iterable[Tuple[str, Dict[str, Any]]]:
    for p in sorted((root / "BP" / folder).rglob("*.json")) if (root / "BP" / folder).is_dir() else []:
        d = _load(p)
        desc = ((d or {}).get(key) or {}).get("description") if d else None
        if isinstance(desc, dict) and isinstance(desc.get("identifier"), str):
            yield p.relative_to(root).as_posix(), desc


def check_lang(root: Path) -> List[str]:
    lang = parse_lang(root / "RP" / "texts" / "en_US.lang")
    errs: List[str] = []

    def need(kind: str, ident: str, keys: List[str]) -> None:
        for k in keys:
            if k in lang:
                v = lang[k]
                if not v or v == k or re.fullmatch(r"(item|tile|entity)\.[\w:.]+", v):
                    errs.append(f"lang: {k} has no readable display name (value {v!r})")
                return
        errs.append(f"lang: {kind} {ident} has no display name in RP/texts/en_US.lang (expected {keys[0]})")

    for _, d in _descs(root, "items", "minecraft:item"):
        i = d["identifier"]
        need("item", i, [f"item.{i}", f"item.{i}.name"])
    for _, d in _descs(root, "blocks", "minecraft:block"):
        i = d["identifier"]
        need("block", i, [f"tile.{i}.name", f"tile.{i}"])
    for _, d in _descs(root, "entities", "minecraft:entity"):
        i = d["identifier"]
        need("entity", i, [f"entity.{i}.name"])
        if d.get("is_spawnable"):
            need("spawn egg", i, [f"item.spawn_egg.entity.{i}.name"])
    return errs


def _tex_exists(root: Path, ref: str) -> bool:
    base = root / "RP" / ref
    return base.is_file() or any(Path(str(base) + e).is_file() for e in TEX_EXTS)


def _flatten(tex: Any) -> List[str]:
    if isinstance(tex, str):
        return [tex]
    if isinstance(tex, list):
        return [r for t in tex for r in _flatten(t)]
    if isinstance(tex, dict):
        return _flatten(tex.get("path", []))
    return []


def check_textures(root: Path) -> List[str]:
    errs: List[str] = []
    for sheet in ("item_texture.json", "terrain_texture.json"):
        d = _load(root / "RP" / "textures" / sheet)
        for name, entry in ((d or {}).get("texture_data") or {}).items():
            for ref in _flatten((entry or {}).get("textures") if isinstance(entry, dict) else entry):
                if not _tex_exists(root, ref):
                    errs.append(f"texture: {sheet} '{name}' -> {ref} not found on disk")
    ent_dir = root / "RP" / "entity"
    for p in sorted(ent_dir.rglob("*.json")) if ent_dir.is_dir() else []:
        d = _load(p)
        desc = ((d or {}).get("minecraft:client_entity") or {}).get("description") or {}
        for key, ref in (desc.get("textures") or {}).items():
            if isinstance(ref, str) and not _tex_exists(root, ref):
                errs.append(f"texture: {p.relative_to(root).as_posix()} '{key}' -> {ref} not found on disk")
    # items/blocks must resolve their icon / terrain names to a sheet entry
    items = (_load(root / "RP" / "textures" / "item_texture.json") or {}).get("texture_data") or {}
    for rel, d in _descs(root, "items", "minecraft:item"):
        comp = ((_load(root / rel) or {}).get("minecraft:item") or {}).get("components") or {}
        icon = comp.get("minecraft:icon")
        name = icon if isinstance(icon, str) else ((icon or {}).get("textures") or {}).get("default") if isinstance(icon, dict) else None
        if name is None:
            errs.append(f"texture: {rel} declares no minecraft:icon")
        elif name not in items:
            errs.append(f"texture: {rel} icon '{name}' missing from item_texture.json")
    return errs


def check_menu_category(root: Path) -> List[str]:
    errs: List[str] = []
    for kind, folder, key, required in (("item", "items", "minecraft:item", True), ("block", "blocks", "minecraft:block", False)):
        for rel, d in _descs(root, folder, key):
            mc = d.get("menu_category")
            if mc is None:
                if required:
                    errs.append(f"menu_category: {rel} missing description.menu_category")
                continue
            cat = mc.get("category") if isinstance(mc, dict) else None
            if cat not in MENU_CATEGORIES:
                errs.append(f"menu_category: {rel} category {cat!r} not in {sorted(MENU_CATEGORIES)}")
            grp = mc.get("group") if isinstance(mc, dict) else None
            if grp is not None and not (isinstance(grp, str) and grp.startswith("itemGroup.name.")):
                errs.append(f"menu_category: {rel} group {grp!r} must start with 'itemGroup.name.'")
    return errs


def check_script_versions(root: Path) -> List[str]:
    m = _load(root / "BP" / "manifest.json")
    if not m:
        return []
    deps = [d for d in m.get("dependencies", []) if isinstance(d, dict) and str(d.get("module_name", "")).startswith("@minecraft/")]
    if not deps:
        return []
    errs: List[str] = []
    eng = (m.get("header") or {}).get("min_engine_version")
    ok_eng = isinstance(eng, list) and len(eng) == 3 and all(isinstance(x, int) for x in eng)
    if not ok_eng:
        errs.append("scripts: BP header.min_engine_version must be [major, minor, patch] when script modules are used")
    elif tuple(eng) < MIN_SCRIPT_ENGINE:
        errs.append(f"scripts: min_engine_version {eng} is below {list(MIN_SCRIPT_ENGINE)} required for script modules")
    for d in deps:
        name, ver = d["module_name"], str(d.get("version", ""))
        if name not in SCRIPT_MODULES:
            continue
        if not STABLE_VER.fullmatch(ver):
            errs.append(f"scripts: {name} version {ver!r} is not a stable x.y.z release (no -beta)")
            continue
        need = API_MIN_ENGINE.get((name, ver))
        if need and ok_eng and tuple(eng) < need:
            errs.append(f"scripts: {name} {ver} needs min_engine_version >= {list(need)}, manifest has {eng}")
    return errs


MERS4_MIN_FORMAT = (1, 21, 30)


def _ver(v: Any) -> Optional[Tuple[int, ...]]:
    if isinstance(v, str) and re.fullmatch(r"\d+\.\d+\.\d+", v):
        return tuple(int(x) for x in v.split("."))
    return None


def check_texture_sets(root: Path) -> List[str]:
    errs: List[str] = []
    tex = root / "RP" / "textures"
    for p in sorted(tex.rglob("*.texture_set.json")) if tex.is_dir() else []:
        d = _load(p)
        ts = (d or {}).get("minecraft:texture_set")
        if isinstance(ts, dict) and "metalness_emissive_roughness_subsurface" in ts:
            v = _ver((d or {}).get("format_version"))
            if v is None or v < MERS4_MIN_FORMAT:
                errs.append(f"texture_set: {p.relative_to(root).as_posix()} uses metalness_emissive_roughness_subsurface with format_version "
                            f"{(d or {}).get('format_version')!r}; it needs '1.21.30' or later")
    return errs


def check_client_entities(root: Path) -> List[str]:
    errs: List[str] = []
    ent_dir = root / "RP" / "entity"
    mat_dir = root / "RP" / "materials"
    custom = entity_wiring.material_names(p.read_text(encoding="utf-8", errors="replace") for p in sorted(mat_dir.rglob("*.material"))) \
        if mat_dir.is_dir() else frozenset()
    known = entity_wiring.KNOWN_MATERIALS | custom
    for p in sorted(ent_dir.rglob("*.json")) if ent_dir.is_dir() else []:
        rel = p.relative_to(root).as_posix()
        desc = (((_load(p) or {}).get("minecraft:client_entity")) or {}).get("description")
        if not isinstance(desc, dict):
            continue
        mats = desc.get("materials") if isinstance(desc.get("materials"), dict) else {}
        controllers = [c if isinstance(c, str) else next(iter(c), "") for c in desc.get("render_controllers", []) if isinstance(c, (str, dict))]
        if entity_wiring.RENDER_CONTROLLER in controllers and "default" not in mats:
            errs.append(f"entity: {rel} uses {entity_wiring.RENDER_CONTROLLER} but declares no materials.default (it would render nothing)")
        for key, name in mats.items():
            if isinstance(name, str) and name not in known:
                errs.append(f"entity: {rel} materials.{key} references unknown material {name!r}")
    return errs


def check_spawn_eggs(root: Path) -> List[str]:
    """Every custom (non-minecraft:) entity must be is_spawnable true, have its spawn egg lang key and visible spawn_egg colors."""
    errs: List[str] = []
    lang = parse_lang(root / "RP" / "texts" / "en_US.lang")
    clients: Dict[str, Dict[str, Any]] = {}
    ent_dir = root / "RP" / "entity"
    for p in sorted(ent_dir.rglob("*.json")) if ent_dir.is_dir() else []:
        desc = (((_load(p) or {}).get("minecraft:client_entity")) or {}).get("description")
        if isinstance(desc, dict) and isinstance(desc.get("identifier"), str):
            clients[desc["identifier"]] = desc
    for rel, d in _descs(root, "entities", "minecraft:entity"):
        i = d["identifier"]
        if i.startswith("minecraft:"):
            continue
        if d.get("is_spawnable") is not True:
            errs.append(f"spawn egg: {rel} ({i}) must declare is_spawnable: true")
        key = f"item.spawn_egg.entity.{i}.name"
        if not lang.get(key):
            errs.append(f"spawn egg: {i} has no {key} in RP/texts/en_US.lang")
        egg = (clients.get(i) or {}).get("spawn_egg")
        if i in clients and not (isinstance(egg, dict) and all(isinstance(egg.get(k), str) and entity_wiring.HEX_RE.fullmatch(egg[k])
                                                                 for k in ("base_color", "overlay_color"))):
            errs.append(f"spawn egg: client entity {i} needs spawn_egg base_color and overlay_color (#rrggbb)")
    return errs


def check_script_v2_and_components(root: Path) -> List[str]:
    """Flag deprecated Script API v1 worldInitialize events and legacy minecraft:custom_components arrays."""
    errs: List[str] = []
    scripts_dir = root / "BP" / "scripts"
    if scripts_dir.is_dir():
        for p in sorted(scripts_dir.rglob("*.js")):
            txt = p.read_text(encoding="utf-8", errors="replace")
            rel = p.relative_to(root).as_posix()
            if "world.beforeEvents.worldInitialize" in txt:
                errs.append(f"scripts: {rel} uses deprecated world.beforeEvents.worldInitialize; use system.beforeEvents.startup")
            if "world.afterEvents.worldInitialize" in txt:
                errs.append(f"scripts: {rel} uses deprecated world.afterEvents.worldInitialize; use world.afterEvents.worldLoad")
    for folder, key in (("blocks", "minecraft:block"), ("items", "minecraft:item")):
        d_dir = root / "BP" / folder
        if not d_dir.is_dir():
            continue
        for p in sorted(d_dir.rglob("*.json")):
            doc = _load(p)
            comps = ((doc or {}).get(key) or {}).get("components")
            if isinstance(comps, dict) and isinstance(comps.get("minecraft:custom_components"), list):
                rel = p.relative_to(root).as_posix()
                errs.append(f"components: {rel} uses legacy minecraft:custom_components array; use flattened Custom Components v2")
    return errs


def check_lighting_and_deferred(root: Path) -> List[str]:
    """Flag deprecated point_lights/global.json and enforce opt-in min_engine_version floors."""
    errs: List[str] = []
    if (root / "RP" / "point_lights" / "global.json").is_file():
        errs.append("lighting: RP/point_lights/global.json is deprecated; use RP/local_lighting/local_lighting.json")

    def _check_floor(floor: Tuple[int, int, int], feature: str) -> None:
        for sub in ("RP", "BP"):
            mf = _load(root / sub / "manifest.json")
            if not mf:
                continue
            eng = (mf.get("header") or {}).get("min_engine_version")
            if not (isinstance(eng, list) and len(eng) == 3 and all(isinstance(x, int) for x in eng)):
                errs.append(f"lighting: {sub}/manifest.json missing valid min_engine_version for {feature} (needs >= {list(floor)})")
            elif tuple(eng) < floor:
                errs.append(f"lighting: {sub}/manifest.json min_engine_version {eng} is below {list(floor)} required by {feature}")

    if (root / "RP" / "local_lighting" / "local_lighting.json").is_file():
        _check_floor((1, 21, 120), "RP/local_lighting/local_lighting.json")
    cubemaps_dir = root / "RP" / "cubemaps"
    if cubemaps_dir.is_dir() and any(cubemaps_dir.glob("*.json")):
        _check_floor((1, 21, 130), "RP/cubemaps/*.json")
    part_dir = root / "RP" / "textures" / "particle"
    if part_dir.is_dir() and any(part_dir.glob("*.texture_set.json")):
        _check_floor((1, 21, 120), "RP/textures/particle/*.texture_set.json")
        rp_mf = _load(root / "RP" / "manifest.json")
        caps = (rp_mf or {}).get("capabilities") or []
        if "pbr" not in caps:
            errs.append("lighting: RP/manifest.json must declare capabilities: ['pbr'] for Vibrant Visuals particle texture sets")
    return errs


def check_entity_behaviors(root: Path) -> List[str]:
    """Flag deprecated 1.26+ entity behavior fields (look_at_player min/max_look_time, scalar attack_interval)."""
    errs: List[str] = []
    ent_dir = root / "BP" / "entities"
    if not ent_dir.is_dir():
        return errs
    for p in sorted(ent_dir.rglob("*.json")):
        doc = _load(p)
        if not doc:
            continue
        fv = _ver(doc.get("format_version"))
        if fv is None or fv < (1, 26, 0):
            continue
        rel = p.relative_to(root).as_posix()
        ent = doc.get("minecraft:entity") or {}
        buckets: List[Tuple[str, Dict[str, Any]]] = []
        if isinstance(ent.get("components"), dict):
            buckets.append(("components", ent["components"]))
        for gname, gbody in (ent.get("component_groups") or {}).items():
            if isinstance(gbody, dict):
                buckets.append((f"component_groups.{gname}", gbody))
        for bname, comps in buckets:
            look = comps.get("minecraft:behavior.look_at_player")
            if isinstance(look, dict) and ("min_look_time" in look or "max_look_time" in look):
                errs.append(f"entity: {rel} {bname}.minecraft:behavior.look_at_player uses deprecated min_look_time/max_look_time in 1.26.0+; use {{'min': ..., 'max': ...}}")
            nat = comps.get("minecraft:behavior.nearest_attackable_target")
            if isinstance(nat, dict) and "attack_interval" in nat:
                ai = nat["attack_interval"]
                if not isinstance(ai, bool) and isinstance(ai, (int, float)):
                    errs.append(f"entity: {rel} {bname}.minecraft:behavior.nearest_attackable_target uses scalar attack_interval in 1.26.0+; use {{'min': ..., 'max': ...}}")
    return errs


def check_duplicate_pack_uuids(root: Path, *, roots: Optional[List[Path]] = None) -> List[str]:
    """Warn when BP/RP header.uuid exists in multiple com.mojang roots (e.g. Shared shadowing user-ID)."""
    uuids = set()
    for sub in ("BP", "RP"):
        mf = _load(root / sub / "manifest.json")
        uid = ((mf or {}).get("header") or {}).get("uuid")
        if isinstance(uid, str):
            uuids.add(uid)
    if not uuids:
        return []
    dups = os_profile.find_duplicate_pack_uuids(roots=roots, filter_uuids=uuids)
    errs: List[str] = []
    for d in dups:
        if len({tuple(e.get("version") or ()) for e in d["entries"]}) <= 1:
            continue
        locs = ", ".join(f"{e['path']} (version {e['version']})" for e in d["entries"])
        errs.append(f"shadowing: duplicate pack uuid {d['uuid']} across com.mojang roots: {locs}")
    return errs


def check_sound_definitions(root: Path) -> List[str]:
    errs: List[str] = []
    for rp in (root / "RP", root / "pack_RP"):
        sd_path = rp / "sounds" / "sound_definitions.json"
        if not sd_path.is_file():
            continue
        try:
            doc = json.loads(sd_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errs.append(f"{rp.name}/sounds/sound_definitions.json: invalid JSON ({exc})")
            continue
        sdefs = doc.get("sound_definitions") if isinstance(doc, dict) else None
        if not isinstance(sdefs, dict):
            continue
        for sid, entry in sdefs.items():
            if not isinstance(entry, dict):
                continue
            for item in entry.get("sounds") or []:
                name = item.get("name") if isinstance(item, dict) else item
                if not isinstance(name, str) or not name.strip():
                    continue
                if not any((rp / f"{name}{ext}").is_file() for ext in (".ogg", ".fsb", ".wav")):
                    errs.append(f"{rp.name}/sounds/sound_definitions.json: missing audio file for '{sid}' -> '{name}' (.ogg/.fsb/.wav)")
    return errs


def check_pack_icons(root: Path) -> List[str]:
    """A pack_icon.png that exists must be a real picture (SOP section 4 step 6): fail on a solid-color or near-blank icon."""
    from . import outer_loop
    errs: List[str] = []
    for sub in ("RP", "BP"):
        icon = Path(root) / sub / "pack_icon.png"
        if icon.is_file():
            msg = outer_loop.icon_problem(icon)
            if msg:
                errs.append(f"icon: {sub}/{msg}")
    return errs


def check_donor_parity(root: Path) -> List[str]:
    from . import parity
    return parity.audit(Path(root))


VV_FOLDERS = ("lighting", "local_lighting", "color_grading", "atmospherics", "water", "fogs", "shadows", "biomes", "pbr", "point_lights")


def check_vibrant_visuals(root: Path) -> List[str]:
    """Vibrant Visuals gate, opt-in per resource pack (RP/ + BP/ and pack_RP/ + pack_BP/).

    A pack that declares "pbr" or carries any deferred folder gets the full vibrant_visuals.validate_rp.
    Any other pack with particles/ still gets the unconditional particle Molang guard (SOP: ?? 0.0 defaults).
    A plain pack (no pbr, no deferred folders, no particles) is not checked."""
    errs: List[str] = []
    for rp_name, bp_name in (("RP", "BP"), ("pack_RP", "pack_BP")):
        rp, bp = root / rp_name, root / bp_name
        if not rp.is_dir():
            continue
        caps = (_load(rp / "manifest.json") or {}).get("capabilities") or []
        if "pbr" in caps or any((rp / f).is_dir() for f in VV_FOLDERS):
            errs += [f"vibrant_visuals: {rp_name}: {p}" for p in vibrant_visuals.validate_rp(rp, [bp] if bp.is_dir() else [])]
        elif (rp / "particles").is_dir():
            problems: List[str] = []
            vibrant_visuals.check_particle_molang(rp, problems)
            errs += [f"vibrant_visuals: {rp_name}: {p}" for p in problems]
    return errs


BANNED_ID_SUFFIXES = (".json", ".js", ".mjs")


def check_banned_ids(root: Path) -> List[str]:
    """Early, unconditional scan for ids Bedrock rejects or the pipeline bans (vibrant_visuals.BANNED_IDS, one source of truth).

    review_staging trap harness-package_pack-tool-handler: package_pack failed late with
    "vibrant_visuals: RP: scripts\\hull_capture.js: banned id 'minecraft:rooted_dirt'". That text came from the opt-in Vibrant Visuals
    gate, so a pack that had not opted in was never scanned. This check reads every .json / .js / .mjs under BP, RP, pack_BP and
    pack_RP, needs no opt-in, and runs first in run_preflight so the build stops before any other gate does work."""
    errs: List[str] = []
    for folder in ("BP", "RP", "pack_BP", "pack_RP"):
        base = root / folder
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.suffix not in BANNED_ID_SUFFIXES or not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            for bad in vibrant_visuals.BANNED_IDS:
                if bad in text:
                    errs.append(f"banned_ids: {folder}: {p.relative_to(base)}: banned id {bad!r}; remove or replace it before building")
    return errs


def check_forbidden_paths(root: Path) -> List[str]:
    """FORGE_RULES.json `forbidden_paths`: exact relative paths or globs a pack must NOT ship (owned by another pack).

    Matched (fnmatch, same style as protected_paths) against every file under RP/, pack_RP/, BP/ and pack_BP/, both relative to that
    folder (`color_grading/x.json`) and relative to the project root (`RP/color_grading/x.json`). `protected_paths` is never read here."""
    forbidden = addon_rules.load_addon_rules(root).get("forbidden_paths") or []
    if not isinstance(forbidden, list) or not forbidden:
        return []
    pats = [str(x).replace("\\", "/").lstrip("./") for x in forbidden if isinstance(x, str) and x.strip()]
    errs: List[str] = []
    for pack in ("RP", "pack_RP", "BP", "pack_BP"):
        base = root / pack
        if not base.is_dir():
            continue
        for f in sorted(x for x in base.rglob("*") if x.is_file()):
            inner = f.relative_to(base).as_posix()
            for pat in pats:
                if fnmatch.fnmatch(inner, pat) or fnmatch.fnmatch(f"{pack}/{inner}", pat):
                    errs.append(f"forbidden_paths: {pack}/{inner} matches FORGE_RULES.json rule '{pat}' (owned by another pack)")
                    break
    return errs


_VERSION_CALLS = re.compile(r"\b(telLog|banner|announce)\s*\(")
# a semver string that is a `version` value (version: "0.1.5", "version": "0.1.5") or a bare positional argument (banner("0.1.5"));
# other literals such as api: "2.10.0" are not the pack version and are left alone
_SEMVER_LITERAL = re.compile(r"""(?:(?<=[(,])\s*|\bversion["'`]?\s*:\s*)(["'`])(\d+\.\d+\.\d+)\1(?=\s*[,)}\s])""")


def _blank_js_comments(text: str) -> str:
    """Comments replaced by spaces (newlines kept so line numbers hold); string literals are left alone."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _call_args(text: str, start: int) -> str:
    """Text between the '(' that ends at `start` and its matching ')' (strings skipped)."""
    depth, j, n = 1, start, len(text)
    while j < n and depth:
        c = text[j]
        if c in "\"'`":
            k = j + 1
            while k < n and text[k] != c:
                k += 2 if text[k] == "\\" else 1
            j = k
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        j += 1
    return text[start:j - 1 if depth == 0 else j]


def check_version_literals(root: Path) -> List[str]:
    """Single version source: BP/scripts/*.js (except the generated forge_build_info.js) must not pass a hardcoded semver string literal
    to telLog / banner / announce; the version comes from the generated forge_build_info.js (`import { BUILD } from "./forge_build_info.js"`, BUILD.version)."""
    scripts = Path(root) / "BP" / "scripts"
    if not scripts.is_dir():
        return []
    errs: List[str] = []
    for f in sorted(scripts.glob("*.js")):
        if f.name == "forge_build_info.js":
            continue
        text = _blank_js_comments(f.read_text(encoding="utf-8", errors="replace"))
        for m in _VERSION_CALLS.finditer(text):
            args = "(" + _call_args(text, m.end()) + ")"   # keep both parens so a bare first/last argument is recognised
            for lit in _SEMVER_LITERAL.finditer(args):
                line = text.count("\n", 0, m.end() - 1 + lit.start(2)) + 1
                errs.append(f"version: BP/scripts/{f.name}:{line} hardcodes version {lit.group(2)!r} in {m.group(1)}(...); "
                            f"import {{ BUILD }} from \"./forge_build_info.js\" and use BUILD.version (the manifest is the only version source)")
    return errs


def run_preflight(root: Path) -> List[str]:
    root = Path(root)
    early = check_banned_ids(root)   # cheap deterministic scan first: fail before any other gate does work
    return early + check_pack_icons(root) + check_donor_parity(root) + check_lang(root) + check_textures(root) + check_menu_category(root) + check_script_versions(root) \
        + check_texture_sets(root) + check_client_entities(root) + check_spawn_eggs(root) \
        + check_script_v2_and_components(root) + check_lighting_and_deferred(root) + check_entity_behaviors(root) \
        + check_duplicate_pack_uuids(root) + check_sound_definitions(root) + [e for e in check_vibrant_visuals(root) if not (early and "banned id" in e)] + check_forbidden_paths(root) + check_version_literals(root)
