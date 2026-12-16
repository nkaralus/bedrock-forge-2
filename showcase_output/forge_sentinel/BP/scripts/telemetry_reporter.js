// @minecraft/server 2.x stable telemetry reporter (stable APIs only, zero player names/UUIDs)
import { system, world } from "@minecraft/server";

const BASE_INTERVAL_TICKS = 20;
const MAX_INTERVAL_TICKS = 160;
const BACKOFF_MS = 40;

let intervalTicks = BASE_INTERVAL_TICKS;
let lastTick = system.currentTick;
let lastWallMs = Date.now();
const lastPosByIdx = [];

function emit(payload) {
  console.warn("[FORGE_TELEMETRY]" + JSON.stringify(payload));
}

function sample() {
  const nowTick = system.currentTick;
  const nowMs = Date.now();
  const dtTicks = Math.max(1, nowTick - lastTick);
  const tickMs = Number(((nowMs - lastWallMs) / dtTicks).toFixed(2));
  lastTick = nowTick;
  lastWallMs = nowMs;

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

  emit({ v: 1, kind: "tick", tick: nowTick, ms: tickMs, entities, players: players.length });
  if (stuckSignals > 0) {
    emit({ v: 1, kind: "friction", tick: nowTick, signal: "stuck", value: stuckSignals });
  }

  intervalTicks = tickMs > BACKOFF_MS
    ? Math.min(MAX_INTERVAL_TICKS, intervalTicks * 2)
    : BASE_INTERVAL_TICKS;
  system.runTimeout(sample, intervalTicks);
}

system.runTimeout(sample, BASE_INTERVAL_TICKS);
