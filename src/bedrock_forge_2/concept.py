"""Concept-first art direction (clean-room): concept turnaround -> Gemma breakdown -> validated direction -> rig and paint specs,
and the concept-vs-render comparison used by visual_gate_check.

Everything a vision model returns is untrusted: `validate_direction` clamps numbers, drops unknown attachments and materials,
and refuses an empty reading. Files live in src/concepts/<name>/ (turnaround.png, meta.json, direction.json)."""
from __future__ import annotations

import base64
import json
import re
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import character, paint

CONCEPT_DIR = "src/concepts"
MAX_FIXES = 5
PROPORTION_KEYS = ("head_scale", "torso_scale", "leg_scale", "arm_scale", "shoulder_scale", "bulk")
RANGES = {"head_scale": (0.4, 2.5), "torso_scale": (0.4, 2.5), "leg_scale": (0.4, 2.5), "arm_scale": (0.4, 2.5),
          "shoulder_scale": (0.6, 2.0), "bulk": (0.6, 1.8)}
ZONES: Dict[str, List[str]] = {
    "head": ["head", "jaw", "neck"], "torso": ["pelvis", "torso", "chest"],
    "arms": ["shoulder_*", "upper_arm_*", "forearm_*", "hand_*"], "legs": ["thigh_*", "shin_*", "foot_*"],
    "plates": ["pauldron_*", "core", "horn_*", "crest", "claw_*"], "accents": ["ridge_*", "tail_*"]}
ASK_TIMEOUT = 240.0


class ConceptError(ValueError):
    pass


def concept_paths(name: str) -> Dict[str, str]:
    return {"image": f"{CONCEPT_DIR}/{name}/turnaround.png", "meta": f"{CONCEPT_DIR}/{name}/meta.json",
            "direction": f"{CONCEPT_DIR}/{name}/direction.json"}


def turnaround_prompt(subject: str) -> str:
    """Clean front / side / three-quarter turnaround of ONE character on a neutral background, voxel-constrained."""
    subject = re.sub(r"\s+", " ", subject).strip()
    return (f"character turnaround sheet of one {subject}: three views side by side, front view, side view and three-quarter view, "
            "same character in each view, full body, standing in a neutral A-pose, Minecraft-style blocky voxel proportions, "
            "16x16 pixel-art surface grain, clear readable silhouette, flat uniform #D8DADC background, no text, no labels, no shadows")


# ------------------------------------------------------------------ direction (Gemma breakdown)

def direction_schema() -> Dict[str, Any]:
    nums = {k: {"type": "number"} for k in PROPORTION_KEYS}
    rgb = {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3}
    return {"type": "object", "required": ["proportions", "attachments"], "properties": {
        "proportions": {"type": "object", "properties": nums},
        "attachments": {"type": "array", "items": {"type": "string", "enum": list(character.ATTACHMENTS)}},
        "asymmetric": {"type": "boolean"},
        "tapers": {"type": "object", "properties": {"arms": {"type": "number"}, "legs": {"type": "number"}}},
        "materials": {"type": "object", "properties": {z: {"type": "string", "enum": sorted(paint.MATERIALS)} for z in ZONES}},
        "palette": {"type": "object", "properties": {z: rgb for z in ZONES}},
        "notes": {"type": "string"}}}


def _clamp(v: Any, lo: float, hi: float) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return round(min(hi, max(lo, float(v))), 4)


def validate_direction(data: Any) -> Dict[str, Any]:
    """Normalise a vision reading; everything unknown or malformed is dropped and reported, an empty reading is refused."""
    if not isinstance(data, dict):
        raise ConceptError("direction must be a JSON object")
    dropped: List[str] = []
    props: Dict[str, float] = {}
    for k, v in (data.get("proportions") or {}).items() if isinstance(data.get("proportions"), dict) else []:
        c = _clamp(v, *RANGES[k]) if k in RANGES else None
        if c is None:
            dropped.append(f"proportions.{k}")
        else:
            props[k] = c
    att: List[str] = []
    for a in data.get("attachments") if isinstance(data.get("attachments"), list) else []:
        if a in character.ATTACHMENTS and a not in att:
            att.append(a)
        else:
            dropped.append(f"attachments.{a}")
    tapers: Dict[str, float] = {}
    for k in ("arms", "legs"):
        c = _clamp((data.get("tapers") or {}).get(k) if isinstance(data.get("tapers"), dict) else None, 0.4, 1.0)
        if c is not None:
            tapers[k] = c
    materials: Dict[str, str] = {}
    for z, m in (data.get("materials") or {}).items() if isinstance(data.get("materials"), dict) else []:
        if z in ZONES and m in paint.MATERIALS:
            materials[z] = m
        else:
            dropped.append(f"materials.{z}")
    palette: Dict[str, List[int]] = {}
    for z, c in (data.get("palette") or {}).items() if isinstance(data.get("palette"), dict) else []:
        if z in ZONES and isinstance(c, list) and len(c) == 3 and all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 255 for x in c):
            palette[z] = list(c)
        else:
            dropped.append(f"palette.{z}")
    if not (props or att or tapers or materials or palette):
        raise ConceptError("the concept reading is empty: no usable proportions, attachments, tapers or materials")
    notes = data.get("notes") if isinstance(data.get("notes"), str) else ""
    return {"proportions": props, "attachments": att, "asymmetric": bool(data.get("asymmetric", False)), "tapers": tapers,
            "materials": materials, "palette": palette, "notes": notes[:300], "dropped": dropped}


def rig_params(direction: Dict[str, Any]) -> Dict[str, Any]:
    """humanoid template params from a direction; only what the concept said (explicit params still win in create_rig)."""
    out: Dict[str, Any] = dict(direction.get("proportions", {}))
    if "arms" in direction.get("tapers", {}):
        out["taper_arm"] = direction["tapers"]["arms"]
    if "legs" in direction.get("tapers", {}):
        out["taper_leg"] = direction["tapers"]["legs"]
    if direction.get("attachments"):
        out["attachments"] = list(direction["attachments"])
    if direction.get("asymmetric"):
        out["asymmetric"] = True
    return out


def paint_spec(direction: Dict[str, Any]) -> Tuple[Dict[str, str], Dict[str, List[int]]]:
    """(materials, colors) keyed by bone glob for paint_pbr, expanded from the concept's material zones and palette."""
    mats: Dict[str, str] = {}
    cols: Dict[str, List[int]] = {}
    for zone, globs in ZONES.items():
        for g in globs:
            if zone in direction.get("materials", {}):
                mats[g] = direction["materials"][zone]
            if zone in direction.get("palette", {}):
                cols[g] = list(direction["palette"][zone])
    return mats, cols


# ------------------------------------------------------------------ vision calls (OpenAI-compatible llama-server, Gemma)

def _image_part(path: Path, max_side: int = 1024) -> Dict[str, Any]:
    import io
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        if max(im.size) > max_side:
            k = max_side / max(im.size)
            im = im.resize((max(1, int(im.size[0] * k)), max(1, int(im.size[1] * k))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}}


def _chat(base_url: str, content: List[Dict[str, Any]], schema: Optional[Dict[str, Any]] = None, max_tokens: int = 1500) -> str:
    body: Dict[str, Any] = {"messages": [{"role": "user", "content": content}], "temperature": 0, "max_tokens": max_tokens,
                            "chat_template_kwargs": {"enable_thinking": False}}
    if schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "direction", "schema": schema}}
    req = urllib.request.Request(f"{base_url}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=ASK_TIMEOUT) as r:
        return json.loads(r.read())["choices"][0]["message"].get("content") or ""


DIRECTION_PROMPT = (
    "You are an art director for Minecraft Bedrock mobs. The image is a character turnaround. Break the character down so a coder can "
    "build a multi-jointed 3D model. Reply with ONLY JSON matching the schema. proportions: head_scale, torso_scale, leg_scale, arm_scale "
    "(1.0 = a normal humanoid; 0.4..2.5), shoulder_scale (0.6..2.0, broad shoulders > 1) and bulk (limb thickness 0.6..1.8). "
    "attachments: only from {atts}; list pauldrons, spine ridges, a glowing chest core, a head crest, horns, a tail or claws ONLY if clearly visible. "
    "asymmetric: true if one shoulder armour piece is larger. tapers.arms / tapers.legs: how much a limb narrows from joint to joint "
    "(1.0 = not at all, 0.5 = strongly). materials: for each zone in {zones} one of {mats}. palette: optional dominant [r,g,b] per zone. "
    "notes: one short sentence on the silhouette. {extra}")


def concept_ask(base_url: str) -> Callable[[Path, str], Tuple[Optional[Dict[str, Any]], str]]:
    def ask(image: Path, extra: str) -> Tuple[Optional[Dict[str, Any]], str]:
        text = DIRECTION_PROMPT.format(atts=list(character.ATTACHMENTS), zones=list(ZONES), mats=sorted(paint.MATERIALS), extra=extra)
        raw = _chat(base_url, [{"type": "text", "text": text}, _image_part(Path(image))], direction_schema(), 1800)
        m = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", raw, flags=re.S), flags=re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            data = None
        return (data if isinstance(data, dict) else None), raw
    return ask


COMPARE_PROMPT = (
    "You are a strict art director comparing a 3D model to its concept art. Image 1 is the CONCEPT turnaround. Image 2 is a 2x2 render sheet of "
    "our Minecraft cube model (FRONT, RIGHT, BACK, TOP). Judge whether the model reads as the same character: overall proportions, the signature "
    "attachments (armour plates, ridges, crest, tail, claws), limb tapers and shading. Reply EXACTLY in this format:\n"
    "MATCH: yes or no (yes only if a stranger would recognise the model as the concept character)\n"
    "FIX1: one specific geometric or shading change naming a body part and a direction or size, e.g. 'widen pauldron_r by 2 px and add a second plate'\n"
    "FIX2: ... (up to FIX5; write only fixes that are really needed, none if the model matches)")


def parse_compare(text: str) -> Tuple[bool, List[str]]:
    """(match, critique notes). Anything unparseable is a mismatch (fail closed)."""
    fields: Dict[str, str] = {}
    fixes: List[Tuple[int, str]] = []
    for line in text.splitlines():
        k, sep, v = line.partition(":")
        if not sep:
            continue
        key = k.strip().upper()
        m = re.fullmatch(r"FIX\s*(\d)", key)
        if m and v.strip():
            fixes.append((int(m.group(1)), v.strip()[:240]))
        else:
            fields.setdefault(key, v.strip())
    verdict = fields.get("MATCH", "").lower()
    if not verdict:
        return False, ["comparison reply unparseable (treated as no match): " + text.strip()[:120]]
    return verdict.startswith("yes"), [f for _, f in sorted(fixes)][:MAX_FIXES]


def compare_ask(base_url: str) -> Callable[[Path, Path, str], str]:
    def ask(concept: Path, sheet: Path, question: str) -> str:
        return _chat(base_url, [{"type": "text", "text": COMPARE_PROMPT + ("\n" + question if question else "")},
                                _image_part(Path(concept)), _image_part(Path(sheet))], None, 900)
    return ask


def find_concept(root: Path, stem: str) -> Optional[Path]:
    p = Path(root) / concept_paths(stem)["image"]
    return p if p.is_file() else None
