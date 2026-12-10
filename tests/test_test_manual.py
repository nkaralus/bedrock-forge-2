"""Spawn eggs on every entity, the Forge Test Manual item/scripts, and the preflight rules that guard them."""
import json
import shutil
import subprocess

import pytest

from bedrock_forge_2 import pack, preflight, server, test_manual as tm

NODE = shutil.which("node")


def sb(project, op, spec):
    return json.loads(server.studio_build(op, spec, project))


def build_mob(name="bob"):
    sb("demo_ship", "create_rig", {"name": name, "template": "biped", "overwrite": True})
    sb("demo_ship", "place_motion_points", {"rig": name})
    sb("demo_ship", "compile_animation", {"rig": name})
    sb("demo_ship", "compile_geo", {"rig": name, "kind": "entity", "identifier": f"geometry.{name}"})
    sb("demo_ship", "paint_pbr", {"rig": name})


# ------------------------------------------------------------------ spawn eggs

def test_compile_entity_always_spawnable_with_visible_egg_and_lang(project):
    build_mob()
    out = sb("demo_ship", "compile_entity", {"rig": "bob", "identifier": "forge:bob", "display_name": "Bob", "manual": False})
    bp = json.loads((project / "BP/entities/bob.json").read_text())
    assert bp["minecraft:entity"]["description"]["is_spawnable"] is True
    egg = json.loads((project / "RP/entity/bob.entity.json").read_text())["minecraft:client_entity"]["description"]["spawn_egg"]
    assert egg == out["spawn_egg"] and egg["base_color"].startswith("#") and egg["overlay_color"].startswith("#")
    assert "item.spawn_egg.entity.forge:bob.name=Spawn Bob" in (project / "RP/texts/en_US.lang").read_text()
    with pytest.raises(Exception):
        sb("demo_ship", "compile_entity", {"rig": "bob", "spawnable": False})     # no opt-out


def _w(root, rel, doc):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc))


def test_preflight_spawn_egg_rules(tmp_path):
    ent = lambda spawn: {"minecraft:entity": {"description": {"identifier": "t:m", "is_spawnable": spawn}}}
    client = lambda egg: {"minecraft:client_entity": {"description": {"identifier": "t:m", **({"spawn_egg": egg} if egg else {})}}}
    good = {"base_color": "#112233", "overlay_color": "#445566"}
    _w(tmp_path, "BP/entities/m.json", ent(True)); _w(tmp_path, "RP/entity/m.entity.json", client(good))
    _w(tmp_path, "RP/texts/en_US.lang", "item.spawn_egg.entity.t:m.name=Spawn M\nentity.t:m.name=M\n")
    assert preflight.check_spawn_eggs(tmp_path) == []
    _w(tmp_path, "BP/entities/m.json", ent(False))
    assert any("is_spawnable: true" in e for e in preflight.check_spawn_eggs(tmp_path))
    _w(tmp_path, "BP/entities/m.json", ent(True)); _w(tmp_path, "RP/texts/en_US.lang", "entity.t:m.name=M\n")
    assert any("item.spawn_egg.entity.t:m.name" in e for e in preflight.check_spawn_eggs(tmp_path))
    _w(tmp_path, "RP/texts/en_US.lang", "item.spawn_egg.entity.t:m.name=Spawn M\n"); _w(tmp_path, "RP/entity/m.entity.json", client(None))
    assert any("spawn_egg base_color" in e for e in preflight.check_spawn_eggs(tmp_path))
    _w(tmp_path, "BP/entities/m.json", {"minecraft:entity": {"description": {"identifier": "minecraft:zombie"}}})
    _w(tmp_path, "RP/entity/m.entity.json", client(good))
    assert preflight.check_spawn_eggs(tmp_path) == []                              # vanilla ids are not our entities


# ------------------------------------------------------------------ manual files

def test_project_init_telemetry_creates_a_valid_manual(env):
    server.project_init("man_pack", "Man Pack", telemetry=True)
    root = env / "projects" / "man_pack"
    item = json.loads((root / tm.ITEM_FILE).read_text())["minecraft:item"]
    assert item["description"]["identifier"] == "forge:test_manual" and item["description"]["menu_category"]["category"] == "items"
    assert "item.forge:test_manual=Forge Test Manual" in (root / "RP/texts/en_US.lang").read_text()
    assert (root / tm.ICON_FILE).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert json.loads((root / tm.ITEM_TEXTURE).read_text())["texture_data"]["forge_test_manual"]["textures"] == "textures/items/forge_test_manual"
    js = (root / tm.MANIFEST_JS).read_text()
    assert js.startswith("//") and '"manual_item": "forge:test_manual"' in js and js.isascii()
    assert 'import "./forge_manual.js"' in (root / tm.MAIN_JS).read_text()
    assert preflight.run_preflight(root) == []                                   # item lang, icon, category, script versions all valid
    assert (root / tm.MANUAL_JS).read_text() == tm.template("forge_manual.js")


def test_manual_js_is_stable_api_only():
    js = tm.template("forge_manual.js")
    assert js.isascii() and "-beta" not in js and js.count("from \"@minecraft/") == 2
    for needle in ("playerSpawn", "initialSpawn", "itemUse", "ActionFormData", "spawnEntity", "emitHeartbeat", "getViewDirection"):
        assert needle in js


def test_compile_entity_regenerates_manifest_and_wires_manual(project):
    build_mob()
    out = sb("demo_ship", "compile_entity", {"rig": "bob", "identifier": "forge:bob", "display_name": "Bob the Bold",
                                              "test_summary": "A test bob.", "test_checklist": ["Hit it once -> damaged", "Walk close -> alert"]})
    assert out["test_manual"] == "forge:test_manual"
    js = (project / tm.MANIFEST_JS).read_text()
    assert '"id": "forge:bob"' in js and '"name": "Bob the Bold"' in js and "Hit it once -> damaged" in js and '"summary": "A test bob."' in js
    bp = json.loads((project / "BP/manifest.json").read_text())
    assert {d.get("module_name") for d in bp["dependencies"]} >= {"@minecraft/server", "@minecraft/server-ui"}
    assert [m["entry"] for m in bp["modules"] if m["type"] == "script"] == ["scripts/main.js"] and bp["header"]["min_engine_version"] == [1, 21, 30]
    plan = json.loads((project / tm.PLAN_FILE).read_text())
    assert plan["forge:bob"]["checklist"][0] == "Hit it once -> damaged"
    # a second entity keeps the first one's checklist and both land in the manifest
    build_mob("rex")
    sb("demo_ship", "compile_entity", {"rig": "rex", "identifier": "forge:rex"})
    js = (project / tm.MANIFEST_JS).read_text()
    assert '"id": "forge:bob"' in js and '"id": "forge:rex"' in js and "Hit it once -> damaged" in js
    before = (project / tm.MANIFEST_JS).read_text()
    sb("demo_ship", "compile_entity", {"rig": "rex", "identifier": "forge:rex"})
    assert (project / tm.MANIFEST_JS).read_text() == before                         # idempotent
    assert (project / "RP/textures/entity/bob.png").is_file() and preflight.run_preflight(project) == []


def test_compile_entity_appends_manual_import_to_custom_main(project):
    build_mob()
    _w(project, "BP/scripts/main.js", 'import "./forge_telemetry.js";\nconsole.warn("mine");\n')
    sb("demo_ship", "compile_entity", {"rig": "bob"})
    main = (project / "BP/scripts/main.js").read_text()
    assert 'console.warn("mine")' in main and main.count('import "./forge_manual.js"') == 1
    sb("demo_ship", "compile_entity", {"rig": "bob"})
    assert (project / "BP/scripts/main.js").read_text().count('import "./forge_manual.js"') == 1


# ------------------------------------------------------------------ the manual under a mocked Bedrock runtime

MOCK_SERVER = """
export const handlers = {spawn: [], use: []};
export const state = {tick: 0, now: 1000000, players: [], entities: 0, timeouts: [], spawned: [], messages: []};
export class ItemStack { constructor(typeId, n) { this.typeId = typeId; this.amount = n; } }
export const system = {get currentTick() { return state.tick; }, runInterval() { return 1; },
  runTimeout(fn) { state.timeouts.push(fn); }, run(fn) { fn(); }};
const dim = {getEntities() { return new Array(state.entities); }};
export const world = {getAllPlayers() { return state.players; }, getDimension() { return dim; },
  afterEvents: {entityDie: {subscribe() {}}, entityHurt: {subscribe() {}}, playerSpawn: {subscribe(f) { handlers.spawn.push(f); }},
                itemUse: {subscribe(f) { handlers.use.push(f); }}}};
"""

MOCK_UI = """
export const ui = {queue: [], shown: []};
export class ActionFormData {
  constructor() { this.t = ""; this.b = ""; this.buttons = []; }
  title(t) { this.t = t; return this; } body(b) { this.b = b; return this; } button(x) { this.buttons.push(x); return this; }
  show() { ui.shown.push({title: this.t, body: this.b, buttons: this.buttons});
           const sel = ui.queue.shift(); return Promise.resolve(sel === undefined ? {canceled: true} : {canceled: false, selection: sel}); }
}
"""

MANIFEST = """export const MANIFEST = {"title": "Test Pack", "manual_item": "forge:test_manual",
 "entities": [{"id": "forge:warden", "name": "Forge Warden", "summary": "A warden.", "checklist": ["Spawn it", "Hit it once"]},
              {"id": "forge:rex", "name": "Rex", "summary": "A rex.", "checklist": ["Spawn it"]}], "items": [], "blocks": []};"""

DRIVER = """
import {state, handlers} from "@minecraft/server";
import {ui} from "@minecraft/server-ui";
import "./forge_telemetry.js";
import {spawnInFront} from "./forge_manual.js";
const flush = () => new Promise((r) => setTimeout(r, 5));
const slots = [null];
const player = {typeId: "minecraft:player", id: "p1", name: "Steve", location: {x: 10, y: 64, z: 20}, getViewDirection: () => ({x: 0, y: 0, z: -1}),
  getComponent: () => ({container: {size: 1, getItem: (i) => slots[i], addItem: (it) => { slots[0] = it; }}}),
  sendMessage: (m) => state.messages.push(m),
  dimension: {spawnEntity: (id, pos) => { state.spawned.push({id, pos}); return {id}; }}};
state.players = [player];
handlers.spawn[0]({player, initialSpawn: false});                  // respawn: nothing
handlers.spawn[0]({player, initialSpawn: true});
state.timeouts.splice(0).forEach((f) => f());                      // 40 ticks later
handlers.spawn[0]({player, initialSpawn: true});
state.timeouts.splice(0).forEach((f) => f());                      // second join: already has one
handlers.use[0]({itemStack: {typeId: "minecraft:stick"}, source: player});   // other item: no menu
ui.queue.push(0, 0);                                               // open checklist, then Back -> main menu (queue exhausted, cancels)
handlers.use[0]({itemStack: {typeId: "forge:test_manual"}, source: player});
await flush(); await flush();
ui.queue.push(1, 1);                                               // Spawn test mobs -> Rex
handlers.use[0]({itemStack: {typeId: "forge:test_manual"}, source: player});
await flush(); await flush();
ui.queue.push(2);                                                  // Emit telemetry check
state.now += 5000; state.tick += 100; state.entities = 7;
handlers.use[0]({itemStack: {typeId: "forge:test_manual"}, source: player});
await flush();
console.log(JSON.stringify({slot: slots[0], shown: ui.shown, spawned: state.spawned, messages: state.messages}));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_manual_menu_spawns_gives_item_and_emits_heartbeat(tmp_path):
    for sub, name, text in (("@minecraft/server", "index.js", MOCK_SERVER), ("@minecraft/server-ui", "index.js", MOCK_UI)):
        d = tmp_path / "node_modules" / sub
        d.mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({"name": sub, "type": "module", "main": name}))
        (d / name).write_text(text)
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "forge_telemetry.js").write_text(pack.telemetry_template(), encoding="utf-8")
    (tmp_path / "forge_manual.js").write_text(tm.template("forge_manual.js"), encoding="utf-8")
    (tmp_path / "test_manifest.js").write_text(MANIFEST)
    (tmp_path / "driver.mjs").write_text(DRIVER)
    r = subprocess.run([NODE, "driver.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    last = [l for l in r.stdout.splitlines() if l.startswith("{")][-1]
    out = json.loads(last)
    assert out["slot"] == {"typeId": "forge:test_manual", "amount": 1}                      # given once, not twice
    welcomes = [m for m in out["messages"] if "Forge Test Manual" in m and "test checklist" in m]
    assert len(welcomes) == 2 and "added to your inventory" in welcomes[0] and "already have" in welcomes[1]
    titles = [s["buttons"] for s in out["shown"]]
    assert titles[0] == ["What's in this build / test checklist", "Spawn test mobs", "Emit telemetry check"]
    checklist = out["shown"][1]
    assert "Forge Warden" in checklist["body"] and "1. Spawn it" in checklist["body"] and "2. Hit it once" in checklist["body"] and "Rex" in checklist["body"]
    spawn_menu = [s for s in out["shown"] if s["title"] == "Spawn"][0]
    assert spawn_menu["buttons"] == ["Forge Warden", "Rex", "Back"]
    assert out["spawned"] == [{"id": "forge:rex", "pos": {"x": 10, "y": 64, "z": 17}}]       # 3 blocks in front (-Z)
    beat = [m for m in out["messages"] if "heartbeat" in m][0]
    assert "tick=100" in beat and "entities=21" in beat and "players=1" in beat and "emitter=running" in beat
    tel = [l for l in r.stderr.splitlines() if "FORGE_TEL" in l]
    from bedrock_forge_2 import telemetry_collector as tc
    recs, bad = tc.parse_records("\n".join(tel))
    assert bad == 0 and recs and recs[-1]["kind"] == "tick" and recs[-1]["entities"] == 21 and recs[-1]["tick"] == 100
    assert tc.normalize(recs[-1]) is not None
