# Art Direction Grimoire (M1-M5 A-Tier / S-Tier Standard)

## M1 & M2 — Silhouette & Sculpt Density
- **Ban single-box hulls/balloons.**
- Require multi-stage V-tapered prows, recessed gunports, exterior hull ribs, stern cabins, and multi-ring chamfered dirigible envelopes with nose/tail cones.
- Airships: `>= 18` sculpted cubes per ship, `<= 48` bones. Creatures/exosuits: `>= 8` sculpted cubes.

## M3 — Structural Attachment
- Require physical rigging struts, iron chains, and mounting brackets overlapping by `>= 0.5px` between hull deck and overhead gasbag (`24-36px` clear rigging bay).
- Zero floating disconnected parts (`gap <= 0.05` blocks).

## M4 & M5 — Pixel-Art UV Density & `1.21.30` PBR
- Require `64x64` or `128x128` multi-island UV atlases (`1px = 1/16 block` density, zero stretched single-color blocks).
- Include weathered plank seams, brass rivets, striped canvas ribs, and high-contrast `*_mers.png` channels:
  - Wood: `roughness ~220`, `metalness ~0`
  - Brass: `metalness ~210`, `roughness ~65`
  - Emissive magma/lanterns/cores: `emissive ~220`

## `pbr_painter.py` Material Presets
- `obsidian_scales`, `belly_scutes`, `dire_fur`, `ruff_mane`, `abyssal_sculk`, `weathered_bone`, `wing_membrane`, `emissive_eye`, `soul_core` — all enforce `>= 30` distinct colors and `<= 10%` single-color dominance.
