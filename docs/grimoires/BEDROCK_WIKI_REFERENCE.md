# Minecraft Bedrock 1.21.30+ Wiki Reference (`wiki.bedrock.dev`)

## Custom Entity Wiring
- **BP (`BP/entities/<name>.json`, `format_version: "1.20.80"`+):**
  - `description.identifier`: `ns:name` (never `minecraft:player`).
  - `description.properties`: client-synced enum properties (`"client_sync": true`) for state machines (`patrol`, `alert`, `attack`, `damaged`).
  - `components`: `minecraft:physics`, `minecraft:collision_box`, `minecraft:health`, `minecraft:movement`, `minecraft:navigation.walk`, `minecraft:movement.basic`, `minecraft:jump.static`.
- **RP (`RP/entity/<name>.entity.json`, `format_version: "1.10.0"`):**
  - `materials.default`: `"entity_alphatest"` (required by `controller.render.default`).
  - `geometry.default`: `"geometry.<name>"` matching `RP/models/entity/<name>.geo.json`.
  - `textures.default`: `"textures/entity/<name>"` (no extension).
  - `render_controllers`: `["controller.render.default"]`.
  - `animations` + `scripts.animate`: wire `main` to `controller.animation.<name>.main`.

## Animation Controllers (`RP/animation_controllers/*.animation_controllers.json`)
- `format_version: "1.10.0"`, `initial_state: "idle"`.
- Transitions use Molang: `q.modified_move_speed > 0.1`, `q.is_on_ground`, `q.all_animations_finished`, and `q.property('ns:state') == 'attack'`.

## PBR Texture Sets (`RP/textures/entity/<name>.texture_set.json`)
- `format_version: "1.21.30"` with `minecraft:texture_set`:
  - `color`: `"<name>"` (RGBA albedo, no flat solid fills)
  - `metalness_emissive_roughness_subsurface`: `"<name>_mers"` (R=metalness, G=emissive, B=roughness, A=subsurface)

## Spawn Rules (`BP/spawn_rules/<name>.json`)
- `format_version: "1.8.0"`, `minecraft:spawn_rules` with `population_control`, `conditions` (`minecraft:spawns_on_surface`, `minecraft:brightness_filter`, `minecraft:biome_filter`, `minecraft:weight`).

## Scripting API (`@minecraft/server`)
- Declare script module in `BP/manifest.json` (`type: "script"`, `language: "javascript"`, `entry: "scripts/main.js"`) and dependency `@minecraft/server`.
- Use `world.afterEvents` / `system.runInterval` and `ActionFormData` from `@minecraft/server-ui` for in-game manuals and telemetry (`FORGE_TEL {json}`).
