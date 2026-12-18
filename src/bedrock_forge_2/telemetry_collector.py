"""Ingest in-game telemetry (Bedrock ContentLog lines or world dynamic-property dumps) and normalise it into frames
for the engine-telemetry-bus (10.2.2.0/24, node %TelemetryCollector).

Bedrock scripts cannot open sockets, so an in-game controller writes one line per sample:
    [Scripting] FORGE_TEL {"v":1,"kind":"tick","tick":1200,"ms":3.4,"entities":57}
or stores the same JSON objects (array) in a world dynamic property that the player copies to a file.
Kinds: tick (ms, entities), ai_state (entity, from, to), friction (player, signal, value). Unknown or malformed
records are counted and dropped, never guessed."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SUBNET = "10.2.2.0/24"
NODE = "%TelemetryCollector"
MARK = "FORGE_TEL"
MARKERS = ("[FORGE_TELEMETRY]", "FORGE_TEL")
KINDS = ("tick", "ai_state", "friction", "banner", "log")
LOG_LEVELS = ("debug", "info", "warn", "error")
_VERSION = re.compile(r"[0-9]{1,4}[.][0-9]{1,4}[.][0-9]{1,4}")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
FRICTION_SIGNALS = ("death", "stuck", "rubber_band", "ui_cancel", "damage_taken", "lag_report")
MAX_FRAMES = 20000
_ID = re.compile(r"[a-z][a-z0-9_:.-]{0,63}")
_BUCKET_RE = re.compile(r"[a-z0-9_:,.-]{1,32}")

TELEMETRY_REPORTER_JS = """// @minecraft/server 2.x stable telemetry reporter (stable APIs only, zero player names/UUIDs)
import { system, world } from "@minecraft/server";

const BASE_INTERVAL_TICKS = 20;
const MAX_INTERVAL_TICKS = 160;
const NOMINAL_TICK_MS = 50.0;
const WALL_TICK_LAG_MS = 55.0;
const SCRIPT_WARN_MS = 5.0;

let intervalTicks = BASE_INTERVAL_TICKS;
let lastTick = system.currentTick;
let lastWallMs = Date.now();
const lastPosByIdx = [];

function emit(payload) {
  console.warn("[FORGE_TELEMETRY]" + JSON.stringify(payload));
}

function sample() {
  const tStart = Date.now();
  const nowTick = system.currentTick;
  const dtTicks = Math.max(1, nowTick - lastTick);
  const wallTickMs = Number(((tStart - lastWallMs) / dtTicks).toFixed(2));
  lastTick = nowTick;
  lastWallMs = tStart;

  const overworld = world.getDimension("overworld");
  const entities = overworld.getEntities().length;
  const players = world.getAllPlayers();
  let stuckSignals = 0;

  for (let i = 0; i < players.length; i++) {
    const p = players[i];
    const loc = p.location;
    const vel = p.getVelocity();
    const speed = Math.hypot(vel.x, vel.y, vel.z);
    const prev = lastPosByIdx[i];
    if (prev && speed > 0.05) {
      const moved = Math.hypot(loc.x - prev.x, loc.y - prev.y, loc.z - prev.z);
      if (moved < 0.01) stuckSignals += 1;
    }
    lastPosByIdx[i] = { x: loc.x, y: loc.y, z: loc.z };
  }

  const scriptMs = Number((Date.now() - tStart).toFixed(2));
  emit({
    v: 1,
    kind: "tick",
    tick: nowTick,
    ms: scriptMs,
    script_ms: scriptMs,
    wall_tick_ms: wallTickMs,
    entities,
    players: players.length,
  });
  if (stuckSignals > 0) {
    emit({ v: 1, kind: "friction", tick: nowTick, signal: "stuck", value: stuckSignals });
  }

  intervalTicks = (wallTickMs > WALL_TICK_LAG_MS || scriptMs > SCRIPT_WARN_MS)
    ? Math.min(MAX_INTERVAL_TICKS, intervalTicks * 2)
    : BASE_INTERVAL_TICKS;
  system.runTimeout(sample, intervalTicks);
}

system.runTimeout(sample, BASE_INTERVAL_TICKS);
"""


def render_telemetry_reporter_js() -> str:
    return TELEMETRY_REPORTER_JS


class TelemetryError(ValueError):
    pass


def _num(v: Any, lo: float, hi: float) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        return None
    return float(v)


def normalize(rec: Any) -> Optional[Dict[str, Any]]:
    """One raw record -> a frame body, or None when it is malformed."""
    if not isinstance(rec, dict) or rec.get("v", 1) != 1 or rec.get("kind") not in KINDS:
        return None
    tick = rec.get("tick")
    if isinstance(tick, bool) or not isinstance(tick, int) or not 0 <= tick <= 2 ** 40:
        return None
    kind = rec["kind"]
    if kind == "tick":
        raw_ms = rec.get("ms") if "ms" in rec else (rec.get("script_ms") if "script_ms" in rec else rec.get("tick_ms"))
        ms, ent = _num(raw_ms, 0, 10_000), rec.get("entities", 0)
        if ms is None or isinstance(ent, bool) or not isinstance(ent, int) or not 0 <= ent <= 1_000_000:
            return None
        body: Dict[str, Any] = {"ms": ms, "entities": ent}
        if "script_ms" in rec:
            sms = _num(rec["script_ms"], 0, 10_000)
            if sms is None:
                return None
            body["script_ms"] = sms
        if "wall_tick_ms" in rec:
            wms = _num(rec["wall_tick_ms"], 0, 100_000)
            if wms is None:
                return None
            body["wall_tick_ms"] = wms
        elif "script_ms" not in rec:
            # legacy FORGE_TEL emitter (pre wall/script split): `ms` was the observed wall-clock ms per tick
            body["wall_tick_ms"] = ms
        if "players" in rec:
            pl = rec["players"]
            if isinstance(pl, bool) or not isinstance(pl, int) or not 0 <= pl <= 10_000:
                return None
            body["players"] = pl
    elif kind == "ai_state":
        ent, a, b = rec.get("entity"), rec.get("from"), rec.get("to")
        if not all(isinstance(x, str) and _ID.fullmatch(x) for x in (ent, a, b)):
            return None
        body = {"entity": ent, "from": a, "to": b}
    elif kind == "banner":
        pack, ver, uid, api = rec.get("pack"), rec.get("version"), rec.get("uuid"), rec.get("api", "")
        if not (isinstance(pack, str) and 1 <= len(pack) <= 64 and isinstance(ver, str) and _VERSION.fullmatch(ver)
                and isinstance(uid, str) and _UUID.fullmatch(uid) and isinstance(api, str) and len(api) <= 16):
            return None
        body = {"pack": pack, "version": ver, "uuid": uid, "api": api}
    elif kind == "log":
        tag, lvl = rec.get("tag"), rec.get("level")
        if not (isinstance(tag, str) and _ID.fullmatch(tag) and lvl in LOG_LEVELS):
            return None
        data = rec.get("data")
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True) if data is not None else "null"
        body = {"tag": tag, "level": lvl, "data": text[:400]}
    else:
        sig, val = rec.get("signal"), _num(rec.get("value", 1), -1e9, 1e9)
        if sig not in FRICTION_SIGNALS or val is None:
            return None
        # Never store UUIDs or raw player_name PII; strip `player` on [FORGE_TELEMETRY] frames
        body = {"signal": sig, "value": val}
        bucket = rec.get("bucket")
        if isinstance(bucket, str) and _BUCKET_RE.fullmatch(bucket):
            body["bucket"] = bucket
        if not rec.get("_no_pii") and isinstance(rec.get("player"), str) and _ID.fullmatch(rec["player"]):
            body["player"] = rec["player"]
    return {"kind": kind, "tick": tick, **body}


def parse_records(text: str) -> Tuple[List[Dict[str, Any]], int]:
    """(raw records, rejected line count). Accepts ContentLog lines containing FORGE_TEL, bare JSON lines, or one JSON array."""
    recs: List[Any] = []
    bad = 0
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            arr = json.loads(stripped)
            return [r for r in arr if isinstance(r, dict)], sum(1 for r in arr if not isinstance(r, dict))
        except json.JSONDecodeError:
            pass
    for line in text.splitlines():
        matched_marker = next((m for m in MARKERS if m in line), None)
        if matched_marker is not None:
            line = line.split(matched_marker, 1)[1]
        elif not line.lstrip().startswith("{"):
            continue
        i = line.find("{")
        if i < 0:
            bad += 1
            continue
        try:
            obj = json.loads(line[i:])
            if matched_marker == "[FORGE_TELEMETRY]" and isinstance(obj, dict):
                obj["_no_pii"] = True
            recs.append(obj)
        except json.JSONDecodeError:
            bad += 1
    return recs, bad


def ingest(text: str, max_frames: int = MAX_FRAMES) -> Dict[str, Any]:
    recs, bad = parse_records(text)
    frames, dropped = [], bad
    for r in recs[:max_frames]:
        f = normalize(r)
        if f is None:
            dropped += 1
        else:
            frames.append(f)
    if len(recs) > max_frames:
        dropped += len(recs) - max_frames
    frames.sort(key=lambda f: (f["tick"], f["kind"]))
    return {"frames": frames, "dropped": dropped}


def to_bus_frames(frames: Sequence[Dict[str, Any]], start: int = 0x4000) -> List[Dict[str, Any]]:
    """Publish normalised frames on the engine-telemetry-bus: each line is {frame, payload} where `frame` is a task
    frame accepted by MuleValidator (op telemetry_frame, target %TelemetryCollector) and `payload` is the sample."""
    from .bus import Bus
    template = Bus().frame("telemetry_frame", NODE).block
    return [{"frame": {**template, "frame_id": f"0x{(start + n) & 0xFFFF:04x}"}, "payload": f} for n, f in enumerate(frames)]


def dumps_jsonl(frames: Sequence[Dict[str, Any]]) -> str:
    return "".join(json.dumps(b, separators=(",", ":"), ensure_ascii=True) + "\n" for b in to_bus_frames(frames))


def loads_jsonl(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if line.strip():
            d = json.loads(line)
            fr = d.get("frame") or {}
            if fr.get("subnet") != SUBNET or fr.get("target") != NODE or not isinstance(d.get("payload"), dict):
                raise TelemetryError("not an engine-telemetry-bus frame for %TelemetryCollector")
            out.append(d["payload"])
    return out


def _pct(vals: Sequence[float], q: float) -> float:
    s = sorted(vals)
    return round(s[min(len(s) - 1, math.ceil(q * len(s)) - 1)], 4) if s else 0.0


def summarize(frames: Sequence[Dict[str, Any]], budget_ms: float = 5.0) -> Dict[str, Any]:
    """Exact statistics computed in code (DeepSeek only reads these numbers, it never derives them)."""
    ticks = [f for f in frames if f["kind"] == "tick"]
    ms = [f["ms"] for f in ticks]
    out: Dict[str, Any] = {"frames": len(frames), "tick_samples": len(ticks), "budget_ms": budget_ms}
    for key in ("wall_tick_ms", "script_ms"):   # None (not 0) when no frame carries the field
        vals = [f[key] for f in ticks if key in f]
        out[key] = ({"mean": round(sum(vals) / len(vals), 4), "p95": _pct(vals, 0.95), "max": max(vals), "samples": len(vals)}
                    if vals else None)
    if ticks:
        peak = max(ticks, key=lambda f: f["ms"])
        over = [f for f in ticks if f["ms"] > budget_ms]
        out["tick_ms"] = {"mean": round(sum(ms) / len(ms), 4), "p50": _pct(ms, 0.5), "p95": _pct(ms, 0.95), "p99": _pct(ms, 0.99),
                          "max": peak["ms"], "max_at_tick": peak["tick"], "over_budget": len(over),
                          "over_budget_ratio": round(len(over) / len(ticks), 4)}
        ents = [f["entities"] for f in ticks]
        out["entities"] = {"mean": round(sum(ents) / len(ents), 2), "max": max(ents)}
        if len(ticks) > 2 and len(set(ents)) > 1:   # Pearson correlation of cost with entity count
            mx, my = sum(ents) / len(ents), sum(ms) / len(ms)
            sx = math.sqrt(sum((e - mx) ** 2 for e in ents))
            sy = math.sqrt(sum((m - my) ** 2 for m in ms))
            out["entities"]["ms_correlation"] = round(sum((e - mx) * (m - my) for e, m in zip(ents, ms)) / (sx * sy), 4) if sx and sy else 0.0
            out["ms_per_entity"] = round(sum(ms) / max(1, sum(ents)), 6)
    trans = Counter((f["entity"], f["from"], f["to"]) for f in frames if f["kind"] == "ai_state")
    out["ai_transitions"] = [{"entity": e, "from": a, "to": b, "count": n} for (e, a, b), n in trans.most_common(8)]
    flips: Dict[str, int] = defaultdict(int)   # A->B then B->A pairs: a thrashing AI state machine
    for (e, a, b), n in trans.items():
        if (e, b, a) in trans and a < b:
            flips[e] += min(n, trans[(e, b, a)])
    out["ai_thrash"] = [{"entity": e, "flips": n} for e, n in sorted(flips.items(), key=lambda kv: -kv[1])[:5]]
    fr = Counter(f["signal"] for f in frames if f["kind"] == "friction")
    out["friction"] = dict(fr.most_common())
    out["friction_metrics"] = summarize_friction(frames)
    out["banners"] = [{"pack": f["pack"], "version": f["version"], "uuid": f["uuid"], "api": f["api"]} for f in frames if f["kind"] == "banner"]
    out["logs"] = dict(Counter(f"{f['tag']}:{f['level']}" for f in frames if f["kind"] == "log").most_common())
    return out


def summarize_friction(frames: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate the 3 Phase 3.5 privacy-safe friction metrics (zero player names/IDs stored)."""
    death_buckets: Counter[str] = Counter()
    total_deaths = 0
    stuck_vals: List[float] = []
    ui_vals: List[float] = []

    for f in frames:
        if f.get("kind") != "friction":
            continue
        sig = f.get("signal")
        val = float(f.get("value", 1.0))
        if sig == "death":
            total_deaths += 1
            b = f.get("bucket")
            if isinstance(b, str) and _BUCKET_RE.fullmatch(b):
                death_buckets[b] += 1
        elif sig == "stuck":
            stuck_vals.append(val)
        elif sig == "ui_cancel":
            ui_vals.append(val)

    repeated = [
        {"bucket": b, "count": n}
        for b, n in death_buckets.most_common()
        if n >= 2
    ]
    return {
        "death_hotspots": {
            "total_deaths": total_deaths,
            "repeated_buckets": repeated,
        },
        "stuck_duration": {
            "events": len(stuck_vals),
            "total": round(sum(stuck_vals), 4),
            "max": round(max(stuck_vals), 4) if stuck_vals else 0.0,
        },
        "ui_abandonment": {
            "events": len(ui_vals),
            "total": round(sum(ui_vals), 4),
        },
    }
