// @minecraft/server 2.x stable telemetry reporter (stable APIs only, zero player names/UUIDs)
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
