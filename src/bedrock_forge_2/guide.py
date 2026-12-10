"""Workspace guide and spec synthesizer (clean-room forge_prep_briefing): scan the project, inject Bedrock rules for the
task, and have the local router model (Qwen) draft studio_build specs that are validated by code before anyone sees them.
Contracts: forge_prep_briefing (codex rules by task, briefing capped, broken scanners never hidden)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import studio

MAX_BRIEFING_TOKENS = 1500
Ask = Callable[[str], str]

RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("mob", "entity", "biped", "model", "rig", "ship", "weapon", "prop"),
     "Models: single subject, parametric parts only (no raw cubes); entity <= 512 px, block <= 30 px with 6+ sub-cubes; FRONT faces -Z."),
    (("texture", "paint", "pbr", "mers", "skin", "material"),
     "Textures: paint_pbr after compile_geo and BEFORE render_rig_views; binary alpha only; albedo, *_mers.png and texture_set must share dimensions; no flat fills."),
    (("animation", "walk", "idle", "animate"),
     "Animation: needs motion points first (place_motion_points); keys are clamped to each point's min/max degrees; one .animation.json per rig."),
    (("package", "mcaddon", "release", "export"),
     "Packaging: order is render_rig_views -> export_model; visual_gate_check -> package_pack; bump the manifest patch version for every new .mcaddon; stable APIs only, no -beta."),
    (("script", "api", "event", "component"),
     "Scripts: stable @minecraft/server APIs only; zero -beta modules; no experimental flags."),
    (("kit", "module", "deploy", "clearance", "slice"),
     "Kits: modules flush (0 px gap), connected to engine_core/helm, no interpenetration; run slice_audit before build_kit."),
    (("reference", "image", "concept"),
     "References: rig_from_reference reads keypoints (Gemma) and only scales the biped template; a user reference always wins over a generated concept."),
)
ALWAYS = "Gate order is enforced by the ledger; editing a model after a gate invalidates it. Never write outside the project fence."


def rules_for(task: str) -> List[str]:
    t = task.lower()
    out = [r for keys, r in RULES if any(k in t for k in keys)]
    return out + [ALWAYS]


def est_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def scan_project(root: Optional[Path]) -> Dict[str, Any]:
    """Read-only workspace summary. A broken piece of state is reported as an error, never silently skipped."""
    if root is None:
        return {"project": None, "errors": []}
    root = Path(root)
    state: Dict[str, Any] = {"project": root.name, "errors": []}
    if not root.is_dir():
        state["errors"].append(f"project folder missing: {root.name}")
        return state

    def names(pattern: str) -> List[str]:
        return sorted(p.name for p in root.glob(pattern) if p.is_file())
    state["rigs"] = names("src/rigs/*.rig.json")
    state["models"] = names("src/models/*.geo.json")
    state["textures"] = names("RP/textures/entity/*.png")
    state["animations"] = names("RP/animations/*.animation.json")
    state["exported"] = names("RP/models/entity/*.geo.json")
    led = root / ".forge2" / "ledger.json"
    if led.is_file():
        try:
            doc = json.loads(led.read_text(encoding="utf-8"))
            state["gates"] = sorted({(g.get("gate") if isinstance(g, dict) else str(g)) for g in
                                     (doc.values() if isinstance(doc, dict) else doc)} - {None})[:10]
        except (OSError, ValueError) as e:
            state["errors"].append(f"ledger unreadable: {e}")
    man = root / "RP" / "manifest.json"
    if man.is_file():
        try:
            state["manifest_version"] = json.loads(man.read_text(encoding="utf-8"))["header"]["version"]
        except (OSError, ValueError, KeyError) as e:
            state["errors"].append(f"RP manifest unreadable: {e}")
    todo = []
    if state["rigs"] and not state["models"]:
        todo.append("compile_geo")
    if state["models"] and not any(t.endswith("_mers.png") for t in state["textures"]):
        todo.append("paint_pbr")
    if state["models"] and not state["exported"]:
        todo.append("render_rig_views -> visual_gate_check -> export_model")
    state["next_steps"] = todo
    return state


def briefing(task: str, state: Dict[str, Any], patterns: Sequence[Dict[str, Any]], usage: Dict[str, Any],
             error_context: str = "") -> Dict[str, Any]:
    """Compact TaskBriefing capped at ~1500 tokens. Errors are kept first and never truncated away."""
    parts: Dict[str, Any] = {
        "task": task[:300], "state_errors": state.get("errors", []), "rules": rules_for(task),
        "state": {k: v for k, v in state.items() if k != "errors"},
        "patterns": [{"title": p.get("title"), "when": (p.get("when_to_use") or "")[:140],
                      "traps": (p.get("do_not_use") or "")[:140]} for p in patterns],
        "repeated_failures": usage.get("repeated_rejections", {}), "error_context": error_context[:500]}
    for key in ("patterns", "state", "rules", "error_context"):          # drop the least critical parts first
        while est_tokens(json.dumps(parts)) > MAX_BRIEFING_TOKENS and parts[key]:
            if isinstance(parts[key], list):
                parts[key] = parts[key][:-1]
            else:
                parts[key] = parts[key][:len(parts[key]) // 2] if isinstance(parts[key], str) else {}
    parts["tokens"] = est_tokens(json.dumps(parts))
    return parts


def extract_json(text: str) -> Any:
    """Parse model output: strip <think> and fences, take the first JSON array/object, repair trailing commas."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"```(?:json)?", "", text)
    m = re.search(r"(\[.*\]|\{.*\})", text, flags=re.S)
    if not m:
        raise ValueError("no JSON found in model output")
    raw = re.sub(r",\s*([\]}])", r"\1", m.group(1))
    return json.loads(raw)


def _no_raw_cubes(x: Any) -> bool:
    if isinstance(x, dict):
        return "cubes" not in x and all(_no_raw_cubes(v) for v in x.values())
    if isinstance(x, list):
        return all(_no_raw_cubes(v) for v in x)
    return True


def validate_drafts(drafts: Any, root: Optional[Path]) -> Dict[str, Any]:
    """Deterministic check of drafted [{op, spec}] steps: known ops, fenced targets, no raw cubes, and a pure
    in-memory dry run (nothing is written). rig_from_reference is checked structurally only (it may call the vision model)."""
    if isinstance(drafts, dict) and "steps" in drafts:
        drafts = drafts["steps"]
    errors: List[str] = []
    if not isinstance(drafts, list) or not drafts:
        return {"valid": False, "errors": ["drafts must be a non-empty list of {op, spec}"], "steps": []}
    steps = []
    for i, d in enumerate(drafts[:studio.MAX_STEPS]):
        if not isinstance(d, dict) or d.get("op") not in studio.OPS or d.get("op") == "run_branch":
            errors.append(f"step {i}: op must be one of {[o for o in studio.OPS if o != 'run_branch']}")
            continue
        spec = d.get("spec") or {}
        if not _no_raw_cubes(spec):
            errors.append(f"step {i}: raw cubes are refused; describe parametric parts")
            continue
        try:
            studio.targets(d["op"], spec)
        except Exception as e:
            errors.append(f"step {i} ({d['op']}): {e}")
            continue
        steps.append({"op": d["op"], "spec": spec})
    if len(drafts) > studio.MAX_STEPS:
        errors.append(f"more than {studio.MAX_STEPS} steps")
    if not errors and root is not None and Path(root).is_dir() and not any(s["op"] in ("rig_from_reference", "extract_keypoints", "collect_telemetry") for s in steps):
        try:
            studio.run("run_branch", {"steps": steps}, Path(root))
        except Exception as e:
            errors.append(f"dry run failed: {type(e).__name__}: {e}")
    return {"valid": not errors, "errors": errors, "steps": steps}


DRAFT_OPS = ("create_rig", "rig_from_reference", "place_motion_points", "patch_rig", "inspect_rig", "build_organic_mesh", "triangulate_rig",
             "relax_and_snap_rig", "audit_spatial", "slice_audit", "build_kit", "compile_animation", "compile_geo", "paint_pbr", "compile_entity")   # = contracts.STEP_OPS

SPEC_PROMPT = (
    "/no_think\nYou draft studio_build steps for a Minecraft Bedrock add-on. Reply with ONLY a JSON array. "
    "Allowed ops: {ops}. Never raw cubes; names are snake_case. Copy this exact shape, changing only names/materials/template "
    "(templates: biped, quadruped, hull):\n"
    '[{{"op":"create_rig","spec":{{"name":"goblin","template":"biped"}}}},'
    '{{"op":"place_motion_points","spec":{{"rig":"goblin"}}}},{{"op":"compile_animation","spec":{{"rig":"goblin"}}}},'
    '{{"op":"compile_geo","spec":{{"rig":"goblin","kind":"entity"}}}},'
    '{{"op":"paint_pbr","spec":{{"rig":"goblin","materials":{{"arm_*":"skin"}}}}}}]\n'
    "Briefing: {brief}\nTask: {task}\n{feedback}")


def draft_specs(ask: Ask, task: str, brief: Dict[str, Any], root: Optional[Path], retries: int = 1) -> Dict[str, Any]:
    """Ask the local model for steps; validate; on failure give it the errors once. Never returns unvalidated specs as valid."""
    feedback, last = "", {"valid": False, "errors": ["no attempt"], "steps": []}
    for _ in range(retries + 1):
        prompt = SPEC_PROMPT.format(ops=", ".join(o for o in studio.OPS if o in DRAFT_OPS),
                                    brief=json.dumps(brief)[:3000], task=task, feedback=feedback)
        try:
            last = validate_drafts(extract_json(ask(prompt)), root)
        except (ValueError, json.JSONDecodeError) as e:
            last = {"valid": False, "errors": [f"unparseable draft: {str(e)[:80]}"], "steps": []}
        if last["valid"]:
            return last
        feedback = "Your previous draft was rejected: " + "; ".join(last["errors"][:4]) + ". Fix it."
    return last
