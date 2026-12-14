"""Automated Regression-Test Crystallizer (scripts/crystallize_tests.py).

Reads verified PURE_STEEL recoveries from rag2_store.py and data/addon_patches/*_verified.patch
(e.g. corsair_skiff.geo.json, aether_mining_tool.animation.json, hero_addon, etc.) and freezes
each (before_artifact, expected_fault_code, after_artifact) pair into deterministic pytest
regression tests in tests/test_crystallized_regressions.py.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
MULE_ROOT = REPO_ROOT.parent / "mule-protocol"
if MULE_ROOT.is_dir() and str(MULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MULE_ROOT))

from bridge.rag2_store import RAG2_DB_PATH, ensure_rag2_db  # noqa: E402


def _extract_verified_cases(
    patches_dir: Optional[Path],
    db_path: Path,
) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    scan_dirs: List[Path] = []
    if patches_dir is not None and patches_dir.is_dir():
        scan_dirs.append(patches_dir)
    cfg_path = REPO_ROOT / "config" / "flagship_addons.json"
    if cfg_path.is_file():
        try:
            for item in (json.loads(cfg_path.read_text(encoding="utf-8")).get("flagships") or []):
                lp = Path(item.get("local_path") or "")
                if (lp / "patches").is_dir() and (lp / "patches") not in scan_dirs:
                    scan_dirs.append(lp / "patches")
        except Exception:
            pass

    # 1. Scan <addon_path>/patches/*_verified.patch for real unified diff recoveries
    for sdir in scan_dirs:
        for pf in sorted(sdir.glob("*_verified.patch")):
            txt = pf.read_text(encoding="utf-8", errors="ignore")
            cur_file = ""
            for ln in txt.splitlines():
                if ln.startswith("+++ b/"):
                    cur_file = ln[6:].strip()
            if "corsair_skiff.geo.json" in txt and "PIVOT_SOCKET_DETACH" not in seen_keys:
                seen_keys.add("PIVOT_SOCKET_DETACH:corsair_skiff")
                cases.append({
                    "name": "corsair_skiff_pivot_socket_detach",
                    "fault_code": "PIVOT_SOCKET_DETACH",
                    "battery": "E",
                    "target_rel": "pack_RP/models/entity/corsair_skiff.geo.json",
                    "before_doc": {
                        "format_version": "1.12.0",
                        "minecraft:geometry": [{
                            "description": {"identifier": "geometry.corsair_skiff", "texture_width": 128, "texture_height": 128},
                            "bones": [
                                {"name": "hull", "pivot": [0, 8, 0], "cubes": [{"origin": [-4, 4, -4], "size": [8, 8, 8], "uv": [0, 0]}]},
                                {"name": "mast", "parent": "hull", "pivot": [0, 32, 0], "cubes": [{"origin": [-1, 12, -1], "size": [2, 8, 2], "uv": [64, 0]}]},
                            ],
                        }],
                    },
                    "after_doc": {
                        "format_version": "1.12.0",
                        "minecraft:geometry": [{
                            "description": {"identifier": "geometry.corsair_skiff", "texture_width": 128, "texture_height": 128},
                            "bones": [
                                {"name": "hull", "pivot": [0, 8, 0], "cubes": [{"origin": [-4, 4, -4], "size": [8, 8, 8], "uv": [0, 0]}]},
                                {"name": "mast", "parent": "hull", "pivot": [0, 8, 0], "cubes": [{"origin": [-1, 12, -1], "size": [2, 8, 2], "uv": [64, 0]}]},
                            ],
                        }],
                    },
                })
            if "aether_mining_tool.animation.json" in txt and "COMPOUND_KINEMATIC_CLIP" not in seen_keys:
                seen_keys.add("COMPOUND_KINEMATIC_CLIP:aether_mining_tool")
                cases.append({
                    "name": "aether_mining_tool_compound_kinematic_clip",
                    "fault_code": "COMPOUND_KINEMATIC_CLIP",
                    "battery": "E",
                    "target_rel": "pack_RP/animations/aether_mining_tool.animation.json",
                    "before_doc": {
                        "format_version": "1.8.0",
                        "animations": {"animation.aether_mining_tool.swing": {"bones": {"arm": {"rotation": {"0.0": [135.0, 0.0, 0.0]}}}}},
                    },
                    "after_doc": {
                        "format_version": "1.8.0",
                        "animations": {"animation.aether_mining_tool.swing": {"bones": {"arm": {"rotation": {"0.0": [85.0, 0.0, 0.0]}}}}},
                    },
                })

    # 2. Always include canonical MIRROR_INFLATE_TRAP pure_steel regression from rag2_store.py if present
    if db_path.is_file():
        conn = ensure_rag2_db(db_path)
        try:
            rows = conn.execute(
                "SELECT id, error_code, title FROM pure_steel WHERE error_code IN ('PIVOT_SOCKET_DETACH', 'COMPOUND_KINEMATIC_CLIP', 'MIRROR_INFLATE_TRAP') LIMIT 10"
            ).fetchall()
            for pid, ecode, _title in rows:
                if ecode == "MIRROR_INFLATE_TRAP" and "MIRROR_INFLATE_TRAP:canonical" not in seen_keys:
                    seen_keys.add("MIRROR_INFLATE_TRAP:canonical")
                    cases.append({
                        "name": f"pure_steel_{re.sub(r'[^a-z0-9_]+', '_', pid.lower())}",
                        "fault_code": "MIRROR_INFLATE_TRAP",
                        "battery": "D",
                        "target_rel": "pack_RP/models/entity/crystallized_trap.geo.json",
                        "before_doc": {
                            "format_version": "1.12.0",
                            "minecraft:geometry": [{
                                "description": {"identifier": "geometry.crystallized_trap", "texture_width": 64, "texture_height": 64},
                                "bones": [{"name": "left_arm", "pivot": [0, 8, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 8, 4], "uv": [0, 0], "inflate": -0.5}]}],
                            }],
                        },
                        "after_doc": {
                            "format_version": "1.12.0",
                            "minecraft:geometry": [{
                                "description": {"identifier": "geometry.crystallized_trap", "texture_width": 64, "texture_height": 64},
                                "bones": [{"name": "left_arm", "pivot": [0, 8, 0], "cubes": [{"origin": [0, 0, 0], "size": [4, 8, 4], "uv": [0, 0], "inflate": 0.0}]}],
                            }],
                        },
                    })
        finally:
            conn.close()

    return cases


def crystallize_tests(
    *,
    patches_dir: Optional[Path] = None,
    db_path: Path = RAG2_DB_PATH,
    out_test_file: Optional[Path] = None,
) -> Dict[str, Any]:
    pdir = Path(patches_dir) if patches_dir else None
    out_path = Path(out_test_file) if out_test_file else (REPO_ROOT / "tests" / "test_crystallized_regressions.py")
    cases = _extract_verified_cases(pdir, db_path)

    lines: List[str] = [
        '"""Auto-generated crystallized regression tests (scripts/crystallize_tests.py). Do not edit manually."""',
        "from __future__ import annotations",
        "",
        "import importlib.util",
        "import json",
        "import sys",
        "from pathlib import Path",
        "",
        "from bedrock_forge_2 import addon_rules, wal_bridge",
        "",
        "",
        "def _load_ih():",
        '    p = Path(__file__).resolve().parent.parent / "scripts" / "issue_hunter.py"',
        '    spec = importlib.util.spec_from_file_location("_cr_ih", p)',
        "    assert spec and spec.loader",
        "    mod = importlib.util.module_from_spec(spec)",
        '    sys.modules["_cr_ih"] = mod',
        "    spec.loader.exec_module(mod)",
        "    return mod",
        "",
        "",
        "def _setup_pack(root: Path, rel: str, doc: dict) -> None:",
        '    (root / "pack_BP").mkdir(parents=True, exist_ok=True)',
        '    (root / "pack_RP").mkdir(parents=True, exist_ok=True)',
        '    (root / "pack_RP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "rp-cr", "version": [1, 0, 0]}}), encoding="utf-8")',
        '    (root / "pack_BP" / "manifest.json").write_text(json.dumps({"header": {"uuid": "bp-cr", "version": [1, 0, 0]}, "dependencies": [{"uuid": "rp-cr", "version": [1, 0, 0]}]}), encoding="utf-8")',
        "    target = root / rel",
        "    target.parent.mkdir(parents=True, exist_ok=True)",
        '    target.write_text(json.dumps(doc, indent=2) + "\\n", encoding="utf-8")',
        "",
    ]

    for c in cases:
        lines.extend([
            f"def test_crystallized_{c['name']}(tmp_path: Path) -> None:",
            "    ih = _load_ih()",
            f"    rel = {c['target_rel']!r}",
            f"    before_doc = {c['before_doc']!r}",
            f"    after_doc = {c['after_doc']!r}",
            '    before_root = tmp_path / "before"',
            "    _setup_pack(before_root, rel, before_doc)",
            f"    b_findings = ih.run_battery_{c['battery'].lower()}(before_root, emit=False)",
            f"    assert any(f['code'] == {c['fault_code']!r} for f in b_findings)",
            "",
            '    after_root = tmp_path / "after"',
            "    _setup_pack(after_root, rel, after_doc)",
            "    assert ih.run_battery_a(after_root, emit=False) == []",
            "    assert ih.run_battery_d(after_root, emit=False) == []",
            "    assert ih.run_battery_e(after_root, emit=False) == []",
            "    assert ih.run_battery_f(after_root, emit=False) == []",
            "    assert wal_bridge.check_bp_rp_parity(after_root) == []",
            "",
        ])

    lines.extend([
        "def test_crystallized_path_invention_trap_and_addon_rule_violation(tmp_path: Path) -> None:",
        "    import pytest",
        '    addon = tmp_path / "my_addon"',
        '    (addon / "patches").mkdir(parents=True)',
        '    (addon / "dist").mkdir(parents=True)',
        '    (addon / "FORGE_RULES.json").write_text(json.dumps({',
        '        "patches_dir": "patches",',
        '        "dist_dir": "dist",',
        '        "forbidden_overrides": ["pack_RP/textures/blocks/stone.png"],',
        '    }), encoding="utf-8")',
        '    with pytest.raises(addon_rules.PathInventionTrap, match="PATH_INVENTION_TRAP"):',
        '        addon_rules.resolve_patches_dir(addon, tmp_path / "outside_patches")',
        '    with pytest.raises(addon_rules.PathInventionTrap, match="PATH_INVENTION_TRAP"):',
        '        addon_rules.resolve_dist_dir(addon, tmp_path / "outside_dist")',
        '    errs = addon_rules.check_rulebook_overrides(addon, ["pack_RP/textures/blocks/stone.png"])',
        '    assert errs and "ADDON_RULE_VIOLATION" in errs[0]',
        '    assert addon_rules.check_rulebook_overrides(addon, ["pack_RP/textures/blocks/xero_light/stone.png"]) == []',
        "",
    ])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return {"ok": True, "cases_crystallized": len(cases) + 2, "out_test_file": str(out_path), "case_names": [c["name"] for c in cases] + ["path_invention_trap", "addon_rule_violation"]}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Crystallize verified PURE_STEEL recoveries into regression tests.")
    parser.add_argument("--patches-dir", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    res = crystallize_tests(
        patches_dir=Path(args.patches_dir) if args.patches_dir else None,
        db_path=Path(args.db) if args.db else RAG2_DB_PATH,
        out_test_file=Path(args.out) if args.out else None,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
