"""Auto-generated crystallized regression tests (scripts/crystallize_tests.py). Do not edit manually."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from bedrock_forge_2 import wal_bridge


def _load_ih():
    p = Path(__file__).resolve().parent.parent / "scripts" / "issue_hunter.py"
    spec = importlib.util.spec_from_file_location("_cr_ih", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_cr_ih"] = mod
    spec.loader.exec_module(mod)
    return mod


def _setup_pack(root: Path, rel: str, doc: dict) -> None:
    (root / "pack_BP").mkdir(parents=True, exist_ok=True)
    (root / "pack_RP").mkdir(parents=True, exist_ok=True)
    (root / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-cr", "version": [1, 0, 0]}}), encoding="utf-8")
    (root / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-cr", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-cr", "version": [1, 0, 0]}]}), encoding="utf-8")
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

def test_crystallized_corsair_skiff_pivot_socket_detach(tmp_path: Path) -> None:
    ih = _load_ih()
    rel = 'pack_RP/models/entity/corsair_skiff.geo.json'
    before_doc = {'format_version': '1.12.0', 'minecraft:geometry': [{'description': {'identifier': 'geometry.corsair_skiff', 'texture_width': 128, 'texture_height': 128}, 'bones': [{'name': 'hull', 'pivot': [0, 8, 0], 'cubes': [{'origin': [-4, 4, -4], 'size': [8, 8, 8], 'uv': [0, 0]}]}, {'name': 'mast', 'parent': 'hull', 'pivot': [0, 32, 0], 'cubes': [{'origin': [-1, 12, -1], 'size': [2, 8, 2], 'uv': [64, 0]}]}]}]}
    after_doc = {'format_version': '1.12.0', 'minecraft:geometry': [{'description': {'identifier': 'geometry.corsair_skiff', 'texture_width': 128, 'texture_height': 128}, 'bones': [{'name': 'hull', 'pivot': [0, 8, 0], 'cubes': [{'origin': [-4, 4, -4], 'size': [8, 8, 8], 'uv': [0, 0]}]}, {'name': 'mast', 'parent': 'hull', 'pivot': [0, 8, 0], 'cubes': [{'origin': [-1, 12, -1], 'size': [2, 8, 2], 'uv': [64, 0]}]}]}]}
    before_root = tmp_path / "before"
    _setup_pack(before_root, rel, before_doc)
    b_findings = ih.run_battery_e(before_root, emit=False)
    assert any(f['code'] == 'PIVOT_SOCKET_DETACH' for f in b_findings)

    after_root = tmp_path / "after"
    _setup_pack(after_root, rel, after_doc)
    assert ih.run_battery_a(after_root, emit=False) == []
    assert ih.run_battery_d(after_root, emit=False) == []
    assert ih.run_battery_e(after_root, emit=False) == []
    assert ih.run_battery_f(after_root, emit=False) == []
    assert wal_bridge.check_bp_rp_parity(after_root) == []

def test_crystallized_aether_mining_tool_compound_kinematic_clip(tmp_path: Path) -> None:
    ih = _load_ih()
    rel = 'pack_RP/animations/aether_mining_tool.animation.json'
    before_doc = {'format_version': '1.8.0', 'animations': {'animation.aether_mining_tool.swing': {'bones': {'arm': {'rotation': {'0.0': [135.0, 0.0, 0.0]}}}}}}
    after_doc = {'format_version': '1.8.0', 'animations': {'animation.aether_mining_tool.swing': {'bones': {'arm': {'rotation': {'0.0': [85.0, 0.0, 0.0]}}}}}}
    before_root = tmp_path / "before"
    _setup_pack(before_root, rel, before_doc)
    b_findings = ih.run_battery_e(before_root, emit=False)
    assert any(f['code'] == 'COMPOUND_KINEMATIC_CLIP' for f in b_findings)

    after_root = tmp_path / "after"
    _setup_pack(after_root, rel, after_doc)
    assert ih.run_battery_a(after_root, emit=False) == []
    assert ih.run_battery_d(after_root, emit=False) == []
    assert ih.run_battery_e(after_root, emit=False) == []
    assert ih.run_battery_f(after_root, emit=False) == []
    assert wal_bridge.check_bp_rp_parity(after_root) == []
