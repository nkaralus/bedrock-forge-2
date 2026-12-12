# Bedrock Forge MCP Rules

1. **Tool Schema Clarity:**
   - Every MCP tool must expose explicit parameter names, types, and defaults in its schema (`addon_dir` vs `airship_dir` consistency).
   - Never silently fall back on missing files or invalid schemas—fail loudly with actionable error messages.
2. **Single Source of Truth:**
   - Keep `forge_get_grimoire(role="orchestrator")` and `forge_get_grimoire(role="eyes")` aligned with `.agy/rules/forge.md` and `CLAUDE.md`.
3. **Negative-Case Tests First:**
   - Every spatial/visual/audit tool (`slice_and_clearance_audit`, `residual_invariance_guard`, `contact_graph_audit`, `audit_pack`) must have negative-case tests proving it catches regressions.
4. **Surgical Claude Code Delegation (`claude_code_delegate`):**
   - Use `claude_code_delegate(task, repo_dir, allowed_files, max_turns=8)` when a task requires heavy multi-hunk code or geometry surgery that benefits from Claude Code's editing loop, while enforcing a strict `allowed_files` blast-radius lock.

## Minecraft Java Edition (NeoForge / Fabric 1.21.1)
- Target a Java repo with `forge_get_grimoire(role="java")` and `forge_query_codex(..., target="minecraft_java")` (docs/JAVA_MODDING_CODEX.md).
- Never write `new ResourceLocation(...)`: use `ResourceLocation.fromNamespaceAndPath`. Keep client classes out of common code. Use the 1.21 singular data folders.
- Run `java_audit_mod(repo_dir)` before and `java_gradle_gate(repo_dir, task="build")` after every change; close `PROB-###` only with `forge_resolve_problem` and proof.
- Write only under `src/**`, the gradle files and docs; never `build/`, `run/`, `.gradle/` or the wrapper.
