"""Vanilla-skeleton held-pose audit for render_held_pose (Codex CORE-08). Ported from Forge 1; the rotation helpers are inlined (no fps_item_maker).

Every player number here (head / body / rightArm boxes, pivots, rightItem socket, the first-person `empty_hand` arm transform, the third-person `holding` arm
pitch) is read from data/vanilla_reference/*.json, which tools/extract_vanilla_reference.py unpacks from the local Minecraft install. Nothing reads game files at
test time.

Conventions (pixels, 16 px = 1 block, +Y up, the model front on -Z; rotations use fps_item_maker.bedrock_rotation_matrix, i.e. x first, then y, then z):
* A bone transforms a point as  p' = pivot + R(rot) (p - pivot) + position,  chained from the root bone down to the bone that owns the cube.
* Bound bone offset (Codex ATT-14, documented but not game-verified): when the geometry declares `binding` at format 1.16.0+, Bedrock places the bound bone 24 px
  LOWER, so the attachable must lift itself back with position y +24 in its hold animation. The audit applies the -24 to every bound attachable.
* Third person: the bound frame is the vanilla rightArm swinging about its pivot with the `holding` pitch (-18 deg).
* First person: the vanilla `empty_hand` transform moves the rightArm (pos [13.5,-10,12], rot [95,-45,115]) and the attachable is composed onto it. ASSUMPTION
  (not extractable from .brarchive, it lives in engine code): the camera sits at the shoulder height on the body centre line (0, 22, 0), looks along model +Z with
  +Y up and +X to the screen right, 70 deg vertical FOV. This is the frame in which `empty_hand` puts the arm at the lower right of the screen.
"""
from __future__ import annotations

import json
import math
import pathlib
import re
from functools import lru_cache
from typing import Any


DATA_DIR = pathlib.Path(__file__).resolve().parents[2] / "data" / "vanilla_reference"
BOUND_OFFSET_Y = -24.0
GROUND_Y = 4.0
FOV_TAN = math.tan(math.radians(35.0))     # 70 deg vertical FOV
VIEW_W, VIEW_H = 1280, 720
ADS_TOLERANCE_PX = 1.0
HOLDING_PITCH = -18.0                       # animation.player.holding: rightarm x = -this * 0.5 - 18 with this = 0


@lru_cache(maxsize=1)
def vanilla() -> dict[str, Any]:
    skel = json.loads((DATA_DIR / "player_skeleton.json").read_text(encoding="utf-8"))
    anims = json.loads((DATA_DIR / "player_animations.json").read_text(encoding="utf-8"))
    return {"skeleton": skel, "animations": anims["animations"], "absent": anims["absent_in_this_build"]}


def _box(bone: str) -> tuple[list[float], list[float]]:
    c = vanilla()["skeleton"]["bones"][bone]["cubes"][0]
    o, s = c["origin"], c["size"]
    return [float(v) for v in o], [float(o[i] + s[i]) for i in range(3)]


def _num(v: Any, default: float = 0.0) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*", str(v))
    return float(m.group(1)) if m else default


def vanilla_fp_arm() -> dict[str, list[float]]:
    """pos / rot of rightArm in animation.player.first_person.empty_hand (Molang VR terms are 0 outside VR)."""
    b = vanilla()["animations"]["animation.player.first_person.empty_hand"]["bones"]["rightarm"]
    rot = [_num(re.sub(r"\+\s*variable\.is_using_vr\s*\*\s*-?[\d.]+", "", str(v))) for v in b["rotation"]]
    return {"position": [float(v) for v in b["position"]], "rotation": rot}


# ----- linear algebra -------------------------------------------------------------------------------------------------------------------------------------
def _ident():
    return [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]


def _mm(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _rot_rh(axis: str, deg: float):
    c, s_ = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    if axis == "x":
        return [[1, 0, 0], [0, c, -s_], [0, s_, c]]
    if axis == "y":
        return [[c, 0, s_], [0, 1, 0], [-s_, 0, c]]
    return [[c, -s_, 0], [s_, c, 0], [0, 0, 1]]


def _mv(m, v):
    return [sum(m[i][k] * v[k] for k in range(3)) for i in range(3)]


def bedrock_rotation_matrix(rot) -> list[list[float]]:
    """Bedrock bone rotation [x, y, z] (degrees) as a right-handed matrix (X and Y mirrored against the right-hand rule, Z not; applied x, then y, then z)."""
    x, y, z = (float(v) for v in rot)
    return _mm(_rot_rh("z", z), _mm(_rot_rh("y", -y), _rot_rh("x", -x)))


class Xf:
    """p' = L p + t."""
    def __init__(self, L=None, t=None):
        self.L, self.t = L or _ident(), list(t or (0.0, 0.0, 0.0))

    def apply(self, p):
        r = _mv(self.L, list(p))
        return [r[i] + self.t[i] for i in range(3)]

    def then(self, outer: "Xf") -> "Xf":
        """self first, then outer."""
        return Xf(_mm(outer.L, self.L), outer.apply(self.t))


def bone_xf(pivot, rot, pos) -> Xf:
    L = bedrock_rotation_matrix(rot)
    rp = _mv(L, [-pivot[i] for i in range(3)])
    return Xf(L, [rp[i] + pivot[i] + pos[i] for i in range(3)])


# ----- geometry / attachable parsing ----------------------------------------------------------------------------------------------------------------------
def parse_geo(path: str) -> dict[str, Any]:
    return parse_geo_doc(json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig")))


def parse_geo_doc(d: dict[str, Any]) -> dict[str, Any]:
    """The audit's geometry view of a parsed .geo.json document (a Forge 2 model dict works as is)."""
    fmt = str(d.get("format_version", "0"))
    geo = d["minecraft:geometry"][0] if "minecraft:geometry" in d else next(v for k, v in d.items() if k.startswith("geometry."))
    bones = {}
    for b in geo["bones"]:
        bones[b["name"]] = {"parent": b.get("parent"), "pivot": [float(v) for v in b.get("pivot", [0, 0, 0])], "binding": b.get("binding"),
                            "cubes": [{"origin": [float(v) for v in c["origin"]], "size": [float(v) for v in c["size"]]} for c in b.get("cubes", [])]}
    ident = geo.get("description", {}).get("identifier", "")
    return {"format": fmt, "identifier": ident, "bones": bones, "bound": any(b["binding"] for b in bones.values())}


def _fmt_ge(fmt: str, target=(1, 16, 0)) -> bool:
    try:
        return tuple(int(x) for x in fmt.split("."))[:3] >= target
    except ValueError:
        return False


def load_attachable_poses(geo_path: str) -> dict[str, dict[str, dict[str, list[float]]]]:
    """pose name (hold_first_person / ads_first_person / hold_third_person) -> {bone: {rotation, position}} from the add-on's attachable + animation files; {} if not found."""
    gp = pathlib.Path(geo_path).resolve()
    root = next((p for p in gp.parents if (p / "attachables").is_dir()), None)
    if root is None:
        return {}
    ident = parse_geo(str(gp))["identifier"]
    for att_p in (root / "attachables").glob("*.json"):
        try:
            att = json.loads(att_p.read_text(encoding="utf-8-sig"))["minecraft:attachable"]["description"]
        except (KeyError, ValueError):
            continue
        if att.get("geometry", {}).get("default") != ident:
            continue
        lib: dict[str, Any] = {}
        for ap in (root / "animations").glob("*.json"):
            try:
                lib.update(json.loads(ap.read_text(encoding="utf-8-sig")).get("animations", {}))
            except ValueError:
                continue
        poses = {}
        for pose in ("hold_first_person", "ads_first_person", "hold_third_person"):
            a = lib.get(att.get("animations", {}).get(pose, ""))
            if a:
                poses[pose] = {bn: {"rotation": [_num(v) for v in t.get("rotation", [0, 0, 0])] if isinstance(t.get("rotation"), list) else [0.0] * 3,
                                    "position": [_num(v) for v in t.get("position", [0, 0, 0])] if isinstance(t.get("position"), list) else [0.0] * 3}
                               for bn, t in a.get("bones", {}).items()}
        return poses
    return {}


def _cube_obbs(geo: dict[str, Any], pose: dict[str, dict[str, list[float]]], pre: Xf | None = None):
    """Yield (bone, centre, axes (columns of L), half-extents) for every cube after the pose's bone chain (and `pre` applied last)."""
    bones = geo["bones"]

    def chain(name: str) -> Xf:
        b = bones[name]
        a = pose.get(name, {})
        xf = bone_xf(b["pivot"], a.get("rotation", [0, 0, 0]), a.get("position", [0, 0, 0]))
        return xf.then(chain(b["parent"])) if b["parent"] in bones else xf

    for name, b in bones.items():
        if not b["cubes"]:
            continue
        xf = chain(name)
        if pre is not None:
            xf = xf.then(pre)
        for c in b["cubes"]:
            ctr = xf.apply([c["origin"][i] + c["size"][i] / 2.0 for i in range(3)])
            axes = [[xf.L[r][k] for r in range(3)] for k in range(3)]
            yield name, ctr, axes, [c["size"][i] / 2.0 for i in range(3)]


def _corners(ctr, axes, half):
    return [[ctr[i] + sum(sg[k] * half[k] * axes[k][i] for k in range(3)) for i in range(3)] for sg in
            ((a, b, c) for a in (-1, 1) for b in (-1, 1) for c in (-1, 1))]


def obb_aabb_penetration(ctr, axes, half, lo, hi) -> float:
    """Minimum-translation penetration depth (px) of an oriented box against an AABB by SAT; 0.0 when they do not overlap."""
    a_ctr = [(lo[i] + hi[i]) / 2.0 for i in range(3)]
    a_half = [(hi[i] - lo[i]) / 2.0 for i in range(3)]
    unit = [[1.0 if i == k else 0.0 for i in range(3)] for k in range(3)]
    cand = [list(a) for a in unit] + [list(a) for a in axes]
    for u in unit:
        for v in axes:
            x = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
            n = math.sqrt(sum(c * c for c in x))
            if n > 1e-9:
                cand.append([c / n for c in x])
    dist = [ctr[i] - a_ctr[i] for i in range(3)]
    best = math.inf
    for ax in cand:
        ra = sum(a_half[i] * abs(ax[i]) for i in range(3))
        rb = sum(half[k] * abs(sum(axes[k][i] * ax[i] for i in range(3))) for k in range(3))
        ov = ra + rb - abs(sum(dist[i] * ax[i] for i in range(3)))
        if ov <= 1e-9:
            return 0.0
        best = min(best, ov)
    return round(best, 3)


# ----- third person ---------------------------------------------------------------------------------------------------------------------------------------
def audit_third_person(geo: dict[str, Any], pose: dict[str, dict[str, list[float]]]) -> dict[str, Any]:
    arm = vanilla()["skeleton"]["bones"]["rightArm"]
    arm_xf = bone_xf(arm["pivot"], [HOLDING_PITCH, 0.0, 0.0], [0.0, 0.0, 0.0])
    bound = geo["bound"] and _fmt_ge(geo["format"])
    drop = Xf(None, [0.0, BOUND_OFFSET_Y, 0.0]) if bound else Xf()
    pre = drop.then(arm_xf)
    boxes = {"body": _box("body"), "head": _box("head")}
    findings: list[str] = []
    worst = {"body": 0.0, "head": 0.0}
    min_y, lowest_bone = math.inf, ""
    for bone, ctr, axes, half in _cube_obbs(geo, pose, pre):
        for name, (lo, hi) in boxes.items():
            d = obb_aabb_penetration(ctr, axes, half, lo, hi)
            worst[name] = max(worst[name], d)
        y = min(c[1] for c in _corners(ctr, axes, half))
        if y < min_y:
            min_y, lowest_bone = y, bone
    if geo["bound"] and not bound:
        findings.append(f"binding present but geometry format {geo['format']} < 1.16.0 (Codex ATT-13)")
    for name, d in worst.items():
        if d > 0:
            findings.append(f"attachable cube penetrates the player {name} box by {d:.3f} px" + (" (torso/gut clipping)" if name == "body" else ""))
    if min_y < GROUND_Y:
        lift = sum(abs(a.get("position", [0, 0, 0])[1]) for a in pose.values())
        hint = ""
        if bound and min_y < GROUND_Y - 12:
            hint = f"; the bound-bone {BOUND_OFFSET_Y:+.0f} Y offset is not countered, add position y +{-BOUND_OFFSET_Y:.0f} to the hold_third_person bone (current lift {lift:.1f})"
        findings.append(f"attachable drops to Y {min_y:.3f} (bone '{lowest_bone}'), {GROUND_Y - min_y:.3f} px below the Y {GROUND_Y} ground limit{hint}")
    return {"status": "FAIL" if findings else "PASS", "bound_offset_applied": bound, "penetration_px": worst, "min_y": round(min_y, 3) if min_y != math.inf else None,
            "findings": findings}


# ----- first person ---------------------------------------------------------------------------------------------------------------------------------------
EYE = [0.0, 22.0, 0.0]


def _fp_pre(geo: dict[str, Any]) -> Xf:
    arm = vanilla()["skeleton"]["bones"]["rightArm"]
    v = vanilla_fp_arm()
    arm_xf = bone_xf(arm["pivot"], v["rotation"], v["position"])
    bound = geo["bound"] and _fmt_ge(geo["format"])
    return (Xf(None, [0.0, BOUND_OFFSET_Y, 0.0]).then(arm_xf)) if bound else arm_xf


def _cam(p) -> list[float]:
    return [p[0] - EYE[0], p[1] - EYE[1], p[2] - EYE[2]]      # x screen right, y up, z downrange


def _screen(c) -> tuple[float, float] | None:
    if c[2] <= 0.1:
        return None
    f = (VIEW_H / 2.0) / FOV_TAN
    return f * c[0] / c[2], -f * c[1] / c[2]       # px from the screen centre, +y DOWN


def _anchors(geo: dict[str, Any], pose, pre: Xf):
    """(muzzle, rear, rear_sight) in camera space, picked from locator bones when present, else from the cube extents."""
    bones = geo["bones"]
    obbs = list(_cube_obbs(geo, pose, pre))

    def bone_point(name):
        b = bones[name]
        chain_pose = pose
        xf = bone_xf(b["pivot"], chain_pose.get(name, {}).get("rotation", [0, 0, 0]), chain_pose.get(name, {}).get("position", [0, 0, 0]))
        cur = b["parent"]
        while cur in bones:
            pb = bones[cur]
            xf = xf.then(bone_xf(pb["pivot"], chain_pose.get(cur, {}).get("rotation", [0, 0, 0]), chain_pose.get(cur, {}).get("position", [0, 0, 0])))
            cur = pb["parent"]
        return _cam(xf.then(pre).apply(b["pivot"]))

    pts = [(ctr, _corners(ctr, axes, half)) for _, ctr, axes, half in obbs]
    allc = [c for _, cs in pts for c in cs]
    # model -Z is the muzzle end: pick the extreme cube corners along the model z of the un-posed geometry
    zs = [(cube["origin"][2], cube["origin"][2] + cube["size"][2]) for b in bones.values() for cube in b["cubes"]]
    rear_z = max(z[1] for z in zs)
    if "muzzle" in bones:
        muzzle = bone_point("muzzle")
    else:
        muzzle = _cam(next(ctr for _, ctr, _, _ in obbs))
    # rear sight: locator bone, else the highest point among the rear third (by model z) of the cubes
    if "rear_sight" in bones:
        sight = bone_point("rear_sight")
    else:
        zmin = min(z[0] for z in zs)
        rear_third = []
        for (bn, ctr, axes, half), (cube) in zip(obbs, [c for b in bones.values() for c in b["cubes"]]):
            if cube["origin"][2] + cube["size"][2] / 2.0 >= rear_z - (rear_z - zmin) / 3.0:
                rear_third.append(max(_corners(ctr, axes, half), key=lambda p: p[1]))
        sight = _cam(max(rear_third, key=lambda p: p[1])) if rear_third else _cam(allc[0])
    return muzzle, _cam([sum(p[i] for p in [c for c in allc]) / len(allc) for i in range(3)]), sight, obbs


def audit_first_person(geo: dict[str, Any], hip: dict, ads: dict, item_type: str = "gun") -> dict[str, Any]:
    pre = _fp_pre(geo)
    findings: list[str] = []
    out: dict[str, Any] = {"arm": vanilla_fp_arm(), "bound_offset_applied": geo["bound"] and _fmt_ge(geo["format"]), "camera": {"eye": EYE, "fov_deg": 70.0, "view_px": [VIEW_W, VIEW_H]}}
    for name, pose in (("hipfire", hip), ("ads", ads)):
        muzzle, centre, sight, obbs = _anchors(geo, pose, pre)
        bones = geo["bones"]
        # barrel vector: the model -Z axis (rear -> muzzle) pushed through the full chain; the item's up vector is the model +Y axis
        _, _, axes0, _ = obbs[0]
        # direction of model -Z and +Y in camera space = columns of the accumulated linear part of the first cube's chain
        barrel = [-axes0[2][i] for i in range(3)]
        up = axes0[1]
        entry = {"barrel_forward_cam": [round(v, 3) for v in barrel], "item_up_cam_y": round(up[1], 3), "centre_cam": [round(v, 2) for v in centre]}
        if barrel[2] <= 0.0 and item_type in ("gun", "rifle", "pistol", "launcher", "bow", "crossbow"):
            findings.append(f"{name}: barrel points BACKWARDS (camera z {barrel[2]:+.2f}, downrange needs > 0)")
        if up[1] < 0.0:
            findings.append(f"{name}: item is UPSIDE-DOWN (model +Y has camera y {up[1]:+.2f})")
        sc = _screen(centre)
        entry["centre_px_from_screen_centre"] = [round(sc[0], 1), round(sc[1], 1)] if sc else None
        if name == "hipfire":
            if sc is None:
                quadrant = "behind the camera"
            elif abs(sc[0]) > VIEW_W / 2 or abs(sc[1]) > VIEW_H / 2:
                quadrant = "off-screen"
            else:
                quadrant = ("lower" if sc[1] > 0 else "upper") + "-" + ("right" if sc[0] > 0 else "left")
            entry["quadrant"] = quadrant
            if quadrant != "lower-right":
                findings.append(f"hipfire: item centre is {quadrant}, expected lower-right")
        else:
            ss = _screen(sight)
            entry["rear_sight_px_from_crosshair"] = [round(ss[0], 2), round(ss[1], 2)] if ss else None
            if ss is None:
                findings.append("ads: rear sight is behind the camera")
            else:
                off = math.hypot(*ss)
                entry["rear_sight_offset_px"] = round(off, 2)
                if off > ADS_TOLERANCE_PX:
                    findings.append(f"ads: rear sight is {off:.2f} px from the centre crosshair (limit {ADS_TOLERANCE_PX:.1f} px)")
        out[name] = entry
    out["findings"] = findings
    out["status"] = "FAIL" if findings else "PASS"
    return out


def audit_held_pose(geo_path: str, poses: dict | None = None, mode: str | None = None, item_type: str = "gun") -> dict[str, Any]:
    """Run the third-person and first-person audits on a geometry file. `poses` overrides the add-on's own animations (pose name -> bone -> rotation/position)."""
    return audit_geo(parse_geo(geo_path), poses if poses is not None else load_attachable_poses(geo_path), mode, item_type)


def audit_geo(geo: dict[str, Any], poses: dict | None = None, mode: str | None = None, item_type: str = "gun") -> dict[str, Any]:
    """audit_held_pose on an already parsed geometry (parse_geo / parse_geo_doc); no pose given means the identity pose."""
    poses = poses or {}
    if not geo["bound"]:
        return {"status": "SKIPPED", "reason": "geometry has no binding: not a held-item attachable"}
    tp = audit_third_person(geo, poses.get("hold_third_person", {})) if mode in (None, "third") else {"status": "PASS", "skipped": True}
    fp = audit_first_person(geo, poses.get("hold_first_person", {}), poses.get("ads_first_person", {}), item_type) if mode in (None, "first") else {"status": "PASS", "skipped": True}
    return {"status": "PASS" if tp["status"] == fp["status"] == "PASS" else "FAIL", "geometry_format": geo["format"], "poses_found": sorted(poses),
            "third_person": tp, "first_person": fp, "vanilla_absent_animations": vanilla()["absent"]}


# ----- picture --------------------------------------------------------------------------------------------------------------------------------------------
def render_vanilla_sheet(geo_path: str, out_path: str, poses: dict | None = None, mode: str | None = None) -> str:
    """Two panels: third person side view (Z across, Y up: vanilla head / body / rightArm boxes, ground line Y 4, attachable outlines, -24 offset applied) and the
    first-person camera view (rightArm box and attachable outlines projected through the 70 deg camera, crosshair at the centre; hipfire in cyan, ADS in orange)."""
    from PIL import Image, ImageDraw

    geo = parse_geo(geo_path)
    poses = poses if poses is not None else load_attachable_poses(geo_path)
    W, H = 640, 480
    sheet = Image.new("RGB", (W * 2, H), (22, 26, 34))
    d = ImageDraw.Draw(sheet)
    arm = vanilla()["skeleton"]["bones"]["rightArm"]
    s = 9.0

    def side(p, ox=0):   # model (x, y, z) -> pixels; z (front -Z) runs to the left
        return ox + W * 0.5 - p[2] * s, H - 40 - p[1] * s

    def outline(pts, col, ox=0):
        for a, b in ((0, 1), (1, 3), (3, 2), (2, 0), (4, 5), (5, 7), (7, 6), (6, 4), (0, 4), (1, 5), (2, 6), (3, 7)):
            d.line([side(pts[a], ox), side(pts[b], ox)], fill=col, width=1)

    if mode in (None, "third"):
        g = H - 40 - GROUND_Y * s
        d.line([(0, g), (W, g)], fill=(120, 60, 60))
        for name, col in (("head", (110, 130, 170)), ("body", (110, 130, 170))):
            lo, hi = _box(name)
            d.rectangle([side((0, hi[1], hi[2])), side((0, lo[1], lo[2]))], outline=col)
        axf = bone_xf(arm["pivot"], [HOLDING_PITCH, 0, 0], [0, 0, 0])
        lo, hi = _box("rightArm")
        d.polygon([side(axf.apply(p)) for p in ([0, lo[1], lo[2]], [0, hi[1], lo[2]], [0, hi[1], hi[2]], [0, lo[1], hi[2]])], outline=(150, 170, 210))
        pre = (Xf(None, [0, BOUND_OFFSET_Y, 0]) if geo["bound"] and _fmt_ge(geo["format"]) else Xf()).then(axf)
        for _, ctr, axes, half in _cube_obbs(geo, poses.get("hold_third_person", {}), pre):
            outline(_corners(ctr, axes, half), (80, 220, 120))
        d.text((8, 8), "THIRD PERSON: vanilla head/body/rightArm, hold_third_person, bound -24 Y applied, ground Y 4", fill=(230, 230, 230))
    if mode in (None, "first"):
        ox = W
        d.line([(ox + W // 2 - 10, H // 2), (ox + W // 2 + 10, H // 2)], fill=(255, 255, 255))
        d.line([(ox + W // 2, H // 2 - 10), (ox + W // 2, H // 2 + 10)], fill=(255, 255, 255))
        k = (W / VIEW_W)
        pre = _fp_pre(geo)
        for pose_name, col in (("hold_first_person", (80, 200, 255)), ("ads_first_person", (255, 160, 60))):
            for _, ctr, axes, half in _cube_obbs(geo, poses.get(pose_name, {}), pre):
                pts = [_screen(_cam(c)) for c in _corners(ctr, axes, half)]
                if any(p is None for p in pts):
                    continue
                for a, b in ((0, 1), (1, 3), (3, 2), (2, 0), (4, 5), (5, 7), (7, 6), (6, 4), (0, 4), (1, 5), (2, 6), (3, 7)):
                    d.line([(ox + W / 2 + pts[a][0] * k, H / 2 + pts[a][1] * k), (ox + W / 2 + pts[b][0] * k, H / 2 + pts[b][1] * k)], fill=col)
        d.text((ox + 8, 8), "FIRST PERSON: vanilla empty_hand arm chain + bound -24 Y, 70 deg FOV (cyan hipfire, orange ADS)", fill=(230, 230, 230))
    pathlib.Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return out_path
