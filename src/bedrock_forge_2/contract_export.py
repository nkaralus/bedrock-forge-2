"""Generate schemas/, schemas/grammars/ and docs/TOOL_CONTRACTS.md from contracts.py (the single source of truth)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from . import contracts as C, grammar


def _dump(doc: Any) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=True) + "\n"


def artifacts() -> Dict[str, str]:
    """relative path -> file text, deterministic."""
    out: Dict[str, str] = {}
    index: Dict[str, List[str]] = {"tools": [], "studio_ops": [], "local_models": []}
    for c in C.all_contracts():
        folder = "tools" if c.kind == "tool" else "studio_ops"
        out[f"schemas/{folder}/{c.name}.schema.json"] = _dump(C.contract_document(c))
        index[folder].append(c.name)
        root = c.step_schema() if c.kind == "op" else c.inputs
        out[f"schemas/grammars/{c.name}.gbnf"] = grammar.schema_to_gbnf(root)
    for name, schema in C.LOCAL_MODEL_SCHEMAS.items():
        out[f"schemas/local_models/{name}.schema.json"] = _dump({"$schema": C.SCHEMA_URI, "$id": f"bedrock-forge-2/local_models/{name}", **schema})
        out[f"schemas/grammars/{name}.gbnf"] = grammar.schema_to_gbnf(schema)
        index["local_models"].append(name)
    out["schemas/INDEX.json"] = _dump({k: sorted(v) for k, v in index.items()})
    out["docs/TOOL_CONTRACTS.md"] = render_markdown()
    return out


def write_all(root: Path) -> List[str]:
    written = []
    for rel, text in artifacts().items():
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.is_file() or p.read_bytes() != text.encode("utf-8"):
            p.write_bytes(text.encode("utf-8"))
            written.append(rel)
    return written


def stale(root: Path) -> List[str]:
    """Files that are missing or differ from what the registry generates."""
    return [rel for rel, text in artifacts().items()
            if not (Path(root) / rel).is_file() or (Path(root) / rel).read_bytes() != text.encode("utf-8")]


# ---------------------------------------------------------------- markdown

def _type(s: Dict[str, Any]) -> str:
    if "const" in s:
        return f"`{s['const']}`"
    if "enum" in s:
        return " \\| ".join(f"`{v}`" for v in s["enum"])
    alts = s.get("oneOf") or s.get("anyOf")
    if alts:
        typed = [a for a in alts if set(a) - {"required"}]
        return " \\| ".join(dict.fromkeys(_type(a) for a in typed)) if typed else "object"
    t = s.get("type", "any")
    if t == "array":
        items = s.get("items", {})
        if items.get("type") in ("number", "integer") and s.get("minItems") == s.get("maxItems") == 3:
            return "vec3 `[x, y, z]`" if items.get("type") == "number" else "int3"
        n = f"{s.get('minItems', 0)}..{s.get('maxItems', '*')}"
        return f"array[{_type(items)}] ({n})"
    if t == "object":
        extra = s.get("additionalProperties")
        if not s.get("properties") and isinstance(extra, dict):
            return f"map<string, {_type(extra)}>"
        return "object"
    if t == "string" and "pattern" in s:
        return f"string `{s['pattern']}`"
    return str(t)


def _bounds(s: Dict[str, Any]) -> str:
    bits = []
    for k, lab in (("minimum", ">="), ("exclusiveMinimum", ">"), ("maximum", "<="), ("maxLength", "len <="), ("minLength", "len >=")):
        if k in s:
            bits.append(f"{lab} {s[k]}")
    return ", ".join(bits)


def _param_table(schema: Dict[str, Any]) -> List[str]:
    props, req = schema.get("properties", {}), set(schema.get("required", []))
    if not props:
        return ["_No parameters._", ""]
    rows = ["| parameter | type | required | default | bounds / notes |", "|---|---|---|---|---|"]
    for k, v in props.items():
        note = " ".join(x for x in (_bounds(v), v.get("description", "")) if x).replace("|", "\\|").replace("\n", " ")
        default = json.dumps(v["default"]) if "default" in v else ""
        rows.append(f"| `{k}` | {_type(v)} | {'yes' if k in req else ''} | {default} | {note} |")
    any_of = [a["required"] for a in schema.get("anyOf", []) if set(a) == {"required"}]
    if any_of:
        rows.append("")
        rows.append("At least one of: " + ", ".join("`" + "` + `".join(r) + "`" for r in any_of) + ".")
    exact_one = [a["required"] for a in schema.get("oneOf", []) if set(a) == {"required"}]
    if exact_one:
        rows.append("")
        rows.append("Exactly one of: " + ", ".join("`" + "` + `".join(r) + "`" for r in exact_one) + ".")
    return rows + [""]


def _section(c: C.Contract, level: str) -> List[str]:
    title = c.name if c.kind == "tool" else f"studio_build op `{c.name}`"
    lines = [f"{level} {'`' + c.name + '`' if c.kind == 'tool' else title}", "", f"**When:** {c.when}", ""]
    lines += ["**Parameters**" + (" (the `spec` object)" if c.kind == "op" else ""), ""] + _param_table(c.inputs)
    lines += ["**Returns**", "", "| key | type | always present |", "|---|---|---|"]
    req = set(c.outputs.get("required", []))
    for k, v in c.outputs.get("properties", {}).items():
        lines.append(f"| `{k}` | {_type(v)} | {'yes' if k in req else ''} |")
    lines += ["", "**Invariants**", ""] + [f"- {x}" for x in c.invariants]
    lines += ["", "**Failure traps**", ""] + [f"- {x}" for x in c.failure_traps]
    v = c.vram_budget
    lines += ["", f"**VRAM budget:** {v['peak_mb']} MiB peak" + (f" ({', '.join(v['workers'])})" if v["workers"] else " (CPU only)"), ""]
    if c.writes:
        lines += ["**Writes:** " + ", ".join(f"`{w}`" for w in c.writes), ""]
    lines += ["**Example**", "", "```json", json.dumps(c.example_call, indent=2), "```", ""]
    return lines


def render_markdown() -> str:
    lines = ["# Tool contracts", "",
             "Generated from `src/bedrock_forge_2/contracts.py` by `python tools/export_contracts.py`; do not edit by hand.",
             "Machine-readable forms: `schemas/tools/*.schema.json`, `schemas/studio_ops/*.schema.json`, GBNF grammars in "
             "`schemas/grammars/*.gbnf`, and the RAG 2 domain `mcp_tool_contracts` (ids `forge2-tool-<name>`, `forge2-op-<name>`).", "",
             "Conventions: every call passes the `ToolHarness` first (types, required fields, `[x, y, z]` vectors, ASCII project-relative paths, "
             "stage gates), then the Mule bus. Property order in the schemas is the order grammars emit. Numeric bounds are checked by the harness; "
             "grammars constrain shape only.", "",
             "Stage order is enforced: `render_rig_views` -> `visual_gate_check` -> `export_model` -> `package_pack`; paint textures "
             "(`paint_pbr`) before `render_rig_views`.", "", "## Tools", ""]
    lines += ["| tool | when |", "|---|---|"] + [f"| [`{c.name}`](#{c.name}) | {c.when} |" for c in C.TOOLS.values()] + [""]
    for c in C.TOOLS.values():
        lines += _section(c, "###")
    lines += ["## studio_build ops", "", "| op | when |", "|---|---|"]
    lines += [f"| `{c.name}` | {c.when} |" for c in C.OPS.values()] + [""]
    for c in C.OPS.values():
        lines += _section(c, "###")
    lines += ["## Local model outputs", "",
              "Qwen (`studio_steps`) and DeepSeek (`audit_plan`, `loop_plan`) are called with the matching GBNF grammar, so they cannot emit "
              "unknown ops, bad names or malformed JSON. Their output is still re-validated by the harness before anything uses it.", ""]
    return "\n".join(lines).rstrip() + "\n"
