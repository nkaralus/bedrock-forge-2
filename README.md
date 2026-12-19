# bedrock-forge-2

> **Read [`SOP.md`](SOP.md) first.** It is the authoritative workflow, quality standard, verification loop and list of things we never do. `forge_guide` and `forge_status` serve it to every client.

Lean, deterministic MCP workbench for Minecraft Bedrock authoring. Eight core tools plus `forge_guide` and `studio_build` (ten, the cap), no legacy code: contracts come from
approved RAG 2 patterns (`forge_find_pattern`), never from copying `bedrock-forge-mcp`.

Every tool runs `MuleValidator -> GI_1..GI_3 (+PathGuard) -> Handler -> Verify -> Commit/Rollback` on `10.2.2.0/24`
(nodes `%ProjectRoot %RigRenderer %VisualGate %PackExporter %PatternIndex %EnvProbe`).

| Tool | Purpose |
|---|---|
| `forge_status` | resolved paths, projects, vision and RAG 2 health (read-only) |
| `forge_find_pattern` | search approved patterns, bus rules, tool contracts, paths, repo catalog |
| `project_init` | BP/RP manifests with fresh random UUIDs (minted once, persisted) |
| `model_validate` | bounds, UV, floating parts, detail standard |
| `render_rig_views` | SoM 2x2 sheet; records the render gate for the exact model version |
| `visual_gate_check` | deterministic render, surface-law, and texture-set gate; records the visual gate |
| `export_model` | write to `RP/models/entity/`; needs the render gate |
| `studio_build` | parametric rigs, motion points, patches, organic mesh, triangulation, relax-and-snap, spatial audit, `.geo.json` compile (see `docs/studio_build.md`) |
| `package_pack` | `.mcaddon`; needs the visual gate for every exported model, fence-audited |

Gates are keyed by a model fingerprint: editing a model after a gate invalidates it. `minecraft:player` identifiers and
`player` entity files are fenced everywhere. `visual_gate_check` runs deterministically without requiring `FORGE2_EYES_URL`.

## Setup
    python -m venv .venv && .venv/Scripts/pip install -e ../mule-protocol -e ../engine-telemetry-bus -e ".[dev]"
    .venv/Scripts/pytest

Environment (all optional): `FORGE2_HOME`, `FORGE2_PROJECTS`, `FORGE2_COM_MOJANG`, `FORGE2_REPOS_BASE`,
`FORGE2_EYES_URL` (default `http://127.0.0.1:8081`), `FORGE2_RAG2_URL` (default `http://127.0.0.1:8768`).

## Plan
See `ROADMAP.md` (Phases 0-3: extraction, in-house 3D/texture studio, local-AI supervisor and visual gates, in-game telemetry) and `EXTRACTION_PLAN.md` (what moves from `bedrock-forge-mcp`, what stays behind).

## Shipped Studio Capabilities
Held-pose & turntable rendering (`render_rig_views`), deterministic PBR & MERS painting (`paint_pbr`), rotated-cube `validate`/`render` parity, `41` `studio_build` ops (`10/10` MCP tool cap), preflight `API_MIN_ENGINE` & `1.26+` lints, and `ContentLog` telemetry ingestion (`scripts/ingest_live_telemetry.py`, `scripts/verify_content_log.py`). Live `deploy-and-watch` auto-reload remains opt-in.

## `forge_guide` (Local AI Supervisor)
Call `forge_guide(task, repo_path="", error_context="", model_role="coder")` at the start of non-trivial tasks or after a gate/test failure to get a RAG 2-grounded execution plan from the local `Qwen` / `DeepSeek` worker with automatic `0 MB` VRAM teardown.
