"""Unit tests for GDK-over-UWP com.mojang resolution, FORGE2_COM_MOJANG override, and duplicate-UUID drift."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bedrock_forge_2 import os_profile


def test_gdk_shared_preferred_over_uwp_and_env_override(tmp_path: Path) -> None:
    appdata = tmp_path / "AppData" / "Roaming"
    localapp = tmp_path / "AppData" / "Local"
    gdk_shared = appdata / "Minecraft Bedrock" / "Users" / "Shared" / "games" / "com.mojang"
    uwp = localapp / os_profile.MOJANG_PKG
    override = tmp_path / "custom_com_mojang"
    gdk_shared.mkdir(parents=True)
    uwp.mkdir(parents=True)
    override.mkdir(parents=True)

    # 1. GDK Shared preferred over UWP when both exist
    prof = os_profile.detect({"APPDATA": str(appdata), "LOCALAPPDATA": str(localapp)})
    assert prof.com_mojang == gdk_shared

    # 2. FORGE2_COM_MOJANG override wins over both
    prof_ov = os_profile.detect({
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(localapp),
        "FORGE2_COM_MOJANG": str(override),
    })
    assert prof_ov.com_mojang == override

    # 3. UWP fallback when GDK Shared does not exist
    prof_uwp = os_profile.detect({"APPDATA": str(tmp_path / "no_gdk"), "LOCALAPPDATA": str(localapp)})
    assert prof_uwp.com_mojang == uwp


def test_duplicate_uuid_version_drift_detected(tmp_path: Path) -> None:
    r1 = tmp_path / "shared_com_mojang" / "development_behavior_packs" / "p_bp"
    r2 = tmp_path / "uwp_com_mojang" / "development_behavior_packs" / "p_bp"
    r1.mkdir(parents=True)
    r2.mkdir(parents=True)
    uid = "74bc1048-b730-544b-a069-3f536732e5ee"
    (r1 / "manifest.json").write_text(json.dumps({"header": {"uuid": uid, "version": [0, 2, 1]}}), encoding="utf-8")
    (r2 / "manifest.json").write_text(json.dumps({"header": {"uuid": uid, "version": [0, 2, 0]}}), encoding="utf-8")

    dups = os_profile.find_duplicate_pack_uuids(roots=[tmp_path / "shared_com_mojang", tmp_path / "uwp_com_mojang"], filter_uuids={uid})
    assert len(dups) == 1
    assert {tuple(e["version"]) for e in dups[0]["entries"]} == {(0, 2, 1), (0, 2, 0)}
