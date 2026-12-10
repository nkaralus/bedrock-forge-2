# bedrock-forge-2
- Never copy from `bedrock-forge-mcp`. Query RAG 2 with `forge_find_pattern` (approved patterns only) and rebuild clean.
- No drive letters or user names in `src/`: resolve paths through `os_profile.py` (a test enforces this).
- Every mutating operation goes through `bus.Bus.run`. Do not write files outside `pack.write_text` (fence + PathGuard).
- Keep the MCP surface at 10 tools or fewer, each with WHEN TO USE / DO NOT USE and described parameters (tested). The surface is FULL (10): new studio capability ships as an `op` of `studio_build` (see `docs/studio_build.md`), never as a new tool.
- Order is enforced: `render_rig_views` -> `export_model`; `visual_gate_check` -> `package_pack`. Never bypass the ledger.
- Stable Bedrock APIs only. Run `pytest` before committing.
- Studio ops are clean-room: build from approved RAG 2 cards (`forge_find_pattern`), keep handlers pure (they return a plan; only the commit step writes), never accept raw cube lists, and add a test for every failure trap on the card.

## Mandatory Patch-Version Bump Rule
- Never build or package a `.mcaddon` without bumping the `manifest.json` patch version (`[major, minor, patch + 1]` across `header.version`, `modules[].version`, and `dependencies[].version` in both `BP/manifest.json` and `RP/manifest.json`); Minecraft Bedrock refuses duplicate-version `.mcaddon` imports.

## Local AI Guide (`forge_guide`)
- Always call `forge_guide(task=..., repo_path=..., error_context=...)` at the start of non-trivial tasks or after a gate/test failure. It queries RAG 2, wakes the local `coder` (`Qwen`) or `reasoning` (`DeepSeek`) worker, synthesizes a concrete execution plan, and shuts the worker down to `0 MB` VRAM in `finally:`.

## Local model roles (time-sliced, one heavy model at a time)
- Qwen (`router`/`coder`, :8082): `forge_guide(mode="guide")` briefing + drafted `studio_build` specs. DeepSeek (`reasoning`, :8080): `forge_guide(mode="audit"|"loop_break")`. Gemma (`vision`, :8081): `visual_gate_check` and `rig_from_reference`.
- `worker_manager.run_with_worker` stops every other worker first and stops its own in `finally:`; never start a second model by hand. Use `visual_gate_check(kind="entity")` for mobs: they need `paint_pbr` textures before the gate.
