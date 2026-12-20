"""Set-of-Mark 2x2 sheet: FRONT / SIDE / TOP / 3/4 ISO views with axis triad and bbox text.

Conventions: +X EAST, +Y UP, +Z SOUTH; a model's FRONT faces -Z. Supports rotated cubes and bones.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from .geometry import Corners, aabb_of_corners, cube_world_corners, geometry_of

# view -> (screen_x, screen_y, depth) from world (x, y, z); depth larger = farther from the camera
VIEWS: Dict[str, Callable[[float, float, float], Tuple[float, float, float]]] = {
    "FRONT (camera at -Z)": lambda x, y, z: (-x, -y, z),
    "SIDE (camera at +X)": lambda x, y, z: (-z, -y, -x),
    "TOP (camera at +Y)": lambda x, y, z: (x, -z, -y),
    "ISO (3/4 view)": lambda x, y, z: (0.7071 * (x - z), -0.8165 * y + 0.4082 * (x + z), 0.5774 * (x + y + z)),
}

FACES: Tuple[Tuple[int, int, int, int], ...] = (
    (0, 1, 3, 2),  # -X
    (4, 6, 7, 5),  # +X
    (0, 4, 5, 1),  # -Y
    (2, 3, 7, 6),  # +Y
    (0, 2, 6, 4),  # -Z
    (1, 5, 7, 3),  # +Z
)


# face -> (origin, u-end, v-end) corner indices; corner i = x_bit*4 + y_bit*2 + z_bit (0 = min). Matches the Bedrock
# box-UV unfold [east +X][north -Z][west -X][south +Z] with up/down above: u runs left-to-right, v top-to-bottom.
UV_CORNERS: Dict[str, Tuple[int, int, int]] = {
    "north": (6, 2, 4), "south": (3, 7, 1), "east": (7, 6, 5), "west": (2, 3, 0), "up": (7, 3, 6), "down": (4, 0, 5)}
FACE_NAMES = {(0, 1, 3, 2): "west", (4, 6, 7, 5): "east", (0, 4, 5, 1): "down", (2, 3, 7, 6): "up",
              (0, 2, 6, 4): "north", (1, 5, 7, 3): "south"}

DEFECT_CODES: Tuple[str, ...] = (
    "CLEAN",
    "AABB_INTERSECTION",
    "COPLANAR_Z_FIGHT",
    "VIEWPORT_BOUNDS_CLIP",
    "DETACHED_HIERARCHY",
    "EYE_RELIEF_VIOLATION",
)

CODE_ALIASES: Dict[str, str] = {
    "OK": "CLEAN",
    "PASS": "CLEAN",
    "NONE": "CLEAN",
    "NO_DEFECT": "CLEAN",
    "Z_FIGHT": "COPLANAR_Z_FIGHT",
    "Z_FIGHTING": "COPLANAR_Z_FIGHT",
    "COPLANAR": "COPLANAR_Z_FIGHT",
    "AABB_OVERLAP": "AABB_INTERSECTION",
    "INTERSECTION": "AABB_INTERSECTION",
    "CLIP": "VIEWPORT_BOUNDS_CLIP",
    "VIEWPORT_CLIP": "VIEWPORT_BOUNDS_CLIP",
    "BOUNDS_CLIP": "VIEWPORT_BOUNDS_CLIP",
    "UV_CANVAS_OVERFLOW": "VIEWPORT_BOUNDS_CLIP",
    "RENDER_BOX_SCALE_CLIP": "VIEWPORT_BOUNDS_CLIP",
    "DETACHED": "DETACHED_HIERARCHY",
    "ORPHAN_BONE": "DETACHED_HIERARCHY",
    "PIVOT_SOCKET_DETACH": "DETACHED_HIERARCHY",
    "EYE_RELIEF": "EYE_RELIEF_VIOLATION",
    "FIRST_PERSON_CLIP": "EYE_RELIEF_VIOLATION",
}


def normalize_defect_code(code: Optional[str]) -> str:
    """Normalize a defect_code or legacy alias into DEFECT_CODES; raise ValueError on unknown code."""
    if code is None or not str(code).strip():
        return "CLEAN"
    key = str(code).strip().upper().replace("-", "_").replace(" ", "_")
    mapped = CODE_ALIASES.get(key, key)
    if mapped not in DEFECT_CODES:
        raise ValueError(f"unknown defect_code {code!r}; expected one of {DEFECT_CODES}")
    return mapped


def classify_model_defects(
    doc: Dict[str, Any],
    *,
    kind: str = "entity",
    joint_tolerance: float = 0.5,
) -> Dict[str, Any]:
    """Pure-CPU deterministic defect-code classifier for render_rig_views / visual_gate_check."""
    from . import geometry, spatial

    codes: List[str] = []
    reasons: List[str] = []

    z_fights = geometry.inspect_coplanar_z_fight(doc)
    if z_fights:
        codes.append("COPLANAR_Z_FIGHT")
        reasons.append(f"{len(z_fights)} coplanar z-fight pair(s)")

    clips = geometry.inspect_viewport_bounds_clip(doc)
    if clips:
        codes.append("VIEWPORT_BOUNDS_CLIP")
        reasons.append(f"{len(clips)} viewport bounds clip(s)")

    kin = spatial.rig_kinematic_audit(doc, joint_tolerance=joint_tolerance)
    if not kin["ok"]:
        codes.append("DETACHED_HIERARCHY")
        reasons.extend(kin["errors"][:3])

    rep = geometry.validate(doc, kind=kind)
    geo = geometry.geometry_of(doc)
    aabbs = [(bname, geometry.aabb_of_corners(pts)) for bname, _, pts in geometry.cube_world_corners(geo) if pts]
    has_aabb_overlap = any(
        geometry._overlap_vol(aabbs[i][1], aabbs[j][1]) > 0.05
        for i in range(len(aabbs))
        for j in range(i + 1, len(aabbs))
    )
    if any("overlap" in e.lower() for e in rep.errors) or has_aabb_overlap:
        codes.append("AABB_INTERSECTION")
        reasons.extend([e for e in rep.errors if "overlap" in e.lower()][:3] or ["cube AABB overlap > 0.05"])
    desc = geo.get("description") or {}
    has_rot = any(
        bool(c.get("rotation")) or bool(b.get("rotation"))
        for b in geo.get("bones", [])
        for c in (b.get("cubes") or [{}])
    )
    omitted_vb = not (desc.get("visible_bounds_width") and desc.get("visible_bounds_height"))
    needs_vision = (not codes) and (has_rot or omitted_vb)

    return {
        "defect_code": codes[0] if codes else "CLEAN",
        "codes": codes or ["CLEAN"],
        "needs_vision_review": needs_vision,
        "reasons": reasons,
    }


def _textured_face(sheet: Image.Image, tex: Image.Image, rect: Tuple[int, int, int, int],
                   po: Tuple[float, float], pu: Tuple[float, float], pv: Tuple[float, float],
                   poly: List[Tuple[float, float]]) -> bool:
    """Paste the UV rect onto the parallelogram (po, pu, pv). False when the face is edge-on (caller fills flat)."""
    fx, fy, fw, fh = rect
    ex, ey = (pu[0] - po[0]) / fw, (pu[1] - po[1]) / fw       # screen step per texel in u
    gx, gy = (pv[0] - po[0]) / fh, (pv[1] - po[1]) / fh       # screen step per texel in v
    det = ex * gy - ey * gx
    if abs(det) < 1e-6 or fw <= 0 or fh <= 0:
        return False
    x0, y0 = int(min(p[0] for p in poly)) - 1, int(min(p[1] for p in poly)) - 1
    x1, y1 = int(max(p[0] for p in poly)) + 2, int(max(p[1] for p in poly)) + 2
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return False
    # screen S = po + u*(ex,ey) + v*(gx,gy)  =>  (u, v) = inverse(S - po)
    ia, ib, ic, id_ = gy / det, -gx / det, -ey / det, ex / det
    c = fx + (ia * (x0 - po[0]) + ib * (y0 - po[1]))
    f = fy + (ic * (x0 - po[0]) + id_ * (y0 - po[1]))
    patch = tex.transform((w, h), Image.AFFINE, (ia, ib, c, ic, id_, f), resample=Image.NEAREST)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).polygon([(px - x0, py - y0) for px, py in poly], fill=255)
    sheet.paste(patch.convert("RGB"), (x0, y0), mask)
    return True


def _color(name: str) -> Tuple[int, int, int]:
    h = hashlib.sha1(name.encode()).digest()
    return (80 + h[0] % 150, 80 + h[1] % 150, 80 + h[2] % 150)


def format_som_legend(som_legend: Dict[str, str]) -> str:
    """Format a canonical [SoM #ID -> Bone Name] legend block."""
    lines = ["[SoM #ID -> Bone Name]"]
    for sid, bname in som_legend.items():
        lines.append(f"#{sid} -> {bname}")
    return "\n".join(lines)


def render_locus_zoom(sheet_path: Path, out_path: Path, *, size: int = 320) -> str:
    """Crop a 320x320 locus zoom panel from the FRONT quadrant of a 2x2 SoM sheet."""
    sheet_path = Path(sheet_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(sheet_path) as im:
        w, h = im.size
        qw, qh = max(64, w // 2), max(64, h // 2)
        cw, ch = max(32, qw // 2), max(32, qh // 2)
        cx, cy = qw // 2, qh // 2
        box = (max(0, cx - cw // 2), max(0, cy - ch // 2), min(qw, cx + cw // 2), min(qh, cy + ch // 2))
        im.crop(box).resize((size, size), Image.NEAREST).save(out_path, format="PNG")
    return str(out_path)


def _render_view_grid(
    model: Dict[str, Any],
    out_path: Path,
    panels: List[Tuple[str, Callable[[float, float, float], Tuple[float, float, float]]]],
    *,
    cols: int = 2,
    cell: int = 320,
    texture: Optional[Image.Image] = None,
) -> Dict[str, Any]:
    geo = geometry_of(model)
    cube_rows = [(n, c, pts) for n, c, pts in cube_world_corners(geo) if pts]
    cubes: List[Tuple[str, Corners]] = [(n, pts) for n, _, pts in cube_rows]
    cube_meta = [c for _, c, _ in cube_rows]
    if not cubes:
        raise ValueError("nothing to render: model has no cubes")
    bone_names = list(dict.fromkeys(name for name, _ in cubes))
    som_legend = {str(i + 1): bname for i, bname in enumerate(bone_names)}
    som_legend_block = format_som_legend(som_legend)
    allb = [aabb_of_corners(pts) for _, pts in cubes]
    ext = {"w": max(b[3] for b in allb) - min(b[0] for b in allb),
           "h": max(b[4] for b in allb) - min(b[1] for b in allb),
           "d": max(b[5] for b in allb) - min(b[2] for b in allb)}
    rows = max(1, (len(panels) + cols - 1) // cols)
    font = ImageFont.load_default()
    sheet = Image.new("RGB", (cell * cols, cell * rows), (216, 218, 220))
    d = ImageDraw.Draw(sheet)
    pad, top = 28, 22
    for idx, (title, proj) in enumerate(panels):
        ox, oy = (idx % cols) * cell, (idx // cols) * cell
        pts = [proj(*c)[:2] for _, cs in cubes for c in cs]
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        scale = min((cell - 2 * pad) / max(x1 - x0, 1e-6), (cell - 2 * pad - top) / max(y1 - y0, 1e-6))

        def px(sx: float, sy: float) -> Tuple[float, float]:
            return ox + pad + (sx - x0) * scale, oy + pad + top + (sy - y0) * scale

        faces: List[Tuple[float, str, List[Tuple[float, float]], Any]] = []
        for ci, (name, cs) in enumerate(cubes):
            pcs = [proj(*c) for c in cs]
            for f in FACES:
                depth = sum(pcs[i][2] for i in f) / 4.0
                poly = [px(pcs[i][0], pcs[i][1]) for i in f]
                faces.append((depth, name, poly, (cube_meta[ci], pcs, f)))
        for _, name, poly, (cube, pcs, f) in sorted(faces, key=lambda item: -item[0]):
            done = False
            if texture is not None and "uv" in cube and isinstance(cube["uv"], list):
                face = FACE_NAMES[f]
                sx, sy, sz = (-(-float(v) // 1) for v in cube["size"])
                from .paint import face_rects
                rect = face_rects(int(cube["uv"][0]), int(cube["uv"][1]), int(sx), int(sy), int(sz))[face]
                o, u_, v_ = UV_CORNERS[face]
                done = _textured_face(sheet, texture, rect, px(pcs[o][0], pcs[o][1]), px(pcs[u_][0], pcs[u_][1]),
                                      px(pcs[v_][0], pcs[v_][1]), poly)
                if done:
                    d.polygon(poly, outline=(20, 20, 20))
            if not done:
                d.polygon(poly, fill=_color(name), outline=(20, 20, 20))
        d.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(0, 0, 0))
        d.text((ox + 6, oy + 4), f"[{idx + 1}] {title}", fill=(0, 0, 0), font=font)
        d.text((ox + 6, oy + cell - 14), f"W{ext['w']:g} H{ext['h']:g} D{ext['d']:g}  +X EAST +Y UP +Z SOUTH",
               fill=(0, 0, 0), font=font)
        for t in range(0, int(x1 - x0) + 1, max(1, int((x1 - x0) // 8) or 1)):
            tx = px(x0 + t, y1)[0]
            d.line([(tx, oy + cell - 24), (tx, oy + cell - 18)], fill=(0, 0, 0))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return {
        "sheet": out_path.name,
        "views": [t for t, _ in panels],
        "bbox": ext,
        "cubes": len(cubes),
        "som_legend": som_legend,
        "som_legend_block": som_legend_block,
        "defect_code": "CLEAN",
    }


def _orbit_proj(azimuth_deg: float, elevation_deg: float) -> Callable[[float, float, float], Tuple[float, float, float]]:
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    ca, sa = math.cos(az), math.sin(az)
    ce, se = math.cos(el), math.sin(el)

    def proj(x: float, y: float, z: float) -> Tuple[float, float, float]:
        xr = x * ca - z * sa
        zr = x * sa + z * ca
        yr = y * ce - zr * se
        depth = y * se + zr * ce
        return (-xr, -yr, depth)

    return proj


def render_sheet(model: Dict[str, Any], out_path: Path, cell: int = 320, texture: Optional[Image.Image] = None) -> Dict[str, Any]:
    """With `texture` (RGBA albedo) every face is mapped through its box-UV, so reviewers see the real surface."""
    return _render_view_grid(model, out_path, list(VIEWS.items()), cols=2, cell=cell, texture=texture)


def render_turntable(
    model: Dict[str, Any],
    out_path: Path,
    *,
    frames: int = 4,
    elevation_deg: float = 25.0,
    cell: int = 320,
    texture: Optional[Image.Image] = None,
) -> Dict[str, Any]:
    """Render a 4-frame (0/90/180/270) or 8-frame turntable sheet at fixed elevation (default 25 deg)."""
    if frames not in (4, 8):
        raise ValueError(f"turntable frames must be 4 or 8, got {frames}")
    step = 360 // frames
    panels = [(f"AZ {i * step} EL {int(elevation_deg)}", _orbit_proj(i * step, elevation_deg)) for i in range(frames)]
    res = _render_view_grid(model, out_path, panels, cols=2 if frames == 4 else 4, cell=cell, texture=texture)
    res["frames"] = frames
    res["elevation_deg"] = float(elevation_deg)
    return res


def render_held_pose(
    model: Dict[str, Any],
    out_path: Path,
    *,
    hand: str = "main_hand",
    view: str = "first_person",
    cell: int = 320,
    texture: Optional[Image.Image] = None,
    poses: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Render a held-pose sheet (main_hand/off_hand, first_person/third_person) with z <= -2.5 eye-relief check.
    Also reports `vanilla_audit`: the vanilla player-skeleton audit of the chosen view (never raises; `poses` = pose name -> bone -> rotation/position)."""
    if hand not in ("main_hand", "off_hand"):
        raise ValueError(f"hand must be 'main_hand' or 'off_hand', got {hand!r}")
    if view not in ("first_person", "third_person"):
        raise ValueError(f"view must be 'first_person' or 'third_person', got {view!r}")
    geo = geometry_of(model)
    all_pts = [pt for _n, _c, pts in cube_world_corners(geo) for pt in pts]
    if not all_pts:
        raise ValueError("nothing to render: model has no cubes")
    max_z = max(pt[2] for pt in all_pts)
    if view == "first_person" and max_z > -2.5:
        raise ValueError(
            f"EYE_RELIEF_VIOLATION: first_person held_pose requires z <= -2.5 (max_z={round(max_z, 4)})"
        )
    az_base = -25.0 if hand == "main_hand" else 25.0
    panels = [
        (f"{hand.upper()} {view.upper()} POV", _orbit_proj(az_base, 12.0)),
        (f"{hand.upper()} SIDE", _orbit_proj(az_base + 90.0, 10.0)),
        (f"{hand.upper()} TOP", _orbit_proj(az_base, 75.0)),
        (f"{hand.upper()} ISO", _orbit_proj(az_base + 45.0, 25.0)),
    ]
    res = _render_view_grid(model, out_path, panels, cols=2, cell=cell, texture=texture)
    from . import vanilla_held_pose as vhp

    res["vanilla_audit"] = vhp.audit_geo(vhp.parse_geo_doc(model), poses, "first" if view == "first_person" else "third")
    res["hand"] = hand
    res["view"] = view
    res["eye_relief_z_max"] = round(max_z, 4)
    return res


def render_anim_strip(
    model: Dict[str, Any],
    anim_doc: Dict[str, Any],
    out_path: Path,
    *,
    anim_name: Optional[str] = None,
    cell: int = 320,
    texture: Optional[Image.Image] = None,
) -> Dict[str, Any]:
    """Render 0%, 25%, 50%, and 75% of an animation cycle onto a single 2x2 key-pose sheet."""
    from .animation_compiler import posed_cube_world_corners

    anims = anim_doc.get("animations") or {}
    if not anims:
        raise ValueError("animation file contains no animations")
    if anim_name is None:
        chosen_name = next(iter(anims))
    elif anim_name in anims:
        chosen_name = anim_name
    else:
        matches = [k for k in anims if k.endswith(f".{anim_name}")]
        if not matches:
            raise ValueError(f"animation {anim_name!r} not found in {list(anims)}")
        chosen_name = matches[0]
    anim_body = anims[chosen_name]
    duration = float(anim_body.get("animation_length") or 1.0)
    geo = geometry_of(model)
    fracs = (0.0, 0.25, 0.5, 0.75)

    frame_cubes: List[Tuple[float, float, List[Tuple[str, Dict[str, Any], Corners]]]] = []
    for frac in fracs:
        t = round(duration * frac, 4)
        rows = [(n, c, pts) for n, c, pts in posed_cube_world_corners(geo, anim_body, t) if pts]
        if not rows:
            raise ValueError("nothing to render: model has no cubes")
        frame_cubes.append((frac, t, rows))

    bone_names = list(dict.fromkeys(n for n, _, _ in frame_cubes[0][2]))
    som_legend = {str(i + 1): bname for i, bname in enumerate(bone_names)}
    som_legend_block = format_som_legend(som_legend)

    proj = VIEWS["ISO (3/4 view)"]
    all_pts = [proj(*p)[:2] for _, _, rows in frame_cubes for _, _, pts in rows for p in pts]
    x0, x1 = min(p[0] for p in all_pts), max(p[0] for p in all_pts)
    y0, y1 = min(p[1] for p in all_pts), max(p[1] for p in all_pts)
    all_aabbs = [aabb_of_corners(pts) for _, _, rows in frame_cubes for _, _, pts in rows]
    ext = {
        "w": max(b[3] for b in all_aabbs) - min(b[0] for b in all_aabbs),
        "h": max(b[4] for b in all_aabbs) - min(b[1] for b in all_aabbs),
        "d": max(b[5] for b in all_aabbs) - min(b[2] for b in all_aabbs),
    }

    font = ImageFont.load_default()
    sheet = Image.new("RGB", (cell * 2, cell * 2), (216, 218, 220))
    d = ImageDraw.Draw(sheet)
    pad, top = 28, 22
    scale = min((cell - 2 * pad) / max(x1 - x0, 1e-6), (cell - 2 * pad - top) / max(y1 - y0, 1e-6))

    for idx, (frac, t, rows) in enumerate(frame_cubes):
        ox, oy = (idx % 2) * cell, (idx // 2) * cell

        def px(sx: float, sy: float) -> Tuple[float, float]:
            return ox + pad + (sx - x0) * scale, oy + pad + top + (sy - y0) * scale

        faces: List[Tuple[float, str, List[Tuple[float, float]], Any]] = []
        for name, cube, pts in rows:
            pcs = [proj(*p) for p in pts]
            for f in FACES:
                depth = sum(pcs[i][2] for i in f) / 4.0
                poly = [px(pcs[i][0], pcs[i][1]) for i in f]
                faces.append((depth, name, poly, (cube, pcs, f)))
        for _, name, poly, (cube, pcs, f) in sorted(faces, key=lambda item: -item[0]):
            done = False
            if texture is not None and "uv" in cube and isinstance(cube["uv"], list):
                face = FACE_NAMES[f]
                sx, sy, sz = (-(-float(v) // 1) for v in cube["size"])
                from .paint import face_rects
                rect = face_rects(int(cube["uv"][0]), int(cube["uv"][1]), int(sx), int(sy), int(sz))[face]
                o, u_, v_ = UV_CORNERS[face]
                done = _textured_face(sheet, texture, rect, px(pcs[o][0], pcs[o][1]), px(pcs[u_][0], pcs[u_][1]),
                                      px(pcs[v_][0], pcs[v_][1]), poly)
                if done:
                    d.polygon(poly, outline=(20, 20, 20))
            if not done:
                d.polygon(poly, fill=_color(name), outline=(20, 20, 20))
        d.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(0, 0, 0))
        d.text((ox + 6, oy + 4), f"[{idx + 1}] {int(frac * 100)}% (t={t:.2f}s)", fill=(0, 0, 0), font=font)
        d.text((ox + 6, oy + cell - 14), f"{chosen_name}  W{ext['w']:g} H{ext['h']:g} D{ext['d']:g}",
               fill=(0, 0, 0), font=font)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return {
        "sheet": out_path.name,
        "mode": "anim_strip",
        "animation": chosen_name,
        "frames": [{"pct": int(f * 100), "t": t} for f, t, _ in frame_cubes],
        "bbox": ext,
        "cubes": len(frame_cubes[0][2]),
        "som_legend": som_legend,
        "som_legend_block": som_legend_block,
    }
