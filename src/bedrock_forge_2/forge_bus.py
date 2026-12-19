"""Multi-subnet engine-telemetry-bus (subnetbus) router for bedrock-forge-2.

Subnets:
  10.2.1.0/24  Worker & VRAM Lease Bus (%Invoker .10, legacy %Gemma26B/%DeepSeek14B/%Qwen8B, plus a tag per loaded model via register_worker)
  10.2.2.0/24  Live FORGE_TEL Telemetry Bus
  10.2.3.0/24  3D Rig, Sub-Cube & UV Bus (AABB spatial checks)
  10.2.4.0/24  File & Pack Write Bus (PathGuard)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from subnetbus import AABB, Action, PathGuard, Registry, check_all

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/](.*)$")


def resolve_host_path(path_str: str, platform: Optional[str] = None) -> str:
    """Map Windows drive paths (e.g. C:\\...) to FORGE2_WIN_MOUNT (/mnt/win/...) when running on Linux."""
    if (platform or sys.platform) != "linux":
        return path_str
    m = _WIN_DRIVE_RE.match(path_str.strip())
    if not m:
        return path_str
    mount = os.environ.get("FORGE2_WIN_MOUNT", "/mnt/win").rstrip("/")
    rel = m.group(1).replace("\\", "/")
    return f"{mount}/{rel}" if rel else mount

_WORKER_TAG_RE = re.compile(r"%[A-Z][A-Za-z0-9]{0,63}", re.ASCII)   # the subnetbus registry NAME_RE

SUBNET_WORKERS = "10.2.1.0/24"
SUBNET_TELEMETRY = "10.2.2.0/24"
SUBNET_GEOMETRY = "10.2.3.0/24"
SUBNET_FILES = "10.2.4.0/24"

WORKER_IPS: Dict[str, str] = {
    "%Invoker": "10.2.1.10",
    "%Gemma26B": "10.2.1.11",
    "%DeepSeek14B": "10.2.1.12",
    "%Qwen8B": "10.2.1.13",
    "%Hotrod30B": "10.2.1.14",
}


class ForgeBus:
    """Unified 4-subnet subnetbus gatekeeper for workers, telemetry, 3D AABBs, and pack writes."""

    def __init__(self) -> None:
        self.registry = Registry()
        self.registry.add_subnet(SUBNET_WORKERS, label="workers-vram-lease")
        self.registry.add_subnet(SUBNET_TELEMETRY, label="forge-telemetry")
        self.registry.add_subnet(SUBNET_GEOMETRY, label="3d-rig-aabb")
        self.registry.add_subnet(SUBNET_FILES, label="pack-file-writes")
        for node in WORKER_IPS:
            self.registry.allocate(node, SUBNET_WORKERS)
        self.workers = set(WORKER_IPS)   # legacy tags plus any tag register_worker() added
        self.active_gpu_worker: Optional[str] = None
        self._seq = 0x3000

    def _block(self, subnet: str, op: str, target: str) -> Dict[str, Any]:
        self._seq += 1
        node = self.registry.get(target)
        ref = node.ip if node is not None else subnet
        return {
            "frame_id": f"0x{self._seq & 0xFFFF:04x}",
            "time_slot": "SLOT_3_EXECUTE",
            "subnet": subnet,
            "op": op,
            "target": target,
            "ref": ref,
            "exclude": ["untyped_variables", "cross_subnet_queries"],
        }

    def register_worker(self, worker: str) -> str:
        """Register a worker tag derived from the loaded model name (e.g. '%QwenForgeV1Q4KM'). Idempotent."""
        if not _WORKER_TAG_RE.fullmatch(worker):
            raise ValueError(f"invalid worker tag {worker!r}")
        if worker not in self.workers:
            if self.registry.get(worker) is None:
                self.registry.allocate(worker, SUBNET_WORKERS)
            self.workers.add(worker)
        return worker

    def acquire_worker(self, worker: str) -> Any:
        """Gate a GPU worker start via subnetbus check_all (GI_1/GI_2) + single active GPU lease."""
        if worker not in self.workers:
            raise ValueError(f"unregistered worker {worker!r}")
        if self.active_gpu_worker is not None and self.active_gpu_worker != worker:
            raise RuntimeError(f"GPU lease busy with {self.active_gpu_worker}; release before starting {worker}")
        blk = self._block(SUBNET_WORKERS, "acquire_worker", worker)
        verdict = check_all(self.registry, blk, Action())
        if not verdict.ok:
            raise RuntimeError(f"subnetbus {verdict.failed.gate}: {verdict.failed.detail}")
        if not verdict.still_valid(self.registry):
            raise RuntimeError("subnetbus TOCTOU: worker registry mutated")
        self.active_gpu_worker = worker
        return verdict

    def release_worker(self, worker: str) -> None:
        if self.active_gpu_worker == worker:
            self.active_gpu_worker = None

    def check_cubes(self, cubes: Sequence[Tuple[str, Sequence[float], Sequence[float]]]) -> Dict[str, Any]:
        """Validate 3D rig/cube bounds via subnetbus AABB registry."""
        reg = Registry()
        reg.add_subnet(SUBNET_GEOMETRY, label="3d-rig-aabb")
        for cid, mn, sz in cubes:
            reg.allocate(cid, SUBNET_GEOMETRY)
            reg.set_aabb(cid, AABB(tuple(mn), (mn[0] + sz[0], mn[1] + sz[1], mn[2] + sz[2])))
        return {"subnet": SUBNET_GEOMETRY, "cubes_registered": len(cubes), "ok": True}

    def check_paths(self, root: Path, paths: Sequence[str], fs_op: str = "write") -> bool:
        """Validate project-relative paths with PathGuard + check_all + verdict.still_valid."""
        self.registry.allocate("%PackWrite", SUBNET_FILES) if self.registry.get("%PackWrite") is None else None
        blk = self._block(SUBNET_FILES, "pack_write", "%PackWrite")
        guard = PathGuard(root)
        verdict = check_all(self.registry, blk, Action(paths=tuple(paths), fs_op=fs_op), fs_guard=guard)
        if not verdict.ok:
            raise RuntimeError(f"subnetbus {verdict.failed.gate}: {verdict.failed.detail}")
        return verdict.still_valid(self.registry)

    def summary(self) -> Dict[str, Any]:
        return {
            "subnets": [SUBNET_WORKERS, SUBNET_TELEMETRY, SUBNET_GEOMETRY, SUBNET_FILES],
            "workers": WORKER_IPS,
            "active_gpu_worker": self.active_gpu_worker,
        }


FORGE_BUS = ForgeBus()
