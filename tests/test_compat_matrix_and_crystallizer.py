from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

MULE_ROOT = Path(__file__).resolve().parent.parent.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import ensure_rag2_db


def _load_script(name: str):
    p = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_cmc_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_cmc_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_bundle(bdir: Path, slug: str, min_eng: list[int], block_id: str, geo_id: str) -> None:
    bdir.mkdir(parents=True, exist_ok=True)
    mc = bdir / f"{slug}_v1.0.0.mcaddon"
    with zipfile.ZipFile(mc, "w") as zf:
        zf.writestr("BP/manifest.json", json.dumps({"header": {"min_engine_version": min_eng}, "modules": [{"type": "script", "entry": "scripts/main.js"}]}))
        zf.writestr("RP/manifest.json", json.dumps({"header": {"min_engine_version": min_eng}}))
        zf.writestr(f"BP/blocks/{block_id.split(':')[-1]}.json", json.dumps({"minecraft:block": {"description": {"identifier": block_id}}}))
        zf.writestr(f"RP/models/blocks/{geo_id.split('.')[-1]}.geo.json", json.dumps({"minecraft:geometry": [{"description": {"identifier": geo_id}}]}))
    (bdir / "STORE_LISTING_SPEC.json").write_text(json.dumps({"slug": slug, "version": "1.0.0"}), encoding="utf-8")


def test_compat_matrix_detects_collisions_and_clean_packs(tmp_path: Path) -> None:
    cm = _load_script("compat_matrix")
    # 1. Clean disjoint bundles
    clean_dir = tmp_path / "clean"
    _make_bundle(clean_dir / "pack_a_v1.0.0", "pack_a", [1, 21, 90], "pa:lamp", "geometry.pa_lamp")
    _make_bundle(clean_dir / "pack_b_v1.0.0", "pack_b", [1, 26, 30], "pb:slab", "geometry.pb_slab")

    res = cm.build_compat_matrix(clean_dir)
    assert res["ok"] is True
    assert res["all_compatible"] is True
    assert res["tested_world_min_engine"] == [1, 26, 30]
    assert (clean_dir / "COMPATIBILITY_MATRIX.json").is_file()
    spec_a = json.loads((clean_dir / "pack_a_v1.0.0" / "STORE_LISTING_SPEC.json").read_text(encoding="utf-8"))
    assert "pack_b_v1.0.0" in spec_a["compatible_with"]
    assert spec_a["conflicts"] == []
    assert (clean_dir / "pack_a_v1.0.0" / "SHA256SUMS.txt").is_file()

    # 2. Synthetic collision on block_ids and rp_geometries
    col_dir = tmp_path / "collide"
    _make_bundle(col_dir / "pack_x_v1.0.0", "pack_x", [1, 21, 0], "shared:block", "geometry.shared")
    _make_bundle(col_dir / "pack_y_v1.0.0", "pack_y", [1, 21, 0], "shared:block", "geometry.shared")

    res_col = cm.build_compat_matrix(col_dir)
    assert res_col["all_compatible"] is False
    assert "block_ids" in res_col["global_collisions"]
    assert "rp_geometries" in res_col["global_collisions"]


def test_crystallize_tests_generates_regression_file(tmp_path: Path) -> None:
    ct = _load_script("crystallize_tests")
    pdir = tmp_path / "patches"
    pdir.mkdir()
    (pdir / "sample_verified.patch").write_text(
        "+++ b/pack_RP/models/entity/corsair_skiff.geo.json\n+++ b/pack_RP/animations/aether_mining_tool.animation.json\n",
        encoding="utf-8",
    )
    dbp = tmp_path / "rag2.sqlite"
    conn = ensure_rag2_db(dbp)
    conn.execute(
        "INSERT INTO pure_steel (id, bloom_id, tool_name, error_code, title, root_cause_rule, promoted_at) VALUES ('p1', 'b1', 'apply_addon_patch', 'MIRROR_INFLATE_TRAP', 't', 'r', '2026-12-13T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    out_f = tmp_path / "test_out.py"
    res = ct.crystallize_tests(patches_dir=pdir, db_path=dbp, out_test_file=out_f)
    assert res["ok"] is True
    assert res["cases_crystallized"] >= 3
    txt = out_f.read_text(encoding="utf-8")
    assert "test_crystallized_corsair_skiff_pivot_socket_detach" in txt
    assert "test_crystallized_aether_mining_tool_compound_kinematic_clip" in txt
