"""Donor-parity gate: a project's `parity.json` ledger proves that features ported from a working donor were not silently dropped or
left as placeholder geometry. Pure CPU, no model calls. `audit(root)` returns problem strings (empty = clean); package_pack refuses on any.

parity.json:
  {"version": 1, "donor": "free text",
   "features": [{"id", "donor": "path:line", "status": "PORTED|OMITTED_WITH_REASON|DEFERRED", "reason"?, "target": "rel/path::symbol", "proof": "tests/x.test.mjs::name or a --check command"}],
   "shapes":   [{"geo": "RP/models/entity/x.geo.json", "min_geometries": 82, "min_cubes": 288}],
   "kits":     [{"id", "plan": "blueprints/corvette.json", "donor_blocks": 1697}],
   "rig_entities": ["BP/entities/airship_part.json", ...]}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

PARITY_FILE = "parity.json"
STATUSES = ("PORTED", "OMITTED_WITH_REASON", "DEFERRED")
STUB_CUBES = 6          # a geometry with this many cubes or fewer is a stub when the ledger expects more shapes
# components that make an inanimate rig entity walk, climb, steer itself or get shoved around
RIG_BANNED = ("minecraft:movement", "minecraft:movement.basic", "minecraft:navigation.walk", "minecraft:navigation.fly", "minecraft:can_climb",
              "minecraft:jump.static", "minecraft:behavior.random_stroll", "minecraft:behavior.float")


def _load(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _geo_stats(p: Path) -> Dict[str, int]:
    doc = _load(p)
    geos = doc.get("minecraft:geometry") or []
    cubes = sum(len(b.get("cubes") or []) for g in geos for b in g.get("bones") or [])
    return {"geometries": len(geos), "cubes": cubes, "max_geo_cubes": max((sum(len(b.get("cubes") or []) for b in g.get("bones") or []) for g in geos), default=0)}


def _entity_components(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    ent = doc.get("minecraft:entity") or {}
    out = [ent.get("components") or {}]
    out += [g for g in (ent.get("component_groups") or {}).values() if isinstance(g, dict)]
    return out


def audit(root: Path) -> List[str]:
    root = Path(root)
    p = root / PARITY_FILE
    if not p.is_file():
        return []
    try:
        led = _load(p)
    except ValueError as e:
        return [f"parity: {PARITY_FILE} is not valid JSON ({e})"]
    errs: List[str] = []
    feats = led.get("features")
    if not isinstance(feats, list) or not feats:
        errs.append("parity: features is empty; list every donor feature as PORTED, OMITTED_WITH_REASON or DEFERRED")
        feats = []
    seen = set()
    for f in feats:
        fid = str(f.get("id", "?")) if isinstance(f, dict) else "?"
        if not isinstance(f, dict) or fid == "?" or fid in seen:
            errs.append(f"parity: feature {fid!r} is missing an id or duplicated")
            continue
        seen.add(fid)
        st = f.get("status")
        if st not in STATUSES:
            errs.append(f"parity: {fid}: status must be one of {STATUSES}, got {st!r}")
            continue
        if not str(f.get("donor") or "").strip():
            errs.append(f"parity: {fid}: donor file:line is required")
        if st in ("OMITTED_WITH_REASON", "DEFERRED"):
            if not str(f.get("reason") or "").strip():
                errs.append(f"parity: {fid}: {st} needs a reason")
            continue
        tgt = str(f.get("target") or "")
        path, _, sym = tgt.partition("::")
        tp = root / path
        if not path or not tp.is_file():
            errs.append(f"parity: {fid}: PORTED but target file {path!r} does not exist")
        elif sym and sym not in tp.read_text(encoding="utf-8", errors="replace"):
            errs.append(f"parity: {fid}: PORTED but symbol {sym!r} is not in {path} (dropped or renamed)")
        if not str(f.get("proof") or "").strip():
            errs.append(f"parity: {fid}: PORTED needs a proof (test name or --check guard)")
    for s in led.get("shapes") or []:
        geo = root / str(s.get("geo", ""))
        if not geo.is_file():
            errs.append(f"parity: shapes: {s.get('geo')!r} does not exist")
            continue
        st = _geo_stats(geo)
        need_g, need_c = int(s.get("min_geometries", 1)), int(s.get("min_cubes", 0))
        if st["geometries"] < need_g or st["cubes"] < need_c:
            stub = " (stub geometry)" if need_g > 1 and st["max_geo_cubes"] <= STUB_CUBES else ""
            errs.append(f"parity: {s['geo']} has {st['geometries']} geometries / {st['cubes']} cubes, donor expects >= {need_g} / {need_c}{stub}")
    for k in led.get("kits") or []:
        plan = root / str(k.get("plan", ""))
        if not plan.is_file():
            errs.append(f"parity: kit {k.get('id')!r}: plan {k.get('plan')!r} does not exist")
            continue
        doc = _load(plan)
        n = len(doc.get("blocks") or []) if isinstance(doc, dict) else 0
        if n < int(k.get("donor_blocks", 0)):
            errs.append(f"parity: kit {k.get('id')!r} places {n} blocks, donor plan has {k.get('donor_blocks')}")
    for rel in led.get("rig_entities") or []:
        ep = root / str(rel)
        if not ep.is_file():
            errs.append(f"parity: rig entity {rel!r} does not exist")
            continue
        doc = _load(ep)
        for comps in _entity_components(doc):
            for name in RIG_BANNED:
                if name in comps:
                    errs.append(f"parity: rig entity {rel} still carries template component {name}")
            if (comps.get("minecraft:pushable") or {}).get("is_pushable") is True:
                errs.append(f"parity: rig entity {rel} is pushable (parts would bump each other)")
            if (comps.get("minecraft:physics") or {}).get("has_collision") is True:
                errs.append(f"parity: rig entity {rel} has_collision is true (parts would bump the pilot and each other)")
        comps0 = _entity_components(doc)[0]
        if "minecraft:damage_sensor" not in comps0:
            errs.append(f"parity: rig entity {rel} has no damage_sensor (it can be damaged / shows damage)")
    return errs


def status(root: Path) -> Dict[str, Any]:
    root = Path(root)
    p = root / PARITY_FILE
    if not p.is_file():
        return {"present": False, "problems": [], "counts": {}}
    led = _load(p)
    counts: Dict[str, int] = {}
    for f in led.get("features") or []:
        counts[str(f.get("status"))] = counts.get(str(f.get("status")), 0) + 1
    probs = audit(root)
    return {"present": True, "problems": probs, "counts": counts, "features": [{"id": f.get("id"), "status": f.get("status"), "donor": f.get("donor")} for f in led.get("features") or []]}
