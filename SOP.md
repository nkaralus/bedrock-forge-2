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
