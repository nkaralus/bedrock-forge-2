"""Per-Add-On Rulebook & Containment Guard (src/bedrock_forge_2/addon_rules.py).

Enforces:
- PATH_INVENTION_TRAP: every patch/escalation must stay inside <addon_path>/patches/
  and every release/bundle/stamp artifact must stay inside <addon_path>/dist/.
- ADDON_RULE_VIOLATION: loads <addon_path>/FORGE_RULES.json, enforces
  forbidden_overrides / protected_paths / forbidden_paths, and runs local_checks inside detached worktrees.
"""
from __future__ import annotations

import fnmatch
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class PathInventionTrap(ValueError):
    fault_code = "PATH_INVENTION_TRAP"


class AddonRuleViolation(ValueError):
    fault_code = "ADDON_RULE_VIOLATION"


def load_addon_rules(addon_path: Path) -> Dict[str, Any]:
    addon_path = Path(addon_path)
    rules_path = addon_path / "FORGE_RULES.json"
    defaults: Dict[str, Any] = {
        "addon_slug": addon_path.name,
        "namespace": addon_path.name.lower().replace("-", "_"),
        "patches_dir": "patches",
        "dist_dir": "dist",
        "canonical_mcaddon_name": f"{addon_path.name}.mcaddon",
        "protected_paths": [],
        "forbidden_paths": [],
        "forbidden_overrides": [],
        "local_generators": [],
        "local_checks": [],
    }
    if rules_path.is_file():
        try:
            loaded = json.loads(rules_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
    return defaults


def assert_path_contained(candidate: Path, allowed_dir: Path, *, label: str = "output") -> Path:
    cand_res = Path(candidate).resolve()
    allow_res = Path(allowed_dir).resolve()
    try:
        cand_res.relative_to(allow_res)
    except ValueError as exc:
        raise PathInventionTrap(f"PATH_INVENTION_TRAP: {label} path '{cand_res}' is outside allowed '{allow_res}'") from exc
    return cand_res


def resolve_patches_dir(addon_path: Path, override: Optional[Path] = None) -> Path:
    rules = load_addon_rules(addon_path)
    base = (Path(addon_path) / str(rules.get("patches_dir") or "patches")).resolve()
    base.mkdir(parents=True, exist_ok=True)
    if override is not None:
        return assert_path_contained(Path(override), base, label="patches")
    return base


def resolve_dist_dir(addon_path: Path, override: Optional[Path] = None) -> Path:
    rules = load_addon_rules(addon_path)
    base = (Path(addon_path) / str(rules.get("dist_dir") or "dist")).resolve()
    base.mkdir(parents=True, exist_ok=True)
    if override is not None:
        return assert_path_contained(Path(override), base, label="dist")
    return base


def check_rulebook_overrides(addon_path: Path, target_files: List[str]) -> List[str]:
    rules = load_addon_rules(addon_path)
    forbidden = list(rules.get("forbidden_overrides") or [])
    errors: List[str] = []
    for tf in target_files:
        norm = tf.replace("\\", "/").lstrip("./")
        for pat in forbidden:
            if fnmatch.fnmatch(norm, pat):
                errors.append(f"ADDON_RULE_VIOLATION: forbidden override '{norm}' matches rule '{pat}'")
    return errors


def run_local_checks(work_root: Path, rules: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
    r = rules or load_addon_rules(work_root)
    errors: List[str] = []
    for cmd_str in r.get("local_checks") or []:
        parts = str(cmd_str).split()
        if not parts:
            continue
        # Only run if the referenced script exists in work_root
        script_arg = next((p for p in parts[1:] if p.endswith((".py", ".mjs", ".js", ".ps1"))), None)
        if script_arg and not (Path(work_root) / script_arg).is_file():
            continue
        try:
            proc = subprocess.run(parts, cwd=str(work_root), capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                errors.append(f"ADDON_RULE_VIOLATION: local_check '{cmd_str}' failed: {(proc.stdout + proc.stderr).strip()[:240]}")
        except Exception as e:
            errors.append(f"ADDON_RULE_VIOLATION: local_check '{cmd_str}' error: {e}")
    return (len(errors) == 0, errors)
