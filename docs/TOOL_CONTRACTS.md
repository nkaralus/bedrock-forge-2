# Tool contracts

Generated from `src/bedrock_forge_2/contracts.py` by `python tools/export_contracts.py`; do not edit by hand.
Machine-readable forms: `schemas/tools/*.schema.json`, `schemas/studio_ops/*.schema.json`, GBNF grammars in `schemas/grammars/*.gbnf`, and the RAG 2 domain `mcp_tool_contracts` (ids `forge2-tool-<name>`, `forge2-op-<name>`).

Conventions: every call passes the `ToolHarness` first (types, required fields, `[x, y, z]` vectors, ASCII project-relative paths, stage gates), then the Mule bus. Property order in the schemas is the order grammars emit. Numeric bounds are checked by the harness; grammars constrain shape only.

Stage order is enforced: `render_rig_views` -> `visual_gate_check` -> `export_model` -> `package_pack`; paint textures (`paint_pbr`) before `render_rig_views`.

## Tools

| tool | when |
|---|---|
| [`project_init`](#project_init) | Once, at the start of a new add-on: create BP/RP manifests and src/models. |
| [`model_validate`](#model_validate) | After every edit to a model and before render_rig_views: geometry, UV, floating-part and detail checks. |
| [`render_rig_views`](#render_rig_views) | After model_validate passes: render the Set-of-Mark sheet (views, anim_strip, turntable, or held_pose) and record the render gate. |
| [`visual_gate_check`](#visual_gate_check) | After render_rig_views on the current model version: deterministic quality checks, then the vision reviewer. |
| [`export_model`](#export_model) | After render_rig_views: copy the model to RP/models/entity/<export_name>.geo.json. |
| [`package_pack`](#package_pack) | Last step: zip BP and RP into dist/<project>-<version>.mcaddon once every exported model has a visual pass. |
| [`forge_status`](#forge_status) | First call of a session or when a path/service problem is suspected: resolved paths, workers, RAG 2, loop flags. |
| [`forge_find_pattern`](#forge_find_pattern) | Before designing a capability: search RAG 2 for approved patterns, tool contracts, bus rules or paths. |
| [`forge_guide`](#forge_guide) | At the start of non-trivial work (mode guide, Qwen) or after a failure/loop (audit, loop_break: DeepSeek). |
| [`studio_build`](#studio_build) | To create, edit, audit, animate, compile or paint a rig through one of the studio ops; each op has its own contract. |

### `project_init`

**When:** Once, at the start of a new add-on: create BP/RP manifests and src/models.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `display_name` | string |  | "" | len <= 64 |
| `telemetry` | boolean |  | false |  |
| `script_api` | `2.10.0` \| `1.13.0` |  | "2.10.0" |  |
| `pbr` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `project` | string | yes |
| `created` | array[string] (0..*) | yes |
| `root` | string | yes |

**Invariants**

- Refuses an existing project.
- Manifests use stable APIs only; every UUID is a fresh uuid4 minted once at init and persisted (two inits of one name never share UUIDs; a rerun never regenerates them).
- telemetry=true adds BP/scripts/forge_telemetry.js (emits `FORGE_TEL {json}` lines for studio_build op=collect_telemetry), the Forge Test Manual item with BP/scripts/forge_manual.js and test_manifest.js, and a stable script module (entry scripts/main.js) for the chosen script_api: 2.10.0 (default) = @minecraft/server 2.10.0 + @minecraft/server-ui 2.2.0 + min_engine_version [1, 26, 50]; 1.13.0 = server 1.13.0 + server-ui 1.3.0 + [1, 21, 30].
- pbr=true adds "capabilities": ["pbr"] to the RP manifest; project_init never writes lighting, fog, sky or local_lighting content.

**Failure traps**

- Name not snake_case 2-32 chars (GI_2).
- Project already exists.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "project_init",
  "arguments": {
    "name": "demo_mob",
    "display_name": "Demo Mob"
  }
}
```

### `model_validate`

**When:** After every edit to a model and before render_rig_views: geometry, UV, floating-part and detail checks.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `model_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` | yes |  | ASCII project-relative .geo.json path, e.g. src/models/ship.geo.json |
| `kind` | `block` \| `entity` |  | "block" |  |
| `block_file` | string |  | "" | len <= 300 |
| `local_lighting_file` | string |  | "" | len <= 300 |

**Returns**

| key | type | always present |
|---|---|---|
| `ok` | boolean | yes |
| `errors` | array[string] (0..*) | yes |
| `warnings` | array[string] (0..*) | yes |
| `cubes` | integer | yes |
| `bounds` | object |  |
| `fingerprint` | string | yes |

**Invariants**

- Read-only; never fixes the model.
- kind=block enforces the 30 px bound and 6+ cube detail; entity allows 512 px.
- The fingerprint covers the model and every project texture.
- block_file adds the lighting checks: open-lattice fixtures, light_dampening 0, ambient_occlusion 0.0, anti-bleed emission <= 11 (warning).

**Failure traps**

- Validating the wrong kind (a mob as 'block' fails the 30 px bound).
- Textures missing or non-binary alpha are reported as errors.
- A lantern with a solid glass core or ambient occlusion fails the lighting checks.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "model_validate",
  "arguments": {
    "project": "demo_mob",
    "model_file": "src/models/bob.geo.json",
    "kind": "entity"
  }
}
```

### `render_rig_views`

**When:** After model_validate passes: render the Set-of-Mark sheet (views, anim_strip, turntable, or held_pose) and record the render gate.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `model_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` | yes |  | ASCII project-relative .geo.json path, e.g. src/models/ship.geo.json |
| `kind` | `block` \| `entity` |  | "block" |  |
| `mode` | `views` \| `anim_strip` \| `turntable` \| `held_pose` |  | "views" |  |
| `anim_file` | ['string', 'null'] |  |  | ASCII project-relative path; no drive letters, no '..' |
| `anim_name` | ['string', 'null'] |  |  | len <= 128 |
| `frames` | `4` \| `8` |  | 4 |  |
| `hand` | `main_hand` \| `off_hand` |  | "main_hand" |  |
| `view` | `first_person` \| `third_person` |  | "first_person" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `sheet` | string | yes |
| `views` | array[string] (0..*) |  |
| `bbox` | object | yes |
| `cubes` | integer | yes |
| `defect_code` | `CLEAN` \| `AABB_INTERSECTION` \| `COPLANAR_Z_FIGHT` \| `VIEWPORT_BOUNDS_CLIP` \| `DETACHED_HIERARCHY` \| `EYE_RELIEF_VIOLATION` |  |
| `fingerprint` | string | yes |

**Invariants**

- Paint textures BEFORE rendering: the sheet maps the albedo through the box-UV and the texture fingerprint feeds the gate.
- Editing the model afterwards invalidates the gate.

**Failure traps**

- Invalid model: the gate is not recorded.
- Rendering before paint_pbr yields flat colours that the strict gate rejects.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "render_rig_views",
  "arguments": {
    "project": "demo_mob",
    "model_file": "src/models/bob.geo.json",
    "kind": "entity"
  }
}
```

### `visual_gate_check`

**When:** After render_rig_views on the current model version: deterministic quality checks, then the vision reviewer.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `model_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` | yes |  | ASCII project-relative .geo.json path, e.g. src/models/ship.geo.json |
| `question` | string |  | "" | len <= 300 |
| `kind` | `block` \| `entity` |  | "block" |  |
| `concept_image` | ['string', 'null'] |  |  | ASCII project-relative path; no drive letters, no '..' |
| `mode` | `views` \| `anim_strip` |  | "views" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `passed` | boolean | yes |
| `reason` | string | yes |
| `fingerprint` | string | yes |

**Invariants**

- Requires render_rig_views for this exact fingerprint.
- kind=entity needs >=3 bones and pivots, a non-flat albedo, a varied *_mers.png and no floating parts before Gemma is asked.
- Fails closed when the vision server is down or answers unparseably.

**Failure traps**

- Flat, untextured, unarticulated or floating models FAIL without asking the model.
- Vision worker cannot start: no pass is recorded.

**VRAM budget:** 3800 MiB peak (gemma)

**Example**

```json
{
  "tool": "visual_gate_check",
  "arguments": {
    "project": "demo_mob",
    "model_file": "src/models/bob.geo.json",
    "question": "",
    "kind": "entity"
  }
}
```

### `export_model`

**When:** After render_rig_views: copy the model to RP/models/entity/<export_name>.geo.json.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `model_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` | yes |  | ASCII project-relative .geo.json path, e.g. src/models/ship.geo.json |
| `export_name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |

**Returns**

| key | type | always present |
|---|---|---|
| `exported` | string | yes |
| `fingerprint` | string | yes |

**Invariants**

- Requires render_rig_views for this exact fingerprint.
- Files declaring minecraft:player are fenced.

**Failure traps**

- Exporting before rendering is refused.
- Identifier 'minecraft:player' is refused.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "export_model",
  "arguments": {
    "project": "demo_mob",
    "model_file": "src/models/bob.geo.json",
    "export_name": "bob"
  }
}
```

### `package_pack`

**When:** Last step: zip BP and RP into dist/<project>-<version>.mcaddon once every exported model has a visual pass.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |
| `version` | string `^[0-9]{1,4}[.][0-9]{1,4}[.][0-9]{1,4}$` | yes |  |  |
| `bump` | boolean |  | true | true (default): raise the manifest patch version first. false: package the current manifest version without touching the manifests or forge_build_info.js; version must equal it. |
| `deploy` | boolean |  | false | false (default): never touch the com.mojang dev folders. true: also replace the development_behavior_packs / development_resource_packs copies; an unbumped build is refused. |

**Returns**

| key | type | always present |
|---|---|---|
| `package` | string | yes |
| `models` | array[string] (0..*) | yes |

**Invariants**

- Requires visual_gate_check at level visual for every exported model fingerprint (with the texture fingerprint).
- bump=true (default) bumps the manifest patch version; bump=false packages the current manifest version and leaves the manifests and forge_build_info.js untouched (version must equal it).
- deploy=false (default) never touches com.mojang; deploy=true replaces the dev copies and refuses an unbumped build (also with bump=false).
- The archive is built in a temp file, path-checked and atomically moved into dist/; superseded <project>-*.mcaddon files are removed only afterwards, and a failed run keeps the last good archive and restores the manifests.
- Preflight rejects a hardcoded semver literal passed to telLog/banner/announce in BP/scripts/*.js (use BUILD.version from the generated forge_build_info.js).
- Textures must pass the PBR/binary-alpha validation.

**Failure traps**

- Nothing exported yet.
- A model changed after its visual pass.
- A fenced identifier anywhere in the pack.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "package_pack",
  "arguments": {
    "project": "demo_mob",
    "version": "0.1.0"
  }
}
```

### `forge_status`

**When:** First call of a session or when a path/service problem is suspected: resolved paths, workers, RAG 2, loop flags.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `hunt` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `profile` | object | yes |
| `subnet` | string | yes |
| `projects` | array[string] (0..*) | yes |
| `eyes_up` | boolean | yes |
| `rag2_up` | boolean | yes |
| `models` | object |  |
| `recent_usage_summary` | object |  |
| `loops` | array[object] (0..*) | yes |

**Invariants**

- Read-only.
- loops lists repeated rejections and repeated calls from ai_usage.jsonl.

**Failure traps**

- Services down are reported, not raised.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "forge_status",
  "arguments": {}
}
```

### `forge_find_pattern`

**When:** Before designing a capability: search RAG 2 for approved patterns, tool contracts, bus rules or paths.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `query` | string | yes |  | len <= 200, len >= 1 |
| `domain` | `distilled_patterns` \| `mcp_tool_contracts` \| `telemetry_bus` \| `pc_paths` \| `repo_catalog` |  | "distilled_patterns" |  |
| `limit` | integer |  | 5 | >= 1, <= 20 |

**Returns**

| key | type | always present |
|---|---|---|

**Invariants**

- review_staging is never offered.
- distilled_patterns results are filtered to status=approved.

**Failure traps**

- RAG 2 down raises; free text is matched with FTS, so use identifier words.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "forge_find_pattern",
  "arguments": {
    "query": "deployable kit",
    "domain": "distilled_patterns",
    "limit": 5
  }
}
```

### `forge_guide`

**When:** At the start of non-trivial work (mode guide, Qwen) or after a failure/loop (audit, loop_break: DeepSeek).

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `task` | string | yes |  | len <= 2000, len >= 1 |
| `repo_path` | string |  | "" | len <= 260 |
| `error_context` | string |  | "" | len <= 4000 |
| `model_role` | string |  | "router" | len <= 64 |
| `stage_lessons` | boolean |  | false |  |
| `mode` | `guide` \| `audit` \| `loop_break` \| `telemetry_optimize` |  | "guide" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `mode` | string | yes |
| `loop_flags` | array[object] (0..*) | yes |
| `vram_mb` | object | yes |

**Invariants**

- Read-only guidance; drafted specs are validated by code and never executed.
- Workers are stopped in finally: and VRAM is reported before/after.
- Local replies are constrained by the schemas/grammars GBNF for their output.
- audit and loop_break receive exact spatial facts and failure counts computed in Python (precomputed_spatial_facts); the model never does coordinate math.
- telemetry_optimize reads <project>/telemetry/frames.jsonl (written by studio_build op=collect_telemetry): code computes the statistics, DeepSeek diagnoses, Qwen drafts optimizations.

**Failure traps**

- audit mode without error_context is refused.
- loop_break with no loop flag is refused.
- Draft invalid after one retry: drafted_specs.valid is false.
- telemetry_optimize without repo_path or collected frames is refused.

**VRAM budget:** 9500 MiB peak (qwen, deepseek)

**Example**

```json
{
  "tool": "forge_guide",
  "arguments": {
    "task": "build a biped goblin mob with a walk animation",
    "repo_path": "demo_mob",
    "mode": "guide"
  }
}
```

### `studio_build`

**When:** To create, edit, audit, animate, compile or paint a rig through one of the studio ops; each op has its own contract.

**Parameters**

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `op` | `create_rig` \| `rig_from_reference` \| `place_motion_points` \| `patch_rig` \| `inspect_rig` \| `build_organic_mesh` \| `triangulate_rig` \| `relax_and_snap_rig` \| `audit_spatial` \| `slice_audit` \| `build_kit` \| `compile_animation` \| `anim_keyframe_track` \| `anim_procedural_cycle` \| `anim_controller_graph` \| `compile_geo` \| `compile_geo_archetype` \| `compile_geo_part` \| `paint_pbr` \| `compile_entity` \| `compile_item` \| `compile_block` \| `compile_building` \| `refine_detail_passes` \| `concept_art` \| `generate_concept` \| `analyze_concept` \| `extract_keypoints` \| `budget_lod` \| `collect_telemetry` \| `run_branch` \| `spawn_rules` \| `loot_table` \| `local_lighting` \| `particle_vfx` \| `sound_definitions` \| `donor_parity` \| `mesh_mirror` \| `mesh_extrude_taper` \| `mesh_bevel_chamfer` \| `mesh_auto_uv` | yes |  |  |
| `spec` | object | yes |  | Op arguments; validated against that op's contract |
| `project` | string `^[a-z][a-z0-9_]{1,31}$` | yes |  | snake_case ASCII, 2-32 chars |

**Returns**

| key | type | always present |
|---|---|---|
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Every write is fenced to the project and committed atomically with rollback.
- Raw cube lists are refused everywhere.
- Handlers are pure; only the commit step writes.

**Failure traps**

- Unknown op or spec outside the op's schema is rejected before any handler runs.
- A failing audit or residual check writes nothing.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "inspect_rig",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

## studio_build ops

| op | when |
|---|---|
| `create_rig` | Start a new rig from a template (biped, quadruped, hull) or explicit parametric parts. |
| `rig_from_reference` | A reference image exists and the biped proportions should follow it (head, torso, leg, arm scales). |
| `place_motion_points` | After the rig exists and before animating: add joints/anchors bound to bones. |
| `patch_rig` | To change an existing rig atomically (JSON patch or translate/mirror/update/add/remove/rename part). |
| `inspect_rig` | To read a compact outline of a rig before editing it (read-only). |
| `build_organic_mesh` | For smooth organic shapes (creatures, rocks): a watertight surface-net mesh and merged cubes. |
| `triangulate_rig` | To turn multi-view 2D keypoints into 3D positions (optionally stored as motion points). |
| `relax_and_snap_rig` | When parts interpenetrate, leave small gaps or float above y=0. |
| `audit_spatial` | Before compiling or after a patch: contact graph, kinematic limits and an optional residual check (read-only). |
| `slice_audit` | Before build_kit: layer continuity and clearance envelopes of a deployable kit (read-only). |
| `build_kit` | To turn an audited module layout into a rig (flush modules, contact graph, residual-checked). |
| `compile_animation` | After place_motion_points: default walk/idle (or swing) or explicit keyframes into a Bedrock .animation.json. |
| `compile_geo` | When the rig is final: deterministic .geo.json with packed box-UVs; refuses invalid geometry. |
| `anim_keyframe_track` | Compile explicit bone keyframe tracks (rotation, position, scale) into 1.10.0 .animation.json after validating bones against .geo.json. |
| `anim_procedural_cycle` | Deterministically generate cyclical keyframe math (continuous_spin, hover_bob, oscillate, drag_lag, overshoot_envelope) into 1.10.0 .animation.json. |
| `anim_controller_graph` | Compile 1.10.0 animation controller state machine and wire animations + scripts.animate into client entity JSON. |
| `mesh_bevel_chamfer` | Generate a stepped / chamfered hull or armour plate from width, height, depth and chamfer_size (no hand-computed cube offsets). |
| `mesh_extrude_taper` | Generate a multi-segment tapered / bent bone chain (tail, horn, limb, wing finger) along one axis; every segment overlaps its parent. |
| `spawn_rules` | Emit BP/spawn_rules/<name>.json (1.8.0 or 1.17.0) with population_control, brightness/difficulty filters, weight, and optional underground flag. |
| `loot_table` | Emit BP/loot_tables/<path>.json with pools, rolls, weighted entries, and optional random_chance_with_looting. |
| `local_lighting` | Emit RP/local_lighting/local_lighting.json (1.21.120) with point_light/static_light entries; rejects legacy point_lights/global.json. |
| `particle_vfx` | Emit RP/particles/<name>.json (1.10.0) + emissive *_mers particle texture_set.json (1.21.30); optional RP/pbr/global.json (1.21.40). |
| `sound_definitions` | Emit/merge RP/sounds/sound_definitions.json (1.20.20) with string __use_legacy_max_distance='true'; never emits BP server_sound_definitions. |
| `donor_parity` | Before packaging a port from a working donor project: audit <project>/parity.json so no donor feature is silently dropped or left as stub geometry (read-only). |
| `mesh_mirror` | Mirror *_left <-> *_right bones across the X axis (origins, pivots, rotations, joint_limits, fresh box UV) with plane separation kept. |
| `mesh_auto_uv` | Deterministic shelf-packed box-UV atlas for every cube of a .geo.json: zero UV_OUT_OF_BOUNDS and zero UV_OVERLAP. |
| `compile_geo_archetype` | Assemble a verified parametric rig and compiled .geo.json from a template archetype (biped, quadruped, hull). |
| `compile_geo_part` | Add or update a structured parametric bone/part in src/models/<model>.geo.json with parent-pivot and joint_limits normalization. |
| `paint_pbr` | After compile_geo and BEFORE render_rig_views: shaded albedo, *_mers.png and texture_set per cube face. |
| `compile_entity` | After compile_geo and paint_pbr: generate the BP entity, RP client entity and en_US.lang entries deterministically (never hand-write entity JSON). |
| `compile_item` | Compile a custom Bedrock item: 32x32 binary-alpha PNG, item_texture.json, BP/items/<id>.json, en_US.lang, and Forge Test Manual button. |
| `compile_block` | Compile a custom Bedrock block: BP/blocks/<id>.json with an explicit minecraft:display_name, the tile.<ns>:<id>.name lang line, a terrain_texture.json entry and a 16x16 texture (optional PBR MERS set). |
| `compile_building` | Compile a deterministic Bedrock building structure script, layout JSON, and Spawn Test Building button in Forge Test Manual. |
| `refine_detail_passes` | Run up to 8 progressive detail passes (structure, high-contrast PBR, hierarchical wave animations, and controller audit). |
| `concept_art` | Generate or import a multi-view concept reference PNG into src/concepts/<name>/turnaround.png. |
| `generate_concept` | Before designing a mob with no user reference: a front / side / three-quarter turnaround on a neutral background (HFImageEngine), or import a project PNG as the concept. |
| `analyze_concept` | After generate_concept: Gemma reads the turnaround into structured direction (proportions, attachments, tapers, material zones, palette); code validates it. |
| `extract_keypoints` | A reference image should drive biped proportions: Gemma reads head/shoulder/hip/wrist/foot, code validates them, then create_rig(from_keypoints=name) builds the rig. |
| `budget_lod` | Before shipping an in-game controller: how many ops per tick fit the time share, how many ticks a job needs, and which LOD tier a viewer gets (read-only). |
| `collect_telemetry` | After an in-game session: normalise ContentLog / dynamic-property telemetry (tick ms, entity counts, AI state transitions, friction signals) into engine-telemetry-bus frames and exact statistics. |
| `run_branch` | To run several ops in order as one all-or-nothing change (later steps see earlier pending files). |

### studio_build op `create_rig`

**When:** Start a new rig from a template (biped, quadruped, hull) or explicit parametric parts.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `template` | `humanoid` \| `biped` \| `quadruped` \| `hull` \| `dragon` |  |  |  |
| `archetype` | `dragon` \| `biped` \| `quadruped` \| `hull` |  |  |  |
| `scale_blocks` | number |  | 1.0 | >= 0.5, <= 48.0 |
| `params` | object |  |  | Template parameters; unknown keys refused |
| `parts` | array[object] (1..64) |  |  |  |
| `overwrite` | boolean |  | false |  |
| `from_keypoints` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | name of an extract_keypoints result; drives the biped proportions |
| `from_concept` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | name of an analyze_concept result; builds the humanoid template from the concept breakdown (explicit params win) |

At least one of: `template`, `archetype`, `parts`, `from_keypoints`, `from_concept`.

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `file` | string | yes |
| `parts` | integer | yes |
| `bounds` | array[any] (0..*) | yes |
| `contact_ok` | boolean | yes |
| `floating` | array[string] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Part ids unique, parents valid, no cycles, at least one part.
- Raw `cubes` keys are refused.
- Writes src/rigs/<name>.rig.json only.

**Failure traps**

- Neither template nor parts.
- Existing rig without overwrite=true.
- Template params outside their bounds.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "create_rig",
    "spec": {
      "name": "bob",
      "template": "humanoid"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `rig_from_reference`

**When:** A reference image exists and the biped proportions should follow it (head, torso, leg, arm scales).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `template` | `biped` |  | "biped" |  |
| `views` | map<string, string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$`> |  |  | {front: project png} |
| `keypoints` | map<string, map<string, vec3 `[x, y, z]`>> |  |  | {view: {joint: [x, y, visibility]}} views front\|side\|top |
| `height_px` | number |  | 32 | >= 4, <= 128 |
| `context` | string |  | "" | len <= 300 |
| `overwrite` | boolean |  | false |  |

At least one of: `views`, `keypoints`.

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `file` | string | yes |
| `parts` | integer |  |
| `params` | object | yes |
| `source` | `supplied` \| `vision` | yes |
| `contact_ok` | boolean |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Needs head_top, chin, shoulder, hip, wrist, foot seen (v=2) in the front view, in anatomical order.
- Vision readings are cross-checked against the image silhouette; mismatches are refused.
- Scales clamp to 0.4..2.5.

**Failure traps**

- Occluded or missing joint.
- Hallucinated keypoints that disagree with the silhouette.
- Vision worker unavailable (fails closed).

**VRAM budget:** 3800 MiB peak (gemma)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "rig_from_reference",
    "spec": {
      "name": "scout",
      "keypoints": {
        "front": {
          "head_top": [
            0.5,
            0.05,
            2
          ],
          "chin": [
            0.5,
            0.2,
            2
          ],
          "shoulder": [
            0.5,
            0.25,
            2
          ],
          "hip": [
            0.5,
            0.55,
            2
          ],
          "wrist": [
            0.4,
            0.55,
            2
          ],
          "foot": [
            0.5,
            0.95,
            2
          ]
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `place_motion_points`

**When:** After the rig exists and before animating: add joints/anchors bound to bones.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `points` | array[object] (0..64) |  |  |  |
| `auto` | boolean |  | true |  |
| `refine_radius` | number |  | 2 | >= 0, <= 64 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `points` | integer | yes |
| `processed` | integer |  |
| `refined` | integer |  |
| `clamped` | integer |  |
| `revision` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Every point is refined onto its bone box and clamped inside the rig bounds.
- Bumps the rig revision.

**Failure traps**

- Unknown rig or bone.
- Duplicate point names.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "place_motion_points",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `patch_rig`

**When:** To change an existing rig atomically (JSON patch or translate/mirror/update/add/remove/rename part).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `ops` | array[object] (1..64) | yes |  |  |
| `expected_revision` | integer |  |  | >= 0 |
| `tolerance` | number |  | 1e-06 | >= 0, <= 1 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `revision` | integer | yes |
| `touched` | array[string] (0..*) | yes |
| `residual` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- All-or-nothing: any failing op writes nothing.
- Residual invariance: nothing outside the edited parts changes.
- expected_revision rejects stale edits.

**Failure traps**

- Stale revision.
- remove_part with children and no cascade.
- rename to an existing id.
- add_part with raw cubes.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "patch_rig",
    "spec": {
      "rig": "bob",
      "ops": [
        {
          "op": "update_part",
          "id": "head",
          "set": {
            "inflate": 0.25
          }
        }
      ]
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `inspect_rig`

**When:** To read a compact outline of a rig before editing it (read-only).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `revision` | integer | yes |
| `mesh_mode` | string | yes |
| `bounds` | array[any] (0..*) | yes |
| `parts` | array[object] (0..*) | yes |
| `motion_points` | array[object] (0..*) | yes |
| `animations` | array[object] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Never writes.

**Failure traps**

- Unknown rig.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "inspect_rig",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `build_organic_mesh`

**When:** For smooth organic shapes (creatures, rocks): a watertight surface-net mesh and merged cubes.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `cell` | number |  | 0 | >= 0, <= 16 |
| `sigma` | number |  | 0 | >= 0, <= 16 |
| `level` | number |  | 0.5 | >= 0.05, <= 0.95 |
| `detail_level` | integer |  | 1 | >= 0, <= 3 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `mesh` | string | yes |
| `stats` | object | yes |
| `params` | object | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- The mesh must be watertight (Euler checked) with positive volume.
- Sets mesh_mode=organic.

**Failure traps**

- Non-watertight field.
- detail_level outside 0..3.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`, `src/rigs/<name>.mesh.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "build_organic_mesh",
    "spec": {
      "rig": "scout",
      "detail_level": 0
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `triangulate_rig`

**When:** To turn multi-view 2D keypoints into 3D positions (optionally stored as motion points).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `keypoints` | map<string, map<string, vec3 `[x, y, z]`>> | yes |  | {name: {front\|right\|top: [u, v, visibility]}} |
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `bounds` | array[vec3 `[x, y, z]`] (2..2) |  |  |  |
| `priors` | map<string, vec3 `[x, y, z]`> |  |  |  |
| `apply` | boolean |  | false |  |
| `bones` | map<string, string `^[a-z][a-z0-9_]{0,31}$`> |  |  |  |
| `kinds` | map<string, `joint` \| `anchor` \| `seat` \| `grip` \| `attack`> |  |  |  |
| `refine_radius` | number |  | 2 | >= 0, <= 64 |

**Returns**

| key | type | always present |
|---|---|---|
| `positions` | object | yes |
| `unresolved` | array[string] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Visibility-weighted; unobserved axes use priors, otherwise the point is unresolved (never guessed).

**Failure traps**

- Neither bounds nor rig.
- apply=true without rig.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "triangulate_rig",
    "spec": {
      "rig": "bob",
      "keypoints": {
        "tip": {
          "front": [
            0.5,
            0.5,
            2
          ],
          "right": [
            0.5,
            0.5,
            2
          ]
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `relax_and_snap_rig`

**When:** When parts interpenetrate, leave small gaps or float above y=0.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `method` | `mtv` \| `xpbd` |  | "mtv" |  |
| `clip_tol` | number |  | 0.05 | >= 0, <= 8 |
| `gap_tol` | number |  | 0.5 | >= 0, <= 8 |
| `ground_max` | number |  | 1 | >= 0, <= 64 |
| `iterations` | integer |  | 20 | >= 1, <= 200 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `revision` | integer | yes |
| `converged` | boolean | yes |
| `overlaps_before` | integer |  |
| `overlaps_after` | integer |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Bounded iterations (<=200).
- Parent-child nesting is not treated as interpenetration.

**Failure traps**

- Does not converge: reported, not hidden.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "relax_and_snap_rig",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `audit_spatial`

**When:** Before compiling or after a patch: contact graph, kinematic limits and an optional residual check (read-only).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `gap_threshold` | number |  | 0.01 | >= 0, <= 8 |
| `overlap_tolerance` | number |  | 0.01 | >= 0, <= 8 |
| `allow_overlap` | array[string] (0..32) |  |  |  |
| `roots` | array[string `^[a-z][a-z0-9_]{0,31}$`] (0..16) |  |  |  |
| `kinematic` | boolean |  | true |  |
| `poses` | map<string, vec3 `[x, y, z]`> |  |  | {bone: [rx, ry, rz] degrees} |
| `limits` | object |  |  |  |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |
| `baseline` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `modified` | array[string] (0..64) |  |  |  |
| `tolerance` | number |  | 1e-06 | >= 0, <= 1 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `contact` | object | yes |
| `ok` | boolean | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Never writes.
- ok is the AND of contact, kinematic and residual checks.

**Failure traps**

- Floating parts.
- Penetration between unrelated parts.
- Baseline drift outside `modified`.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "audit_spatial",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `slice_audit`

**When:** Before build_kit: layer continuity and clearance envelopes of a deployable kit (read-only).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `modules` | array[object] (1..64) |  |  |  |
| `blocks` | array[array[integer \| string] (4..4)] (0..256) |  |  |  |
| `clearances` | array[object] (0..64) |  |  |  |
| `world_cells` | array[int3] (0..4096) |  |  |  |
| `rows` | array[array[any] (4..5)] (1..4096) |  |  |  |
| `required_prefixes` | array[string] (0..8) |  |  |  |
| `auto` | boolean |  | true |  |
| `warn_split` | boolean |  | true |  |
| `render_axis` | `x` \| `y` \| `z` |  |  |  |
| `layer` | integer |  | 0 | >= -512, <= 512 |

At least one of: `modules`, `rows`.

**Returns**

| key | type | always present |
|---|---|---|
| `ok` | boolean | yes |
| `continuity` | object | yes |
| `clearances` | array[object] (0..*) | yes |
| `cells` | integer |  |
| `owners` | integer |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Never writes.
- Required-prefix modules (engine_core, deck) must have contiguous layers on every axis.

**Failure traps**

- Duplicate module ids.
- A cell overwritten by a later module.
- World-refused cells.
- Blocked headroom / propeller envelope.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "slice_audit",
    "spec": {
      "modules": [
        {
          "id": "engine_core",
          "rel": [
            0,
            0,
            0
          ],
          "size": [
            2,
            2,
            2
          ]
        },
        {
          "id": "deck",
          "rel": [
            2,
            0,
            0
          ],
          "size": [
            2,
            2,
            2
          ]
        }
      ]
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `build_kit`

**When:** To turn an audited module layout into a rig (flush modules, contact graph, residual-checked).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `modules` | array[object] (1..64) | yes |  |  |
| `blocks` | array[array[integer \| string] (4..4)] (0..256) |  |  |  |
| `clearances` | array[object] (0..64) |  |  |  |
| `allow_overlap` | array[string] (0..32) |  |  |  |
| `baseline` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `modified` | array[string `^[a-z][a-z0-9_]{0,31}$`] (0..64) |  |  |  |
| `required_prefixes` | array[string] (0..8) |  |  |  |
| `scale` | number |  | 16 | >= 0.1, <= 64 |
| `world_cells` | array[int3] (0..4096) |  |  |  |
| `overwrite` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `file` | string | yes |
| `modules` | integer | yes |
| `cells` | integer |  |
| `clearances` | integer |  |
| `warnings` | array[string] (0..*) |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Fails closed unless the slice audit passes, modules are flush (0 px gap), none overlap and all connect to the engine core/helm.
- With a baseline, nothing outside `modified` changes.

**Failure traps**

- Gap or overlap between modules.
- Disconnected module.
- Existing rig without overwrite or baseline.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "build_kit",
    "spec": {
      "name": "ship",
      "modules": [
        {
          "id": "engine_core",
          "rel": [
            0,
            0,
            0
          ],
          "size": [
            2,
            2,
            2
          ]
        },
        {
          "id": "deck",
          "rel": [
            2,
            0,
            0
          ],
          "size": [
            2,
            2,
            2
          ]
        }
      ]
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_animation`

**When:** After place_motion_points: default walk/idle (or swing) or explicit keyframes into a Bedrock .animation.json.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `animations` | array[object] (1..16) |  |  |  |
| `identifier` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `only` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `eased` | boolean |  | false |  |
| `personality` | `apex_predator` \| `blind_hunter` \| `sentinel` \| `neutral` |  | "neutral" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `file` | string | yes |
| `animations` | array[string] (0..*) | yes |
| `warnings` | array[string] (0..*) |  |
| `revision` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Keys are clamped to each motion point's min/max degrees.
- No motion points: refused.
- Keys cannot exceed the animation length.

**Failure traps**

- Rig without motion points.
- `only` naming a missing animation.
- Tilted axes produce warnings.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`, `RP/animations/<name>.animation.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_animation",
    "spec": {
      "rig": "bob"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_geo`

**When:** When the rig is final: deterministic .geo.json with packed box-UVs; refuses invalid geometry.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `out` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `kind` | `entity` \| `block` |  | "entity" |  |
| `identifier` | string `^geometry[.][a-z0-9_.]{1,64}$` |  |  |  |
| `max_cubes` | integer |  | 400 | >= 1, <= 2000 |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `file` | string | yes |
| `cubes` | integer | yes |
| `bounds` | object |  |
| `warnings` | array[string] (0..*) |  |
| `texture` | array[integer] (2..2) |  |
| `fingerprint` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Fails if geometry.validate or the kinematic audit fails.
- UVs never overlap; texture is a power of two <= 512.

**Failure traps**

- Block kind over 30 px.
- UV boxes that do not fit 512x512.
- Bad identifier.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<name>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_geo",
    "spec": {
      "rig": "bob",
      "kind": "entity"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `anim_keyframe_track`

**When:** Compile explicit bone keyframe tracks (rotation, position, scale) into 1.10.0 .animation.json after validating bones against .geo.json.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `entity` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `animation` | string | yes |  | len <= 128, len >= 1 |
| `tracks` | ['object', 'array'] | yes |  |  |
| `geo_path` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |
| `loop` | boolean |  | true |  |
| `duration` | number |  | 1.0 | >= 0.01, <= 10000 |
| `animation_length` | number |  | 1.0 | >= 0.01, <= 10000 |
| `interpolation` | `linear` \| `catmullrom` |  | "linear" |  |
| `override_previous_animation` | boolean |  | true |  |

**Returns**

| key | type | always present |
|---|---|---|
| `entity` | string | yes |
| `animation` | string | yes |
| `format_version` | string | yes |
| `file` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Validates all bone names against the target .geo.json skeleton.
- Clamps durations to [0.05, 60.0].

**Failure traps**

- Unknown bone name in tracks.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/animations/<entity>.animation.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "anim_keyframe_track",
    "spec": {
      "entity": "bob",
      "animation": "turn",
      "tracks": {
        "pelvis": {
          "rotation": {
            "0.0": [
              0,
              0,
              0
            ]
          }
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `anim_procedural_cycle`

**When:** Deterministically generate cyclical keyframe math (continuous_spin, hover_bob, oscillate, drag_lag, overshoot_envelope) into 1.10.0 .animation.json.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `entity` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `intent` | `continuous_spin` \| `hover_bob` \| `oscillate` \| `drag_lag` \| `overshoot_envelope` | yes |  |  |
| `animation` | string |  |  | len <= 128, len >= 1 |
| `bone` | string |  |  | len <= 64, len >= 1 |
| `bones` | array[string] (1..64) |  |  |  |
| `geo_path` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |
| `axis` | `x` \| `y` \| `z` |  | "y" |  |
| `direction` | number |  | 1.0 | >= -10, <= 10 |
| `duration` | number |  | 1.0 | >= 0.01, <= 10000 |
| `animation_length` | number |  | 1.0 | >= 0.01, <= 10000 |
| `rotations` | number |  | 1.0 | >= -100, <= 100 |
| `amplitude` | number |  | 1.5 | >= -100, <= 100 |
| `amplitude_deg` | number |  | 15.0 | >= -360, <= 360 |
| `sway_deg` | number |  | 0.0 | >= -90, <= 90 |
| `ground_safe` | boolean |  | true |  |
| `phase_offset` | number |  | 0.0 | >= -1, <= 1 |
| `phase_lag` | number |  | 0.15 | >= -1, <= 1 |
| `lag_sec` | number |  | 0.1 | >= 0.01, <= 2.0 |
| `anticipation_ratio` | number |  | 0.15 | >= 0.0, <= 0.5 |
| `overshoot_ratio` | number |  | 1.15 | >= 1.0, <= 1.5 |
| `return_to_rest` | boolean |  | true |  |
| `channel` | `rotation` \| `position` \| `scale` |  | "rotation" |  |
| `loop` | boolean |  | true |  |
| `override_previous_animation` | boolean |  | true |  |

**Returns**

| key | type | always present |
|---|---|---|
| `entity` | string | yes |
| `animation` | string | yes |
| `intent` | string | yes |
| `format_version` | string | yes |
| `file` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Validates all bone names against the target .geo.json skeleton.
- Emits format_version 1.10.0.

**Failure traps**

- Unknown bone name.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/animations/<entity>.animation.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "anim_procedural_cycle",
    "spec": {
      "entity": "bob",
      "intent": "continuous_spin",
      "bone": "pelvis"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `anim_controller_graph`

**When:** Compile 1.10.0 animation controller state machine and wire animations + scripts.animate into client entity JSON.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `entity` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `states` | object | yes |  |  |
| `initial_state` | string |  | "idle" | len <= 64 |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |
| `controller_name` | string |  |  | len <= 128, len >= 1 |
| `controller_short` | string |  | "main" | len <= 64 |
| `entity_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `animation_file` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `animations_map` | object |  |  |  |
| `wire_entity` | boolean |  | true |  |
| `pre_animation_smooth` | array[object] (0..16) |  |  |  |

**Returns**

| key | type | always present |
|---|---|---|
| `entity` | string | yes |
| `controller_id` | string | yes |
| `format_version` | string | yes |
| `file` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Enforces blend_via_shortest_path: true on transitions with rotation delta > 90 deg.
- Validates Molang syntax.

**Failure traps**

- Invalid Molang expression or missing transition target state.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/animation_controllers/<entity>.animation_controllers.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "anim_controller_graph",
    "spec": {
      "entity": "bob",
      "wire_entity": false,
      "states": {
        "idle": {
          "animations": [
            "idle"
          ],
          "transitions": []
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `mesh_bevel_chamfer`

**When:** Generate a stepped / chamfered hull or armour plate from width, height, depth and chamfer_size (no hand-computed cube offsets).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `model` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `bone` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `width` | number | yes |  | >= 0.01, <= 512 |
| `height` | number | yes |  | >= 0.01, <= 512 |
| `depth` | number | yes |  | >= 0.01, <= 512 |
| `parent` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `origin` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `chamfer_size` | number |  | 0.0 | >= 0, <= 256 |
| `chamfer_steps` | integer |  | 1 | >= 1, <= 4 |
| `edges` | `vertical` \| `all` |  | "vertical" |  |
| `pivot` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `rotation` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `joint_limits` | object |  |  | explicit rotation envelope in degrees; pose fuzzing sweeps the joint only inside it |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |

**Returns**

| key | type | always present |
|---|---|---|
| `model` | string | yes |
| `bones_added` | array[string] (1..1) | yes |
| `cubes_added` | integer | yes |
| `cubes` | integer | yes |
| `chamfer_size` | number |  |
| `chamfer_steps` | integer |  |
| `edges` | string |  |
| `texture` | array[integer] (2..2) | yes |
| `file` | string | yes |
| `fingerprint` | string |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Cubes of one bone never overlap (staircase strips, and stepped caps for edges='all').
- chamfer_size < half of width/depth (and of height for 'all'); each step >= 0.25 px.
- origin defaults to a footprint centred on x/z with the base on y = 0; pivot defaults to the bounds centre.

**Failure traps**

- chamfer_size too large.
- Missing parent in a non-empty model.
- New plate floating free of the body (model_validate floating parts).

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<model>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "mesh_bevel_chamfer",
    "spec": {
      "model": "wyvern",
      "bone": "body",
      "width": 12,
      "height": 8,
      "depth": 20,
      "chamfer_size": 2,
      "chamfer_steps": 2
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `mesh_extrude_taper`

**When:** Generate a multi-segment tapered / bent bone chain (tail, horn, limb, wing finger) along one axis; every segment overlaps its parent.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `model` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `bone` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `length` | number | yes |  | >= 0.01, <= 512 |
| `start_size` | number \| array[number] (2..2) | yes |  | cross-section size, or [a, b] for the two axes perpendicular to the chain |
| `parent` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `start` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `axis` | `+x` \| `-x` \| `+y` \| `-y` \| `+z` \| `-z` |  | "+y" |  |
| `segments` | integer |  | 4 | >= 1, <= 16 |
| `end_size` | number \| array[number] (2..2) |  |  | cross-section size, or [a, b] for the two axes perpendicular to the chain |
| `taper_curve` | `linear` \| `ease_in` \| `ease_out` \| `smooth` \| number |  |  |  |
| `bend_deg` | number |  | 0.0 | >= -720, <= 720 |
| `bend_axis` | `x` \| `y` \| `z` |  |  |  |
| `overlap` | number |  | 0.5 | >= 0, <= 64 |
| `joint_limits` | object |  |  | explicit rotation envelope in degrees; pose fuzzing sweeps the joint only inside it |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |

**Returns**

| key | type | always present |
|---|---|---|
| `model` | string | yes |
| `bones_added` | array[string] (1..16) | yes |
| `cubes_added` | integer | yes |
| `cubes` | integer | yes |
| `axis` | string | yes |
| `texture` | array[integer] (2..2) | yes |
| `file` | string | yes |
| `fingerprint` | string |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Bones are <bone>_1..<bone>_n, each parented to the previous; the first to spec.parent.
- Child pivot sits inside the parent cube (kinematic audit, 0.5 px).
- Consecutive cross-sections differ by >= 0.004 px so side planes never coincide.
- Segments default to joint_limits role 'limb' (see joint_limits.py).

**Failure traps**

- Chain axis equal to bend_axis.
- Missing parent in a non-empty model (DETACHED_HIERARCHY).
- Bounds beyond 768 px.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<model>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "mesh_extrude_taper",
    "spec": {
      "model": "wyvern",
      "bone": "wing_left",
      "parent": "body",
      "start": [
        6,
        4,
        0
      ],
      "axis": "+x",
      "length": 12,
      "segments": 4,
      "start_size": 3,
      "end_size": 1,
      "bend_deg": 30
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `spawn_rules`

**When:** Emit BP/spawn_rules/<name>.json (1.8.0 or 1.17.0) with population_control, brightness/difficulty filters, weight, and optional underground flag.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `entity` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `name` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `namespace` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `identifier` | string `^[a-z][a-z0-9_]{0,31}:[a-z][a-z0-9_]{0,31}$` |  |  |  |
| `format_version` | `1.8.0` \| `1.17.0` |  | "1.8.0" |  |
| `population_control` | `animal` \| `monster` \| `water_animal` \| `ambient` \| `pillager` \| `cat` |  | "monster" |  |
| `min_brightness` | integer |  | 0 | >= 0, <= 15 |
| `max_brightness` | integer |  | 7 | >= 0, <= 15 |
| `min_difficulty` | `peaceful` \| `easy` \| `normal` \| `hard` |  | "easy" |  |
| `max_difficulty` | `peaceful` \| `easy` \| `normal` \| `hard` |  | "hard" |  |
| `weight` | integer |  | 40 | >= 1, <= 1000 |
| `spawns_underground` | boolean |  | false |  |
| `bp_dir` | `BP` \| `pack_BP` |  | "BP" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `file` | string | yes |
| `identifier` | string | yes |
| `format_version` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Opt-in deterministic spawn rules generator using verified Bedrock 1.8.0/1.17.0 schema.

**Failure traps**

- min_brightness > max_brightness.
- Missing entity/name/identifier.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `BP/spawn_rules/<name>.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "spawn_rules",
    "spec": {
      "entity": "scout",
      "population_control": "monster",
      "weight": 40
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `loot_table`

**When:** Emit BP/loot_tables/<path>.json with pools, rolls, weighted entries, and optional random_chance_with_looting.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `path` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` | yes |  | ASCII project-relative path; no drive letters, no '..' |
| `entries` | array[object] (1..32) | yes |  |  |
| `rolls` | integer \| object |  |  |  |
| `random_chance_with_looting` | object |  |  |  |
| `bp_dir` | `BP` \| `pack_BP` |  | "BP" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `file` | string | yes |
| `pools` | integer | yes |
| `entries` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Deterministic loot table generator with weighted entries and optional looting condition.

**Failure traps**

- Empty entries list.
- Path traversal outside BP/loot_tables/.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `BP/loot_tables/<path>.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "loot_table",
    "spec": {
      "path": "entities/scout.json",
      "entries": [
        {
          "name": "minecraft:iron_ingot",
          "weight": 10
        }
      ],
      "rolls": 1
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `local_lighting`

**When:** Emit RP/local_lighting/local_lighting.json (1.21.120) with point_light/static_light entries; rejects legacy point_lights/global.json.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `lights` | map<string, object> | yes |  |  |
| `format_version` | `1.21.120` |  | "1.21.120" |  |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `file` | string | yes |
| `format_version` | string | yes |
| `lights` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Enforces opt-in min_engine_version >= [1, 21, 120] on RP/manifest.json and 32-entry point_light budget.

**Failure traps**

- Legacy RP/point_lights/global.json present.
- RP/manifest.json min_engine_version < [1, 21, 120].

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/local_lighting/local_lighting.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "local_lighting",
    "spec": {
      "lights": {
        "forge:brazier": {
          "light_color": "#ff9e44",
          "light_type": "point_light"
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `particle_vfx`

**When:** Emit RP/particles/<name>.json (1.10.0) + emissive *_mers particle texture_set.json (1.21.30); optional RP/pbr/global.json (1.21.40).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `identifier` | string `^[a-z][a-z0-9_]{0,31}:[a-z][a-z0-9_]{0,31}$` |  |  |  |
| `color` | int3 |  |  |  |
| `emissive` | number |  | 0.9 | >= 0.0, <= 1.0 |
| `max_particles` | integer |  | 40 | >= 1, <= 500 |
| `lifetime` | number |  | 0.6 | >= 0.05, <= 10.0 |
| `pbr_global` | boolean |  | false |  |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `file` | string | yes |
| `texture_set` | string | yes |
| `identifier` | string | yes |
| `pbr_ready` | boolean | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Initializes custom v.* Molang vars with ?? 0.0 and emits image-based *_mers particle texture sets.

**Failure traps**

- Uniform MERS array.
- Combining metalness_emissive_roughness_subsurface with metalness_emissive_roughness.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/particles/<name>.json`, `RP/textures/particle/<name>.texture_set.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "particle_vfx",
    "spec": {
      "name": "ember_spark",
      "emissive": 0.9,
      "max_particles": 32
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `sound_definitions`

**When:** Emit/merge RP/sounds/sound_definitions.json (1.20.20) with string __use_legacy_max_distance='true'; never emits BP server_sound_definitions.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `sounds` | map<string, object> | yes |  |  |
| `rp_dir` | `RP` \| `pack_RP` |  | "RP" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `file` | string | yes |
| `format_version` | string | yes |
| `sounds` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Stable RP-only audio definitions (format_version 1.20.20, string __use_legacy_max_distance).

**Failure traps**

- Empty files list.
- min_distance > max_distance.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/sounds/sound_definitions.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "sound_definitions",
    "spec": {
      "sounds": {
        "forge.sentinel.cleave": {
          "files": [
            "sounds/mob/sentinel_cleave"
          ],
          "category": "hostile"
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `donor_parity`

**When:** Before packaging a port from a working donor project: audit <project>/parity.json so no donor feature is silently dropped or left as stub geometry (read-only).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `mode` | `status` \| `audit` |  | "status" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `ok` | boolean | yes |
| `problems` | array[string] (0..*) | yes |
| `counts` | map<string, integer> | yes |
| `features` | array[object] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Every ledger feature is PORTED (target file + symbol exist and a proof is named), OMITTED_WITH_REASON or DEFERRED (reason required).
- shapes: a geometry file must hold at least the donor's geometry and cube counts; <= 6 cubes per geometry where more shapes are expected is a stub.
- kits: a kit plan must place at least the donor's block count.
- rig_entities: no template movement / navigation.walk / can_climb / jump.static, not pushable, no has_collision, a damage_sensor present.
- package_pack runs the same audit inside preflight and refuses on any problem.

**Failure traps**

- No parity.json in the project.
- A PORTED feature whose target symbol is gone.
- Placeholder box geometry standing in for the donor's shapes.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "donor_parity",
    "spec": {
      "mode": "status"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `mesh_mirror`

**When:** Mirror *_left <-> *_right bones across the X axis (origins, pivots, rotations, joint_limits, fresh box UV) with plane separation kept.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `model` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `bones` | array[string `^[a-z][a-z0-9_]{0,31}$`] (1..64) |  |  | List of *_left or *_right bone names to mirror (mutually exclusive with spec.side). |
| `side` | `left` \| `right` |  |  | Which side to mirror across X=about ('left' mirrors *_left -> *_right; 'right' mirrors *_right -> *_left; mutually exclusive with spec.bones). |
| `about` | number |  | 0.0 | >= -512, <= 512 X-axis mirror plane coordinate (default 0.0; mirrors across X only). |
| `overwrite` | boolean |  | false |  |
| `uv_flip` | boolean |  | false |  |

Exactly one of: `bones`, `side`.

**Returns**

| key | type | always present |
|---|---|---|
| `model` | string | yes |
| `bones_added` | array[string] (1..64) | yes |
| `cubes_added` | integer | yes |
| `cubes` | integer | yes |
| `texture` | array[integer] (2..2) | yes |
| `file` | string | yes |
| `fingerprint` | string |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Negates X origin / pivot (about spec.about), flips rotation y and z, allocates a fresh non-overlapping box UV per mirrored cube.
- Pass side='left' (or 'right') or bones=['..._left']; there are no axis/source_bone/target_bone keys (mirrors across X only).
- uv_flip=true also sets cube mirror=true (texture-shared mirror); Battery D flags that on left/right bones (MIRROR_INFLATE_TRAP), so it is off by default.
- New cubes end >= 0.005 px from every other cube's face planes (COPLANAR_Z_FIGHT).
- Mirrored parent is re-pointed; a missing counterpart is a DETACHED_HIERARCHY refusal.

**Failure traps**

- Bone without a _left / _right token.
- Target bone already exists (MIRROR_TARGET_EXISTS) unless overwrite=true.
- Parent has no mirrored counterpart.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<model>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "mesh_mirror",
    "spec": {
      "model": "wyvern",
      "side": "left"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `mesh_auto_uv`

**When:** Deterministic shelf-packed box-UV atlas for every cube of a .geo.json: zero UV_OUT_OF_BOUNDS and zero UV_OVERLAP.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `model` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `texture_width` | integer |  |  | >= 16, <= 2048 |
| `texture_height` | integer |  |  | >= 16, <= 2048 |
| `mode` | `repack` \| `fill` |  | "repack" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `model` | string | yes |
| `mode` | string | yes |
| `cubes_placed` | integer | yes |
| `cubes` | integer |  |
| `texture` | array[integer] (2..2) | yes |
| `uv_out_of_bounds` | integer | yes |
| `uv_overlap` | integer | yes |
| `file` | string | yes |
| `fingerprint` | string |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Both texture_width and texture_height = fixed atlas (UV_OUT_OF_BOUNDS refusal when it cannot hold the cubes); none = smallest power of two <= 2048.
- 'repack' re-allocates every cube (repaint afterwards); 'fill' only places cubes without a UV and keeps painted ones.
- Output is audited with the same rectangles geometry.validate uses.

**Failure traps**

- Fixed atlas too small.
- Cube with per-face UV (only box UV is managed).
- Model not found.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<model>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "mesh_auto_uv",
    "spec": {
      "model": "wyvern",
      "texture_width": 128,
      "texture_height": 128
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_geo_archetype`

**When:** Assemble a verified parametric rig and compiled .geo.json from a template archetype (biped, quadruped, hull).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | Required snake_case rig and model name (writes src/rigs/<name>.rig.json and src/models/<name>.geo.json). |
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | Optional alias for name. |
| `archetype` | `biped` \| `quadruped` \| `hull` |  | "biped" | Parametric skeleton archetype template. |
| `template` | `biped` \| `quadruped` \| `hull` |  | "biped" | Optional alias for archetype. |
| `scale` | number |  | 1.0 | >= 0.25, <= 4.0 Uniform rig scale multiplier (0.25..4.0). |
| `kind` | `block` \| `entity` |  | "entity" | Target validation kind: 'entity' (512 px) or 'block' (30 px). |
| `identifier` | string `^geometry\.[a-z0-9_.]{1,64}$` |  |  |  |
| `overwrite` | boolean |  | true |  |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `archetype` | string | yes |
| `file` | string | yes |
| `rig_file` | string | yes |
| `cubes` | integer | yes |
| `fingerprint` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Deterministic single-step archetype rig + .geo.json compilation with skeleton normalization, COPLANAR_EPSILON settle, and render-box clamp.

**Failure traps**

- Unknown archetype template.
- Block bounds > 30 px when kind=block.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/rigs/<name>.rig.json`, `src/models/<name>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_geo_archetype",
    "spec": {
      "name": "scout",
      "archetype": "biped",
      "kind": "entity"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_geo_part`

**When:** Add or update a structured parametric bone/part in src/models/<model>.geo.json with parent-pivot and joint_limits normalization.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `bone` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `model` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `parent` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII bone name, 1-32 chars (generated chain bones add _<n>) |
| `origin` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `size` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `pivot` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `rotation` | vec3 `[x, y, z]` |  |  | [x, y, z] in Bedrock model px; +X east, +Y up, +Z south |
| `inflate` | number |  | 0.0 | >= -8, <= 8 |
| `joint_limits` | object |  |  | explicit rotation envelope in degrees; pose fuzzing sweeps the joint only inside it |
| `kind` | `block` \| `entity` |  | "entity" |  |
| `joint_tolerance` | number |  | 0.5 | >= 0, <= 8 |

**Returns**

| key | type | always present |
|---|---|---|
| `model` | string | yes |
| `file` | string | yes |
| `bone` | string | yes |
| `cubes` | integer | yes |
| `fingerprint` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Normalizes pivot, enforces non-zero cube size (>= 0.005), allocates UV with 1 px margin, and audits hierarchy.

**Failure traps**

- Missing parent bone (DETACHED_HIERARCHY).

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<model>.geo.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_geo_part",
    "spec": {
      "bone": "crest",
      "model": "bob",
      "origin": [
        -1.0,
        16.0,
        -2.0
      ],
      "size": [
        2.0,
        2.0,
        4.0
      ]
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `paint_pbr`

**When:** After compile_geo and BEFORE render_rig_views: shaded albedo, *_mers.png and texture_set per cube face.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `model` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `name` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `seed` | integer |  | 1 | >= 0, <= 2147483647 |
| `materials` | map<string, `iron` \| `brass` \| `copper` \| `wood` \| `stone` \| `cloth` \| `skin` \| `rope` \| `glow`> |  |  |  |
| `colors` | map<string, int3> |  |  |  |
| `details` | boolean |  | true |  |
| `backend` | `procedural` \| `hf_image` \| `pbr_compiler` |  | "procedural" |  |
| `prompt` | string |  | "" | len <= 300 |
| `image_backend` | `sdxl` \| `sd15` \| `flux` |  | "sdxl" |  |
| `detail_weight` | number |  | 0.5 | >= 0, <= 1 |
| `from_concept` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | name of an analyze_concept result: its material zones and palette paint the bones (explicit materials/colors win) |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `model` | string | yes |
| `textures` | array[string] (3..3) | yes |
| `distinct_colors` | integer | yes |
| `materials` | object |  |
| `faces` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Binary alpha; transparent pixels carry zero RGB and zero MERS.
- Deterministic for a given seed.
- Flat solid fills fail closed.
- backend=hf_image blends a diffusers image (HFImageEngine, serialised, opt-in) into the albedo only where opaque; it needs a prompt, never falls back silently.

**Failure traps**

- Model not compiled yet.
- Unknown material.
- Face rect outside the texture.
- hf_image without the diffusers package or models folder: EngineError, nothing written.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `RP/textures/entity/<name>.png`, `RP/textures/entity/<name>_mers.png`, `RP/textures/entity/<name>.texture_set.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "paint_pbr",
    "spec": {
      "rig": "bob",
      "seed": 7,
      "materials": {
        "arm_*": "skin"
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_entity`

**When:** After compile_geo and paint_pbr: generate the BP entity, RP client entity and en_US.lang entries deterministically (never hand-write entity JSON).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `name` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `model` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `identifier` | string `^[a-z][a-z0-9_]{0,15}:[a-z][a-z0-9_]{0,31}$` |  |  |  |
| `display_name` | string |  |  | len <= 64 |
| `health` | integer |  | 20 | >= 1, <= 10000 |
| `movement` | number |  | 0.2 | >= 0.01, <= 2 |
| `material` | `entity` \| `entity_alphablend` \| `entity_alphatest` \| `entity_alphatest_change_color` \| `entity_alphatest_change_color_one_sided` \| `entity_alphatest_one_sided` \| `entity_beam` \| `entity_change_color` \| `entity_custom` \| `entity_emissive` \| `entity_emissive_alpha` \| `entity_emissive_alpha_one_sided` \| `entity_flat_color_line` \| `entity_lead_base` \| `entity_multitexture` \| `entity_multitexture_alpha_test` \| `entity_multitexture_color` \| `entity_nocull` \| `entity_static` |  | "entity_alphatest" |  |
| `egg_base` | string `^#[0-9a-fA-F]{6}$` |  |  |  |
| `egg_overlay` | string `^#[0-9a-fA-F]{6}$` |  |  |  |
| `manual` | boolean |  | true | also generate/refresh the Forge Test Manual item, forge_manual.js and test_manifest.js |
| `test_summary` | string |  |  | len <= 300 |
| `test_checklist` | array[string] (1..8) |  |  |  |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `identifier` | string | yes |
| `geometry` | string | yes |
| `material` | string | yes |
| `animations` | array[string] (0..*) |  |
| `collision_box` | object |  |
| `spawn_egg` | object | yes |
| `test_manual` | string |  |
| `controller` | ['string', 'null'] |  |
| `state_property` | ['string', 'null'] |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Client entity always has materials.default (default entity_alphatest), geometry.default from the compiled model, textures.default from paint_pbr and render_controllers [controller.render.default].
- Animations are read from RP/animations/<rig>.animation.json; idle and walk are wired into scripts.animate.
- When idle plus any of alert / attack / hurt exist, an animation controller is generated at RP/animation_controllers/<name>.animation_controllers.json (idle, walk, alert, attack, hurt states; transitions on q.modified_move_speed and q.property('<ns>:state')), wired as animations.main + scripts.animate ["main"], and the BP entity declares the client-synced enum property <ns>:state (patrol, alert, attack, damaged).
- Lang entries entity.<id>.name and item.spawn_egg.entity.<id>.name are merged into RP/texts/en_US.lang; other lines are kept.
- Every entity is is_spawnable true with visible spawn_egg colors and item.spawn_egg.entity.<id>.name in en_US.lang (there is no opt-out).
- manual=true (default) also writes the Forge Test Manual: BP/items/forge_test_manual.json, its icon and lang, BP/scripts/forge_manual.js, a regenerated BP/scripts/test_manifest.js (every entity/item/block with its checklist, kept in src/test_plan.json) and the script module + server-ui dependency in BP/manifest.json.
- Deterministic; the minecraft: namespace is refused.

**Failure traps**

- compile_geo not run (model missing).
- paint_pbr not run (texture missing).
- Identifier without a namespace or in the minecraft: namespace.
- Unknown material name.
- Spawn egg colors not #rrggbb.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `BP/entities/<name>.json`, `RP/entity/<name>.entity.json`, `RP/texts/en_US.lang`, `RP/animation_controllers/<name>.animation_controllers.json (when state animations exist)`, `RP/texts/languages.json (only when missing)`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_entity",
    "spec": {
      "rig": "bob",
      "identifier": "forge:bob",
      "health": 20
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_item`

**When:** Compile a custom Bedrock item: 32x32 binary-alpha PNG, item_texture.json, BP/items/<id>.json, en_US.lang, and Forge Test Manual button.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `id` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `name` | string |  |  | len <= 64 |
| `subject` | string |  |  | len <= 300 |
| `source` | string |  |  | len <= 200 |
| `category` | `equipment` \| `items` \| `nature` \| `construction` |  | "equipment" |  |
| `overwrite` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `id` | string | yes |
| `identifier` | string | yes |
| `texture` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Exports 32x32 binary-alpha PNG to RP/textures/items/<id>.png.
- Registers RP/textures/item_texture.json, BP/items/<id>.json, and RP/texts/en_US.lang.

**Failure traps**

- Invalid id or missing source.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `BP/items/<id>.json`, `RP/textures/items/<id>.png`, `RP/textures/item_texture.json`, `RP/texts/en_US.lang`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_item",
    "spec": {
      "id": "forge_relic_blade",
      "name": "Forge Relic Blade"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_block`

**When:** Compile a custom Bedrock block: BP/blocks/<id>.json with an explicit minecraft:display_name, the tile.<ns>:<id>.name lang line, a terrain_texture.json entry and a 16x16 texture (optional PBR MERS set).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `id` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `name` | string |  |  | len <= 64 |
| `namespace` | string |  | "forge" | len <= 32 |
| `category` | `construction` \| `nature` \| `equipment` \| `items` |  | "construction" |  |
| `group` | string |  |  | len <= 64 |
| `geometry` | string |  | "minecraft:geometry.full_block" | len <= 80 |
| `texture` | string |  |  | len <= 64 |
| `render_method` | `opaque` \| `alpha_test` \| `blend` \| `double_sided` |  | "opaque" |  |
| `format_version` | string |  | "1.26.50" | len <= 12 |
| `source` | string |  |  | len <= 200 |
| `color` | int3 |  |  |  |
| `pbr` | boolean |  | false |  |
| `metalness` | integer |  |  | >= 0, <= 255 |
| `roughness` | integer |  |  | >= 0, <= 255 |
| `emissive` | integer |  |  | >= 0, <= 160 |
| `light_emission` | integer |  |  | >= 0, <= 15 |
| `destroy_seconds` | number |  |  | >= 0, <= 600 |
| `explosion_resistance` | number |  |  | >= 0, <= 3600000 |
| `traits` | object |  |  |  |
| `overwrite` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `id` | string | yes |
| `identifier` | string | yes |
| `texture` | string | yes |
| `format_version` | string |  |
| `pbr` | boolean |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Writes BP/blocks/<id>.json with minecraft:display_name = tile.<ns>:<id>.name and the matching RP/texts/en_US.lang line (MCPE-236819 hygiene).
- Default format_version 1.26.50, menu_category construction, geometry minecraft:geometry.full_block.
- Texture: spec.source png (resized 16x16), else an existing RP/textures/blocks/<texture>.png is kept, else a deterministic non-flat placeholder.
- pbr=true writes <texture>_mers.png (emissive on a 4x4 core only, capped at 160 / 255 for Xero Light) and <texture>.texture_set.json; no pbr/global.json, lighting, fog or sky file is ever written.
- traits: minecraft:placement_direction {enabled_states, y_rotation_offset?} is written into description.traits (format_version 1.21.40+), so orientation-aware blocks such as a helm never need hand-editing after generation.
- The minecraft: namespace is refused; an existing block needs overwrite=true.

**Failure traps**

- Invalid id, namespace, texture or geometry name.
- Unknown trait, unknown enabled state or format_version below 1.21.40 with traits.
- emissive above 160.
- Block already exists without overwrite=true.
- Missing source png.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `BP/blocks/<id>.json`, `RP/textures/blocks/<texture>.png`, `RP/textures/terrain_texture.json`, `RP/texts/en_US.lang`, `RP/textures/blocks/<texture>_mers.png (pbr)`, `RP/textures/blocks/<texture>.texture_set.json (pbr)`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_block",
    "spec": {
      "id": "cora_nav_pad",
      "name": "Cora Nav-Pad",
      "namespace": "airship2",
      "pbr": true,
      "emissive": 130,
      "metalness": 170,
      "roughness": 120
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `compile_building`

**When:** Compile a deterministic Bedrock building structure script, layout JSON, and Spawn Test Building button in Forge Test Manual.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `id` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `name` | string |  |  | len <= 64 |
| `subject` | string |  |  | len <= 300 |
| `width` | integer |  | 7 | >= 3, <= 32 |
| `height` | integer |  | 10 | >= 3, <= 32 |
| `depth` | integer |  | 7 | >= 3, <= 32 |
| `roof_style` | `crenellated` \| `gable` \| `flat` |  | "crenellated" |  |
| `wall_block` | string |  | "minecraft:stone_bricks" | len <= 64 |
| `overwrite` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `id` | string | yes |
| `structure` | string | yes |
| `script` | string | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Writes deterministic structure layout JSON and Bedrock Script API placement helper.
- Adds Spawn Test Building button in Forge Test Manual.

**Failure traps**

- Invalid id or dimensions.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/structures/<id>.structure.json`, `BP/scripts/structures/<id>.js`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "compile_building",
    "spec": {
      "id": "forge_watchtower",
      "name": "Forge Watchtower"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `refine_detail_passes`

**When:** Run up to 8 progressive detail passes (structure, high-contrast PBR, hierarchical wave animations, and controller audit).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `passes` | integer |  | 8 | >= 1, <= 16 |
| `kind` | `entity` \| `block` |  | "entity" |  |
| `look` | `dragon` \| `warden` \| `auto` |  | "auto" |  |
| `personality` | `apex_predator` \| `blind_hunter` \| `sentinel` \| `neutral` |  | "neutral" |  |

**Returns**

| key | type | always present |
|---|---|---|
| `rig` | string | yes |
| `passes_completed` | integer | yes |
| `cubes` | integer | yes |
| `animations` | array[string] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Runs cumulative structural, PBR, animation, and controller audit passes.

**Failure traps**

- Missing rig.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `src/models/<rig>.geo.json`, `RP/textures/entity/<rig>.png`, `RP/animations/<rig>.animation.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "refine_detail_passes",
    "spec": {
      "rig": "bob",
      "passes": 8
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `concept_art`

**When:** Generate or import a multi-view concept reference PNG into src/concepts/<name>/turnaround.png.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `subject` | string |  | "" | len <= 200 |
| `source` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `backend` | `sdxl` \| `sd15` \| `flux` |  | "sdxl" |  |
| `seed` | integer |  | 1 | >= 0, <= 2147483647 |
| `width` | integer |  | 1024 | >= 256, <= 2048 |
| `height` | integer |  | 512 | >= 256, <= 2048 |
| `overwrite` | boolean |  | false |  |

At least one of: `subject`, `source`.

**Returns**

| key | type | always present |
|---|---|---|
| `name` | string | yes |
| `file` | string | yes |
| `meta` | string |  |
| `origin` | `imported` \| `hf_image` | yes |
| `backend` | string |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Writes only under src/concepts/<name>/ via PathGuard + bus commit/rollback.
- Fails closed when offline without a source PNG.

**Failure traps**

- Missing both subject and source.
- Path traversal in source.

**VRAM budget:** 7000 MiB peak (sdxl)

**Writes:** `src/concepts/<name>/turnaround.png`, `src/concepts/<name>/meta.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "concept_art",
    "spec": {
      "name": "warden_art",
      "subject": "armoured stone warden with a glowing chest core"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `generate_concept`

**When:** Before designing a mob with no user reference: a front / side / three-quarter turnaround on a neutral background (HFImageEngine), or import a project PNG as the concept.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `subject` | string |  | "" | len <= 200 |
| `source` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `backend` | `sdxl` \| `sd15` \| `flux` |  | "sdxl" |  |
| `seed` | integer |  | 1 | >= 0, <= 2147483647 |
| `width` | integer |  | 1024 | >= 256, <= 2048 |
| `height` | integer |  | 512 | >= 256, <= 2048 |
| `overwrite` | boolean |  | false |  |

At least one of: `subject`, `source`.

**Returns**

| key | type | always present |
|---|---|---|
| `name` | string | yes |
| `file` | string | yes |
| `origin` | `hf_image` \| `imported` | yes |
| `bytes` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Writes src/concepts/<name>/turnaround.png and meta.json only.
- Generation releases the GPU afterwards (VRAM delta 0).
- An imported source replaces generation.

**Failure traps**

- Neither subject nor source.
- Concept exists without overwrite=true.
- Image backend not installed: refused, nothing written (import a PNG instead).

**VRAM budget:** 7000 MiB peak (sdxl)

**Writes:** `src/concepts/<name>/turnaround.png`, `src/concepts/<name>/meta.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "generate_concept",
    "spec": {
      "name": "warden",
      "subject": "armoured stone warden with a glowing chest core"
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `analyze_concept`

**When:** After generate_concept: Gemma reads the turnaround into structured direction (proportions, attachments, tapers, material zones, palette); code validates it.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `direction` | object |  |  |  |
| `context` | string |  | "" | len <= 300 |
| `overwrite` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `name` | string | yes |
| `file` | string | yes |
| `source` | `vision` \| `supplied` | yes |
| `proportions` | object | yes |
| `attachments` | array[string] (0..*) | yes |
| `tapers` | object | yes |
| `materials` | object | yes |
| `dropped` | array[string] (0..*) | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Numbers are clamped, unknown attachments and materials dropped and reported.
- An empty reading is refused.
- Writes src/concepts/<name>/direction.json only.

**Failure traps**

- No concept image and no supplied direction.
- Vision reply not parseable JSON.
- Direction exists without overwrite=true.

**VRAM budget:** 3800 MiB peak (gemma)

**Writes:** `src/concepts/<name>/direction.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "analyze_concept",
    "spec": {
      "name": "warden",
      "direction": {
        "proportions": {
          "shoulder_scale": 1.3
        },
        "attachments": [
          "pauldrons",
          "chest_core"
        ]
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `extract_keypoints`

**When:** A reference image should drive biped proportions: Gemma reads head/shoulder/hip/wrist/foot, code validates them, then create_rig(from_keypoints=name) builds the rig.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `name` | string `^[a-z][a-z0-9_]{0,31}$` | yes |  | snake_case ASCII, 1-32 chars |
| `views` | map<string, string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$`> |  |  | {front: project png} |
| `keypoints` | map<string, map<string, vec3 `[x, y, z]`>> |  |  | {view: {joint: [x, y, visibility]}} views front\|side\|top |
| `height_px` | number |  | 32 | >= 4, <= 128 |
| `context` | string |  | "" | len <= 300 |
| `overwrite` | boolean |  | false |  |

At least one of: `views`, `keypoints`.

**Returns**

| key | type | always present |
|---|---|---|
| `name` | string | yes |
| `file` | string | yes |
| `source` | `supplied` \| `vision` | yes |
| `params` | object | yes |
| `joints` | array[string] (0..*) |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Needs head_top, chin, shoulder, hip, wrist, foot seen (v=2) in the front view, in anatomical order.
- Vision readings are cross-checked against the image silhouette; mismatches are refused.
- Creates no rig; writes src/rigs/<name>.keypoints.json only.

**Failure traps**

- Occluded or missing joint.
- Hallucinated keypoints that disagree with the silhouette.
- Vision worker unavailable (fails closed).
- Existing file without overwrite=true.

**VRAM budget:** 3800 MiB peak (gemma)

**Writes:** `src/rigs/<name>.keypoints.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "extract_keypoints",
    "spec": {
      "name": "scout",
      "keypoints": {
        "front": {
          "head_top": [
            0.5,
            0.05,
            2
          ],
          "chin": [
            0.5,
            0.2,
            2
          ],
          "shoulder": [
            0.5,
            0.25,
            2
          ],
          "hip": [
            0.5,
            0.55,
            2
          ],
          "wrist": [
            0.4,
            0.55,
            2
          ],
          "foot": [
            0.5,
            0.95,
            2
          ]
        }
      }
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `budget_lod`

**When:** Before shipping an in-game controller: how many ops per tick fit the time share, how many ticks a job needs, and which LOD tier a viewer gets (read-only).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `total_ops` | integer |  |  | >= 0, <= 1000000000 |
| `rig` | string `^[a-z][a-z0-9_]{0,31}$` |  |  | snake_case ASCII, 1-32 chars |
| `per_tick` | integer |  |  | >= 1, <= 10000000 |
| `tick_ms` | number |  | 50 | >= 1, <= 1000 |
| `share` | number |  | 0.25 | >= 0.001, <= 1 |
| `ms_per_op` | number |  | 0.05 | >= 1e-06, <= 1000 |
| `tiers` | array[object] (1..16) |  |  |  |
| `distances` | array[number] (0..256) |  |  |  |
| `current` | integer |  | -1 | >= -1, <= 16 |
| `hysteresis` | number |  | 2 | >= 0, <= 1000 |
| `measured_tick_ms` | number |  |  | >= 0, <= 10000 |
| `target_tick_ms` | number |  | 5 | >= 0.01, <= 1000 |

**Returns**

| key | type | always present |
|---|---|---|
| `budget` | object | yes |
| `tiers` | array[object] (0..*) | yes |
| `total_ops` | integer |  |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Never writes.
- ops_per_tick >= 1 and <= tick_ms*share/ms_per_op unless per_tick forces ok=false.
- Tiers switch with hysteresis; current=-1 means nothing placed.
- measured_tick_ms (from collect_telemetry) yields a recommended_share that fits target_tick_ms.

**Failure traps**

- ms_per_op <= 0 (division by zero) is refused.
- Neither total_ops nor rig.
- Empty tiers or tiers missing tier/max_distance.

**VRAM budget:** 0 MiB peak (CPU only)

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "budget_lod",
    "spec": {
      "total_ops": 5000,
      "tick_ms": 50,
      "share": 0.25,
      "ms_per_op": 0.05,
      "distances": [
        4,
        20,
        60
      ]
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `collect_telemetry`

**When:** After an in-game session: normalise ContentLog / dynamic-property telemetry (tick ms, entity counts, AI state transitions, friction signals) into engine-telemetry-bus frames and exact statistics.

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `source` | string `^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$` |  |  | ASCII project-relative path; no drive letters, no '..' |
| `append` | boolean |  | false |  |
| `budget_ms` | number |  | 5 | >= 0.01, <= 1000 |
| `emit_reporter` | boolean |  | false |  |

**Returns**

| key | type | always present |
|---|---|---|
| `frames` | integer | yes |
| `dropped` | integer | yes |
| `bus` | object | yes |
| `summary` | object | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- Scripts emit lines `FORGE_TEL {json}` (kinds tick, ai_state, friction) or a JSON array from a dynamic property.
- Malformed or unknown records are counted in `dropped`, never guessed.
- Each frame is a MuleValidator-valid task frame on 10.2.2.0/24 (%TelemetryCollector) plus its payload.
- Statistics (p50/p95/p99, entity correlation, AI thrash) are computed in code.

**Failure traps**

- No valid frame in the source.
- Source outside the project or missing.
- append merges by exact record, so replays do not duplicate.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `telemetry/frames.jsonl`, `telemetry/summary.json`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "collect_telemetry",
    "spec": {
      "source": "telemetry/session.log",
      "budget_ms": 5
    },
    "project": "demo_mob"
  }
}
```

### studio_build op `run_branch`

**When:** To run several ops in order as one all-or-nothing change (later steps see earlier pending files).

**Parameters** (the `spec` object)

| parameter | type | required | default | bounds / notes |
|---|---|---|---|---|
| `steps` | array[object] (1..16) | yes |  |  |

**Returns**

| key | type | always present |
|---|---|---|
| `steps` | array[object] (0..*) | yes |
| `steps_run` | integer | yes |
| `wrote` | array[string] (0..*) | yes |

**Invariants**

- At most 16 steps; run_branch cannot nest.
- Nothing is written unless every step succeeds.

**Failure traps**

- A failing step rolls the whole branch back.
- Ordering: rig before motion points, compile_geo before paint_pbr.

**VRAM budget:** 0 MiB peak (CPU only)

**Writes:** `(union of the step writes)`

**Example**

```json
{
  "tool": "studio_build",
  "arguments": {
    "op": "run_branch",
    "spec": {
      "steps": [
        {
          "op": "create_rig",
          "spec": {
            "name": "imp",
            "template": "biped"
          }
        },
        {
          "op": "inspect_rig",
          "spec": {
            "rig": "imp"
          }
        }
      ]
    },
    "project": "demo_mob"
  }
}
```

## Local model outputs

Qwen (`studio_steps`) and DeepSeek (`audit_plan`, `loop_plan`) are called with the matching GBNF grammar, so they cannot emit unknown ops, bad names or malformed JSON. Their output is still re-validated by the harness before anything uses it.
