# EXTRACTION_PLAN: bedrock-forge-mcp (Forge 1) -> bedrock-forge-2

Status snapshot: 2026-12-10. Planning only. No Forge 1 code has been copied and none will be.

## 0. Ground rules
- Forge 1 source never enters this repo. Capabilities move only as RAG 2 cards (`review_staging` -> human approval -> `distilled_patterns`, `status=approved`, `transplantable=true`), pulled with `get_clean_blueprint` / `transplant_clean_module`, then rebuilt clean and tested here.
- Every mutating op goes through `bus.Bus.run`; writes go through `pack.write_text`; MCP surface stays at 10 tools or fewer (see ROADMAP "Tool budget").
- Registry mode of `bedrock-forge-mcp` is `mine_and_distill`. RAG 1 failure notes are mined as traps only.

## 1. Verified current state (read-only inspection)
| Source | Finding |
|---|---|
| `bedrock-forge-2` | MCP tools registered today: `forge_status`, `forge_find_pattern`, `project_init`, `model_validate`, `render_rig_views`, `visual_gate_check`, `export_model`, `package_pack`, plus `forge_guide`. That is 8 base tools plus `forge_guide` = 9 of the 10-tool budget. Modules: bus, fences, gates, geometry, render, textures, eyes, pack, worker_manager, usage_log, distill_usage, os_profile (about 1,450 lines). `forge_status`: RAG 2 up, eyes (:8081) down (on demand, not an error), 2 projects (`horror_pack`, `skyforge_core`), last 10 usage events all passed. |
| `mcp-extractor-and-distiller-` | Connected. 28 registered repos; `bedrock-forge-mcp` on disk, mode `mine_and_distill`. Infra repos are `infrastructure_reference` (non-transplantable cards). Remote-only (not on disk): cascade-godot, cora-sentinel, cora-security, cora-hardware, gm-workstation, extrusion-telemetry-bus, Home-school, cora-roadmap. |
| RAG 2 `:8768` | Up. Manifest: 164 entries: `distilled_patterns` 23, `mcp_tool_contracts` 107, `repo_catalog` 29, `telemetry_bus` 1, `pc_paths` 2, `models_and_vram` 1, `client_configs` 1, `review_staging` 0. Eight approved `bedrock-forge-mcp` cards (below); the other 15 approved cards are `bedrock-airship` validator/geometry helpers. |
| Prerequisite #0 | **Satisfied, with one caveat.** The README note ("staging writes return HTTP 400 until `rag2_store.py` lands") is stale: `mule-protocol` commit `c3b30d8` adds `review_staging` to `RAG2_DOMAINS` plus `/api/rag2/write`, `/review/approve`, `/review/reject`, and the running `rag2_server.py` (started after that commit) lists `review_staging` in its manifest. A live write was NOT performed (read-only phase). First real proof is the first `batch_mine_and_stage` write; if it returns 400, restart `rag2_server.py` and update the extractor README. Also: `mule-protocol` has uncommitted files (`bridge/start_vram.ps1`, chrome host files, `data/`, `rag/workspace_rag.db`); do not mix them into this work. |
| Forge 1 | 100+ top-level `.py` modules (tens of thousands of lines) incl. `mesh_core/` (11), `adapters/` (9); `server.py` alone is 1,958 lines and `workbench_v2.py` 3,219; 200 commits; 116 test files. |

## 2. Extraction matrix

### A. Already approved in RAG 2: ready to transplant
Use `get_clean_blueprint` then `transplant_clean_module`, rebuild clean, add tests from the card's `verification_tests`.

| Card | Forge 1 source | Core invariants / traps | Lands in Forge 2 as | Phase |
|---|---|---|---|---|
| `ForgeBus` | `telemetry_gate.py` | corrupt state rebuilt not trusted; traps: stale verdict after registry change, no paths to write, invalid dir relation | Fold into existing `bus.Bus` + `gates.py` (stale-verdict and rebuild rules only; Forge 2 already has the gate ledger) | 0/2 |
| `forge_prep_briefing` | `supervisor.py` | briefing <= ~1,500 tokens; VRAM discipline; codex rules injected by task; traps: broken scanner/ledger/index | Backing logic for `forge_guide` context packet | 2 |
| `CoraHarness` | `function_harness.py` | never writes to Mule `/api/rag/query`; studio executor attached; memory open; traps: no server runner | Local-AI harness (talk/think/code) behind `forge_guide`; tool allowlist | 2 |
| `forge_build_deployable_kit` | `forge_macros.py` | modules flush (0.000 px gap); contact graph connected to engine core/helm; residual invariance vs baseline; render failures never hide the verdict | Kit builder after the contact/slice/residual auditors exist (see B) | 1 |
| `_run_branch` | `dispatch.py` | rig before motion points/pivot override; blueprint before wire/compile; traps: unknown op, missing views/ref PNG | Op dispatcher for the studio (ops table, fail-closed) | 1 |
| `generate_studio_image_data` | `image_studio.py` | validated guide/identity/base/mask inputs; traps: InvokeAI models missing/unreachable, no VAE, empty mask | Texture/sprite generation entry point | 1 |
| `HFImageEngine` | `hf_image_engine.py` | serialized `generate()`, no concurrent image gen; traps: bad LoRA, bad backend, worker death, no image | Image backend behind a single GPU-lease; must return VRAM to 0 MB | 1 |
| `ResearchEngine` | `research_engine.py` | http(s) only; no localhost/private IPs; result limit; traps: bot checks, engine errors | Optional web-grounding for `forge_guide` (low priority) | 2 |

### B. Needs mining and staging (`batch_mine_and_stage` -> `review_staging` -> human approval)
Run in the batches below so each review session stays small. For each: stage, read the card, reject if it describes a patch/workaround rather than an invariant.

| Batch | Forge 1 source files | Capability / invariants to capture | RAG 1 / known failure traps | Phase |
|---|---|---|---|---|
| B1 Rig and motion points | `rig.py`, `rig_audit.py`, `mesh_core/keypoints.py`, `mesh_core/schema.py`, `mesh_core/ecs.py`, `export_canonical_rig` path in `server.py` | Canonical rig/armature; explicit parent-relative pivots; non-zero bounds; attached joints; swing-twist limits; motion points need an existing rig (pivot override too) | "rig lacks motion points"; pivot overrides applied before rig exists; world-vs-parent pivot confusion; Bedrock FRONT = -Z | 1 |
| B2 Mesh and spatial solving | `mesh_core/organic_mesh.py`, `reconstruct.py`, `spatial_solver.py`, `triangulate.py`, `patch.py`, `geo.py`, `geo_import.py`, `geo_relief.py`, `voxel_lod.py` | Parametric/procedural mesh to `.geo.json` cubes (never raw box guessing); 30 px single-block bounds; 6-10+ sculpted sub-cubes; cube rotation handling (Forge 2 does not model rotation fully yet) | Overlapping/floating parts; bounds overflow; rotated cubes breaking UV and render | 1 |
| B3 Animation compiler | `animation_export.py`, `mesh_core/animations.py`, `kitbash.py`, `fps_item_maker.py`, `vanilla_held_pose.py`, `calibrate_held_weapon`/`render_held_pose` in `server.py` | Rig-to-Bedrock animation export with easing and keyframe sampling; held-item first/third person poses; vanilla-skeleton audit | Missing right-item bone; wrong `hold_*` names; `-beta` script APIs | 1 |
| B4 Scene tree and spatial audits | `scene_tree.py`, `contact_graph.py`, `slice_audit.py`, `residual_guard.py`, `structure_audit.py`, `surface_audit.py` | Flat scene tree (`update_part`, `translate`, `mirror` touch only named parts); no floating/interpenetrating parts; X/Y/Z slice and clearance envelopes; residual == 0 outside the modified module; hard-surface depth laws | Pre-existing blocker for card A "deployable kit"; allowlist glob abuse in contact graph | 1 |
| B5 Texture and PBR | `pbr_painter.py`, `surface_painter.py`, `textures`-related parts of `studio_craft.py`, `studio_pro.py`, `shader_studio.py`, `latent_multimeter.py`, `ref_generator.py`, `imaging.py`, `raster.py` | 64x64 non-overlapping UV, `*_mers.png` (1.21.30+), binary alpha enforced, MERS zero under transparent pixels; 3-view reference generation; latent multimeter grading | Alpha bleed; MERS under transparent pixels; UV island overlap; shader experiments (see C) | 1 |
| B6 Supervisor, harness and usage logging | `supervisor.py` (rest), `workflow_supervisor.py`, `learning_ledger.py`, `sft_telemetry.py`, `training_filter.py`, `tool_guard.py`, `harness_schemas.py`, `copilot.py` (selected), `router_3b.py` | Tool-call journal; loop/repeat detector; trust events; schema-first harness outputs; fail-closed tool guard with remediation hints; lesson distillation into `review_staging` | Forge 2 already has `usage_log.py` and `distill_usage.py`; mine only what they lack (loop detector, trust scoring) | 2 |
| B7 GPU, VRAM and worker lifecycle | `vram_lease.py`, `gpu_job_queue.py`, `vanguard_guard.py`, `bedrock_gpu.py`, `eyes_critique.py`, `vision.py` | One heavy model at a time; RAM/VRAM pre-flight and tripwire; non-blocking job queue; Gemma critique with ready/auto-start; return to 0 MB | Forge 2 has `worker_manager.py`; mine only gaps (RAM/VRAM breach tripwire, queue collection). `PASS_QUEUED` is never done | 2 |
| B8 Visual and preflight gates | `visual_gate.py`, `checks.py`, `marketplace_preflight.py`, `marketplace_qa_audit.py`, `pack_audit.py`, `creative_audit.py`, `contentlog_diagnoser.py`, `problem_auditor.py` | Eye-line, hand-grip pivot, block seams, binary alpha, texture-set validity; marketplace QA (zero experimental/`-beta`); ContentLog to cause mapping; fail closed on wireframe or flat placeholders | Gate passing on placeholder art; stale gate after model edit (Forge 2 solves with fingerprints) | 2 |
| B9 Runtime and telemetry hooks | `telemetry_rag.py`, `telemetry_gate.py` (rest), `bus_registry.py`, `mule_bridge.py`, `deploy_watcher.py`, `live_playtest.py`, `particle_reactor.py`, `glue_physics.py`, `kit_simulator.py`, `voxel_lod.py` (`tick_budget`, `tier_for`), `symbol_graph.py` | Tick-budget math, LOD tiers with hysteresis, deploy-and-watch, ContentLog ingestion, physics/particle simulation primitives usable as in-game controllers | Playtest while GPU is busy (must free VRAM first); unbounded per-tick work | 3 |
| B10 Packaging and export | `dual_sku_exporter.py`, `asset_builder.py`, `bedrock_adapters.py`, `adapters/minecraft_bedrock.py`, `bedrock_pipeline.py` | Dual-SKU (Marketplace strict / Flagship) export; manifest patch bump; only after Forge 2 `package_pack` baseline | Duplicate-version `.mcaddon` imports (Forge 2 auto-bumps already) | 1/2 |

### C. Explicitly excluded (stays in Forge 1)
- **Workbench UI stack**: `workbench_v2.py` (3,219), `workbench_ui.py`, `workbench_page.py`, `workbench_launch.py`, `chrome_extension/`, `static/`. Forge 2's studio is MCP-first and headless; any UI is rebuilt later on top of the tools, not ported.
- **Patch spaghetti**: `delta_autopatcher.py`, `forge_autofix_from_delta`, `claude_delegate.py`, `gbnf_safety.py` workarounds, `native_hook_scanner.py` (binary offset hacking), `bedrock_env.py`.
- **Duplicate wrappers**: `server_cad.py` (second entry point), `tools.py`, the 100+ tool registrations in `server.py`, `os_profile.py` (Forge 2 has its own), `cora_daemon.py`, `bedrock_atlas.py`.
- **Legacy / off-scope**: `java_forge.py` (Java Edition), `adapters/godot_*`, `story_forge.py`, `level_editor.py`/`level_canvas.py`, `lora_*` training/import, `ethics_ledger.py`, `settlement_v2.py`, `bedrock_adapters.py` duplicates, `forge_shop.py`.
- **Shader experiments**: `bedrock-odyssey-shaders` (failure_traps_only repo) and `shader_studio.py` features that depend on Vibrant Visuals: mine failure lessons only, no code.
- **Rule**: if a card's `do_not_use` or summary describes working around another module, reject it at review.

## 3. Review procedure for each batch
1. `list_registered_repos` then `batch_mine_and_stage` for `bedrock-forge-mcp` scoped to the batch's files.
2. Open the RAG 2 console (`http://127.0.0.1:8768/`, review panel). For each card check: invariants are behavioural, failure traps are real, signature has no Forge 1 path/drive/user constants, `transplantable` set deliberately.
3. Approve or reject (`/api/rag2/review/*`). Approved cards appear in `forge_find_pattern`.
4. `get_clean_blueprint` -> write tests first -> implement clean in Forge 2 -> `pytest` -> gates.
5. Record the lesson (`distill_usage`) and tick the roadmap item.

## 4. Phase 0 queue (in order)
1. Confirm a `review_staging` write works (first stage of B4 is a safe canary; zero GPU needed).
2. Stage B4, B1, B2 (Phase 1 geometry foundation).
3. Stage B3, B5, B10 (animation, textures, export).
4. Approve transplantable cards; transplant A-list `_run_branch`, `forge_build_deployable_kit` after B4 lands.
5. Stage B6, B7, B8 (Phase 2), then B9 (Phase 3).
