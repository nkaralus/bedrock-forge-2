"""Animation compiler (clean-room): motion points -> default animations -> Bedrock .animation.json.

A motion point is the animation driver: its axis and min/max degrees define how its bone may rotate, so keyframes
are clamped to the point's limits. Contracts: default_animations, clamp_deg, rig_to_bedrock_animations."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from . import rig as rigmod

FORMAT_VERSION = "1.8.0"


class AnimationExportError(ValueError):
    pass


def clamp_deg(rig: rigmod.CanonicalRig, point: str, deg: float) -> float:
    """Clamp deg to the motion point's [min_deg, max_deg]; an unknown point returns deg unchanged (documented trap)."""
    mp = next((m for m in rig.motion_points if m.name == point), None)
    return float(deg) if mp is None else max(mp.min_deg, min(mp.max_deg, float(deg)))


def _swing(rig: rigmod.CanonicalRig, point: str, amp: float, phase: float, length: float, cycles: int = 1) -> rigmod.Track:
    keys = []
    for i in range(5):
        t = length * i / 4
        keys.append({"t": round(t, 4), "deg": round(clamp_deg(rig, point, amp * phase * math.sin(2 * math.pi * cycles * i / 4)), 4)})
    return rigmod.Track.model_validate({"point": point, "keys": keys})


def default_animations(rig: rigmod.CanonicalRig) -> List[rigmod.Animation]:
    """walk (legs swing in opposition, arms counter-swing) and idle (slow arm sway) from the rig's joint points.
    No motion points -> []. If the preferred leg/arm drivers are missing, one fallback driver (the first joint)
    yields a single 'swing' animation."""
    from . import character
    if character.is_character(rig) and any(m.name == "thigh_l_joint" for m in rig.motion_points):
        return character.animations(rig)
    joints = sorted((m for m in rig.motion_points if m.kind == "joint"), key=lambda m: m.name)
    if not joints:
        return []
    legs = [m.name for m in joints if "leg" in m.name or "leg" in m.bone]
    arms = [m.name for m in joints if "arm" in m.name or "arm" in m.bone]
    out: List[rigmod.Animation] = []
    if len(legs) >= 2:
        tracks = [_swing(rig, n, 35.0, 1.0 if i % 2 == 0 else -1.0, 1.0) for i, n in enumerate(legs)]
        tracks += [_swing(rig, n, 25.0, -1.0 if i % 2 == 0 else 1.0, 1.0) for i, n in enumerate(arms)]
        out.append(rigmod.Animation(name="walk", loop=True, length=1.0, tracks=tracks))
        if arms:
            out.append(rigmod.Animation(name="idle", loop=True, length=2.0,
                                        tracks=[_swing(rig, n, 3.0, 1.0 if i % 2 == 0 else -1.0, 2.0) for i, n in enumerate(arms)]))
    else:
        out.append(rigmod.Animation(name="swing", loop=True, length=1.0, tracks=[_swing(rig, joints[0].name, 20.0, 1.0, 1.0)]))
    return out


def _fmt(t: float) -> str:
    return str(round(float(t), 4))


def rig_to_bedrock_animations(rig: rigmod.CanonicalRig, identifier: Optional[str] = None, only: Optional[str] = None,
                              eased: bool = False) -> Tuple[Dict[str, Any], List[str]]:
    """(.animation.json document, warnings). Rotation per bone = sum over tracks of axis * clamped degrees."""
    if not rig.animations:
        raise AnimationExportError("rig has no animations; run compile_animation (it adds the defaults) first")
    ident = identifier or rig.name
    if not rigmod.NAME_RE.fullmatch(ident):
        raise AnimationExportError("identifier must be snake_case ASCII")
    chosen = [a for a in rig.animations if only is None or a.name == only]
    if not chosen:
        raise AnimationExportError(f"no animation named {only!r}; have {[a.name for a in rig.animations]}")
    mps = {m.name: m for m in rig.motion_points}
    bones = {p.id for p in rig.parts}
    warnings: List[str] = []
    doc: Dict[str, Any] = {}
    for a in chosen:
        per_bone: Dict[str, Dict[str, List[float]]] = {}
        per_pos: Dict[str, Dict[str, List[float]]] = {}
        for tr in a.tracks:
            mp = mps[tr.point]
            if mp.bone not in bones:
                raise AnimationExportError(f"motion point {mp.name!r} drives no part")
            nz = [x for x in mp.axis if x]
            if len(nz) > 1:
                w = f"{a.name}: motion point {mp.name!r} has a tilted axis {mp.axis}; rotation is applied about that vector"
                if w not in warnings:
                    warnings.append(w)
            n = math.sqrt(sum(x * x for x in mp.axis))
            unit = [x / n for x in mp.axis]
            for k in tr.keys:
                deg = clamp_deg(rig, tr.point, k.deg)
                cur = (per_pos if tr.channel == "position" else per_bone).setdefault(mp.bone, {}).setdefault(_fmt(k.t), [0.0, 0.0, 0.0])
                for i in range(3):
                    cur[i] = round(cur[i] + unit[i] * deg, 4)
        bone_doc: Dict[str, Any] = {}
        for channel, table in (("rotation", per_bone), ("position", per_pos)):
            for bone, frames in table.items():
                order = sorted(frames, key=float)
                bone_doc.setdefault(bone, {})[channel] = {t: ({"post": frames[t], "lerp_mode": "catmullrom"} if eased else frames[t]) for t in order}
        doc[f"animation.{ident}.{a.name}"] = {"loop": a.loop, "animation_length": a.length, "bones": bone_doc}
    return {"format_version": FORMAT_VERSION, "animations": doc}, warnings
