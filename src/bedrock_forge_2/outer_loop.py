"""SOP outer-loop helpers (pure CPU): record manual steps into the project bus, find duplicate project folders, check pack icons."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import branch_telemetry, wal_bridge


def record_step(root: Path, op: str, ok: bool, summary: str = "", detail: Optional[Dict[str, Any]] = None, t0: Optional[float] = None) -> Optional[int]:
    """Write one step (preflight, deploy_pack, verify_log, ...) into <project>/.forge_bus.sqlite: forge_checkpoints + branch_telemetry."""
    root = Path(root)
    if not root.is_dir():
        return None
    ms = (time.monotonic() - t0) * 1000 if t0 else 0.0
    status = "OK" if ok else "FAILED"
    text = summary if not detail else summary + " " + json.dumps(detail, sort_keys=True)[:600]
    try:
        cp = wal_bridge.record_checkpoint(root, op, status, text[:900])
        rev = int(cp["revision_id"])
    except Exception:
        rev = None
    branch_telemetry.record(root, op, ok=ok, latency_ms=ms, fault_code="" if ok else op.upper() + "_FAILED", outcome="PASS" if ok else "FAIL")
    return rev


def _uuids(project: Path) -> set:
    out = set()
    for sub in ("BP", "RP"):
        mf = project / sub / "manifest.json"
        if mf.is_file():
            try:
                u = json.loads(mf.read_text(encoding="utf-8-sig"))["header"]["uuid"]
                out.add(u)
            except (ValueError, KeyError, OSError):
                pass
    return out


def find_duplicate_projects(root: Path, extra_roots: Optional[List[Path]] = None) -> List[str]:
    """Folders OUTSIDE the project's own parent that hold a pack of the same name or the same BP/RP UUIDs (a stale copy next to the user profile)."""
    root = Path(root).resolve()
    name = root.name
    mine = _uuids(root)
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    cands = [home / name, home.parent / name]
    for r in (extra_roots or []):
        cands.append(Path(r) / name)
    env = os.environ.get("FORGE2_DUP_SCAN")
    if env:
        cands += [Path(x) / name for x in env.split(os.pathsep) if x]
    found: List[str] = []
    for c in cands:
        try:
            cr = c.resolve()
        except OSError:
            continue
        if cr == root or not c.is_dir() or str(cr) in found:
            continue
        same_uuid = bool(mine & _uuids(c))
        if same_uuid or (c / "BP" / "manifest.json").is_file() or (c / "pack_BP").is_dir():
            found.append(str(cr))
    return found


def icon_problem(icon: Path, min_colors: int = 8) -> Optional[str]:
    """None when the icon is a real picture; a message for a solid-color or near-blank PNG."""
    from PIL import Image
    try:
        im = Image.open(icon).convert("RGBA")
    except Exception as e:
        return f"{icon.name} is not a readable PNG ({e})"
    if im.width < 64 or im.height < 64:
        return f"{icon.name} is {im.width}x{im.height}; Bedrock needs at least 64x64"
    colors = im.getcolors(maxcolors=1 << 20) or []
    if len(colors) < min_colors:
        return f"{icon.name} is blank or near-blank ({len(colors)} distinct colors); draw a real icon"
    return None


def default_icon(path: Path, seed: str) -> None:
    """A deterministic, clearly non-blank placeholder icon (diagonal gradient + seed-derived bars). Replace with real art before release."""
    from PIL import Image, ImageDraw
    import hashlib
    h = hashlib.sha256(seed.encode()).digest()
    im = Image.new("RGBA", (64, 64))
    px = im.load()
    for y in range(64):
        for x in range(64):
            px[x, y] = (32 + x * 2, 46 + y, 62 + (x + y), 255)
    d = ImageDraw.Draw(im)
    for i in range(6):
        x0 = 6 + i * 9
        d.rectangle([x0, 40 - h[i] % 24, x0 + 5, 56], fill=(200 - h[i + 6] % 60, 160, 90 + h[i + 12] % 80, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")
