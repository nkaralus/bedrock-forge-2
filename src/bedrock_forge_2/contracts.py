"""Single source of truth for every MCP tool and every studio_build op: inputs, outputs, invariants, failure traps,
VRAM budget and a copy-paste example. The harness validates calls against it, schemas/ and docs/ are generated from it,
local-model grammars are derived from it and RAG 2 `mcp_tool_contracts` is indexed from it."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .entity_wiring import KNOWN_MATERIALS as _KNOWN_MATERIALS

SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"
LOCAL_MODELS = {"qwen": 5200, "deepseek": 9500, "gemma": 3800, "sdxl": 7000}   # approximate peak MiB with context, on a 12 GB card

# ---------------------------------------------------------------- reusable schema pieces

NAME = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}$", "description": "snake_case ASCII, 1-32 chars"}
PROJECT = {"type": "string", "pattern": "^[a-z][a-z0-9_]{1,31}$", "description": "snake_case ASCII, 2-32 chars"}
REL_PATH = {"type": "string", "pattern": "^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$",
            "description": "ASCII project-relative path; no drive letters, no '..'", "x-path": True}
MODEL_FILE = {**REL_PATH, "x-path": True, "description": "ASCII project-relative .geo.json path, e.g. src/models/ship.geo.json"}


def num(lo: Optional[float] = None, hi: Optional[float] = None, default: Any = None, desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "number"}
    if lo is not None:
        s["minimum"] = lo
    if hi is not None:
        s["maximum"] = hi
    if default is not None:
        s["default"] = default
    if desc:
        s["description"] = desc
    return s


def integer(lo: Optional[int] = None, hi: Optional[int] = None, default: Any = None, desc: str = "") -> Dict[str, Any]:
    s = num(lo, hi, default, desc)
    s["type"] = "integer"
    return s


def boolean(default: Optional[bool] = None, desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "boolean"}
    if default is not None:
        s["default"] = default
    if desc:
        s["description"] = desc
    return s


def string(maxlen: int = 300, default: Optional[str] = None, desc: str = "", minlen: int = 0) -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "string", "maxLength": maxlen}
    if minlen:
        s["minLength"] = minlen
    if default is not None:
        s["default"] = default
    if desc:
        s["description"] = desc
    return s


def enum(*vals: str, default: Optional[str] = None, desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "string", "enum": list(vals)}
    if default is not None:
        s["default"] = default
    if desc:
        s["description"] = desc
    return s


def arr(items: Dict[str, Any], lo: int = 0, hi: Optional[int] = None, desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "array", "items": items}
    if lo:
        s["minItems"] = lo
    if hi is not None:
        s["maxItems"] = hi
    if desc:
        s["description"] = desc
    return s


def obj(props: Dict[str, Any], required: Optional[List[str]] = None, extra: bool = False, desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": extra}
    if required:
        s["required"] = list(required)
    if desc:
        s["description"] = desc
    return s


def mapping(value: Dict[str, Any], desc: str = "") -> Dict[str, Any]:
    s: Dict[str, Any] = {"type": "object", "additionalProperties": value}
    if desc:
        s["description"] = desc
    return s


VEC3 = {"type": "array", "items": {"type": "number", "minimum": -4096, "maximum": 4096}, "minItems": 3, "maxItems": 3,
        "description": "[x, y, z] in Bedrock model px; +X east, +Y up, +Z south"}
SIZE3 = {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0, "maximum": 512}, "minItems": 3, "maxItems": 3,
         "description": "[x, y, z] positive size in px"}
INT3 = {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 16}, "minItems": 3, "maxItems": 3}
KP3 = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 2}, "minItems": 3, "maxItems": 3,
       "description": "[x, y, visibility]: x,y normalised 0..1 (y down); visibility 0 hidden / 1 occluded / 2 seen"}
CELL3 = {"type": "array", "items": {"type": "integer", "minimum": -512, "maximum": 512}, "minItems": 3, "maxItems": 3}
RAW_VALUE: Dict[str, Any] = {}   # any JSON value

PART = obj({
    "id": NAME, "parent": {"anyOf": [NAME, {"type": "null"}]}, "min": VEC3, "size": SIZE3, "pivot": VEC3,
    "rotation": VEC3, "subdivide": INT3, "inflate": num(-4, 4, 0), "taper": {
        "type": "array", "items": {"type": "number", "exclusiveMinimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2,
        "description": "[top_x, top_z] fraction of the base kept at the top (stepped frustum)"},
    "mirror_of": NAME,
    "array": obj({"axis": enum("x", "y", "z"), "count": integer(1, 64), "gap": num(0, 64, 0)}, ["axis", "count"],
                 desc="repeat the part count times along axis, chained parent-to-previous")},
    ["id", "min", "size"], desc="Parametric part. Raw cube lists are refused.")

MODULE = obj({"id": NAME, "rel": CELL3, "size": {**CELL3, "items": {"type": "integer", "minimum": 1, "maximum": 64}},
              "parent": NAME}, ["id", "rel", "size"], desc="Kit module in block-grid cells")
BLOCK = {"type": "array", "items": {"anyOf": [{"type": "integer", "minimum": -512, "maximum": 512}, {"type": "string", "maxLength": 64}]},
         "minItems": 4, "maxItems": 4, "description": "[x, y, z, 'block_id']"}
CLEARANCE = obj({"kind": enum("headroom", "chain_drop", "propeller_swing"), "anchor": CELL3, "height": integer(1, 16),
                 "depth": integer(1, 32), "radius": integer(1, 16), "id": string(64), "allow": arr(string(64), 0, 16),
                 "region": arr(CELL3, 2, 2)}, ["kind"])
STEP_OPS = ("generate_concept", "analyze_concept", "create_rig", "rig_from_reference", "place_motion_points", "patch_rig", "inspect_rig", "build_organic_mesh",
            "triangulate_rig", "relax_and_snap_rig", "audit_spatial", "slice_audit", "build_kit", "compile_animation",
            "anim_keyframe_track", "anim_procedural_cycle", "anim_controller_graph",
            "compile_geo", "compile_geo_archetype", "compile_geo_part", "paint_pbr", "compile_entity", "compile_item", "compile_block", "compile_building", "refine_detail_passes", "concept_art",
            "spawn_rules", "loot_table", "local_lighting", "particle_vfx", "sound_definitions", "donor_parity",
            "mesh_mirror", "mesh_extrude_taper", "mesh_bevel_chamfer", "mesh_auto_uv")

PATCH_OP = {"oneOf": [
    obj({"op": enum("add", "replace", "test"), "path": {"type": "string", "pattern": "^/[A-Za-z0-9_/-]{0,200}$"},
         "value": RAW_VALUE}, ["op", "path", "value"]),
    obj({"op": enum("remove"), "path": {"type": "string", "pattern": "^/[A-Za-z0-9_/-]{0,200}$"}}, ["op", "path"]),
    obj({"op": enum("translate"), "ids": arr(NAME, 1, 64), "delta": VEC3}, ["op", "ids", "delta"]),
    obj({"op": enum("mirror"), "ids": arr(NAME, 1, 64), "axis": enum("x", "y", "z", default="x"), "about": num(-4096, 4096, 0),
         "suffix": string(16)}, ["op", "ids"]),
    obj({"op": enum("update_part"), "id": NAME, "set": mapping(RAW_VALUE)}, ["op", "id", "set"]),
    obj({"op": enum("add_part"), "part": PART}, ["op", "part"]),
    obj({"op": enum("remove_part"), "id": NAME, "cascade": boolean(False)}, ["op", "id"]),
    obj({"op": enum("rename_part"), "id": NAME, "to": NAME}, ["op", "id", "to"]),
]}

BONE = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}$", "description": "snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>)"}
SECTION = {"oneOf": [{"type": "number", "exclusiveMinimum": 0, "maximum": 256},
                     {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0, "maximum": 256}, "minItems": 2, "maxItems": 2}],
           "description": "cross-section size, or [a, b] for the two axes perpendicular to the chain"}
JOINT_LIMITS = obj({"role": enum("hinge", "limb", "free_rotor", "fixed", default="limb"), "axes": arr(enum("x", "y", "z"), 0, 3),
                    "min": {"type": "array", "items": {"type": "number", "minimum": -360, "maximum": 360}, "minItems": 3, "maxItems": 3},
                    "max": {"type": "array", "items": {"type": "number", "minimum": -360, "maximum": 360}, "minItems": 3, "maxItems": 3}},
                   desc="explicit rotation envelope in degrees; pose fuzzing sweeps the joint only inside it")

# ---------------------------------------------------------------- contract object


@dataclass(frozen=True)
class Contract:
    kind: str                       # "tool" | "op"
    name: str                       # tool name or studio op name
    tool: str
    when: str
    inputs: Dict[str, Any]          # JSON Schema of the tool arguments (tool) or of `spec` (op)
    outputs: Dict[str, Any]
    invariants: List[str]
    failure_traps: List[str]
    vram_budget: Dict[str, Any]
    example_call: Dict[str, Any]
    op: Optional[str] = None
    writes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"tool": self.tool, "op": self.op, "when": self.when, "inputs": self.inputs, "outputs": self.outputs,
                "invariants": self.invariants, "failure_traps": self.failure_traps, "vram_budget": self.vram_budget,
                "example_call": self.example_call, "writes": self.writes}

    def step_schema(self) -> Dict[str, Any]:
        """For ops: the {op, spec} step a local model emits."""
        return obj({"op": {"type": "string", "const": self.op}, "spec": self.inputs}, ["op", "spec"])


def _vram(*workers: str) -> Dict[str, Any]:
    return {"peak_mb": max([LOCAL_MODELS[w] for w in workers] or [0]), "workers": list(workers),
            "note": "approximate peak with context; one heavy model at a time, released in finally:"}


def _out(props: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


WROTE = arr(string(260))
EX = "demo_mob"


def _tool(name: str, when: str, inputs: Dict[str, Any], outputs: Dict[str, Any], invariants: List[str], traps: List[str],
          example: Dict[str, Any], vram: Optional[Dict[str, Any]] = None) -> Contract:
    return Contract("tool", name, name, when, inputs, outputs, invariants, traps, vram or _vram(),
                    {"tool": name, "arguments": example})


def _op(name: str, when: str, spec: Dict[str, Any], outputs: Dict[str, Any], invariants: List[str], traps: List[str],
        example_spec: Dict[str, Any], writes: List[str], vram: Optional[Dict[str, Any]] = None) -> Contract:
    outputs = copy.deepcopy(outputs)
    outputs["properties"]["wrote"] = WROTE
    outputs["required"] = outputs["required"] + ["wrote"]
    return Contract("op", name, "studio_build", when, spec, outputs, invariants, traps, vram or _vram(),
                    {"tool": "studio_build", "arguments": {"op": name, "spec": example_spec, "project": EX}},
                    op=name, writes=writes)


# ---------------------------------------------------------------- the ten tools

TOOLS: Dict[str, Contract] = {c.name: c for c in [
    _tool("project_init", "Once, at the start of a new add-on: create BP/RP manifests and src/models.",
          obj({"name": PROJECT, "display_name": string(64, ""), "telemetry": boolean(False), "script_api": enum("2.10.0", "1.13.0", default="2.10.0"), "pbr": boolean(False)}, ["name"]),
          _out({"project": string(), "created": arr(string()), "root": string()}, ["project", "created", "root"]),
          ["Refuses an existing project.", "Manifests use stable APIs only; every UUID is a fresh uuid4 minted once at init and persisted (two inits of one name never share UUIDs; a rerun never regenerates them).",
           "telemetry=true adds BP/scripts/forge_telemetry.js (emits `FORGE_TEL {json}` lines for studio_build op=collect_telemetry), the Forge Test Manual item with BP/scripts/forge_manual.js and test_manifest.js, and a stable script module (entry scripts/main.js) for the chosen script_api: 2.10.0 (default) = @minecraft/server 2.10.0 + @minecraft/server-ui 2.2.0 + min_engine_version [1, 26, 50]; 1.13.0 = server 1.13.0 + server-ui 1.3.0 + [1, 21, 30].",
           "pbr=true adds \"capabilities\": [\"pbr\"] to the RP manifest; project_init never writes lighting, fog, sky or local_lighting content."],
          ["Name not snake_case 2-32 chars (GI_2).", "Project already exists."],
          {"name": EX, "display_name": "Demo Mob"}),
    _tool("model_validate", "After every edit to a model and before render_rig_views: geometry, UV, floating-part and detail checks.",
          obj({"project": PROJECT, "model_file": MODEL_FILE, "kind": enum("block", "entity", default="block"),
               "block_file": string(default=""), "local_lighting_file": string(default="")},
              ["project", "model_file"]),
          _out({"ok": boolean(), "errors": arr(string()), "warnings": arr(string()), "cubes": integer(0),
                "bounds": {"type": "object"}, "fingerprint": string()}, ["ok", "errors", "warnings", "cubes", "fingerprint"]),
          ["Read-only; never fixes the model.", "kind=block enforces the 30 px bound and 6+ cube detail; entity allows 512 px.",
           "The fingerprint covers the model and every project texture.",
           "block_file adds the lighting checks: open-lattice fixtures, light_dampening 0, ambient_occlusion 0.0, anti-bleed emission <= 11 (warning)."],
          ["Validating the wrong kind (a mob as 'block' fails the 30 px bound).", "Textures missing or non-binary alpha are reported as errors.",
           "A lantern with a solid glass core or ambient occlusion fails the lighting checks."],
          {"project": EX, "model_file": "src/models/bob.geo.json", "kind": "entity"}),
    _tool("render_rig_views", "After model_validate passes: render the Set-of-Mark sheet (views, anim_strip, turntable, or held_pose) and record the render gate.",
          obj({"project": PROJECT, "model_file": MODEL_FILE, "kind": enum("block", "entity", default="block"),
               "mode": enum("views", "anim_strip", "turntable", "held_pose", default="views"),
               "anim_file": {**REL_PATH, "type": ["string", "null"]},
               "anim_name": {"type": ["string", "null"], "maxLength": 128},
               "frames": {"type": "integer", "enum": [4, 8], "default": 4},
               "hand": enum("main_hand", "off_hand", default="main_hand"),
               "view": enum("first_person", "third_person", default="first_person")},
              ["project", "model_file"]),
          _out({"sheet": string(), "views": arr(string()), "bbox": {"type": "object"}, "cubes": integer(0),
                "defect_code": enum("CLEAN", "AABB_INTERSECTION", "COPLANAR_Z_FIGHT", "VIEWPORT_BOUNDS_CLIP",
                                    "DETACHED_HIERARCHY", "EYE_RELIEF_VIOLATION", default="CLEAN"),
                "fingerprint": string()}, ["sheet", "bbox", "cubes", "fingerprint"]),
          ["Paint textures BEFORE rendering: the sheet maps the albedo through the box-UV and the texture fingerprint feeds the gate.",
           "Editing the model afterwards invalidates the gate."],
          ["Invalid model: the gate is not recorded.", "Rendering before paint_pbr yields flat colours that the strict gate rejects."],
          {"project": EX, "model_file": "src/models/bob.geo.json", "kind": "entity"}),
    _tool("visual_gate_check", "After render_rig_views on the current model version: deterministic quality checks, then the vision reviewer.",
          obj({"project": PROJECT, "model_file": MODEL_FILE, "question": string(300, ""),
               "kind": enum("block", "entity", default="block"),
               "concept_image": {**REL_PATH, "type": ["string", "null"]},
               "mode": enum("views", "anim_strip", default="views")}, ["project", "model_file"]),
          _out({"passed": boolean(), "reason": string(), "fingerprint": string()}, ["passed", "reason", "fingerprint"]),
          ["Requires render_rig_views for this exact fingerprint.", "kind=entity needs >=3 bones and pivots, a non-flat albedo, a varied *_mers.png and no floating parts before Gemma is asked.",
           "Fails closed when the vision server is down or answers unparseably."],
          ["Flat, untextured, unarticulated or floating models FAIL without asking the model.", "Vision worker cannot start: no pass is recorded."],
          {"project": EX, "model_file": "src/models/bob.geo.json", "question": "", "kind": "entity"}, _vram("gemma")),
    _tool("export_model", "After render_rig_views: copy the model to RP/models/entity/<export_name>.geo.json.",
          obj({"project": PROJECT, "model_file": MODEL_FILE, "export_name": NAME}, ["project", "model_file", "export_name"]),
          _out({"exported": string(), "fingerprint": string()}, ["exported", "fingerprint"]),
          ["Requires render_rig_views for this exact fingerprint.", "Files declaring minecraft:player are fenced."],
          ["Exporting before rendering is refused.", "Identifier 'minecraft:player' is refused."],
          {"project": EX, "model_file": "src/models/bob.geo.json", "export_name": "bob"}),
    _tool("package_pack", "Last step: zip BP and RP into dist/<project>-<version>.mcaddon once every exported model has a visual pass.",
          obj({"project": PROJECT, "version": {"type": "string", "pattern": "^[0-9]{1,4}[.][0-9]{1,4}[.][0-9]{1,4}$"},
               "bump": boolean(True, "true (default): raise the manifest patch version first. false: package the current manifest version without touching the manifests or forge_build_info.js; version must equal it."),
               "deploy": boolean(False, "false (default): never touch the com.mojang dev folders. true: also replace the development_behavior_packs / development_resource_packs copies; an unbumped build is refused.")},
              ["project", "version"]),
          _out({"package": string(), "models": arr(string())}, ["package", "models"]),
          ["Requires visual_gate_check at level visual for every exported model fingerprint (with the texture fingerprint).",
           "bump=true (default) bumps the manifest patch version; bump=false packages the current manifest version and leaves the manifests and forge_build_info.js untouched (version must equal it).",
           "deploy=false (default) never touches com.mojang; deploy=true replaces the dev copies and refuses an unbumped build (also with bump=false).",
           "The archive is built in a temp file, path-checked and atomically moved into dist/; superseded <project>-*.mcaddon files are removed only afterwards, and a failed run keeps the last good archive and restores the manifests.",
           "Preflight rejects a hardcoded semver literal passed to telLog/banner/announce in BP/scripts/*.js (use BUILD.version from the generated forge_build_info.js).",
           "Textures must pass the PBR/binary-alpha validation."],
          ["Nothing exported yet.", "A model changed after its visual pass.", "A fenced identifier anywhere in the pack."],
          {"project": EX, "version": "0.1.0"}),
    _tool("forge_status", "First call of a session or when a path/service problem is suspected: resolved paths, workers, RAG 2, loop flags.",
          obj({"hunt": boolean(False)}), _out({"profile": {"type": "object"}, "subnet": string(), "projects": arr(string()), "eyes_up": boolean(),
                         "rag2_up": boolean(), "models": {"type": "object"}, "recent_usage_summary": {"type": "object"},
                         "loops": arr({"type": "object"})}, ["profile", "subnet", "projects", "eyes_up", "rag2_up", "loops"]),
          ["Read-only.", "loops lists repeated rejections and repeated calls from ai_usage.jsonl."], ["Services down are reported, not raised."],
          {}),
    _tool("forge_find_pattern", "Before designing a capability: search RAG 2 for approved patterns, tool contracts, bus rules or paths.",
          obj({"query": string(200, minlen=1), "domain": enum("distilled_patterns", "mcp_tool_contracts", "telemetry_bus",
                                                               "pc_paths", "repo_catalog", default="distilled_patterns"),
               "limit": integer(1, 20, 5)}, ["query"]),
          arr(obj({"id": string(), "title": string(), "when_to_use": {"type": ["string", "null"]}, "do_not_use": {"type": ["string", "null"]},
                "payload": RAW_VALUE}, ["id", "title"]), desc="matching RAG 2 entries"),
          ["review_staging is never offered.", "distilled_patterns results are filtered to status=approved."],
          ["RAG 2 down raises; free text is matched with FTS, so use identifier words."],
          {"query": "deployable kit", "domain": "distilled_patterns", "limit": 5}),
    _tool("forge_guide", "At the start of non-trivial work (mode guide, Qwen) or after a failure/loop (audit, loop_break: DeepSeek).",
          obj({"task": string(2000, minlen=1), "repo_path": string(260, ""), "error_context": string(4000, ""),
               "model_role": string(64, "router"), "stage_lessons": boolean(False),
               "mode": enum("guide", "audit", "loop_break", "telemetry_optimize", default="guide")}, ["task"]),
          _out({"mode": string(), "loop_flags": arr({"type": "object"}), "vram_mb": {"type": "object"}}, ["mode", "loop_flags", "vram_mb"]),
          ["Read-only guidance; drafted specs are validated by code and never executed.", "Workers are stopped in finally: and VRAM is reported before/after.",
           "Local replies are constrained by the schemas/grammars GBNF for their output.",
           "audit and loop_break receive exact spatial facts and failure counts computed in Python (precomputed_spatial_facts); the model never does coordinate math.",
           "telemetry_optimize reads <project>/telemetry/frames.jsonl (written by studio_build op=collect_telemetry): code computes the statistics, DeepSeek diagnoses, Qwen drafts optimizations."],
          ["audit mode without error_context is refused.", "loop_break with no loop flag is refused.", "Draft invalid after one retry: drafted_specs.valid is false.",
           "telemetry_optimize without repo_path or collected frames is refused."],
          {"task": "build a biped goblin mob with a walk animation", "repo_path": EX, "mode": "guide"}, _vram("qwen", "deepseek")),
    _tool("studio_build", "To create, edit, audit, animate, compile or paint a rig through one of the studio ops; each op has its own contract.",
          obj({"op": enum(*[o for o in ("create_rig", "rig_from_reference", "place_motion_points", "patch_rig", "inspect_rig",
                                         "build_organic_mesh", "triangulate_rig", "relax_and_snap_rig", "audit_spatial",
                                         "slice_audit", "build_kit", "compile_animation", "anim_keyframe_track", "anim_procedural_cycle", "anim_controller_graph", "compile_geo", "compile_geo_archetype", "compile_geo_part", "paint_pbr", "compile_entity", "compile_item", "compile_block", "compile_building", "refine_detail_passes", "concept_art", "generate_concept", "analyze_concept", "extract_keypoints", "budget_lod",
                                         "collect_telemetry", "run_branch", "spawn_rules", "loot_table", "local_lighting", "particle_vfx", "sound_definitions", "donor_parity",
                                         "mesh_mirror", "mesh_extrude_taper", "mesh_bevel_chamfer", "mesh_auto_uv")]),
               "spec": {"type": "object", "description": "Op arguments; validated against that op's contract"},
               "project": PROJECT}, ["op", "spec", "project"]),
          _out({"wrote": WROTE}, ["wrote"]),
          ["Every write is fenced to the project and committed atomically with rollback.", "Raw cube lists are refused everywhere.",
           "Handlers are pure; only the commit step writes."],
          ["Unknown op or spec outside the op's schema is rejected before any handler runs.", "A failing audit or residual check writes nothing."],
          {"op": "inspect_rig", "spec": {"rig": "bob"}, "project": EX}),
]}

# ---------------------------------------------------------------- the studio ops (spec contracts)

_MATS = ("iron", "brass", "copper", "wood", "stone", "cloth", "skin", "rope", "glow")
_TEMPLATE_PARAMS = obj({"scale": num(0.1, 8, 1), "head_scale": num(0.4, 2.5, 1), "torso_scale": num(0.4, 2.5, 1),
                        "leg_scale": num(0.4, 2.5, 1), "arm_scale": num(0.4, 2.5, 1), "shoulder_scale": num(0.6, 2, 1),
                        "bulk": num(0.6, 1.8, 1), "taper_arm": num(0.4, 1, 0.75), "taper_leg": num(0.4, 1, 0.8),
                        "attachments": arr(enum("pauldrons", "spine_ridge", "chest_core", "crest", "tail", "claws", "horns"), 0, 7),
                        "asymmetric": boolean(False), "length": num(1, 512, 32),
                        "beam": num(1, 512, 12), "height": num(1, 512, 8)}, desc="Template parameters; unknown keys refused")
_KEYPOINT_VIEWS = mapping(mapping(KP3), "{view: {joint: [x, y, visibility]}} views front|side|top")
_NAME_MAP = mapping(NAME)

OPS: Dict[str, Contract] = {c.name: c for c in [
    _op("create_rig", "Start a new rig from a template (biped, quadruped, hull) or explicit parametric parts.",
        {**obj({"name": NAME, "template": enum("humanoid", "biped", "quadruped", "hull", "dragon"), "archetype": enum("dragon", "biped", "quadruped", "hull"), "scale_blocks": num(0.5, 48.0, 1.0), "params": _TEMPLATE_PARAMS,
                "parts": arr(PART, 1, 64), "overwrite": boolean(False),
                "from_keypoints": {**NAME, "description": "name of an extract_keypoints result; drives the biped proportions"},
                "from_concept": {**NAME, "description": "name of an analyze_concept result; builds the humanoid template from the concept breakdown (explicit params win)"}}, ["name"]),
         "anyOf": [{"required": ["template"]}, {"required": ["archetype"]}, {"required": ["parts"]}, {"required": ["from_keypoints"]}, {"required": ["from_concept"]}]},
        _out({"rig": string(), "file": string(), "parts": integer(1), "bounds": {"type": "array"}, "contact_ok": boolean(),
              "floating": arr(string())}, ["rig", "file", "parts", "bounds", "contact_ok", "floating"]),
        ["Part ids unique, parents valid, no cycles, at least one part.", "Raw `cubes` keys are refused.", "Writes src/rigs/<name>.rig.json only."],
        ["Neither template nor parts.", "Existing rig without overwrite=true.", "Template params outside their bounds."],
        {"name": "bob", "template": "humanoid"}, ["src/rigs/<name>.rig.json"]),
    _op("rig_from_reference", "A reference image exists and the biped proportions should follow it (head, torso, leg, arm scales).",
        {**obj({"name": NAME, "template": enum("biped", default="biped"), "views": mapping(REL_PATH, "{front: project png}"),
                "keypoints": _KEYPOINT_VIEWS, "height_px": num(4, 128, 32), "context": string(300, ""), "overwrite": boolean(False)},
               ["name"]), "anyOf": [{"required": ["views"]}, {"required": ["keypoints"]}]},
        _out({"rig": string(), "file": string(), "parts": integer(1), "params": {"type": "object"}, "source": enum("supplied", "vision"),
              "contact_ok": boolean()}, ["rig", "file", "params", "source"]),
        ["Needs head_top, chin, shoulder, hip, wrist, foot seen (v=2) in the front view, in anatomical order.",
         "Vision readings are cross-checked against the image silhouette; mismatches are refused.", "Scales clamp to 0.4..2.5."],
        ["Occluded or missing joint.", "Hallucinated keypoints that disagree with the silhouette.", "Vision worker unavailable (fails closed)."],
        {"name": "scout", "keypoints": {"front": {"head_top": [0.5, 0.05, 2], "chin": [0.5, 0.2, 2], "shoulder": [0.5, 0.25, 2],
                                                   "hip": [0.5, 0.55, 2], "wrist": [0.4, 0.55, 2], "foot": [0.5, 0.95, 2]}}},
        ["src/rigs/<name>.rig.json"], _vram("gemma")),
    _op("place_motion_points", "After the rig exists and before animating: add joints/anchors bound to bones.",
        obj({"rig": NAME, "points": arr(obj({"name": NAME, "bone": NAME, "position": VEC3, "axis": VEC3, "min_deg": num(-360, 360, -90),
                                             "max_deg": num(-360, 360, 90), "kind": enum("joint", "anchor", "seat", "grip", "attack", default="joint")},
                                            ["name", "bone", "position"]), 0, 64),
             "auto": boolean(True), "refine_radius": num(0, 64, 2)}, ["rig"]),
        _out({"rig": string(), "points": integer(0), "processed": integer(0), "refined": integer(0), "clamped": integer(0),
              "revision": integer(0)}, ["rig", "points", "revision"]),
        ["Every point is refined onto its bone box and clamped inside the rig bounds.", "Bumps the rig revision."],
        ["Unknown rig or bone.", "Duplicate point names."], {"rig": "bob"}, ["src/rigs/<name>.rig.json"]),
    _op("patch_rig", "To change an existing rig atomically (JSON patch or translate/mirror/update/add/remove/rename part).",
        obj({"rig": NAME, "ops": arr(PATCH_OP, 1, 64), "expected_revision": integer(0), "tolerance": num(0, 1, 1e-6)}, ["rig", "ops"]),
        _out({"rig": string(), "revision": integer(0), "touched": arr(string()), "residual": integer(0)}, ["rig", "revision", "touched", "residual"]),
        ["All-or-nothing: any failing op writes nothing.", "Residual invariance: nothing outside the edited parts changes.", "expected_revision rejects stale edits."],
        ["Stale revision.", "remove_part with children and no cascade.", "rename to an existing id.", "add_part with raw cubes."],
        {"rig": "bob", "ops": [{"op": "update_part", "id": "head", "set": {"inflate": 0.25}}]}, ["src/rigs/<name>.rig.json"]),
    _op("inspect_rig", "To read a compact outline of a rig before editing it (read-only).",
        obj({"rig": NAME}, ["rig"]),
        _out({"rig": string(), "revision": integer(0), "mesh_mode": string(), "bounds": {"type": "array"}, "parts": arr({"type": "object"}),
              "motion_points": arr({"type": "object"}), "animations": arr({"type": "object"})},
             ["rig", "revision", "mesh_mode", "bounds", "parts", "motion_points", "animations"]),
        ["Never writes."], ["Unknown rig."], {"rig": "bob"}, []),
    _op("build_organic_mesh", "For smooth organic shapes (creatures, rocks): a watertight surface-net mesh and merged cubes.",
        obj({"rig": NAME, "cell": num(0, 16, 0), "sigma": num(0, 16, 0), "level": num(0.05, 0.95, 0.5), "detail_level": integer(0, 3, 1)}, ["rig"]),
        _out({"rig": string(), "mesh": string(), "stats": {"type": "object"}, "params": {"type": "object"}}, ["rig", "mesh", "stats", "params"]),
        ["The mesh must be watertight (Euler checked) with positive volume.", "Sets mesh_mode=organic."], ["Non-watertight field.", "detail_level outside 0..3."],
        {"rig": "scout", "detail_level": 0}, ["src/rigs/<name>.rig.json", "src/rigs/<name>.mesh.json"]),
    _op("triangulate_rig", "To turn multi-view 2D keypoints into 3D positions (optionally stored as motion points).",
        obj({"keypoints": mapping(mapping(KP3), "{name: {front|right|top: [u, v, visibility]}}"), "rig": NAME,
             "bounds": arr(VEC3, 2, 2), "priors": mapping(VEC3), "apply": boolean(False), "bones": _NAME_MAP,
             "kinds": mapping(enum("joint", "anchor", "seat", "grip", "attack")), "refine_radius": num(0, 64, 2)}, ["keypoints"]),
        _out({"positions": {"type": "object"}, "unresolved": arr(string())}, ["positions", "unresolved"]),
        ["Visibility-weighted; unobserved axes use priors, otherwise the point is unresolved (never guessed)."],
        ["Neither bounds nor rig.", "apply=true without rig."], {"rig": "bob", "keypoints": {"tip": {"front": [0.5, 0.5, 2], "right": [0.5, 0.5, 2]}}}, []),
    _op("relax_and_snap_rig", "When parts interpenetrate, leave small gaps or float above y=0.",
        obj({"rig": NAME, "method": enum("mtv", "xpbd", default="mtv"), "clip_tol": num(0, 8, 0.05), "gap_tol": num(0, 8, 0.5),
             "ground_max": num(0, 64, 1), "iterations": integer(1, 200, 20)}, ["rig"]),
        _out({"rig": string(), "revision": integer(0), "converged": boolean(), "overlaps_before": integer(0), "overlaps_after": integer(0)},
             ["rig", "revision", "converged"]),
        ["Bounded iterations (<=200).", "Parent-child nesting is not treated as interpenetration."], ["Does not converge: reported, not hidden."],
        {"rig": "bob"}, ["src/rigs/<name>.rig.json"]),
    _op("audit_spatial", "Before compiling or after a patch: contact graph, kinematic limits and an optional residual check (read-only).",
        obj({"rig": NAME, "gap_threshold": num(0, 8, 0.01), "overlap_tolerance": num(0, 8, 0.01), "allow_overlap": arr({"type": "string", "maxLength": 80}, 0, 32),
             "roots": arr(NAME, 0, 16), "kinematic": boolean(True), "poses": mapping(VEC3, "{bone: [rx, ry, rz] degrees}"), "limits": {"type": "object"},
             "joint_tolerance": num(0, 8, 0.5), "baseline": NAME, "modified": arr({"type": "string", "maxLength": 64}, 0, 64),
             "tolerance": num(0, 1, 1e-6)}, ["rig"]),
        _out({"rig": string(), "contact": {"type": "object"}, "ok": boolean()}, ["rig", "contact", "ok"]),
        ["Never writes.", "ok is the AND of contact, kinematic and residual checks."], ["Floating parts.", "Penetration between unrelated parts.", "Baseline drift outside `modified`."],
        {"rig": "bob"}, []),
    _op("slice_audit", "Before build_kit: layer continuity and clearance envelopes of a deployable kit (read-only).",
        {**obj({"modules": arr(MODULE, 1, 64), "blocks": arr(BLOCK, 0, 256), "clearances": arr(CLEARANCE, 0, 64),
                "world_cells": arr(CELL3, 0, 4096), "rows": arr({"type": "array", "items": {}, "minItems": 4, "maxItems": 5}, 1, 4096),
                "required_prefixes": arr(string(32), 0, 8), "auto": boolean(True), "warn_split": boolean(True),
                "render_axis": enum("x", "y", "z"), "layer": integer(-512, 512, 0)}),
         "anyOf": [{"required": ["modules"]}, {"required": ["rows"]}]},
        _out({"ok": boolean(), "continuity": {"type": "object"}, "clearances": arr({"type": "object"}), "cells": integer(0), "owners": integer(0)},
             ["ok", "continuity", "clearances"]),
        ["Never writes.", "Required-prefix modules (engine_core, deck) must have contiguous layers on every axis."],
        ["Duplicate module ids.", "A cell overwritten by a later module.", "World-refused cells.", "Blocked headroom / propeller envelope."],
        {"modules": [{"id": "engine_core", "rel": [0, 0, 0], "size": [2, 2, 2]}, {"id": "deck", "rel": [2, 0, 0], "size": [2, 2, 2]}]}, []),
    _op("build_kit", "To turn an audited module layout into a rig (flush modules, contact graph, residual-checked).",
        obj({"name": NAME, "modules": arr(MODULE, 1, 64), "blocks": arr(BLOCK, 0, 256), "clearances": arr(CLEARANCE, 0, 64),
             "allow_overlap": arr({"type": "string", "maxLength": 80}, 0, 32), "baseline": NAME, "modified": arr(NAME, 0, 64),
             "required_prefixes": arr(string(32), 0, 8), "scale": num(0.1, 64, 16), "world_cells": arr(CELL3, 0, 4096), "overwrite": boolean(False)},
            ["name", "modules"]),
        _out({"rig": string(), "file": string(), "modules": integer(1), "cells": integer(0), "clearances": integer(0), "warnings": arr(string())},
             ["rig", "file", "modules"]),
        ["Fails closed unless the slice audit passes, modules are flush (0 px gap), none overlap and all connect to the engine core/helm.",
         "With a baseline, nothing outside `modified` changes."], ["Gap or overlap between modules.", "Disconnected module.", "Existing rig without overwrite or baseline."],
        {"name": "ship", "modules": [{"id": "engine_core", "rel": [0, 0, 0], "size": [2, 2, 2]}, {"id": "deck", "rel": [2, 0, 0], "size": [2, 2, 2]}]},
        ["src/rigs/<name>.rig.json"]),
    _op("compile_animation", "After place_motion_points: default walk/idle (or swing) or explicit keyframes into a Bedrock .animation.json.",
        obj({"rig": NAME, "animations": arr(obj({"name": NAME, "loop": boolean(True), "length": num(0.01, 60, 1),
                                                  "tracks": arr(obj({"point": NAME, "keys": arr(obj({"t": num(0, 60), "deg": num(-360, 360)}, ["t", "deg"]), 1, 256)},
                                                                    ["point", "keys"]), 1, 64)}, ["name", "tracks"]), 1, 16),
             "identifier": NAME, "only": NAME, "eased": boolean(False),
             "personality": enum("apex_predator", "blind_hunter", "sentinel", "neutral", default="neutral")}, ["rig"]),
        _out({"rig": string(), "file": string(), "animations": arr(string()), "warnings": arr(string()), "revision": integer(0)},
             ["rig", "file", "animations", "revision"]),
        ["Keys are clamped to each motion point's min/max degrees.", "No motion points: refused.", "Keys cannot exceed the animation length."],
        ["Rig without motion points.", "`only` naming a missing animation.", "Tilted axes produce warnings."], {"rig": "bob"},
        ["src/rigs/<name>.rig.json", "RP/animations/<name>.animation.json"]),
    _op("compile_geo", "When the rig is final: deterministic .geo.json with packed box-UVs; refuses invalid geometry.",
        obj({"rig": NAME, "out": NAME, "kind": enum("entity", "block", default="entity"), "identifier": {"type": "string", "pattern": "^geometry[.][a-z0-9_.]{1,64}$"},
             "max_cubes": integer(1, 2000, 400), "joint_tolerance": num(0, 8, 0.5)}, ["rig"]),
        _out({"rig": string(), "file": string(), "cubes": integer(1), "bounds": {"type": "object"}, "warnings": arr(string()),
              "texture": arr(integer(1), 2, 2), "fingerprint": string()}, ["rig", "file", "cubes", "fingerprint"]),
        ["Fails if geometry.validate or the kinematic audit fails.", "UVs never overlap; texture is a power of two <= 512."],
        ["Block kind over 30 px.", "UV boxes that do not fit 512x512.", "Bad identifier."], {"rig": "bob", "kind": "entity"}, ["src/models/<name>.geo.json"]),
    _op("anim_keyframe_track", "Compile explicit bone keyframe tracks (rotation, position, scale) into 1.10.0 .animation.json after validating bones against .geo.json.",
        obj({"entity": NAME, "animation": string(128, minlen=1), "tracks": {"type": ["object", "array"]},
             "geo_path": REL_PATH, "rp_dir": enum("RP", "pack_RP", default="RP"),
             "loop": boolean(True), "duration": num(0.01, 10000, 1.0), "animation_length": num(0.01, 10000, 1.0),
             "interpolation": enum("linear", "catmullrom", default="linear"),
             "override_previous_animation": boolean(True)}, ["entity", "animation", "tracks"]),
        _out({"entity": string(), "animation": string(), "format_version": string(), "file": string()},
             ["entity", "animation", "format_version", "file"]),
        ["Validates all bone names against the target .geo.json skeleton.", "Clamps durations to [0.05, 60.0]."],
        ["Unknown bone name in tracks."],
        {"entity": "bob", "animation": "turn", "tracks": {"pelvis": {"rotation": {"0.0": [0, 0, 0]}}}},
        ["RP/animations/<entity>.animation.json"]),
    _op("anim_procedural_cycle", "Deterministically generate cyclical keyframe math (continuous_spin, hover_bob, oscillate, drag_lag, overshoot_envelope) into 1.10.0 .animation.json.",
        obj({"entity": NAME, "intent": enum("continuous_spin", "hover_bob", "oscillate", "drag_lag", "overshoot_envelope"),
             "animation": string(128, minlen=1), "bone": string(64, minlen=1), "bones": arr(string(64, minlen=1), 1, 64),
             "geo_path": REL_PATH, "rp_dir": enum("RP", "pack_RP", default="RP"),
             "axis": enum("x", "y", "z", default="y"), "direction": num(-10, 10, 1.0),
             "duration": num(0.01, 10000, 1.0), "animation_length": num(0.01, 10000, 1.0),
             "rotations": num(-100, 100, 1.0), "amplitude": num(-100, 100, 1.5), "amplitude_deg": num(-360, 360, 15.0),
             "sway_deg": num(-90, 90, 0.0), "ground_safe": boolean(True), "phase_offset": num(-1, 1, 0.0),
             "phase_lag": num(-1, 1, 0.15), "lag_sec": num(0.01, 2.0, 0.1),
             "anticipation_ratio": num(0.0, 0.5, 0.15), "overshoot_ratio": num(1.0, 1.5, 1.15),
             "return_to_rest": boolean(True), "channel": enum("rotation", "position", "scale", default="rotation"),
             "loop": boolean(True), "override_previous_animation": boolean(True)}, ["entity", "intent"]),
        _out({"entity": string(), "animation": string(), "intent": string(), "format_version": string(), "file": string()},
             ["entity", "animation", "intent", "format_version", "file"]),
        ["Validates all bone names against the target .geo.json skeleton.", "Emits format_version 1.10.0."],
        ["Unknown bone name."],
        {"entity": "bob", "intent": "continuous_spin", "bone": "pelvis"},
        ["RP/animations/<entity>.animation.json"]),
    _op("anim_controller_graph", "Compile 1.10.0 animation controller state machine and wire animations + scripts.animate into client entity JSON.",
        obj({"entity": NAME, "states": {"type": "object"}, "initial_state": string(64, "idle"),
             "rp_dir": enum("RP", "pack_RP", default="RP"), "controller_name": string(128, minlen=1),
             "controller_short": string(64, "main"), "entity_file": REL_PATH, "animation_file": REL_PATH,
             "animations_map": {"type": "object"}, "wire_entity": boolean(True),
             "pre_animation_smooth": arr({"type": "object"}, 0, 16)}, ["entity", "states"]),
        _out({"entity": string(), "controller_id": string(), "format_version": string(), "file": string()},
             ["entity", "controller_id", "format_version", "file"]),
        ["Enforces blend_via_shortest_path: true on transitions with rotation delta > 90 deg.", "Validates Molang syntax."],
        ["Invalid Molang expression or missing transition target state."],
        {"entity": "bob", "wire_entity": False, "states": {"idle": {"animations": ["idle"], "transitions": []}}},
        ["RP/animation_controllers/<entity>.animation_controllers.json"]),
    _op("mesh_bevel_chamfer", "Generate a stepped / chamfered hull or armour plate from width, height, depth and chamfer_size (no hand-computed cube offsets).",
        obj({"model": NAME, "bone": BONE, "width": num(0.01, 512), "height": num(0.01, 512), "depth": num(0.01, 512),
             "parent": BONE, "origin": VEC3, "chamfer_size": num(0, 256, 0.0), "chamfer_steps": integer(1, 4, 1), "edges": enum("vertical", "all", default="vertical"),
             "pivot": VEC3, "rotation": VEC3, "joint_limits": JOINT_LIMITS, "joint_tolerance": num(0, 8, 0.5)},
            ["model", "bone", "width", "height", "depth"]),
        _out({"model": string(), "bones_added": arr(string(), 1, 1), "cubes_added": integer(1), "cubes": integer(1), "chamfer_size": num(), "chamfer_steps": integer(1),
              "edges": string(), "texture": arr(integer(1), 2, 2), "file": string(), "fingerprint": string()},
             ["model", "bones_added", "cubes_added", "cubes", "texture", "file"]),
        ["Cubes of one bone never overlap (staircase strips, and stepped caps for edges='all').", "chamfer_size < half of width/depth (and of height for 'all'); each step >= 0.25 px.",
         "origin defaults to a footprint centred on x/z with the base on y = 0; pivot defaults to the bounds centre."],
        ["chamfer_size too large.", "Missing parent in a non-empty model.", "New plate floating free of the body (model_validate floating parts)."],
        {"model": "wyvern", "bone": "body", "width": 12, "height": 8, "depth": 20, "chamfer_size": 2, "chamfer_steps": 2},
        ["src/models/<model>.geo.json"]),
    _op("mesh_extrude_taper", "Generate a multi-segment tapered / bent bone chain (tail, horn, limb, wing finger) along one axis; every segment overlaps its parent.",
        obj({"model": NAME, "bone": BONE, "length": num(0.01, 512), "start_size": SECTION,
             "parent": BONE, "start": VEC3, "axis": enum("+x", "-x", "+y", "-y", "+z", "-z", default="+y"),
             "segments": integer(1, 16, 4), "end_size": SECTION,
             "taper_curve": {"oneOf": [enum("linear", "ease_in", "ease_out", "smooth"), num(0.01, 16)]}, "bend_deg": num(-720, 720, 0.0),
             "bend_axis": enum("x", "y", "z"), "overlap": num(0, 64, 0.5), "joint_limits": JOINT_LIMITS, "joint_tolerance": num(0, 8, 0.5)},
            ["model", "bone", "length", "start_size"]),
        _out({"model": string(), "bones_added": arr(string(), 1, 16), "cubes_added": integer(1), "cubes": integer(1), "axis": string(), "texture": arr(integer(1), 2, 2),
              "file": string(), "fingerprint": string()}, ["model", "bones_added", "cubes_added", "cubes", "axis", "texture", "file"]),
        ["Bones are <bone>_1..<bone>_n, each parented to the previous; the first to spec.parent.", "Child pivot sits inside the parent cube (kinematic audit, 0.5 px).",
         "Consecutive cross-sections differ by >= 0.004 px so side planes never coincide.", "Segments default to joint_limits role 'limb' (see joint_limits.py)."],
        ["Chain axis equal to bend_axis.", "Missing parent in a non-empty model (DETACHED_HIERARCHY).", "Bounds beyond 768 px."],
        {"model": "wyvern", "bone": "wing_left", "parent": "body", "start": [6, 4, 0], "axis": "+x", "length": 12, "segments": 4, "start_size": 3, "end_size": 1, "bend_deg": 30},
        ["src/models/<model>.geo.json"]),
    _op("spawn_rules", "Emit BP/spawn_rules/<name>.json (1.8.0 or 1.17.0) with population_control, brightness/difficulty filters, weight, and optional underground flag.",
        obj({"entity": NAME, "name": NAME, "namespace": NAME,
             "identifier": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}:[a-z][a-z0-9_]{0,31}$"},
             "format_version": enum("1.8.0", "1.17.0", default="1.8.0"),
             "population_control": enum("animal", "monster", "water_animal", "ambient", "pillager", "cat", default="monster"),
             "min_brightness": integer(0, 15, 0), "max_brightness": integer(0, 15, 7),
             "min_difficulty": enum("peaceful", "easy", "normal", "hard", default="easy"),
             "max_difficulty": enum("peaceful", "easy", "normal", "hard", default="hard"),
             "weight": integer(1, 1000, 40), "spawns_underground": boolean(False),
             "bp_dir": enum("BP", "pack_BP", default="BP")}),
        _out({"file": string(), "identifier": string(), "format_version": string()}, ["file", "identifier", "format_version"]),
        ["Opt-in deterministic spawn rules generator using verified Bedrock 1.8.0/1.17.0 schema."],
        ["min_brightness > max_brightness.", "Missing entity/name/identifier."],
        {"entity": "scout", "population_control": "monster", "weight": 40}, ["BP/spawn_rules/<name>.json"]),
    _op("loot_table", "Emit BP/loot_tables/<path>.json with pools, rolls, weighted entries, and optional random_chance_with_looting.",
        obj({"path": REL_PATH,
             "entries": arr(obj({"name": string(64),
                                 "type": enum("item", "loot_table", default="item"),
                                 "weight": integer(1, 1000, 1),
                                 "count": {"oneOf": [integer(1, 64), obj({"min": integer(1, 64), "max": integer(1, 64)}, ["min", "max"])]}},
                                ["name"]), 1, 32),
             "rolls": {"oneOf": [integer(1, 64), obj({"min": integer(1, 64), "max": integer(1, 64)}, ["min", "max"])]},
             "random_chance_with_looting": obj({"chance": num(0.0, 1.0, 0.25), "looting_multiplier": num(0.0, 1.0, 0.05)}),
             "bp_dir": enum("BP", "pack_BP", default="BP")}, ["path", "entries"]),
        _out({"file": string(), "pools": integer(1), "entries": integer(1)}, ["file", "pools", "entries"]),
        ["Deterministic loot table generator with weighted entries and optional looting condition."],
        ["Empty entries list.", "Path traversal outside BP/loot_tables/."],
        {"path": "entities/scout.json", "entries": [{"name": "minecraft:iron_ingot", "weight": 10}], "rolls": 1},
        ["BP/loot_tables/<path>.json"]),
    _op("local_lighting", "Emit RP/local_lighting/local_lighting.json (1.21.120) with point_light/static_light entries; rejects legacy point_lights/global.json.",
        obj({"lights": {**mapping(obj({"light_color": {"oneOf": [{"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"}, VEC3]},
                                    "light_type": enum("point_light", "static_light")},
                                   ["light_color", "light_type"])), "minProperties": 1, "maxProperties": 32},
             "format_version": enum("1.21.120", default="1.21.120"),
             "rp_dir": enum("RP", "pack_RP", default="RP")}, ["lights"]),
        _out({"file": string(), "format_version": string(), "lights": integer(1, 32)}, ["file", "format_version", "lights"]),
        ["Enforces opt-in min_engine_version >= [1, 21, 120] on RP/manifest.json and 32-entry point_light budget."],
        ["Legacy RP/point_lights/global.json present.", "RP/manifest.json min_engine_version < [1, 21, 120]."],
        {"lights": {"forge:brazier": {"light_color": "#ff9e44", "light_type": "point_light"}}},
        ["RP/local_lighting/local_lighting.json"]),
    _op("particle_vfx", "Emit RP/particles/<name>.json (1.10.0) + emissive *_mers particle texture_set.json (1.21.30); optional RP/pbr/global.json (1.21.40).",
        obj({"name": NAME,
             "identifier": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}:[a-z][a-z0-9_]{0,31}$"},
             "color": arr(integer(0, 255), 3, 3),
             "emissive": num(0.0, 1.0, 0.9),
             "max_particles": integer(1, 500, 40),
             "lifetime": num(0.05, 10.0, 0.6),
             "pbr_global": boolean(False),
             "rp_dir": enum("RP", "pack_RP", default="RP")}, ["name"]),
        _out({"file": string(), "texture_set": string(), "identifier": string(), "pbr_ready": boolean()}, ["file", "texture_set", "identifier", "pbr_ready"]),
        ["Initializes custom v.* Molang vars with ?? 0.0 and emits image-based *_mers particle texture sets."],
        ["Uniform MERS array.", "Combining metalness_emissive_roughness_subsurface with metalness_emissive_roughness."],
        {"name": "ember_spark", "emissive": 0.9, "max_particles": 32},
        ["RP/particles/<name>.json", "RP/textures/particle/<name>.texture_set.json"]),
    _op("sound_definitions", "Emit/merge RP/sounds/sound_definitions.json (1.20.20) with string __use_legacy_max_distance='true'; never emits BP server_sound_definitions.",
        obj({"sounds": {**mapping(obj({"files": arr(string(128), 1, 16),
                                       "category": enum("ambient", "block", "bottle", "bucket", "hostile", "music", "neutral", "player", "record", "ui", "weather", default="hostile"),
                                       "min_distance": num(0.0, 256.0, 4.0),
                                       "max_distance": num(1.0, 512.0, 32.0)},
                                      ["files"])), "minProperties": 1, "maxProperties": 64},
             "rp_dir": enum("RP", "pack_RP", default="RP")}, ["sounds"]),
        _out({"file": string(), "format_version": string(), "sounds": integer(1)}, ["file", "format_version", "sounds"]),
        ["Stable RP-only audio definitions (format_version 1.20.20, string __use_legacy_max_distance)."],
        ["Empty files list.", "min_distance > max_distance."],
        {"sounds": {"forge.sentinel.cleave": {"files": ["sounds/mob/sentinel_cleave"], "category": "hostile"}}},
        ["RP/sounds/sound_definitions.json"]),
    _op("donor_parity", "Before packaging a port from a working donor project: audit <project>/parity.json so no donor feature is silently dropped or left as stub geometry (read-only).",
        obj({"mode": enum("status", "audit", default="status")}),
        _out({"ok": boolean(True), "problems": arr(string()), "counts": mapping(integer(0)), "features": arr(obj({"id": string(), "status": string(), "donor": string()}, extra=True))}, ["ok", "problems", "counts", "features"]),
        ["Every ledger feature is PORTED (target file + symbol exist and a proof is named), OMITTED_WITH_REASON or DEFERRED (reason required).",
         "shapes: a geometry file must hold at least the donor's geometry and cube counts; <= 6 cubes per geometry where more shapes are expected is a stub.",
         "kits: a kit plan must place at least the donor's block count.",
         "rig_entities: no template movement / navigation.walk / can_climb / jump.static, not pushable, no has_collision, a damage_sensor present.",
         "package_pack runs the same audit inside preflight and refuses on any problem."],
        ["No parity.json in the project.", "A PORTED feature whose target symbol is gone.", "Placeholder box geometry standing in for the donor's shapes."],
        {"mode": "status"}, []),
    _op("mesh_mirror", "Mirror *_left <-> *_right bones across the X axis (origins, pivots, rotations, joint_limits, fresh box UV) with plane separation kept.",
        {**obj({"model": NAME,
                "bones": arr(BONE, 1, 64, desc="List of *_left or *_right bone names to mirror (mutually exclusive with spec.side)."),
                "side": {**enum("left", "right"), "description": "Which side to mirror across X=about ('left' mirrors *_left -> *_right; 'right' mirrors *_right -> *_left; mutually exclusive with spec.bones)."},
                "about": num(-512, 512, 0.0, desc="X-axis mirror plane coordinate (default 0.0; mirrors across X only)."),
                "overwrite": boolean(False), "uv_flip": boolean(False)}, ["model"]),
         "oneOf": [{"required": ["bones"]}, {"required": ["side"]}]},
        _out({"model": string(), "bones_added": arr(string(), 1, 64), "cubes_added": integer(1), "cubes": integer(1), "texture": arr(integer(1), 2, 2),
              "file": string(), "fingerprint": string()}, ["model", "bones_added", "cubes_added", "cubes", "texture", "file"]),
        ["Negates X origin / pivot (about spec.about), flips rotation y and z, allocates a fresh non-overlapping box UV per mirrored cube.",
         "Pass side='left' (or 'right') or bones=['..._left']; there are no axis/source_bone/target_bone keys (mirrors across X only).",
         "uv_flip=true also sets cube mirror=true (texture-shared mirror); Battery D flags that on left/right bones (MIRROR_INFLATE_TRAP), so it is off by default.",
         "New cubes end >= 0.005 px from every other cube's face planes (COPLANAR_Z_FIGHT).", "Mirrored parent is re-pointed; a missing counterpart is a DETACHED_HIERARCHY refusal."],
        ["Bone without a _left / _right token.", "Target bone already exists (MIRROR_TARGET_EXISTS) unless overwrite=true.", "Parent has no mirrored counterpart."],
        {"model": "wyvern", "side": "left"}, ["src/models/<model>.geo.json"]),
    _op("mesh_auto_uv", "Deterministic shelf-packed box-UV atlas for every cube of a .geo.json: zero UV_OUT_OF_BOUNDS and zero UV_OVERLAP.",
        obj({"model": NAME, "texture_width": integer(16, 2048), "texture_height": integer(16, 2048), "mode": enum("repack", "fill", default="repack")}, ["model"]),
        _out({"model": string(), "mode": string(), "cubes_placed": integer(0), "cubes": integer(1), "texture": arr(integer(1), 2, 2), "uv_out_of_bounds": integer(0),
              "uv_overlap": integer(0), "file": string(), "fingerprint": string()}, ["model", "mode", "cubes_placed", "texture", "uv_out_of_bounds", "uv_overlap", "file"]),
        ["Both texture_width and texture_height = fixed atlas (UV_OUT_OF_BOUNDS refusal when it cannot hold the cubes); none = smallest power of two <= 2048.",
         "'repack' re-allocates every cube (repaint afterwards); 'fill' only places cubes without a UV and keeps painted ones.", "Output is audited with the same rectangles geometry.validate uses."],
        ["Fixed atlas too small.", "Cube with per-face UV (only box UV is managed).", "Model not found."],
        {"model": "wyvern", "texture_width": 128, "texture_height": 128}, ["src/models/<model>.geo.json"]),
    _op("compile_geo_archetype", "Assemble a verified parametric rig and compiled .geo.json from a template archetype (biped, quadruped, hull).",
        obj({"name": {**NAME, "description": "Required snake_case rig and model name (writes src/rigs/<name>.rig.json and src/models/<name>.geo.json)."},
             "rig": {**NAME, "description": "Optional alias for name."},
             "archetype": enum("biped", "quadruped", "hull", default="biped", desc="Parametric skeleton archetype template."),
             "template": enum("biped", "quadruped", "hull", default="biped", desc="Optional alias for archetype."),
             "scale": num(0.25, 4.0, 1.0, desc="Uniform rig scale multiplier (0.25..4.0)."),
             "kind": enum("block", "entity", default="entity", desc="Target validation kind: 'entity' (512 px) or 'block' (30 px)."),
             "identifier": {"type": "string", "pattern": "^geometry\\.[a-z0-9_.]{1,64}$"},
             "overwrite": boolean(True), "joint_tolerance": num(0, 8, 0.5)}, ["name"]),
        _out({"rig": string(), "archetype": string(), "file": string(), "rig_file": string(), "cubes": integer(1), "fingerprint": string()},
             ["rig", "archetype", "file", "rig_file", "cubes", "fingerprint"]),
        ["Deterministic single-step archetype rig + .geo.json compilation with skeleton normalization, COPLANAR_EPSILON settle, and render-box clamp."],
        ["Unknown archetype template.", "Block bounds > 30 px when kind=block."],
        {"name": "scout", "archetype": "biped", "kind": "entity"},
        ["src/rigs/<name>.rig.json", "src/models/<name>.geo.json"]),
    _op("compile_geo_part", "Add or update a structured parametric bone/part in src/models/<model>.geo.json with parent-pivot and joint_limits normalization.",
        obj({"bone": BONE, "model": NAME, "rig": NAME, "parent": BONE, "origin": VEC3, "size": VEC3,
             "pivot": VEC3, "rotation": VEC3, "inflate": num(-8, 8, 0.0), "joint_limits": JOINT_LIMITS,
             "kind": enum("block", "entity", default="entity"), "joint_tolerance": num(0, 8, 0.5)}, ["bone"]),
        _out({"model": string(), "file": string(), "bone": string(), "cubes": integer(1), "fingerprint": string()},
             ["model", "file", "bone", "cubes", "fingerprint"]),
        ["Normalizes pivot, enforces non-zero cube size (>= 0.005), allocates UV with 1 px margin, and audits hierarchy."],
        ["Missing parent bone (DETACHED_HIERARCHY)."],
        {"bone": "crest", "model": "bob", "origin": [-1.0, 16.0, -2.0], "size": [2.0, 2.0, 4.0]},
        ["src/models/<model>.geo.json"]),
    _op("paint_pbr", "After compile_geo and BEFORE render_rig_views: shaded albedo, *_mers.png and texture_set per cube face.",
        obj({"rig": NAME, "model": NAME, "name": NAME, "seed": integer(0, 2 ** 31 - 1, 1), "materials": mapping(enum(*_MATS)),
             "colors": mapping({"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 255}, "minItems": 3, "maxItems": 3}),
             "details": boolean(True), "backend": enum("procedural", "hf_image", "pbr_compiler", default="procedural"),
             "prompt": string(300, ""), "image_backend": enum("sdxl", "sd15", "flux", default="sdxl"),
             "detail_weight": num(0, 1, 0.5),
             "from_concept": {**NAME, "description": "name of an analyze_concept result: its material zones and palette paint the bones (explicit materials/colors win)"}}, ["rig"]),
        _out({"rig": string(), "model": string(), "textures": arr(string(), 3, 3), "distinct_colors": integer(0), "materials": {"type": "object"},
              "faces": integer(0)}, ["rig", "model", "textures", "distinct_colors", "faces"]),
        ["Binary alpha; transparent pixels carry zero RGB and zero MERS.", "Deterministic for a given seed.", "Flat solid fills fail closed.",
         "backend=hf_image blends a diffusers image (HFImageEngine, serialised, opt-in) into the albedo only where opaque; it needs a prompt, never falls back silently."],
        ["Model not compiled yet.", "Unknown material.", "Face rect outside the texture.", "hf_image without the diffusers package or models folder: EngineError, nothing written."], {"rig": "bob", "seed": 7, "materials": {"arm_*": "skin"}},
        ["RP/textures/entity/<name>.png", "RP/textures/entity/<name>_mers.png", "RP/textures/entity/<name>.texture_set.json"]),
    _op("compile_entity", "After compile_geo and paint_pbr: generate the BP entity, RP client entity and en_US.lang entries deterministically (never hand-write entity JSON).",
        obj({"rig": NAME, "name": NAME, "model": NAME, "identifier": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,15}:[a-z][a-z0-9_]{0,31}$"},
             "display_name": string(64), "health": integer(1, 10000, 20), "movement": num(0.01, 2, 0.2),
             "material": enum(*sorted(_KNOWN_MATERIALS), default="entity_alphatest"),
             "egg_base": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"}, "egg_overlay": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
             "manual": boolean(True, "also generate/refresh the Forge Test Manual item, forge_manual.js and test_manifest.js"),
             "test_summary": string(300), "test_checklist": arr(string(200, minlen=1), 1, 8)}, ["rig"]),
        _out({"rig": string(), "identifier": string(), "geometry": string(), "material": string(), "animations": arr(string()),
              "collision_box": {"type": "object"}, "spawn_egg": {"type": "object"}, "test_manual": string(),
              "controller": {"type": ["string", "null"]}, "state_property": {"type": ["string", "null"]}}, ["rig", "identifier", "geometry", "material", "spawn_egg"]),
        ["Client entity always has materials.default (default entity_alphatest), geometry.default from the compiled model, textures.default from paint_pbr and render_controllers [controller.render.default].",
         "Animations are read from RP/animations/<rig>.animation.json; idle and walk are wired into scripts.animate.",
         "When idle plus any of alert / attack / hurt exist, an animation controller is generated at RP/animation_controllers/<name>.animation_controllers.json (idle, walk, alert, attack, hurt states; transitions on q.modified_move_speed and q.property('<ns>:state')), wired as animations.main + scripts.animate [\"main\"], and the BP entity declares the client-synced enum property <ns>:state (patrol, alert, attack, damaged).",
         "Lang entries entity.<id>.name and item.spawn_egg.entity.<id>.name are merged into RP/texts/en_US.lang; other lines are kept.",
         "Every entity is is_spawnable true with visible spawn_egg colors and item.spawn_egg.entity.<id>.name in en_US.lang (there is no opt-out).",
         "manual=true (default) also writes the Forge Test Manual: BP/items/forge_test_manual.json, its icon and lang, BP/scripts/forge_manual.js, a regenerated BP/scripts/test_manifest.js (every entity/item/block with its checklist, kept in src/test_plan.json) and the script module + server-ui dependency in BP/manifest.json.",
         "Deterministic; the minecraft: namespace is refused."],
        ["compile_geo not run (model missing).", "paint_pbr not run (texture missing).", "Identifier without a namespace or in the minecraft: namespace.", "Unknown material name.", "Spawn egg colors not #rrggbb."],
        {"rig": "bob", "identifier": "forge:bob", "health": 20},
        ["BP/entities/<name>.json", "RP/entity/<name>.entity.json", "RP/texts/en_US.lang", "RP/animation_controllers/<name>.animation_controllers.json (when state animations exist)", "RP/texts/languages.json (only when missing)"]),
    _op("compile_item", "Compile a custom Bedrock item: 32x32 binary-alpha PNG, item_texture.json, BP/items/<id>.json, en_US.lang, and Forge Test Manual button.",
        obj({"id": NAME, "name": string(64), "subject": string(300), "source": string(200),
             "category": enum("equipment", "items", "nature", "construction", default="equipment"),
             "overwrite": boolean(False)}, ["id"]),
        _out({"id": string(), "identifier": string(), "texture": string(), "wrote": WROTE}, ["id", "identifier", "texture"]),
        ["Exports 32x32 binary-alpha PNG to RP/textures/items/<id>.png.", "Registers RP/textures/item_texture.json, BP/items/<id>.json, and RP/texts/en_US.lang."],
        ["Invalid id or missing source."], {"id": "forge_relic_blade", "name": "Forge Relic Blade"},
        ["BP/items/<id>.json", "RP/textures/items/<id>.png", "RP/textures/item_texture.json", "RP/texts/en_US.lang"]),
    _op("compile_block", "Compile a custom Bedrock block: BP/blocks/<id>.json with an explicit minecraft:display_name, the tile.<ns>:<id>.name lang line, a terrain_texture.json entry and a 16x16 texture (optional PBR MERS set).",
        obj({"id": NAME, "name": string(64), "namespace": string(32, "forge"), "category": enum("construction", "nature", "equipment", "items", default="construction"),
             "group": string(64), "geometry": string(80, "minecraft:geometry.full_block"), "texture": string(64),
             "render_method": enum("opaque", "alpha_test", "blend", "double_sided", default="opaque"), "format_version": string(12, "1.26.50"),
             "source": string(200), "color": arr(integer(0, 255), 3, 3), "pbr": boolean(False), "metalness": integer(0, 255), "roughness": integer(0, 255),
             "emissive": integer(0, 160), "light_emission": integer(0, 15), "destroy_seconds": {"type": "number", "minimum": 0, "maximum": 600},
             "explosion_resistance": {"type": "number", "minimum": 0, "maximum": 3600000},
             "traits": obj({"minecraft:placement_direction": obj({"enabled_states": arr(enum("minecraft:cardinal_direction", "minecraft:facing_direction"), 1, 2),
                                                                  "y_rotation_offset": {"type": "integer", "enum": [0, 90, 180, 270]}}, ["enabled_states"])}),
             "overwrite": boolean(False)}, ["id"]),
        _out({"id": string(), "identifier": string(), "texture": string(), "format_version": string(), "pbr": boolean(False), "wrote": WROTE}, ["id", "identifier", "texture"]),
        ["Writes BP/blocks/<id>.json with minecraft:display_name = tile.<ns>:<id>.name and the matching RP/texts/en_US.lang line (MCPE-236819 hygiene).",
         "Default format_version 1.26.50, menu_category construction, geometry minecraft:geometry.full_block.",
         "Texture: spec.source png (resized 16x16), else an existing RP/textures/blocks/<texture>.png is kept, else a deterministic non-flat placeholder.",
         "pbr=true writes <texture>_mers.png (emissive on a 4x4 core only, capped at 160 / 255 for Xero Light) and <texture>.texture_set.json; no pbr/global.json, lighting, fog or sky file is ever written.",
         "traits: minecraft:placement_direction {enabled_states, y_rotation_offset?} is written into description.traits (format_version 1.21.40+), so orientation-aware blocks such as a helm never need hand-editing after generation.",
         "The minecraft: namespace is refused; an existing block needs overwrite=true."],
        ["Invalid id, namespace, texture or geometry name.", "Unknown trait, unknown enabled state or format_version below 1.21.40 with traits.", "emissive above 160.", "Block already exists without overwrite=true.", "Missing source png."],
        {"id": "cora_nav_pad", "name": "Cora Nav-Pad", "namespace": "airship2", "pbr": True, "emissive": 130, "metalness": 170, "roughness": 120},
        ["BP/blocks/<id>.json", "RP/textures/blocks/<texture>.png", "RP/textures/terrain_texture.json", "RP/texts/en_US.lang", "RP/textures/blocks/<texture>_mers.png (pbr)", "RP/textures/blocks/<texture>.texture_set.json (pbr)"]),
    _op("compile_building", "Compile a deterministic Bedrock building structure script, layout JSON, and Spawn Test Building button in Forge Test Manual.",
        obj({"id": NAME, "name": string(64), "subject": string(300),
             "width": integer(3, 32, 7), "height": integer(3, 32, 10), "depth": integer(3, 32, 7),
             "roof_style": enum("crenellated", "gable", "flat", default="crenellated"),
             "wall_block": string(64, default="minecraft:stone_bricks"),
             "overwrite": boolean(False)}, ["id"]),
        _out({"id": string(), "structure": string(), "script": string(), "wrote": WROTE}, ["id", "structure", "script"]),
        ["Writes deterministic structure layout JSON and Bedrock Script API placement helper.", "Adds Spawn Test Building button in Forge Test Manual."],
        ["Invalid id or dimensions."], {"id": "forge_watchtower", "name": "Forge Watchtower"},
        ["src/structures/<id>.structure.json", "BP/scripts/structures/<id>.js"]),
    _op("refine_detail_passes", "Run up to 8 progressive detail passes (structure, high-contrast PBR, hierarchical wave animations, and controller audit).",
        obj({"rig": NAME, "passes": integer(1, 16, 8), "kind": enum("entity", "block", default="entity"),
             "look": enum("dragon", "warden", "auto", default="auto"),
             "personality": enum("apex_predator", "blind_hunter", "sentinel", "neutral", default="neutral")}, ["rig"]),
        _out({"rig": string(), "passes_completed": integer(1), "cubes": integer(0), "animations": arr(string()), "wrote": WROTE},
             ["rig", "passes_completed", "cubes", "animations"]),
        ["Runs cumulative structural, PBR, animation, and controller audit passes."],
        ["Missing rig."], {"rig": "bob", "passes": 8},
        ["src/models/<rig>.geo.json", "RP/textures/entity/<rig>.png", "RP/animations/<rig>.animation.json"]),
    _op("concept_art", "Generate or import a multi-view concept reference PNG into src/concepts/<name>/turnaround.png.",
        {**obj({"name": NAME, "subject": string(200, ""), "source": REL_PATH, "backend": enum("sdxl", "sd15", "flux", default="sdxl"),
                "seed": integer(0, 2 ** 31 - 1, 1), "width": integer(256, 2048, 1024), "height": integer(256, 2048, 512), "overwrite": boolean(False)}, ["name"]),
         "anyOf": [{"required": ["subject"]}, {"required": ["source"]}]},
        _out({"name": string(), "file": string(), "meta": string(), "origin": enum("imported", "hf_image"),
              "backend": string(), "wrote": WROTE}, ["name", "file", "origin"]),
        ["Writes only under src/concepts/<name>/ via PathGuard + bus commit/rollback.", "Fails closed when offline without a source PNG."],
        ["Missing both subject and source.", "Path traversal in source."], {"name": "warden_art", "subject": "armoured stone warden with a glowing chest core"},
        ["src/concepts/<name>/turnaround.png", "src/concepts/<name>/meta.json"], _vram("sdxl")),
    _op("generate_concept", "Before designing a mob with no user reference: a front / side / three-quarter turnaround on a neutral background (HFImageEngine), or import a project PNG as the concept.",
        {**obj({"name": NAME, "subject": string(200, ""), "source": REL_PATH, "backend": enum("sdxl", "sd15", "flux", default="sdxl"),
                "seed": integer(0, 2 ** 31 - 1, 1), "width": integer(256, 2048, 1024), "height": integer(256, 2048, 512), "overwrite": boolean(False)}, ["name"]),
         "anyOf": [{"required": ["subject"]}, {"required": ["source"]}]},
        _out({"name": string(), "file": string(), "origin": enum("hf_image", "imported"), "bytes": integer(1)}, ["name", "file", "origin", "bytes"]),
        ["Writes src/concepts/<name>/turnaround.png and meta.json only.", "Generation releases the GPU afterwards (VRAM delta 0).", "An imported source replaces generation."],
        ["Neither subject nor source.", "Concept exists without overwrite=true.", "Image backend not installed: refused, nothing written (import a PNG instead)."],
        {"name": "warden", "subject": "armoured stone warden with a glowing chest core"}, ["src/concepts/<name>/turnaround.png", "src/concepts/<name>/meta.json"], _vram("sdxl")),
    _op("analyze_concept", "After generate_concept: Gemma reads the turnaround into structured direction (proportions, attachments, tapers, material zones, palette); code validates it.",
        obj({"name": NAME, "direction": {"type": "object"}, "context": string(300, ""), "overwrite": boolean(False)}, ["name"]),
        _out({"name": string(), "file": string(), "source": enum("vision", "supplied"), "proportions": {"type": "object"}, "attachments": arr(string()),
              "tapers": {"type": "object"}, "materials": {"type": "object"}, "dropped": arr(string())}, ["name", "file", "source", "proportions", "attachments", "tapers", "materials", "dropped"]),
        ["Numbers are clamped, unknown attachments and materials dropped and reported.", "An empty reading is refused.", "Writes src/concepts/<name>/direction.json only."],
        ["No concept image and no supplied direction.", "Vision reply not parseable JSON.", "Direction exists without overwrite=true."],
        {"name": "warden", "direction": {"proportions": {"shoulder_scale": 1.3}, "attachments": ["pauldrons", "chest_core"]}}, ["src/concepts/<name>/direction.json"], _vram("gemma")),
    _op("extract_keypoints", "A reference image should drive biped proportions: Gemma reads head/shoulder/hip/wrist/foot, code validates them, then create_rig(from_keypoints=name) builds the rig.",
        {**obj({"name": NAME, "views": mapping(REL_PATH, "{front: project png}"), "keypoints": _KEYPOINT_VIEWS, "height_px": num(4, 128, 32),
                "context": string(300, ""), "overwrite": boolean(False)}, ["name"]),
         "anyOf": [{"required": ["views"]}, {"required": ["keypoints"]}]},
        _out({"name": string(), "file": string(), "source": enum("supplied", "vision"), "params": {"type": "object"}, "joints": arr(string())},
             ["name", "file", "source", "params"]),
        ["Needs head_top, chin, shoulder, hip, wrist, foot seen (v=2) in the front view, in anatomical order.",
         "Vision readings are cross-checked against the image silhouette; mismatches are refused.", "Creates no rig; writes src/rigs/<name>.keypoints.json only."],
        ["Occluded or missing joint.", "Hallucinated keypoints that disagree with the silhouette.", "Vision worker unavailable (fails closed).", "Existing file without overwrite=true."],
        {"name": "scout", "keypoints": {"front": {"head_top": [0.5, 0.05, 2], "chin": [0.5, 0.2, 2], "shoulder": [0.5, 0.25, 2],
                                                   "hip": [0.5, 0.55, 2], "wrist": [0.4, 0.55, 2], "foot": [0.5, 0.95, 2]}}},
        ["src/rigs/<name>.keypoints.json"], _vram("gemma")),
    _op("budget_lod", "Before shipping an in-game controller: how many ops per tick fit the time share, how many ticks a job needs, and which LOD tier a viewer gets (read-only).",
        obj({"total_ops": integer(0, 10 ** 9), "rig": NAME, "per_tick": integer(1, 10 ** 7), "tick_ms": num(1, 1000, 50), "share": num(0.001, 1, 0.25),
             "ms_per_op": num(1e-6, 1000, 0.05), "tiers": arr(obj({"tier": integer(0, 16), "max_distance": num(0, 100000)}, ["tier", "max_distance"]), 1, 16),
             "distances": arr(num(0, 100000), 0, 256), "current": integer(-1, 16, -1), "hysteresis": num(0, 1000, 2),
             "measured_tick_ms": num(0, 10000), "target_tick_ms": num(0.01, 1000, 5)}),
        _out({"budget": {"type": "object"}, "tiers": arr({"type": "object"}), "total_ops": integer(0)}, ["budget", "tiers"]),
        ["Never writes.", "ops_per_tick >= 1 and <= tick_ms*share/ms_per_op unless per_tick forces ok=false.", "Tiers switch with hysteresis; current=-1 means nothing placed.",
         "measured_tick_ms (from collect_telemetry) yields a recommended_share that fits target_tick_ms."],
        ["ms_per_op <= 0 (division by zero) is refused.", "Neither total_ops nor rig.", "Empty tiers or tiers missing tier/max_distance."],
        {"total_ops": 5000, "tick_ms": 50, "share": 0.25, "ms_per_op": 0.05, "distances": [4, 20, 60]}, []),
    _op("collect_telemetry", "After an in-game session: normalise ContentLog / dynamic-property telemetry (tick ms, entity counts, AI state transitions, friction signals) into engine-telemetry-bus frames and exact statistics.",
        obj({"source": REL_PATH, "append": boolean(False), "budget_ms": num(0.01, 1000, 5), "emit_reporter": boolean(False)}, []),
        _out({"frames": integer(1), "dropped": integer(0), "bus": {"type": "object"}, "summary": {"type": "object"}}, ["frames", "dropped", "bus", "summary"]),
        ["Scripts emit lines `FORGE_TEL {json}` (kinds tick, ai_state, friction) or a JSON array from a dynamic property.",
         "Malformed or unknown records are counted in `dropped`, never guessed.", "Each frame is a MuleValidator-valid task frame on 10.2.2.0/24 (%TelemetryCollector) plus its payload.",
         "Statistics (p50/p95/p99, entity correlation, AI thrash) are computed in code."],
        ["No valid frame in the source.", "Source outside the project or missing.", "append merges by exact record, so replays do not duplicate."],
        {"source": "telemetry/session.log", "budget_ms": 5}, ["telemetry/frames.jsonl", "telemetry/summary.json"]),
    _op("run_branch", "To run several ops in order as one all-or-nothing change (later steps see earlier pending files).",
        obj({"steps": arr(obj({"op": enum(*STEP_OPS), "spec": {"type": "object"}}, ["op", "spec"]), 1, 16)}, ["steps"]),
        _out({"steps": arr({"type": "object"}), "steps_run": integer(1)}, ["steps", "steps_run"]),
        ["At most 16 steps; run_branch cannot nest.", "Nothing is written unless every step succeeds."],
        ["A failing step rolls the whole branch back.", "Ordering: rig before motion points, compile_geo before paint_pbr."],
        {"steps": [{"op": "create_rig", "spec": {"name": "imp", "template": "biped"}}, {"op": "inspect_rig", "spec": {"rig": "imp"}}]},
        ["(union of the step writes)"]),
]}

# ---------------------------------------------------------------- local-model output schemas

STEPS_SCHEMA = arr({"oneOf": [OPS[o].step_schema() for o in STEP_OPS]}, 1, 16,
                   "Steps a local model may draft; every step is validated again by the harness.")
AUDIT_PLAN = obj({"cause": string(600, minlen=1), "fixes": arr({"oneOf": [OPS[o].step_schema() for o in
                  ("patch_rig", "relax_and_snap_rig", "place_motion_points", "compile_geo", "audit_spatial")]}, 0, 8)}, ["cause", "fixes"])
LOOP_PLAN = obj({"root_cause": string(600, minlen=1), "actions": arr(string(300, minlen=1), 1, 5)}, ["root_cause", "actions"])
TELEMETRY_DIAGNOSIS = obj({"bottleneck": string(300, minlen=1), "evidence": arr(string(200, minlen=1), 1, 6),
                           "severity": enum("ok", "watch", "critical"),
                           "causes": arr(enum("entity_count", "ai_thrash", "tick_spike", "player_friction", "budget_too_high", "unknown"), 1, 4)},
                          ["bottleneck", "evidence", "severity", "causes"])
OPTIMIZE_PLAN = obj({"summary": string(300, minlen=1), "changes": arr(obj({
    "target": enum("script", "config", "entity_behavior"), "change": string(300, minlen=1),
    "expected_gain": string(120, minlen=1)}, ["target", "change", "expected_gain"]), 1, 6)}, ["summary", "changes"])
LOCAL_MODEL_SCHEMAS: Dict[str, Dict[str, Any]] = {"studio_steps": STEPS_SCHEMA, "audit_plan": AUDIT_PLAN, "loop_plan": LOOP_PLAN,
                                                  "telemetry_diagnosis": TELEMETRY_DIAGNOSIS, "optimize_plan": OPTIMIZE_PLAN}


def all_contracts() -> List[Contract]:
    return list(TOOLS.values()) + list(OPS.values())


def input_schema(tool: str, op: Optional[str] = None) -> Dict[str, Any]:
    if tool == "studio_build" and op is not None:
        return OPS[op].inputs
    return TOOLS[tool].inputs


def contract_document(c: Contract) -> Dict[str, Any]:
    doc = {"$schema": SCHEMA_URI, "$id": f"bedrock-forge-2/{'tools' if c.kind == 'tool' else 'studio_ops'}/{c.name}",
           "title": c.name if c.kind == "tool" else f"studio_build:{c.name}"}
    doc.update(c.to_dict())
    return doc
