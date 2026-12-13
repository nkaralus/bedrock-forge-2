# Forge 2 Standard Operating Procedure (SOP)

Authoritative for every agent (Claude Code, Antigravity, any Forge 2 session) before touching any Bedrock project.
`forge_guide` and `forge_status` return this file's rules; `RAG 2` serves it at `http://127.0.0.1:8768/`. If this file and a habit disagree, this file wins.

## 1. Architecture & single source of truth
- Content comes from deterministic generator scripts (`make_art.py`, `gen_content.py`, `extract_airship.py`, or the repo's equivalents). Change the generator or its data table, regenerate, never the output.
- Every generator has a `--check` mode that must report "up to date" (idempotent) before a build. Re-running a generator must leave unchanged files byte-identical.
- Never hand-edit generator-owned files in `pack_BP/` or `pack_RP/`. Hand-written files (manifests, `scripts/*.js`) are listed in each repo's `CLAUDE.md`.
- Read the repo's `CLAUDE.md` first; it records what its generators own.
- Keep `engine-telemetry-bus` SQLite WAL checkpoints (`SLOT_4_JUDGE`, `SLOT_5_RELEASE`) and `RAG 2` (`http://127.0.0.1:8768/`) synchronized: after changing rules, topology or tool contracts, re-index RAG 2 from `mule-protocol` (`tools/index_rag2_topology.py`) and confirm the manifest answers.
- All mutating Forge operations go through `bus.Bus.run`; writes stay inside the resolved project root (PathGuard). Never invent paths.

## 2. Marketplace-grade pixel art & PBR (16x16 / 32x32 + `_mers.png`)
- 5-6 tonal steps per material: deep crevice/outline shadow, mid-tone grain or plates, sunlit top-left bevel, organic knots/accents (plus a specular where the material has one).
- Items and icons get a crisp 1px dark outline, `#1E2229`.
- Seamless wrap on both axes: build bark, stone, foliage and metal from whole-number periodic harmonics (`2*pi*k*coord/size`, integer `k`) or wrapped (`% size`) coordinates. Zero horizontal mid-block seam at `y = size/2`.
- Custom leaves: `"render_method": "alpha_test"`; layered serrated boughs (6-11 px), midribs, shadow pockets, and 20-25% clustered `alpha == 0` cutouts (gaps in groups, never pinholes).
- Every hero block, item, weapon, log and leaf texture has a tuned 4-channel `_mers.png` (R = metalness, G = emissivity, B = roughness, A = subsurface) and a `.texture_set.json`. Gleam (resin, frost, mineral veins) is subtle; crevices stay deep matte.
- Self-inspect before packaging: view an enlarged (nearest-neighbour) contact sheet, a 2x vertically tiled copy of each wrapping texture, and measure row-to-row continuity at `y = size/2` and at the wrap edge.

## 3. Bedrock engine & Marketplace compliance
- Valid Bedrock identifiers only (`minecraft:dirt_with_roots`). Check particle ids against the installed vanilla list; use safe ones (`minecraft:lava_particle`, `minecraft:critical_hit_emitter`). Check sound event ids the same way.
- Block model bounds within 30 px; blocks without `minecraft:geometry` need a `blocks.json` entry.
- Every texture key referenced by a block/item exists in `terrain_texture.json` / `item_texture.json` and has a PNG. A missing key shows as the `?` fallback block: zero tolerated.
- Custom ticking blocks must not rely on the tick alone: persist their locations with `world.setDynamicProperty` / `world.getDynamicProperty` and drive them from an interval plus placement/interaction fallbacks.
- Stable script APIs only (no `-beta`). Recipes at most 3x3 with `unlock` arrays.
- Never claim in-game behaviour that was not run in game. In-game "Verified" boxes are ticked only by the human.

## 4. Release, versioning & verification loop
1. Regenerate, then run every `--check` guard.
2. Run `validate.py` (including archive inspection after packaging).
3. Run all test suites (`pytest -q`, `node --test`).
4. Build with the bump flag (`-Bump`) so the `UUID + version` pair is new; Bedrock skips or cache-collides on duplicates. Bump header, modules and dependencies in both manifests.
5. Commit, push to `origin main`, confirm remote head equals local head.
6. Select the archive in Explorer: `explorer.exe /select,"<path>.mcaddon"` (exit code 1 is normal).
7. Record CLI generator/validator/packaging runs (`gen_content.py`, `make_art.py`, `validate.py`, `build_pack.ps1`) into the Forge Scrapyard via `C:\Users\Nkara\bedrock-forge-2\.venv\Scripts\python.exe C:\Users\Nkara\bedrock-forge-2\scripts\record_cli_step.py --run -- <cmd>` (Antigravity) or the `PostToolUse` hook (Claude Code).
If any step fails, fix the root cause and restart from that step. Never package or open a stale archive.

## 5. NEGATIVE RULES: what we never do
- NEVER use cheap periodic patterns on wood bark, foliage, stone or metal: no `(x + y) % k` formulas, checkerboards, diagonal step stripes, brick-step formulas or uniform polka-dot grids.
- NEVER ship flat single-colour fills, muddy noisy pixel blobs, or repetitive stamped slashes.
- NEVER allow a horizontal mid-block seam (a `y = 16` split) on logs or walls.
- NEVER render foliage as opaque cubes (`render_method: opaque`) or as a uniform 1 px pinhole grid.
- NEVER use Java Edition ids (`minecraft:rooted_dirt`), broken vanilla particle emitters (`electric_spark_emitter` / `electric_spark`), or unverified scripting workarounds (`getRedstonePower()`).
- NEVER hand-edit generator-owned files in `pack_BP/` or `pack_RP/`.
- NEVER leave dead files, lang keys, recipes, loot tables or textures behind when removing a rejected feature or item.
- NEVER deliver an unbumped or unvalidated `.mcaddon`, and NEVER package a stale one after a failed step.
- NEVER call offline local vision/LLM endpoints (`127.0.0.1:8081`, `gemma-4-26B-A4B`, `DeepSeek`) during deterministic Forge builds. Builds, art generation, validation and packaging are pure CPU.
- NEVER put user names, emails or project details into requests to external services.
- NEVER rely on a single global `lighting/global.json` (or `color_grading/color_grading.json`) to restyle vanilla biomes: since 1.21.90 vanilla per-biome settings win unless `biomes/<biome>.client_biome.json` binds the pack's identifiers.
- NEVER expect held or dropped items to emit light natively: dynamic light means `@minecraft/server` placing and removing invisible light blocks at eye level: custom coloured blocks (no cubes, `collision_box`/`selection_box` false, `light_dampening` 0, `minecraft:replaceable`, registered as `point_light`) in air, vanilla `minecraft:light_block_<n>` only in water, with every placed position persisted and cleaned up (zero orphans).
- NEVER flood a pack with dozens of `point_light` entries (budget: 32 entries per `local_lighting.json`; script-moved dynamic light blocks count, and are capped at one per player plus a fixed number of dropped items) or with dense particle loops (budget: one player-centred emitter, 8-12 block radius, at most 6 particles per player per second).
- NEVER write custom HLSL/GLSL, `material.bin` or hardware-RTX (`BetterRTX`, `"capabilities": ["raytraced"]`) content for a Vibrant Visuals pack; it is JSON configuration on the deferred pipeline only.
- NEVER use the deprecated `point_lights/global.json`; local lights live in `local_lighting/local_lighting.json`.
- NEVER name both `normal` and `heightmap` in one `.texture_set.json`: Bedrock logs a CONTENT_ERROR and ignores the whole set (MERS included). Wire one relief layer (`pbr_painter` default: `normal`, Sobel-filtered from the heightmap).
- NEVER override vanilla `.texture_set.json` files without a shipped `"color"` texture: a set whose `color` PNG is not in the pack (wet-stone, ore-glint, SSS or mob-eye overrides of vanilla blocks/mobs) logs content errors and can blank the vanilla texture. Ship the colour PNG too, or do not override (`model_validate` refuses a set with a missing `color` file).
- NEVER write a `description.identifier` (client biomes, fogs, lighting, water, atmospherics, colour grading) that is not lowercase `namespace:name`; client biomes use `minecraft:<biome>` (vanilla since 1.21.100; check the installed `data/resource_packs/vanilla_*/__brarchive` before guessing a format), colour grading uses `"type": "color_temperature"` with midtones gamma 2.2 like vanilla. NEVER vary `orbital_offset_degrees` between lighting files or leave the parser range [1, 6].
- NEVER ship murky shallow water: for rivers and shallow oceans keep CDOM 1-2, chlorophyll low (vanilla `default_water` is all zeros) and suspended sediment 5-12, with the underwater fog pushed out (8-48 fixed); reserve CDOM 12 / sediment ~160 for `deep_ocean` and its scripted abyssal fog. Every `minecraft:water_identifier` of a client biome must resolve to a `description.identifier` in the pack's `water/` folder.
- NEVER give a light fixture a solid core, full_block geometry, `light_dampening` above 0 or ambient occlusion: lanterns, sconces, braziers and cages are hollow open lattices (`model_validate` with `block_file` refuses them).
- NEVER set vanilla `minecraft:light_emission` above 11 on a `point_light` block: the soft vanilla flood light bleeds over the sharp point-light shadows (use 8-11; `model_validate` warns).
- NEVER leave a custom Molang variable uninitialized or unset: **every custom `v.*` / `variable.*` Molang variable in `particles/*.json` MUST have a `?? 0.0` default in `minecraft:particle_initialization.creation_expression` (`v.x = v.x ?? 0.0;`) AND be populated via a `MolangVariableMap` on every `spawnParticle` call** (one shared helper that sets every key each time; built-in `v.particle_*` / `v.emitter_*` variables are exempt). Otherwise the engine logs `[Molang][error] unhandled request for unknown variable`. `vibrant_visuals.validate_rp` checks the particle half; the pack's own validator checks the script half.

- NEVER Avoid env_probe (HANDLER) trap: no

- NEVER Avoid render_views (HANDLER) trap: model is invalid, fix model_validate errors first: bounds [40, 12, 16] exceed 30.0 px for kind 'block'; UV boxes 0 and 1 overlap; UV boxes 0 and 2 overlap; UV boxes 0 and 3 overlap

- NEVER Avoid visual_gate (HANDLER) trap: visual gate FAILED: failed criteria ['ARTICULATED', 'TEXTURED', 'SHADED']: The mesh is a simple blocky representation lacking distinct anatomical features.

- NEVER Avoid package_pack (HANDLER) trap: pack preflight failed: lang: entity forge_verify:crystal_golem has no display name in RP/texts/en_US.lang (expected entity.forge_verify:crystal_golem.name); lang: spawn egg forge_v

- NEVER Avoid export_model (GI_2) trap: PATH_TRAVERSAL 'RP/models/entity/../evil.geo.json'

- NEVER Avoid model_validate (GI_2) trap: PATH_TRAVERSAL '../outside.json'

- NEVER Avoid project_init (HANDLER) trap: project 'alpha' already exists

- NEVER Avoid studio_rig_from_reference (HANDLER) trap: keypoints disagree with the image silhouette (head_top 0.20 vs 0.04, foot 0.90 vs 0.92); refusing a hallucinated reading

- NEVER Avoid visual_gate_check (HANDLER) trap: image index out of range

- NEVER Avoid visual_gate_check (H_GATE) trap: H_GATE: render_rig_views has not passed for this exact model version (c2fa7cbbc9761b3cbc6dd3a0-1284e393fec56790); run it first

- NEVER Avoid forge_guide (HANDLER) trap: telemetry_optimize needs repo_path of a project with telemetry/frames.jsonl; run studio_build op=collect_telemetry first

- NEVER Avoid studio_build.paint_pbr (H_PARAM) trap: H_PARAM: materials/head: 'teal_glow' is not one of ['iron', 'brass', 'copper', 'wood', 'stone', 'cloth', 'skin', 'rope', 'glow']

- NEVER Avoid studio_build.generate_concept (H_PARAM) trap: H_PARAM: <root>: Additional properties are not allowed ('description' was unexpected)

- NEVER Avoid model_validate (HANDLER) trap: STALE_MCP_SERVER: src/bedrock_forge_2/*.py changed on disk since MCP server boot; restart the MCP server before running build tools.

- NEVER Avoid render_rig_views (HANDLER) trap: model is invalid, fix model_validate errors first: bounds [34, 52, 17.0] exceed 30.0 px for kind 'block'

- NEVER Avoid studio_build.compile_geo (HANDLER) trap: cube UV boxes do not fit a 2048x2048 texture; reduce subdivide or part sizes

- NEVER Avoid package_pack (H_GATE) trap: H_GATE: visual_gate_check has not passed for this exact model version (ff06f241fa77223d3a72fba4-95eceb6852d6631b); run it first

- NEVER Avoid studio_build.refine_detail_passes (HANDLER) trap: compiled model failed kinematic audit: spine_tail_2: joint not attached to parent 'tail_2' (pivot is 0.675 px away); spine_tail_3: joint not attached to parent 'tail_3' (pivot is 0

- NEVER Avoid project_init (GI_2) trap: PATH_TRAVERSAL '../x'

- NEVER Do not retry unchanged (5x): telemetry_optimize needs repo_path of a project with telemetry/frames.jsonl; run studio_build op=collect_telemetry first

- NEVER Do not retry unchanged (6x): STALE_MCP_SERVER: src/bedrock_forge_2/*.py changed on disk since MCP server boot; restart the MCP server before running build tools.

- NEVER Do not retry unchanged (4x): pack preflight failed: lang: entity forge_verify:crystal_golem has no display name in RP/texts/en_US.lang (expected entity.forge_verify:crystal_golem.name); lan

- NEVER Do not retry unchanged (7x): H_GATE: visual_gate_check has not passed for this exact model version (ff06f241fa77223d3a72fba4-95eceb6852d6631b); run it first

- NEVER Do not retry unchanged (5x): model is invalid, fix model_validate errors first: bounds [34, 52, 17.0] exceed 30.0 px for kind 'block'

- NEVER Do not retry unchanged (2x): cube UV boxes do not fit a 2048x2048 texture; reduce subdivide or part sizes

- NEVER Do not retry unchanged (4x): H_PARAM: <root>: Additional properties are not allowed ('description' was unexpected)

- NEVER Do not retry unchanged (3x): H_PARAM: materials/head: 'teal_glow' is not one of ['iron', 'brass', 'copper', 'wood', 'stone', 'cloth', 'skin', 'rope', 'glow']

- NEVER Do not retry unchanged (8x): compiled model failed kinematic audit: spine_tail_2: joint not attached to parent 'tail_2' (pivot is 0.675 px away); spine_tail_3: joint not attached to parent

- NEVER Do not retry unchanged (19x): image index out of range

- NEVER Do not retry unchanged (2x): H_GATE: render_rig_views has not passed for this exact model version (c2fa7cbbc9761b3cbc6dd3a0-1284e393fec56790); run it first

- NEVER Fix HIERARCHY_CYCLE_OR_ORPHAN in RP/models/entity/mob.geo.json

- NEVER Fix UV_BLEED_OVERLAP in RP/models/entity/mob.geo.json

- NEVER Fix UNCOMMITTED_EXPORT in RP/models/entity/mob.geo.json

- NEVER Fix POSE_FUZZ_FAIL in RP/models/entity/mob.geo.json

- NEVER Fix SCALE_BOUND_FAIL in RP/models/entity/mob.geo.json

- NEVER Fix SCALE_BOUND_FAIL in pack_RP/models/entity/corsair_skiff.geo.json

- NEVER Fix SCALE_BOUND_FAIL in pack_RP/models/entity/airship_part.geo.json

- NEVER Fix SCALE_BOUND_FAIL in pack_RP/models/entity/aether_mining_tool_fp.geo.json

- NEVER Fix DANGLING_RESOURCE_REF in pack_RP/entity/cannonball.entity.json

- NEVER Fix MOLANG_QUERY_OR_LINK_BROKEN in pack_RP/entity/cannonball.entity.json

- NEVER Fix COMPOUND_KINEMATIC_CLIP in pack_RP/animations/aether_mining_tool.animation.json

- NEVER Fix PIVOT_SOCKET_DETACH in pack_RP/models/entity/corsair_skiff.geo.json

- NEVER Fix UV_BLEED_OVERLAP in pack_RP/models/entity/corsair_skiff.geo.json

- NEVER Fix UNCOMMITTED_EXPORT in pack_RP/models/entity/aether_mining_tool_fp.geo.json

- NEVER Fix Z_FIGHTING in pack_RP/models/entity/steam_arc_gauntlet_fp.geo.json

- NEVER Fix UNCOMMITTED_EXPORT in pack_RP/models/entity/thrown.geo.json

- NEVER Fix PIVOT_SOCKET_DETACH in pack_RP/models/entity/mining_mech.geo.json

- NEVER Fix UNCOMMITTED_EXPORT in pack_RP/models/entity/airship_helm_wheel.geo.json

## 6. Vibrant Visuals / Deferred Rendering Lighting & Atmosphere Standard
**Target:** Minecraft Bedrock **Vibrant Visuals**, the cross-platform (PC, console, mobile) deferred rendering pipeline, `min_engine_version` `[1, 21, 90]` or newer. It is configured with resource-pack JSON, never hardware RTX (`BetterRTX`) or custom HLSL/GLSL shader code. RP manifest declares `"capabilities": ["pbr"]`. `python -m bedrock_forge_2.vibrant_visuals <pack_RP>` validates everything below.

**Per-biome wiring is mandatory.** Since 1.21.90 the vanilla pack's per-biome settings beat any pack's global `lighting/global.json` / `color_grading/color_grading.json`. Every biome you restyle needs `biomes/<biome>.client_biome.json` (`"format_version": "1.21.130"`, `minecraft:client_biome` > `description.identifier` = vanilla biome name, `components`) binding all five:
`"minecraft:lighting_identifier": {"lighting_identifier": "ns:x"}`, `"minecraft:color_grading_identifier": {"color_grading_identifier": "ns:x"}`, `"minecraft:atmosphere_identifier": {"atmosphere_identifier": "ns:x"}`, `"minecraft:water_identifier": {"water_identifier": "ns:x"}`, `"minecraft:fog_appearance": {"fog_identifier": "ns:x"}`.
Every identifier must resolve to a `description.identifier` in `lighting/`, `color_grading/`, `atmospherics/`, `water/` or `fogs/`. Whether a pack's client biome replaces or merges with vanilla is undocumented, so also carry `minecraft:sky_color`, `minecraft:water_appearance` and (Nether) `minecraft:ambient_sounds` / `minecraft:precipitation`. Leave `minecraft:grass_appearance` / `minecraft:foliage_appearance` out unless restyling them: absent, the climate colour maps apply.

**Schemas (format versions the engine has parsers for; vanilla's own):**
- `lighting/*.json` (`minecraft:lighting_settings`, `"1.21.80"`; keyframed ambient needs `"1.26.0"`): `directional_lights.orbital.sun|moon` {`illuminance` lux (use Mojang's own scale: sun peak 100, moon 0.4; the docs example's physical 110000 blows out snow, clouds and sky), `color` as `[r, g, b]` arrays}, `orbital_offset_degrees` (vanilla 0.0, identical in every file), `directional_lights.flash`, `emissive.desaturation` (0-1, ~0.1 keeps torches and ores saturated), `ambient` {`illuminance` toward `0.0` for pitch-black caves, `color`}, `sky.intensity` (0.1-1).
- `local_lighting/local_lighting.json` (`minecraft:local_light_settings`, `"1.21.120"`): map of block id -> {`light_color` "#rrggbb" or `[r, g, b]`, `light_type`}. `point_light` = dynamic local shadows and speculars (torches, lanterns, campfires, invisible script-moved `dyn_light` blocks; budget 32 entries); `static_light` = steady ambient glow (lava, magma, glowstone, sea lanterns, shroomlight).
- `shadows/global.json` (`minecraft:shadow_settings`, `"1.21.80"`): `shadow_style` `soft_shadows` | `blocky_shadows`, `texel_size` 16 or 32 (match block texture resolution). Offer both styles as RP manifest `subpacks` (each subpack folder holds its own `shadows/global.json`) so players switch in Pack Settings.
- `color_grading/*.json` (`minecraft:color_grading_settings`, pinned `"1.21.90"`): `color_grading.midtones|highlights|shadows` with per-channel `contrast`/`gain`/`gamma`/`offset`/`saturation` vec3s (`highlights.enabled`+`highlightsMin`, `shadows.enabled`+`shadowsMax`), `temperature` {`enabled`, `temperature` K, `type` `white_balance`|`color_temperature`}, `tone_mapping.operator` (`reinhard`, `reinhard_luma`, `reinhard_luminance`, `hable`, `aces`, `generic`).
- `atmospherics/*.json` (`minecraft:atmosphere_settings`, pinned `"1.21.40"`): `horizon_blend_stops` {min,start,mie_start,max} and `moon_mie_strength`, `sun_glare_shape` must be keyframe maps (`{"0.0": v}`); `rayleigh_strength`, `sun_mie_strength`, `sky_zenith_color`, `sky_horizon_color`.
- `water/*.json` (`minecraft:water_settings`, pinned `"1.21.120"`): `particle_concentrations` {`cdom` 0-15, `chlorophyll` 0-10, `suspended_sediment` 0-300 mg/L}: low CDOM (1-2) + low sediment (5-15) = clear tropical shallows with caustics; high CDOM (~12) + sediment (~180) = dark deep ocean. Plus `waves`, `caustics`.
- `fogs/*.json` (`minecraft:fog_settings`, `"1.16.100"`; `volumetric.henyey_greenstein_g` needs `"1.21.90"`): `distance.air|water|weather|lava|...` {`fog_start`, `fog_end`, `fog_color`, `render_distance_type`}, `volumetric.density` {`max_density`, `uniform`}, `media_coefficients` {`scattering`, `absorption`}, `henyey_greenstein_g` (0.6-0.85 forward scatter = visible light halos and sunbeams). Script-pushed fog: `/fog @s push <id> <user_id>`, removed with `/fog @s remove <user_id>`.
- Emissive particles: `particles/*.json` without `minecraft:particle_appearance_lighting` render full-bright; pair the texture with a `_mers.png` whose green (emissive) channel marks the glowing core. Drive them from a tight-radius (8-12 block), low-rate `@minecraft/server` emitter; never a dense per-tick loop.

**Light fixtures & shadow geometry** (`model_validate(..., block_file=, local_lighting_file=)` checks the first two):
- **Open-lattice fixtures.** Lanterns, sconces, braziers and cages use hollowed, non-full geometry: rims, corner posts and mid bars around a small flame core, never a solid glass body filling the footprint. Every material instance sets `"ambient_occlusion": 0.0`, the block `minecraft:light_dampening: 0`, so the centre-emitted `point_light` projects barred lattice shadows instead of self-occluding.
- **Anti-bleed emission.** Vibrant Visuals point-light intensity comes from `local_lighting.json`; vanilla `minecraft:light_emission` only adds soft flood light that fills the shadows. Keep it at 8-11 (Xero: 9-10) on every `point_light` block, permutations included.
- **Two-block tall lamps & trim.** Split tall braziers and floor lamps into a solid base block plus an upper `point_light` flame block (only the flame block emits), and frame lights with architectural trim -- pillars, recessed arches, window mullions -- so shadows read directionally.
- **Dynamic lighting tricks.** Flicker: 3-4 block-state permutations that step `light_emission` within the anti-bleed band, cycled by a low-rate script (never every tick for every block). Two-layer lighting: a `point_light` flame block plus a dimmer `static_light` floor-bounce block. God rays: an angled light shaft cone block, translucent (`render_method: "blend"`), with a low green-channel (emissive) `_mers.png` and no vanilla emission.
- **Relief maps.** `pbr_painter` writes `<stem>_heightmap.png` (1-channel, white = high) and a Sobel-filtered tangent-space `<stem>_normal.png` (DirectX green by default) with per-material relief depth: stone, bark, rivets and lantern cages bevel; glass and glowing cores stay flat. The texture set references exactly one of them.
