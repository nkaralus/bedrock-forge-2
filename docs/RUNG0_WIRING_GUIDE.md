# Rung-0 Wiring Guide (Post-Reset Integration Bundle)

Standalone reference for promoting the verified Rung-0 alpha stack (`rig_audit_alpha`, `pbr_audit_alpha`, `bp_contract_audit_alpha`, `rung0_gate_runner`, and optional `rung0_autofix_alpha`) into `config/branch_routing.json` and `src/bedrock_forge_2/server.py`.

> **Status:** Applied. The 4 rung-0 ops are live in `config/branch_routing.json` and the hooks below are live in `src/bedrock_forge_2/server.py`; the commands below are for re-verification and rollback. Current baseline: **64/64** defect codes covered (`48` base + `16` edge closure), `p95 < 150 ms`.

## 1. Merge `config/branch_routing.json` (Add 4 Ops Only)

Do **not** overwrite `config/branch_routing.json` with `config/branch_routing.rung0_proposal.json`. Merge only the 4 new `rung: 0` op keys:

```powershell
@'
import json
from pathlib import Path

live_p = Path("config/branch_routing.json")
prop_p = Path("config/branch_routing.rung0_proposal.json")
live = json.loads(live_p.read_text(encoding="utf-8"))
prop = json.loads(prop_p.read_text(encoding="utf-8"))

for op_name in prop["proposed_additions"]:
    live["ops"][op_name] = {"rung": 0}

live_p.write_text(json.dumps(live, indent=2) + "\n", encoding="utf-8")
print("Merged:", sorted(prop["proposed_additions"]))
'@ | python -
```

Verify immediately (read-only):

```powershell
python tools/rung0_integration_check.py
```

## 2. Hook Points in `src/bedrock_forge_2/server.py`

All hooks call pure-stdlib functions under `tools/` (zero LLM calls, short-circuit on `status == "FAIL"`):

| MCP Tool / Op | `server.py` Line | Hook Call | Behavior on `FAIL` | Telemetry `op` |
| --- | ---: | --- | --- | --- |
| `project_init` | L265 | `bp_contract_audit_alpha.audit_bp_contracts(root)` post-create | Raise `ValueError` with first failing finding | `bp_contract_audit_alpha` (`rung=0`) |
| `model_validate` | L297 | `rig_audit_alpha.audit_files(model_path)` pre-check | Short-circuit before LLM escalation | `rig_audit_alpha` (`rung=0`) |
| `render_rig_views` | L391 | `rig_audit_alpha.audit_files(model_path)` before render frame | Short-circuit & skip render sheet generation | `rig_audit_alpha` (`rung=0`) |
| `studio_build` (`op == "paint_pbr"`) | L757 | `pbr_audit_alpha.audit_pack_pbr(root)` inside the commit `try` after the plan writes | Reject plan before commit / trigger `_restore` | `pbr_audit_alpha` (`rung=0`) |
| `package_pack` | L606 | `rung0_gate_runner.run_rung0_gate(root)` before zipping | Refuse `.mcaddon` build; suggest autofix for auto-fixable codes | `rung0_gate_runner` (`rung=0`) |

Minimal helper snippet (add near the top of `src/bedrock_forge_2/server.py`):

```python
import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import rung0_gate_runner as _rung0  # noqa: E402
```

Inside `package_pack` (right after `wal_bridge.check_bp_rp_parity(root)` passes):

```python
r0_verdict = _rung0.run_rung0_gate(root)
if r0_verdict["status"] == "FAIL":
    raise ValueError(
        f"rung0_gate_runner FAIL ({r0_verdict['summary']['fail_count']} fail): "
        f"{r0_verdict['summary']['primary_code']}"
    )
```

*(Optional remediation hint)* When `INVALID_MANIFEST_UUID`, `DEPRECATED_MOLANG_QUERY`, `MERS_MATTE_VIOLATION`, or `MISSING_LANG_KEY` appear, point callers to:

```powershell
python tools/rung0_autofix_alpha.py --dry-run <pack_dir> --manifest-out .forge2/autofix.json --diff-out .forge2/autofix.diff
```

Never omit `--out-dir` when applying writes, and never pass the source pack as `--out-dir`.

## 3. Post-Merge Verification

```powershell
python -m pytest -v tests/test_rig_audit_alpha.py tests/test_pbr_audit_alpha.py tests/test_bp_contract_audit_alpha.py tests/test_rung0_replay_alpha.py tests/test_rung0_autofix_alpha.py tests/test_rung0_corpus_builder.py tests/test_rung0_edge_corpus_alpha.py tests/test_rung0_integration_check.py
python tools/rung0_corpus_builder.py
python tools/rung0_edge_corpus_alpha.py
python tools/rung0_integration_check.py
```

Expected: 100% pytest pass, base 20/20 + edge 11/11 exact matches, **64/64** defect codes covered, determinism hashes matching across both runs, and `p95 < 150.0 ms`.

## 4. Rollback Steps

If any live hook causes an unexpected false positive or regression:

1. **Revert only the wiring edits** (keeps standalone alpha tools & corpora intact):
   ```powershell
   git checkout -- config/branch_routing.json src/bedrock_forge_2/server.py
   ```
2. **Or revert the merge commit itself:**
   ```powershell
   git revert <wiring-commit-sha>
   ```
3. **Confirm clean routing & baseline:**
   ```powershell
   git status -s
   python tools/rung0_integration_check.py
   ```
4. For any false positive caught in production, add a minimal reproduction pack to `tools/rung0_edge_corpus_alpha.py` and re-run `python tools/rung0_edge_corpus_alpha.py` before re-enabling the hook.
