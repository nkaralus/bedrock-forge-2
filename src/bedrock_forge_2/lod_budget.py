"""Adaptive tick budgeting and LOD tier selection (clean-room from approved RAG 2 cards `tick_budget`, `tier_for`).

Pure functions: no I/O. A job of `total_ops` operations is spread over ticks so that it never uses more than `share`
of a tick (default 25% of 50 ms), and a viewer's LOD tier switches with hysteresis so it does not flicker at a boundary."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence


class BudgetError(ValueError):
    pass


def tick_budget(total_ops: int, per_tick: Optional[int] = None, tick_ms: float = 50.0, share: float = 0.25,
                ms_per_op: float = 0.05) -> Dict[str, Any]:
    """ops_per_tick is at least 1 and never above the cap tick_ms * share / ms_per_op; ticks is rounded up.
    `ok` is False when an explicit per_tick would exceed the cap (the caller asked for more than the budget allows)."""
    if isinstance(total_ops, bool) or not isinstance(total_ops, int) or total_ops < 0:
        raise BudgetError("total_ops must be an integer >= 0")
    if not (tick_ms > 0 and math.isfinite(tick_ms)):
        raise BudgetError("tick_ms must be > 0")
    if not (0 < share <= 1):
        raise BudgetError("share must be within (0, 1]")
    if not (ms_per_op > 0 and math.isfinite(ms_per_op)):   # the card's division-by-zero trap
        raise BudgetError("ms_per_op must be > 0")
    cap = max(1, int(tick_ms * share / ms_per_op))
    if per_tick is not None:
        if isinstance(per_tick, bool) or not isinstance(per_tick, int) or per_tick < 1:
            raise BudgetError("per_tick must be an integer >= 1")
        ops = per_tick
    else:
        ops = cap
    ticks = math.ceil(total_ops / ops) if total_ops else 0
    ms_tick = round(min(ops, total_ops) * ms_per_op, 6) if total_ops else 0.0
    return {"ops_per_tick": ops, "cap_ops_per_tick": cap, "ticks": ticks, "seconds": round(ticks * tick_ms / 1000.0, 6),
            "ms_per_tick": ms_tick, "ok": ops <= cap}


def tier_for(dist: float, current: int, tiers: Sequence[Dict[str, Any]], hysteresis: float = 0.0) -> int:
    """Tiers are {tier: int, max_distance: number}; the nearest band whose max_distance >= dist wins (the coarsest tier
    when beyond all). A viewer already in `current` keeps it while dist is within that band widened by `hysteresis`.
    current=-1 means nothing placed yet."""
    if not tiers:
        raise BudgetError("tiers must be non-empty")
    if isinstance(current, bool) or not isinstance(current, int):
        raise BudgetError("current must be an integer (-1 = nothing placed)")
    if not (isinstance(hysteresis, (int, float)) and hysteresis >= 0):
        raise BudgetError("hysteresis must be >= 0")
    if not (isinstance(dist, (int, float)) and dist >= 0 and math.isfinite(dist)):
        raise BudgetError("dist must be a finite number >= 0")
    rows = []
    for t in tiers:
        if not isinstance(t, dict) or "tier" not in t or "max_distance" not in t:
            raise BudgetError("each tier needs 'tier' and 'max_distance'")
        rows.append((float(t["max_distance"]), int(t["tier"])))
    rows.sort()
    prev = 0.0
    bands = {}
    for hi, tier in rows:
        bands[tier] = (prev, hi)
        prev = hi
    if current in bands:
        lo, hi = bands[current]
        if lo - hysteresis <= dist <= hi + hysteresis:
            return current
    for hi, tier in rows:
        if dist <= hi:
            return tier
    return rows[-1][1]


DEFAULT_TIERS = ({"tier": 0, "max_distance": 16}, {"tier": 1, "max_distance": 48}, {"tier": 2, "max_distance": 128})


def plan(spec: Dict[str, Any], rig_ops: Optional[int] = None) -> Dict[str, Any]:
    """Combine both cards for a studio op: a tick budget plus optional tier decisions for sample viewer distances."""
    total = spec.get("total_ops", rig_ops)
    if total is None:
        raise BudgetError("budget_lod needs total_ops or a rig to count cubes from")
    out: Dict[str, Any] = {"budget": tick_budget(int(total), spec.get("per_tick"), float(spec.get("tick_ms", 50.0)),
                                                 float(spec.get("share", 0.25)), float(spec.get("ms_per_op", 0.05)))}
    tiers = spec.get("tiers") or list(DEFAULT_TIERS)
    hyst = float(spec.get("hysteresis", 2.0))
    cur = int(spec.get("current", -1))
    dists = spec.get("distances") or []
    decisions = []
    for d in dists:
        cur = tier_for(float(d), cur, tiers, hyst)
        decisions.append({"distance": float(d), "tier": cur})
    out["tiers"] = decisions
    if "measured_tick_ms" in spec:   # telemetry feedback: shrink the share until the measured cost fits the target
        measured = float(spec["measured_tick_ms"])
        target = float(spec.get("target_tick_ms", 5.0))
        base_share = float(spec.get("share", 0.25))
        scale = min(1.0, target / measured) if measured > 0 else 1.0
        out["adaptive"] = {"measured_tick_ms": measured, "target_tick_ms": target,
                           "recommended_share": round(max(0.01, base_share * scale), 4)}
    return out
