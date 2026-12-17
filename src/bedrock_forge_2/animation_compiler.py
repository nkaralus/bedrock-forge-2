"""Deterministic Bedrock 1.10.0 keyframe, procedural cycle, and animation controller compiler.

All operations validate referenced bones against the target .geo.json skeleton before writing,
clamp out-of-range durations, validate Molang expressions, and enforce blend_via_shortest_path: true
on controller states whose transitions involve rotation deltas > 90 degrees.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

ANIM_FORMAT_VERSION = "1.10.0"
CONTROLLER_FORMAT_VERSION = "1.10.0"
MIN_DURATION = 0.05
MAX_DURATION = 60.0
VALID_CHANNELS = frozenset({"rotation", "position", "scale"})
VALID_INTERP = frozenset({"linear", "catmullrom"})
VALID_AXES = {"x": 0, "y": 1, "z": 2}
VALID_RP_DIRS = frozenset({"RP", "pack_RP"})
SNAKE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")

# Official Bedrock 1.21+ Molang query whitelist (subset of commonly used engine queries)
OFFICIAL_MOLANG_QUERIES = frozenset({
    "all_animations_finished", "anim_time", "any_animation_finished", "body_x_rotation", "body_y_rotation",
    "camera_rotation", "cardinal_facing", "delta_time", "ground_speed", "has_rider", "has_target",
    "head_x_rotation", "head_y_rotation", "health", "hurt_time", "is_alive", "is_avoiding_mobs",
    "is_baby", "is_breathing", "is_charging", "is_crawling", "is_emoting", "is_gliding", "is_in_water",
    "is_in_water_or_rain", "is_jumping", "is_moving", "is_on_fire", "is_on_ground", "is_powered",
    "is_riding", "is_sheared", "is_sitting", "is_sleeping", "is_sneaking", "is_sprinting", "is_swimming",
    "is_using_item", "item_in_use_duration", "item_max_use_duration", "life_time", "main_hand_item_max_duration",
    "main_hand_item_use_duration", "mark_variant", "max_health", "modified_distance_moved", "modified_move_speed",
    "on_fire_time", "position", "position_delta", "property", "rider_body_x_rotation", "rider_body_y_rotation",
    "skin_id", "target_x_rotation", "target_y_rotation", "time_stamp", "variant", "vertical_speed",
    "walk_distance", "yaw_speed",
})
FORBIDDEN_MOLANG_HINTS = {
    "is_first_person": "use variable.is_first_person instead of query.is_first_person",
    "lateral_speed": "query.lateral_speed is unofficial; use query.ground_speed or scripts.pre_animation",
    "forward_speed": "query.forward_speed is unofficial; use query.ground_speed",
    "strafe_speed": "query.strafe_speed is unofficial; use query.ground_speed",
    "velocity": "query.velocity is unofficial; use query.ground_speed / query.vertical_speed",
    "is_falling": "query.is_falling is unofficial; use !q.is_on_ground && q.vertical_speed < 0",
}
_MOLANG_QUERY_RE = re.compile(r"\b(?:q|query)\.([a-zA-Z_][a-zA-Z0-9_]*)")


def resolve_rp_dir(root: Path, rp_dir: Optional[str] = None) -> str:
    if rp_dir is not None:
        if rp_dir not in VALID_RP_DIRS:
            raise ValueError(f"rp_dir must be one of {sorted(VALID_RP_DIRS)}, got {rp_dir!r}")
        return rp_dir
    if (root / "pack_RP").is_dir() and not (root / "RP").is_dir():
        return "pack_RP"
    return "RP"


def _check_entity_stem(entity: Any) -> str:
    if not isinstance(entity, str) or not SNAKE_RE.fullmatch(entity):
        raise ValueError(f"entity must be lowercase snake_case, got {entity!r}")
    return entity


def _clamp_duration(duration: Any, default: float = 1.0) -> float:
    val = default if duration is None else duration
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
        raise ValueError(f"duration must be a finite number, got {duration!r}")
    return round(max(MIN_DURATION, min(MAX_DURATION, float(val))), 4)


def _geo_entries(geo_doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = geo_doc.get("minecraft:geometry")
    if isinstance(raw, list):
        return [g for g in raw if isinstance(g, dict)]
    if isinstance(raw, dict):
        return [raw]
    return []


def load_geo_bones(
    root: Path,
    entity: str,
    rp_dir: str,
    geo_path: Optional[str] = None,
    overlay_read: Optional[Callable[[str], str]] = None,
) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    candidates: List[str] = []
    if geo_path:
        candidates.append(geo_path)
    else:
        candidates.extend([
            f"{rp_dir}/models/entity/{entity}.geo.json",
            f"src/models/{entity}.geo.json",
        ])
    chosen: Optional[str] = None
    text: Optional[str] = None
    for rel in candidates:
        if overlay_read is not None:
            try:
                text = overlay_read(rel)
                chosen = rel
                break
            except FileNotFoundError:
                pass
        p = root / rel
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            chosen = rel
            break
    if chosen is None or text is None:
        raise FileNotFoundError(f"no .geo.json found for {entity!r} (checked {candidates})")
    geo_doc = json.loads(text)
    bones: Dict[str, Dict[str, Any]] = {}
    for entry in _geo_entries(geo_doc):
        for b in entry.get("bones", []):
            if isinstance(b, dict) and isinstance(b.get("name"), str):
                bones[b["name"]] = b
    if not bones:
        raise ValueError(f"{chosen} contains no bones")
    return chosen, bones


def validate_bones(bone_names: Iterable[str], valid_bones: Dict[str, Dict[str, Any]], geo_rel: str) -> None:
    missing = sorted({b for b in bone_names if b not in valid_bones})
    if missing:
        raise ValueError(
            f"unknown bone(s) {missing} not in {geo_rel} skeleton; available: {sorted(valid_bones)[:20]}"
        )


def _read_json_or_empty(
    root: Path,
    rel: str,
    overlay_read: Optional[Callable[[str], str]] = None,
) -> Optional[Dict[str, Any]]:
    if overlay_read is not None:
        try:
            return json.loads(overlay_read(rel))
        except FileNotFoundError:
            pass
    p = root / rel
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def _norm_vec3(v: Any, what: str) -> List[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = round(float(v), 4)
        return [f, f, f]
    if isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
        return [round(float(x), 4) for x in v]
    raise ValueError(f"{what} must be a 3-element numeric vector (or scalar), got {v!r}")


def _fmt_time(t: float) -> str:
    val = round(float(t), 4)
    s = f"{val:.4f}".rstrip("0").rstrip(".")
    return s if "." in s else f"{s}.0"


def _anim_full_name(entity: str, anim_name: str) -> str:
    if anim_name.startswith("animation."):
        return anim_name
    return f"animation.{entity}.{anim_name}"


def compile_keyframe_track(
    root: Path,
    spec: Dict[str, Any],
    *,
    overlay_read: Optional[Callable[[str], str]] = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """Compile explicit bone keyframe tracks into RP/animations/<entity>.animation.json (1.10.0)."""
    entity = _check_entity_stem(spec.get("entity"))
    rp_dir = resolve_rp_dir(root, spec.get("rp_dir"))
    anim_raw = spec.get("animation")
    if not isinstance(anim_raw, str) or not anim_raw.strip():
        raise ValueError("animation name is required")
    anim_key = _anim_full_name(entity, anim_raw.strip())
    geo_rel, valid_bones = load_geo_bones(root, entity, rp_dir, spec.get("geo_path"), overlay_read)

    default_interp = str(spec.get("interpolation", "linear")).lower()
    if default_interp not in VALID_INTERP:
        raise ValueError(f"interpolation must be one of {sorted(VALID_INTERP)}, got {default_interp!r}")
    loop = bool(spec.get("loop", True))

    raw_tracks = spec.get("tracks")
    if not raw_tracks or not isinstance(raw_tracks, (dict, list)):
        raise ValueError("tracks must be a non-empty dict or list")

    parsed_bones: Dict[str, Dict[str, Dict[str, Any]]] = {}
    max_t = 0.0

    def _add_kf(bone: str, channel: str, t_val: float, vec: List[float], interp: str) -> None:
        nonlocal max_t
        max_t = max(max_t, t_val)
        ch_map = parsed_bones.setdefault(bone, {}).setdefault(channel, {})
        ch_map[_fmt_time(t_val)] = {"post": vec, "lerp_mode": "catmullrom"} if interp == "catmullrom" else vec

    if isinstance(raw_tracks, dict):
        validate_bones(raw_tracks.keys(), valid_bones, geo_rel)
        raw_dur = spec.get("animation_length", spec.get("duration"))
        # First pass to find max_t if duration omitted
        if raw_dur is None:
            for chs in raw_tracks.values():
                if isinstance(chs, dict):
                    for kfs in chs.values():
                        if isinstance(kfs, dict):
                            for tk in kfs:
                                max_t = max(max_t, float(tk))
                        elif isinstance(kfs, list):
                            for kf in kfs:
                                max_t = max(max_t, float(kf["t"]))
        anim_len = _clamp_duration(raw_dur, default=max(1.0, max_t) if max_t > 0 else 1.0)
        for bone, chs in raw_tracks.items():
            if not isinstance(chs, dict):
                raise ValueError(f"tracks[{bone!r}] must be a dict of channels")
            for channel, kfs in chs.items():
                if channel not in VALID_CHANNELS:
                    raise ValueError(f"invalid channel {channel!r}; expected {sorted(VALID_CHANNELS)}")
                if isinstance(kfs, dict):
                    for tk, val in kfs.items():
                        t_clamped = max(0.0, min(anim_len, float(tk)))
                        if isinstance(val, dict) and "post" in val:
                            vec = _norm_vec3(val["post"], f"{bone}.{channel}[{tk}]")
                            interp = str(val.get("lerp_mode", default_interp)).lower()
                        else:
                            vec = _norm_vec3(val, f"{bone}.{channel}[{tk}]")
                            interp = default_interp
                        if interp not in VALID_INTERP:
                            raise ValueError(f"invalid lerp_mode {interp!r}")
                        _add_kf(bone, channel, t_clamped, vec, interp)
                elif isinstance(kfs, list):
                    for kf in kfs:
                        t_clamped = max(0.0, min(anim_len, float(kf["t"])))
                        vec = _norm_vec3(kf.get("value", kf.get("post")), f"{bone}.{channel}")
                        interp = str(kf.get("lerp_mode", default_interp)).lower()
                        if interp not in VALID_INTERP:
                            raise ValueError(f"invalid lerp_mode {interp!r}")
                        _add_kf(bone, channel, t_clamped, vec, interp)
                else:
                    raise ValueError(f"keyframes for {bone}.{channel} must be dict or list")
    else:
        bone_names = [item.get("bone") for item in raw_tracks if isinstance(item, dict)]
        validate_bones([b for b in bone_names if isinstance(b, str)], valid_bones, geo_rel)
        raw_dur = spec.get("animation_length", spec.get("duration"))
        if raw_dur is None:
            for item in raw_tracks:
                for kf in item.get("keyframes", []):
                    max_t = max(max_t, float(kf["t"]))
        anim_len = _clamp_duration(raw_dur, default=max(1.0, max_t) if max_t > 0 else 1.0)
        for item in raw_tracks:
            bone = item.get("bone")
            if not isinstance(bone, str):
                raise ValueError("each track item needs a string 'bone'")
            validate_bones([bone], valid_bones, geo_rel)
            channel = item.get("channel", "rotation")
            if channel not in VALID_CHANNELS:
                raise ValueError(f"invalid channel {channel!r}")
            for kf in item.get("keyframes", []):
                t_clamped = max(0.0, min(anim_len, float(kf["t"])))
                vec = _norm_vec3(kf.get("value", kf.get("post")), f"{bone}.{channel}")
                interp = str(kf.get("lerp_mode", default_interp)).lower()
                if interp not in VALID_INTERP:
                    raise ValueError(f"invalid lerp_mode {interp!r}")
                _add_kf(bone, channel, t_clamped, vec, interp)

    # Sort timestamps per bone/channel
    for bone, chs in parsed_bones.items():
        for ch, frames in chs.items():
            chs[ch] = {k: frames[k] for k in sorted(frames, key=float)}

    anim_rel = f"{rp_dir}/animations/{entity}.animation.json"
    existing = _read_json_or_empty(root, anim_rel, overlay_read) or {}
    anims = dict(existing.get("animations") or {})
    anim_entry: Dict[str, Any] = {
        "loop": loop,
        "animation_length": anim_len,
        "bones": parsed_bones,
    }
    if spec.get("override_previous_animation") is not None:
        anim_entry["override_previous_animation"] = bool(spec["override_previous_animation"])
    anims[anim_key] = anim_entry
    doc = {
        "format_version": ANIM_FORMAT_VERSION,
        "animations": anims,
    }
    summary = {
        "op": "anim_keyframe_track",
        "entity": entity,
        "animation": anim_key,
        "format_version": ANIM_FORMAT_VERSION,
        "animation_length": anim_len,
        "bones": sorted(parsed_bones),
        "geo_validated": geo_rel,
        "file": anim_rel,
    }
    return anim_rel, doc, summary


def compile_procedural_cycle(
    root: Path,
    spec: Dict[str, Any],
    *,
    overlay_read: Optional[Callable[[str], str]] = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """Deterministically generate cyclical keyframe math from high-level intent."""
    entity = _check_entity_stem(spec.get("entity"))
    rp_dir = resolve_rp_dir(root, spec.get("rp_dir"))
    intent = spec.get("intent")
    if intent not in ("continuous_spin", "hover_bob", "oscillate", "drag_lag", "overshoot_envelope"):
        raise ValueError(f"intent must be continuous_spin|hover_bob|oscillate|drag_lag|overshoot_envelope, got {intent!r}")
    bones_raw = spec.get("bones") if spec.get("bones") is not None else spec.get("bone")
    if isinstance(bones_raw, str):
        bones = [bones_raw]
    elif isinstance(bones_raw, list) and bones_raw and all(isinstance(b, str) for b in bones_raw):
        bones = list(bones_raw)
    else:
        raise ValueError("bone or bones must be a non-empty string or list of strings")

    geo_rel, valid_bones = load_geo_bones(root, entity, rp_dir, spec.get("geo_path"), overlay_read)
    validate_bones(bones, valid_bones, geo_rel)

    axis = str(spec.get("axis", "y")).lower()
    if axis not in VALID_AXES:
        raise ValueError(f"axis must be x|y|z, got {axis!r}")
    ax_idx = VALID_AXES[axis]
    direction = -1.0 if float(spec.get("direction", 1)) < 0 else 1.0

    default_dur = 1.0 if intent == "continuous_spin" else (2.0 if intent == "hover_bob" else 1.5)
    duration = _clamp_duration(spec.get("duration", spec.get("animation_length")), default=default_dur)

    tracks: Dict[str, Dict[str, Dict[str, Any]]] = {}
    interp = "linear"

    if intent == "continuous_spin":
        rotations = float(spec.get("rotations", 1.0))
        total_deg = 360.0 * rotations * direction
        for b in bones:
            frames: Dict[str, List[float]] = {}
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                vec = [0.0, 0.0, 0.0]
                vec[ax_idx] = round(total_deg * frac, 4)
                frames[_fmt_time(duration * frac)] = vec
            tracks[b] = {"rotation": frames}
    elif intent == "hover_bob":
        interp = "catmullrom"
        amp = float(spec.get("amplitude", 1.0))
        sway_deg = float(spec.get("sway_deg", 0.0))
        ground_safe = bool(spec.get("ground_safe", True))
        for b in bones:
            pos_frames: Dict[str, List[float]] = {}
            rot_frames: Dict[str, List[float]] = {}
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                angle = 2.0 * math.pi * frac
                val = (0.5 * (1.0 - math.cos(angle)) * amp) if ground_safe else (math.sin(angle) * amp)
                pvec = [0.0, 0.0, 0.0]
                pvec[ax_idx] = round(val * direction, 4)
                pos_frames[_fmt_time(duration * frac)] = pvec
                if sway_deg:
                    rvec = [round(math.sin(angle) * sway_deg, 4), 0.0, round(math.cos(angle) * (sway_deg * 0.5), 4)]
                    rot_frames[_fmt_time(duration * frac)] = rvec
            tracks[b] = {"position": pos_frames}
            if rot_frames:
                tracks[b]["rotation"] = rot_frames
    elif intent in ("oscillate", "drag_lag"):
        interp = "catmullrom"
        amp_deg = float(spec.get("amplitude_deg", spec.get("amplitude", 15.0)))
        phase_offset = float(spec.get("phase_offset", 0.0))
        if intent == "drag_lag":
            lag_sec = spec.get("lag_sec")
            phase_lag = (float(lag_sec) / duration) if lag_sec is not None else float(spec.get("phase_lag", 0.12))
        else:
            # oscillate: every bone swings in phase unless the caller asks for a per-bone offset. phase_lag=0.5 puts
            # alternate bones in antiphase (leg_l / leg_r walk cycles); only an explicit value is honoured.
            pl = spec.get("phase_lag")
            phase_lag = float(pl) if pl is not None else 0.0
        for idx, b in enumerate(bones):
            rframes: Dict[str, List[float]] = {}
            bone_phase = phase_offset - idx * phase_lag
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                theta = 2.0 * math.pi * (frac + bone_phase)
                rvec = [0.0, 0.0, 0.0]
                rvec[ax_idx] = round(math.sin(theta) * amp_deg * direction, 4)
                rframes[_fmt_time(duration * frac)] = rvec
            tracks[b] = {"rotation": rframes}
    elif intent == "overshoot_envelope":
        interp = "catmullrom"
        peak = float(spec.get("amplitude_deg", spec.get("amplitude", 60.0))) * direction
        anticipation = float(spec.get("anticipation_ratio", 0.15))
        overshoot = float(spec.get("overshoot_ratio", 1.15))
        settle = 0.0 if bool(spec.get("return_to_rest", True)) else 1.0
        channel = str(spec.get("channel", "rotation"))
        if channel not in VALID_CHANNELS:
            raise ValueError(f"invalid channel {channel!r}")
        # 0% rest -> 15% anticipation dip -> 50% fast stroke + overshoot -> 75% damped rebound -> 100% settle
        curve = (
            (0.0, 0.0),
            (0.15, -anticipation * peak),
            (0.50, overshoot * peak),
            (0.75, (0.95 if not bool(spec.get("return_to_rest", True)) else 0.15) * peak),
            (1.0, settle * peak),
        )
        for b in bones:
            frames: Dict[str, List[float]] = {}
            for frac, val in curve:
                vec = [0.0, 0.0, 0.0]
                vec[ax_idx] = round(val, 4)
                frames[_fmt_time(duration * frac)] = vec
            tracks[b] = {channel: frames}

    kf_spec = {
        "entity": entity,
        "rp_dir": rp_dir,
        "geo_path": geo_rel,
        "animation": spec.get("animation") or intent,
        "loop": bool(spec.get("loop", True)),
        "animation_length": duration,
        "interpolation": interp,
        "tracks": tracks,
    }
    if spec.get("override_previous_animation") is not None:
        kf_spec["override_previous_animation"] = bool(spec["override_previous_animation"])
    rel, doc, summary = compile_keyframe_track(root, kf_spec, overlay_read=overlay_read)
    summary["op"] = "anim_procedural_cycle"
    summary["intent"] = intent
    return rel, doc, summary


def validate_molang(expr: Any) -> str:
    """Validate Molang syntax and enforce official Bedrock Molang query whitelist (L1_SYNTAX)."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError(f"Molang expression must be a non-empty string, got {expr!r}")
    s = expr.strip()
    if "===" in s or "!==" in s:
        raise ValueError(f"invalid Molang operator in {s!r}")
    depth = 0
    sq = 0
    in_quote = False
    for ch in s:
        if ch == "'":
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    raise ValueError(f"unbalanced ')' in Molang expression {s!r}")
            elif ch == "[":
                sq += 1
            elif ch == "]":
                sq -= 1
                if sq < 0:
                    raise ValueError(f"unbalanced ']' in Molang expression {s!r}")
    if in_quote or depth != 0 or sq != 0:
        raise ValueError(f"unbalanced delimiters in Molang expression {s!r}")
    for m in _MOLANG_QUERY_RE.finditer(s):
        qname = m.group(1).lower()
        if qname in FORBIDDEN_MOLANG_HINTS:
            raise ValueError(f"L1_SYNTAX unofficial Molang query '{m.group(0)}': {FORBIDDEN_MOLANG_HINTS[qname]}")
        if qname not in OFFICIAL_MOLANG_QUERIES:
            raise ValueError(f"L1_SYNTAX unknown Molang query '{m.group(0)}' not in official Bedrock query whitelist")
    return s


def smooth_var(name: str, expr: str, rate: float = 12.0) -> str:
    """Compile a frame-rate-independent scripts.pre_animation damping expression."""
    if not isinstance(name, str) or not SNAKE_RE.fullmatch(name):
        raise ValueError(f"smooth_var name must be snake_case, got {name!r}")
    clean_expr = validate_molang(expr)
    r = max(0.1, min(120.0, float(rate)))
    return f"v.smooth_{name} = math.lerp(v.smooth_{name} ?? 0.0, {clean_expr}, math.min(1.0, q.delta_time * {r:g}));"


def check_bone_channel_overlap(
    ac_doc: Dict[str, Any],
    anim_docs: Dict[str, Dict[str, Any]],
    *,
    anim_map: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Detect two concurrently active animations in an animation_controller state writing to the same bone
    without explicit additive blending (override_previous_animation == False or blend_weight).
    """
    all_anims: Dict[str, Dict[str, Any]] = {}
    for doc in anim_docs.values():
        for k, v in (doc.get("animations") or {}).items():
            if isinstance(v, dict):
                all_anims[k] = v

    short_to_full: Dict[str, str] = {}
    for full in all_anims:
        short_to_full[full] = full
        short_to_full[full.split(".")[-1]] = full
    if anim_map:
        for k, v in anim_map.items():
            short_to_full[k] = v

    overlaps: List[Dict[str, Any]] = []
    for cname, cbody in (ac_doc.get("animation_controllers") or {}).items():
        if not isinstance(cbody, dict):
            continue
        for sname, sbody in (cbody.get("states") or {}).items():
            if not isinstance(sbody, dict):
                continue
            refs = sbody.get("animations") or []
            if len(refs) < 2:
                continue
            resolved: List[Tuple[str, Dict[str, Any]]] = []
            for ref in refs:
                key = ref if isinstance(ref, str) else next(iter(ref.keys()))
                full = short_to_full.get(key, key)
                if full in all_anims:
                    resolved.append((full, all_anims[full]))
            for i in range(len(resolved)):
                name_a, anim_a = resolved[i]
                bones_a = set((anim_a.get("bones") or {}).keys())
                add_a = (anim_a.get("override_previous_animation") is False) or ("blend_weight" in anim_a)
                for j in range(i + 1, len(resolved)):
                    name_b, anim_b = resolved[j]
                    bones_b = set((anim_b.get("bones") or {}).keys())
                    add_b = (anim_b.get("override_previous_animation") is False) or ("blend_weight" in anim_b)
                    shared = sorted(bones_a & bones_b)
                    if shared and not (add_a or add_b):
                        overlaps.append({
                            "controller": cname,
                            "state": sname,
                            "anim_a": name_a,
                            "anim_b": name_b,
                            "bones": shared,
                        })
    return overlaps


def generate_dev_preview_script(
    namespace: str,
    animations: Dict[str, str],
    *,
    event_id: Optional[str] = None,
) -> str:
    """Generate a @minecraft/server 2.x dev preview trigger cycling idle -> move -> action -> transition."""
    eid = event_id or f"{namespace}:preview"
    seq = [
        ("idle", animations.get("idle", f"animation.{namespace}.idle")),
        ("move", animations.get("move", f"animation.{namespace}.move")),
        ("action", animations.get("action", f"animation.{namespace}.action")),
        ("transition", animations.get("transition", f"animation.{namespace}.transition")),
    ]
    seq_json = json.dumps([{"stage": st, "anim": an} for st, an in seq], indent=2)
    return (
        'import { system, Player } from "@minecraft/server";\n\n'
        f'const PREVIEW_EVENT = "{eid}";\n'
        f"const PREVIEW_SEQUENCE = {seq_json};\n\n"
        "export function registerDevPreview() {\n"
        "  system.afterEvents.scriptEventReceive.subscribe((ev) => {\n"
        "    if (ev.id !== PREVIEW_EVENT) return;\n"
        "    const player = ev.sourceEntity;\n"
        "    if (!(player instanceof Player)) return;\n"
        '    player.sendMessage("§b[Dev Preview]§r Cycling idle -> move -> action -> transition...");\n'
        "    PREVIEW_SEQUENCE.forEach((step, idx) => {\n"
        "      system.runTimeout(() => {\n"
        "        try {\n"
        "          player.playAnimation(step.anim, { blendOutTime: 0.2 });\n"
        '          player.sendMessage(`§7[Preview ${idx + 1}/${PREVIEW_SEQUENCE.length}]§f ${step.stage}: ${step.anim}`);\n'
        "        } catch (_) {}\n"
        "      }, idx * 40);\n"
        "    });\n"
        "  });\n"
        "}\n"
    )


def _anim_max_rotation_delta(anim_body: Dict[str, Any]) -> float:
    max_delta = 0.0
    for bdata in (anim_body.get("bones") or {}).values():
        if not isinstance(bdata, dict):
            continue
        rot = bdata.get("rotation")
        if isinstance(rot, dict) and rot:
            pts: List[List[float]] = []
            for k in sorted(rot, key=float):
                v = rot[k]
                vec = v.get("post") if isinstance(v, dict) else v
                if isinstance(vec, list) and len(vec) == 3:
                    pts.append([float(x) for x in vec])
            for i in range(len(pts)):
                for j in range(i + 1, len(pts)):
                    delta = max(abs(pts[j][c] - pts[i][c]) for c in range(3))
                    max_delta = max(max_delta, delta)
    return max_delta


def compile_controller_graph(
    root: Path,
    spec: Dict[str, Any],
    *,
    overlay_read: Optional[Callable[[str], str]] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Compile state-machine transitions into RP/animation_controllers/<entity>.animation_controllers.json
    and wire animations + scripts.animate into RP/entity/<entity>.entity.json.
    """
    entity = _check_entity_stem(spec.get("entity"))
    rp_dir = resolve_rp_dir(root, spec.get("rp_dir"))
    controller_id = str(spec.get("controller_name") or f"controller.animation.{entity}.main")
    controller_short = str(spec.get("controller_short") or "main")
    initial_state = str(spec.get("initial_state") or "idle")
    raw_states = spec.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise ValueError("states must be a non-empty dict")
    if initial_state not in raw_states:
        raise ValueError(f"initial_state {initial_state!r} not in states {sorted(raw_states)}")

    anim_rel = str(spec.get("animation_file") or f"{rp_dir}/animations/{entity}.animation.json")
    anim_doc = _read_json_or_empty(root, anim_rel, overlay_read) or {}
    anims_in_file = anim_doc.get("animations") or {}

    # Build short -> full animation name map
    anim_map: Dict[str, str] = {}
    for full_name in anims_in_file:
        short = full_name.split(".")[-1]
        anim_map[short] = full_name
    for k, v in (spec.get("animations_map") or {}).items():
        anim_map[str(k)] = str(v)

    compiled_states: Dict[str, Any] = {}
    referenced_shorts: List[str] = []
    shortest_path_states: List[str] = []

    for sname, sbody in raw_states.items():
        if not isinstance(sbody, dict):
            raise ValueError(f"state {sname!r} must be a dict")
        s_anims = list(sbody.get("animations") or [])
        for a_ref in s_anims:
            a_key = a_ref if isinstance(a_ref, str) else next(iter(a_ref.keys()))
            if a_key not in referenced_shorts:
                referenced_shorts.append(a_key)
        transitions_out: List[Dict[str, str]] = []
        for tr in (sbody.get("transitions") or []):
            if not isinstance(tr, dict) or len(tr) != 1:
                raise ValueError(f"transition in {sname!r} must be a single-key {{target: expr}} dict")
            target, expr = next(iter(tr.items()))
            if target not in raw_states:
                raise ValueError(f"transition target {target!r} in state {sname!r} does not exist")
            transitions_out.append({target: validate_molang(expr)})

        # Check rotation deltas across animations in this state or target states
        max_rot_delta = 0.0
        for a_ref in s_anims:
            a_key = a_ref if isinstance(a_ref, str) else next(iter(a_ref.keys()))
            full = anim_map.get(a_key, a_key)
            if full in anims_in_file:
                max_rot_delta = max(max_rot_delta, _anim_max_rotation_delta(anims_in_file[full]))
        for tr in transitions_out:
            tname = next(iter(tr.keys()))
            for a_ref in (raw_states[tname].get("animations") or []):
                a_key = a_ref if isinstance(a_ref, str) else next(iter(a_ref.keys()))
                full = anim_map.get(a_key, a_key)
                if full in anims_in_file:
                    max_rot_delta = max(max_rot_delta, _anim_max_rotation_delta(anims_in_file[full]))

        state_obj: Dict[str, Any] = {"animations": s_anims}
        if transitions_out:
            state_obj["transitions"] = transitions_out
        if "blend_transition" in sbody:
            state_obj["blend_transition"] = float(sbody["blend_transition"])
        elif transitions_out:
            state_obj["blend_transition"] = 0.2
        if transitions_out and (max_rot_delta > 90.0 or bool(sbody.get("blend_via_shortest_path"))):
            state_obj["blend_via_shortest_path"] = True
            shortest_path_states.append(sname)
        elif sbody.get("blend_via_shortest_path") is True:
            state_obj["blend_via_shortest_path"] = True
            shortest_path_states.append(sname)
        compiled_states[sname] = state_obj

    ac_rel = f"{rp_dir}/animation_controllers/{entity}.animation_controllers.json"
    existing_ac = _read_json_or_empty(root, ac_rel, overlay_read) or {}
    acs = dict(existing_ac.get("animation_controllers") or {})
    acs[controller_id] = {
        "initial_state": initial_state,
        "states": compiled_states,
    }
    ac_doc = {
        "format_version": CONTROLLER_FORMAT_VERSION,
        "animation_controllers": acs,
    }
    overlaps = check_bone_channel_overlap(ac_doc, {anim_rel: anim_doc}, anim_map=anim_map)
    if overlaps:
        ov = overlaps[0]
        raise ValueError(
            f"BONE_CHANNEL_OVERLAP in {ov['controller']}.{ov['state']}: "
            f"{ov['anim_a']} and {ov['anim_b']} both write to bone(s) {ov['bones']} without additive blending"
        )
    writes: Dict[str, str] = {ac_rel: json.dumps(ac_doc, indent=2) + "\n"}

    wired_entity_rel: Optional[str] = None
    if bool(spec.get("wire_entity", True)):
        ent_rel = str(spec.get("entity_file") or f"{rp_dir}/entity/{entity}.entity.json")
        ent_doc = _read_json_or_empty(root, ent_rel, overlay_read)
        if ent_doc is None:
            raise FileNotFoundError(f"client entity file {ent_rel!r} not found")
        desc = ent_doc.setdefault("minecraft:client_entity", {}).setdefault("description", {})
        ent_anims = dict(desc.get("animations") or {})
        for short in referenced_shorts:
            if short in anim_map:
                ent_anims[short] = anim_map[short]
        ent_anims[controller_short] = controller_id
        desc["animations"] = ent_anims

        scripts = dict(desc.get("scripts") or {})
        pre_anim = list(scripts.get("pre_animation") or [])
        for sm in (spec.get("pre_animation_smooth") or []):
            if isinstance(sm, dict) and sm.get("name") and sm.get("expr"):
                line = smooth_var(str(sm["name"]), str(sm["expr"]), float(sm.get("rate", 12.0)))
                if line not in pre_anim:
                    pre_anim.append(line)
        if pre_anim:
            scripts["pre_animation"] = pre_anim
        animate = list(scripts.get("animate") or [])
        if controller_short not in animate:
            animate.append(controller_short)
        scripts["animate"] = animate
        desc["scripts"] = scripts
        writes[ent_rel] = json.dumps(ent_doc, indent=2) + "\n"
        wired_entity_rel = ent_rel

    summary = {
        "op": "anim_controller_graph",
        "entity": entity,
        "controller_id": controller_id,
        "format_version": CONTROLLER_FORMAT_VERSION,
        "states": sorted(compiled_states),
        "shortest_path_states": shortest_path_states,
        "wired_entity": wired_entity_rel,
        "file": ac_rel,
    }
    return writes, summary


def _kf_vec(val: Any) -> Optional[List[float]]:
    if isinstance(val, dict):
        val = val.get("post", val.get("pre"))
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return [f, f, f]
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return [float(x) for x in val]
    return None


def eval_channel_at_time(channel_data: Any, t: float, default: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Evaluate a Bedrock animation channel (constant vec3 or keyframe dict) at timestamp t."""
    const = _kf_vec(channel_data)
    if const is not None:
        return (const[0], const[1], const[2])
    if not isinstance(channel_data, dict) or not channel_data:
        return default
    pts: List[Tuple[float, List[float]]] = []
    for k, v in channel_data.items():
        try:
            tk = float(k)
        except (TypeError, ValueError):
            continue
        vec = _kf_vec(v)
        if vec is not None:
            pts.append((tk, vec))
    if not pts:
        return default
    pts.sort(key=lambda item: item[0])
    if t <= pts[0][0]:
        return (pts[0][1][0], pts[0][1][1], pts[0][1][2])
    if t >= pts[-1][0]:
        return (pts[-1][1][0], pts[-1][1][1], pts[-1][1][2])
    for i in range(len(pts) - 1):
        t0, v0 = pts[i]
        t1, v1 = pts[i + 1]
        if t0 <= t <= t1:
            span = t1 - t0
            alpha = (t - t0) / span if span > 1e-9 else 0.0
            return (
                v0[0] + (v1[0] - v0[0]) * alpha,
                v0[1] + (v1[1] - v0[1]) * alpha,
                v0[2] + (v1[2] - v0[2]) * alpha,
            )
    return default


def posed_cube_world_corners(
    geo: Dict[str, Any],
    anim_body: Optional[Dict[str, Any]],
    t: float,
) -> List[Tuple[str, Dict[str, Any], List[Tuple[float, float, float]]]]:
    """Compute world-space cube corners for `geo` posed by `anim_body` at timestamp `t`."""
    from . import geometry as geomod

    anim_bones = (anim_body or {}).get("bones") or {}
    bones_by_name = {b["name"]: b for b in geo.get("bones", []) if "name" in b}
    out: List[Tuple[str, Dict[str, Any], List[Tuple[float, float, float]]]] = []

    for b in geo.get("bones", []):
        bname = b.get("name", "?")
        chain: List[Dict[str, Any]] = []
        cur: Optional[Dict[str, Any]] = b
        seen = set()
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            chain.append(cur)
            pname = cur.get("parent")
            cur = bones_by_name.get(pname) if isinstance(pname, str) else None

        for c in b.get("cubes", []):
            if not (geomod._num3(c.get("origin")) and geomod._num3(c.get("size"))):
                out.append((bname, c, []))
                continue
            bx = geomod.box(c)
            pts: List[Tuple[float, float, float]] = [
                (x, y, z) for x in (bx[0], bx[3]) for y in (bx[1], bx[4]) for z in (bx[2], bx[5])
            ]
            if geomod._num3(c.get("rotation")):
                cpiv = geomod._vec3(c.get("pivot"))
                crot = geomod._vec3(c.get("rotation"))
                pts = [geomod._rotate_point(p, cpiv, crot) for p in pts]
            for anc in chain:
                aname = anc.get("name", "")
                apiv = geomod._vec3(anc.get("pivot"))
                arot = geomod._vec3(anc.get("rotation")) if geomod._num3(anc.get("rotation")) else (0.0, 0.0, 0.0)
                abone_anim = anim_bones.get(aname) or {}
                anim_scale = eval_channel_at_time(abone_anim.get("scale"), t, (1.0, 1.0, 1.0))
                anim_rot = eval_channel_at_time(abone_anim.get("rotation"), t, (0.0, 0.0, 0.0))
                anim_pos = eval_channel_at_time(abone_anim.get("position"), t, (0.0, 0.0, 0.0))
                if anim_scale != (1.0, 1.0, 1.0):
                    pts = [
                        (
                            apiv[0] + (p[0] - apiv[0]) * anim_scale[0],
                            apiv[1] + (p[1] - apiv[1]) * anim_scale[1],
                            apiv[2] + (p[2] - apiv[2]) * anim_scale[2],
                        )
                        for p in pts
                    ]
                tot_rot = (arot[0] + anim_rot[0], arot[1] + anim_rot[1], arot[2] + anim_rot[2])
                if any(tot_rot):
                    pts = [geomod._rotate_point(p, apiv, tot_rot) for p in pts]
                if any(anim_pos):
                    pts = [(p[0] + anim_pos[0], p[1] + anim_pos[1], p[2] + anim_pos[2]) for p in pts]
            out.append((bname, c, pts))
    return out

