"""Multi-joint humanoid rigs, tapers, expressive animations, concept ops and the concept-vs-render gate."""
import json
import math

import pytest
from PIL import Image

from bedrock_forge_2 import animation, character, concept, eyes, geometry, quality, rig as rigmod, server, spatial, studio

sb = lambda p, op, spec: json.loads(server.studio_build(op, spec, p))
ALL = {"attachments": list(character.ATTACHMENTS), "asymmetric": True}


def humanoid(**params):
    return rigmod.create_rig({"name": "w", "template": "humanoid", "params": params})


def test_humanoid_has_the_required_chains_and_is_connected():
    r = humanoid(**ALL)
    ids = {p.id for p in r.parts}
    assert len(ids) >= 20 and character.is_character(r)
    parent = {p.id: p.parent for p in r.parts}
    chain = lambda i: [i] + (chain(parent[i]) if parent[i] else [])
    assert chain("hand_l")[:6] == ["hand_l", "forearm_l", "upper_arm_l", "shoulder_l", "chest", "torso"]
    assert chain("foot_r")[:4] == ["foot_r", "shin_r", "thigh_r", "pelvis"] and chain("jaw")[:3] == ["jaw", "head", "neck"]
    assert spatial.contact_graph_of_rig(r)["ok"]
    assert geometry.validate(studio.build_model(r, {}), "entity").ok


def test_asymmetric_pauldrons_differ_and_bad_params_are_refused():
    sym, asym = humanoid(attachments=["pauldrons"]), humanoid(attachments=["pauldrons"], asymmetric=True)
    size = lambda r, i: next(p.size for p in r.parts if p.id == i)
    assert size(sym, "pauldron_l") == size(sym, "pauldron_r") and size(asym, "pauldron_l") != size(asym, "pauldron_r")
    for bad in ({"attachments": ["wings"]}, {"bulk": 9}):
        with pytest.raises(rigmod.RigError):
            humanoid(**bad)


def test_limbs_taper_across_the_joint_and_the_mesh_follows():
    r = humanoid()
    layers = rigmod.part_layers(next(p for p in r.parts if p.id == "upper_arm_l"))
    widths = [hi[0] - lo[0] for lo, hi in layers]
    assert widths[0] < widths[-1] and len(layers) >= 2                       # layers run bottom-up: narrow at the elbow, wide at the shoulder
    from bedrock_forge_2 import organic
    r2, _ = rigmod.place_motion_points(r)
    assert organic.build_organic_mesh(r2, detail_level=1)["stats"]["watertight"]


def test_steve_rigs_fail_closed_but_humanoid_passes():
    steve = studio.build_model(rigmod.create_rig({"name": "s", "template": "biped"}), {})
    assert len(quality.articulation_failures(steve["minecraft:geometry"][0]["bones"])) == 2
    good = studio.build_model(humanoid(), {})
    assert quality.articulation_failures(good["minecraft:geometry"][0]["bones"]) == []


def test_animation_set_is_multi_bone_phase_offset_and_exports_position():
    r, _ = rigmod.place_motion_points(humanoid())
    anims = {a.name: a for a in animation.default_animations(r)}
    assert set(anims) == set(character.ANIMATIONS) and anims["attack"].loop is False and anims["walk"].loop
    walk = {t.point: t for t in anims["walk"].tracks}
    assert len({p for p in walk}) >= 16
    phase = lambda t: [k.deg for k in t.keys]
    assert phase(walk["thigh_l_joint"]) != phase(walk["thigh_r_joint"])                       # counter-swing
    assert walk["pelvis_bob"].channel == "position" and any(t.point == "pelvis_roll" for t in anims["walk"].tracks)
    assert min(k.deg for k in walk["shin_l_joint"].keys) >= 0 and max(k.deg for k in walk["shin_l_joint"].keys) > 30   # knee only bends one way
    first = lambda a, p: next(t for t in anims[a].tracks if t.point == p)
    assert max(k.deg for k in first("attack", "upper_arm_r_joint").keys) > 90 and min(k.deg for k in first("attack", "upper_arm_r_joint").keys) < -90   # windup then strike
    assert walk["thigh_l_joint"].keys[0].deg == pytest.approx(walk["thigh_l_joint"].keys[-1].deg)   # loop closes
    doc, _ = animation.rig_to_bedrock_animations(r.model_copy(update={"animations": list(anims.values())}))
    bones = doc["animations"]["animation.w.walk"]["bones"]
    assert "position" in bones["pelvis"] and "rotation" in bones["thigh_l"] and doc["animations"]["animation.w.attack"]["loop"] is False


def test_concept_direction_is_clamped_and_empty_readings_refused():
    d = concept.validate_direction({"proportions": {"head_scale": 9, "bulk": "x", "nope": 1}, "attachments": ["pauldrons", "wings", "pauldrons"],
                                    "materials": {"torso": "stone", "legs": "lava"}, "palette": {"head": [1, 2, 300]}})
    assert d["proportions"] == {"head_scale": 2.5} and d["attachments"] == ["pauldrons"] and d["materials"] == {"torso": "stone"}
    assert {"proportions.bulk", "proportions.nope", "attachments.wings", "materials.legs", "palette.head"} <= set(d["dropped"])
    with pytest.raises(concept.ConceptError):
        concept.validate_direction({"proportions": {}, "attachments": []})
    mats, cols = concept.paint_spec({"materials": {"arms": "iron"}, "palette": {"head": [9, 9, 9]}})
    assert mats["forearm_*"] == "iron" and cols["jaw"] == [9, 9, 9]


def test_concept_ops_import_analyze_rig_and_paint(project, monkeypatch):
    Image.new("RGB", (96, 48), (216, 218, 220)).save(project / "ref.png")
    out = sb("demo_ship", "generate_concept", {"name": "warden", "source": "ref.png"})
    assert out["origin"] == "imported" and (project / "src/concepts/warden/turnaround.png").is_file()
    with pytest.raises(Exception, match="already exists"):
        sb("demo_ship", "generate_concept", {"name": "warden", "source": "ref.png"})
    with pytest.raises(Exception, match="H_PARAM"):
        sb("demo_ship", "generate_concept", {"name": "other"})
    with pytest.raises(Exception, match="analyze_concept"):
        sb("demo_ship", "create_rig", {"name": "w", "from_concept": "warden"})
    seen = []
    monkeypatch.setattr(studio, "CONCEPT_ASK", lambda img, ctx: seen.append(img.name) or (
        {"proportions": {"shoulder_scale": 1.4, "head_scale": 1.1}, "attachments": ["pauldrons", "chest_core", "wings"], "asymmetric": True,
         "tapers": {"arms": 0.6}, "materials": {"arms": "iron", "plates": "stone"}}, "raw"))
    a = sb("demo_ship", "analyze_concept", {"name": "warden"})
    assert seen == ["turnaround.png"] and a["source"] == "vision" and a["attachments"] == ["pauldrons", "chest_core"] and a["dropped"] == ["attachments.wings"]
    monkeypatch.setattr(studio, "CONCEPT_ASK", lambda img, ctx: (None, "garbage"))
    with pytest.raises(Exception, match="no parseable direction"):
        sb("demo_ship", "analyze_concept", {"name": "warden", "overwrite": True})
    rig = sb("demo_ship", "create_rig", {"name": "w", "from_concept": "warden", "params": {"head_scale": 1.0}})
    doc = json.loads((project / "src/rigs/w.rig.json").read_text())
    ids = {p["id"] for p in doc["parts"]}
    assert rig["contact_ok"] and {"pauldron_r2", "core"} <= ids                                         # asymmetric second plate + core
    sb("demo_ship", "place_motion_points", {"rig": "w"})
    sb("demo_ship", "compile_animation", {"rig": "w"}) if "compile_animation" in studio.OPS else None
    sb("demo_ship", "compile_geo", {"rig": "w", "kind": "entity"})
    p = sb("demo_ship", "paint_pbr", {"rig": "w", "from_concept": "warden"})
    assert p["materials"]


def test_generate_concept_releases_the_gpu_even_when_generation_fails(monkeypatch):
    from bedrock_forge_2 import image_engine
    freed = []
    monkeypatch.setattr(image_engine, "free_gpu", lambda: freed.append(1))
    monkeypatch.setattr(image_engine, "generate_detail", lambda *a, **k: (_ for _ in ()).throw(image_engine.EngineError("boom")))
    with pytest.raises(image_engine.EngineError):
        image_engine.generate_concept_image("x", 64, 64, 1)
    assert freed == [1]


def test_compare_parser_fails_closed():
    ok, notes = concept.parse_compare("MATCH: no\nFIX1: widen pauldron_r by 2 px\nFIX2: add chest core glow")
    assert not ok and notes == ["widen pauldron_r by 2 px", "add chest core glow"]
    assert concept.parse_compare("MATCH: yes")[0] is True
    assert concept.parse_compare("looks great!")[0] is False


def test_visual_gate_compares_against_the_concept_and_returns_critique(project, monkeypatch):
    Image.new("RGB", (96, 48), (216, 218, 220)).save(project / "ref.png")
    sb("demo_ship", "run_branch", {"steps": [{"op": "generate_concept", "spec": {"name": "bob", "source": "ref.png"}},
                                              {"op": "create_rig", "spec": {"name": "bob", "template": "humanoid"}},
                                              {"op": "place_motion_points", "spec": {"rig": "bob"}},
                                              {"op": "compile_geo", "spec": {"rig": "bob", "kind": "entity"}}, {"op": "paint_pbr", "spec": {"rig": "bob"}}]})
    m = "src/models/bob.geo.json"
    json.loads(server.render_rig_views("demo_ship", m, "entity"))
    replies = iter(["MATCH: no\nFIX1: taller crest", "MATCH: yes"])
    monkeypatch.setattr(server, "_probe", lambda url: True)
    monkeypatch.setattr(eyes, "http_reviewer", lambda url, strict=False, extra_image=None: (lambda sheet, q: eyes.Verdict(True, "strict ok")))
    monkeypatch.setattr(concept, "compare_ask", lambda url: (lambda c, s, q: next(replies)))
    with pytest.raises(Exception, match="concept mismatch: 1. taller crest"):
        server.visual_gate_check("demo_ship", m, "", "entity")
    out = json.loads(server.visual_gate_check("demo_ship", m, "", "entity"))
    assert out["passed"] and out["concept_compared"] and out["critique_notes"] == []
