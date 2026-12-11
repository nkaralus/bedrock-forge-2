"""Deterministic BP entity, RP client entity and en_US.lang wiring for a compiled rig (pure: returns text, writes nothing).

The client entity always declares materials.default because controller.render.default reads Material.default; a
client entity without it renders nothing. Only built-in or project-defined materials are accepted."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

IDENT_RE = re.compile(r"[a-z][a-z0-9_]{0,15}:[a-z][a-z0-9_]{0,31}")
HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")
DEFAULT_MATERIAL = "entity_alphatest"
RENDER_CONTROLLER = "controller.render.default"
# Built-in entity materials from the vanilla RP materials/entity.material; project .material files may add more.
KNOWN_MATERIALS = frozenset({
    "entity", "entity_alphatest", "entity_alphatest_change_color", "entity_alphatest_change_color_one_sided", "entity_alphatest_one_sided",
    "entity_alphablend", "entity_change_color", "entity_emissive", "entity_emissive_alpha", "entity_emissive_alpha_one_sided",
    "entity_multitexture", "entity_multitexture_alpha_test", "entity_multitexture_color", "entity_nocull", "entity_static",
    "entity_custom", "entity_lead_base", "entity_beam", "entity_flat_color_line",
})


class EntityError(ValueError):
    pass


def check_identifier(ident: Any) -> str:
    if not isinstance(ident, str) or not IDENT_RE.fullmatch(ident):
        raise EntityError(f"identifier must look like 'namespace:name' (lowercase snake_case), got {ident!r}")
    if ident.startswith("minecraft:"):
        raise EntityError("the minecraft: namespace is reserved")
    return ident


def title(stem: str) -> str:
    return " ".join(w.capitalize() for w in stem.split("_") if w)


def model_extent(geo: Dict[str, Any]) -> Dict[str, float]:
    """Width/depth/height in blocks from the cubes of the first geometry."""
    lo, hi = [1e9, 1e9, 1e9], [-1e9, -1e9, -1e9]
    for bone in geo["minecraft:geometry"][0].get("bones", []):
        for c in bone.get("cubes", []):
            for i in range(3):
                lo[i] = min(lo[i], c["origin"][i])
                hi[i] = max(hi[i], c["origin"][i] + c["size"][i])
    if lo[0] > hi[0]:
        raise EntityError("model has no cubes")
    return {"width": round(max(hi[0] - lo[0], hi[2] - lo[2]) / 16, 3), "height": round((hi[1] - lo[1]) / 16, 3)}


def geometry_identifier(geo: Dict[str, Any]) -> str:
    ident = geo["minecraft:geometry"][0]["description"]["identifier"]
    if not isinstance(ident, str) or not ident.startswith("geometry."):
        raise EntityError(f"model identifier {ident!r} must start with 'geometry.'")
    return ident


AI_STATES = ("patrol", "alert", "attack", "damaged")           # values of the <ns>:state entity property (script-driven)
STATE_ANIMS = ("alert", "attack", "hurt")                       # animations that need the controller
CONTROLLER_DIR = "RP/animation_controllers"


def state_property(ident: str) -> str:
    return f"{ident.split(':', 1)[0]}:state"


def needs_controller(anims: Dict[str, str]) -> bool:
    return "idle" in anims and any(a in anims for a in STATE_ANIMS)


def controller_id(stem: str) -> str:
    return f"controller.animation.{stem}.main"


def build_controller(stem: str, ident: str, anims: Dict[str, str]) -> Dict[str, Any]:
    """idle <-> walk by movement speed; alert / attack / hurt by the replicated <ns>:state property (one-shot ones return to idle)."""
    prop = f"q.property('{state_property(ident)}')"
    moving = "q.modified_move_speed > 0.1"
    want = {"alert": f"{prop} == 'alert'", "attack": f"{prop} == 'attack'", "hurt": f"{prop} == 'damaged'"}
    present = [a for a in want if a in anims]

    def go(*skip: str) -> List[Dict[str, str]]:
        t = [{a: want[a]} for a in present if a not in skip]
        if "walk" in anims:
            t.append({"walk": moving})
        return t
    states: Dict[str, Any] = {"idle": {"animations": ["idle"], "transitions": go(), "blend_transition": 0.2}}
    if "walk" in anims:
        states["walk"] = {"animations": ["walk"], "transitions": [{a: want[a]} for a in present] + [{"idle": f"!({moving})"}], "blend_transition": 0.2}
    if "alert" in present:
        states["alert"] = {"animations": ["alert"], "transitions": [{a: want[a]} for a in present if a != "alert"] + [{"idle": f"{prop} != 'alert'"}], "blend_transition": 0.25}
    for one_shot in ("attack", "hurt"):
        if one_shot in present:
            states[one_shot] = {"animations": [one_shot], "transitions": [{"idle": f"q.all_animations_finished || {prop} == 'patrol'"}], "blend_transition": 0.1}
    if "fly" in anims:
        states["idle"]["transitions"].append({"fly": "!q.is_on_ground"})
        states["fly"] = {"animations": ["fly"], "transitions": [{"landing": "q.is_on_ground"}] if "landing" in anims else [{"idle": "q.is_on_ground"}], "blend_transition": 0.2}
    if "landing" in anims:
        if "fly" not in anims:
            states["idle"]["transitions"].append({"landing": "!q.is_on_ground"})
        states["landing"] = {"animations": ["landing"], "transitions": [{"idle": "q.all_animations_finished && q.is_on_ground"}], "blend_transition": 0.15}
    return {"format_version": "1.10.0", "animation_controllers": {controller_id(stem): {"initial_state": "idle", "states": states}}}


def build_behavior(ident: str, extent: Dict[str, float], health: int, movement: float, state_prop: bool = False) -> Dict[str, Any]:
    stem = ident.split(":", 1)[1]
    desc: Dict[str, Any] = {"identifier": ident, "is_spawnable": True, "is_summonable": True, "is_experimental": False}
    if state_prop:
        desc["properties"] = {state_property(ident): {"type": "enum", "values": list(AI_STATES), "default": "patrol", "client_sync": True}}
    return {"format_version": "1.21.0", "minecraft:entity": {
        "description": desc,
        "components": {
            "minecraft:type_family": {"family": [stem, "mob"]},
            "minecraft:health": {"value": health, "max": health},
            "minecraft:collision_box": {"width": extent["width"], "height": extent["height"]},
            "minecraft:physics": {},
            "minecraft:movement": {"value": movement},
            "minecraft:movement.basic": {},
            "minecraft:navigation.walk": {"can_path_over_water": True, "avoid_water": True},
            "minecraft:jump.static": {},
            "minecraft:can_climb": {},
            "minecraft:pushable": {"is_pushable": True, "is_pushable_by_piston": True},
            "minecraft:behavior.random_stroll": {"priority": 6, "speed_multiplier": 0.8},
            "minecraft:behavior.look_at_player": {"priority": 7, "look_distance": 8},
            "minecraft:behavior.random_look_around": {"priority": 9}}}}


def build_client(ident: str, geometry: str, texture_ref: str, animations: Dict[str, str], material: str,
                 egg: Optional[Dict[str, str]], controller: Optional[str] = None) -> Dict[str, Any]:
    desc: Dict[str, Any] = {"identifier": ident, "materials": {"default": material}, "textures": {"default": texture_ref},
                            "geometry": {"default": geometry}, "render_controllers": [RENDER_CONTROLLER]}
    if animations:
        desc["animations"] = dict(animations)
        animate: List[Any] = []
        if controller:
            desc["animations"]["main"] = controller
            animate.append("main")
        elif "idle" in animations:
            animate.append("idle")
        if "walk" in animations and not controller:
            animate.append({"walk": "query.modified_move_speed > 0.1"})
        if animate:
            desc["scripts"] = {"animate": animate}
    if egg:
        desc["spawn_egg"] = {"base_color": egg["base_color"], "overlay_color": egg["overlay_color"]}
    return {"format_version": "1.10.0", "minecraft:client_entity": {"description": desc}}


def merge_lang(existing: str, entries: Dict[str, str]) -> str:
    """Update or append key=value lines; every other line (comments, other keys) is preserved verbatim."""
    out: List[str] = []
    todo = dict(entries)
    for line in existing.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in todo:
            out.append(f"{key}={todo.pop(key)}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in todo.items()]
    return "\n".join(out) + "\n"


def lang_entries(ident: str, display: str) -> Dict[str, str]:
    """Display name plus the spawn egg name every custom entity must have."""
    return {f"entity.{ident}.name": display, f"item.spawn_egg.entity.{ident}.name": f"Spawn {display}"}


def parse_lang_names(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def material_names(material_files: Iterable[str]) -> frozenset:
    """Names declared by project RP/materials/*.material files ('name:parent' keys under 'materials')."""
    names = set()
    for text in material_files:
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        for k in ((doc or {}).get("materials") or {}):
            if k not in ("version",):
                names.add(k.split(":", 1)[0])
    return frozenset(names)
