"""package_pack side effects are explicit (bump / deploy flags), dist/ is replaced atomically, project_init mints fresh UUIDs,
and preflight enforces a single version source."""
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from bedrock_forge_2 import deploy, eyes, pack, preflight, server


def read(root, rel):
    return json.loads((root / rel).read_text(encoding="utf-8"))


def _ready(project, monkeypatch):
    """A project whose every exported model has a visual pass."""
    M = "src/models/ship.geo.json"
    server.render_rig_views("demo_ship", M)
    server.export_model("demo_ship", M, "ship")
    monkeypatch.setattr(server, "get_reviewer", lambda: (lambda sheet, q: eyes.Verdict(True, "ok")))
    server.visual_gate_check("demo_ship", M)


def test_bump_false_leaves_manifests_and_build_info_untouched(project, monkeypatch):
    server.project_init("telem_pack", telemetry=True)       # has BP/scripts/forge_build_info.js to protect
    root = project.parent / "telem_pack"
    before = {rel: (root / rel).read_bytes() for rel in ("BP/manifest.json", "RP/manifest.json", pack.BUILD_INFO_SCRIPT)}
    out = pack.package(root, "0.1.0", bump=False)
    assert out == root / "dist" / "telem_pack-0.1.0.mcaddon" and out.is_file()
    assert {rel: (root / rel).read_bytes() for rel in before} == before
    with pytest.raises(ValueError, match="bump=false"):
        pack.package(root, "0.9.0", bump=False)
    assert pack.package(root, "0.1.0").name == "telem_pack-0.1.1.mcaddon"      # default still bumps


def test_package_pack_defaults_bump_true_and_deploy_false_skips_com_mojang(project, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _ready(project, monkeypatch)
    called = []
    monkeypatch.setattr(deploy, "deploy_project", lambda *a, **k: called.append(k) or {"deployed": ["x"]})
    out = json.loads(server.package_pack("demo_ship", "0.1.0"))
    assert out["package"].endswith("demo_ship-0.1.1.mcaddon") and out["bumped"] is True and out["deployed"] is False
    assert "dev_deployed" not in out and called == []
    assert not any(Path(os.environ["FORGE2_COM_MOJANG"]).iterdir())
    again = json.loads(server.package_pack("demo_ship", "0.1.1", bump=False, deploy=False))
    assert again["package"].endswith("demo_ship-0.1.1.mcaddon") and again["bumped"] is False
    assert read(project, "BP/manifest.json")["header"]["version"] == [0, 1, 1]


def test_deploy_true_with_bump_false_still_refuses_an_unbumped_build(project, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    _ready(project, monkeypatch)
    out = json.loads(server.package_pack("demo_ship", "0.1.0", deploy=True))
    assert out["dev_deployed"]
    good = project / "dist" / "demo_ship-0.1.1.mcaddon"
    assert good.is_file()
    with pytest.raises(deploy.DeployError, match="unbumped build refused"):
        server.package_pack("demo_ship", "0.1.1", bump=False, deploy=True)
    assert good.is_file()                                              # refused BEFORE anything was built or replaced


def test_failed_package_keeps_the_last_good_archive_and_restores_manifests(project, monkeypatch):
    good = pack.package(project, "0.1.0")
    good_bytes = good.read_bytes()
    manifests_before = {rel: (project / rel).read_bytes() for rel in ("BP/manifest.json", "RP/manifest.json")}

    class Boom(zipfile.ZipFile):
        def write(self, *a, **k):
            raise OSError("disk full")
    monkeypatch.setattr(pack.zipfile, "ZipFile", Boom)
    with pytest.raises(OSError, match="disk full"):
        pack.package(project, "0.1.0")
    monkeypatch.undo()
    assert good.is_file() and good.read_bytes() == good_bytes
    assert sorted(p.name for p in (project / "dist").iterdir()) == [good.name]      # no temp file, no wiped archive
    assert {rel: (project / rel).read_bytes() for rel in manifests_before} == manifests_before   # bump rolled back
    newer = pack.package(project, "0.1.0")
    assert newer.name == "demo_ship-0.1.2.mcaddon" and not good.exists()           # superseded only after success


def test_a_fence_failure_never_wipes_dist_or_bumps(project):
    good = pack.package(project, "0.1.0")
    (project / "RP" / "models" / "entity").mkdir(parents=True, exist_ok=True)
    (project / "RP" / "models" / "entity" / "p.geo.json").write_text('{"minecraft:geometry":[{"description":{"identifier":"minecraft:player"}}]}')
    ver_before = read(project, "BP/manifest.json")["header"]["version"]
    with pytest.raises(Exception):
        pack.package(project, "0.1.0")
    assert good.is_file() and read(project, "BP/manifest.json")["header"]["version"] == ver_before


def test_two_project_inits_of_the_same_name_get_distinct_uuids(env):
    def uuids(root):
        bp, rp = read(root, "BP/manifest.json"), read(root, "RP/manifest.json")
        return ([bp["header"]["uuid"], rp["header"]["uuid"], rp["modules"][0]["uuid"]]
                + [m["uuid"] for m in bp["modules"]])
    server.project_init("same_name", telemetry=True)
    root = env / "projects" / "same_name"
    first = uuids(root)
    assert len(set(first)) == len(first) == 5      # BP header, RP header, RP module, BP data + script modules
    for p in (root,):
        import shutil
        shutil.rmtree(p)
    server.project_init("same_name", telemetry=True)
    second = uuids(root)
    assert not set(first) & set(second)
    with pytest.raises(Exception):
        server.project_init("same_name")                               # re-init is refused, UUIDs are never regenerated
    assert uuids(root) == second
    bp = read(root, "BP/manifest.json")                                # script module + deps are still included by default with telemetry
    assert any(m["type"] == "script" for m in bp["modules"]) and any(d.get("module_name") == "@minecraft/server" for d in bp["dependencies"])


def test_script_module_uuid_is_reused_never_regenerated(env):
    server.project_init("reuse_pack", telemetry=True)
    bp = read(env / "projects" / "reuse_pack", "BP/manifest.json")
    sid = next(m["uuid"] for m in bp["modules"] if m["type"] == "script")
    assert pack.script_module_uuid_of(bp) == sid
    assert pack.script_module_uuid_of({"modules": [{"type": "data", "uuid": "x"}]}) != pack.script_module_uuid_of({"modules": []})


# ------------------------------------------------------------------ preflight: one version source
def _scripts(root: Path, **files):
    d = root / "BP" / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (d / f"{name}.js").write_text(text, encoding="utf-8")


def test_preflight_rejects_hardcoded_version_literals_in_banner_calls(project):
    _scripts(project,
             main='import "./forge_build_info.js";\ntelLog("load", "info", { pack: "x", version: "0.1.5", emitTick: false });\n',
             other='announce({ "version": "2.0.0" });\nbanner(`1.2.3`);\n',
             forge_build_info='export const BUILD = { "version": "0.1.0" };\nannounce(BUILD);\n')
    errs = preflight.check_version_literals(project)
    assert len(errs) == 3 and all(e.startswith("version: BP/scripts/") for e in errs)
    assert any("main.js:2" in e and "0.1.5" in e and "BUILD.version" in e for e in errs)
    assert not any(e.startswith("version: BP/scripts/forge_build_info.js") for e in errs)           # the generated file is exempt
    assert any(e.startswith("version:") for e in preflight.run_preflight(project))


def test_preflight_accepts_build_info_and_ignores_comments_and_other_literals(project):
    _scripts(project,
             main='import { BUILD } from "./forge_build_info.js";\n// telLog("load", "info", { version: "0.1.5" })\n'
                  'telLog("load", "info", { version: BUILD.version, api: "2.10.0" });\nconst note = "see 0.1.5";\n/* banner("9.9.9") */\n')
    assert preflight.check_version_literals(project) == []
