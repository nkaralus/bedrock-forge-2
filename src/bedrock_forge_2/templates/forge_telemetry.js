// forge_telemetry.js - Forge in-game telemetry emitter (stable @minecraft/server only, no other dependencies).
//
// Writes one `FORGE_TEL {json}` line per sample to the ContentLog. Pull the log into the project, then run
// studio_build op=collect_telemetry with {"source": "<that file>", "budget_ms": 55}.
//
//   tick      {v,kind,tick,ms,wall_tick_ms,script_ms,entities,players}  every `intervalTicks`; ms = wall_tick_ms = observed
//             wall-clock ms per game tick (50 = nominal); script_ms = time this sample itself spent in script
//   ai_state  {v,kind,tick,entity,from,to}       when your AI code calls reportAiState(entity, state) and the state changed
//   friction  {v,kind,tick,signal,value,player}  player death, damage_taken, lag_report, or reportFriction(...)
//   banner    {v,kind,tick,pack,version,uuid,api}  ONE line at world load (announce(BUILD) from the generated forge_build_info.js);
//             proves which pack/version/UUID/declared script API the game actually loaded (Minecraft may promote the API, see "promoted" lines)
//   log       {v,kind,tick,tag,level,data}  log(tag, level, data): load / action / error lines from your own scripts.
//             level debug|info|warn|error; debug is OFF unless startForgeTelemetry({debug:true}); info/warn are capped per second, error never is
//
// Frame-rate safety: one sample per interval (default 100 ticks = 5 s), events are queued and flushed at most
// `maxLinesPerFlush` per interval, the queue is capped, and nothing runs on a per-tick handler.
import { world, system } from "@minecraft/server";

const DEFAULTS = {
  intervalTicks: 100,       // sample period; clamped to >= 20
  maxLinesPerFlush: 24,     // cap on log lines per interval (tick sample + queued events)
  maxQueue: 200,            // cap on queued events; the oldest are dropped first
  countEntities: true,      // false skips the entity census (cheapest mode)
  lagThresholdMs: 75,       // observed ms/tick above this also emits friction lag_report
  damageCooldownTicks: 40,  // at most one damage_taken line per player per this many ticks
  maxLogPerSecond: 20,      // cap on log() info/warn lines per 20 ticks (errors are never suppressed)
  debug: false,             // true lets log(tag, "debug", ...) through
  emitTick: true,           // false suppresses ONLY the periodic `tick` frame (e.g. when telemetry_reporter.js is the tick emitter);
                            // death / damage_taken / lag_report / ai_state events and emitHeartbeat() keep working
};

const SIGNALS = ["death", "stuck", "rubber_band", "ui_cancel", "damage_taken", "lag_report"];
const DIMENSIONS = ["overworld", "nether", "the_end"];

let cfg = { ...DEFAULTS };
let started = false;
let lastSampleTick = 0;
let lastSampleMs = 0;
let dropped = 0;
const queue = [];
const aiStates = new Map();
const lastDamage = new Map();
const LOG_LEVELS = ["debug", "info", "warn", "error"];
let bannerSent = false;
let logWindowStart = 0;
let logCount = 0;
let logSuppressed = 0;

function ident(value, fallback) {
  // The collector accepts ^[a-z][a-z0-9_:.-]{0,63}$ for entity, state and player ids.
  let s = String(value === undefined || value === null ? "" : value).toLowerCase().replace(/[^a-z0-9_:.-]/g, "_").slice(0, 63);
  if (!/^[a-z]/.test(s)) s = (fallback || "x") + "_" + s;
  return s.slice(0, 64);
}

function emit(rec) {
  console.warn("FORGE_TEL " + JSON.stringify({ v: 1, ...rec }));
}

function enqueue(rec) {
  if (queue.length >= cfg.maxQueue) {
    queue.shift();
    dropped += 1;
  }
  queue.push(rec);
}

function clip(value, max) {
  return String(value === undefined || value === null ? "" : value).slice(0, max);
}

/** Print the startup banner once. Safe in @minecraft/server 2.x: it relies on the 2.x world-load event only; it fires on worldLoad and, if that
 *  event never arrives (older engine, or the log attached late), a one-shot 20-tick fallback sends it instead. */
export function announce(info) {
  const send = () => {
    if (bannerSent) return;
    bannerSent = true;
    emit({ kind: "banner", tick: system.currentTick, pack: clip(info && info.pack, 64), version: clip(info && info.version, 16),
           uuid: clip(info && info.uuid, 36), api: clip(info && info.api, 16) });
  };
  const onLoad = world.afterEvents && world.afterEvents.worldLoad;
  if (onLoad && typeof onLoad.subscribe === "function") onLoad.subscribe(send);
  system.runTimeout(send, 20);
}

/** Log a load / action / error line to the Content Log: log("capture", "info", {blocks: 12}). Returns true when written. */
export function log(tag, level, data) {
  const lvl = LOG_LEVELS.includes(level) ? level : "info";
  if (lvl === "debug" && !cfg.debug) return false;
  const tick = system.currentTick;
  if (tick - logWindowStart >= 20) { logWindowStart = tick; logCount = 0; }
  if (lvl !== "error") {
    if (logCount >= cfg.maxLogPerSecond) { logSuppressed += 1; return false; }
    logCount += 1;
  }
  let body = null;
  try {
    const text = JSON.stringify(data === undefined ? null : data);
    body = text.length > 400 ? { truncated: true, preview: text.slice(0, 200) } : JSON.parse(text);
  } catch (e) {
    body = { unserializable: true };
  }
  emit({ kind: "log", tick, tag: ident(tag, "t"), level: lvl, data: body });
  return true;
}

/** Record a friction signal (death, stuck, rubber_band, ui_cancel, damage_taken, lag_report). */
export function reportFriction(signal, player, value) {
  if (!SIGNALS.includes(signal)) return;
  const rec = { kind: "friction", tick: system.currentTick, signal, value: typeof value === "number" && isFinite(value) ? value : 1 };
  if (player) rec.player = ident(typeof player === "string" ? player : player.name, "p");
  enqueue(rec);
}

/** Record an AI state; only a change from the previous state of that entity is logged (a "flip"). */
export function reportAiState(entity, state) {
  const id = entity.id !== undefined ? entity.id : String(entity.typeId);
  const to = ident(state, "s");
  const from = aiStates.get(id);
  aiStates.set(id, to);
  if (entity.setProperty && typeof entity.typeId === "string") {
    const colon = entity.typeId.indexOf(":");
    const ns = colon > 0 ? entity.typeId.slice(0, colon) : "forge";
    try {
      entity.setProperty(`${ns}:state`, to);
    } catch (e) {
      // entity may not have the property registered
    }
  }
  if (from === undefined || from === to) return;
  enqueue({ kind: "ai_state", tick: system.currentTick, entity: ident(entity.typeId, "e"), from, to });
}

function countEntities() {
  let n = 0;
  for (const d of DIMENSIONS) {
    try {
      n += world.getDimension(d).getEntities().length;
    } catch (e) {
      // dimension not loaded
    }
  }
  return n;
}

function measure(now, tick, census) {
  const ticks = Math.max(1, tick - lastSampleTick);
  const ms = lastSampleMs ? Math.min(10000, Math.max(0, (now - lastSampleMs) / ticks)) : 0;
  const wall = Math.round(ms * 100) / 100;
  const entities = census && cfg.countEntities ? countEntities() : 0;
  const players = world.getAllPlayers().length;
  const scriptMs = Math.round(Math.min(10000, Math.max(0, Date.now() - now)) * 100) / 100; // cost of this sample (the census)
  return { kind: "tick", tick, ms: wall, wall_tick_ms: wall, script_ms: scriptMs, entities, players };
}

function flush() {
  const now = Date.now();
  const tick = system.currentTick;
  const first = lastSampleMs === 0;
  const tickRec = first ? null : measure(now, tick, cfg.emitTick); // no census when the tick frame is not emitted
  lastSampleTick = tick;
  lastSampleMs = now;
  if (first) return; // first call only sets the baseline
  if (cfg.emitTick) emit(tickRec);
  if (tickRec.ms > cfg.lagThresholdMs) enqueue({ kind: "friction", tick, signal: "lag_report", value: Math.round(tickRec.ms) });
  let budget = cfg.emitTick ? cfg.maxLinesPerFlush - 1 : cfg.maxLinesPerFlush;
  while (queue.length && budget-- > 0) emit(queue.shift());
  if (queue.length === 0 && dropped > 0) dropped = 0;
}

/** Emit one tick sample right now (manual "is telemetry alive?" check) and return it. Does not move the interval baseline. */
export function emitHeartbeat() {
  const rec = measure(Date.now(), system.currentTick, true);
  emit(rec);
  return { ...rec, running: started, queued: queue.length, dropped };
}

/** Start the emitter (idempotent). Pass partial options to override DEFAULTS. */
export function startForgeTelemetry(options) {
  if (started) return;
  started = true;
  cfg = { ...DEFAULTS, ...(options || {}) };
  cfg.intervalTicks = Math.max(20, Math.floor(cfg.intervalTicks));
  world.afterEvents.entityDie.subscribe((ev) => {
    if (ev.deadEntity && ev.deadEntity.typeId === "minecraft:player") reportFriction("death", ev.deadEntity, 1);
  });
  const hurt = world.afterEvents.entityHurt;
  if (hurt) {
    hurt.subscribe((ev) => {
      const e = ev.hurtEntity;
      if (!e || e.typeId !== "minecraft:player") return;
      const tick = system.currentTick;
      if (lastDamage.has(e.id) && tick - lastDamage.get(e.id) < cfg.damageCooldownTicks) return;
      lastDamage.set(e.id, tick);
      reportFriction("damage_taken", e, ev.damage);
    });
  }
  system.runInterval(flush, cfg.intervalTicks);
}

// Add-on entry point: starts with defaults. Import { reportAiState, reportFriction } from your own scripts, or call
// startForgeTelemetry({...}) first and remove this line.
startForgeTelemetry();
