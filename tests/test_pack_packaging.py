"""Tests for canonical project layout, versioned <project>-<major>.<minor>.<patch>.mcaddon, auto-bump, and zip root."""
import json
import zipfile

from bedrock_forge_2 import pack


def test_package_versioned_path_auto_bump_and_zip_root(project):
    assert (project / "concepts").is_dir() and (project / "patches").is_dir()
    bp_m = project / "BP/manifest.json"
    rp_m = project / "RP/manifest.json"
    rp_before = json.loads(rp_m.read_text())["header"]["version"]
    bp_before = json.loads(bp_m.read_text())["header"]["version"]
    rp_uuid = json.loads(rp_m.read_text())["header"]["uuid"]
    bp_uuid = json.loads(bp_m.read_text())["header"]["uuid"]

    out1 = pack.package(project, "0.1.0")
    v1 = f"{rp_before[0]}.{rp_before[1]}.{rp_before[2] + 1}"
    assert out1 == project / "dist" / f"demo_ship-{v1}.mcaddon" and out1.is_file()

    rp_after1 = json.loads(rp_m.read_text())
    bp_after1 = json.loads(bp_m.read_text())
    assert rp_after1["header"]["uuid"] == rp_uuid and bp_after1["header"]["uuid"] == bp_uuid
    assert rp_after1["header"]["version"] == [rp_before[0], rp_before[1], rp_before[2] + 1]
    assert bp_after1["header"]["version"] == [bp_before[0], bp_before[1], bp_before[2] + 1]
    assert rp_after1["modules"][0]["version"] == rp_after1["header"]["version"]
    assert bp_after1["modules"][0]["version"] == bp_after1["header"]["version"]
    assert bp_after1["dependencies"][0]["version"] == rp_after1["header"]["version"]

    out2 = pack.package(project, "0.2.0")
    v2 = f"{rp_before[0]}.{rp_before[1]}.{rp_before[2] + 2}"
    assert out2 == project / "dist" / f"demo_ship-{v2}.mcaddon" and out2.is_file()
    assert out2 != out1

    with zipfile.ZipFile(out2) as z:
        names = set(z.namelist())
        assert "BP/manifest.json" in names and "RP/manifest.json" in names
        assert all(n.startswith(("BP/", "RP/")) for n in names)
