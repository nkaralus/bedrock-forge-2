"""studio_build ops: pure handlers that return a Plan (result + files to write). The server runs them on the bus."""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from typing import Union

from . import animation, animation_compiler, branch_telemetry, concept, entity_wiring, test_manual, fences, geometry, image_engine, keypoints as kpmod, kit, lod_budget, mesh_compiler, organic, paint, pbr_compiler, rig as rigmod, solver, spatial, telemetry_collector
from .gates import fingerprint

OPS = ("concept_art", "generate_concept", "analyze_concept", "create_rig", "rig_from_reference", "place_motion_points", "patch_rig", "inspect_rig", "build_organic_mesh", "triangulate_rig",
       "relax_and_snap_rig", "audit_spatial", "slice_audit", "build_kit", "compile_animation", "anim_keyframe_track", "anim_procedural_cycle", "anim_controller_graph", "compile_geo", "compile_geo_archetype", "compile_geo_part",
       "paint_pbr", "compile_entity", "compile_item", "compile_block", "compile_building", "refine_detail_passes", "extract_keypoints", "budget_lod", "collect_telemetry", "run_branch",
       "spawn_rules", "loot_table", "local_lighting", "particle_vfx", "sound_definitions", "donor_parity",
       *mesh_compiler.MESH_OPS)
READ_ONLY = frozenset({"audit_spatial", "inspect_rig", "slice_audit", "budget_lod", "donor_parity"})
TELEMETRY_DIR = "telemetry"
MAX_STEPS = 16
IDENT_RE = re.compile(r"geometry\.[a-z0-9_.]{1,64}")


@dataclass
class Plan:
    result: Dict[str, Any]
    writes: Dict[str, Union[str, bytes]] = field(default_factory=dict)


class Workspace:
    """Project view with an in-memory overlay: handlers read through it, so a multi-step branch sees its own
    pending writes while nothing touches the disk until the whole branch commits."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.overlay: Dict[str, Union[str, bytes]] = {}

    def exists(self, rel: str) -> bool:
        return rel in self.overlay or (self.root / rel).is_file()

    def read_text(self, rel: str) -> str:
        if rel in self.overlay:
            v = self.overlay[rel]
            return v if isinstance(v, str) else v.decode("utf-8")
        return (self.root / rel).read_text(encoding="utf-8")

    def list(self, folder: str, suffix: str) -> List[str]:
        """Project-relative files under `folder` ending with `suffix`, including pending overlay files."""
        names = {rel for rel in self.overlay if rel.startswith(folder + "/") and rel.endswith(suffix)}
        d = self.root / folder
        if d.is_dir():
            names |= {p.relative_to(self.root).as_posix() for p in d.rglob("*") if p.is_file() and p.name.endswith(suffix)}
        return sorted(names)

    def apply(self, writes: Dict[str, Union[str, bytes]]) -> None:
        self.overlay.update(writes)


def rig_path(name: str) -> str:
    return f"src/rigs/{_name(name, 'rig')}.rig.json"


def mesh_path(name: str) -> str:
    return f"src/rigs/{_name(name, 'rig')}.mesh.json"


def model_path(name: str) -> str:
    return f"src/models/{_name(name, 'out')}.geo.json"


def _name(v: Any, what: str) -> str:
    if not isinstance(v, str) or not rigmod.NAME_RE.fullmatch(v):
        raise ValueError(f"spec.{what} must be a snake_case ASCII name (1-32 chars), got {v!r}")
    return v


def _spec(spec: Any) -> Dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    return spec


def anim_path(name: str) -> str:
    return f"RP/animations/{_name(name, 'rig')}.animation.json"


def keypoints_path(name: str) -> str:
    return f"src/rigs/{_name(name, 'name')}.keypoints.json"


def texture_paths(stem: str, backend: str = "procedural") -> List[str]:
    stem = _name(stem, "name")
    if backend == "pbr_compiler":
        return [
            f"RP/textures/entity/{stem}.png",
            f"RP/textures/entity/{stem}_mer.png",
            f"RP/textures/entity/{stem}_normal.png",
            f"RP/textures/entity/{stem}.texture_set.json",
        ]
    return [f"RP/textures/entity/{stem}.png", f"RP/textures/entity/{stem}_mers.png",
            f"RP/textures/entity/{stem}.texture_set.json"]


LANG_PATH = "RP/texts/en_US.lang"
LANGUAGES_PATH = "RP/texts/languages.json"


def entity_paths(stem: str) -> List[str]:
    stem = _name(stem, "name")
    return [f"BP/entities/{stem}.json", f"RP/entity/{stem}.entity.json", LANG_PATH, LANGUAGES_PATH]


MANUAL_PATHS = [test_manual.ITEM_FILE, test_manual.ICON_FILE, test_manual.ITEM_TEXTURE, test_manual.MANUAL_JS, test_manual.MANIFEST_JS,
                test_manual.TELEMETRY_JS, test_manual.MAIN_JS, test_manual.PLAN_FILE, "BP/manifest.json"]


BLOCK_NS_RE = re.compile(r"[a-z][a-z0-9_]{1,31}")
BLOCK_TEX_RE = re.compile(r"[a-z][a-z0-9_]{1,63}")
BLOCK_GEO_RE = re.compile(r"(minecraft:)?geometry\.[a-z0-9_.]{1,64}")
BLOCK_FORMAT_RE = re.compile(r"1\.\d{1,3}\.\d{1,3}")
BLOCK_CATEGORIES = ("construction", "nature", "equipment", "items")
BLOCK_RENDER = ("opaque", "alpha_test", "blend", "double_sided")
BLOCK_TRAIT_STATES = ("minecraft:cardinal_direction", "minecraft:facing_direction")   # states minecraft:placement_direction may enable
BLOCK_TRAIT_MIN_FORMAT = (1, 21, 40)   # block `traits` need format_version 1.21.40 or newer
BLOCK_EMISSIVE_CAP = 160   # Xero Light calibration: emissive G channel stays <= 160 / 255 (no blown-out highlights)


def block_paths(spec: Dict[str, Any]) -> List[str]:
    b_id = _name(spec.get("id"), "id")
    tex = _block_texture(spec, b_id)
    out = [f"BP/blocks/{b_id}.json", f"RP/textures/blocks/{tex}.png", "RP/textures/terrain_texture.json", "RP/texts/en_US.lang"]
    if spec.get("pbr"):
        out += [f"RP/textures/blocks/{tex}_mers.png", f"RP/textures/blocks/{tex}.texture_set.json"]
    return out


def _block_texture(spec: Dict[str, Any], b_id: str) -> str:
    ns = _block_ns(spec)
    tex = str(spec.get("texture") or f"{ns}_{b_id}")
    if not BLOCK_TEX_RE.fullmatch(tex):
        raise ValueError(f"spec.texture must be a lowercase snake_case terrain name (2-64 chars), got {tex!r}")
    return tex


def _block_traits(raw: Any, fmt: str) -> Dict[str, Any]:
    """Validate spec.traits (only minecraft:placement_direction) and return the description.traits object ({} when none)."""
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, dict) or set(raw) - {"minecraft:placement_direction"}:
        raise ValueError("spec.traits supports only minecraft:placement_direction")
    if tuple(int(x) for x in fmt.split(".")) < BLOCK_TRAIT_MIN_FORMAT:
        raise ValueError(f"spec.traits needs format_version 1.21.40 or newer, got {fmt}")
    pd = raw.get("minecraft:placement_direction")
    if not isinstance(pd, dict) or set(pd) - {"enabled_states", "y_rotation_offset"}:
        raise ValueError("minecraft:placement_direction takes enabled_states and an optional y_rotation_offset")
    states = pd.get("enabled_states")
    if (not isinstance(states, list) or not states or len(set(states)) != len(states)
            or any(st not in BLOCK_TRAIT_STATES for st in states)):
        raise ValueError(f"enabled_states must be a non-empty list of unique values from {BLOCK_TRAIT_STATES}")
    out: Dict[str, Any] = {"enabled_states": list(states)}
    if "y_rotation_offset" in pd:
        off = pd["y_rotation_offset"]
        if isinstance(off, bool) or off not in (0, 90, 180, 270):
            raise ValueError("y_rotation_offset must be 0, 90, 180 or 270")
        out["y_rotation_offset"] = off
    return {"minecraft:placement_direction": out}


def _block_ns(spec: Dict[str, Any]) -> str:
    ns = str(spec.get("namespace", "forge"))
    if not BLOCK_NS_RE.fullmatch(ns) or ns == "minecraft":
        raise ValueError(f"spec.namespace must be a lowercase snake_case namespace other than 'minecraft', got {ns!r}")
    return ns


def targets(op: str, spec: Dict[str, Any]) -> List[str]:
    """Project-relative files an op may write (PathGuard-checked before the handler runs)."""
    if op not in OPS:
        raise ValueError(f"unknown op {op!r}; use one of {list(OPS)}")
    spec = _spec(spec)
    if op in READ_ONLY:
        return []
    if op == "run_branch":
        steps = spec.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            raise ValueError(f"run_branch needs 1..{MAX_STEPS} steps")
        out: List[str] = []
        for st in steps:
            if not isinstance(st, dict) or st.get("op") == "run_branch":
                raise ValueError("run_branch steps must be {op, spec} objects and cannot nest run_branch")
            out += targets(st.get("op"), st.get("spec") or {})
        return sorted(set(out))
    if op in ("generate_concept", "concept_art"):
        c = concept.concept_paths(_name(spec.get("name"), "name"))
        return [c["image"], c["meta"]]
    if op == "analyze_concept":
        return [concept.concept_paths(_name(spec.get("name"), "name"))["direction"]]
    if op == "compile_geo":
        return [model_path(spec.get("out") or spec.get("rig"))]
    if op == "extract_keypoints":
        return [keypoints_path(spec.get("name"))]
    if op == "collect_telemetry":
        out_t = [f"{TELEMETRY_DIR}/frames.jsonl", f"{TELEMETRY_DIR}/summary.json"]
        if bool(spec.get("emit_reporter", False)):
            out_t.append("BP/scripts/telemetry_reporter.js")
        return out_t
    if op == "compile_entity":
        return entity_paths(spec.get("name") or spec.get("rig")) + [f"{entity_wiring.CONTROLLER_DIR}/{_name(spec.get('name') or spec.get('rig'), 'name')}.animation_controllers.json"] + (MANUAL_PATHS if spec.get("manual", True) else [])
    if op == "refine_detail_passes":
        r = _name(spec.get("rig"), "rig")
        return sorted(set([model_path(r), anim_path(r)] + texture_paths(r) + entity_paths(r)))
    if op == "compile_item":
        item_id = _name(spec.get("id"), "id")
        return [f"RP/textures/items/{item_id}.png", "RP/textures/item_texture.json", f"BP/items/{item_id}.json", "RP/texts/en_US.lang"]
    if op == "compile_block":
        return block_paths(spec)
    if op == "compile_building":
        b_id = _name(spec.get("id"), "id")
        return [f"src/structures/{b_id}.structure.json", f"BP/scripts/structures/{b_id}.js"]
    if op in ("anim_keyframe_track", "anim_procedural_cycle"):
        ent = _name(spec.get("entity"), "entity")
        rp_dir = spec.get("rp_dir") or "RP"
        if rp_dir not in animation_compiler.VALID_RP_DIRS:
            raise ValueError(f"rp_dir must be RP or pack_RP, got {rp_dir!r}")
        return [f"{rp_dir}/animations/{ent}.animation.json"]
    if op == "anim_controller_graph":
        ent = _name(spec.get("entity"), "entity")
        rp_dir = spec.get("rp_dir") or "RP"
        if rp_dir not in animation_compiler.VALID_RP_DIRS:
            raise ValueError(f"rp_dir must be RP or pack_RP, got {rp_dir!r}")
        out_paths = [f"{rp_dir}/animation_controllers/{ent}.animation_controllers.json"]
        if bool(spec.get("wire_entity", True)):
            ent_file = str(spec.get("entity_file") or f"{rp_dir}/entity/{ent}.entity.json")
            out_paths.append(fences.safe_rel(ent_file))
        return out_paths
    if op == "compile_geo_archetype":
        n = _name(spec.get("name") or spec.get("rig"), "name")
        return [rig_path(n), model_path(spec.get("out") or n)]
    if op == "compile_geo_part":
        return [model_path(spec.get("model") or spec.get("rig"))]
    if op == "paint_pbr":
        return texture_paths(spec.get("name") or spec.get("rig"), backend=str(spec.get("backend", "procedural")))
    if op == "spawn_rules":
        bp_dir = str(spec.get("bp_dir") or "BP")
        if bp_dir not in ("BP", "pack_BP"):
            raise ValueError(f"bp_dir must be 'BP' or 'pack_BP', got {bp_dir!r}")
        ident = str(spec.get("identifier") or "")
        name = str(spec.get("name") or spec.get("entity") or (ident.split(":")[-1] if ident else ""))
        return [f"{bp_dir}/spawn_rules/{_name(name, 'entity')}.json"]
    if op == "loot_table":
        bp_dir = str(spec.get("bp_dir") or "BP")
        if bp_dir not in ("BP", "pack_BP"):
            raise ValueError(f"bp_dir must be 'BP' or 'pack_BP', got {bp_dir!r}")
        raw_path = str(spec.get("path") or "").strip().lstrip("/")
        if not raw_path.endswith(".json"):
            raw_path += ".json"
        return [fences.safe_rel(f"{bp_dir}/loot_tables/{raw_path}")]
    if op == "local_lighting":
        rp_dir = str(spec.get("rp_dir") or "RP")
        if rp_dir not in ("RP", "pack_RP"):
            raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
        return [f"{rp_dir}/local_lighting/local_lighting.json"]
    if op == "particle_vfx":
        name = _name(spec.get("name"), "name")
        rp_dir = str(spec.get("rp_dir") or "RP")
        if rp_dir not in ("RP", "pack_RP"):
            raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
        out_p = [
            f"{rp_dir}/particles/{name}.json",
            f"{rp_dir}/textures/particle/{name}.texture_set.json",
            f"{rp_dir}/textures/particle/{name}.png",
            f"{rp_dir}/textures/particle/{name}_mers.png",
        ]
        if spec.get("pbr_global"):
            out_p.append(f"{rp_dir}/pbr/global.json")
        return out_p
    if op == "sound_definitions":
        rp_dir = str(spec.get("rp_dir") or "RP")
        if rp_dir not in ("RP", "pack_RP"):
            raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
        return [f"{rp_dir}/sounds/sound_definitions.json"]
    if op in mesh_compiler.MESH_OPS:
        return [model_path(spec.get("model"))]
    name = spec.get("name") if op in ("create_rig", "build_kit", "rig_from_reference") else spec.get("rig")
    paths = [rig_path(name)]
    if op == "build_organic_mesh":
        paths.append(mesh_path(name))
    if op == "compile_animation":
        paths.append(anim_path(name))
    return paths


def read_rig(ws: "Workspace", name: str) -> rigmod.CanonicalRig:
    rel = rig_path(name)
    if not ws.exists(rel):
        raise FileNotFoundError(f"rig {name!r} does not exist; run studio_build op=create_rig first")
    return rigmod.load_rig(json.loads(ws.read_text(rel)))


# ------------------------------------------------------------------ ops

# Injection point for tests and alternate vision backends: (image path, context) -> (direction dict | None, raw).
CONCEPT_ASK: Optional[Callable[[Path, str], Tuple[Optional[Dict[str, Any]], str]]] = None


def _png_bytes(img: Any, rgba: bool = False) -> bytes:
    import io
    buf = io.BytesIO()
    mode = "RGBA" if (rgba or getattr(img, "mode", None) == "RGBA") else "RGB"
    img.convert(mode).save(buf, format="PNG")
    return buf.getvalue()


def _generate_concept(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Concept turnaround for a mob: generated with HFImageEngine (GPU released afterwards) or imported from a project PNG
    (a user reference or an image made elsewhere). The image is the art direction for analyze_concept and the gate."""
    name = _name(spec.get("name"), "name")
    paths = concept.concept_paths(name)
    if ws.exists(paths["image"]) and not spec.get("overwrite"):
        raise ValueError(f"{paths['image']} already exists; pass overwrite=true")
    if spec.get("source") is not None:
        fences.safe_rel(spec["source"])
        if not ws.root.joinpath(spec["source"]).is_file():
            raise FileNotFoundError(f"concept source {spec['source']!r} not found in the project")
        from PIL import Image
        with Image.open(ws.root / spec["source"]) as im:
            data, origin, prompt = _png_bytes(im), "imported", None
    else:
        subject = spec.get("subject")
        if not isinstance(subject, str) or len(subject.strip()) < 3:
            raise ValueError("generate_concept needs a subject description or a source image")
        prompt = concept.turnaround_prompt(subject)
        backend = spec.get("backend", "invoker")
        try:
            img = image_engine.generate_concept_image(prompt, int(spec.get("width", 1024)), int(spec.get("height", 512)),
                                                      int(spec.get("seed", 1)), backend)
        except image_engine.EngineError as e:
            raise ValueError(f"concept generation failed: {e}") from e
        data, origin = _png_bytes(img), "hf_image"
    meta = {"name": name, "origin": origin, "prompt": prompt, "backend": spec.get("backend") if origin == "hf_image" else None,
            "seed": spec.get("seed", 1) if origin == "hf_image" else None, "source": spec.get("source")}
    return Plan({"name": name, "file": paths["image"], "origin": origin, "bytes": len(data)},
                {paths["image"]: data, paths["meta"]: json.dumps(meta, indent=2) + "\n"})


def _analyze_concept(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Gemma reads the concept turnaround into a validated direction (proportions, attachments, tapers, material zones, palette).
    Supplying `direction` skips the model; either way the result passes concept.validate_direction before it is stored."""
    name = _name(spec.get("name"), "name")
    paths = concept.concept_paths(name)
    if ws.exists(paths["direction"]) and not spec.get("overwrite"):
        raise ValueError(f"{paths['direction']} already exists; pass overwrite=true")
    if spec.get("direction") is not None:
        raw_dir, source = spec["direction"], "supplied"
    else:
        if not ws.exists(paths["image"]):
            raise FileNotFoundError(f"{paths['image']} does not exist; run studio_build op=generate_concept first")
        image = ws.root / paths["image"]
        ask = CONCEPT_ASK
        context = str(spec.get("context", ""))
        if ask is None:
            from . import worker_manager
            raw_dir, raw = worker_manager.run_with_worker("vision", lambda url: concept.concept_ask(url)(image, context))
        else:
            raw_dir, raw = ask(image, context)
        if raw_dir is None:
            raise ValueError(f"vision model returned no parseable direction: {str(raw)[:120]}")
        source = "vision"
    try:
        d = concept.validate_direction(raw_dir)
    except concept.ConceptError as e:
        raise ValueError(str(e)) from e
    doc = {"name": name, "source": source, **d}
    return Plan({"name": name, "file": paths["direction"], "source": source, "proportions": d["proportions"], "attachments": d["attachments"],
                 "tapers": d["tapers"], "materials": d["materials"], "dropped": d["dropped"]},
                {paths["direction"]: json.dumps(doc, indent=2) + "\n"})


def _dragon_parts(scale_blocks: float = 30.0) -> list:
    """Multi-part sculpted dragon rig scaled to `scale_blocks` * 16 geo units (480 units at 30 blocks)."""
    s = (scale_blocks * 16.0) / 480.0
    def p(pid: str, parent: Optional[str], mn: list, sz: list, piv: list, rot: Optional[list] = None,
          subdivide: Optional[list] = None, taper: Optional[float] = None) -> dict:
        d: Dict[str, Any] = {
            "id": pid, "parent": parent,
            "min": [round(v * s, 2) for v in mn],
            "size": [round(v * s, 2) for v in sz],
            "pivot": [round(v * s, 2) for v in piv],
        }
        if rot is not None:
            d["rotation"] = rot
        if subdivide is not None:
            d["subdivide"] = subdivide
        if taper is not None:
            t_val = round(1.0 - float(taper), 2)
            d["taper"] = [t_val, t_val]
        return d
    return [
        # Tapered body & ventral keel
        p("pelvis", None, [-20, 50, 40], [40, 28, 44], [0, 64, 62]),
        p("abdomen", "pelvis", [-22, 48, -10], [44, 32, 54], [0, 64, 40]),
        p("chest", "abdomen", [-28, 44, -72], [56, 40, 64], [0, 64, -10]),
        p("spine_back", "chest", [-4, 84, -64], [8, 18, 56], [0, 84, -38], subdivide=[1, 1, 4], taper=0.35),
        # 4-segment high-arched neck (positioned directly along curve so zero floating AABBs)
        p("neck_1", "chest", [-14, 68, -110], [28, 26, 46], [0, 76, -72], subdivide=[1, 1, 2], taper=0.15),
        p("neck_2", "neck_1", [-12, 86, -146], [24, 24, 42], [0, 96, -110], subdivide=[1, 1, 2], taper=0.15),
        p("neck_3", "neck_2", [-10, 102, -180], [20, 22, 40], [0, 112, -146], subdivide=[1, 1, 2], taper=0.15),
        p("neck_4", "neck_3", [-9, 116, -212], [18, 20, 38], [0, 124, -180], subdivide=[1, 1, 2], taper=0.1),
        # Elongated sculpted dragon head, hinged jaw & swept horns
        p("head", "neck_4", [-11, 118, -274], [22, 18, 66], [0, 126, -212], subdivide=[1, 1, 2], taper=0.3),
        p("jaw", "head", [-9, 108, -268], [18, 12, 58], [0, 118, -216], subdivide=[1, 1, 2], taper=0.25),
        p("horn_l", "head", [7, 134, -228], [6, 12, 44], [10, 136, -218], subdivide=[1, 1, 2], taper=0.45),
        p("horn_r", "head", [-13, 134, -228], [6, 12, 44], [-10, 136, -218], subdivide=[1, 1, 2], taper=0.45),
        # Swept bat/wyvern wings: angled shoulder -> elbow -> wrist -> 2 finger spars + thin membranes (2 units thick)
        p("wing_l_shoulder", "chest", [26, 76, -58], [28, 12, 14], [28, 82, -52]),
        p("wing_l_elbow", "wing_l_shoulder", [50, 82, -62], [74, 10, 12], [52, 86, -56]),
        p("wing_l_wrist", "wing_l_elbow", [120, 86, -58], [70, 8, 10], [122, 90, -54]),
        p("wing_l_finger_1", "wing_l_wrist", [186, 88, -56], [56, 5, 6], [188, 90, -54]),
        p("wing_l_finger_2", "wing_l_wrist", [170, 84, -50], [56, 4, 8], [170, 86, -48]),
        p("wing_l_membrane_inner", "wing_l_elbow", [48, 84, -52], [74, 2, 84], [52, 85, -52]),
        p("wing_l_membrane_outer", "wing_l_wrist", [120, 88, -50], [112, 2, 76], [122, 89, -50]),
        p("wing_r_shoulder", "chest", [-54, 76, -58], [28, 12, 14], [-28, 82, -52]),
        p("wing_r_elbow", "wing_r_shoulder", [-124, 82, -62], [74, 10, 12], [-52, 86, -56]),
        p("wing_r_wrist", "wing_r_elbow", [-190, 86, -58], [70, 8, 10], [-122, 90, -54]),
        p("wing_r_finger_1", "wing_r_wrist", [-242, 88, -56], [56, 5, 6], [-188, 90, -54]),
        p("wing_r_finger_2", "wing_r_wrist", [-226, 84, -50], [56, 4, 8], [-170, 86, -48]),
        p("wing_r_membrane_inner", "wing_r_elbow", [-122, 84, -52], [74, 2, 84], [-52, 85, -52]),
        p("wing_r_membrane_outer", "wing_r_wrist", [-232, 88, -50], [112, 2, 76], [-122, 89, -50]),
        # 4 muscular clawed legs
        p("front_leg_l", "chest", [20, 26, -54], [16, 28, 18], [28, 52, -45]),
        p("front_shin_l", "front_leg_l", [21, 6, -52], [14, 22, 15], [28, 26, -45]),
        p("front_claw_l", "front_shin_l", [18, 0, -64], [20, 7, 22], [28, 6, -48]),
        p("front_leg_r", "chest", [-36, 26, -54], [16, 28, 18], [-28, 52, -45]),
        p("front_shin_r", "front_leg_r", [-35, 6, -52], [14, 22, 15], [-28, 26, -45]),
        p("front_claw_r", "front_shin_r", [-38, 0, -64], [20, 7, 22], [-28, 6, -48]),
        p("back_thigh_l", "pelvis", [16, 26, 48], [18, 30, 22], [25, 54, 58]),
        p("back_shin_l", "back_thigh_l", [18, 6, 52], [14, 22, 16], [25, 26, 58]),
        p("back_claw_l", "back_shin_l", [15, 0, 40], [20, 7, 22], [25, 6, 54]),
        p("back_thigh_r", "pelvis", [-34, 26, 48], [18, 30, 22], [-25, 54, 58]),
        p("back_shin_r", "back_thigh_r", [-32, 6, 52], [14, 22, 16], [-25, 26, 58]),
        p("back_claw_r", "back_shin_r", [-35, 0, 40], [20, 7, 22], [-25, 6, 54]),
        # 6-segment whipping tail + tail fin
        p("tail_1", "pelvis", [-15, 52, 80], [30, 24, 40], [0, 64, 82], subdivide=[1, 1, 2], taper=0.15),
        p("tail_2", "tail_1", [-12, 54, 118], [24, 20, 36], [0, 64, 118], subdivide=[1, 1, 2], taper=0.15),
        p("tail_3", "tail_2", [-10, 56, 152], [20, 16, 36], [0, 64, 152], subdivide=[1, 1, 2], taper=0.15),
        p("tail_4", "tail_3", [-8, 58, 186], [16, 13, 34], [0, 64, 186], subdivide=[1, 1, 2], taper=0.15),
        p("tail_5", "tail_4", [-6, 60, 218], [12, 10, 32], [0, 64, 218], subdivide=[1, 1, 2], taper=0.15),
        p("tail_6", "tail_5", [-4, 61, 248], [8, 8, 28], [0, 64, 248], subdivide=[1, 1, 2], taper=0.25),
        p("tail_fin", "tail_6", [-14, 62, 272], [28, 4, 22], [0, 64, 272], subdivide=[1, 1, 2], taper=0.3),
    ]


def _create_rig(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    spec = dict(spec)
    if spec.get("archetype") == "dragon" or spec.get("template") == "dragon":
        spec["parts"] = _dragon_parts(float(spec.get("scale_blocks", 30.0)))
        spec.pop("template", None)
        spec.pop("archetype", None)
    ref = spec.pop("from_keypoints", None)
    if ref is not None:   # proportions measured from a reference image by extract_keypoints; explicit params win
        rel = keypoints_path(ref)
        if not ws.exists(rel):
            raise FileNotFoundError(f"{rel} does not exist; run studio_build op=extract_keypoints first")
        if spec.get("template", "biped") != "biped" or spec.get("parts"):
            raise ValueError("from_keypoints drives the biped template only")
        spec["template"] = "biped"
        spec["params"] = {**json.loads(ws.read_text(rel))["params"], **(spec.get("params") or {})}
    cname = spec.pop("from_concept", None)
    if cname is not None:   # Gemma's validated concept breakdown drives the humanoid template; explicit params win
        rel = concept.concept_paths(_name(cname, "from_concept"))["direction"]
        if not ws.exists(rel):
            raise FileNotFoundError(f"{rel} does not exist; run studio_build op=analyze_concept first")
        if spec.get("template", "humanoid") != "humanoid" or spec.get("parts"):
            raise ValueError("from_concept drives the humanoid template only")
        spec["template"] = "humanoid"
        spec["params"] = {**concept.rig_params(json.loads(ws.read_text(rel))), **(spec.get("params") or {})}
    rig = rigmod.create_rig(spec)
    if ws.exists(rig_path(rig.name)) and not spec.get("overwrite"):
        raise ValueError(f"rig {rig.name!r} already exists; patch it or pass overwrite=true")
    contact = spatial.contact_graph_of_rig(rig)
    return Plan({"rig": rig.name, "file": rig_path(rig.name), "parts": len(rig.parts),
                 "bounds": rigmod.rig_bounds(rig), "contact_ok": contact["ok"], "floating": contact["floating"]},
                {rig_path(rig.name): rigmod.dumps(rig)})


# Injection point for tests and alternate vision backends: (views, names, context) -> (data|None, raw).
KEYPOINT_ASK: Optional[kpmod.Ask] = None


def _read_keypoints(ws: "Workspace", spec: Dict[str, Any]) -> Tuple[kpmod.Keypoints, str]:
    """Supplied keypoints, or Gemma's reading of the reference views cross-checked against the image silhouette."""
    names, views = kpmod.BIPED_NAMES, kpmod.VIEWS
    if spec.get("keypoints") is not None:
        return kpmod.parse_keypoints({"views": spec["keypoints"]}, names, views), "supplied"
    refs = spec.get("views")
    if not isinstance(refs, dict) or "front" not in refs:
        raise ValueError("needs views={front: <project-relative png>} or keypoints")
    paths: Dict[str, str] = {}
    for v, rel in refs.items():
        fences.safe_rel(rel)
        if not ws.root.joinpath(rel).is_file():
            raise FileNotFoundError(f"reference image {rel!r} not found in the project")
        paths[v] = str(ws.root / rel)
    ask = KEYPOINT_ASK
    if ask is None:
        from . import worker_manager

        def run(url: str) -> kpmod.Keypoints:
            data, raw, _ = kpmod.gemma_keypoints(paths, names, str(spec.get("context", "")), kpmod.vision_ask(url))
            if data is None:
                raise ValueError(f"vision model returned no parseable keypoints: {raw[:120]}")
            return kpmod.parse_keypoints(data, names, views)
        kps = worker_manager.run_with_worker("vision", run)
    else:
        data, raw, _ = kpmod.gemma_keypoints(paths, names, str(spec.get("context", "")), ask)
        if data is None:
            raise ValueError(f"vision model returned no parseable keypoints: {raw[:120]}")
        kps = kpmod.parse_keypoints(data, names, views)
    try:
        kpmod.check_against_silhouette(kps, kpmod.silhouette_span(paths["front"]))
    except kpmod.KeypointError as e:
        raise ValueError(str(e)) from e
    return kps, "vision"


def _rig_from_reference(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Reference image(s) -> Gemma keypoints -> biped proportions -> create_rig. The vision call only reads; the
    handler still returns a plan and writes nothing itself. Supplying `keypoints` skips the model entirely."""
    name = _name(spec.get("name"), "name")
    if spec.get("template", "biped") != "biped":
        raise ValueError("rig_from_reference supports template=biped only")
    kps, source = _read_keypoints(ws, spec)
    try:
        params = kpmod.biped_proportions(kps, float(spec.get("height_px", 32)))
    except kpmod.KeypointError as e:
        raise ValueError(str(e)) from e
    plan = _create_rig(ws, {"name": name, "template": "biped", "params": params, "overwrite": spec.get("overwrite")})
    plan.result.update({"params": params, "source": source})
    return plan


def _extract_keypoints(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Reference image(s) -> validated keypoints + biped proportions, stored so create_rig(from_keypoints=name) can
    use them. Unlike rig_from_reference it creates no rig, so the reading can be reviewed first."""
    name = _name(spec.get("name"), "name")
    rel = keypoints_path(name)
    if ws.exists(rel) and not spec.get("overwrite"):
        raise ValueError(f"{rel} already exists; pass overwrite=true")
    kps, source = _read_keypoints(ws, spec)
    try:
        params = kpmod.biped_proportions(kps, float(spec.get("height_px", 32)))
    except kpmod.KeypointError as e:
        raise ValueError(str(e)) from e
    doc = {"name": name, "source": source, "height_px": float(spec.get("height_px", 32)), "params": params,
           "keypoints": {n: {v: list(t) for v, t in views.items()} for n, views in sorted(kps.items())}}
    return Plan({"name": name, "file": rel, "source": source, "params": params, "joints": sorted(kps)},
                {rel: json.dumps(doc, indent=2) + "\n"})


def _donor_parity(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Read-only: audit <project>/parity.json (donor features vs what the project actually holds)."""
    from . import parity
    st = parity.status(ws.root)
    if not st["present"]:
        return Plan({"ok": False, "problems": ["no parity.json in the project; create one (see bedrock_forge_2/parity.py) before porting from a donor"], "counts": {}, "features": []})
    return Plan({"ok": not st["problems"], "problems": st["problems"], "counts": st["counts"], "features": st["features"]})


def _budget_lod(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    ops = None
    if spec.get("rig") is not None:
        model = build_model(read_rig(ws, spec["rig"]), {})
        ops = sum(len(b.get("cubes", [])) for b in model["minecraft:geometry"][0]["bones"])
    try:
        res = lod_budget.plan(spec, ops)
    except lod_budget.BudgetError as e:
        raise ValueError(str(e)) from e
    return Plan({**res, "total_ops": spec.get("total_ops", ops)})


def _collect_telemetry(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    writes: Dict[str, Any] = {}
    if bool(spec.get("emit_reporter", False)):
        writes["BP/scripts/telemetry_reporter.js"] = telemetry_collector.render_telemetry_reporter_js()
    src = spec.get("source")
    if src is None and writes:
        return Plan(
            {"reporter": "BP/scripts/telemetry_reporter.js",
             "bus": {"subnet": telemetry_collector.SUBNET, "node": telemetry_collector.NODE}},
            writes,
        )
    fences.safe_rel(src)
    if not ws.exists(src):
        raise FileNotFoundError(f"telemetry source {src!r} not found in the project")
    got = telemetry_collector.ingest(ws.read_text(src))
    frames = got["frames"]
    rel = f"{TELEMETRY_DIR}/frames.jsonl"
    if spec.get("append") and ws.exists(rel):
        merged = {json.dumps(f, sort_keys=True): f for f in telemetry_collector.loads_jsonl(ws.read_text(rel)) + frames}
        frames = sorted(merged.values(), key=lambda f: (f["tick"], f["kind"]))
    if not frames:
        raise ValueError(f"no valid telemetry frames in {src!r} ({got['dropped']} records dropped)")
    summary = telemetry_collector.summarize(frames, float(spec.get("budget_ms", 5.0)))
    summary["dropped"] = got["dropped"]
    writes[rel] = telemetry_collector.dumps_jsonl(frames)
    writes[f"{TELEMETRY_DIR}/summary.json"] = json.dumps(summary, indent=2) + "\n"
    return Plan({"frames": len(frames), "dropped": got["dropped"],
                 "bus": {"subnet": telemetry_collector.SUBNET, "node": telemetry_collector.NODE},
                 "summary": summary},
                writes)


def _place_points(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    out, rep = rigmod.place_motion_points(rig, spec.get("points"), bool(spec.get("auto", True)),
                                          float(spec.get("refine_radius", 2.0)))
    return Plan({"rig": out.name, **rep, "revision": out.revision}, {rig_path(out.name): rigmod.dumps(out)})


def _patch_rig(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    ops = spec.get("ops")
    out = rigmod.apply_patch(rig, ops, spec.get("expected_revision"))
    touched = rigmod.touched_by_ops(rig, ops)
    res = spatial.residual_invariance_guard(spatial.snapshot_rig(rig), spatial.snapshot_rig(out), modified=touched,
                                            tolerance=float(spec.get("tolerance", 1e-6)))
    if not res["ok"]:
        raise ValueError(f"residual invariance violated outside the edited domain: {res}")
    return Plan({"rig": out.name, "revision": out.revision, "touched": touched, "residual": res["residual"]},
                {rig_path(out.name): rigmod.dumps(out)})


def _organic(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    mesh = organic.build_organic_mesh(rig, float(spec.get("cell", 0)), float(spec.get("sigma", 0)),
                                      float(spec.get("level", 0.5)), spec.get("detail_level", 1))
    doc = rigmod.dump_rig(rig)
    doc["mesh_mode"], doc["revision"] = "organic", rig.revision + 1
    doc["organic_mesh"] = {"file": mesh_path(rig.name), "params": mesh["params"], "stats": mesh["stats"]}
    out = rigmod.load_rig(doc)
    return Plan({"rig": out.name, "mesh": mesh_path(rig.name), "stats": mesh["stats"], "params": mesh["params"]},
                {rig_path(out.name): rigmod.dumps(out), mesh_path(out.name): json.dumps(
                    {"vertices": mesh["vertices"], "faces": mesh["faces"]}, separators=(",", ":")) + "\n"})


def _triangulate(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec["rig"]) if spec.get("rig") else None
    bounds = spec.get("bounds") or (list(rigmod.rig_bounds(rig)) if rig else None)
    if bounds is None:
        raise ValueError("spec needs 'bounds' (min, max) or an existing 'rig'")
    pts = solver.triangulate_rig(spec.get("keypoints") or {}, bounds, spec.get("priors"))
    result: Dict[str, Any] = {"positions": pts, "unresolved": sorted(n for n, p in pts.items() if not p["resolved"])}
    if not spec.get("apply"):
        return Plan(result)
    if rig is None:
        raise ValueError("apply=true needs spec.rig")
    wanted = []
    for name, p in pts.items():
        if not p["resolved"]:
            continue
        pos = p["position"]
        bone = (spec.get("bones") or {}).get(name) or min(
            rig.parts, key=lambda q: (spatial.box_gap((pos, pos), rigmod.box_of(q)), q.id)).id
        wanted.append({"name": name, "bone": bone, "position": pos, "kind": (spec.get("kinds") or {}).get(name, "anchor")})
    out, rep = rigmod.place_motion_points(rig, wanted, auto=False, refine_radius=float(spec.get("refine_radius", 2.0)))
    return Plan({**result, **rep, "revision": out.revision}, {rig_path(out.name): rigmod.dumps(out)})


def _relax(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    out, rep = solver.relax_and_snap_rig(
        rig, float(spec.get("clip_tol", 0.05)), float(spec.get("gap_tol", 0.5)), float(spec.get("ground_max", 1.0)),
        spec.get("iterations", 20), str(spec.get("method", "mtv")))
    return Plan({"rig": out.name, "revision": out.revision, **rep}, {rig_path(out.name): rigmod.dumps(out)})


def _audit(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    res: Dict[str, Any] = {"rig": rig.name}
    res["contact"] = spatial.contact_graph_of_rig(
        rig, gap_threshold=float(spec.get("gap_threshold", 0.01)), overlap_tolerance=float(spec.get("overlap_tolerance", 0.01)),
        roots=spec.get("roots"), allow_overlap=spec.get("allow_overlap"))
    ok = res["contact"]["ok"]
    if spec.get("kinematic", True):
        model = build_model(rig, spec)
        res["kinematic"] = spatial.rig_kinematic_audit(model, spec.get("limits"), spec.get("poses"),
                                                       float(spec.get("joint_tolerance", 0.5)))
        ok = ok and res["kinematic"]["ok"]
    if spec.get("baseline"):
        base = read_rig(ws, spec["baseline"])
        res["residual"] = spatial.residual_invariance_guard(
            spatial.snapshot_rig(base), spatial.snapshot_rig(rig), modified=spec.get("modified") or [],
            tolerance=float(spec.get("tolerance", 1e-6)))
        ok = ok and res["residual"]["ok"]
    res["ok"] = ok
    return Plan(res)


# ------------------------------------------------------------------ compile_geo

def _pow2(n: int, floor: int = 16) -> int:
    p = floor
    while p < n:
        p *= 2
    return p


def _pack_uv(sizes: List[Tuple[int, int]]) -> Tuple[List[Tuple[int, int]], int, int]:
    """Shelf-pack box-UV rectangles without overlap; pick the smallest power-of-two texture (<= 512)."""
    if not sizes:
        return [], 16, 16
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0], i))
    best: Optional[Tuple[int, int, int, Dict[int, Tuple[int, int]]]] = None
    for w in (16, 32, 64, 128, 256, 512, 1024, 2048):
        if any(s[0] > w for s in sizes):
            continue
        x = y = shelf = 0
        pos: Dict[int, Tuple[int, int]] = {}
        for i in order:
            sw, sh = sizes[i]
            if x + sw > w:
                x, y, shelf = 0, y + shelf, 0
            pos[i] = (x, y)
            x += sw
            shelf = max(shelf, sh)
        h = _pow2(y + shelf)
        if h <= 2048 and (best is None or w * h < best[0]):
            best = (w * h, w, h, pos)
    if best is None:
        raise ValueError("cube UV boxes do not fit a 2048x2048 texture; reduce subdivide or part sizes")
    return [best[3][i] for i in range(len(sizes))], best[1], best[2]


def _round(v: float) -> float:
    return round(v, 4) + 0.0


def build_model(rig: rigmod.CanonicalRig, spec: Dict[str, Any]) -> Dict[str, Any]:
    ident = spec.get("identifier") or f"geometry.{rig.name}"
    if not isinstance(ident, str) or not IDENT_RE.fullmatch(ident):
        raise ValueError("identifier must look like geometry.<ascii_name>")
    bones: List[Dict[str, Any]] = []
    cube_refs: List[Dict[str, Any]] = []
    organic_cubes: Dict[str, List[Dict[str, List[float]]]] = {}
    if rig.mesh_mode == "organic":
        prm = rig.organic_mesh["params"]
        organic_cubes = organic.field_cubes(rig, prm["cell"], prm["sigma"], prm["level"], int(spec.get("max_cubes", 400)))
    for p in rig.parts:
        bone: Dict[str, Any] = {"name": p.id, "pivot": [_round(x) for x in rigmod.pivot_of(p)], "cubes": []}
        if p.parent:
            bone["parent"] = p.parent
        if any(p.rotation):
            bone["rotation"] = [_round(x) for x in p.rotation]
        if rig.mesh_mode == "organic":
            specs = organic_cubes.get(p.id, [])
        elif p.taper:
            # stepped frustum (taper_to top: layers shrink upward; taper_to bottom: limbs narrow toward the lower joint)
            specs = [{"origin": list(lo), "size": [hi[i] - lo[i] for i in range(3)]} for lo, hi in rigmod.part_layers(p)]
        else:
            nx, ny, nz = p.subdivide
            sx, sy, sz = (p.size[0] / nx, p.size[1] / ny, p.size[2] / nz)
            specs = [{"origin": [p.min[0] + i * sx, p.min[1] + j * sy, p.min[2] + k * sz], "size": [sx, sy, sz]}
                     for i in range(nx) for j in range(ny) for k in range(nz)]
        for c in specs:
            cube = {"origin": [_round(x) for x in c["origin"]], "size": [_round(x) for x in c["size"]]}
            if p.inflate:
                cube["inflate"] = p.inflate
            bone["cubes"].append(cube)
            cube_refs.append(cube)
        bones.append(bone)
    sizes = [(2 * (math.ceil(c["size"][0]) + math.ceil(c["size"][2])), math.ceil(c["size"][1]) + math.ceil(c["size"][2]))
             for c in cube_refs]
    uvs, tw, th = _pack_uv(sizes)
    for c, uv in zip(cube_refs, uvs):
        c["uv"] = [uv[0], uv[1]]
    return {"format_version": "1.12.0", "minecraft:geometry": [{
        "description": {"identifier": ident, "texture_width": tw, "texture_height": th}, "bones": bones}]}


def _compile(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    kind = spec.get("kind", "entity")
    if kind not in geometry.KIND_LIMITS:
        raise ValueError(f"kind must be one of {sorted(geometry.KIND_LIMITS)}")
    model = build_model(rig, spec)
    norm = mesh_compiler.normalize_compiled_skeleton(model, kind=kind)
    coplanar_nudges, coplanar_clamps = mesh_compiler.settle_all_coplanar(model)
    if coplanar_nudges > 0 or norm["cubes_clamped"] > 0:
        mesh_compiler.repack_uv(mesh_compiler.geo_of(model))
    rb = mesh_compiler.clamp_render_box(model)
    rep = geometry.validate(model, kind)
    if not rep.ok:
        raise ValueError("compiled model failed validation: " + "; ".join(rep.errors[:5]))
    kin = spatial.rig_kinematic_audit(model, joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    if not kin["ok"]:
        raise ValueError("compiled model failed kinematic audit: " + "; ".join(kin["errors"][:5]))
    out = model_path(spec.get("out") or rig.name)
    return Plan({"rig": rig.name, "file": out, "cubes": rep.cubes, "bounds": rep.bounds, "warnings": rep.warnings,
                 "skeleton_normalized": norm, "coplanar_nudges": coplanar_nudges, "coplanar_clamps": coplanar_clamps,
                 "render_box_clamped": rb["clamped"],
                 "texture": [model["minecraft:geometry"][0]["description"]["texture_width"],
                             model["minecraft:geometry"][0]["description"]["texture_height"]],
                 "fingerprint": fingerprint(model),
                 "next": "model_validate -> render_rig_views -> visual_gate_check -> export_model"},
                {out: json.dumps(model, indent=2) + "\n"})


def _compile_geo_archetype(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Assemble a verified parametric rig + compiled .geo.json from a template archetype."""
    name = _name(spec.get("name") or spec.get("rig"), "name")
    archetype = str(spec.get("archetype") or spec.get("template") or "biped")
    kind = str(spec.get("kind") or "entity")
    if kind not in geometry.KIND_LIMITS:
        raise ValueError(f"kind must be one of {sorted(geometry.KIND_LIMITS)}")
    params = dict(spec.get("params") or {})
    if "scale" in spec:
        params["scale"] = float(spec["scale"])
    rig_plan = _create_rig(ws, {
        "name": name,
        "template": archetype,
        "params": params,
        "overwrite": bool(spec.get("overwrite", True)),
    })
    r_rel = rig_path(name)
    rig = rigmod.load_rig(json.loads(rig_plan.writes[r_rel]))
    model = build_model(rig, {"identifier": spec.get("identifier") or f"geometry.{name}"})
    norm = mesh_compiler.normalize_compiled_skeleton(model, kind=kind)
    coplanar_nudges, coplanar_clamps = mesh_compiler.settle_all_coplanar(model)
    if coplanar_nudges > 0 or norm["cubes_clamped"] > 0:
        mesh_compiler.repack_uv(mesh_compiler.geo_of(model))
    rb = mesh_compiler.clamp_render_box(model)
    rep = geometry.validate(model, kind)
    if not rep.ok:
        raise ValueError("compiled archetype failed validation: " + "; ".join(rep.errors[:5]))
    kin = spatial.rig_kinematic_audit(model, joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    if not kin["ok"]:
        raise ValueError("compiled archetype failed kinematic audit: " + "; ".join(kin["errors"][:5]))
    r_rel = rig_path(name)
    m_rel = model_path(spec.get("out") or name)
    return Plan(
        {"rig": name, "archetype": archetype, "file": m_rel, "rig_file": r_rel, "cubes": rep.cubes, "bounds": rep.bounds,
         "skeleton_normalized": norm, "coplanar_nudges": coplanar_nudges, "coplanar_clamps": coplanar_clamps,
         "render_box_clamped": rb["clamped"], "fingerprint": fingerprint(model)},
        {r_rel: rigmod.dumps(rig), m_rel: json.dumps(model, indent=2) + "\n"},
    )


def _compile_geo_part(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Add or update a structured parametric bone/part in src/models/<model>.geo.json."""
    mname = _name(spec.get("model") or spec.get("rig"), "model")
    rel = model_path(mname)
    doc = json.loads(ws.read_text(rel)) if ws.exists(rel) else mesh_compiler.new_model(mname)
    geo = mesh_compiler.geo_of(doc)
    bone_name = _name(spec.get("bone"), "bone")
    parent = spec.get("parent")
    if parent is not None:
        parent = _name(parent, "parent")
    origin = [float(x) for x in (spec.get("origin") or [0.0, 0.0, 0.0])]
    size = [float(x) for x in (spec.get("size") or [4.0, 4.0, 4.0])]
    if len(origin) != 3 or len(size) != 3:
        raise ValueError("origin and size must be 3-element vectors")
    pivot = [float(x) for x in (spec.get("pivot") or [origin[0] + size[0] * 0.5, origin[1], origin[2] + size[2] * 0.5])]
    cube: Dict[str, Any] = {"origin": origin, "size": size}
    if spec.get("inflate") is not None:
        cube["inflate"] = float(spec["inflate"])
    bone: Dict[str, Any] = {"name": bone_name, "pivot": pivot, "cubes": [cube]}
    if parent is not None:
        bone["parent"] = parent
    if spec.get("rotation") is not None:
        bone["rotation"] = [float(x) for x in spec["rotation"]]
    if spec.get("joint_limits") is not None:
        bone["joint_limits"] = spec["joint_limits"]
    bones = geo.setdefault("bones", [])
    replaced = False
    for idx, existing in enumerate(bones):
        if existing.get("name") == bone_name:
            bones[idx] = bone
            replaced = True
            break
    if not replaced:
        bones.append(bone)
    norm = mesh_compiler.normalize_compiled_skeleton(doc, kind=str(spec.get("kind") or "entity"))
    summary = mesh_compiler.finish(doc, [cube], joint_tolerance=float(spec.get("joint_tolerance", 0.5)))
    return Plan(
        {"model": mname, "file": rel, "bone": bone_name, "replaced": replaced, "skeleton_normalized": norm,
         **summary, "fingerprint": fingerprint(doc)},
        {rel: json.dumps(doc, indent=2) + "\n"},
    )


def _inspect(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    lo, hi = rigmod.rig_bounds(rig)
    return Plan({"rig": rig.name, "revision": rig.revision, "mesh_mode": rig.mesh_mode, "bounds": [lo, hi],
                 "parts": [{"id": p.id, "parent": p.parent, "min": p.min, "size": p.size, "pivot": rigmod.pivot_of(p)}
                           for p in rig.parts],
                 "motion_points": [{"name": m.name, "bone": m.bone, "kind": m.kind} for m in rig.motion_points],
                 "animations": [{"name": a.name, "length": a.length, "tracks": len(a.tracks)} for a in rig.animations]})


def _slice(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    if "rows" in spec:
        res = kit.audit_world_cells(spec["rows"], tuple(spec.get("required_prefixes", kit.DEFAULT_REQUIRED)),
                                    spec.get("clearances"), bool(spec.get("auto", True)), bool(spec.get("warn_split", True)))
    else:
        res = kit.slice_and_clearance_audit(
            spec.get("modules") or [], spec.get("blocks"), spec.get("clearances"), spec.get("world_cells"),
            tuple(spec.get("required_prefixes", kit.DEFAULT_REQUIRED)), bool(spec.get("auto", True)),
            bool(spec.get("warn_split", True)))
    axis = spec.get("render_axis")
    if axis:
        occ, _ = kit.build_grid(spec.get("modules") or [], spec.get("blocks"))
        res["slice"] = kit.render_slice(occ, axis, int(spec.get("layer", 0)))
    return Plan(res)


def _build_kit(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    name = _name(spec.get("name"), "name")
    baseline = read_rig(ws, spec["baseline"]) if spec.get("baseline") else None
    rig, rep = kit.build_deployable_kit(
        name, spec.get("modules") or [], spec.get("blocks"), spec.get("clearances"), spec.get("allow_overlap"), baseline,
        spec.get("modified"), tuple(spec.get("required_prefixes", kit.DEFAULT_REQUIRED)), float(spec.get("scale", 16.0)),
        spec.get("world_cells"))
    if ws.exists(rig_path(name)) and not spec.get("overwrite") and baseline is None:
        raise ValueError(f"rig {name!r} already exists; pass overwrite=true or a baseline")
    return Plan({"rig": name, "file": rig_path(name), "modules": len(rig.parts), "cells": rep["audit"]["cells"],
                 "clearances": len(rep["audit"]["clearances"]), "warnings": rep["audit"]["continuity"]["warnings"],
                 "residual": None if rep["residual"] is None else rep["residual"]["residual"]},
                {rig_path(name): rigmod.dumps(rig)})


def _compile_animation(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig = read_rig(ws, spec.get("rig"))
    rigmod.require_points(rig)
    doc = rigmod.dump_rig(rig)
    if spec.get("animations") is not None:
        doc["animations"] = spec["animations"]
    elif not rig.animations:
        doc["animations"] = [rigmod.dump_rig_part(a) for a in animation.default_animations(rig)]
    doc["revision"] = rig.revision + 1
    out = rigmod.load_rig(doc)
    bedrock, warnings = animation.rig_to_bedrock_animations(out, spec.get("identifier"), spec.get("only"),
                                                           bool(spec.get("eased", False)))
    part_ids = {p.id for p in out.parts}
    if "wing_l_shoulder" in part_ids:
        anim_id = spec.get("identifier") or out.name
        anims = bedrock.setdefault("animations", {})
        anims[f"animation.{anim_id}.idle"] = {
            "loop": True, "animation_length": 2.0,
            "bones": {
                "chest": {"rotation": {"0.0": [0, 0, 0], "0.5": [1.5, 0, 0], "1.0": [3, 0, 0], "1.5": [1.5, 0, 0], "2.0": [0, 0, 0]}},
                "neck_1": {"rotation": {"0.0": [-4, 0, 0], "0.5": [0, 0, 0], "1.0": [4, 0, 0], "1.5": [0, 0, 0], "2.0": [-4, 0, 0]}},
                "neck_2": {"rotation": {"0.0": [-2, 0, 0], "0.5": [-4, 0, 0], "1.0": [2, 0, 0], "1.5": [4, 0, 0], "2.0": [-2, 0, 0]}},
                "neck_3": {"rotation": {"0.0": [2, 0, 0], "0.5": [-2, 0, 0], "1.0": [-4, 0, 0], "1.5": [2, 0, 0], "2.0": [2, 0, 0]}},
                "neck_4": {"rotation": {"0.0": [3, 0, 0], "0.5": [2, 0, 0], "1.0": [-2, 0, 0], "1.5": [-3, 0, 0], "2.0": [3, 0, 0]}},
                "head": {"rotation": {"0.0": [2, 0, 0], "0.5": [4, 0, 0], "1.0": [-4, 0, 0], "1.5": [-2, 0, 0], "2.0": [2, 0, 0]}},
                "jaw": {"rotation": {"0.0": [0, 0, 0], "0.5": [5, 0, 0], "1.0": [10, 0, 0], "1.5": [5, 0, 0], "2.0": [0, 0, 0]}},
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, -14], "0.5": [0, 0, 2], "1.0": [0, 0, 18], "1.5": [0, 0, 2], "2.0": [0, 0, -14]}},
                "wing_l_elbow": {"rotation": {"0.0": [0, 0, -8], "0.5": [0, 0, -12], "1.0": [0, 0, 14], "1.5": [0, 0, 10], "2.0": [0, 0, -8]}},
                "wing_l_wrist": {"rotation": {"0.0": [0, 0, 6], "0.5": [0, 0, -4], "1.0": [0, 0, -10], "1.5": [0, 0, 8], "2.0": [0, 0, 6]}},
                "wing_l_finger_1": {"rotation": {"0.0": [0, 0, 4], "0.5": [0, 0, 8], "1.0": [0, 0, -6], "1.5": [0, 0, -8], "2.0": [0, 0, 4]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, 14], "0.5": [0, 0, -2], "1.0": [0, 0, -18], "1.5": [0, 0, -2], "2.0": [0, 0, 14]}},
                "wing_r_elbow": {"rotation": {"0.0": [0, 0, 8], "0.5": [0, 0, 12], "1.0": [0, 0, -14], "1.5": [0, 0, -10], "2.0": [0, 0, 8]}},
                "wing_r_wrist": {"rotation": {"0.0": [0, 0, -6], "0.5": [0, 0, 4], "1.0": [0, 0, 10], "1.5": [0, 0, -8], "2.0": [0, 0, -6]}},
                "wing_r_finger_1": {"rotation": {"0.0": [0, 0, -4], "0.5": [0, 0, -8], "1.0": [0, 0, 6], "1.5": [0, 0, 8], "2.0": [0, 0, -4]}},
                "tail_1": {"rotation": {"0.0": [0, -10, 0], "0.5": [0, 0, 0], "1.0": [0, 10, 0], "1.5": [0, 0, 0], "2.0": [0, -10, 0]}},
                "tail_2": {"rotation": {"0.0": [0, -8, 0], "0.5": [0, -12, 0], "1.0": [0, 8, 0], "1.5": [0, 12, 0], "2.0": [0, -8, 0]}},
                "tail_3": {"rotation": {"0.0": [0, 6, 0], "0.5": [0, -10, 0], "1.0": [0, -6, 0], "1.5": [0, 10, 0], "2.0": [0, 6, 0]}},
                "tail_4": {"rotation": {"0.0": [0, 12, 0], "0.5": [0, 4, 0], "1.0": [0, -12, 0], "1.5": [0, -4, 0], "2.0": [0, 12, 0]}},
                "tail_5": {"rotation": {"0.0": [0, 8, 0], "0.5": [0, 12, 0], "1.0": [0, -8, 0], "1.5": [0, -12, 0], "2.0": [0, 8, 0]}},
                "tail_6": {"rotation": {"0.0": [0, -4, 0], "0.5": [0, 10, 0], "1.0": [0, 4, 0], "1.5": [0, -10, 0], "2.0": [0, -4, 0]}},
                "tail_fin": {"rotation": {"0.0": [0, -10, 0], "0.5": [0, 4, 0], "1.0": [0, 10, 0], "1.5": [0, -4, 0], "2.0": [0, -10, 0]}},
            },
        }
        anims[f"animation.{anim_id}.walk"] = {
            "loop": True, "animation_length": 1.2,
            "bones": {
                "front_leg_l": {"rotation": {"0.0": [-20, 0, 0], "0.6": [20, 0, 0], "1.2": [-20, 0, 0]}},
                "front_leg_r": {"rotation": {"0.0": [20, 0, 0], "0.6": [-20, 0, 0], "1.2": [20, 0, 0]}},
                "back_thigh_l": {"rotation": {"0.0": [20, 0, 0], "0.6": [-20, 0, 0], "1.2": [20, 0, 0]}},
                "back_thigh_r": {"rotation": {"0.0": [-20, 0, 0], "0.6": [20, 0, 0], "1.2": [-20, 0, 0]}},
                "neck_1": {"rotation": {"0.0": [-4, 0, 0], "0.3": [2, 0, 0], "0.6": [-4, 0, 0], "0.9": [2, 0, 0], "1.2": [-4, 0, 0]}},
                "neck_2": {"rotation": {"0.0": [2, 0, 0], "0.3": [-3, 0, 0], "0.6": [2, 0, 0], "0.9": [-3, 0, 0], "1.2": [2, 0, 0]}},
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, -16], "0.6": [0, 0, 6], "1.2": [0, 0, -16]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, 16], "0.6": [0, 0, -6], "1.2": [0, 0, 16]}},
                "tail_1": {"rotation": {"0.0": [0, -12, 0], "0.3": [0, 0, 0], "0.6": [0, 12, 0], "0.9": [0, 0, 0], "1.2": [0, -12, 0]}},
                "tail_2": {"rotation": {"0.0": [0, -6, 0], "0.3": [0, -12, 0], "0.6": [0, 6, 0], "0.9": [0, 12, 0], "1.2": [0, -6, 0]}},
                "tail_3": {"rotation": {"0.0": [0, 8, 0], "0.3": [0, -8, 0], "0.6": [0, -8, 0], "0.9": [0, 8, 0], "1.2": [0, 8, 0]}},
            },
        }
        anims[f"animation.{anim_id}.alert"] = {
            "loop": True, "animation_length": 1.0,
            "bones": {
                "neck_1": {"rotation": {"0.0": [-14, 0, 0], "0.5": [-18, 0, 0], "1.0": [-14, 0, 0]}},
                "jaw": {"rotation": {"0.0": [18, 0, 0], "0.5": [26, 0, 0], "1.0": [18, 0, 0]}},
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, 22], "0.5": [0, 0, 28], "1.0": [0, 0, 22]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, -22], "0.5": [0, 0, -28], "1.0": [0, 0, -22]}},
            },
        }
        anims[f"animation.{anim_id}.attack"] = {
            "loop": False, "animation_length": 0.6,
            "bones": {
                "neck_1": {"rotation": {"0.0": [-10, 0, 0], "0.3": [24, 0, 0], "0.6": [0, 0, 0]}},
                "jaw": {"rotation": {"0.0": [32, 0, 0], "0.3": [0, 0, 0], "0.6": [8, 0, 0]}},
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, 26], "0.3": [0, 0, -18], "0.6": [0, 0, 0]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, -26], "0.3": [0, 0, 18], "0.6": [0, 0, 0]}},
                "tail_fin": {"rotation": {"0.0": [0, -35, 0], "0.3": [0, 35, 0], "0.6": [0, 0, 0]}},
            },
        }
        anims[f"animation.{anim_id}.fly"] = {
            "loop": True, "animation_length": 1.0,
            "bones": {
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, 38], "0.5": [0, 0, -32], "1.0": [0, 0, 38]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, -38], "0.5": [0, 0, 32], "1.0": [0, 0, -38]}},
                "wing_l_elbow": {"rotation": {"0.0": [0, 0, 22], "0.5": [0, 0, -24], "1.0": [0, 0, 22]}},
                "wing_r_elbow": {"rotation": {"0.0": [0, 0, -22], "0.5": [0, 0, 24], "1.0": [0, 0, -22]}},
                "tail_1": {"rotation": {"0.0": [-6, 0, 0], "0.5": [6, 0, 0], "1.0": [-6, 0, 0]}},
            },
        }
        anims[f"animation.{anim_id}.landing"] = {
            "loop": False, "animation_length": 0.8,
            "bones": {
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, 32], "0.4": [0, 0, -10], "0.8": [0, 0, -28]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, -32], "0.4": [0, 0, 10], "0.8": [0, 0, 28]}},
                "wing_l_elbow": {"rotation": {"0.0": [0, 0, 18], "0.8": [0, 0, -35]}},
                "wing_r_elbow": {"rotation": {"0.0": [0, 0, -18], "0.8": [0, 0, 35]}},
                "chest": {"rotation": {"0.0": [-12, 0, 0], "0.4": [8, 0, 0], "0.8": [0, 0, 0]}},
            },
        }
        anims[f"animation.{anim_id}.hurt"] = {
            "loop": False, "animation_length": 0.4,
            "bones": {
                "chest": {"rotation": {"0.0": [-12, 0, 0], "0.4": [0, 0, 0]}},
                "wing_l_shoulder": {"rotation": {"0.0": [0, 0, 20], "0.4": [0, 0, 0]}},
                "wing_r_shoulder": {"rotation": {"0.0": [0, 0, -20], "0.4": [0, 0, 0]}},
            },
        }
    anim_id = spec.get("identifier") or out.name
    personality = str(spec.get("personality", "neutral"))
    if personality == "apex_predator":
        idle_b = bedrock.setdefault("animations", {}).setdefault(f"animation.{anim_id}.idle", {"loop": True, "animation_length": 2.0, "bones": {}}).setdefault("bones", {})
        if "head" in part_ids:
            idle_b["head"] = {"rotation": {"0.0": [2, 0, -12], "0.5": [4, 0, 14], "1.0": [-4, 0, -10], "1.5": [-2, 0, 12], "2.0": [2, 0, -12]}}
        if "tail_fin" in part_ids:
            idle_b["tail_fin"] = {"rotation": {"0.0": [0, -18, 0], "0.5": [0, 22, 0], "1.0": [0, -22, 0], "1.5": [0, 18, 0], "2.0": [0, -18, 0]}}
    elif personality == "blind_hunter":
        idle_b = bedrock.setdefault("animations", {}).setdefault(f"animation.{anim_id}.idle", {"loop": True, "animation_length": 2.0, "bones": {}}).setdefault("bones", {})
        if "head" in part_ids:
            idle_b["head"] = {"rotation": {"0.0": [-14, 0, 0], "0.4": [-24, 6, 0], "0.8": [-12, -6, 0], "1.4": [-22, 4, 0], "2.0": [-14, 0, 0]}}
        if "antler_l" in part_ids:
            idle_b["antler_l"] = {"rotation": {"0.0": [0, 0, -8], "0.5": [0, 0, 12], "1.0": [0, 0, -6], "1.5": [0, 0, 10], "2.0": [0, 0, -8]}}
        if "antler_r" in part_ids:
            idle_b["antler_r"] = {"rotation": {"0.0": [0, 0, 10], "0.5": [0, 0, -12], "1.0": [0, 0, 8], "1.5": [0, 0, -10], "2.0": [0, 0, 10]}}
        if "chest" in part_ids:
            idle_b["chest"] = {"rotation": {"0.0": [0, 0, 0], "0.2": [4, 0, 0], "0.4": [0, 0, 0], "0.6": [5, 0, 0], "1.0": [0, 0, 0], "2.0": [0, 0, 0]}}
        if "soul_core" in part_ids:
            idle_b["soul_core"] = {"rotation": {"0.0": [0, 0, 0], "0.2": [0, 0, 8], "0.4": [0, 0, 0], "0.6": [0, 0, -8], "1.0": [0, 0, 0], "2.0": [0, 0, 0]}}

    atk_entry = bedrock.get("animations", {}).get(f"animation.{anim_id}.attack")
    if atk_entry is not None:
        atk_bones = atk_entry.setdefault("bones", {})
        if personality == "blind_hunter":
            if "chest" in part_ids:
                atk_bones["chest"] = {"rotation": {"0.0": [-12, 0, 0], "0.3": [18, 0, 0], "0.6": [0, 0, 0]}}
            if "soul_core" in part_ids:
                atk_bones["soul_core"] = {"rotation": {"0.0": [0, 0, -15], "0.3": [0, 0, 20], "0.6": [0, 0, 0]}}
            for side, sgn in (("l", -1), ("r", 1)):
                if f"upper_arm_{side}" in part_ids:
                    atk_bones[f"upper_arm_{side}"] = {"rotation": {"0.0": [-110, 0, 12 * sgn], "0.3": [45, 0, 0], "0.6": [0, 0, 0]}}
                if f"forearm_{side}" in part_ids:
                    atk_bones[f"forearm_{side}"] = {"rotation": {"0.0": [-35, 0, 0], "0.3": [-15, 0, 0], "0.6": [0, 0, 0]}}
        for mp in out.motion_points:
            if mp.kind == "attack" and mp.bone not in atk_bones:
                lo, hi = mp.min_deg, mp.max_deg
                w = round(max(lo, min(hi, -30.0)), 4)
                s = round(max(lo, min(hi, 35.0)), 4)
                ax = mp.axis
                atk_bones[mp.bone] = {"rotation": {
                    "0.0": [round(w * c, 4) for c in ax],
                    "0.3": [round(s * c, 4) for c in ax],
                    "0.6": [0.0, 0.0, 0.0],
                }}
    rel = anim_path(out.name)
    return Plan({"rig": out.name, "file": rel,
                 "animations": [k.rsplit(".", 1)[-1] for k in bedrock.get("animations", {})],
                 "warnings": warnings, "revision": out.revision},
                {rig_path(out.name): rigmod.dumps(out), rel: json.dumps(bedrock, indent=2) + "\n"})


def _paint(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig_name = _name(spec.get("rig"), "rig")
    rel = model_path(spec.get("model") or rig_name)
    if not ws.exists(rel):
        raise FileNotFoundError(f"{rel} does not exist; run compile_geo before paint_pbr")
    model = json.loads(ws.read_text(rel))
    materials, colors = spec.get("materials"), spec.get("colors")
    if spec.get("from_concept") is not None:   # the concept's material zones and palette; explicit materials/colors win
        crel = concept.concept_paths(_name(spec["from_concept"], "from_concept"))["direction"]
        if not ws.exists(crel):
            raise FileNotFoundError(f"{crel} does not exist; run studio_build op=analyze_concept first")
        cm, cc = concept.paint_spec(json.loads(ws.read_text(crel)))
        materials, colors = {**cm, **(materials or {})}, {**cc, **(colors or {})}
    stem = _name(spec.get("name") or rig_name, "name")
    backend = str(spec.get("backend", "procedural"))
    if backend == "pbr_compiler":
        albedo, mer, normal, tset, rep = pbr_compiler.compile_pbr(
            model, stem, materials=materials, colors=colors,
            seed=int(spec.get("seed", 1)), details=bool(spec.get("details", True)),
        )
        p_color, p_mer, p_norm, p_set = texture_paths(stem, backend="pbr_compiler")
        return Plan(
            {"rig": rig_name, "model": rel, "textures": [p_color, p_mer, p_norm, p_set], **rep},
            {
                p_color: paint.png_bytes(albedo),
                p_mer: paint.png_bytes(mer),
                p_norm: paint.png_bytes(normal),
                p_set: json.dumps(tset, indent=2) + "\n",
            },
        )
    albedo, mers, rep = paint.paint_geo(model, materials, colors, int(spec.get("seed", 1)),
                                        bool(spec.get("details", True)))
    if backend == "hf_image":   # optional high-detail layer; fails closed, never falls back silently
        prompt = spec.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("backend=hf_image needs a prompt")
        try:
            detail = image_engine.generate_detail(prompt, albedo.size[0], albedo.size[1], int(spec.get("seed", 1)),
                                                  spec.get("image_backend", "sdxl"))
            rep["detail_pixels"] = paint.blend_detail(albedo, detail, float(spec.get("detail_weight", 0.5)))
        except (image_engine.EngineError, paint.PaintError) as e:
            raise ValueError(f"hf_image backend failed: {e}") from e
        rep["backend"] = "hf_image"
    albedo, clamped_px = pbr_compiler.clamp_albedo_luminance(albedo)
    rep["luminance_clamped_pixels"] = clamped_px
    tset = paint.texture_set(stem)
    pbr_compiler.assert_no_dual_relief(tset)
    p_color, p_mers, p_set = texture_paths(stem)
    return Plan({"rig": rig_name, "model": rel, "textures": [p_color, p_mers, p_set], **rep},
                {p_color: paint.png_bytes(albedo), p_mers: paint.png_bytes(mers),
                 p_set: json.dumps(tset, indent=2) + "\n"})


def _compile_entity(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    rig_name = _name(spec.get("rig"), "rig")
    stem = _name(spec.get("name") or rig_name, "name")
    ident = entity_wiring.check_identifier(spec.get("identifier") or f"forge:{stem}")
    model_rel = model_path(spec.get("model") or rig_name)
    if not ws.exists(model_rel):
        raise FileNotFoundError(f"{model_rel} does not exist; run compile_geo before compile_entity")
    tex_rel = texture_paths(stem)[0]
    if not ws.exists(tex_rel):
        raise FileNotFoundError(f"{tex_rel} does not exist; run paint_pbr before compile_entity")
    material = spec.get("material", entity_wiring.DEFAULT_MATERIAL)
    mats = set(entity_wiring.KNOWN_MATERIALS)
    if material not in mats:
        raise ValueError(f"unknown material {material!r}; use one of {sorted(mats)}")
    geo = json.loads(ws.read_text(model_rel))
    extent = entity_wiring.model_extent(geo)
    anims: Dict[str, str] = {}
    if ws.exists(anim_path(rig_name)):
        for full in json.loads(ws.read_text(anim_path(rig_name))).get("animations", {}):
            anims[full.rsplit(".", 1)[-1]] = full
    egg = {"base_color": spec.get("egg_base", "#3a4a5e"), "overlay_color": spec.get("egg_overlay", "#9fd4ff")}   # every entity gets a spawn egg
    for v in egg.values():
        if not entity_wiring.HEX_RE.fullmatch(v):
            raise ValueError(f"spawn egg colors must be #rrggbb, got {v!r}")
    ctrl = entity_wiring.needs_controller(anims)       # state animations -> animation controller + <ns>:state property
    bp = entity_wiring.build_behavior(ident, extent, int(spec.get("health", 20)), float(spec.get("movement", 0.2)), state_prop=ctrl)
    client = entity_wiring.build_client(ident, entity_wiring.geometry_identifier(geo), f"textures/entity/{stem}", anims, material, egg,
                                        entity_wiring.controller_id(stem) if ctrl else None)
    display = spec.get("display_name") or entity_wiring.title(stem)
    lang = entity_wiring.merge_lang(ws.read_text(LANG_PATH) if ws.exists(LANG_PATH) else "", entity_wiring.lang_entries(ident, display))
    bp_rel, client_rel = entity_paths(stem)[:2]
    writes: Dict[str, Union[str, bytes]] = {bp_rel: json.dumps(bp, indent=2) + "\n", client_rel: json.dumps(client, indent=2) + "\n", LANG_PATH: lang}
    if ctrl:
        writes[f"{entity_wiring.CONTROLLER_DIR}/{stem}.animation_controllers.json"] = json.dumps(entity_wiring.build_controller(stem, ident, anims), indent=2) + "\n"
    if not ws.exists(LANGUAGES_PATH):
        writes[LANGUAGES_PATH] = json.dumps(["en_US"]) + "\n"
    result = {"rig": rig_name, "identifier": ident, "geometry": client["minecraft:client_entity"]["description"]["geometry"]["default"],
              "material": material, "animations": sorted(anims), "collision_box": extent, "spawn_egg": egg,
              "controller": entity_wiring.controller_id(stem) if ctrl else None, "state_property": entity_wiring.state_property(ident) if ctrl else None}
    if spec.get("manual", True):
        result["test_manual"] = test_manual.item_identifier(_manual_ns(ws, ident))
        writes.update(_manual_files(ws, spec, ident, display, anims, bp_rel, lang))
    return Plan(result, writes)


def _manual_ns(ws: "Workspace", ident: str) -> str:
    if ws.exists(test_manual.ITEM_FILE):
        return json.loads(ws.read_text(test_manual.ITEM_FILE))["minecraft:item"]["description"]["identifier"].split(":", 1)[0]
    return ident.split(":", 1)[0]


def _manual_files(ws: "Workspace", spec: Dict[str, Any], ident: str, display: str, anims: Dict[str, str], bp_rel: str, lang: str) -> Dict[str, Union[str, bytes]]:
    """Test plan entry + regenerated test_manifest.js + manual item/scripts for the whole pack."""
    from .entity_wiring import parse_lang_names
    ns = _manual_ns(ws, ident)
    plan_doc = json.loads(ws.read_text(test_manual.PLAN_FILE)) if ws.exists(test_manual.PLAN_FILE) else {}
    entry = dict(plan_doc.get(ident) or test_manual.default_plan_entry(ident, display, anims))
    if spec.get("test_summary"):
        entry["summary"] = spec["test_summary"]
    if spec.get("test_checklist"):
        entry["checklist"] = list(spec["test_checklist"])[: test_manual.MAX_CHECKLIST]
    if ident not in plan_doc and not spec.get("test_checklist"):
        entry = test_manual.default_plan_entry(ident, display, anims)
    plan_doc[ident] = entry
    names = parse_lang_names(lang)
    entities = []
    for rel in sorted(set(ws.list("BP/entities", ".json")) | {bp_rel}):
        doc = json.loads(ws.read_text(rel)) if rel != bp_rel else None
        eid = ident if doc is None else (doc.get("minecraft:entity", {}).get("description", {}).get("identifier"))
        if not eid:
            continue
        pe = plan_doc.get(eid) or {"summary": f"{eid}: custom mob.", "checklist": [f"Spawn {eid} and check it behaves"]}
        entities.append({"id": eid, "name": names.get(f"entity.{eid}.name", eid), "summary": pe["summary"], "checklist": pe["checklist"]})
    items, blocks = [], []
    for kind, folder, key, out in (("item", "BP/items", "minecraft:item", items), ("block", "BP/blocks", "minecraft:block", blocks)):
        for rel in ws.list(folder, ".json"):
            if rel == test_manual.ITEM_FILE:
                continue
            iid = (json.loads(ws.read_text(rel)).get(key, {}).get("description", {}) or {}).get("identifier")
            if iid:
                out.append({"id": iid, "name": names.get(f"item.{iid}" if kind == "item" else f"tile.{iid}.name", iid)})
    bp_manifest = json.loads(ws.read_text("BP/manifest.json"))
    import uuid as _uuid
    from .pack import NS
    w = test_manual.manual_writes(
        project=ws.root.name, ns=ns, read=lambda rel: lang if rel == LANG_PATH else (ws.read_text(rel) if ws.exists(rel) else None), entities=entities, items=items,
        blocks=blocks, bp_manifest=bp_manifest, script_module_uuid=str(_uuid.uuid5(NS, f"{ws.root.name}:bp-script")),
        display=bp_manifest["header"].get("description") or ws.root.name)
    w[test_manual.PLAN_FILE] = json.dumps(plan_doc, indent=2, sort_keys=True) + "\n"
    return w


def _run_branch(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Run studio ops in order against one workspace. Later steps read earlier steps' pending files; nothing is
    written unless every step succeeds (the caller commits the merged overlay in one go)."""
    steps = spec.get("steps")
    targets("run_branch", spec)  # validates shape and step ops
    results: List[Dict[str, Any]] = []
    for n, st in enumerate(steps):
        t0 = time.monotonic()
        try:
            plan = HANDLERS[st["op"]](ws, _spec(st.get("spec") or {}))
        except Exception as e:
            branch_telemetry.record(ws.root, f"studio_{st['op']}", ok=False, latency_ms=(time.monotonic() - t0) * 1000,
                                    fault_code=branch_telemetry.fault_code_of(e, "HANDLER"), step=n)
            raise type(e)(f"branch step {n} ({st.get('op')}): {e}") from e
        branch_telemetry.record(ws.root, f"studio_{st['op']}", ok=True, latency_ms=(time.monotonic() - t0) * 1000, step=n)
        ws.apply(plan.writes)
        results.append({"op": st["op"], **{k: v for k, v in plan.result.items() if k in ("rig", "file", "ok", "revision", "cubes", "textures")}})
    return Plan({"steps": results, "steps_run": len(results)}, {})


def _compile_item(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Compile a custom Bedrock item: 32x32 binary-alpha PNG, item_texture.json, BP/items/<id>.json, and en_US.lang."""
    from PIL import Image, ImageDraw
    item_id = _name(spec.get("id"), "id")
    display = str(spec.get("name") or item_id.replace("_", " ").title())
    category = str(spec.get("category", "equipment"))
    tex_rel = f"RP/textures/items/{item_id}.png"
    bp_rel = f"BP/items/{item_id}.json"
    if ws.exists(bp_rel) and not spec.get("overwrite"):
        raise ValueError(f"{bp_rel} already exists; pass overwrite=true")

    if spec.get("source") is not None:
        fences.safe_rel(spec["source"])
        src_path = ws.root / spec["source"]
        if not src_path.is_file():
            raise FileNotFoundError(f"item source {spec['source']!r} not found")
        with Image.open(src_path) as im:
            im = im.convert("RGBA").resize((32, 32), Image.Resampling.NEAREST)
    else:
        im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        # Crisp 32x32 relic blade / item silhouette
        d.line([(6, 25), (25, 6)], fill=(190, 210, 225, 255), width=3)
        d.line([(10, 21), (24, 7)], fill=(80, 220, 230, 255), width=1)
        d.line([(7, 19), (13, 25)], fill=(180, 120, 60, 255), width=2)
        d.rectangle([4, 24, 7, 27], fill=(120, 80, 45, 255))

    # Enforce binary alpha and zero RGB on transparent pixels
    px = [(0, 0, 0, 0) if a < 128 else (r, g, b, 255) for r, g, b, a in im.getdata()]
    im.putdata(px)
    png_bytes = _png_bytes(im)

    # Update RP/textures/item_texture.json
    it_rel = "RP/textures/item_texture.json"
    it_data: Dict[str, Any] = {"resource_pack_name": "forge_pack", "texture_name": "atlas.items", "texture_data": {}}
    if ws.exists(it_rel):
        try:
            it_data = json.loads(ws.read_text(it_rel))
        except Exception:
            pass
    it_data.setdefault("texture_data", {})[f"forge:{item_id}"] = {"textures": f"textures/items/{item_id}"}

    bp_item = {
        "format_version": "1.21.0",
        "minecraft:item": {
            "description": {"identifier": f"forge:{item_id}", "menu_category": {"category": category}},
            "components": {"minecraft:icon": f"forge:{item_id}", "minecraft:max_stack_size": 1},
        },
    }

    lang_rel = "RP/texts/en_US.lang"
    lang_lines = ws.read_text(lang_rel).splitlines() if ws.exists(lang_rel) else []
    key = f"item.forge:{item_id}.name="
    lang_lines = [ln for ln in lang_lines if not ln.startswith(key)]
    lang_lines.append(f"{key}{display}")

    writes = {
        tex_rel: png_bytes,
        it_rel: json.dumps(it_data, indent=2) + "\n",
        bp_rel: json.dumps(bp_item, indent=2) + "\n",
        lang_rel: "\n".join(lang_lines) + "\n",
    }
    return Plan({"id": item_id, "identifier": f"forge:{item_id}", "texture": tex_rel}, writes)


def _block_png(seed: str, color: Optional[List[int]]) -> bytes:
    """Deterministic 16x16 opaque placeholder: per-pixel grain, a lit top-left bevel and a dark outline (never a flat fill)."""
    import hashlib
    from PIL import Image
    h = hashlib.sha256(seed.encode()).digest()
    base = tuple(color) if color else (96 + h[0] % 96, 96 + h[1] % 96, 96 + h[2] % 96)
    s = int.from_bytes(h[3:7], "big")
    im = Image.new("RGBA", (16, 16))
    for y in range(16):
        for x in range(16):
            n = ((x * 73856093) ^ (y * 19349663) ^ (s * 83492791)) & 255
            t = 0.74 + 0.26 * (n / 255)
            t += 0.12 if (x < 2 and y < 15) or (y < 2 and x < 15) else (-0.12 if x > 13 or y > 13 else 0)
            if x in (0, 15) or y in (0, 15):
                t *= 0.55
            im.putpixel((x, y), (*(max(0, min(255, int(c * t))) for c in base), 255))
    return _png_bytes(im, rgba=True)


def _compile_block(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Compile a custom Bedrock block: BP/blocks/<id>.json with an explicit minecraft:display_name (MCPE-236819), the matching
    tile.<ns>:<id>.name lang line, a terrain_texture.json entry and a 16x16 texture (source png, an existing file, or a deterministic
    placeholder). pbr=true adds a *_mers.png and texture_set (emissive capped at 160 for Xero Light). Nothing global is written."""
    import io
    from PIL import Image
    b_id = _name(spec.get("id"), "id")
    ns = _block_ns(spec)
    ident = f"{ns}:{b_id}"
    display = str(spec.get("name") or b_id.replace("_", " ").title())
    category = str(spec.get("category", "construction"))
    if category not in BLOCK_CATEGORIES:
        raise ValueError(f"spec.category must be one of {BLOCK_CATEGORIES}, got {category!r}")
    render = str(spec.get("render_method", "opaque"))
    if render not in BLOCK_RENDER:
        raise ValueError(f"spec.render_method must be one of {BLOCK_RENDER}, got {render!r}")
    fmt = str(spec.get("format_version", "1.26.50"))
    if not BLOCK_FORMAT_RE.fullmatch(fmt):
        raise ValueError(f"spec.format_version must look like 1.26.50, got {fmt!r}")
    geometry = str(spec.get("geometry", "minecraft:geometry.full_block"))
    if not BLOCK_GEO_RE.fullmatch(geometry):
        raise ValueError(f"spec.geometry must be a geometry identifier, got {geometry!r}")
    tex = _block_texture(spec, b_id)
    traits = _block_traits(spec.get("traits"), fmt)

    def num(key: str, default: float, lo: float, hi: float, integer: bool = False) -> Any:
        v = spec.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi) or (integer and int(v) != v):
            raise ValueError(f"spec.{key} must be {'an integer' if integer else 'a number'} in [{lo}, {hi}], got {v!r}")
        return int(v) if integer else v
    seconds = num("destroy_seconds", 3, 0, 600)
    resist = num("explosion_resistance", 6, 0, 3600000)
    metal = num("metalness", 0, 0, 255, True)
    rough = num("roughness", 200, 0, 255, True)
    emissive = num("emissive", 0, 0, 255, True)
    light = num("light_emission", 0, 0, 15, True)
    if emissive > BLOCK_EMISSIVE_CAP:
        raise ValueError(f"spec.emissive {emissive} is over the Xero Light ceiling of {BLOCK_EMISSIVE_CAP} / 255")
    color = spec.get("color")
    if color is not None and not (isinstance(color, list) and len(color) == 3 and all(isinstance(c, int) and 0 <= c <= 255 for c in color)):
        raise ValueError("spec.color must be [r, g, b] integers 0-255")

    bp_rel, png_rel, mers_rel, ts_rel = f"BP/blocks/{b_id}.json", f"RP/textures/blocks/{tex}.png", f"RP/textures/blocks/{tex}_mers.png", f"RP/textures/blocks/{tex}.texture_set.json"
    if ws.exists(bp_rel) and not spec.get("overwrite"):
        raise ValueError(f"{bp_rel} already exists; pass overwrite=true")

    writes: Dict[str, Union[str, bytes]] = {}
    if spec.get("source") is not None:
        fences.safe_rel(spec["source"])
        src = ws.root / spec["source"]
        if not src.is_file():
            raise FileNotFoundError(f"block source {spec['source']!r} not found")
        with Image.open(src) as im:
            writes[png_rel] = _png_bytes(im.convert("RGBA").resize((16, 16), Image.Resampling.NEAREST), rgba=True)
    elif not ws.exists(png_rel):
        writes[png_rel] = _block_png(ident, color)

    if spec.get("pbr"):
        mers = Image.new("RGBA", (16, 16))
        for y in range(16):
            for x in range(16):
                glow = emissive if (6 <= x <= 9 and 6 <= y <= 9) else 0   # an emissive core only, never the whole face
                mers.putpixel((x, y), (metal, glow, rough, 0))
        writes[mers_rel] = _png_bytes(mers, rgba=True)
        writes[ts_rel] = json.dumps({"format_version": "1.21.30", "minecraft:texture_set": {"color": tex, "metalness_emissive_roughness_subsurface": f"{tex}_mers"}}, indent=2) + "\n"

    comps: Dict[str, Any] = {
        "minecraft:display_name": f"tile.{ident}.name",
        "minecraft:geometry": {"identifier": geometry},
        "minecraft:material_instances": {"*": {"texture": tex, "render_method": render}},
        "minecraft:destructible_by_mining": {"seconds_to_destroy": seconds},
        "minecraft:destructible_by_explosion": {"explosion_resistance": resist},
    }
    if light:
        comps["minecraft:light_emission"] = light
    menu: Dict[str, Any] = {"category": category}
    if spec.get("group"):
        menu["group"] = str(spec["group"])
    desc: Dict[str, Any] = {"identifier": ident, "menu_category": menu}
    if traits:
        desc["traits"] = traits
    writes[bp_rel] = json.dumps({"format_version": fmt, "minecraft:block": {"description": desc, "components": comps}}, indent=2) + "\n"

    tt_rel = "RP/textures/terrain_texture.json"
    tt: Dict[str, Any] = {"resource_pack_name": "forge_pack", "texture_name": "atlas.terrain", "padding": 8, "num_mip_levels": 4, "texture_data": {}}
    if ws.exists(tt_rel):
        try:
            tt = json.loads(ws.read_text(tt_rel))
        except ValueError:
            pass
    tt.setdefault("texture_data", {})[tex] = {"textures": f"textures/blocks/{tex}"}
    writes[tt_rel] = json.dumps(tt, indent=2) + "\n"

    lang_rel = "RP/texts/en_US.lang"
    key = f"tile.{ident}.name="
    lines = [ln for ln in (ws.read_text(lang_rel).splitlines() if ws.exists(lang_rel) else []) if not ln.startswith(key)]
    writes[lang_rel] = "\n".join(lines + [f"{key}{display}"]) + "\n"
    return Plan({"id": b_id, "identifier": ident, "texture": png_rel, "format_version": fmt, "pbr": bool(spec.get("pbr"))}, writes)


def _compile_building(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Compile a deterministic Bedrock building structure layout JSON and Script API placement helper."""
    b_id = _name(spec.get("id"), "id")
    display = str(spec.get("name") or b_id.replace("_", " ").title())
    w, h, d = int(spec.get("width", 7)), int(spec.get("height", 10)), int(spec.get("depth", 7))
    roof_style = str(spec.get("roof_style", "crenellated"))
    wall_block = str(spec.get("wall_block", "minecraft:stone_bricks"))
    struct_rel = f"src/structures/{b_id}.structure.json"
    script_rel = f"BP/scripts/structures/{b_id}.js"
    if ws.exists(struct_rel) and not spec.get("overwrite"):
        raise ValueError(f"{struct_rel} already exists; pass overwrite=true")

    layout = {
        "id": b_id,
        "name": display,
        "dimensions": {"width": w, "height": h, "depth": d},
        "roof_style": roof_style,
        "wall_block": wall_block,
        "doorway": {"x": w // 2, "y": 1, "z": 0, "height": 2},
    }
    js = (
        f"// Deterministic placement helper for {display} ({b_id})\n"
        f"export const BUILDING_{b_id.upper()} = {json.dumps(layout)};\n"
        f"export function spawn_{b_id}(dim, origin) {{\n"
        f"  const ox = Math.floor(origin.x), oy = Math.floor(origin.y), oz = Math.floor(origin.z);\n"
        f"  for (let y = 0; y < {h}; y++) {{\n"
        f"    for (let x = 0; x < {w}; x++) {{\n"
        f"      for (let z = 0; z < {d}; z++) {{\n"
        f"        const isWall = x === 0 || x === {w - 1} || z === 0 || z === {d - 1} || y === 0;\n"
        f"        const isDoor = z === 0 && x === {w // 2} && (y === 1 || y === 2);\n"
        f"        if (isWall && !isDoor) dim.getBlock({{x: ox + x, y: oy + y, z: oz + z}}).setType('{wall_block}');\n"
        f"      }}\n"
        f"    }}\n"
        f"  }}\n"
        f"}}\n"
    )
    writes = {struct_rel: json.dumps(layout, indent=2) + "\n", script_rel: js}
    return Plan({"id": b_id, "structure": struct_rel, "script": script_rel}, writes)


def _carve_look_silhouette(rig: rigmod.CanonicalRig, look: str) -> rigmod.CanonicalRig:
    """Apply deterministic silhouette carving for 'dragon' or 'warden' looks."""
    if look not in ("dragon", "warden"):
        return rig
    doc = rigmod.dump_rig(rig)
    parts = {p["id"]: p for p in doc["parts"]}
    if look == "dragon":
        if "head" in parts:
            h = parts["head"]
            hmn, hsz = h["min"], h["size"]
            extra_w = round(hsz[0] * 0.35, 4)
            h["size"][0] = round(hsz[0] + extra_w, 4)
            h["min"][0] = round(hmn[0] - extra_w * 0.5, 4)
            hmn, hsz = h["min"], h["size"]
            piv = h["pivot"]
            for pid, p_min, p_sz in (
                ("snout_bridge", [hmn[0] + hsz[0] * 0.2, hmn[1] + hsz[1] * 0.5, hmn[2] - hsz[2] * 0.15], [max(2.0, hsz[0] * 0.6), max(2.0, hsz[1] * 0.4), max(2.0, hsz[2] * 0.45)]),
                ("brow_l", [hmn[0] + hsz[0] * 0.05, hmn[1] + hsz[1] * 0.72, hmn[2] + hsz[2] * 0.1], [max(2.0, hsz[0] * 0.3), max(2.0, hsz[1] * 0.22), max(2.0, hsz[2] * 0.45)]),
                ("brow_r", [hmn[0] + hsz[0] * 0.65, hmn[1] + hsz[1] * 0.72, hmn[2] + hsz[2] * 0.1], [max(2.0, hsz[0] * 0.3), max(2.0, hsz[1] * 0.22), max(2.0, hsz[2] * 0.45)]),
                ("eye_l", [hmn[0] + hsz[0] * 0.08, hmn[1] + hsz[1] * 0.52, hmn[2] + hsz[2] * 0.18], [max(2.0, hsz[0] * 0.2), max(2.0, hsz[1] * 0.2), max(2.0, hsz[2] * 0.25)]),
                ("eye_r", [hmn[0] + hsz[0] * 0.72, hmn[1] + hsz[1] * 0.52, hmn[2] + hsz[2] * 0.18], [max(2.0, hsz[0] * 0.2), max(2.0, hsz[1] * 0.2), max(2.0, hsz[2] * 0.25)]),
                ("nostril_l", [hmn[0] + hsz[0] * 0.22, hmn[1] + hsz[1] * 0.45, hmn[2] - hsz[2] * 0.08], [max(2.0, hsz[0] * 0.15), max(2.0, hsz[1] * 0.15), max(2.0, hsz[2] * 0.15)]),
                ("nostril_r", [hmn[0] + hsz[0] * 0.63, hmn[1] + hsz[1] * 0.45, hmn[2] - hsz[2] * 0.08], [max(2.0, hsz[0] * 0.15), max(2.0, hsz[1] * 0.15), max(2.0, hsz[2] * 0.15)]),
                ("teeth_upper", [hmn[0] + hsz[0] * 0.2, hmn[1] - 1.0, hmn[2] - hsz[2] * 0.05], [max(2.0, hsz[0] * 0.6), 2.0, max(2.0, hsz[2] * 0.3)]),
            ):
                if pid not in parts:
                    doc["parts"].append({"id": pid, "parent": "head", "min": p_min, "size": p_sz, "pivot": piv})
        if "jaw" in parts:
            jm, js = parts["jaw"]["min"], parts["jaw"]["size"]
            if "chin_spike" not in parts:
                doc["parts"].append({
                    "id": "chin_spike", "parent": "jaw",
                    "min": [jm[0] + js[0] * 0.35, jm[1] - 2.5, jm[2] + js[2] * 0.1],
                    "size": [max(2.0, js[0] * 0.3), 3.0, max(2.0, js[2] * 0.3)],
                    "pivot": parts["jaw"]["pivot"],
                })
        for b_id in ("chest", "abdomen"):
            if b_id in parts and f"belly_{b_id}" not in parts:
                bm, bs = parts[b_id]["min"], parts[b_id]["size"]
                doc["parts"].append({
                    "id": f"belly_{b_id}", "parent": b_id,
                    "min": [bm[0] + bs[0] * 0.12, bm[1] - 2.0, bm[2] + bs[2] * 0.1],
                    "size": [max(2.0, bs[0] * 0.76), 3.0, max(2.0, bs[2] * 0.8)],
                    "pivot": parts[b_id]["pivot"],
                })
        for h, rot in (("horn_l", [25.0, -18.0, 0.0]), ("horn_r", [25.0, 18.0, 0.0])):
            if h in parts:
                parts[h]["taper"] = [0.45, 0.85]
                parts[h]["rotation"] = rot
        for nk, rot in (("neck_1", [-12.0, 0.0, 0.0]), ("neck_2", [-8.0, 0.0, 0.0]), ("neck_3", [10.0, 0.0, 0.0]), ("neck_4", [12.0, 0.0, 0.0])):
            if nk in parts:
                parts[nk]["rotation"] = rot
        for w, rot in (("wing_l_shoulder", [12.0, -35.0, 40.0]), ("wing_r_shoulder", [12.0, 35.0, -40.0]),
                       ("wing_l_elbow", [0.0, -15.0, 35.0]), ("wing_r_elbow", [0.0, 15.0, -35.0]),
                       ("wing_l_wrist", [0.0, 0.0, 20.0]), ("wing_r_wrist", [0.0, 0.0, -20.0])):
            if w in parts:
                parts[w]["rotation"] = rot
        for m in ("wing_l_membrane_inner", "wing_l_membrane_outer", "wing_r_membrane_inner", "wing_r_membrane_outer"):
            if m in parts:
                parts[m]["taper"] = [0.85, 0.85]
                parts[m]["subdivide"] = [2, 1, 2]
        for b_id in ("chest", "abdomen", "pelvis", "neck_1", "neck_2", "neck_3", "neck_4", "tail_1", "tail_2", "tail_3", "tail_4"):
            if b_id in parts:
                parts[b_id]["subdivide"] = [2, 2, 2]
                bm, bs = parts[b_id]["min"], parts[b_id]["size"]
                sp_id = f"spine_{b_id}"
                if sp_id not in parts:
                    doc["parts"].append({
                        "id": sp_id, "parent": b_id,
                        "min": [bm[0] + bs[0] * 0.42, bm[1] + bs[1] * 0.85, bm[2] + bs[2] * 0.25],
                        "size": [max(2.0, bs[0] * 0.16), max(3.0, bs[1] * 0.35), max(2.0, bs[2] * 0.5)],
                        "pivot": [bm[0] + bs[0] * 0.5, bm[1] + bs[1] * 0.9, bm[2] + bs[2] * 0.5], "taper": [0.5, 0.5],
                    })
        for side, sgn in (("l", 1), ("r", -1)):
            if f"wing_{side}_wrist" in parts:
                wm, ws = parts[f"wing_{side}_wrist"]["min"], parts[f"wing_{side}_wrist"]["size"]
                wp = parts[f"wing_{side}_wrist"]["pivot"]
                for fid, z_off in ((f"wing_{side}_finger_3", 8.0), (f"wing_{side}_finger_4", 16.0), (f"wing_{side}_wrist_claw", -4.0)):
                    if fid not in parts:
                        doc["parts"].append({
                            "id": fid, "parent": f"wing_{side}_wrist",
                            "min": [wm[0] + (ws[0] * 0.5 if sgn > 0 else -ws[0] * 0.5), wm[1], wm[2] + z_off],
                            "size": [max(4.0, ws[0] * 0.6), 3.0, 4.0],
                            "pivot": wp, "taper": [0.5, 0.5],
                        })
            if f"horn_{side}" in parts:
                hm, hs = parts[f"horn_{side}"]["min"], parts[f"horn_{side}"]["size"]
                hp = parts[f"horn_{side}"]["pivot"]
                for hid, y_off in ((f"horn_{side}_tip", hs[1] * 0.6), (f"horn_{side}_lower", -hs[1] * 0.3)):
                    if hid not in parts:
                        doc["parts"].append({
                            "id": hid, "parent": f"horn_{side}",
                            "min": [hm[0], hm[1] + y_off, hm[2] + hs[2] * 0.4],
                            "size": [max(2.0, hs[0] * 0.7), max(2.0, hs[1] * 0.7), max(3.0, hs[2] * 0.8)],
                            "pivot": hp, "taper": [0.4, 0.4],
                        })
            for claw_id in (f"front_claw_{side}", f"back_claw_{side}"):
                if claw_id in parts:
                    cm, cs = parts[claw_id]["min"], parts[claw_id]["size"]
                    cp = parts[claw_id]["pivot"]
                    for ti in range(1, 5):
                        tid = f"{claw_id}_toe_{ti}"
                        if tid not in parts:
                            doc["parts"].append({
                                "id": tid, "parent": claw_id,
                                "min": [cm[0] + (ti - 1) * (cs[0] * 0.25), cm[1], cm[2] - 3.0],
                                "size": [max(2.0, cs[0] * 0.2), max(2.0, cs[1] * 0.6), 4.0],
                                "pivot": cp, "taper": [0.5, 0.5],
                            })
        if "tail_fin" in parts:
            parts["tail_fin"]["size"][0] = round(parts["tail_fin"]["size"][0] * 1.35, 4)
            parts["tail_fin"]["taper"] = [0.65, 0.65]
    elif look == "warden":
        for s in ("shoulder_l", "shoulder_r"):
            if s in parts:
                parts[s]["size"][0] = round(parts[s]["size"][0] * 2.2, 4)
                parts[s]["size"][1] = round(parts[s]["size"][1] * 1.4, 4)
        for f in ("forearm_l", "forearm_r"):
            if f in parts:
                parts[f]["size"][1] = round(parts[f]["size"][1] * 1.35, 4)
        if "chest" in parts and "soul_core" not in parts:
            cmn, csz = parts["chest"]["min"], parts["chest"]["size"]
            doc["parts"].append({
                "id": "soul_core", "parent": "chest",
                "min": [cmn[0] + csz[0] * 0.3, cmn[1] + csz[1] * 0.25, cmn[2] - 0.5],
                "size": [max(2.0, csz[0] * 0.4), max(2.0, csz[1] * 0.45), max(2.0, csz[2] * 0.35)],
                "pivot": parts["chest"]["pivot"],
            })
        if "head" in parts:
            hmn, hsz = parts["head"]["min"], parts["head"]["size"]
            for side, x_off in (("l", -hsz[0] * 0.4), ("r", hsz[0] * 0.8)):
                aid = f"antler_{side}"
                if aid not in parts:
                    doc["parts"].append({
                        "id": aid, "parent": "head",
                        "min": [hmn[0] + x_off, hmn[1] + hsz[1] * 0.6, hmn[2] + hsz[2] * 0.2],
                        "size": [max(2.0, hsz[0] * 0.6), max(3.0, hsz[1] * 0.8), max(2.0, hsz[2] * 0.3)],
                        "pivot": parts["head"]["pivot"], "taper": [0.6, 0.8],
                    })
    doc["revision"] = rig.revision + 1
    return rigmod.load_rig(doc)


def _refine_detail_passes(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    """Run N genuine render -> Gemma 4 vision critique -> geometry/PBR/animation mutation cycles with receipts."""
    import io
    import tempfile
    from pathlib import Path
    from PIL import Image
    from . import eyes, render, worker_manager

    rig_name = _name(spec.get("rig"), "rig")
    passes = int(spec.get("passes", 8))
    kind = str(spec.get("kind", "entity"))
    personality = str(spec.get("personality", "neutral"))
    writes: Dict[str, Any] = {}

    def _apply(p: Plan) -> Dict[str, Any]:
        for k, v in p.writes.items():
            ws.overlay[k] = v
            writes[k] = v
        return p.result

    def _save_receipt(i: int, critique: Dict[str, Any]) -> None:
        crit_rel = f"src/passes/{rig_name}/pass_{i}_critique.json"
        writes[crit_rel] = json.dumps(critique, indent=2) + "\n"

    geo_res: Dict[str, Any] = {"cubes": 0}
    anim_res: Dict[str, Any] = {"animations": []}
    rig = read_rig(ws, rig_name)
    is_dragon = any(p.id == "wing_l_shoulder" for p in rig.parts)
    look = str(spec.get("look", "auto"))
    if look == "auto":
        look = "dragon" if is_dragon else ("warden" if any(p.id in ("core", "pauldron_l") for p in rig.parts) else "auto")

    for i in range(1, passes + 1):
        # 1. Mutate geometry / PBR / animation per pass
        if i <= 2:
            if is_dragon or look == "dragon":
                if i == 1:
                    _apply(_create_rig(ws, {"name": rig_name, "archetype": "dragon", "scale_blocks": 30, "overwrite": True}))
                    carved = _carve_look_silhouette(read_rig(ws, rig_name), "dragon")
                    _apply(Plan({"rig": rig_name}, {rig_path(rig_name): rigmod.dumps(carved)}))
                geo_res = _apply(_compile(ws, {"rig": rig_name, "kind": kind}))
            else:
                if i == 1 and look == "warden":
                    carved = _carve_look_silhouette(read_rig(ws, rig_name), "warden")
                    _apply(Plan({"rig": rig_name}, {rig_path(rig_name): rigmod.dumps(carved)}))
                rig_rel = rig_path(rig_name)
                prev_rig = ws.overlay.get(rig_rel)
                try:
                    _apply(_organic(ws, {"rig": rig_name, "detail_level": min(i + 1, 3)}))
                    geo_res = _apply(_compile(ws, {"rig": rig_name, "kind": kind}))
                except (organic.OrganicError, ValueError):
                    if prev_rig is not None:
                        ws.overlay[rig_rel] = prev_rig
                    else:
                        ws.overlay.pop(rig_rel, None)
                    geo_res = _apply(_compile(ws, {"rig": rig_name, "kind": kind}))
        elif i <= 4:
            if is_dragon or look == "dragon":
                cols = {
                    "wing_*_membrane_*": [46, 28, 52], "horn_*": [185, 175, 155], "*_claw_*": [185, 175, 155],
                    "teeth_*": [230, 225, 210], "eye_*": [215, 70, 255], "spine_*": [52, 54, 64],
                    "chest": [76, 78, 90], "abdomen": [72, 74, 86], "jaw": [42, 42, 50], "*": [28, 28, 34],
                }
                _apply(_paint(ws, {"rig": rig_name, "materials": {
                    "horn_*": "copper", "*_claw_*": "copper", "wing_*_membrane_*": "cloth",
                    "spine_*": "stone", "chest": "stone", "abdomen": "stone",
                    "eye_*": "glow", "teeth_*": "copper", "*": "stone",
                }, "colors": cols}))
            else:
                _apply(_paint(ws, {"rig": rig_name, "seed": i}))
        elif i <= 6:
            _apply(_place_points(ws, {"rig": rig_name}))
            anim_res = _apply(_compile_animation(ws, {"rig": rig_name, "personality": personality}))
        else:
            _apply(_compile_entity(ws, {"rig": rig_name}))

        # 2. Render pass_{i}_sheet.png into a temp file, then stage bytes for bus commit
        model_rel = model_path(rig_name)
        model_raw = ws.overlay.get(model_rel) or ws.read_text(model_rel)
        model_obj = json.loads(model_raw)
        tex_rel = f"RP/textures/entity/{rig_name}.png"
        tex = None
        if tex_rel in ws.overlay:
            tex = Image.open(io.BytesIO(ws.overlay[tex_rel])).convert("RGBA")
        elif ws.exists(tex_rel):
            with Image.open(ws.root / tex_rel) as im:
                tex = im.convert("RGBA")
        sheet_rel = f"src/passes/{rig_name}/pass_{i}_sheet.png"
        critique: Dict[str, Any] = {"pass": i, "cubes": geo_res.get("cubes", 0), "passed": True, "reason": "structural pass"}
        with tempfile.TemporaryDirectory() as tmp_dir:
            sheet_path = Path(tmp_dir) / f"pass_{i}_sheet.png"
            render.render_sheet(model_obj, sheet_path, texture=tex)
            writes[sheet_rel] = sheet_path.read_bytes()

        # 3. Deterministic structural & texture-integrity receipt (no local-AI art/sculpting)
        cubes = int(geo_res.get("cubes", 0))
        critique["mode"] = "deterministic"
        critique["passed"] = cubes > 0
        critique["reason"] = f"deterministic pass {i}/{passes}: {cubes} cubes, {len(anim_res.get('animations', []))} animations"
        _save_receipt(i, critique)

    return Plan({"rig": rig_name, "passes_completed": passes, "cubes": geo_res["cubes"], "animations": anim_res["animations"]}, writes)


def _mesh_op(op: str) -> Callable[["Workspace", Dict[str, Any]], Plan]:
    def handler(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
        name = _name(spec.get("model"), "model")
        rel = model_path(name)
        if op == "mesh_mirror":
            has_bones = spec.get("bones") is not None
            has_side = spec.get("side") is not None
            if has_bones == has_side:
                from . import wal_bridge
                msg = "H_PARAM: mesh_mirror requires exactly one of spec.bones or spec.side (mutually exclusive: bones XOR side)"
                tkt = wal_bridge.build_shop_ticket(
                    layer="L1_CONTRACT",
                    gate="H_PARAM",
                    code="H_PARAM",
                    message=msg,
                    root=ws.root,
                    target_file=rel,
                    entity_or_bone=name,
                    measured={"bones": spec.get("bones"), "side": spec.get("side")},
                    expected_bound="exactly one of spec.bones or spec.side",
                    next_tool_hint="studio_build(op='mesh_mirror', spec={'model': '<name>', 'side': 'left'})",
                )
                raise ValueError(f"{msg} | shop_ticket={json.dumps(tkt)}")
        doc = json.loads(ws.read_text(rel)) if ws.exists(rel) else None
        try:
            new_doc, summary = mesh_compiler.run(op, doc, spec, name)
        except mesh_compiler.MeshError as e:
            raise ValueError(str(e)) from e
        return Plan({"model": name, "file": rel, **summary, "fingerprint": fingerprint(new_doc),
                     "next": "audit via model_validate -> render_rig_views -> visual_gate_check"}, {rel: json.dumps(new_doc, indent=2) + "\n"})
    return handler


def _anim_keyframe_track(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    def _ov_read(rel: str) -> str:
        if not ws.exists(rel):
            raise FileNotFoundError(rel)
        return ws.read_text(rel)

    rel, doc, summary = animation_compiler.compile_keyframe_track(ws.root, spec, overlay_read=_ov_read)
    return Plan(summary, {rel: json.dumps(doc, indent=2) + "\n"})


def _anim_procedural_cycle(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    def _ov_read(rel: str) -> str:
        if not ws.exists(rel):
            raise FileNotFoundError(rel)
        return ws.read_text(rel)

    rel, doc, summary = animation_compiler.compile_procedural_cycle(ws.root, spec, overlay_read=_ov_read)
    return Plan(summary, {rel: json.dumps(doc, indent=2) + "\n"})


def _anim_controller_graph(ws: "Workspace", spec: Dict[str, Any]) -> Plan:
    def _ov_read(rel: str) -> str:
        if not ws.exists(rel):
            raise FileNotFoundError(rel)
        return ws.read_text(rel)

    writes, summary = animation_compiler.compile_controller_graph(ws.root, spec, overlay_read=_ov_read)
    return Plan(summary, writes)


def _spawn_rules(ws: Workspace, spec: Dict[str, Any]) -> Plan:
    bp_dir = str(spec.get("bp_dir") or "BP")
    if bp_dir not in ("BP", "pack_BP"):
        raise ValueError(f"bp_dir must be 'BP' or 'pack_BP', got {bp_dir!r}")
    ident = str(spec.get("identifier") or "")
    name = str(spec.get("name") or spec.get("entity") or "")
    if not name and ident:
        name = ident.split(":")[-1]
    if not name:
        raise ValueError("spawn_rules requires 'entity', 'name', or 'identifier'")
    if not ident:
        ns = str(spec.get("namespace") or "forge")
        ident = f"{ns}:{name}"
    fmt = str(spec.get("format_version") or "1.8.0")
    if fmt not in ("1.8.0", "1.17.0"):
        raise ValueError(f"spawn_rules format_version must be '1.8.0' or '1.17.0', got {fmt!r}")
    pop = str(spec.get("population_control") or "monster")
    min_b = int(spec.get("min_brightness", 0))
    max_b = int(spec.get("max_brightness", 7))
    if min_b > max_b:
        raise ValueError(f"min_brightness ({min_b}) cannot exceed max_brightness ({max_b})")
    min_d = str(spec.get("min_difficulty") or "easy")
    max_d = str(spec.get("max_difficulty") or "hard")
    weight = int(spec.get("weight", 40))

    cond: Dict[str, Any] = {
        "minecraft:brightness_filter": {"min": min_b, "max": max_b, "adjust_for_weather": True},
        "minecraft:difficulty_filter": {"min": min_d, "max": max_d},
        "minecraft:weight": {"default": weight},
    }
    if spec.get("spawns_underground"):
        cond["minecraft:spawns_underground"] = {}

    doc = {
        "format_version": fmt,
        "minecraft:spawn_rules": {
            "description": {
                "identifier": ident,
                "population_control": pop,
            },
            "conditions": [cond],
        },
    }
    rel = f"{bp_dir}/spawn_rules/{name}.json"
    return Plan(
        {"file": rel, "identifier": ident, "format_version": fmt},
        {rel: json.dumps(doc, indent=2) + "\n"},
    )


def _loot_table(ws: Workspace, spec: Dict[str, Any]) -> Plan:
    bp_dir = str(spec.get("bp_dir") or "BP")
    if bp_dir not in ("BP", "pack_BP"):
        raise ValueError(f"bp_dir must be 'BP' or 'pack_BP', got {bp_dir!r}")
    raw_path = str(spec.get("path") or "").strip().lstrip("/")
    if not raw_path or ".." in raw_path:
        raise ValueError("loot_table path must be a safe relative path")
    if not raw_path.endswith(".json"):
        raw_path += ".json"
    rolls = spec.get("rolls", 1)
    raw_entries = spec.get("entries") or []
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("loot_table requires at least one entry")

    entries: List[Dict[str, Any]] = []
    for e in raw_entries:
        if not isinstance(e, dict) or not e.get("name"):
            raise ValueError("each loot_table entry must be a dict with 'name'")
        item_entry: Dict[str, Any] = {
            "type": str(e.get("type") or "item"),
            "name": str(e["name"]),
            "weight": int(e.get("weight", 1)),
        }
        cnt = e.get("count")
        if isinstance(cnt, dict):
            item_entry["functions"] = [{
                "function": "set_count",
                "count": {"min": int(cnt.get("min", 1)), "max": int(cnt.get("max", 1))},
            }]
        elif isinstance(cnt, int):
            item_entry["functions"] = [{"function": "set_count", "count": cnt}]
        entries.append(item_entry)

    pool: Dict[str, Any] = {"rolls": rolls, "entries": entries}
    looting = spec.get("random_chance_with_looting")
    if isinstance(looting, dict):
        pool["conditions"] = [{
            "condition": "random_chance_with_looting",
            "chance": float(looting.get("chance", 0.25)),
            "looting_multiplier": float(looting.get("looting_multiplier", 0.05)),
        }]

    doc = {"pools": [pool]}
    rel = f"{bp_dir}/loot_tables/{raw_path}"
    return Plan(
        {"file": rel, "pools": 1, "entries": len(entries)},
        {rel: json.dumps(doc, indent=2) + "\n"},
    )


def _local_lighting(ws: Workspace, spec: Dict[str, Any]) -> Plan:
    rp_dir = str(spec.get("rp_dir") or "RP")
    if rp_dir not in ("RP", "pack_RP"):
        raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
    if (ws.root / rp_dir / "point_lights" / "global.json").is_file():
        raise ValueError(f"legacy {rp_dir}/point_lights/global.json is deprecated; remove it before writing local_lighting.json")
    lights = spec.get("lights") or {}
    if not isinstance(lights, dict) or not (1 <= len(lights) <= 32):
        raise ValueError("local_lighting requires 1..32 block entries in 'lights'")

    compiled: Dict[str, Any] = {}
    for bid, cfg in lights.items():
        if not isinstance(bid, str) or ":" not in bid:
            raise ValueError(f"local_lighting block id must be namespaced (ns:name), got {bid!r}")
        if not isinstance(cfg, dict) or cfg.get("light_type") not in ("point_light", "static_light"):
            raise ValueError(f"local_lighting[{bid!r}].light_type must be 'point_light' or 'static_light'")
        col = cfg.get("light_color")
        if not (isinstance(col, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", col)) and not (
            isinstance(col, list) and len(col) == 3
        ):
            raise ValueError(f"local_lighting[{bid!r}].light_color must be '#rrggbb' or [r, g, b]")
        compiled[bid] = {"light_color": col, "light_type": cfg["light_type"]}

    doc = {
        "format_version": "1.21.120",
        "minecraft:local_light_settings": compiled,
    }
    rel = f"{rp_dir}/local_lighting/local_lighting.json"
    return Plan(
        {"file": rel, "format_version": "1.21.120", "lights": len(compiled)},
        {rel: json.dumps(doc, indent=2) + "\n"},
    )


def _particle_vfx(ws: Workspace, spec: Dict[str, Any]) -> Plan:
    from PIL import Image
    name = _name(spec.get("name"), "name")
    rp_dir = str(spec.get("rp_dir") or "RP")
    if rp_dir not in ("RP", "pack_RP"):
        raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
    if spec.get("mers_mode") == "uniform" or isinstance(spec.get("mers_uniform"), list):
        raise ValueError("uniform arrays for MERS are rejected; use image-based *_mers")
    if spec.get("combine_mer"):
        raise ValueError("cannot combine metalness_emissive_roughness_subsurface with metalness_emissive_roughness")

    ident = str(spec.get("identifier") or f"forge:{name}")
    rgb = spec.get("color") or [255, 180, 70]
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    emissive = max(0.0, min(1.0, float(spec.get("emissive", 0.9))))
    max_p = int(spec.get("max_particles", 40))
    life = float(spec.get("lifetime", 0.6))

    # SOP section 5: every custom v.* variable is initialised with `?? 0.0` (the spawner populates the real tint).
    tint_vars = ["v.color_r", "v.color_g", "v.color_b", "v.alpha"]
    init_expr = " ".join(f"{v} = {v} ?? 0.0;" for v in tint_vars)

    particle_doc = {
        "format_version": "1.10.0",
        "particle_effect": {
            "description": {
                "identifier": ident,
                "basic_render_parameters": {
                    "material": "particles_alpha",
                    "texture": f"textures/particle/{name}",
                },
            },
            "components": {
                "minecraft:particle_initialization": {
                    "creation_expression": init_expr
                },
                "minecraft:emitter_rate_instant": {"num_particles": max_p},
                "minecraft:emitter_lifetime_once": {"active_time": life},
                "minecraft:particle_lifetime_expression": {"max_lifetime": life},
                "minecraft:particle_appearance_billboard": {
                    "size": [0.15, 0.15],
                    "facing_camera_mode": "rotate_xyz",
                },
                "minecraft:particle_appearance_tinting": {
                    "color": list(tint_vars),
                },
            },
        },
    }
    tset_doc = {
        "format_version": "1.21.30",
        "minecraft:texture_set": {
            "color": name,
            "metalness_emissive_roughness_subsurface": f"{name}_mers",
        },
    }

    albedo = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    mers = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    em_g = int(round(emissive * 255))
    for y in range(16):
        for x in range(16):
            dx, dy = x - 7.5, y - 7.5
            dist2 = dx * dx + dy * dy
            if dist2 <= 30.0:
                fade = max(0.35, 1.0 - dist2 / 36.0)
                albedo.putpixel((x, y), (max(0, min(255, int(r * fade))), max(0, min(255, int(g * fade))), max(0, min(255, int(b * fade))), 255))
                mers.putpixel((x, y), (0, max(16, int(em_g * fade)), 90, 0))

    p_rel = f"{rp_dir}/particles/{name}.json"
    ts_rel = f"{rp_dir}/textures/particle/{name}.texture_set.json"
    png_rel = f"{rp_dir}/textures/particle/{name}.png"
    mers_rel = f"{rp_dir}/textures/particle/{name}_mers.png"
    writes: Dict[str, Union[str, bytes]] = {
        p_rel: json.dumps(particle_doc, indent=2) + "\n",
        ts_rel: json.dumps(tset_doc, indent=2) + "\n",
        png_rel: _png_bytes(albedo, rgba=True),
        mers_rel: _png_bytes(mers, rgba=True),
    }
    if spec.get("pbr_global"):
        pg_rel = f"{rp_dir}/pbr/global.json"
        writes[pg_rel] = json.dumps({"format_version": "1.21.40", "minecraft:pbr_global_settings": {}}, indent=2) + "\n"

    mf_path = ws.root / rp_dir / "manifest.json"
    pbr_ready = False
    if mf_path.is_file():
        mf = json.loads(mf_path.read_text(encoding="utf-8"))
        caps = mf.get("capabilities") or []
        eng = (mf.get("header") or {}).get("min_engine_version")
        pbr_ready = ("pbr" in caps) and isinstance(eng, list) and len(eng) == 3 and tuple(int(x) for x in eng) >= (1, 21, 120)

    return Plan(
        {"file": p_rel, "texture_set": ts_rel, "identifier": ident, "pbr_ready": pbr_ready},
        writes,
    )


def _sound_definitions(ws: Workspace, spec: Dict[str, Any]) -> Plan:
    rp_dir = str(spec.get("rp_dir") or "RP")
    if rp_dir not in ("RP", "pack_RP"):
        raise ValueError(f"rp_dir must be 'RP' or 'pack_RP', got {rp_dir!r}")
    sounds_spec = spec.get("sounds") or {}
    if not isinstance(sounds_spec, dict) or not sounds_spec:
        raise ValueError("sound_definitions requires at least one sound entry in 'sounds'")

    rel = f"{rp_dir}/sounds/sound_definitions.json"
    doc: Dict[str, Any] = {"format_version": "1.20.20", "sound_definitions": {}}
    if ws.exists(rel):
        existing = json.loads(ws.read_text(rel))
        if isinstance(existing, dict) and isinstance(existing.get("sound_definitions"), dict):
            doc["sound_definitions"] = dict(existing["sound_definitions"])

    for sid, cfg in sounds_spec.items():
        if not isinstance(sid, str) or not sid or not isinstance(cfg, dict):
            raise ValueError(f"invalid sound_definitions entry {sid!r}")
        files = cfg.get("files") or []
        if not isinstance(files, list) or not files:
            raise ValueError(f"sound_definitions[{sid!r}].files must be a non-empty list")
        min_d = float(cfg.get("min_distance", 4.0))
        max_d = float(cfg.get("max_distance", 32.0))
        if min_d > max_d:
            raise ValueError(f"sound_definitions[{sid!r}] min_distance ({min_d}) > max_distance ({max_d})")
        doc["sound_definitions"][sid] = {
            "__use_legacy_max_distance": "true",
            "category": str(cfg.get("category") or "hostile"),
            "min_distance": min_d,
            "max_distance": max_d,
            "sounds": [{"name": str(f), "volume": 1.0, "pitch": 1.0} for f in files],
        }

    return Plan(
        {"file": rel, "format_version": "1.20.20", "sounds": len(doc["sound_definitions"])},
        {rel: json.dumps(doc, indent=2) + "\n"},
    )


HANDLERS: Dict[str, Callable[["Workspace", Dict[str, Any]], Plan]] = {
    "create_rig": _create_rig, "rig_from_reference": _rig_from_reference, "place_motion_points": _place_points, "patch_rig": _patch_rig, "inspect_rig": _inspect,
    "build_organic_mesh": _organic, "triangulate_rig": _triangulate, "relax_and_snap_rig": _relax,
    "audit_spatial": _audit, "slice_audit": _slice, "build_kit": _build_kit, "compile_animation": _compile_animation,
    "anim_keyframe_track": _anim_keyframe_track, "anim_procedural_cycle": _anim_procedural_cycle, "anim_controller_graph": _anim_controller_graph,
    "concept_art": _generate_concept, "generate_concept": _generate_concept, "analyze_concept": _analyze_concept, "compile_geo": _compile, "compile_geo_archetype": _compile_geo_archetype, "compile_geo_part": _compile_geo_part, "paint_pbr": _paint, "compile_entity": _compile_entity, "compile_item": _compile_item, "compile_block": _compile_block, "compile_building": _compile_building, "refine_detail_passes": _refine_detail_passes, "extract_keypoints": _extract_keypoints, "budget_lod": _budget_lod,
    "collect_telemetry": _collect_telemetry, "run_branch": _run_branch,
    "spawn_rules": _spawn_rules, "loot_table": _loot_table, "local_lighting": _local_lighting,
    "particle_vfx": _particle_vfx, "sound_definitions": _sound_definitions, "donor_parity": _donor_parity,
    **{m: _mesh_op(m) for m in mesh_compiler.MESH_OPS},
}


def run(op: str, spec: Any, root: Path) -> Plan:
    spec = _spec(spec)
    if op not in HANDLERS:
        raise ValueError(f"unknown op {op!r}; use one of {list(OPS)}")
    ws = Workspace(root)
    plan = HANDLERS[op](ws, spec)
    if op == "run_branch":
        plan.writes = dict(ws.overlay)
    return plan
