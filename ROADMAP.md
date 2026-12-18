# bedrock-forge-2 ROADMAP

## Vision
1. **100% in-house creation and validation studio.** No Blender or other desktop tools. Everything lives in `bedrock-forge-2` as a clean, un-patched v2 of `bedrock-forge-mcp`, rebuilt from approved RAG 2 patterns (see `EXTRACTION_PLAN.md`).
2. **Local AI offloads frontier models.** Qwen, DeepSeek, Gemma, `HFImageEngine` and deterministic builders get real "Blender-like" tools, so local models do heavy sculpting/rigging, texture/PBR work, pre-task guidance and visual grading. Claude spends tokens on direction and review, not geometry.
3. **Path to an in-game engine with closed-loop telemetry.** Built on `engine-telemetry-bus` (`10.2.2.0/24`): in-game AI controllers stream runtime stats (tick budget, FPS, entity/AI behaviour, player friction) back to the Forge to tune the game automatically.

## Constraints that apply to every feature
- Every mutating op goes through `bus.Bus.run`; writes only via `pack.write_text` (fence plus PathGuard); no drive letters or user names in `src/` (resolve via `os_profile.py`).
- Order is enforced: `render_rig_views` -> `export_model`; `visual_gate_check` -> `package_pack`. Gates are keyed to a model fingerprint.
- Stable Bedrock APIs only; no `-beta` script APIs; recipes <= 3x3 with `unlock`; 1.21.30+ `*_mers.png`; binary-alpha icons.
- One heavy model at a time on the 12 GB GPU; every local worker returns to **0 MB** VRAM.
- **Tool budget (<= 10 MCP tools).** Now 10/10 (`forge_status`, `forge_find_pattern`, `project_init`, `model_validate`, `render_rig_views`, `visual_gate_check`, `export_model`, `package_pack`, `forge_guide`, `studio_build`). The surface is full: all new studio capability ships as **`studio_build` ops** (`docs/studio_build.md`), never as new tools.
- Each tool keeps WHEN TO USE / DO NOT USE docs and described parameters (tested).

Feature fields: **Purpose** (why it exists), **AI offload** (Local vs Frontier), **Done** (testable criteria). Source batches refer to `EXTRACTION_PLAN.md` section 2.

---

## Phase 0: Extraction and RAG 2 staging
Goal: every capability we rebuild has an approved card first. No feature code in this phase.

### 0.1 `review_staging` write verification (Prerequisite #0)
- **Purpose:** the extractor README says staging writes 400 until `rag2_store.py` changes land. Inspection shows the fix is committed (`mule-protocol` c3b30d8) and the live server advertises the domain, but no write has been proven.
- **AI offload:** Local: none. Frontier: runs one canary stage and reads the result.
- **Done:** a canary `batch_mine_and_stage` (batch B4, small) writes >= 1 card with `status=under_review`; manifest `review_staging` > 0; approve/reject endpoints respond; extractor README note updated or removed.

### 0.2 Batch mining of Forge 1 (`batch_mine_and_stage`)
- **Purpose:** turn Forge 1 into reviewable cards (invariants, failure traps, tests) without importing code.
- **AI offload:** Local: Qwen distills cards (`QwenDistiller`); AST miner is deterministic. Frontier: none beyond triggering.
- **Done:** batches B1-B10 staged; each card has invariants, >= 1 failure trap and verification tests; RAG 1 failure notes attached; zero Forge 1 paths or secrets in card text.

### 0.3 Human review and approval
- **Purpose:** the only gate between legacy ideas and clean code; keeps patch spaghetti out.
- **AI offload:** Local: pre-flags suspicious cards (workaround language, missing tests). Human decides.
- **Done:** every staged card is approved or rejected; rejected reasons logged; approved cards searchable via `forge_find_pattern`.

### 0.4 Clean blueprint pull and transplant
- **Purpose:** produce the spec we build against, fail-closed on unapproved or non-transplantable cards.
- **AI offload:** Local: Qwen scaffolds module + test skeleton from `get_clean_blueprint`. Frontier: reviews the diff.
- **Done:** the 8 already-approved cards (CoraHarness, `forge_prep_briefing`, ForgeBus, `forge_build_deployable_kit`, `_run_branch`, `generate_studio_image_data`, `HFImageEngine`, ResearchEngine) each have a blueprint in `docs/blueprints/` (spec only) and a tracked build ticket; `NotApproved` is the observed result for an unapproved card.

---

## Phase 1: In-house "Blender-feel" 3D and texture studio
Goal: author a rigged, animated, textured Bedrock asset entirely in Forge 2 with local AI doing the heavy lifting.

### 1.1 Scene tree (flat part graph)
**Status (2026-12-10): done.** `patch_rig` adds atomic JSON patch, `add_part`/`remove_part`/`rename_part`, `translate`/`mirror`/`update_part`, stale-revision rejection and a residual proof; `inspect_rig` gives the outline.
- **Purpose:** editable multi-part models where `update_part`, `translate`, `mirror` touch only the parts named. Foundation for everything else. (B4)
- **AI offload:** Local Qwen emits ops (JSON) against the tree; deterministic code applies them. Frontier only reviews renders.
- **Done:** ops are pure functions with round-trip tests; mirror/translate leave unnamed parts byte-identical; tree validates and exports to `.geo.json`.

### 1.2 Spatial auditors: contact graph, slice and clearance, residual guard
**Status: done.** Contact graph, kinematic audit, residual guard and `slice_audit` (continuity + clearances) run as ops; contact + kinematic audits gate `compile_geo`.
- **Purpose:** catch floating or interpenetrating parts, missing decks, blocked headroom, and unintended changes after a targeted edit. (B4)
- **AI offload:** Local: none needed, pure CPU. Replaces frontier eyeballing of geometry.
- **Done:** contact graph passes on a connected kit and fails on a 1-px gap/overlap; slices X/Y/Z flag a missing layer; residual == 0 outside the edited module; all three run inside `model_validate`.

### 1.3 Canonical rig and armature builder
**Status: done for parts/joints.** `create_rig` (templates biped/quadruped/hull or parametric parts), `CanonicalRig` invariants, kinematic audit with swing-twist limits. Entities/components/triggers are deferred.
- **Purpose:** explicit parent-relative pivots, attached joints, non-zero bounds, swing-twist limits; the base for animation. (B1)
- **AI offload:** Local Qwen proposes bone hierarchy and pivots from a concept/3-view; `rig_kinematic_audit` verifies. Frontier supplies intent only.
- **Done:** rig audit passes on a 2-legged and a vehicle fixture; pivot override refuses without a rig; FRONT is -Z and the SoM triad agrees.

### 1.4 Motion-point builder
**Status: done** (auto joints, explicit anchors, refine + clamp, `triangulate_rig` from view keypoints). `extract_keypoints` (`keypoints.gemma_keypoints`) and `create_rig` `from_keypoints` are now wired (see Phase 2 polish). Live Gemma 4 E2B cannot localise joints, so measured `keypoints` remain the reliable input; `rig_from_reference` refuses hallucinated readings.
- **Purpose:** named attachment/animation anchors (grips, seats, hardpoints) bound to bones. (B1)
- **AI offload:** Local Qwen places points from views; Gemma checks plausibility.
- **Done:** points require an existing rig (fail-closed), survive mirror, and appear on the SoM sheet.

### 1.5 Procedural / parametric mesh builder (no raw `.geo.json` box guessing)
**Status: done.** `compile_geo` (subdivide/inflate/taper/array, packed UVs), `build_organic_mesh`, `relax_and_snap_rig`, `build_kit` (deployable kit) and `run_branch` (atomic ordered dispatcher). Rotated-cube parity between `geometry.validate` and `render.render_sheet` is verified (`294eb97`/`193d24a`, `test_phase15_rotated_cube_parity_xyz`).
- **Purpose:** primitives and macros (hull, limb, panel, kit) that emit valid cubes with 30 px bounds and 6-10+ sculpted sub-cubes; includes rotated-cube support (modelled; validate and render agree). (B2, plus `forge_build_deployable_kit`, `_run_branch`)
- **AI offload:** Local Qwen writes parameter cards/macro calls; deterministic builder generates geometry; Claude never writes cube arrays.
- **Done:** builder output passes `model_validate`; rotated-cube validate and render agree; a deployable-kit fixture passes contact/slice/residual audits; golden-file tests per primitive.

### 1.6 Animation compiler
**Status (2026-12-10): done** as the `compile_animation` op (plus `anim_keyframe_track`, `anim_procedural_cycle`, `anim_controller_graph`); the end-to-end biped gate (rig, mesh, animation, PBR, validate, render, Gemma gate, export, package) passed on 2026-12-10.
- **Purpose:** rig keyframes -> Bedrock `.animation.json` with easing; held-item first/third-person poses and swing. (B3)
- **AI offload:** Local Qwen writes keyframe plans; deterministic exporter compiles; Gemma grades pose renders.
- **Done:** idle/walk/hold/swing exported for a fixture; right-item bone check passes; animation referenced correctly by the entity client file; no `-beta` APIs.

### 1.7 In-house PBR and sprite studio
**Status (2026-12-10): done** as the `paint_pbr` op (`pbr_painter.py`, `pbr_compiler.py`; `backend="hf_image"` via `image_engine.py` is tested only with an injected generator, as no image model is installed here).
- **Purpose:** albedo + `*_mers.png` (1.21.30+), binary-alpha icons, non-overlapping 64x64 UV, 32x32 item icons. Replaces external painting tools. (B5, `generate_studio_image_data`, `HFImageEngine`)
- **AI offload:** Local: `HFImageEngine` for concept/albedo; deterministic shaders for MERS and pixel-grain; Gemma grades. One GPU model at a time, back to 0 MB.
- **Done:** MERS zero under transparent pixels; UV islands do not overlap (tested); icon is binary alpha; image engine serializes `generate()` and releases VRAM; generation failure modes (missing model, unreachable backend) return fail-closed errors.

### 1.8 Reference-image generation and 3-view cutting
**Status: partly done.** `generate_concept`, `concept_art` and `analyze_concept` ops and `concept.py` (turnaround prompt with the flat `#D8DADC` background and 16x16 grain) exist. Live image generation was not run here (no image model installed); the 3-view cut and its alignment tests were not re-checked for this entry.
- **Purpose:** the Concept-First step: a voxel-constrained isometric concept, then 3 orthographic views to drive builders. (B5 `ref_generator`)
- **AI offload:** Local image engine; Claude reads the PNG once to extract proportions and swatches.
- **Done:** deterministic prompt template (flat `#D8DADC` background, 16x16 grain, single subject); 3 views cut with aligned bounds; user reference always overrides.

### 1.9 Single-asset turntable and held-pose rendering
**Status: done (code).** `render.py` provides turntable and held-pose rendering (`416ec24`); SoM marks and the fingerprint-bound render gate are in `render_rig_views`. Frame-count configurability was not re-checked for this entry.
- **Purpose:** better-than-2x2 inspection: multi-angle turntable and held/FPS pose renders extending `render_rig_views`. (B3)
- **AI offload:** Local CPU renderer; Gemma consumes the sheet.
- **Done:** SoM marks on every frame (camera side, triad, ticks, bbox); turntable frame count configurable; render gate records the fingerprint.

### 1.10 Export and packaging hardening
**Status: partly done.** `package_pack` bumps the patch version (`pack._bump_manifest_patch`) and runs the fence audit and `preflight` (no `-beta`). `scripts/build_marketplace_bundle.py` exists, but a dual-SKU (Marketplace strict / Flagship) switch in `package_pack` is not evidenced in `src/`: treat that as open.
- **Purpose:** dual-SKU (Marketplace strict / Flagship) export on top of the existing patch bump and fence audit. (B10)
- **AI offload:** none; deterministic.
- **Done:** every `.mcaddon` bumps patch across BP/RP header, modules and dependencies; Marketplace SKU has zero experimental/`-beta` flags; duplicate-version import is impossible by test.

---

## Phase 2: Local AI supervisor, harness and true visual quality gates
Goal: local models plan, call tools and grade results; the frontier model reviews outcomes, not process.

### 2.1 `forge_guide` hardening (`forge_prep_briefing`)
- **Purpose:** RAG 2-grounded execution plan before any non-trivial task or after a gate failure; briefing capped near 1,500 tokens with VRAM discipline.
- **AI offload:** Local Qwen (coder) or DeepSeek (reasoning) writes the plan; worker shuts down to 0 MB in `finally:`. Frontier consumes only the plan.
- **Done:** briefing <= 1,500 tokens (tested); codex rules injected by task; broken scanner/ledger/index each fail-closed with a clear message; VRAM probe shows 0 MB afterwards.

### 2.2 CoraHarness: talk / think / code modes
- **Purpose:** schema-validated local tool-calling so small models can drive the studio ops safely. (B6)
- **AI offload:** Local models call the allowlisted ops; Frontier never relays routine calls.
- **Done:** outputs validated against schemas with JSON repair; never writes to Mule `/api/rag/query`; ops allowlist enforced; escalation 3B -> 14B only via the lease.

### 2.3 AI usage journal, loop detector and lesson distillation
- **Purpose:** record every tool call (`ai_usage.jsonl`), detect repeated rejections or loops, and distill lessons into `review_staging` so the system learns. (Forge 2 has `usage_log.py` and `distill_usage.py`; add loop detection and trust events from B6.)
- **AI offload:** Local Qwen summarises failures into cards; human approves.
- **Done:** N identical gate rejections raise a loop flag surfaced in `forge_status`; lessons land in `review_staging` with source = usage log; no secrets or user paths in logs.

### 2.4 VRAM/RAM discipline and job queue
- **Purpose:** one heavy model at a time, RAM/VRAM pre-flight and tripwire, non-blocking queue. (B7)
- **AI offload:** n/a (infrastructure); enables every local worker.
- **Done:** a second heavy job queues instead of loading; breach of RAM/VRAM ceiling aborts job; `PASS_QUEUED` is never reported as done; idle VRAM verified 0 MB after every job.

### 2.5 Strict `visual_gate_check` (Gemma 4 vision on :8081; E4B is the target, the model installed here is E2B)
- **Purpose:** grade silhouette, proportions and texture shading against the concept; fail closed on wireframe/flat placeholders, missing server or unparseable verdicts. (B8)
- **AI offload:** Local Gemma grades the SoM sheet against the concept image; deterministic checks (eye-line, grip pivot, seams, binary alpha) run first so Gemma only judges what code cannot.
- **Done:** a flat-color placeholder and a wireframe fixture both FAIL; a good fixture passes; verdict is bound to the model fingerprint; server down = fail closed; Gemma released to 0 MB.

### 2.6 Preflight and marketplace QA gates
- **Purpose:** ContentLog diagnosis, pack audit and marketplace guardrails before packaging. (B8)
- **AI offload:** Local Qwen explains ContentLog errors; the checks are deterministic.
- **Done:** each ContentLog error class maps to a cause and fix; a pack with a `-beta` API or experimental flag is blocked; reports are paged, not dumped into frontier context.

---

## Phase 3: Live in-game telemetry and optimization loop (`10.2.2.0/24`)
Goal: close the loop between the running game and the Forge, then grow toward an embedded engine.

### 3.1 Telemetry frame contract
**Status: done (Forge side).** Frames are MuleValidator-valid task frames on `10.2.2.0/24` (`%TelemetryCollector`) with ASCII single-line JSON; `test_telemetry_fence_gi.py` and `test_phase3.py` cover them. Publication of the contract to RAG 2 `telemetry_bus` was not re-checked (RAG 2 not queried).
- **Purpose:** one versioned, validated frame format for runtime metrics on the `engine-telemetry-bus` (CamelCase `%Node` names, `GI_1..GI_3`, MuleValidator frames).
- **AI offload:** Local Qwen writes/validates schemas; frontier reviews the contract once.
- **Done:** frame types for tick latency, FPS, entity counts, AI state transitions and player-friction events; ASCII single-line JSON validated by MuleValidator; contract published to RAG 2 `telemetry_bus`.

### 3.2 In-game reporter (Bedrock script side)
**Status: done, adaptive; overhead only partly verified.** `telemetry_reporter.js` (`[FORGE_TELEMETRY]`, `script_ms` vs `wall_tick_ms`, interval backs off under load) plus the legacy `forge_telemetry.js` (`FORGE_TEL`); the transport is ContentLog. `script_ms` was seen live on `0.2.3`; a measured under-1 ms/tick figure from a BDS run is not recorded here.
- **Purpose:** stable `@minecraft/server` APIs only; sample tick budget, entity counts and AI states with bounded per-tick cost (tick budget math from B9) and emit through content-log or a stable channel. (Exact outbound transport is an open question: Bedrock scripts cannot open raw sockets, so the first version writes structured ContentLog/`world.setDynamicProperty` data that the Forge collects.)
- **AI offload:** Local Qwen generates reporter scripts from a template; Forge validates APIs.
- **Done:** reporter overhead measured and capped (target < 1 ms/tick, tested in a BDS run); zero `-beta` APIs; sampling rate adaptive under load.

### 3.3 Forge-side collector and bus bridge
**Status: done for ingest; config push not evidenced.** `collect_telemetry` / `telemetry_collector.py` rejects malformed frames and reports tick_ms mean, p50, p95 and p99; `scripts/ingest_live_telemetry.py` stages the newest ContentLog and runs it. Pushing tuned configs back to the pack is not evidenced: open.
- **Purpose:** ingest runtime metrics bi-directionally on the bus and store rolling windows for analysis; also push tuned configs back. (B9, `deploy_watcher`, `live_playtest`)
- **AI offload:** deterministic ingest; Local models read summaries only.
- **Done:** collector survives malformed frames (rejects, logs); stats queryable (p50/p95 tick time per scenario); round-trip config push is gated by `GI_1..GI_3` and fenced to the pack.

### 3.4 Local-AI bottleneck diagnosis and tuning
**Status: partly done.** `ingest_live_telemetry.py` prints deterministic optimization proposals (`--optimize-llm` is opt-in). A seeded bad-scenario loop with a measured before/after improvement is not recorded: open.
- **Purpose:** DeepSeek/Qwen read telemetry summaries, find bottlenecks (e.g. runaway entity counts, expensive AI loops) and propose config/script changes as reviewable diffs.
- **AI offload:** Local reasoning model does the analysis; frontier approves risky changes only.
- **Done:** on a seeded bad scenario the loop identifies the cause and proposed fix; re-run shows measured improvement; proposals never auto-apply without the gate.

### 3.5 Player-experience signals
**Status: done (`294eb97`).** Privacy-safe friction metrics `death_hotspots`, `stuck_duration` and `ui_abandonment` (player names and UUIDs stripped), tested in `test_friction_metrics.py`.
- **Purpose:** measure friction (deaths at the same spot, stuck/idle time, UI abandonment) to optimise gameplay, not just performance.
- **AI offload:** Local model clusters events; human decides design changes.
- **Done:** at least three friction metrics defined, privacy-safe (no player names or identifiers stored), with tests.

### 3.6 Embedded-engine foundation
**Status: design doc only (`294eb97`).** `docs/EMBEDDED_ENGINE.md` covers the shared bus contract, budgeted template guardrails and scope decisions. The working prototype controller tuned from telemetry is not built: the milestone is open.
- **Purpose:** long-term: runtime AI controllers and the Forge share one bus protocol so Forge 2 evolves from creator studio toward an engine living in the game.
- **AI offload:** Local models author controller logic within safe, budgeted templates.
- **Done (milestone only):** design doc plus a working prototype controller (e.g. one mob behaviour tuned automatically from telemetry) demonstrated end to end; scope decisions for the real engine recorded.

---

## Phase map
| Phase | Exit gate |
|---|---|
| 0 | Canary write proven; B1-B10 staged and reviewed; 8 approved cards have build tickets |
| 1 | A rigged, animated, PBR-textured asset built end to end with local AI and no external tools; packaged `.mcaddon` imports in-game |
| 2 | `forge_guide`, harness and strict visual gate in daily use; placeholders fail; idle VRAM 0 MB |
| 3 | Measured runtime telemetry from a live world drives one automatic, verified optimisation |

## Decisions (confirmed 2026-12-10)
1. The 10th MCP slot is a unified `studio_build(op=...)` tool; 3D/rig/mesh/animation/PBR capabilities ship as `op` modes, not new tools.
2. Phase 3 telemetry uses a ContentLog / dynamic-property collector: Bedrock scripts write stats, the Forge collects them onto `10.2.2.0/24`.

## Open items
- **Unverified here (2026-12-10, extractor lives outside this repo and was not re-checked):** `batch_mine_and_stage` cannot be scoped to files (it takes the top-N per repo), so batches B1-B10 need a file/name filter in the extractor before they can be staged selectively.
- **Unverified here (2026-12-10, same extractor):** `use_qwen=True` failed in the extractor MCP: `MED_LLAMA_SERVER` / `MED_QWEN_MODEL` are not set in its `.mcp.json` env.
- **Done (2026-12-18, `62c67b2`):** the `forge_sentinel` `0.2.6` manifests and the `RP/particles`, `RP/pbr`, `RP/textures/particle` files are committed; `0.2.6` is staged to both GDK roots and matches the packaged `.mcaddon`.
- **Done (2026-12-18, `62c67b2`):** `startForgeTelemetry` `emitTick` option; `forge_sentinel` `0.2.6` uses it.
- **Open (2026-12-18):** verify `forge_sentinel` `0.2.6` in game (single tick emitter in the ContentLog, friction frames still present) once the GPU is free; the 20:45 ContentLog findings above were for an earlier build.

## Phase 2 status (2026-12-10)
- **2.1 done:** `forge_guide` mode `guide` scans the project, injects Bedrock rules by task, caps the briefing at 1,500 tokens (errors never truncated) and has Qwen (router, :8082) draft `studio_build` steps that code validates (allowlist, no raw cubes, in-memory dry run) before they are returned.
- **2.2 done:** `harness.py` validates `{op, spec}` calls against the studio allowlist, never posts to `/api/rag/query`, and scrubs paths/emails/secrets.
- **2.3 done:** loop detector (repeated rejections, repeated calls) surfaces in `forge_status`; lessons stage to `review_staging` with `source=usage_log`.
- **2.4 done (`193d24a`):** `worker_manager.py` enforces one heavy model at a time with release-in-`finally`, pre-flight `RAM_TRIPWIRE` / `VRAM_TRIPWIRE` (`GlobalMemoryStatusEx` + `nvidia-smi`), and non-blocking single-slot `PASS_QUEUED` serialization (`try_acquire_heavy_job` / `release_heavy_job`).
- **2.5 done:** `visual_gate_check(kind="entity")` runs deterministic checks first (articulation, textured, non-flat albedo, varied MERS, no floating parts), then Gemma with a four-criterion checklist (all must be yes). Models installed here: Gemma 4 **E2B** (not E4B).
- **2.6 done (`1631ee5`):** `preflight.py` runs inside `package_pack` (after the fence audit): readable lang names, referenced textures exist, valid `menu_category`, `@minecraft/server(-ui)` stable (no `-beta`) with populated `API_MIN_ENGINE` (`server 2.0.0–2.10.0`, `server-ui 2.0.0–2.2.0`), Script API v2 & `1.26+` entity behavior lints, and opt-in `1.21.120`/`1.21.130` lighting/cubemap/particle-PBR floors. `scripts/verify_content_log.py` provides deterministic pack-grouped ContentLog parsing with JSON auto-tickets. `forge_guide` runs `harness.distill_traps` in its wrap-up on every call.
- **Live verification (2026-12-10, Gemma 4 E2B):** Qwen guide with `studio_steps` grammar, test_sentinel build (rig, motion points, organic mesh, animation, geo, `paint_pbr`), render, live Gemma gate PASS, raw box FAIL closed (deterministic: not articulated, untextured), export, package, DeepSeek `audit` and `loop_break` against `audit_plan`/`loop_plan` all ran; no llama-server remained afterwards (GPU readings drift by desktop apps, so the 0 MB delta is checked by process, not by the raw total).
- **Gate calibration (live, Gemma 4 E2B):** the vision model judges only TEXTURED / SHADED / GROUNDED from front + 3/4 crops of a texture-mapped sheet; articulation and floating parts are decided in code first. Textured biped PASS, flat render FAIL, single box FAIL. E2B cannot localise joints: `rig_from_reference` cross-checks head_top/foot against the image silhouette and refuses hallucinated readings, so supplying measured `keypoints` is the reliable path until a stronger vision model is installed.
- **DeepSeek audit quality:** answers use only studio ops, but its arithmetic advice is weak (it proposed a Z shift for an X overlap); treat it as a second opinion and verify with `audit_spatial`.

## Contracts, harness and grammars (updated 2026-12-17)
- `contracts.py` is the registry for **10 tools + 41 studio ops** (including `spawn_rules`, `loot_table`, `local_lighting`, `particle_vfx`, `sound_definitions`, `donor_parity`); `tools/export_contracts.py` writes `schemas/` (tool, op, local-model JSON Schemas; GBNF grammars) and `docs/TOOL_CONTRACTS.md`.
- `ToolHarness` (`harness.py`) wraps every tool: pre-gate (H_PARAM/H_VECTOR/H_PATH/H_OP), stage gate (H_GATE), telemetry with op/args hash/VRAM delta, LOOP WARNING at 2 repeats, `distill_traps` to `review_staging`.
- `tools/index_tool_contracts.py` indexes contracts into RAG 2 `mcp_tool_contracts` (idempotent; verified searchable by name and `when`).
- Fixed: `studio_build` rollback now restores binary files; lessons are staged through `/api/rag2/write` (RAG 2 has no `/stage` or `/api/rag/query` route).

## Phase 2 polish, Phase 3 & Showcase Status (2026-12-16, `9ae5946` / `mule-protocol` `1dedfcc`)
*Historical: superseded by Current Status below (`11` -> `12` `local_locked`; `forge_sentinel` `0.2.1` -> `0.2.6` staged and packaged, see Current Status).*
- **DeepSeek context:** `forge_guide` audit/loop_break compute spatial facts (bounds, gaps, overlaps, floating parts, part ids) and exact failure counts in `diagnostics.py` and put them in the prompt; audit fixes naming an unknown rig or part are rejected in code (live DeepSeek had invented `part_1..3`).
- **Gemma 4 E2B live finding:** a crude 3-box stack that passes the articulation/texture prechecks PASSED the vision gate; adding a DETAILED question made E2B reject the legitimate biped too, so it cannot judge detail. Detail is now enforced in code (`quality.MIN_ENTITY_CUBES = 6`); the 3-box stack fails closed before Gemma is asked. No llama-server remained afterwards.
- **extract_keypoints / HFImageEngine:** `gemma_keypoints` and `HFImageEngine` were already approved in RAG 2. `extract_keypoints` + `create_rig(from_keypoints=...)` drive proportions from a reference; `image_engine.py` is the clean-room engine, wired as `paint_pbr(backend="hf_image")`. Not run live: diffusers and an image-model folder are not installed here (tested with an injected generator).
- **Routing & training alignment (`data/branch_routing.json` / `mule-protocol` `1dedfcc`):** `11` `local_locked` branches (`issue_hunter` + 10 `studio_build` ops including `mesh_mirror`), `140` balanced vision rows, and `-SkipStageA` pipeline support.
- **Phase 1.5 & 3.5–3.6 (`294eb97`, `193d24a`):** Rotated-cube parity verified across `geometry.validate` and `render.render_sheet`; privacy-safe Phase 3.5 friction metrics (`death_hotspots`, `stuck_duration`, `ui_abandonment`) and `docs/EMBEDDED_ENGINE.md` shipped.
- **Showcase & Phase 3 live telemetry:** `scripts/build_forge_sentinel.py` builds `forge_sentinel` `0.2.1` (21 bones, 27 cubes, 5 combat animations, `anim_controller_graph` with `blend_via_shortest_path: true` and `math.lerp` damping, `*_mers.png` PBR), staged to GDK `"My World"` with `compat_matrix.py` reporting `vibrant_visuals_ready: true` and `0` conflicts across 6 packs. `scripts/ingest_live_telemetry.py` and `51f55d0`'s `wall_tick_ms` / `script_ms` split in `telemetry_reporter.js` are shipped; `Users\Shared` `0.1.1` shadowing cleared to backup so the next playtest loads `0.2.1` cleanly.

## Current Status (2026-12-18, `62c67b2`)
- **`forge_sentinel` `0.2.3` -> `0.2.4`:** `0.2.3` verified clean (`0.8 px` leg gap via `open_leg_gap`, opposite-phase walk `phase_lag=0.5`, `telemetry_reporter.js` `script_ms` live); `0.2.4` adds 12 emissive `particle_vfx` sparks (`1.10.0` + `1.21.30` `*_mers.png` + `pbr/global.json`) and `sound_definitions` combat audio (`1.20.20`), passes `preflight` (`0` errors, `1.26.0+` AI rules verified), and is packaged & staged to both GDK roots.
- **Contracts & preflight:** `10/10` MCP tool cap, `39/39` `studio_build` ops documented, `preflight.API_MIN_ENGINE` locked (`@minecraft/server` `2.0.0`–`2.10.0`, `@minecraft/server-ui` `2.0.0`–`2.2.0`), zero `-beta` dependencies.
- **Telemetry & routing:** `scripts/ingest_live_telemetry.py --summary-only` shipped; `data/branch_routing.json` synced with `mule-protocol` `134165a` (`12` `local_locked` including `studio_build.compile_geo` and `studio_build.mesh_mirror`).
- **`forge_sentinel` `0.2.5` (`93bebc9`):** removed the invalid vanilla `sound_definitions` path from the pack builder (the `0.2.4` combat audio pointed at sounds that do not exist) and added `preflight.check_sound_definitions`, which fails when a definition references a missing sound file. Kept intact: `0.8 px` leg gap (`open_leg_gap`), opposite-phase walk (`phase_lag=0.5`), the 12 emissive `particle_vfx` sparks.
- **Live ContentLog (20:45 playtest, as reported by the user; not re-read for this document):** `103` telemetry frames, `0` dropped, zero particle / MERS / PBR errors.
- **Staged = packaged `0.2.6` (`62c67b2`):** `showcase_output/forge_sentinel/dist/forge_sentinel-0.2.6.mcaddon` (git-ignored) and both GDK roots (`Users\Shared` and `Users\1268617288353056345`, BP and RP) hold the same `0.2.6`: all 142 files in the package were hash-compared (SHA-256) against both staged roots with 0 mismatches. The `0.2.5` vs `0.2.6` gap noted on 2026-12-17 is closed; the `0.2.6` manifests and the `RP/particles`, `RP/pbr`, `RP/textures/particle` files are committed in `62c67b2`.
- **`FORGE_TEL` vs `[FORGE_TELEMETRY]` (done in `62c67b2`: `emitTick` option):** `startForgeTelemetry` now takes `emitTick` (default `true`); `false` suppresses only the periodic legacy `tick` frame (and its entity census). `forge_sentinel` `0.2.6` calls `startForgeTelemetry({ emitTick: false })`, so `telemetry_reporter.js` (`[FORGE_TELEMETRY]`, `ms = script_ms`, separate `wall_tick_ms`) is the single tick emitter. `death` / `damage_taken` / `lag_report` friction, `ai_state` frames and `emitHeartbeat()` (used by `forge_manual.js`) are unchanged, and `telemetry_collector` still accepts both markers. Default projects from `project_init(telemetry=true)` keep the legacy tick.
- **Test suite (run on `62c67b2`):** full `pytest -q` green (`475 passed`, `0` failures, 97 warnings; was `472` on `93bebc9`, the `+3` are the new `emitTick` tests in `test_forge_telemetry_js.py`). `10` `@mcp.tool` decorators and `39` `studio_build` ops (`studio.OPS`) unchanged.
