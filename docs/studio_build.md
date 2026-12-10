# studio_build(op, spec, project)

The 10th and last MCP tool. All capability growth in the in-house studio ships as `op` modes, never as new tools.
Every call runs `MuleValidator -> GI_1..GI_3 (+PathGuard) -> Handler -> Verify -> Commit/Rollback` on `%StudioBuilder`
(10.2.2.0/24). Handlers are pure and return a plan; files are written only in commit and restored on failure.

Files (all inside the project): `src/rigs/<name>.rig.json`, `src/rigs/<name>.mesh.json`, `src/models/<name>.geo.json`.
Coordinates are Bedrock model-space pixels: +X east, +Y up, +Z south; a model's FRONT faces -Z.

| op | spec | result |
|---|---|---|
| `create_rig` | `{name, template: biped\|quadruped\|hull, params?}` or `{name, parts:[{id,parent,min,size,pivot?,rotation?,subdivide?,inflate?,mirror_of?}], overwrite?}` | writes the rig; reports contact connectivity. Raw `cubes` are refused. |
| `place_motion_points` | `{rig, points?:[{name,bone,position,axis?,min_deg?,max_deg?,kind?}], auto=true, refine_radius=2}` | a hinge joint per parented part plus explicit points; each is refined onto its bone and clamped into the rig bounds |
| `patch_rig` | `{rig, ops, expected_revision?, tolerance?}` ops: JSON `add/replace/remove/test` on the rig document, plus `translate{ids,delta}`, `mirror{ids,axis,about,suffix}`, `update_part{id,set}` | atomic: any failure writes nothing. A residual-invariance check proves nothing outside the edited parts changed. `expected_revision` rejects stale edits. |
| `build_organic_mesh` | `{rig, cell?, sigma?, level=0.5, detail_level=0..3}` | Gaussian field -> surface nets -> Taubin smoothing; must be watertight (Euler checked). Sets `mesh_mode=organic`. |
| `triangulate_rig` | `{keypoints:{name:{front\|right\|top:[u,v,visibility]}}, bounds?, priors?, rig?, apply?, bones?, kinds?}` | visibility-weighted 3D points; unobserved axes use priors, otherwise the point is unresolved. `apply` stores them as motion points. |
| `relax_and_snap_rig` | `{rig, method: mtv\|xpbd, clip_tol, gap_tol, ground_max, iterations<=200}` | removes interpenetration between unrelated parts, closes small parent gaps, snaps to y=0; reports convergence |
| `audit_spatial` | `{rig, gap_threshold?, overlap_tolerance?, allow_overlap?, roots?, kinematic=true, poses?, limits?, joint_tolerance?, baseline?, modified?}` | read-only: contact graph + kinematic audit of the compiled geometry + optional residual check against a baseline rig |
| `compile_geo` | `{rig, out?, kind: entity\|block, identifier?, max_cubes?}` | deterministic `.geo.json` with non-overlapping packed box-UVs; refuses to write if `geometry.validate` or the kinematic audit fails |

After `compile_geo`: `model_validate -> render_rig_views -> visual_gate_check -> export_model -> package_pack`.
Ledger order is unchanged; editing the model after a gate invalidates it.

Out of scope for this tool version (tracked in ROADMAP.md): entities/components/triggers, animation compilation
(1.6), texture/PBR (1.7), Gemma-assisted keypoint extraction, slice/clearance audit, deployable-kit macros.
