"""Script API profiles: which @minecraft/server + server-ui versions (and min engine) a new project's manifests declare.

The default is the stable 2.x line (preflight.API_MIN_ENGINE: server 2.10.0 and server-ui 2.2.0 both need engine 1.26.50).
The 1.x profile stays selectable (`project_init(script_api="1.13.0")`) for old projects and their tests. Existing manifests are
never rewritten: `profile_for_manifest` reads the server dependency a project already has and keeps it."""
from __future__ import annotations

from typing import Any, Dict, Optional

DEFAULT_API = "2.10.0"
PROFILES: Dict[str, Dict[str, Any]] = {
    "2.10.0": {"server": "2.10.0", "ui": "2.2.0", "engine": [1, 26, 50]},
    "1.13.0": {"server": "1.13.0", "ui": "1.3.0", "engine": [1, 21, 30]},   # 4-channel MERS texture sets and the 1.21.30 item format
}


def profile(api: Optional[str] = None) -> Dict[str, Any]:
    key = api or DEFAULT_API
    if key not in PROFILES:
        raise ValueError(f"script_api must be one of {sorted(PROFILES)}, got {key!r}")
    return PROFILES[key]


def profile_for_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """The profile matching the @minecraft/server dependency already in `manifest` (default profile when there is none)."""
    for d in manifest.get("dependencies") or []:
        if d.get("module_name") == "@minecraft/server" and isinstance(d.get("version"), str):
            return PROFILES["1.13.0"] if d["version"].startswith("1.") else PROFILES[DEFAULT_API]
    return PROFILES[DEFAULT_API]
