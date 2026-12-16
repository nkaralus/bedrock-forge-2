"""Core gate: MuleValidator -> GI_1..GI_3 (+ PathGuard) -> Handler -> Verify -> Commit/Rollback on 10.2.2.0/24."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from mule import MuleValidator
from subnetbus import Action, PathError, PathGuard, Registry, check_all

from . import branch_telemetry, scrapyard, usage_log, wal_bridge

SUBNET = "10.2.2.0/24"
NODES = ("%ProjectRoot", "%RigRenderer", "%VisualGate", "%PackExporter", "%PatternIndex", "%EnvProbe",
         "%StudioBuilder", "%TelemetryCollector")
EXCLUDE = ("untyped_variables", "relative_paths_up_tree", "cross_subnet_queries", "freeform_code_blocks",
           "synthetic_transactions")
_OP = re.compile(r"[a-z][a-z0-9_]{0,31}")


class Rejected(RuntimeError):
    """Mule, a gate, verify or the handler refused. Nothing was committed."""

    def __init__(self, stage: str, detail: str):
        super().__init__(f"{stage}: {detail}")
        self.stage, self.detail = stage, detail


@dataclass
class Frame:
    raw: str
    block: Dict[str, Any]


class Bus:
    def __init__(self) -> None:
        self.registry = Registry()
        self.registry.add_subnet(SUBNET, label="bedrock-forge-2")
        for n in NODES:
            self.registry.allocate(n, SUBNET)
        self.validator = MuleValidator()
        self._n = 0x2000

    def frame(self, op: str, target: str) -> Frame:
        node = self.registry.get(target)
        if not _OP.fullmatch(op) or node is None:
            raise Rejected("FRAME", f"bad op or unknown node: {op!r} {target!r}")
        self._n += 1
        block = {"frame_id": f"0x{self._n & 0xFFFF:04x}", "time_slot": "SLOT_3_EXECUTE", "subnet": SUBNET, "op": op,
                 "target": target, "ref": node.ip, "exclude": list(EXCLUDE)}
        raw = json.dumps(block, separators=(",", ":"), ensure_ascii=True)
        ok, parsed, errs = self.validator.validate_raw(raw)
        if not ok:
            raise Rejected("MULE", "; ".join(errs))
        return Frame(raw, parsed)

    @staticmethod
    def _log(op: str, ok: bool, t0: float, proj: str, code: str = "", detail: str = "", root: Optional[Path] = None,
             outcome: Optional[str] = None) -> None:
        ms = (time.monotonic() - t0) * 1000
        if not usage_log.HARNESS_ACTIVE.get():
            usage_log.append_event(op, ok, ms, proj, code, detail)
        branch_telemetry.record(root, op, ok=ok, latency_ms=ms, fault_code=code, outcome=outcome)

    def run(self, frame: Frame, **kwargs: Any) -> Any:
        """Run one framed operation; every call (and every ``run_branch`` step) lands in ``branch_telemetry``."""
        root = kwargs.get("fs_root")
        token = branch_telemetry.BRANCH_ID.set(f"{branch_telemetry.SESSION}:{Path(root).name if root else ''}:{frame.block.get('frame_id', '')}")
        try:
            return self._run(frame, **kwargs)
        finally:
            branch_telemetry.BRANCH_ID.reset(token)

    def _run(self, frame: Frame, *, handler: Callable[[], Any], verify: Callable[[Any], None] = lambda r: None,
            commit: Callable[[Any], Any] = lambda r: r, rollback: Callable[[], None] = lambda: None,
            paths: Sequence[str] = (), fs_op: Optional[str] = None, fs_root: Optional[Path] = None) -> Any:
        t0 = time.monotonic()
        op = frame.block.get("op", "unknown")
        proj = fs_root.name if fs_root else ""
        repo_str = str(fs_root) if fs_root else proj
        tool_label = scrapyard.SCRAPYARD_TOOL.get() or op
        full_args = scrapyard.SCRAPYARD_ARGS.get()
        if full_args is None:
            full_args = {"op": op, "target": frame.block.get("target", ""), "paths": list(paths), "fs_op": fs_op}
        diff_summary = f"{fs_op or 'op'}:{','.join(paths[:8])}" if paths else ""
        base_rev, scene_sha = wal_bridge.current_state(fs_root)
        model_fp = str(full_args.get("model_file") or full_args.get("rig") or "") if isinstance(full_args, dict) else ""
        in_tx = False
        in_verify = False
        try:
            ok, _, errs = self.validator.validate_raw(frame.raw)
            if not ok:
                raise Rejected("MULE", "; ".join(errs))
            guard = None
            if paths:
                if fs_root is None:
                    raise Rejected("GI_3", "paths need an fs_root")
                try:
                    guard = PathGuard(fs_root)
                except PathError as e:
                    raise Rejected("GI_3", f"{e.code} {e.detail}") from e
            verdict = check_all(self.registry, frame.block, Action(paths=tuple(paths), fs_op=fs_op), fs_guard=guard)
            if not verdict.ok:
                bad = verdict.failed
                raise Rejected(bad.gate, f"{bad.code} {bad.detail}")
            try:
                in_tx = True
                result = handler()
                in_verify = True
                verify(result)
                in_verify = False
                if not verdict.still_valid(self.registry):
                    raise Rejected("TOCTOU", "registry changed during handler")
                out = commit(result)
            except BaseException:
                rollback()
                raise
        except Rejected as e:
            self._log(op, False, t0, proj, e.stage, e.detail, fs_root, "ROLLBACK" if in_tx else "TRAP")
            scrapyard.append_trajectory(
                tool_label, full_args, "ROLLBACK" if in_tx else "TRAP",
                repo_path=repo_str, base_revision=base_rev, scene_sha256=scene_sha,
                model_fingerprint=model_fp, error_code=e.stage, error_detail=e.detail, diff_summary=diff_summary,
            )
            scrapyard.SCRAPYARD_LOGGED.set(True)
            raise
        except BaseException as e:
            err_code = "VERIFY_FAILED" if in_verify else "HANDLER"
            self._log(op, False, t0, proj, branch_telemetry.fault_code_of(e, err_code), str(e), fs_root, "ROLLBACK" if in_tx else "TRAP")
            scrapyard.append_trajectory(
                tool_label, full_args, "ROLLBACK" if in_tx else "TRAP",
                repo_path=repo_str, base_revision=base_rev, scene_sha256=scene_sha,
                model_fingerprint=model_fp, error_code=err_code, error_detail=str(e), diff_summary=diff_summary,
            )
            scrapyard.SCRAPYARD_LOGGED.set(True)
            raise
        self._log(op, True, t0, proj, root=fs_root)
        scrapyard.append_trajectory(
            tool_label, full_args, "PASS",
            repo_path=repo_str, base_revision=base_rev, scene_sha256=scene_sha,
            model_fingerprint=model_fp, error_code=None, diff_summary=diff_summary,
        )
        scrapyard.SCRAPYARD_LOGGED.set(True)
        return out
