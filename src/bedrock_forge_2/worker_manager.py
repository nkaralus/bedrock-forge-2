"""Multi-model discovery and sequential VRAM worker lifecycle for local llama-server instances."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Tuple, TypeVar

from . import os_profile

T = TypeVar("T")

WORKER_PORTS: Tuple[int, ...] = (8080, 8081, 8082)
ROLE_PORTS: Dict[str, int] = {
    "coder": 8080,
    "reasoning": 8080,
    "vision": 8081,
    "router": 8082,
}

MIN_FREE_RAM_MB = 3584      # 3.5 GB pre-flight RAM floor (16 GB system ceiling)
MAX_ACTIVE_VRAM_MB = 512    # 512 MB active GPU process VRAM ceiling before loading heavy model
_ACTIVE_PROCS: Dict[int, subprocess.Popen[bytes]] = {}
_FIFO_QUEUE: Deque[str] = deque()
_FIFO_LOCK = threading.Lock()
_ACTIVE_HEAVY_JOB: Optional[str] = None
_HEAVY_SLOT_LOCK = threading.Lock()


class ResourceTripwireError(RuntimeError):
    """Raised when pre-flight RAM/VRAM ceilings or post-job 0 MB VRAM delta checks fail."""


@dataclass(frozen=True)
class ModelSpec:
    name: str
    path: Path
    mmproj: Optional[Path]
    size_mb: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "path": str(self.path),
            "mmproj": str(self.mmproj) if self.mmproj else None,
            "size_mb": self.size_mb,
        }


def resolve_models_dir(prof: Optional[os_profile.OsProfile] = None) -> Optional[Path]:
    p = prof or os_profile.detect()
    env_dir = os.environ.get("FORGE2_MODELS_DIR")
    if env_dir:
        cand = Path(env_dir)
        if cand.is_dir():
            return cand
    for cand in (Path(p.home.anchor) / "ai-models", p.home / "ai-models", p.repos_base / "ai-models"):
        if cand.is_dir():
            return cand
    return None


def resolve_llama_server(prof: Optional[os_profile.OsProfile] = None) -> Optional[Path]:
    p = prof or os_profile.detect()
    env_exe = os.environ.get("FORGE2_LLAMA_SERVER") or os.environ.get("FORGE2_LLAMA_SERVER_BIN")
    if env_exe and Path(env_exe).is_file():
        return Path(env_exe)
    which_exe = shutil.which("llama-server")
    if which_exe:
        return Path(which_exe)
    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    cand = p.repos_base / "bedrock-settlement-runtime" / "tools" / "llama_vk" / exe_name
    return cand if cand.is_file() else None


def discover_models(models_dir: Optional[Path] = None) -> Dict[str, ModelSpec]:
    from .forge_bus import resolve_host_path
    roots: list[Path] = []
    if models_dir is not None:
        if models_dir.is_dir():
            roots.append(models_dir)
    else:
        p = os_profile.detect()
        cands = [
            resolve_models_dir(p),
            Path(p.home.anchor) / "models",
            p.home / "models",
            Path(resolve_host_path(f"{p.home.anchor}models")),
            Path(resolve_host_path(f"{p.home.anchor}ai-models")),
        ]
        for cand in cands:
            if cand is not None and cand.is_dir() and cand not in roots:
                roots.append(cand)
    if not roots:
        return {}
    all_gguf = sorted(f for r in roots for f in r.rglob("*.gguf"))
    mmprojs = [f for f in all_gguf if f.name.lower().startswith("mmproj")]
    models: Dict[str, ModelSpec] = {}
    for f in all_gguf:
        if f.name.lower().startswith("mmproj"):
            continue
        mm = next((m for m in mmprojs if m.parent == f.parent), None)
        size_mb = max(1, f.stat().st_size // (1024 * 1024))
        models[f.stem] = ModelSpec(name=f.stem, path=f, mmproj=mm, size_mb=size_mb)
    return models


# role -> (name substrings in preference order, substrings that disqualify a model)
ROLE_PREFS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "vision": (("26b", "gemma"), ()),
    "reasoning": (("deepseek", "r1"), ()),
    "coder": (("deepseek", "14b", "qwen"), ()),
    "router": (("qwen",), ("deepseek",)),
}
# Qwen is the workspace guide on :8082; DeepSeek is the on-demand reasoner on :8080; Gemma is the eyes on :8081.
ROLE_PORTS["coder"] = 8082


def match_model(role_or_model: str, inventory: Dict[str, ModelSpec]) -> Tuple[ModelSpec, int]:
    key = role_or_model.strip().lower()
    if not inventory:
        raise RuntimeError("no .gguf models found in models_dir")
    if key in ROLE_PREFS:
        wanted, banned = ROLE_PREFS[key]
        for pat in wanted:
            for name, spec in sorted(inventory.items(), key=lambda kv: kv[1].size_mb):
                if pat in name.lower() and not any(b in name.lower() for b in banned) and (key == "vision" or not spec.mmproj):
                    return spec, ROLE_PORTS[key]
        raise ValueError(f"no model for role {role_or_model!r} in inventory: {sorted(inventory)}")
    for name, spec in inventory.items():
        if key == name.lower() or key in name.lower():
            return spec, ROLE_PORTS["vision"] if spec.mmproj else ROLE_PORTS["reasoning"]
    raise ValueError(f"no model matching {role_or_model!r} in inventory: {sorted(inventory)}")


def free_ram_mb() -> Optional[int]:
    """Available host RAM in MiB, or None when it cannot be read."""
    if os.name == "nt":
        try:
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullAvailPhys // (1024 * 1024))
        except Exception:
            return None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def active_gpu_process_vram_mb() -> Optional[int]:
    """Sum of active GPU compute-process VRAM in MiB from nvidia-smi, or None if unavailable."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
        if out.returncode != 0:
            return None
        total = 0
        for line in out.stdout.strip().splitlines():
            s = line.strip()
            if s and s.isdigit():
                total += int(s)
        return total
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def try_acquire_heavy_job(
    job_id: str,
    *,
    min_free_ram_mb: int = MIN_FREE_RAM_MB,
    max_active_vram_mb: int = MAX_ACTIVE_VRAM_MB,
) -> Dict[str, Any]:
    """Non-blocking single-slot heavy-job gate with pre-flight RAM/VRAM tripwires.

    Returns status='ACQUIRED' when the slot is free and ceilings pass, or
    status='PASS_QUEUED' (done=False) when another heavy job already holds the slot.
    """
    ram = free_ram_mb()
    if ram is not None and ram < min_free_ram_mb:
        raise ResourceTripwireError(f"RAM_TRIPWIRE: free host RAM {ram} MB < {min_free_ram_mb} MB ceiling")
    proc_vram = active_gpu_process_vram_mb()
    if proc_vram is not None and proc_vram > max_active_vram_mb:
        raise ResourceTripwireError(f"VRAM_TRIPWIRE: active GPU process VRAM {proc_vram} MB > {max_active_vram_mb} MB ceiling")
    with _HEAVY_SLOT_LOCK:
        global _ACTIVE_HEAVY_JOB
        if _ACTIVE_HEAVY_JOB is not None and _ACTIVE_HEAVY_JOB != job_id:
            with _FIFO_LOCK:
                if job_id not in _FIFO_QUEUE:
                    _FIFO_QUEUE.append(job_id)
                qpos = len(_FIFO_QUEUE)
            return {
                "status": "PASS_QUEUED",
                "done": False,
                "job_id": job_id,
                "active_job": _ACTIVE_HEAVY_JOB,
                "queue_position": qpos,
            }
        _ACTIVE_HEAVY_JOB = job_id
        return {
            "status": "ACQUIRED",
            "done": False,
            "job_id": job_id,
            "free_ram_mb": ram,
            "active_vram_mb": proc_vram,
        }


def release_heavy_job(job_id: str) -> None:
    """Release the single-slot heavy-job lock held by `job_id`."""
    with _HEAVY_SLOT_LOCK:
        global _ACTIVE_HEAVY_JOB
        if _ACTIVE_HEAVY_JOB == job_id:
            _ACTIVE_HEAVY_JOB = None
        with _FIFO_LOCK:
            if job_id in _FIFO_QUEUE:
                _FIFO_QUEUE.remove(job_id)


def check_preflight_resources(
    ticket_id: str,
    *,
    min_free_ram_mb: int = MIN_FREE_RAM_MB,
    max_active_vram_mb: int = MAX_ACTIVE_VRAM_MB,
    fifo_wait_s: float = 0.0,
) -> Dict[str, Optional[int]]:
    """Enforce Phase 2.4 RAM/VRAM pre-flight tripwire with FIFO queue serialization."""
    with _FIFO_LOCK:
        _FIFO_QUEUE.append(ticket_id)
    try:
        deadline = time.monotonic() + max(0.0, fifo_wait_s)
        while True:
            with _FIFO_LOCK:
                is_head = bool(_FIFO_QUEUE and _FIFO_QUEUE[0] == ticket_id)
            ram = free_ram_mb()
            proc_vram = active_gpu_process_vram_mb()
            ram_ok = ram is None or ram >= min_free_ram_mb
            vram_ok = proc_vram is None or proc_vram <= max_active_vram_mb
            if is_head and ram_ok and vram_ok:
                return {"free_ram_mb": ram, "active_vram_mb": proc_vram}
            if time.monotonic() >= deadline:
                if not ram_ok:
                    raise ResourceTripwireError(
                        f"RAM_TRIPWIRE: free host RAM {ram} MB < {min_free_ram_mb} MB ceiling"
                    )
                if not vram_ok:
                    raise ResourceTripwireError(
                        f"VRAM_TRIPWIRE: active GPU process VRAM {proc_vram} MB > {max_active_vram_mb} MB ceiling"
                    )
                raise ResourceTripwireError(f"FIFO_QUEUE_TIMEOUT: {ticket_id} still waiting behind {_FIFO_QUEUE[0]}")
            time.sleep(0.1)
    finally:
        with _FIFO_LOCK:
            if ticket_id in _FIFO_QUEUE:
                _FIFO_QUEUE.remove(ticket_id)


def vram_used_mb() -> Optional[int]:
    """Total GPU memory in use (MiB) from nvidia-smi, or None when it cannot be read."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        return int(out[0]) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def release_all() -> List[int]:
    """Stop every worker this process started (any port). Safe to call repeatedly."""
    return stop_other_workers(tuple(_ACTIVE_PROCS) or WORKER_PORTS)


def _probe_health(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError):
        return False


def stop_worker(port: int) -> None:
    proc = _ACTIVE_PROCS.pop(port, None)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def stop_other_workers(ports: Iterable[int] = WORKER_PORTS, keep_port: Optional[int] = None) -> List[int]:
    stopped: List[int] = []
    for port in ports:
        if keep_port is not None and port == keep_port:
            continue
        if port in _ACTIVE_PROCS:
            stop_worker(port)
            stopped.append(port)
    return stopped


def start_worker(
    spec: ModelSpec,
    port: int,
    llama_exe: Optional[Path] = None,
    wait_timeout: float = 60.0,
) -> subprocess.Popen[bytes]:
    exe = llama_exe or resolve_llama_server()
    if exe is None or not exe.is_file():
        raise FileNotFoundError("llama-server executable not found; set FORGE2_LLAMA_SERVER")

    cmd = [str(exe), "-m", str(spec.path), "--port", str(port), "-ngl", "99", "-c", "8192"]
    if "26b" in spec.name.lower():
        cmd.extend(["-ot", ".ffn_.*_exps.=CPU"])
    if spec.mmproj is not None:
        cmd.extend(["--mmproj", str(spec.mmproj)])

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _ACTIVE_PROCS[port] = proc

    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _ACTIVE_PROCS.pop(port, None)
            raise RuntimeError(f"llama-server exited early with code {proc.returncode} on port {port}")
        if _probe_health(port, timeout=1.0):
            return proc
        time.sleep(0.5)

    stop_worker(port)
    raise TimeoutError(f"llama-server on port {port} did not become healthy within {wait_timeout}s")


def run_with_worker(
    role_or_model: str,
    fn: Callable[[str], T],
    keep_alive: bool = False,
    models_dir: Optional[Path] = None,
    llama_exe: Optional[Path] = None,
    fifo_wait_s: float = 0.0,
) -> T:
    from .forge_bus import FORGE_BUS
    inventory = discover_models(models_dir)
    spec, port = match_model(role_or_model, inventory)
    bus_worker = "%Gemma26B" if port == 8081 else ("%DeepSeek14B" if "deepseek" in spec.name.lower() else "%Qwen8B")
    stop_other_workers(WORKER_PORTS, keep_port=None)
    ticket_id = f"{bus_worker}:{port}:{time.monotonic_ns()}"
    if fifo_wait_s <= 0.0:
        slot = try_acquire_heavy_job(ticket_id)
        if slot["status"] == "PASS_QUEUED":
            raise ResourceTripwireError(f"PASS_QUEUED: {ticket_id} queued behind {slot['active_job']}")
    else:
        check_preflight_resources(ticket_id, fifo_wait_s=fifo_wait_s)
    vram_before = active_gpu_process_vram_mb()
    FORGE_BUS.acquire_worker(bus_worker)
    try:
        start_worker(spec, port, llama_exe=llama_exe)
        return fn(f"http://127.0.0.1:{port}")
    finally:
        try:
            if not keep_alive:
                proc = _ACTIVE_PROCS.get(port)
                stop_worker(port)
                if isinstance(proc, subprocess.Popen) and proc.poll() is None:
                    raise ResourceTripwireError(f"WORKER_STILL_ALIVE: llama-server PID {proc.pid} on port {port} not terminated")
                vram_after = active_gpu_process_vram_mb()
                if vram_before is not None and vram_after is not None and (vram_after - vram_before) != 0:
                    raise ResourceTripwireError(
                        f"VRAM_DELTA_NONZERO: process VRAM delta {vram_after - vram_before} MB != 0 MB"
                    )
        finally:
            release_heavy_job(ticket_id)
            FORGE_BUS.release_worker(bus_worker)
