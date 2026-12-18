"""The in-game FORGE_TEL emitter template: project_init wiring and its real output through studio_build op=collect_telemetry."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from bedrock_forge_2 import pack, server, telemetry_collector as tc

NODE = shutil.which("node")

MOCK = """
export const handlers = {die: [], hurt: []};
export let interval = null;
export const state = {tick: 0, now: 1000000, players: [], entities: 0};
export const system = {get currentTick() { return state.tick; }, runInterval(fn, n) { interval = {fn, n}; return 1; }};
const dim = {getEntities() { return new Array(state.entities); }};
export const world = {
  getAllPlayers() { return state.players; },
  getDimension() { return dim; },
  afterEvents: {entityDie: {subscribe(f) { handlers.die.push(f); }}, entityHurt: {subscribe(f) { handlers.hurt.push(f); }}},
};
"""

DRIVER = """
import {state, interval, handlers} from "@minecraft/server";
import {reportAiState, reportFriction} from "./forge_telemetry.js";
const steve = {typeId: "minecraft:player", id: "p1", name: "Steve Smith"};
state.players = [steve];
function step(ticks, ms, entities) { state.tick += ticks; state.now += ms; state.entities = entities; Date.now = () => state.now; interval.fn(); }
Date.now = () => state.now;
step(0, 0, 10);                                   // baseline
const mob = {typeId: "test:sentinel", id: "m1"};
for (const [i, s] of ["idle", "chase", "idle", "chase"].entries()) {
  reportAiState(mob, s);
  handlers.hurt[0]({hurtEntity: steve, damage: 3});
  handlers.hurt[0]({hurtEntity: steve, damage: 3});   // same tick: swallowed by the cooldown
  step(100, 100 * (45 + 5 * i), 10 + 20 * i);     // 45..60 ms per tick
}
handlers.die[0]({deadEntity: steve});
reportFriction("stuck", "Steve Smith", 2);
reportFriction("bogus", "x", 1);                  // unknown signal: ignored
step(100, 100 * 120, 99);                         // lag spike
"""


def _run_emitter(tmp_path):
    pkg = tmp_path / "node_modules" / "@minecraft" / "server"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text('{"name":"@minecraft/server","type":"module","main":"index.js"}')
    (pkg / "index.js").write_text(MOCK)
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "forge_telemetry.js").write_text(pack.telemetry_template(), encoding="utf-8")
    (tmp_path / "driver.mjs").write_text(DRIVER)
    r = subprocess.run([NODE, "driver.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stderr + r.stdout


def test_project_init_telemetry_option(env):
    out = json.loads(server.project_init("tel_pack", "Tel Pack", telemetry=True))
    root = env / "projects" / "tel_pack"
    assert pack.TELEMETRY_SCRIPT in out["created"] and "BP/items/forge_test_manual.json" in out["created"] and (root / pack.TELEMETRY_SCRIPT).read_text(encoding="utf-8") == pack.telemetry_template()
    bp = json.loads((root / "BP" / "manifest.json").read_text())
    script = [m for m in bp["modules"] if m["type"] == "script"]
    assert len(script) == 1 and script[0]["entry"] == "scripts/main.js" and script[0]["version"] == bp["header"]["version"]
    assert {"module_name": "@minecraft/server", "version": "2.10.0"} in bp["dependencies"]
    assert {"module_name": "@minecraft/server-ui", "version": "2.2.0"} in bp["dependencies"]
    assert bp["header"]["min_engine_version"] == [1, 26, 50]
    assert not any("beta" in d.get("version", "") for d in bp["dependencies"] if isinstance(d.get("version"), str))
    plain = json.loads(server.project_init("plain_pack"))
    assert pack.TELEMETRY_SCRIPT not in plain["created"] and not (env / "projects" / "plain_pack" / "BP" / "scripts").exists()


def test_template_is_stable_api_and_dependency_free():
    js = pack.telemetry_template()
    assert js.count("import ") == 1 and 'from "@minecraft/server"' in js
    assert "-beta" not in js and "@minecraft/server-" not in js and "setInterval" not in js and "setTimeout" not in js
    assert "system.runTimeout(send, 20)" in js and "worldInitialize" not in js   # banner: worldLoad plus a one-shot 20-tick fallback, never the removed 1.x event
    assert js.isascii()


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_emitter_output_parses_through_collect_telemetry(project, tmp_path):
    log = _run_emitter(tmp_path)
    (project / "telemetry").mkdir()
    (project / "telemetry" / "session.log").write_text(log, encoding="utf-8")
    recs, bad = tc.parse_records(log)
    assert bad == 0 and len(recs) >= 10
    out = json.loads(server.studio_build("collect_telemetry", {"source": "telemetry/session.log", "budget_ms": 55}, "demo_ship"))
    assert out["dropped"] == 0                                    # every emitted line is a valid frame
    s = out["summary"]
    assert s["tick_samples"] == 5 and s["tick_ms"]["max"] == 120.0 and s["tick_ms"]["over_budget"] == 2
    assert s["entities"]["max"] == 3 * 99                          # mock reports 99 in each of the 3 dimensions
    assert {"entity": "test:sentinel", "from": "idle", "to": "chase", "count": 2} in s["ai_transitions"]
    assert s["ai_thrash"] == [{"entity": "test:sentinel", "flips": 1}]
    assert s["friction"]["death"] == 1 and s["friction"]["stuck"] == 1 and s["friction"]["lag_report"] == 1
    assert s["friction"]["damage_taken"] == 4                     # hurts are 100 ticks apart, beyond the 40-tick cooldown
    assert "bogus" not in json.dumps(s["friction"])
    frames = [json.loads(l)["payload"] for l in (project / "telemetry" / "frames.jsonl").read_text().splitlines()]
    assert {f["player"] for f in frames if f.get("player")} == {"steve_smith"}
    assert len(log.splitlines()) <= 60                            # bounded output


HEARTBEAT_DRIVER = DRIVER.replace('import {reportAiState, reportFriction}', 'import {emitHeartbeat, reportAiState, reportFriction}') + "\nconst hb = emitHeartbeat();\nconsole.warn('HB_RUNNING ' + hb.running);\n"


def _run_emitter_variant(tmp_path, template_text, driver=HEARTBEAT_DRIVER):
    pkg = tmp_path / "node_modules" / "@minecraft" / "server"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text('{"name":"@minecraft/server","type":"module","main":"index.js"}')
    (pkg / "index.js").write_text(MOCK)
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "forge_telemetry.js").write_text(template_text, encoding="utf-8")
    (tmp_path / "driver.mjs").write_text(driver)
    r = subprocess.run([NODE, "driver.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stderr + r.stdout


def _kinds(log):
    out = []
    for line in log.splitlines():
        if "FORGE_TEL " in line:
            out.append(json.loads(line.split("FORGE_TEL ", 1)[1]))
    return out


def test_template_default_keeps_emit_tick_on_and_auto_start_unchanged():
    js = pack.telemetry_template()
    assert "emitTick: true" in js and js.rstrip().endswith("startForgeTelemetry();")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_default_start_still_emits_periodic_tick_frames(tmp_path):
    recs = _kinds(_run_emitter_variant(tmp_path, pack.telemetry_template()))
    assert sum(1 for r in recs if r["kind"] == "tick") == 5 + 1      # 5 interval samples + the manual heartbeat


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_sentinel_tick_off_suppresses_only_the_periodic_tick_frame(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_forge_sentinel", Path(__file__).resolve().parent.parent / "scripts" / "build_forge_sentinel.py")
    bfs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bfs)
    proj = tmp_path / "proj"
    (proj / "BP" / "scripts").mkdir(parents=True)
    (proj / "BP" / "scripts" / "forge_telemetry.js").write_text(pack.telemetry_template(), encoding="utf-8")
    bfs.suppress_forge_tel_tick(proj)
    bfs.suppress_forge_tel_tick(proj)                                  # idempotent
    patched = (proj / "BP" / "scripts" / "forge_telemetry.js").read_text(encoding="utf-8")
    assert patched.rstrip().endswith("startForgeTelemetry({ emitTick: false });") and patched.count("\nstartForgeTelemetry(") == 1
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    log = _run_emitter_variant(run_dir, patched)
    recs = _kinds(log)
    ticks = [r for r in recs if r["kind"] == "tick"]
    assert len(ticks) == 1                                             # only the emitHeartbeat() manual check remains
    assert "HB_RUNNING true" in log                                    # emitter still running
    friction = [r["signal"] for r in recs if r["kind"] == "friction"]
    assert friction.count("death") == 1 and friction.count("stuck") == 1 and friction.count("lag_report") == 1
    assert friction.count("damage_taken") == 4
    assert {"entity": "test:sentinel", "from": "idle", "to": "chase"}.items() <= next(r for r in recs if r["kind"] == "ai_state").items()

