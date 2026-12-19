# bedrock-forge-2
- Never copy from `bedrock-forge-mcp`. Query RAG 2 with `forge_find_pattern` (approved patterns only) and rebuild clean.
- No drive letters or user names in `src/`: resolve paths through `os_profile.py` (a test enforces this).
- Every mutating operation goes through `bus.Bus.run`. Do not write files outside `pack.write_text` (fence + PathGuard).
- Keep the MCP surface at 10 tools or fewer, each with WHEN TO USE / DO NOT USE and described parameters (tested). The surface is FULL (10): new studio capability ships as an `op` of `studio_build` (see `docs/studio_build.md`), never as a new tool.
- Order is enforced: `render_rig_views` -> `export_model`; `visual_gate_check` -> `package_pack`. Never bypass the ledger.
- Stable Bedrock APIs only. Run `pytest` before committing.
- Studio ops are clean-room: build from approved RAG 2 cards (`forge_find_pattern`), keep handlers pure (they return a plan; only the commit step writes), never accept raw cube lists, and add a test for every failure trap on the card.

## Mandatory Patch-Version Bump & No Stale Build Fallback
- Never build or package a `.mcaddon` without bumping the `manifest.json` patch version (`[major, minor, patch + 1]` across `header.version`, `modules[].version`, and `dependencies[].version` in both `BP/manifest.json` and `RP/manifest.json`); Minecraft Bedrock refuses duplicate-version `.mcaddon` imports.
- **No Stale Build Fallback:** If ANY build, validation, render, or visual-gate step fails or returns `HANDLER`, you MUST fix the root cause and re-run from that step—NEVER package or `Start-Process` an existing `.mcaddon`.
- **No Invented Paths (`H_PATH`):** Never invent, guess, or hardcode where files go; all reads/writes must stay within the resolved `<FORGE2_PROJECTS>/<project>/` root and exact Minecraft Bedrock pack layout.

## Local AI Guide (`forge_guide`)
- Always call `forge_guide(task=..., repo_path=..., error_context=...)` at the start of non-trivial tasks or after a gate/test failure. It queries RAG 2, wakes the local `coder` (`Qwen`) or `reasoning` (`DeepSeek`) worker, synthesizes a concrete execution plan, and shuts the worker down to `0 MB` VRAM in `finally:`.

## Local model roles (time-sliced, one heavy model at a time)
- Port map (fixed): :8080 = on-demand heavy worker (`coder` = promoted `qwen-forge-v1` for `forge_guide(mode="guide")` briefings and drafted `studio_build` specs; `reasoning` = DeepSeek for `forge_guide(mode="audit"|"loop_break")`); :8081 = on-demand `vision` = promoted `gemma4-inspector-v1` + its required `mmproj` (`rig_from_reference`, `visual_gate_check` review); :8082 = resident `router` (Qwen 3B-class) only, never evicted by coder/vision calls. `coder` and `vision` come from `mule-protocol/data/active_models.json` (`promoted == true`; override the path with `FORGE2_ACTIVE_MODELS`) and fail closed if a promoted file is missing; they are never picked by file timestamp.
- `worker_manager.run_with_worker` stops every other worker first and stops its own in `finally:`; never start a second model by hand. Use `visual_gate_check(kind="entity")` for mobs: they need `paint_pbr` textures before the gate.

## Tool contracts, harness and grammars
- `src/bedrock_forge_2/contracts.py` is the single source of truth for every tool and `studio_build` op (inputs, outputs, invariants, traps, VRAM budget, example). Never hand-edit `schemas/` or `docs/TOOL_CONTRACTS.md`: run `python tools/export_contracts.py` (a test fails when they are stale).
- Every `@mcp.tool()` carries `@harnessed("<name>")`: JSON Schema + vector + ASCII path + raw-`cubes` pre-gate, stage gates (`H_GATE`), one telemetry row per call (op, args hash, duration, code, VRAM delta), a LOOP WARNING at 2 repeated failures. Codes: `H_PARAM H_VECTOR H_PATH H_GATE H_OP`.
- A new op needs its contract in `contracts.OPS`, then re-export and run `python tools/index_tool_contracts.py` (idempotent, RAG 2 domain `mcp_tool_contracts`). RAG 2 has no `/api/rag/query`; use `/api/rag2/search`.
- Local models are grammar-constrained (`schemas/grammars/*.gbnf`): Qwen drafts use `studio_steps`, DeepSeek uses `audit_plan` / `loop_plan`.

## Project Layout & Patching Standard
- Every project lives strictly under `C:\Users\Nkara\forge2_projects\<project>\` with `BP/`, `RP/`, `concepts/`, `patches/`, and `dist/<project>-<major>.<minor>.<patch>.mcaddon`.
- Store all patch scripts and notes inside `<project>\patches\`. Do not create ad-hoc output directories outside `<project>\`.
- `package_pack` increments `patch + 1` (`[major, minor, patch + 1]`) in `BP/manifest.json`, `RP/manifest.json`, and `BP` `dependencies[].version` by default (`bump=true`; `bump=false` packages the current version and leaves the manifests untouched), keeps every UUID unchanged, and writes `dist/<project>-<major>.<minor>.<patch>.mcaddon` with `BP/` and `RP/` at the zip root. The archive is built in a temp file and atomically moved, so a failed run never removes the last good archive. It never touches the com.mojang dev folders unless called with `deploy=true`. `project_init` mints fresh random UUIDs once and persists them in the manifests.

## Local AI Role (Co-Processor Only)
- Claude Code and Antigravity own all creative design, geometry, and PBR coloring; local AI is restricted to GBNF/schema linting, RAG 2 lookup, and runtime log triage.
- `studio_build`, `refine_detail_passes`, and `visual_gate_check` are purely deterministic (<2s) and never invoke local vision models to design 3D geometry, choose colors, or grade aesthetics.

## Grimoires & Bedrock Wiki Reference
- See `docs/grimoires/` (`ART_DIRECTION_GRIMOIRE.md`, `ORCHESTRATOR_GRIMOIRE.md`, `STRUCTURE_VEHICLE_GRIMOIRE.md`, `OS_RULES.md`, `BEDROCK_WIKI_REFERENCE.md`, `rules/`, `templates/`) for canonical geometry, PBR `_mers.png`, and Bedrock 1.21.30+ entity/scripting standards.

## Procedural PBR Painter (`pbr_painter.py`)
- `bedrock_forge_2.pbr_painter.paint_entity_pbr(geo_path, out_dir, stem, bone_materials=None, preset="auto")` deterministically generates `<stem>.png`, `<stem>_mers.png` (`R=Metalness`, `G=Emissivity`, `B=Roughness`, `A=Subsurface`), and `<stem>.texture_set.json` (`1.21.30`) for both box-UV and per-face-UV `.geo.json` files.
- Available material presets: `obsidian_scales`, `belly_scutes`, `dire_fur`, `ruff_mane`, `abyssal_sculk`, `weathered_bone`, `wing_membrane`, `emissive_eye`, `soul_core` (enforcing `>= 30` distinct colors and `<= 10%` single-color dominance).

## SOP.md (read first)
- `SOP.md` is the authoritative Standard Operating Procedure (generators + `--check`, art/PBR standard, Bedrock compliance, release loop, and the NEGATIVE RULES). Read it before touching any Bedrock project. `forge_guide` and `forge_status` return it; a test enforces that.
