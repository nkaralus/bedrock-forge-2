"""Reference image -> keypoints -> rig proportions (clean-room). Contracts: keypoint_schema, parse_keypoints,
gemma_keypoints. Coordinates are normalised image space: x, y in 0..1 (y down), visibility 0 hidden / 1 occluded / 2 seen."""
from __future__ import annotations

import base64
import json
import re
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

VIEWS = ("front", "side", "top")
BIPED_NAMES = ("head_top", "chin", "shoulder", "hip", "wrist", "foot")
Keypoints = Dict[str, Dict[str, Tuple[float, float, int]]]
Ask = Callable[[Dict[str, str], Sequence[str], str], Tuple[Optional[Dict[str, Any]], str]]


class KeypointError(ValueError):
    pass


def keypoint_schema(names: Sequence[str], views: Sequence[str]) -> Dict[str, Any]:
    """JSON schema: {views: {<view>: {<name>: [x, y, v]}}}; every array has exactly 3 items."""
    if not names or not views:
        raise KeypointError("names and views must both be non-empty")
    trio = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
    return {"type": "object", "required": ["views"], "properties": {"views": {
        "type": "object", "properties": {v: {"type": "object", "properties": {n: trio for n in names}} for v in views}}}}


def parse_keypoints(data: Mapping[str, Any], names: Sequence[str], views: Sequence[str]) -> Keypoints:
    """Keep only known names/views with a well-formed [x, y, v]; clamp x, y into 0..1; v must be 0, 1 or 2.
    Malformed entries are dropped (never guessed), so a missing point surfaces as unresolved downstream."""
    out: Keypoints = {}
    src = data.get("views", data) if isinstance(data, Mapping) else {}
    for view in views:
        raw = src.get(view) if isinstance(src, Mapping) else None
        if not isinstance(raw, Mapping):
            continue
        for name in names:
            t = raw.get(name)
            if not (isinstance(t, (list, tuple)) and len(t) == 3 and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in t)):
                continue
            x, y, v = float(t[0]), float(t[1]), t[2]
            if v not in (0, 1, 2) or v != int(v):
                continue
            out.setdefault(name, {})[view] = (min(1.0, max(0.0, x)), min(1.0, max(0.0, y)), int(v))
    return out


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
        return v if isinstance(v, dict) else None
    except json.JSONDecodeError:
        return None


def gemma_keypoints(views: Mapping[str, str], names: Sequence[str], context: str = "",
                    ask: Optional[Ask] = None) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """Ask the vision model for joint annotations. views maps view -> image path. Returns (parsed or None, raw, sent)."""
    if not views or not names:
        raise KeypointError("gemma_keypoints needs at least one view image and one joint name")
    if ask is None or not callable(ask):
        raise KeypointError("an 'ask' callable is required (use vision_ask)")
    sent = []
    for v, p in views.items():
        if v not in VIEWS or not Path(p).is_file():
            raise KeypointError(f"view {v!r} needs one of {VIEWS} and an existing image file, got {p!r}")
        sent.append(v)
    data, raw = ask(dict(views), list(names), context)
    return data, raw, sent


def vision_ask(base_url: str, timeout: float = 180.0) -> Ask:
    """Ask implementation over an OpenAI-compatible llama-server with an mmproj (Gemma)."""
    def ask(views: Dict[str, str], names: Sequence[str], context: str) -> Tuple[Optional[Dict[str, Any]], str]:
        schema = json.dumps(keypoint_schema(names, list(views)))
        parts: List[Dict[str, Any]] = [{"type": "text", "text": (
            "Annotate joints for a Minecraft-style mob in each reference view. Reply with ONLY JSON matching this "
            f"schema. Every joint is exactly [x, y, visibility]: x,y normalised 0..1 with y down, visibility 2 if clearly seen, 1 occluded, 0 absent. Example: [0.5, 0.1, 2]. Schema: {schema}. Joints: {', '.join(names)}. "
            f"head_top=top of head, chin=bottom of head, shoulder, hip, wrist, foot=ground contact. {context}")}]
        for view, path in views.items():
            img = base64.b64encode(Path(path).read_bytes()).decode()
            parts += [{"type": "text", "text": f"View: {view}"},
                      {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]
        body = {"messages": [{"role": "user", "content": parts}], "temperature": 0, "max_tokens": 1500,
                "response_format": {"type": "json_schema", "json_schema": {"name": "keypoints", "schema": keypoint_schema(names, list(views))}}}
        req = urllib.request.Request(f"{base_url}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = json.loads(r.read())["choices"][0]["message"]["content"]
        return _extract_json(raw), raw
    return ask


def biped_proportions(kps: Keypoints, height_px: float = 32.0) -> Dict[str, float]:
    """Template params for the biped from a seen FRONT view: head, torso, leg and arm scales against the default
    32 px mob (head 8, torso 12, legs 12, arms 12). Every needed point must be seen (v=2); otherwise fail closed."""
    if not (4 <= height_px <= 128):
        raise KeypointError("height_px must be within 4..128")
    need = ("head_top", "chin", "shoulder", "hip", "wrist", "foot")
    y: Dict[str, float] = {}
    for n in need:
        t = kps.get(n, {}).get("front")
        if t is None or t[2] != 2:
            raise KeypointError(f"keypoint {n!r} is not clearly visible in the front view (v=2 required)")
        y[n] = t[1]
    total = y["foot"] - y["head_top"]
    if total <= 0.05 or not (y["head_top"] < y["chin"] < y["hip"] < y["foot"]) or not (y["shoulder"] < y["wrist"]):
        raise KeypointError("keypoints are not in anatomical order (head_top < chin < hip < foot, shoulder < wrist)")
    k = height_px / 32.0

    def scale(frac: float, default_px: float) -> float:
        return round(min(2.5, max(0.4, frac * 32.0 / default_px)), 4)
    return {"scale": round(k, 4),
            "head_scale": scale((y["chin"] - y["head_top"]) / total, 8.0),
            "torso_scale": scale((y["hip"] - y["chin"]) / total, 12.0),
            "leg_scale": scale((y["foot"] - y["hip"]) / total, 12.0),
            "arm_scale": scale((y["wrist"] - y["shoulder"]) / total, 12.0)}


def silhouette_span(path: str, tol: int = 24) -> Tuple[float, float]:
    """(top, bottom) of the subject as 0..1 image fractions: pixels that differ from the corner background colour
    (or are opaque on a transparent image). Used to reject keypoints the vision model hallucinated."""
    from PIL import Image
    with Image.open(path) as im:
        rgba = im.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()
    bg = px[0, 0]
    rows = [y for y in range(h) if any(
        px[x, y][3] > 0 and (bg[3] == 0 or max(abs(px[x, y][i] - bg[i]) for i in range(3)) > tol) for x in range(0, w, max(1, w // 64)))]
    if not rows:
        raise KeypointError("reference image has no subject distinguishable from its background")
    return rows[0] / h, (rows[-1] + 1) / h


def check_against_silhouette(kps: Keypoints, span: Tuple[float, float], tol: float = 0.08) -> None:
    """head_top must sit at the silhouette top and foot at its bottom (front view), within tol of the image height."""
    top, bottom = span
    ht, ft = kps.get("head_top", {}).get("front"), kps.get("foot", {}).get("front")
    if ht is None or ft is None:
        raise KeypointError("head_top and foot are required in the front view")
    if abs(ht[1] - top) > tol or abs(ft[1] - bottom) > tol:
        raise KeypointError(f"keypoints disagree with the image silhouette (head_top {ht[1]:.2f} vs {top:.2f}, "
                            f"foot {ft[1]:.2f} vs {bottom:.2f}); refusing a hallucinated reading")
