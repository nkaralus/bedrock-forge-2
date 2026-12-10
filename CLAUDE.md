# bedrock-forge-2
- Never copy from `bedrock-forge-mcp`. Query RAG 2 with `forge_find_pattern` (approved patterns only) and rebuild clean.
- No drive letters or user names in `src/`: resolve paths through `os_profile.py` (a test enforces this).
- Every mutating operation goes through `bus.Bus.run`. Do not write files outside `pack.write_text` (fence + PathGuard).
- Keep the MCP surface at 10 tools or fewer, each with WHEN TO USE / DO NOT USE and described parameters (tested).
- Order is enforced: `render_rig_views` -> `export_model`; `visual_gate_check` -> `package_pack`. Never bypass the ledger.
- Stable Bedrock APIs only. Run `pytest` before committing.

## Mandatory Patch-Version Bump Rule
- Never build or package a `.mcaddon` without bumping the `manifest.json` patch version (`[major, minor, patch + 1]` across `header.version`, `modules[].version`, and `dependencies[].version` in both `BP/manifest.json` and `RP/manifest.json`); Minecraft Bedrock refuses duplicate-version `.mcaddon` imports.

## Local AI Guide (`forge_guide`)
- Always call `forge_guide(task=..., repo_path=..., error_context=...)` at the start of non-trivial tasks or after a gate/test failure. It queries RAG 2, wakes the local `coder` (`Qwen`) or `reasoning` (`DeepSeek`) worker, synthesizes a concrete execution plan, and shuts the worker down to `0 MB` VRAM in `finally:`.
