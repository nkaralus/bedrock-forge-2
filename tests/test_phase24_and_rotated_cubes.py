"""Unit tests for Phase 2.4 RAM tripwire + single-slot heavy-job queue and Phase 1.5 rotated-cube parity."""
from __future__ import annotations

from pathlib import Path

import pytest

from bedrock_forge_2 import geometry, render, worker_manager


def test_phase24_ram_tripwire_and_single_slot_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 2048)
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 0)
    with pytest.raises(worker_manager.ResourceTripwireError, match="RAM_TRIPWIRE"):
        worker_manager.try_acquire_heavy_job("job_low_ram", min_free_ram_mb=3584)

    monkeypatch.setattr(worker_manager, "free_ram_mb", lambda: 8192)
    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 1024)
    with pytest.raises(worker_manager.ResourceTripwireError, match="VRAM_TRIPWIRE"):
        worker_manager.try_acquire_heavy_job("job_high_vram", max_active_vram_mb=512)

    monkeypatch.setattr(worker_manager, "active_gpu_process_vram_mb", lambda: 0)
    first = worker_manager.try_acquire_heavy_job("job_1")
    try:
        assert first["status"] == "ACQUIRED"
        assert first["free_ram_mb"] == 8192
        second = worker_manager.try_acquire_heavy_job("job_2")
        assert second["status"] == "PASS_QUEUED"
        assert second["done"] is False
        assert second["active_job"] == "job_1"
    finally:
        worker_manager.release_heavy_job("job_1")
        worker_manager.release_heavy_job("job_2")

    # Slot is free again after release
    third = worker_manager.try_acquire_heavy_job("job_3")
    try:
        assert third["status"] == "ACQUIRED"
    finally:
        worker_manager.release_heavy_job("job_3")


def test_phase15_rotated_cube_parity_xyz(tmp_path: Path) -> None:
    doc = {
        "format_version": "1.12.0",
        "minecraft:geometry": [{
            "description": {
                "identifier": "geometry.rotated_parity",
                "texture_width": 64,
                "texture_height": 64,
                "visible_bounds_width": 3.0,
                "visible_bounds_height": 3.0,
                "visible_bounds_offset": [0, 1.5, 0],
            },
            "bones": [{
                "name": "root",
                "pivot": [0, 8, 0],
                "cubes": [
                    {"origin": [-3, 6, -3], "size": [6, 4, 6], "uv": [0, 0], "pivot": [0, 8, 0], "rotation": [35, 0, 0]},
                    {"origin": [-2, 10, -2], "size": [4, 4, 4], "uv": [24, 0], "pivot": [0, 12, 0], "rotation": [0, 45, 0]},
                    {"origin": [-2, 14, -2], "size": [4, 4, 4], "uv": [0, 16], "pivot": [0, 16, 0], "rotation": [0, 0, -30]},
                ],
            }],
        }],
    }
    report = geometry.validate(doc, kind="entity")
    assert report.ok, report.errors

    geo = geometry.geometry_of(doc)
    rows = geometry.cube_world_corners(geo)
    assert len(rows) == 3
    # Every rotated cube produces 8 finite world corners used identically by geometry.validate and render.py
    for _, _, pts in rows:
        assert len(pts) == 8
        aabb = geometry.aabb_of_corners(pts)
        assert aabb[3] > aabb[0] and aabb[4] > aabb[1] and aabb[5] > aabb[2]

    out_png = tmp_path / "rotated_views.png"
    res = render.render_sheet(doc, out_png)
    assert out_png.is_file()
    assert len(res["views"]) == 4
