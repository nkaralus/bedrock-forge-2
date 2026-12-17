# studio_build(op, spec, project)

The 10th and last MCP tool. All capability growth in the in-house studio ships as `op` modes, never as new tools.
Every call runs `MuleValidator -> GI_1..GI_3 (+PathGuard) -> Handler -> Verify -> Commit/Rollback` on `%StudioBuilder`
(10.2.2.0/24). Handlers are pure and return a plan; files are written only in commit and restored on failure.

Files (all inside the project): `src/rigs/<name>.rig.json`, `src/rigs/<name>.mesh.json`, `src/models/<name>.geo.json`, `RP/animations/<name>.animation.json`, `RP/textures/entity/<name>{.png,_mers.png,.texture_set.json}`.
Coordinates are Bedrock model-space pixels: +X east, +Y up, +Z south; a model's FRONT faces -Z.

| op | spec | result |
|---|---|---|
| `create_rig` | `{name, template: biped\|quadruped\|hull, params?}` or `{name, parts:[{id,parent,min,size,pivot?,rotation?,subdivide?,inflate?,mirror_of?}], overwrite?}` | writes the rig; reports contact connectivity. Raw `cubes` are refused. |
| `rig_from_reference` | `{name, views:{front:<project png>}, height_px=32, context?, overwrite?}` or `{name, keypoints:{view:{name:[x,y,v]}}}` | Gemma (vision worker) annotates head_top/chin/shoulder/hip/wrist/foot; seen points (v=2) become biped `head_scale/torso_scale/leg_scale/arm_scale` (0.4..2.5). Occluded, missing or mis-ordered points fail closed. |
| `place_motion_points` | `{rig, points?:[{name,bone,position,axis?,min_deg?,max_deg?,kind?}], auto=true, refine_radius=2}` | a hinge joint per parented part plus explicit points; each is refined onto its bone and clamped into the rig bounds |
| `patch_rig` | `{rig, ops, expected_revision?, tolerance?}` ops: JSON `add/replace/remove/test` on the rig document, plus `add_part{part}`, `remove_part{id,cascade?}`, `rename_part{id,to}`, `translate{ids,delta}`, `mirror{ids,axis,about,suffix}`, `update_part{id,set}` | atomic: any failure writes nothing. A residual-invariance check proves nothing outside the edited parts changed. `expected_revision` rejects stale edits. |
| `build_organic_mesh` | `{rig, cell?, sigma?, level=0.5, detail_level=0..3}` | Gaussian field -> surface nets -> Taubin smoothing; must be watertight (Euler checked). Sets `mesh_mode=organic`. |
| `triangulate_rig` | `{keypoints:{name:{front\|right\|top:[u,v,visibility]}}, bounds?, priors?, rig?, apply?, bones?, kinds?}` | visibility-weighted 3D points; unobserved axes use priors, otherwise the point is unresolved. `apply` stores them as motion points. |
| `relax_and_snap_rig` | `{rig, method: mtv\|xpbd, clip_tol, gap_tol, ground_max, iterations<=200}` | removes interpenetration between unrelated parts, closes small parent gaps, snaps to y=0; reports convergence |
| `audit_spatial` | `{rig, gap_threshold?, overlap_tolerance?, allow_overlap?, roots?, kinematic=true, poses?, limits?, joint_tolerance?, baseline?, modified?}` | read-only: contact graph + kinematic audit of the compiled geometry + optional residual check against a baseline rig |
| `inspect_rig` | `{rig}` | read-only compact outline: bounds, parts, motion points, animations |
| `slice_audit` | `{modules:[{id,rel,size}], blocks?, clearances?, world_cells?, required_prefixes?, render_axis?, layer?}` or `{rows:[[x,y,z,owner,placed]]}` | read-only: layer continuity (missing/empty/split), headroom / chain-drop / propeller-swing clearances, world-refused cells |
| `build_kit` | `{name, modules, blocks?, clearances?, scale=16, baseline?, modified?, allow_overlap?}` | audited deployable kit -> rig: slice audit, flush modules (0 px gap), no interpenetration, contact graph from engine core/helm, residual invariance vs `baseline` |
| `compile_animation` | `{rig, animations?, identifier?, only?, eased?}` | default walk/idle (or swing) from motion points, or explicit tracks; keys clamped to each point's limits; writes the rig and `.animation.json` |
| `compile_geo` | `{rig, out?, kind: entity\|block, identifier?, max_cubes?}` | deterministic `.geo.json` with non-overlapping packed box-UVs; refuses to write if `geometry.validate` or the kinematic audit fails |

| `paint_pbr` | `{rig, model?, name?, seed?, materials?:{bone-glob:material}, colors?:{bone-glob:[r,g,b]}, details?}` | procedural shaded albedo + `_mers.png` + texture_set per cube face (Pillow only, deterministic). Flat fills, bad materials, faces outside the sheet fail closed. Run after `compile_geo`, before `render_rig_views`. |
| `compile_entity` | `{rig, name?, model?, identifier?=forge:<name>, display_name?, health=20, movement=0.2, spawnable=true, material=entity_alphatest, egg_base?, egg_overlay?}` | after `compile_geo` + `paint_pbr`: writes `BP/entities/<name>.json`, `RP/entity/<name>.entity.json` (materials.default, geometry.default, textures.default, `controller.render.default`, walk/idle from the animation file) and merges `entity.<id>.name` / spawn-egg keys into `RP/texts/en_US.lang`. Never hand-write entity JSON. |
| `concept_art` | `{name, subject \| source, backend?, seed?, width?, height?, overwrite?}` | generates or imports a multi-view concept reference PNG into `src/concepts/<name>/turnaround.png` via PathGuard + bus commit/rollback; fails closed when offline without `source`. |
| `refine_detail_passes` | `{rig, passes=8 (1-16), kind: entity\|block = entity, look: dragon\|warden\|auto = auto, personality: apex_predator\|blind_hunter\|sentinel\|neutral = neutral}` | cumulative passes: 1-2 structure (dragon/warden silhouette carving or `build_organic_mesh` with parametric fallback) + `compile_geo`, 3-4 high-contrast `paint_pbr`, 5-6 motion points + hierarchical idle/walk/alert/attack/hurt animation with `personality` tells, 7-8 `compile_entity` (state controller). Each pass renders `src/passes/<rig>/pass_<i>_sheet.png` and writes a vision critique `pass_<i>_critique.json` (with deterministic fallback when offline). |
| `extract_keypoints` | `{name, views:{front:<project png>}, keypoints?, height_px=32, context?, overwrite?}` | Gemma (or supplied keypoints) -> validated biped proportions stored in `src/rigs/<name>.keypoints.json`; then `create_rig {name, from_keypoints:<name>}` builds the rig (explicit `params` win). Same silhouette cross-check as `rig_from_reference`. |
| `budget_lod` | `{total_ops \| rig, per_tick?, tick_ms=50, share=0.25, ms_per_op=0.05, tiers?, distances?, current=-1, hysteresis=2, measured_tick_ms?, target_tick_ms=5}` | read-only: ops per tick / ticks for a job, LOD tier per viewer distance with hysteresis, and a `recommended_share` that fits the measured tick cost into the target. |
| `collect_telemetry` | `{source:<project log/dump>, append?, budget_ms=5}` | ContentLog lines `FORGE_TEL {json}` (kinds tick, ai_state, friction) or a JSON array -> normalised frames on the engine-telemetry-bus (10.2.2.0/24, `%TelemetryCollector`) in `telemetry/frames.jsonl` + exact statistics in `telemetry/summary.json`. Then `forge_guide(mode="telemetry_optimize", repo_path=<project>)`. |
| `run_branch` | `{steps:[{op, spec}]}` (<=16, no nesting) | ordered ops against one in-memory workspace; later steps see earlier pending files; all-or-nothing commit |
| `particle_vfx` | `{name, identifier?, color?[r,g,b], emissive=0.9, max_particles=40, lifetime=0.6, pbr_global?, rp_dir=RP\|pack_RP}` | writes `RP/particles/<name>.json` (`1.10.0`, every custom `v.*` initialised with `??`), a 16x16 particle PNG and a 4-channel `<name>_mers.png`, and `RP/textures/particle/<name>.texture_set.json` (`1.21.30`: `color` + `metalness_emissive_roughness_subsurface` only). Uniform MERS arrays and the 3-channel `metalness_emissive_roughness` key are refused. `pbr_global` also writes `RP/pbr/global.json` (`1.21.40`). Reports `pbr_ready` (RP manifest has `capabilities: ["pbr"]` and `min_engine_version >= [1,21,120]`); it never edits the manifest. |
| `sound_definitions` | `{sounds:{<id>:{files:[...], category=hostile, min_distance=4, max_distance=32}}, rp_dir?}` | merges into `RP/sounds/sound_definitions.json` (`1.20.20`) with the string `"__use_legacy_max_distance": "true"`; `min_distance <= max_distance`. Stable RP only: the experimental BP `minecraft:server_sound_definitions` is never emitted. |

After `compile_geo` (and `paint_pbr`): `model_validate -> render_rig_views -> visual_gate_check -> export_model -> package_pack`.
Ledger order is unchanged; editing the model after a gate invalidates it.

`paint_pbr` also takes `backend: "hf_image"` (+ `prompt`, `image_backend`, `detail_weight`): an optional diffusers detail layer (`image_engine.HFImageEngine`, serialised, opt-in, set `FORGE2_IMAGE_MODELS`) blended into the albedo only where opaque; it fails closed and never falls back silently.

In-game emitter (script side) writes one line per sample, for example `console.warn("FORGE_TEL " + JSON.stringify({v:1, kind:"tick", tick:system.currentTick, ms, entities}))`.

Out of scope (tracked in ROADMAP.md): entities/components/triggers.

## Project Layout & Patching Standard
- Every project lives strictly under `C:\Users\Nkara\forge2_projects\<project>\` with `BP/`, `RP/`, `concepts/`, `patches/`, and `dist/<project>-<major>.<minor>.<patch>.mcaddon`.
- Store all patch scripts and notes inside `<project>\patches\`. Do not create ad-hoc output directories outside `<project>\`.
- Every `package_pack` call automatically increments `patch + 1` (`[major, minor, patch + 1]`) in `BP/manifest.json`, `RP/manifest.json`, and `BP` `dependencies[].version` (keeping `header.uuid` deterministic) and writes `dist/<project>-<major>.<minor>.<patch>.mcaddon` with `BP/` and `RP/` at the zip root.
