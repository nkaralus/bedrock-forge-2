# Structure & Block-Vehicle Total-Design Grimoire

Rules of thumb for extraordinary Minecraft structures and block-built vehicles, and the deterministic audit that enforces them:
`forge_audit_structure_vehicle` (`src/bedrock_forge_mcp/structure_audit.py`). Load this with the `orchestrator` grimoire before designing or
reviewing any ship, carrier, mech or base. The numbers are starting values to tune against your own fleet, not laws of physics; every threshold
is a key in `structure_audit.DEFAULTS` and can be overridden through the tool's `config`.

Frame the audit assumes: bow faces **-z**, **+y** is up, the **helm is the origin** (found by id), 1 cell = 1 block, input = `modules`
(`{id, rel, size}`) + `blocks` (`[x, y, z, id, states?]`) exactly as `slice_and_clearance_audit` takes them, or `source_path` to a `*.kit.json`
(or any JSON with a `blocks` list, e.g. the starter skiff's `skiff()["blocks"]`).

## Workflow (what the audit assumes you did)

1. **Brief**: one sentence of role and silhouette; fix L:W:H (corvette/skiff ~4:1:1, frigate ~5:1:1.2, carrier ~6:1.4:1).
2. **Primary massing**: 3-4 flat-colour volumes (hull, superstructure, envelope/engine, one accent). Check at 30 / 60 / 100 blocks.
3. **Skeleton**: keel spine, 3-6 evenly spaced ribs, masts / columns, visible load path (engine -> keel -> ribs -> deck -> superstructure; envelope -> rigging -> ribs).
4. **Secondary relief (1-2 blocks deep)**: ribbing, buttresses, recessed gunports, belt courses. Nothing flush over more than 5x5.
5. **Tertiary storytelling (~10%)**: lanterns, rope, crates, flags, scorch marks, placed where they would be used.
6. **Interior/exterior alignment**: floors line up with windows and gunports; section view before you ship.

## The 9-point checklist and what the audit measures

| # | Rule | Check | Severity |
|---|------|-------|----------|
| 1 | Stepped bow taper | >= 3 distinct hull widths in the bow quarter, monotone, tip <= 40% of beam | error |
| 2 | Sheer / keel curve, directional profile | keel rises >= 1 block toward bow or stern; bow sharper and more stepped than the stern | warning |
| 3 | Readable at 100 blocks | 2x2 morphological opening of the side silhouette loses <= 25%; >= 3 roofline heights; profile fills < 85% of its box | error / warning |
| 4 | <= 3 primary materials, <= 1 emissive | primary = >= 10% of the visible surface; emissive = distinct glow ids (lantern, magma, ...) | error |
| 5 | 60 / 30 / 10 | dominant 48-72%, secondary 18-42%, accent/remainder <= 15% of visible surface (thin blocks count 1) | warning |
| 6 | Anti-boxy-brick | no solid 6x6 flush square on a side or bottom face (decks and sculpted meshes exempt) | error |
| 7 | Detail discipline | detail 10-15% of surface cells (error > 18%, warning < 5%); >= 60% of plain surface has no detail within 1 block; detail clustered (<= 50% isolated, top-3 clusters >= 60%) | error / warning |
| 8 | Propulsion balance | envelope length 55-75% of hull, volume 3-5x hull cells, centre within 1 block of the hull's centre of mass, >= 4 rigging attachments per side (all-parallel is a warning), thrusters mirrored about the hull centre line, 0 floating sub-parts (6-connected flood fill from the helm) | error |
| 9 | Functional decks | 3x3 main corridor over >= 60% of the deck; doors 1x2 with a lintel at y+2 and jambs; helm sightline (2 forward columns empty from eye level up, plus a +-25 degree fan); broadside guns 3-4 blocks apart with 3 clear blocks behind each; hangar >= 5 clear | error (fan: warning) |

Checks with nothing to measure (no doors, no hangar, fewer than 2 guns a side, no envelope, no thrusters) report `applicable: false` /
an `info` finding. They are never a silent pass.

The tool also runs `slice_and_clearance_audit` (layer continuity, helm / seat headroom) and the module-level `contact_graph_audit`
(interpenetration) and folds their findings in with a `slice_and_clearance:` / `contact_graph` check prefix. Module-level *floating* is
deliberately not reported: rigging and ribs are blocks, so connectivity is judged on every cell by the propulsion check.

## Modelling notes (read before trusting a finding)

- **Material of sculpted modules**: `bow_prow_wedge`, `stern_transom` and `hull_plank` carry no material in their ids, so they count as oak
  (`DEFAULT_MODULE_MATERIAL`; `ship_kits.py` builds them from oak planks). Engine cores and balloon modules are excluded from the palette
  and flush checks except as the `envelope` family.
- **Envelope detection**: balloon modules, or the lowest wool component of >= 20 blocks (wool at or above that height is envelope; lower wool is a flag).
- **Rigging attachment** = an unbroken vertical run of chain / rope / pillar / lantern from the hull rail (<= helm y + 1) to within 1 block of the envelope's underside.
  Voxel chains are always vertical, so "non-parallel" can only be satisfied with angled members; until the kits have them the all-parallel warning is expected.
- **Corridor**: a deck column counts when a 3-wide run of floor (at helm y - 1) has 3 empty cells above it. The helm and seat block their own cells, so a station in the
  middle of a narrow deck breaks the corridor: widen the deck or move the station.
- **Eye level** = helm y + 1.62; fences and walls (1.5 high) do not block the eye row.
- The audit is geometry only. It cannot judge taste, colour harmony or whether detail is *meaningful*; use `forge_dispatch_eyes` with the preview sheet for that.

## Workflow with the other tools

1. Build or edit the kit (`forge_build_deployable_kit`), then `forge_audit_structure_vehicle(source_path=".../<class>.kit.json")`.
2. Fix errors first (they are engineering or hard-rule violations), then warnings; re-run until `errors == 0`.
3. Visual pass: `render_rig_views` / `visual_gate_check`, then Gemma via `forge_dispatch_eyes`.
4. Before a targeted edit, `residual_invariance_guard` snapshot, so the fix does not disturb the rest.

## Config keys (override via `config`)

`bow_quarter, min_bow_steps, max_tip_ratio, min_sheer_rise, open_loss_max, min_roof_heights, max_side_fill, primary_share, max_primary, max_emissive,
dominant_range, second_range, accent_max, flush_max_square, detail_range, detail_hard_max, detail_hard_min, calm_min, isolated_max, top3_min,
env_len_range, env_vol_range, max_offset, min_rigging_per_side, corridor_width, corridor_height, corridor_cover, helm_forward, helm_fan_deg,
helm_fan_min_dist, gun_spacing, gun_behind, hangar_height, hangar_cells` (extra `[[x, y, z], ...]` floor cells that form a hangar).
