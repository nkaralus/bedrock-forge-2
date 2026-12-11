"""End-to-end showcase: Dragon and Warden looks through refine_detail_passes, hierarchical idle animation,
attack motion points, and the idle -> alert -> attack ("aggro") state controller. Offline: vision and concept are stubbed."""
import hashlib
import json

import pytest
from PIL import Image

from bedrock_forge_2 import eyes, fences, server, studio, worker_manager

P = "demo_ship"
STATE_ANIMS = {"idle", "walk", "alert", "attack", "hurt"}
ATTACK_POINTS = {
    "dragon": [{"name": "jaw_bite", "bone": "jaw", "position": [0, 0, 0], "min_deg": 0, "max_deg": 40, "kind": "attack"},
               {"name": "tail_whip", "bone": "tail_fin", "position": [0, 0, 0], "min_deg": -60, "max_deg": 60, "kind": "attack"}],
    "warden": [{"name": "fist_r", "bone": "hand_r", "position": [0, 0, 0], "min_deg": -45, "max_deg": 45, "kind": "attack"}],
}


def sb(op, spec):
    return json.loads(server.studio_build(op, spec, P))


def read(project, rel):
    return json.loads((project / rel).read_text(encoding="utf-8"))


@pytest.fixture
def offline(project, monkeypatch):
    """No GPU, no network: the per-pass vision critique and concept analysis return fixed answers."""
    monkeypatch.setattr(worker_manager, "run_with_worker", lambda role, fn: eyes.Verdict(True, "stub critique"))
    monkeypatch.setattr(studio, "CONCEPT_ASK", lambda img, ctx: (
        {"proportions": {"shoulder_scale": 1.4}, "attachments": ["pauldrons", "chest_core"], "materials": {"plates": "stone"}}, "raw"))
    return project


def make_rig(project, look):
    if look == "dragon":
        sb("create_rig", {"name": "dragon", "template": "dragon"})
    else:
        Image.new("RGB", (96, 48), (216, 218, 220)).save(project / "ref.png")
        sb("generate_concept", {"name": "warden", "source": "ref.png"})
        sb("analyze_concept", {"name": "warden"})
        sb("create_rig", {"name": "warden", "from_concept": "warden"})


def finish(look, personality="neutral"):
    """Attack points, animations and entity wiring after the look is set."""
    sb("place_motion_points", {"rig": look, "points": ATTACK_POINTS[look]})
    anim_res = sb("compile_animation", {"rig": look, "personality": personality})
    assert set(anim_res["animations"]) >= STATE_ANIMS
    return sb("compile_entity", {"rig": look})


def assert_showcase(project, look, chain):
    rig = read(project, f"src/rigs/{look}.rig.json")
    # attack motion points: stored with their limits on the right bones
    pts = {m["name"]: m for m in rig["motion_points"]}
    for want in ATTACK_POINTS[look]:
        got = pts[want["name"]]
        assert (got["bone"], got["min_deg"], got["max_deg"]) == (want["bone"], want["min_deg"], want["max_deg"])

    # hierarchy: geometry parents match the rig, and the chain is really parented
    bones = {b["name"]: b.get("parent") for b in read(project, f"src/models/{look}.geo.json")["minecraft:geometry"][0]["bones"]}
    assert bones == {p["id"]: p.get("parent") for p in rig["parts"]}
    assert all(bones[c] == p for p, c in zip(chain, chain[1:]))

    anims = read(project, f"RP/animations/{look}.animation.json")["animations"]
    assert {f"animation.{look}.{a}" for a in STATE_ANIMS} <= set(anims)
    # hierarchical idle: each link of the chain moves, and children lag their parent (no two links in lockstep)
    idle = anims[f"animation.{look}.idle"]["bones"]
    tracks = [list((idle[b].get("rotation") or idle[b].get("position")).values()) for b in chain if b in idle]
    assert len(tracks) >= 3
    assert all(any(any(v) for v in t) for t in tracks)
    assert all(a != b for a, b in zip(tracks, tracks[1:]))
    # attack: one-shot, every key inside its joint's limits, and drives registered attack bones
    atk = anims[f"animation.{look}.attack"]
    assert atk["loop"] is False and atk["bones"]
    for want in ATTACK_POINTS[look]:
        assert want["bone"] in atk["bones"]
    limits = {}
    for m in rig["motion_points"]:          # envelope of every point on the bone (root bones have pitch/roll/bob, no _joint)
        lo, hi = limits.get(m["bone"], (m["min_deg"], m["max_deg"]))
        limits[m["bone"]] = (min(lo, m["min_deg"]), max(hi, m["max_deg"]))
    for bone, track in atk["bones"].items():
        lo, hi = limits[bone]
        for key in track.get("rotation", {}).values():
            assert all(lo - 1e-6 <= v <= hi + 1e-6 for v in key if v), (bone, key, lo, hi)

    # personality states: idle rest, aggro = alert -> attack driven by the synced state property
    ctrl = read(project, f"RP/animation_controllers/{look}.animation_controllers.json")["animation_controllers"][f"controller.animation.{look}.main"]
    assert ctrl["initial_state"] == "idle" and STATE_ANIMS <= set(ctrl["states"])
    go = lambda s: {k: v for t in ctrl["states"][s]["transitions"] for k, v in t.items()}
    assert go("idle")["alert"] == "q.property('forge:state') == 'alert'"
    assert go("alert")["attack"] == "q.property('forge:state') == 'attack'"
    assert "q.all_animations_finished" in go("attack")["idle"]
    desc = read(project, f"BP/entities/{look}.json")["minecraft:entity"]["description"]
    assert desc["properties"]["forge:state"]["values"] == ["patrol", "alert", "attack", "damaged"]
    assert fences.audit_tree(project) == []        # nothing touches minecraft:player


def digest(project, look):
    rels = [f"src/models/{look}.geo.json", f"RP/animations/{look}.animation.json", f"RP/textures/entity/{look}.png",
            f"RP/animation_controllers/{look}.animation_controllers.json"]
    return {r: hashlib.sha256((project / r).read_bytes()).hexdigest() for r in rels}


DRAGON_CHAIN = ["chest", "neck_1", "neck_2", "neck_3", "neck_4", "head"]
WARDEN_CHAIN = ["pelvis", "torso", "chest", "neck", "head"]


def test_dragon_showcase_refined_animated_and_stateful(offline):
    make_rig(offline, "dragon")
    r = sb("refine_detail_passes", {"rig": "dragon", "passes": 8, "look": "dragon", "personality": "apex_predator"})
    assert r["passes_completed"] == 8 and r["cubes"] > 0
    assert all((offline / f"src/passes/dragon/pass_{i}_critique.json").is_file() for i in range(1, 9))
    parts = {p["id"] for p in read(offline, "src/rigs/dragon.rig.json")["parts"]}
    assert {"snout_bridge", "wing_l_membrane_outer", "wing_r_membrane_outer", "horn_l", "jaw", "tail_fin"} <= parts
    out = finish("dragon", personality="apex_predator")
    assert out["controller"] == "controller.animation.dragon.main" and out["state_property"] == "forge:state"
    assert_showcase(offline, "dragon", DRAGON_CHAIN)
    anims = read(offline, "RP/animations/dragon.animation.json")["animations"]
    assert anims["animation.dragon.idle"]["bones"]["head"]["rotation"]["0.0"][2] != 0
    assert "tail_fin" in anims["animation.dragon.attack"]["bones"]


def test_dragon_refine_is_deterministic(offline):
    make_rig(offline, "dragon")
    sb("refine_detail_passes", {"rig": "dragon", "passes": 8})
    first = digest(offline, "dragon")
    sb("refine_detail_passes", {"rig": "dragon", "passes": 8})
    assert digest(offline, "dragon") == first


def test_warden_showcase_without_refine(offline):
    """Warden look, attack points and states through the normal pipeline (refine is covered by the xfail below)."""
    make_rig(offline, "warden")
    parts = {p["id"] for p in read(offline, "src/rigs/warden.rig.json")["parts"]}
    assert {"pauldron_l", "pauldron_r", "core"} <= parts
    sb("compile_geo", {"rig": "warden", "kind": "entity"})
    sb("paint_pbr", {"rig": "warden", "from_concept": "warden"})
    finish("warden")
    assert_showcase(offline, "warden", WARDEN_CHAIN)


def test_warden_refine_detail_passes(offline):
    make_rig(offline, "warden")
    r = sb("refine_detail_passes", {"rig": "warden", "passes": 8, "look": "warden", "personality": "blind_hunter"})
    assert r["passes_completed"] == 8 and r["cubes"] > 0
    parts = {p["id"] for p in read(offline, "src/rigs/warden.rig.json")["parts"]}
    assert {"soul_core", "antler_l", "antler_r"} <= parts
    finish("warden", personality="blind_hunter")
    assert_showcase(offline, "warden", WARDEN_CHAIN)
    anims = read(offline, "RP/animations/warden.animation.json")["animations"]
    idle_b = anims["animation.warden.idle"]["bones"]
    assert idle_b["antler_l"]["rotation"]["0.0"][2] != idle_b["antler_r"]["rotation"]["0.0"][2]
    assert "soul_core" in idle_b
    atk_b = anims["animation.warden.attack"]["bones"]
    assert {"chest", "soul_core", "upper_arm_l", "upper_arm_r", "forearm_l", "forearm_r"} <= set(atk_b)
