"""Lighting & shadow geometry checks for Vibrant Visuals light blocks (SOP.md section 6, "Light fixtures").

Pure, read-only. `check_light_block(block, geo, local_lighting)` returns {"errors": [...], "warnings": [...]}:
- open-lattice fixtures: lanterns, sconces, braziers and cages need hollow, non-full geometry, `light_dampening` 0
  and `ambient_occlusion` 0.0 on every material, so a centre-emitted point_light projects lattice shadows instead
  of being swallowed by a solid core;
- every point_light block (fixture or registered `point_light`) keeps `light_dampening` 0 and avoids full_block;
- anti-bleed: a point_light block whose vanilla `minecraft:light_emission` (base or any permutation) exceeds 11
  floods soft vanilla light over the sharp point-light shadows: warn, recommend 8-11.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

FIXTURE_KEYWORDS = ("lantern", "sconce", "brazier", "cage")
ANTI_BLEED_MAX = 11
RECOMMENDED_EMISSION = (8, 11)
SOLID_CORE_FOOTPRINT = 0.5   # a cube covering >= 50% of the fixture footprint ...
SOLID_CORE_MIN_HEIGHT = 3    # ... at least 3 px tall and 2 px thick in every axis is a solid core

RULES = [
    "Open-lattice fixtures (lantern/sconce/brazier/cage): hollow non-full geometry, light_dampening 0, ambient_occlusion 0.0.",
    f"Anti-bleed: point_light blocks keep minecraft:light_emission <= {ANTI_BLEED_MAX} (recommend {RECOMMENDED_EMISSION[0]}-{RECOMMENDED_EMISSION[1]}).",
    "Never full_block geometry on a light block: it occludes its own point light.",
]


def _block_body(block: Dict[str, Any]) -> Dict[str, Any]:
    return block.get("minecraft:block", block)


def _component_sets(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [body.get("components", {})] + [p.get("components", {}) for p in body.get("permutations", [])]


def _emissions(comps: Iterable[Dict[str, Any]]) -> List[float]:
    out = []
    for c in comps:
        v = c.get("minecraft:light_emission")
        if isinstance(v, (int, float)):
            out.append(v)
    return out


def is_fixture(identifier: str, geometry_id: str = "") -> bool:
    text = f"{identifier} {geometry_id}".lower()
    return any(k in text for k in FIXTURE_KEYWORDS)


def _ao_values(comps: Iterable[Dict[str, Any]]) -> List[Any]:
    vals = []
    for c in comps:
        for inst in (c.get("minecraft:material_instances") or {}).values():
            if isinstance(inst, dict):
                vals.append(inst.get("ambient_occlusion", True))  # absent = engine default (on)
    return vals


def solid_core_cubes(geo: Dict[str, Any]) -> List[str]:
    """Cubes that fill the fixture's footprint like a solid glass body (block light rays from the centre)."""
    g = geo["minecraft:geometry"][0] if "minecraft:geometry" in geo else geo
    cubes = [(b.get("name", "?"), c) for b in g.get("bones", []) for c in b.get("cubes", []) or []]
    if not cubes:
        return []
    xs0 = min(c["origin"][0] for _, c in cubes)
    xs1 = max(c["origin"][0] + c["size"][0] for _, c in cubes)
    zs0 = min(c["origin"][2] for _, c in cubes)
    zs1 = max(c["origin"][2] + c["size"][2] for _, c in cubes)
    footprint = max(1e-9, (xs1 - xs0) * (zs1 - zs0))
    bad = []
    for i, (bone, c) in enumerate(cubes):
        sx, sy, sz = c["size"]
        if min(sx, sz) >= 2 and sy >= SOLID_CORE_MIN_HEIGHT and (sx * sz) / footprint >= SOLID_CORE_FOOTPRINT:
            bad.append(f"{bone}[{i}] {sx}x{sy}x{sz}")
    return bad


def check_light_block(block: Dict[str, Any], geo: Optional[Dict[str, Any]] = None,
                      local_lighting: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    body = _block_body(block)
    ident = body.get("description", {}).get("identifier", "?")
    comps = _component_sets(body)
    geo_ids = [c.get("minecraft:geometry") for c in comps if isinstance(c.get("minecraft:geometry"), str)]
    entries = (local_lighting or {}).get("minecraft:local_light_settings", {})
    point = entries.get(ident, {}).get("light_type") == "point_light"
    fixture = is_fixture(ident, " ".join(geo_ids))
    if not (point or fixture):
        return {"errors": errors, "warnings": warnings}

    if any(g.startswith("minecraft:geometry.full_block") for g in geo_ids):
        errors.append(f"{ident}: full_block geometry occludes its own point light; use hollow custom geometry")
    if body.get("components", {}).get("minecraft:light_dampening") != 0:
        errors.append(f"{ident}: minecraft:light_dampening must be 0 on a light block")
    emissions = _emissions(comps)
    if point and emissions and max(emissions) > ANTI_BLEED_MAX:
        warnings.append(f"{ident}: light_emission {max(emissions)} > {ANTI_BLEED_MAX} washes out point-light shadows "
                        f"(anti-bleed); use {RECOMMENDED_EMISSION[0]}-{RECOMMENDED_EMISSION[1]}")
    if fixture:
        ao = _ao_values(comps)
        if not ao or any(v not in (0, 0.0, False) for v in ao):
            errors.append(f"{ident}: open-lattice fixture needs ambient_occlusion 0.0 on every material instance")
        if geo is not None:
            for cube in solid_core_cubes(geo):
                errors.append(f"{ident}: solid core cube {cube} blocks the centre-emitted point light; hollow it into a lattice")
    return {"errors": errors, "warnings": warnings}
