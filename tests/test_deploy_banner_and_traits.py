"""Forge 2 owns its deploy and logs: bump + UUID mint, atomic dev deploy with the unbumped-build refusal, world pin backups, strict
Content Log verification, the FORGE_TEL startup banner / log() helper, and compile_block traits (placement_direction)."""
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from bedrock_forge_2 import deploy, pack, server, studio, telemetry_collector as tc

NODE = shutil.which("node")


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def mk(env, name="dep_pack", telemetry=True):
    server.project_init(name, "Dep Pack", telemetry=telemetry)
    return env / "projects" / name


def read(root, rel):
    return json.loads((root / rel).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ (a) bump + mint
def test_bump_bumps_header_modules_dependency_and_banner(env):
    root = mk(env)
    before = deploy.pair_of(root)
    res = deploy.bump_and_mint(root)
    after = deploy.pair_of(root)
    assert res["version"] == "0.1.1" and after["BP"]["version"] == after["RP"]["version"] == [0, 1, 1]
    assert after["BP"]["uuid"] == before["BP"]["uuid"] and after["RP"]["uuid"] == before["RP"]["uuid"]
    bp = read(root, "BP/manifest.json")
    assert all(m["version"] == [0, 1, 1] for m in bp["modules"])
    assert {"uuid": after["RP"]["uuid"], "version": [0, 1, 1]} in bp["dependencies"]
    info = (root / pack.BUILD_INFO_SCRIPT).read_text(encoding="utf-8")
    assert '"version": "0.1.1"' in info and after["BP"]["uuid"] in info and '"api": "2.10.0"' in info


def test_mint_gives_a_new_uuid_pair_and_repoints_the_dependency(env):
    root = mk(env)
    before = deploy.pair_of(root)
    deploy.bump_and_mint(root, mint_uuids=True)
    after = deploy.pair_of(root)
    assert after["BP"]["uuid"] != before["BP"]["uuid"] and after["RP"]["uuid"] != before["RP"]["uuid"]
    bp, rp = read(root, "BP/manifest.json"), read(root, "RP/manifest.json")
    assert bp["dependencies"][0]["uuid"] == rp["header"]["uuid"]
    assert len({m["uuid"] for m in bp["modules"]} | {m["uuid"] for m in rp["modules"]} | {bp["header"]["uuid"], rp["header"]["uuid"]}) == len(bp["modules"]) + len(rp["modules"]) + 2
    assert after["BP"]["uuid"] in (root / pack.BUILD_INFO_SCRIPT).read_text(encoding="utf-8")


def test_project_init_telemetry_writes_banner_wiring(env):
    root = mk(env)
    main = (root / "BP/scripts/main.js").read_text(encoding="utf-8")
    assert 'import "./forge_build_info.js";' in main and main.index("forge_telemetry.js") < main.index("forge_build_info.js")
    info = (root / pack.BUILD_INFO_SCRIPT).read_text(encoding="utf-8")
    assert 'import { announce } from "./forge_telemetry.js";' in info and info.rstrip().endswith("announce(BUILD);")
    assert pack.build_info_js(read(root, "BP/manifest.json")) == info


def test_old_customised_telemetry_without_announce_is_never_overwritten(env):
    from bedrock_forge_2 import test_manual as tm
    legacy = "export function emitHeartbeat() {}\nexport function startForgeTelemetry() {}\nstartForgeTelemetry({ emitTick: false });\n"
    bp = {"header": {"name": "X BP", "uuid": "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12, "version": [0, 1, 0]}, "modules": [], "dependencies": []}
    w = tm.manual_writes(project="x", ns="forge", read=lambda rel: {tm.TELEMETRY_JS: legacy}.get(rel), entities=[], items=[], blocks=[],
                         bp_manifest=bp, script_module_uuid="b" * 8 + "-bbbb-bbbb-bbbb-" + "b" * 12, display="X")
    assert tm.TELEMETRY_JS not in w and tm.BUILD_INFO_JS not in w and "forge_build_info" not in w[tm.MAIN_JS]


# ------------------------------------------------------------------ (b) deploy
def com_root(env):
    d = env / "com"
    d.mkdir(exist_ok=True)
    return d


def test_deploy_first_time_then_refuses_an_unbumped_build(env):
    root, com = mk(env), com_root(env)
    res = deploy.deploy_project(root, com_mojang=com, roots=[com])
    assert (com / "development_behavior_packs" / "dep_pack_bp" / "manifest.json").is_file()
    assert (com / "development_resource_packs" / "dep_pack_rp" / "manifest.json").is_file()
    assert res["versions"] == {"BP": [0, 1, 0], "RP": [0, 1, 0]}
    with pytest.raises(deploy.DeployError, match="unbumped build refused"):
        deploy.deploy_project(root, com_mojang=com, roots=[com])
    deploy.bump_and_mint(root)
    res = deploy.deploy_project(root, com_mojang=com, roots=[com])
    assert len(res["replaced"]) == 2
    got = json.loads((com / "development_behavior_packs" / "dep_pack_bp" / "manifest.json").read_text())
    assert got["header"]["version"] == [0, 1, 1]


def test_deploy_removes_stale_copies_of_the_same_uuid_and_leaves_no_temp_folders(env):
    root, com = mk(env), com_root(env)
    deploy.deploy_project(root, com_mojang=com, roots=[com])
    deploy.bump_and_mint(root)
    uid = deploy.pair_of(root)["BP"]["uuid"]
    stale = com / "behavior_packs" / "OldImport"
    stale.mkdir(parents=True)
    (stale / "manifest.json").write_text(json.dumps({"header": {"uuid": uid, "version": [0, 0, 9]}}))
    other = com / "behavior_packs" / "Other"
    other.mkdir()
    (other / "manifest.json").write_text(json.dumps({"header": {"uuid": "11111111-1111-1111-1111-111111111111", "version": [9, 9, 9]}}))
    res = deploy.deploy_project(root, com_mojang=com, roots=[com])
    assert str(stale) in res["removed_stale"] and not stale.exists() and other.exists()
    assert not [p for p in (com / "development_behavior_packs").iterdir() if p.name.startswith(".")]


def test_deploy_dry_run_writes_nothing_and_a_newer_deployed_copy_is_refused(env):
    root, com = mk(env), com_root(env)
    res = deploy.deploy_project(root, com_mojang=com, roots=[com], dry_run=True)
    assert res["dry_run"] and not (com / "development_behavior_packs").exists()
    deploy.deploy_project(root, com_mojang=com, roots=[com])
    p = com / "development_behavior_packs" / "dep_pack_bp" / "manifest.json"
    doc = json.loads(p.read_text())
    doc["header"]["version"] = [0, 5, 0]
    p.write_text(json.dumps(doc))
    deploy.bump_and_mint(root)
    with pytest.raises(deploy.DeployError, match="unbumped build refused"):
        deploy.deploy_project(root, com_mojang=com, roots=[com])


def test_package_pack_deploy_carries_the_bumped_version(project, monkeypatch):
    """package_pack used to deploy BEFORE its bump: the dev copy then lagged the archive by one patch (the 0.1.4-vs-0.1.5 incident)."""
    import os
    import sys
    from bedrock_forge_2 import eyes
    monkeypatch.setattr(sys, "platform", "win32")
    M = "src/models/ship.geo.json"
    server.render_rig_views("demo_ship", M)
    server.export_model("demo_ship", M, "ship")
    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda sheet, q: eyes.Verdict(True, "ok")))
    server.visual_gate_check("demo_ship", M)
    out = json.loads(server.package_pack("demo_ship", "0.1.0", deploy=True))
    assert out["package"].endswith("demo_ship-0.1.1.mcaddon")
    dev = Path(os.environ["FORGE2_COM_MOJANG"]) / "development_behavior_packs" / "demo_ship_bp" / "manifest.json"
    assert json.loads(dev.read_text())["header"]["version"] == [0, 1, 1] == read(project, "BP/manifest.json")["header"]["version"]
    assert out["dev_deployed"] and not any(p.name.startswith(".") for p in dev.parent.parent.iterdir())


# ------------------------------------------------------------------ world pins
TAB = '[\n\t\n\t{\n\t\t"pack_id" : "71ec9d32-53d9-4b9b-891c-17fec208fb77",\n\t\t"version" : [ 1, 1, 0 ]\n\t}\n]\n'


def test_pin_world_backs_up_updates_and_reports_before_after(env):
    root = mk(env)
    pair = deploy.pair_of(root)
    world = env / "world"
    world.mkdir()
    (world / "world_behavior_packs.json").write_text(TAB.replace("}\n]", '},\n\t{"pack_id": "%s", "version": [0, 1, 0], "extra": 1}\n]' % pair["BP"]["uuid"]))
    deploy.bump_and_mint(root)
    res = deploy.pin_world(world, root, now=datetime(2026, 12, 18, 15, 0, 0))
    bp_rec, rp_rec = res["files"]
    assert bp_rec["backup"].endswith("world_behavior_packs.json.bak-20261218-150000") and Path(bp_rec["backup"]).is_file()
    assert "[ 1, 1, 0 ]" in bp_rec["before"] and bp_rec["before"] != bp_rec["after"]
    entries = json.loads((world / "world_behavior_packs.json").read_text())
    assert entries[0] == {"pack_id": "71ec9d32-53d9-4b9b-891c-17fec208fb77", "version": [1, 1, 0]}   # Xero Light untouched
    assert entries[1]["version"] == [0, 1, 1] and entries[1]["extra"] == 1
    assert json.loads(Path(bp_rec["backup"]).read_text())[1]["version"] == [0, 1, 0]
    assert rp_rec["backup"] is None and json.loads((world / "world_resource_packs.json").read_text()) == [{"pack_id": pair["RP"]["uuid"], "version": [0, 1, 1]}]


def test_pin_world_dry_run_changes_nothing(env):
    root = mk(env)
    world = env / "world2"
    world.mkdir()
    (world / "world_behavior_packs.json").write_text(TAB)
    res = deploy.pin_world(world, root, dry_run=True)
    assert (world / "world_behavior_packs.json").read_text() == TAB and not (world / "world_resource_packs.json").exists()
    assert res["files"][0]["changed"] and not list(world.glob("*.bak-*"))


# ------------------------------------------------------------------ (c) Content Log verification
def log_text(uuid_, ver, banner=True, banner_ver=None, extra=""):
    lines = [f"14:26:43[Scripting][verbose]-Plugin Discovered [Airship 2 BP] PackId [{uuid_}_{ver}] ModuleId [ad86dbe1-734a-5f33-bf58-6941476b208c]",
             f"14:26:43[Scripting][verbose]-Plugin [Airship 2 BP] - promoted [@minecraft/server] from [2.10.0] to [2.12.0] requested by [Airship 2 BP - {ver}]."]
    if banner:
        rec = {"v": 1, "kind": "banner", "tick": 3, "pack": "Airship 2 BP", "version": banner_ver or ver, "uuid": uuid_, "api": "2.10.0"}
        lines.append(f"14:26:44[Scripting][warning]-FORGE_TEL {json.dumps(rec)}")
        lines.append('14:26:45[Scripting][warning]-FORGE_TEL {"v":1,"kind":"log","tick":9,"tag":"launch","level":"info","data":{"blocks":4}}')
    return "\n".join(lines) + "\n" + extra


def test_verify_log_passes_only_with_discovered_and_banner(env, tmp_path):
    root = mk(env)
    uid = deploy.pair_of(root)["BP"]["uuid"]
    f = tmp_path / "ContentLog1.txt"
    f.write_text(log_text(uid, "0.1.0", extra="14:27:00[Blocks][error]-x | y\n14:27:01[Texture][warning]-z\n"))
    res = deploy.verify_log(root, f)
    assert res["ok"] and not res["clean"] and res["error_count"] == 1
    assert res["api_promotions"] == [{"line": 2, "plugin": "Airship 2 BP", "module": "@minecraft/server", "from": "2.10.0", "to": "2.12.0"}]
    assert [t["kind"] for t in res["forge_tel_lines"]] == ["banner", "log"] and len(res["flagged_lines"]) == 2
    assert deploy.verify_log(root, f)["banners"][0]["uuid"] == uid


def test_verify_log_hard_fails_on_old_version_or_missing_banner(env, tmp_path):
    root = mk(env)
    uid = deploy.pair_of(root)["BP"]["uuid"]
    deploy.bump_and_mint(root)   # project is now 0.1.1; the log still shows 0.1.0
    f = tmp_path / "ContentLog2.txt"
    f.write_text(log_text(uid, "0.1.0"))
    res = deploy.verify_log(root, f)
    assert not res["ok"] and any("log has " + uid + "_0.1.0" in p for p in res["problems"]) and any("banners seen" in p for p in res["problems"])
    f.write_text(log_text(uid, "0.1.1", banner=False))
    res = deploy.verify_log(root, f)
    assert not res["ok"] and res["problems"] == [f"no FORGE_TEL banner for {uid} 0.1.1 (no banner in the log)"]
    f.write_text(log_text(uid, "0.1.1", banner_ver="0.1.0"))   # discovered is new but the banner is stale
    assert not deploy.verify_log(root, f)["ok"]
    f.write_text(log_text(uid, "0.1.1"))
    assert deploy.verify_log(root, f)["ok"]
    f.write_text("nothing here\n")
    assert "not discovered at all" in deploy.verify_log(root, f)["problems"][0]


def test_newest_content_log_is_picked_by_mtime(tmp_path):
    import os
    a, b = tmp_path / "ContentLog_a.txt", tmp_path / "ContentLog_b.txt"
    a.write_text("a")
    b.write_text("b")
    os.utime(a, (1, 1))
    assert deploy.newest_content_log(tmp_path) == b
    with pytest.raises(deploy.DeployError):
        deploy.newest_content_log(tmp_path / "nope")


def test_deploy_pack_script_cli_refuses_then_succeeds(env, capsys, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("deploy_pack_cli", Path(__file__).resolve().parents[1] / "scripts" / "deploy_pack.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    root = mk(env)
    com = com_root(env)
    monkeypatch.setattr(deploy.os_profile, "all_com_mojang_roots", lambda env=None: [com])
    monkeypatch.setenv("FORGE2_COM_MOJANG", str(com))
    assert cli.main([str(root)]) == 0
    capsys.readouterr()
    assert cli.main([str(root)]) == 1 and "unbumped build refused" in capsys.readouterr().out
    assert cli.main([str(root), "--bump"]) == 0


# ------------------------------------------------------------------ compile_block traits
def test_compile_block_traits_pass_through_and_survive_a_rebuild(env):
    mk(env, telemetry=False)
    spec = {"id": "airship_helm", "namespace": "airship2", "category": "equipment", "overwrite": True,
            "traits": {"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"]}}}
    sb("dep_pack", "compile_block", spec)
    sb("dep_pack", "compile_block", spec)   # a rebuild: the trait is regenerated, never hand-edited
    desc = json.loads((env / "projects" / "dep_pack" / "BP/blocks/airship_helm.json").read_text())["minecraft:block"]["description"]
    assert desc["traits"] == {"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"]}}
    assert desc["menu_category"] == {"category": "equipment"}
    sb("dep_pack", "compile_block", {"id": "plain_block", "namespace": "airship2"})
    assert "traits" not in json.loads((env / "projects" / "dep_pack" / "BP/blocks/plain_block.json").read_text())["minecraft:block"]["description"]


@pytest.mark.parametrize("traits,fmt,msg", [
    ({"minecraft:placement_position": {"enabled_states": ["minecraft:block_face"]}}, None, "H_PARAM"),
    ({"minecraft:placement_direction": {"enabled_states": ["minecraft:block_face"]}}, None, "enabled_states"),
    ({"minecraft:placement_direction": {"enabled_states": []}}, None, "enabled_states"),
    ({"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"] * 2}}, None, "enabled_states"),
    ({"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"], "y_rotation_offset": 45}}, None, "y_rotation_offset"),
    ({"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"], "bogus": 1}}, None, "H_PARAM"),
    ({"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"]}}, "1.21.30", "1.21.40"),
])
def test_compile_block_trait_refusals(env, traits, fmt, msg):
    mk(env, telemetry=False)
    spec = {"id": "bad_trait", "traits": traits}
    if fmt:
        spec["format_version"] = fmt
    with pytest.raises(Exception, match=msg):
        sb("dep_pack", "compile_block", spec)
    assert not (env / "projects" / "dep_pack" / "BP/blocks/bad_trait.json").exists()


def test_block_traits_handler_checks_hold_even_without_the_schema_gate():
    with pytest.raises(ValueError, match="only minecraft:placement_direction"):
        studio._block_traits({"minecraft:placement_position": {"enabled_states": ["minecraft:block_face"]}}, "1.26.50")
    with pytest.raises(ValueError, match="takes enabled_states"):
        studio._block_traits({"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction"], "bogus": 1}}, "1.26.50")
    assert studio._block_traits(None, "1.20.0") == {} and studio._block_traits({}, "1.20.0") == {}


def test_compile_block_trait_offset_is_kept(env):
    mk(env, telemetry=False)
    sb("dep_pack", "compile_block", {"id": "turn_block", "traits": {"minecraft:placement_direction": {"enabled_states": ["minecraft:cardinal_direction", "minecraft:facing_direction"], "y_rotation_offset": 180}}})
    t = json.loads((env / "projects" / "dep_pack" / "BP/blocks/turn_block.json").read_text())["minecraft:block"]["description"]["traits"]
    assert t["minecraft:placement_direction"]["y_rotation_offset"] == 180


# ------------------------------------------------------------------ collector kinds
def test_collector_accepts_banner_and_log_frames_and_rejects_bad_ones():
    ok_b = {"v": 1, "kind": "banner", "tick": 5, "pack": "Airship 2 BP", "version": "0.1.5", "uuid": "a9211361-a365-59bd-af58-85bbe1c53eb0", "api": "2.10.0"}
    ok_l = {"v": 1, "kind": "log", "tick": 6, "tag": "launch", "level": "warn", "data": {"x": 1}}
    assert tc.normalize(ok_b)["version"] == "0.1.5" and tc.normalize(ok_l)["data"] == '{"x":1}'
    assert tc.normalize({**ok_b, "uuid": "nope"}) is None and tc.normalize({**ok_b, "version": "1.2"}) is None
    assert tc.normalize({**ok_l, "level": "fatal"}) is None and tc.normalize({**ok_l, "tag": "Bad Tag"}) is None
    text = "\n".join(f"[Scripting][warning]-FORGE_TEL {json.dumps(r)}" for r in (ok_b, ok_l, ok_l))
    res = tc.ingest(text)
    s = tc.summarize(res["frames"])
    assert s["banners"][0]["pack"] == "Airship 2 BP" and s["logs"] == {"launch:warn": 2} and res["dropped"] == 0


# ------------------------------------------------------------------ the real JS (node)
MOCK = """
export const state = {tick: 0, load: [], timeouts: [], players: []};
export const system = {get currentTick() { return state.tick; }, runInterval() { return 1; }, runTimeout(fn, n) { state.timeouts.push(fn); return 1; }};
const dim = {getEntities() { return []; }};
export const world = {getAllPlayers() { return state.players; }, getDimension() { return dim; },
  afterEvents: {entityDie: {subscribe() {}}, entityHurt: {subscribe() {}}, worldLoad: {subscribe(f) { state.load.push(f); }}}};
"""
DRIVER = """
import {state} from "@minecraft/server";
import {BUILD} from "./forge_build_info.js";
import {log} from "./forge_telemetry.js";
const out = [];
console.warn = (s) => out.push(s);
state.load.forEach((f) => f());           // worldLoad fires
state.timeouts.forEach((f) => f());       // ...and so does the 20-tick fallback: still one banner
log("capture", "info", {blocks: 12});
log("capture", "debug", {skipped: true});  // debug is off by default
for (let i = 0; i < 30; i++) log("spam", "info", {i});   // capped at 20 per 20 ticks, minus the capture line
log("boom", "error", {why: "x"});          // errors are never suppressed
log("big", "error", {blob: "x".repeat(1000)});
state.tick = 25;
log("later", "warn", {ok: true});
log("odd", "nonsense", null);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_banner_and_log_helper_in_real_node(env, tmp_path):
    root = mk(env)
    d = tmp_path / "js"
    pkg = d / "node_modules" / "@minecraft" / "server"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text('{"name":"@minecraft/server","type":"module","main":"index.js"}')
    (pkg / "index.js").write_text(MOCK)
    (d / "package.json").write_text('{"type":"module"}')
    for rel in ("forge_telemetry.js", "forge_build_info.js"):
        (d / rel).write_text((root / "BP" / "scripts" / rel).read_text(encoding="utf-8"), encoding="utf-8")
    (d / "driver.mjs").write_text(DRIVER)
    r = subprocess.run([NODE, "driver.mjs"], cwd=d, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    lines = json.loads(r.stdout.strip().splitlines()[-1])
    recs = [json.loads(x.split("FORGE_TEL ", 1)[1]) for x in lines]
    banners = [x for x in recs if x["kind"] == "banner"]
    pair = deploy.pair_of(root)["BP"]
    assert len(banners) == 1 and banners[0]["uuid"] == pair["uuid"] and banners[0]["version"] == "0.1.0" and banners[0]["api"] == "2.10.0"
    logs = [x for x in recs if x["kind"] == "log"]
    assert not any(x["level"] == "debug" for x in logs)
    assert sum(1 for x in logs if x["tag"] in ("capture", "spam")) == 20
    assert [x["tag"] for x in logs if x["level"] == "error"] == ["boom", "big"]
    assert next(x for x in logs if x["tag"] == "big")["data"]["truncated"] is True
    assert any(x["tag"] == "later" for x in logs) and next(x for x in logs if x["tag"] == "odd")["level"] == "info"
    assert all(tc.normalize(x) is not None for x in recs)   # every emitted line is accepted by collect_telemetry
