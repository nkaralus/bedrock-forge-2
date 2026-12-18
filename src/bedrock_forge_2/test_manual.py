"""Forge Test Manual wiring (pure: returns the files to write, writes nothing).

A telemetry-enabled project gets a custom `<ns>:test_manual` item (Creative `items`), `BP/scripts/forge_manual.js`
(welcome item, checklist menu, one-click spawns, telemetry check) and a generated `BP/scripts/test_manifest.js`
listing every entity, item and block in the pack with its test checklist (kept in `src/test_plan.json`)."""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

from PIL import Image

from . import api_profile

ITEM_NAME = "test_manual"
DEFAULT_NS = "forge"
ITEM_FILE = "BP/items/forge_test_manual.json"
ICON_NAME = "forge_test_manual"
ICON_FILE = f"RP/textures/items/{ICON_NAME}.png"
ITEM_TEXTURE = "RP/textures/item_texture.json"
MANIFEST_JS = "BP/scripts/test_manifest.js"
MANUAL_JS = "BP/scripts/forge_manual.js"
TELEMETRY_JS = "BP/scripts/forge_telemetry.js"
BUILD_INFO_JS = "BP/scripts/forge_build_info.js"
MAIN_JS = "BP/scripts/main.js"
PLAN_FILE = "src/test_plan.json"
LANG_FILE = "RP/texts/en_US.lang"
SERVER_MODULE = api_profile.profile()["server"]   # default profile: 2.10.0 / server-ui 2.2.0 / engine [1, 26, 50]
UI_MODULE = api_profile.profile()["ui"]
MIN_ENGINE = list(api_profile.profile()["engine"])
MAX_CHECKLIST = 8

Writes = Dict[str, Union[str, bytes]]
Read = Callable[[str], Optional[str]]


def template(name: str) -> str:
    return (Path(__file__).parent / "templates" / name).read_text(encoding="utf-8")


def item_identifier(ns: str) -> str:
    return f"{ns}:{ITEM_NAME}"


def item_json(ns: str) -> Dict[str, Any]:
    return {"format_version": "1.21.30", "minecraft:item": {
        "description": {"identifier": item_identifier(ns), "menu_category": {"category": "items"}},
        "components": {"minecraft:icon": {"textures": {"default": ICON_NAME}}, "minecraft:max_stack_size": 1}}}


def icon_png() -> bytes:
    """32x32 binary-alpha book icon, deterministic."""
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    px = img.load()
    for y in range(4, 28):
        for x in range(6, 26):
            edge = x in (6, 25) or y in (4, 27)
            spine = x < 10
            px[x, y] = (30, 60, 110, 255) if edge else ((52, 96, 168, 255) if spine else (214, 196, 148, 255))
    for y in range(10, 22, 3):
        for x in range(13, 23):
            px[x, y] = (120, 100, 60, 255)
    for y in range(7, 10):
        for x in range(13, 23):
            px[x, y] = (190, 40, 40, 255)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def merged_item_texture(existing: Optional[str]) -> str:
    doc: Dict[str, Any] = {}
    if existing:
        try:
            doc = json.loads(existing)
        except ValueError:
            doc = {}
    doc.setdefault("resource_pack_name", "forge")
    doc.setdefault("texture_name", "atlas.items")
    doc.setdefault("texture_data", {})[ICON_NAME] = {"textures": f"textures/items/{ICON_NAME}"}
    return json.dumps(doc, indent=2) + "\n"


def ensure_scripting(manifest: Dict[str, Any], uuid_for_module: str, api: Optional[str] = None) -> Dict[str, Any]:
    """Idempotently add the script module (entry scripts/main.js) and the stable server / server-ui dependencies.
    `api` ("2.10.0" or "1.13.0") picks the versions; without it a project keeps the line its manifest already depends on (default 2.10.0)."""
    m = json.loads(json.dumps(manifest))
    prof = api_profile.profile(api) if api else api_profile.profile_for_manifest(m)
    v = list(m["header"]["version"])
    mods = m.setdefault("modules", [])
    if not any(x.get("type") == "script" for x in mods):
        mods.append({"type": "script", "language": "javascript", "uuid": uuid_for_module, "entry": "scripts/main.js", "version": v})
    deps = m.setdefault("dependencies", [])
    for name, ver in (("@minecraft/server", prof["server"]), ("@minecraft/server-ui", prof["ui"])):
        if not any(d.get("module_name") == name for d in deps):
            deps.append({"module_name": name, "version": ver})
    eng = m["header"].get("min_engine_version")
    if not (isinstance(eng, list) and len(eng) == 3 and eng >= prof["engine"]):
        m["header"]["min_engine_version"] = list(prof["engine"])
    return m


def default_main(banner: bool = True) -> str:
    return ('// main.js - add-on entry point.\nimport "./forge_telemetry.js";\n' + ('import "./forge_build_info.js";\n' if banner else "")
            + 'import "./forge_manual.js";\n')


def with_manual_import(main_text: str, banner: bool = True) -> str:
    out = main_text
    if banner and "forge_build_info.js" not in out:
        out = out.rstrip("\n") + '\nimport "./forge_build_info.js";\n'
    if "forge_manual.js" not in out:
        out = out.rstrip("\n") + '\nimport "./forge_manual.js";\n'
    return out


def default_plan_entry(name: str, display: str, animations: Iterable[str]) -> Dict[str, Any]:
    anims = sorted(animations)
    return {"summary": f"{display}: articulated 3D mob with PBR shading" + (f" and {', '.join(anims)} animations." if anims else "."),
            "checklist": [f"Spawn {display} (Creative > Spawn Eggs, or Spawn test mobs in this menu) -> check the 3D limbs and PBR shading",
                          "Walk around it and watch the idle/walk animation"]}


def manifest_js(title: str, ns: str, entities: List[Dict[str, Any]], items: List[Dict[str, str]], blocks: List[Dict[str, str]]) -> str:
    doc = {"title": title, "manual_item": item_identifier(ns), "entities": entities, "items": items, "blocks": blocks}
    return ("// Generated by studio_build; do not edit. Lists every entity, item and block in the pack with its test checklist.\n"
            "export const MANIFEST = " + json.dumps(doc, indent=2, ensure_ascii=True) + ";\n")


def manual_writes(*, project: str, ns: str, read: Read, entities: List[Dict[str, Any]], items: List[Dict[str, str]],
                  blocks: List[Dict[str, str]], bp_manifest: Dict[str, Any], script_module_uuid: str, display: str, api: Optional[str] = None) -> Writes:
    """Every file the manual needs. `read(rel)` returns the current text of a project file or None."""
    from . import entity_wiring
    w: Writes = {
        ITEM_FILE: json.dumps(item_json(ns), indent=2) + "\n",
        ICON_FILE: icon_png(),
        ITEM_TEXTURE: merged_item_texture(read(ITEM_TEXTURE)),
        MANUAL_JS: template("forge_manual.js"),
        MANIFEST_JS: manifest_js(display, ns, entities, items, blocks),
        "BP/manifest.json": json.dumps(ensure_scripting(bp_manifest, script_module_uuid, api), indent=2) + "\n",
        LANG_FILE: entity_wiring.merge_lang(read(LANG_FILE) or "", {f"item.{item_identifier(ns)}": "Forge Test Manual"}),
    }
    cur = read(TELEMETRY_JS)
    if cur is None or "export function emitHeartbeat" not in cur:    # forge_manual.js needs the heartbeat export
        w[TELEMETRY_JS] = template("forge_telemetry.js")
    from . import pack as _pack
    tele = w.get(TELEMETRY_JS) or cur or ""
    banner = "export function announce" in tele   # an older customised forge_telemetry.js without announce() is never overwritten
    if banner:
        w[BUILD_INFO_JS] = _pack.build_info_js(ensure_scripting(bp_manifest, script_module_uuid, api))
    main = read(MAIN_JS)
    w[MAIN_JS] = default_main(banner) if main is None else with_manual_import(main, banner)
    if main is not None and w[MAIN_JS] == main:
        del w[MAIN_JS]
    return w
