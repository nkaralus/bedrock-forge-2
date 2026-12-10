import json
from pathlib import Path

from bedrock_forge_2 import preflight


def _w(root: Path, rel: str, data):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _item(root, ident="t:gem", cat="items", icon="gem"):
    desc = {"identifier": ident}
    if cat:
        desc["menu_category"] = {"category": cat}
    _w(root, "BP/items/gem.json", {"minecraft:item": {"description": desc, "components": {"minecraft:icon": icon}}})


def test_clean_pack_passes(tmp_path):
    _item(tmp_path)
    _w(tmp_path, "RP/texts/en_US.lang", "item.t:gem=Gem\n")
    _w(tmp_path, "RP/textures/item_texture.json", {"texture_data": {"gem": {"textures": "textures/items/gem"}}})
    _w(tmp_path, "RP/textures/items/gem.png", "x")
    assert preflight.run_preflight(tmp_path) == []


def test_missing_lang_texture_and_category(tmp_path):
    _item(tmp_path, cat=None)
    _w(tmp_path, "RP/textures/item_texture.json", {"texture_data": {"gem": {"textures": "textures/items/gem"}}})
    errs = preflight.run_preflight(tmp_path)
    assert any(e.startswith("lang:") for e in errs)
    assert any("not found on disk" in e for e in errs)
    assert any(e.startswith("menu_category:") for e in errs)


def test_raw_key_value_and_bad_category(tmp_path):
    _item(tmp_path, cat="weapons")
    _w(tmp_path, "RP/texts/en_US.lang", "item.t:gem=item.t:gem\n")
    errs = preflight.run_preflight(tmp_path)
    assert any("no readable display name" in e for e in errs)
    assert any("not in" in e for e in errs)


def test_entity_texture_and_name(tmp_path):
    _w(tmp_path, "BP/entities/m.json", {"minecraft:entity": {"description": {"identifier": "t:m"}}})
    _w(tmp_path, "RP/entity/m.json", {"minecraft:client_entity": {"description": {"textures": {"default": "textures/entity/m"}}}})
    errs = preflight.run_preflight(tmp_path)
    assert any("entity.t:m.name" in e for e in errs) and any("textures/entity/m" in e for e in errs)


def test_script_versions(tmp_path):
    def mf(ver, eng):
        _w(tmp_path, "BP/manifest.json", {"header": {"min_engine_version": eng},
                                          "dependencies": [{"module_name": "@minecraft/server", "version": ver}]})
    mf("1.15.0-beta", [1, 21, 0])
    assert any("-beta" in e for e in preflight.run_preflight(tmp_path))
    mf("1.15.0", [1, 20, 0])
    assert any("below" in e for e in preflight.run_preflight(tmp_path))
    mf("1.15.0", [1, 21, 0])
    assert preflight.run_preflight(tmp_path) == []
    old = dict(preflight.API_MIN_ENGINE)
    preflight.API_MIN_ENGINE[("@minecraft/server", "1.15.0")] = (1, 21, 60)
    try:
        assert any("needs min_engine_version" in e for e in preflight.run_preflight(tmp_path))
    finally:
        preflight.API_MIN_ENGINE.clear(); preflight.API_MIN_ENGINE.update(old)
