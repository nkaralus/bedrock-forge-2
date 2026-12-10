"""Multi-jointed character rigs (clean-room): the `humanoid` template (20 bones before attachments), its motion points
and five expressive, phase-offset animations (idle, walk, alert, attack, hurt).

Hierarchy: pelvis -> torso -> chest -> neck -> head -> jaw; chest -> shoulder_l/r -> upper_arm -> forearm -> hand;
pelvis -> thigh -> shin -> foot. Silhouette attachments (pauldrons, spine ridges, chest core, crest, tail, claws, horns)
hang off the matching bone and touch it exactly face to face, so the contact graph stays connected.

Rotation convention (Bedrock): +X pitch tips the front (-Z) side down, so a hanging limb's far end swings back (+Z); a
knee therefore bends with +X (shin) and an elbow with -X (forearm). Y and Z are taken with the same sign convention.
Position channels move a bone in px along the point's axis."""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import rig as rigmod

ATTACHMENTS = ("pauldrons", "spine_ridge", "chest_core", "crest", "tail", "claws", "horns")
SPINE = ("pelvis", "torso", "chest", "neck", "head", "jaw")
ROLE_BONES = frozenset({"pelvis", "torso", "chest", "neck", "head", "jaw", "shoulder_l", "upper_arm_l", "forearm_l", "hand_l",
                        "thigh_l", "shin_l", "foot_l"})
ANIMATIONS = ("idle", "walk", "alert", "attack", "hurt")
X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def _num(prm: Dict[str, Any], key: str, lo: float, hi: float, default: float) -> float:
    v = prm.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
        raise rigmod.RigError(f"{key} must be within {lo}..{hi}")
    return float(v)


def _p(pid: str, parent: Optional[str], mn: Sequence[float], size: Sequence[float], pivot: Sequence[float], **kw: Any) -> Dict[str, Any]:
    return {"id": pid, "parent": parent, "min": [round(float(x), 4) for x in mn], "size": [round(float(x), 4) for x in size],
            "pivot": [round(float(x), 4) for x in pivot], **kw}


def _pair(base: str, parent_base: Optional[str], mn: Sequence[float], size: Sequence[float], pivot: Sequence[float],
          sided: bool = True, **kw: Any) -> List[Dict[str, Any]]:
    """Left part (+X) and its mirrored right part (-X). `sided` parents have their own _l/_r (upper_arm under shoulder);
    otherwise both hang off one centre bone (shoulders under the chest)."""
    pl = None if parent_base is None else (f"{parent_base}_l" if sided else parent_base)
    pr = None if parent_base is None else (f"{parent_base}_r" if sided else parent_base)
    left = _p(f"{base}_l", pl, mn, size, pivot, **kw)
    right = _p(f"{base}_r", pr, [-(mn[0] + size[0]), mn[1], mn[2]], size,
               [-pivot[0], pivot[1], pivot[2]], mirror_of=f"{base}_l", **kw)
    return [left, right]


def humanoid_parts(prm: Dict[str, Any]) -> List[Dict[str, Any]]:
    s = _num(prm, "scale", 0.1, 8, 1.0)
    hs, ts = _num(prm, "head_scale", 0.4, 2.5, 1.0), _num(prm, "torso_scale", 0.4, 2.5, 1.0)
    ls, as_ = _num(prm, "leg_scale", 0.4, 2.5, 1.0), _num(prm, "arm_scale", 0.4, 2.5, 1.0)
    ss, b = _num(prm, "shoulder_scale", 0.6, 2.0, 1.0), _num(prm, "bulk", 0.6, 1.8, 1.0)
    t_arm, t_leg = _num(prm, "taper_arm", 0.4, 1.0, 0.75), _num(prm, "taper_leg", 0.4, 1.0, 0.8)
    att = prm.get("attachments", [])
    if not isinstance(att, list) or any(a not in ATTACHMENTS for a in att):
        raise rigmod.RigError(f"attachments must be a list drawn from {list(ATTACHMENTS)}")
    asym = bool(prm.get("asymmetric", False))

    foot_h, shin_h, thigh_h = 2.0, 6.0 * ls, 7.0 * ls
    hip = foot_h + shin_h + thigh_h
    tw, td = 4.0 * b, 4.0 * b                                  # thigh width / depth
    pw, pd = max(4.0 * ss, tw), 4.0 * max(1.0, b)              # pelvis half-width / depth
    pel_top = hip + 4.0
    tor_top = pel_top + 6.0 * ts
    chest_top = tor_top + 6.0 * ts
    cw = 5.0 * ss                                              # chest half-width
    neck_top = chest_top + 2.0
    jaw_top = neck_top + 2.0 * hs
    head_top = jaw_top + 6.0 * hs
    sh_top, sh_bot = chest_top, chest_top - 5.0
    ua_h, fa_h, hand_h = 6.0 * as_, 5.5 * as_, 3.0
    ua_bot, fa_bot, hand_bot = sh_bot - ua_h, sh_bot - ua_h - fa_h, sh_bot - ua_h - fa_h - hand_h
    arm_w = 3.0 * b
    ax = cw + arm_w / 2                                        # arm centre line (x)
    parts: List[Dict[str, Any]] = [
        _p("pelvis", None, [-pw, hip, -pd / 2], [2 * pw, 4.0, pd], [0, hip + 2, 0]),
        _p("torso", "pelvis", [-3.5 * ss, pel_top, -2], [7 * ss, 6.0 * ts, 4], [0, pel_top, 0]),
        _p("chest", "torso", [-cw, tor_top, -2.5], [2 * cw, 6.0 * ts, 5], [0, tor_top, 0], subdivide=[1, 2, 1]),   # untapered: shoulders and ridges must touch its faces
        _p("neck", "chest", [-1.5, chest_top, -1.5], [3, 2, 3], [0, chest_top, 0]),
        _p("head", "neck", [-4 * hs, jaw_top, -4 * hs], [8 * hs, 6.0 * hs, 8 * hs], [0, neck_top, 0]),
        _p("jaw", "head", [-3 * hs, neck_top, -4.5 * hs], [6 * hs, 2.0 * hs, 8 * hs], [0, neck_top + hs, 3 * hs]),
    ]
    parts += _pair("shoulder", "chest", [cw, sh_bot, -2.5], [arm_w, 5.0, 5], [cw, sh_top - 2.5, 0], sided=False)
    parts += _pair("upper_arm", "shoulder", [cw, ua_bot, -2 * b], [arm_w, ua_h, 4 * b], [ax, sh_bot, 0],
                   taper=[t_arm, t_arm], taper_to="bottom", subdivide=[1, 2, 1])
    parts += _pair("forearm", "upper_arm", [cw + 0.25 * b, fa_bot, -1.75 * b], [2.5 * b, fa_h, 3.5 * b], [ax, ua_bot, 0],
                   taper=[t_arm, t_arm], taper_to="bottom", subdivide=[1, 2, 1])
    parts += _pair("hand", "forearm", [cw, hand_bot, -2 * b], [arm_w, hand_h, 4 * b], [ax, fa_bot, 0])
    lx = tw / 2
    parts += _pair("thigh", "pelvis", [0, foot_h + shin_h, -td / 2], [tw, thigh_h, td], [lx, hip, 0], sided=False,
                   taper=[t_leg, t_leg], taper_to="bottom", subdivide=[1, 2, 1])
    parts += _pair("shin", "thigh", [0.25 * b, foot_h, -td / 2 + 0.25], [tw - 0.5 * b, shin_h, td - 0.5], [lx, foot_h + shin_h, 0],
                   taper=[0.75, 0.75], taper_to="bottom", subdivide=[1, 2, 1])
    parts += _pair("foot", "shin", [0, 0, -td / 2 - 3.0], [tw, foot_h, td + 3.0], [lx, foot_h, 0])

    if "pauldrons" in att:
        small = [cw - 0.5, sh_top, -3.0]
        parts += [_p("pauldron_l", "shoulder_l", small, [arm_w + 1.5, 2.5, 6.0], [cw + arm_w / 2, sh_top, 0], taper=[0.8, 0.8], subdivide=[1, 2, 1])]
        if asym:
            parts += [_p("pauldron_r", "shoulder_r", [-(cw - 0.5) - (arm_w + 3.0), sh_top, -3.5], [arm_w + 3.0, 3.5, 7.0],
                         [-(cw + arm_w / 2), sh_top, 0], taper=[0.8, 0.8], subdivide=[1, 2, 1]),
                      _p("pauldron_r2", "pauldron_r", [-(cw - 0.5) - (arm_w + 1.5) - 0.75, sh_top + 3.5, -2.5], [arm_w + 1.5, 2.0, 5.0],
                         [-(cw + arm_w / 2), sh_top + 3.5, 0])]
        else:
            parts += [_p("pauldron_r", "shoulder_r", [-(cw - 0.5) - (arm_w + 1.5), sh_top, -3.0], [arm_w + 1.5, 2.5, 6.0],
                         [-(cw + arm_w / 2), sh_top, 0], taper=[0.8, 0.8], subdivide=[1, 2, 1], mirror_of="pauldron_l")]
    if "spine_ridge" in att:
        parts += [_p("ridge_1", "torso", [-0.75, pel_top + 0.5, 2.0], [1.5, 3.0, 1.5], [0, pel_top + 0.5, 2.0]),
                  _p("ridge_2", "chest", [-0.75, tor_top + 0.5, 2.5], [1.5, 3.0, 2.0], [0, tor_top + 0.5, 2.5]),
                  _p("ridge_3", "chest", [-0.75, tor_top + 3.5, 2.5], [1.5, 2.5, 2.5], [0, tor_top + 3.5, 2.5])]
    if "chest_core" in att:
        parts += [_p("core", "chest", [-2.5, tor_top + 1.0, -3.5], [5.0, 4.0, 1.0], [0, tor_top + 1.0, -3.5])]
    if "crest" in att:
        parts += [_p("crest", "head", [-1.0, head_top, -3 * hs], [2.0, 3.0, 6 * hs], [0, head_top, 0], taper=[0.6, 1.0], subdivide=[1, 2, 1])]
    if "horns" in att:
        parts += _pair("horn", "head", [2 * hs, head_top, -1.0], [1.5, 3.5, 1.5], [2.75 * hs, head_top, 0], sided=False, taper=[0.5, 0.5], subdivide=[1, 2, 1])
    if "tail" in att:
        parts += [_p("tail_1", "pelvis", [-1.5, hip + 0.5, pd / 2], [3.0, 3.0, 4.0], [0, hip + 2, pd / 2]),
                  _p("tail_2", "tail_1", [-1.25, hip + 0.75, pd / 2 + 4.0], [2.5, 2.5, 4.0], [0, hip + 2, pd / 2 + 4.0]),
                  _p("tail_3", "tail_2", [-1.0, hip + 1.0, pd / 2 + 8.0], [2.0, 2.0, 4.0], [0, hip + 2, pd / 2 + 8.0])]
    if "claws" in att:
        parts += _pair("claw", "hand", [cw + 0.4 * b, hand_bot, -2 * b - 2.0], [arm_w - 0.8 * b, 1.5, 2.0], [ax, hand_bot, -2 * b])      # untapered: a centred taper would pull it off the hand's front face
    return [{k: v for k, v in p.items() if v is not None} for p in parts]


def is_character(rig: rigmod.CanonicalRig) -> bool:
    return ROLE_BONES <= {p.id for p in rig.parts}


# ------------------------------------------------------------------ motion points

# (bone template, suffix, axis, min, max); "{s}" is replaced by l and r. kind "joint" for all; position points use px limits.
_POINTS: List[Tuple[str, str, Tuple[float, float, float], float, float]] = [
    ("pelvis", "pitch", X, -20, 20), ("pelvis", "roll", Z, -15, 15), ("pelvis", "bob", Y, -4, 4),
    ("torso", "joint", X, -30, 40), ("torso", "roll", Z, -20, 20), ("torso", "yaw", Y, -40, 40),
    ("chest", "joint", X, -25, 35), ("chest", "yaw", Y, -35, 35),
    ("neck", "joint", X, -30, 40), ("neck", "yaw", Y, -45, 45),
    ("head", "joint", X, -35, 45), ("head", "yaw", Y, -70, 70), ("head", "roll", Z, -25, 25),
    ("jaw", "joint", X, 0, 45),
    ("shoulder_{s}", "joint", X, -30, 30), ("shoulder_{s}", "flare", Z, -35, 35),
    ("upper_arm_{s}", "joint", X, -130, 130), ("upper_arm_{s}", "flare", Z, -70, 70),
    ("forearm_{s}", "joint", X, -135, 5),
    ("hand_{s}", "joint", X, -45, 45),
    ("thigh_{s}", "joint", X, -70, 70), ("thigh_{s}", "flare", Z, -30, 30),
    ("shin_{s}", "joint", X, 0, 125),
    ("foot_{s}", "joint", X, -45, 45), ("foot_{s}", "roll", Z, -20, 20),
]


def motion_points(rig: rigmod.CanonicalRig) -> List[Dict[str, Any]]:
    """Explicit multi-axis points for every role bone present; each sits on its bone's pivot."""
    by_id = {p.id: p for p in rig.parts}
    out: List[Dict[str, Any]] = []
    for bone_t, suffix, axis, lo, hi in _POINTS:
        for side in (("l", "r") if "{s}" in bone_t else ("",)):
            bone = bone_t.format(s=side)
            if bone not in by_id:
                continue
            out.append({"name": f"{bone}_{suffix}", "bone": bone, "position": rigmod.pivot_of(by_id[bone]), "axis": list(axis),
                        "min_deg": float(lo), "max_deg": float(hi), "kind": "joint"})
    for p in rig.parts:   # tails and crests get a yaw so they can sway
        if p.id.startswith("tail_"):
            out.append({"name": f"{p.id}_yaw", "bone": p.id, "position": rigmod.pivot_of(p), "axis": list(Y), "min_deg": -40.0, "max_deg": 40.0, "kind": "joint"})
    return out


# ------------------------------------------------------------------ animations

Fn = Callable[[float], float]


def _sin(a: float) -> float:
    return math.sin(a)


def wave(point: str, amp: float, phase: float, offset: float, cycles: int, length: float, n: int = 12, fn: Fn = _sin,
         channel: str = "rotation") -> rigmod.Track:
    """Periodic track: offset + amp * fn(2*pi*(cycles*t/length + phase)); n+1 keys so a loop closes on its first key."""
    keys = []
    for i in range(n + 1):
        t = length * i / n
        keys.append({"t": round(t, 4), "deg": round(offset + amp * fn(2 * math.pi * (cycles * i / n + phase)), 3)})
    return rigmod.Track.model_validate({"point": point, "channel": channel, "keys": keys})


def hold(point: str, pairs: Sequence[Tuple[float, float]], channel: str = "rotation") -> rigmod.Track:
    return rigmod.Track.model_validate({"point": point, "channel": channel, "keys": [{"t": t, "deg": d} for t, d in pairs]})


def _has(rig: rigmod.CanonicalRig, name: str) -> bool:
    return any(m.name == name for m in rig.motion_points)


def _anim(rig: rigmod.CanonicalRig, name: str, loop: bool, length: float, tracks: List[rigmod.Track]) -> rigmod.Animation:
    return rigmod.Animation(name=name, loop=loop, length=length, tracks=[t for t in tracks if _has(rig, t.point)])


def _stride(x: float) -> float:
    """Knee-bend profile: bends only while the leg swings forward (half of the cycle)."""
    return max(0.0, math.sin(x))


def animations(rig: rigmod.CanonicalRig) -> List[rigmod.Animation]:
    """idle, walk, alert, attack, hurt for a humanoid rig with the character motion points placed."""
    w, h = wave, hold
    side = {"l": 1.0, "r": -1.0}            # +1 left (+X), -1 right: outward flare is -Z on the left and +Z on the right
    idle: List[rigmod.Track] = [
        w("chest_joint", 2.0, 0.0, 1.0, 1, 3.0), w("torso_joint", 1.2, 0.1, 0.5, 1, 3.0), w("jaw_joint", 3.0, 0.25, 3.0, 1, 3.0),
        w("neck_yaw", 22.0, 0.0, 0.0, 1, 3.0), w("head_yaw", 14.0, 0.12, 0.0, 1, 3.0), w("head_joint", 3.0, 0.3, 2.0, 1, 3.0),
        w("pelvis_bob", 0.25, 0.0, 0.0, 2, 3.0, channel="position"),
    ]
    walk: List[rigmod.Track] = [
        w("pelvis_bob", 1.2, 0.0, 0.0, 2, 1.0, channel="position"), w("pelvis_roll", 5.0, 0.0, 0.0, 1, 1.0), w("pelvis_pitch", 3.0, 0.25, 2.0, 2, 1.0),
        w("torso_yaw", 7.0, 0.5, 0.0, 1, 1.0), w("chest_yaw", 4.0, 0.5, 0.0, 1, 1.0), w("head_yaw", 6.0, 0.0, 0.0, 1, 1.0), w("head_joint", 2.0, 0.0, 2.0, 2, 1.0),
        w("jaw_joint", 1.5, 0.0, 1.5, 2, 1.0),
    ]
    for s, sg in side.items():
        ph = 0.0 if sg > 0 else 0.5
        walk += [w(f"thigh_{s}_joint", 38.0, ph, 0.0, 1, 1.0),
                 w(f"shin_{s}_joint", 55.0, ph, 0.0, 1, 1.0, fn=lambda a: _stride(a + math.pi / 2)),
                 w(f"foot_{s}_joint", 16.0, ph + 0.25, 0.0, 1, 1.0), w(f"foot_{s}_roll", 4.0, ph, 0.0, 1, 1.0),
                 w(f"upper_arm_{s}_joint", 30.0, ph + 0.5, 0.0, 1, 1.0),
                 w(f"forearm_{s}_joint", -22.0, ph + 0.75, -22.0, 1, 1.0, fn=lambda a: 0.5 + 0.5 * math.sin(a)),
                 w(f"hand_{s}_joint", 8.0, ph + 0.6, 0.0, 1, 1.0), w(f"shoulder_{s}_flare", -4.0 * sg, ph, 0.0, 1, 1.0)]
    alert: List[rigmod.Track] = [
        h("pelvis_bob", [(0, 0), (0.25, -3.0), (2.0, -3.0)], "position"), w("pelvis_pitch", 2.0, 0.0, 12.0, 1, 2.0),
        w("torso_joint", 1.5, 0.0, 24.0, 1, 2.0), w("chest_joint", 2.0, 0.1, 14.0, 1, 2.0), w("neck_joint", 1.0, 0.0, -16.0, 1, 2.0),
        w("head_joint", 1.0, 0.0, -10.0, 1, 2.0), w("head_yaw", 0.0, 0.0, 0.0, 1, 2.0), w("jaw_joint", 4.0, 0.0, 8.0, 2, 2.0),
    ]
    for s, sg in side.items():
        alert += [h(f"shoulder_{s}_flare", [(0, 0), (0.25, -18.0 * sg), (2.0, -18.0 * sg)]),
                  w(f"upper_arm_{s}_joint", 3.0, 0.0 if sg > 0 else 0.5, -35.0, 2, 2.0),
                  h(f"upper_arm_{s}_flare", [(0, 0), (0.25, -22.0 * sg), (2.0, -22.0 * sg)]),
                  w(f"forearm_{s}_joint", 3.0, 0.25, -85.0, 2, 2.0), w(f"hand_{s}_joint", 6.0, 0.0, -10.0, 2, 2.0),
                  w(f"thigh_{s}_joint", 0.0, 0.0, -34.0 if sg > 0 else -30.0, 1, 2.0), w(f"shin_{s}_joint", 0.0, 0.0, 52.0 if sg > 0 else 46.0, 1, 2.0),
                  w(f"foot_{s}_joint", 0.0, 0.0, -18.0, 1, 2.0), h(f"thigh_{s}_flare", [(0, 0), (0.25, -10.0 * sg), (2.0, -10.0 * sg)])]
    attack: List[rigmod.Track] = [
        h("pelvis_bob", [(0, 0), (0.3, -2.5), (0.45, 1.0), (0.8, -0.5), (1.0, 0)], "position"),
        h("torso_joint", [(0, 0), (0.3, -12), (0.45, 32), (0.8, 14), (1.0, 0)]), h("torso_yaw", [(0, 0), (0.3, -22), (0.45, 26), (0.8, 10), (1.0, 0)]),
        h("chest_joint", [(0, 0), (0.3, -10), (0.45, 18), (0.8, 8), (1.0, 0)]), h("neck_joint", [(0, 0), (0.3, -8), (0.45, 12), (1.0, 0)]),
        h("head_joint", [(0, 0), (0.3, -14), (0.45, 10), (0.8, 4), (1.0, 0)]), h("jaw_joint", [(0, 0), (0.3, 4), (0.45, 38), (0.8, 14), (1.0, 0)]),
        h("upper_arm_r_joint", [(0, 0), (0.3, 105), (0.45, -118), (0.8, -62), (1.0, 0)]), h("forearm_r_joint", [(0, 0), (0.3, -35), (0.45, -8), (0.8, -50), (1.0, 0)]),
        h("hand_r_joint", [(0, 0), (0.3, 20), (0.45, -30), (1.0, 0)]),
        h("upper_arm_l_joint", [(0, 0), (0.3, 55), (0.5, -85), (0.85, -40), (1.0, 0)]), h("forearm_l_joint", [(0, 0), (0.3, -60), (0.5, -20), (0.85, -45), (1.0, 0)]),
        h("upper_arm_r_flare", [(0, 0), (0.3, 24), (0.45, 6), (1.0, 0)]), h("shoulder_r_flare", [(0, 0), (0.3, 12), (0.45, -6), (1.0, 0)]),
        h("thigh_l_joint", [(0, 0), (0.3, 18), (0.45, -26), (0.8, -12), (1.0, 0)]), h("shin_l_joint", [(0, 0), (0.3, 28), (0.45, 38), (0.8, 24), (1.0, 0)]),
        h("thigh_r_joint", [(0, 0), (0.3, 30), (0.45, 8), (0.8, 4), (1.0, 0)]), h("shin_r_joint", [(0, 0), (0.3, 18), (0.45, 10), (1.0, 0)]),
        h("foot_l_joint", [(0, 0), (0.45, -12), (1.0, 0)]),
    ]
    hurt: List[rigmod.Track] = [
        h("torso_joint", [(0, 0), (0.08, -26), (0.2, -14), (0.5, 0)]), h("chest_joint", [(0, 0), (0.08, -18), (0.22, -8), (0.5, 0)]),
        h("neck_joint", [(0, 0), (0.08, -22), (0.25, -8), (0.5, 0)]), h("head_joint", [(0, 0), (0.07, -34), (0.2, -16), (0.5, 0)]),
        h("head_yaw", [(0, 0), (0.08, 20), (0.25, -8), (0.5, 0)]), h("jaw_joint", [(0, 0), (0.08, 32), (0.3, 10), (0.5, 0)]),
        h("pelvis_bob", [(0, 0), (0.08, -1.5), (0.5, 0)], "position"), h("pelvis_pitch", [(0, 0), (0.08, -8), (0.5, 0)]),
        h("upper_arm_l_joint", [(0, 0), (0.08, 25), (0.3, 8), (0.5, 0)]), h("upper_arm_r_joint", [(0, 0), (0.08, 30), (0.3, 10), (0.5, 0)]),
        h("forearm_l_joint", [(0, 0), (0.08, -30), (0.5, 0)]), h("forearm_r_joint", [(0, 0), (0.08, -34), (0.5, 0)]),
        h("thigh_l_joint", [(0, 0), (0.08, -10), (0.5, 0)]), h("thigh_r_joint", [(0, 0), (0.08, 8), (0.5, 0)]),
    ]
    return [_anim(rig, "idle", True, 3.0, idle), _anim(rig, "walk", True, 1.0, walk), _anim(rig, "alert", True, 2.0, alert),
            _anim(rig, "attack", False, 1.0, attack), _anim(rig, "hurt", False, 0.5, hurt)]
