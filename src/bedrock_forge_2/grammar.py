"""JSON Schema (the subset contracts.py uses) -> llama.cpp GBNF, plus a small recognizer so tests can prove a grammar
accepts valid calls and rejects invalid ones without a model. Grammars constrain SHAPE (keys, enums, arity, patterns);
numeric bounds are enforced afterwards by the harness (GBNF cannot express them)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

PRIMS = r'''ws ::= [ \n]{0,4}
string ::= "\"" ([^"\\\x7F\x00-\x1F] | "\\" (["\\bfnrt] | "u" [0-9a-fA-F]{4}))* "\"" ws
number ::= ("-"? ([0-9] | [1-9] [0-9]{0,15})) ("." [0-9]{1,16})? ([eE] [-+]? [0-9]{1,3})? ws
integer ::= ("-"? ([0-9] | [1-9] [0-9]{0,15})) ws
boolean ::= ("true" | "false") ws
null ::= "null" ws
value ::= object | array | string | number | boolean | null
object ::= "{" ws (string ":" ws value ("," ws string ":" ws value)*)? "}" ws
array ::= "[" ws (value ("," ws value)*)? "]" ws'''
_BUILTIN = {"ws", "string", "number", "integer", "boolean", "null", "value", "object", "array"}


class GrammarError(ValueError):
    pass


def _lit(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _json_lit(v: Any) -> str:
    import json
    return _lit(json.dumps(v, ensure_ascii=True)) + " ws"


_PAT_TOKEN = re.compile(r"(\[(?:\\.|[^\]\\])+\]|\\.|.)(\{\d+(?:,\d+)?\}|[+*?])?")


def _regex_to_gbnf(pattern: str) -> str:
    """Anchored simple regexes: sequences of [classes] / literals with {m,n} + * ? quantifiers."""
    if not (pattern.startswith("^") and pattern.endswith("$")):
        raise GrammarError(f"pattern must be anchored ^...$: {pattern!r}")
    body, out, pos = pattern[1:-1], [], 0
    while pos < len(body):
        m = _PAT_TOKEN.match(body, pos)
        if not m:
            raise GrammarError(f"unsupported pattern {pattern!r}")
        atom, q = m.group(1), m.group(2) or ""
        if atom.startswith("["):
            cls = atom
        elif atom.startswith("\\"):
            cls = _lit(atom[1:]) if atom[1] not in "dws" else {"d": "[0-9]", "w": "[A-Za-z0-9_]", "s": "[ ]"}[atom[1]]
        elif atom == ".":
            raise GrammarError("'.' is not allowed in patterns")
        else:
            cls = _lit(atom)
        out.append(cls + q)
        pos = m.end()
    return " ".join(out)


class _Builder:
    def __init__(self, root_schema: Dict[str, Any]):
        self.defs = root_schema.get("$defs", {})
        self.rules: Dict[str, str] = {}
        self.by_body: Dict[str, str] = {}
        self.n = 0

    def add(self, body: str) -> str:
        if body in _BUILTIN:
            return body
        if body in self.by_body:
            return self.by_body[body]
        self.n += 1
        name = f"r{self.n}"
        self.rules[name] = body
        self.by_body[body] = name
        return name

    def ref(self, node: Dict[str, Any]) -> Dict[str, Any]:
        while "$ref" in node:
            node = self.defs[node["$ref"].split("/")[-1]]
        return node

    def build(self, node: Dict[str, Any]) -> str:
        """Return the name (or builtin) of a rule matching `node`, trailing whitespace included."""
        node = self.ref(node)
        if not node:
            return "value"
        if "const" in node:
            return self.add(_json_lit(node["const"]))
        if "enum" in node:
            return self.add(" | ".join(_json_lit(v) for v in node["enum"]))
        alts = node.get("oneOf") or node.get("anyOf")
        if alts:
            typed = [a for a in alts if set(a) - {"required", "description"}]
            if typed:   # required-only alternatives are enforced by the harness, not the grammar
                names = [self.build(a) for a in typed]
                return names[0] if len(names) == 1 else self.add(" | ".join(dict.fromkeys(names)))
        t = node.get("type")
        if isinstance(t, list):
            return self.add(" | ".join(dict.fromkeys(self.build({**node, "type": x}) for x in t)))
        if t == "string":
            if "pattern" in node:
                return self.add('"\\"" ' + _regex_to_gbnf(node["pattern"]) + ' "\\"" ws')
            return "string"
        if t in ("number", "integer", "boolean", "null"):
            return t
        if t == "array":
            return self._array(node)
        if t == "object":
            return self._object(node)
        raise GrammarError(f"unsupported schema node: {node}")

    def _array(self, node: Dict[str, Any]) -> str:
        item = self.build(node.get("items", {}))
        lo, hi = int(node.get("minItems", 0)), node.get("maxItems")
        if hi is not None and int(hi) == 0:
            return self.add('"[" ws "]" ws')
        rep_lo = max(lo - 1, 0)
        rep = f"{{{rep_lo},{int(hi) - 1}}}" if hi is not None else (f"{{{rep_lo},}}" if rep_lo else "*")
        if hi is not None and int(hi) - 1 == rep_lo and rep_lo == 0:
            rep = ""
        elif hi is not None and rep_lo == int(hi) - 1:
            rep = f"{{{rep_lo}}}"
        core = f'{item} ("," ws {item}){rep}' if rep else item
        body = f'"[" ws {core} "]" ws' if lo >= 1 else f'"[" ws ({core})? "]" ws'
        return self.add(body)

    def _object(self, node: Dict[str, Any]) -> str:
        props: Dict[str, Any] = node.get("properties", {})
        if not props:
            extra = node.get("additionalProperties", True)
            if isinstance(extra, dict):
                v = self.build(extra)
                pair = f'string ":" ws {v}'
                return self.add(f'"{{" ws ({pair} ("," ws {pair})*)? "}}" ws')
            return "object"
        req = set(node.get("required", []))
        parts = {k: self.add(_lit(f'"{k}"') + ' ws ":" ws ' + self.build(v)) for k, v in props.items()}
        names = list(props)
        required = [k for k in names if k in req]
        optional = [k for k in names if k not in req]
        if required:
            seq = [parts[k] for k in required[:1]] + [f'"," ws {parts[k]}' for k in required[1:]]
            seq += [f'("," ws {parts[k]})?' for k in optional]
            body = " ".join(seq)
        else:
            alts = []
            for i, k in enumerate(optional):
                alts.append(" ".join([parts[k]] + [f'("," ws {parts[j]})?' for j in optional[i + 1:]]))
            body = "(" + " | ".join(alts) + ")?"
        return self.add(f'"{{" ws {body} "}}" ws')


def schema_to_gbnf(schema: Dict[str, Any]) -> str:
    b = _Builder(schema)
    root = b.build(schema)
    lines = [f"root ::= {root}"] + [f"{k} ::= {v}" for k, v in b.rules.items()] + [PRIMS]
    return "\n".join(lines) + "\n"


def _op_matches(alt: Dict[str, Any], value: Dict[str, Any]) -> bool:
    op = alt.get("properties", {}).get("op", {})
    allowed = [op["const"]] if "const" in op else op.get("enum", [])
    return value.get("op") in allowed


def order_like(schema: Dict[str, Any], value: Any) -> Any:
    """Re-order object keys to the schema's property order, the only order its grammar accepts."""
    alts = schema.get("oneOf") or schema.get("anyOf") or []
    if alts and isinstance(value, dict):
        schema = next((a for a in alts if _op_matches(a, value)), schema)
    if isinstance(value, dict):
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties")
        keys = [k for k in props if k in value] + [k for k in value if k not in props]
        return {k: order_like(props.get(k) or (extra if isinstance(extra, dict) else {}), value[k]) for k in keys}
    if isinstance(value, list):
        return [order_like(schema.get("items", {}), v) for v in value]
    return value


# ---------------------------------------------------------------- recognizer (tests, self-check)

_TOK = re.compile(r'\s*(::=|"(?:\\.|[^"\\])*"|\[(?:\\.|[^\]\\])*\]|\{\d+(?:,\d*)?\}|[()|*+?]|[A-Za-z][A-Za-z0-9-]*)')


def _parse_rules(text: str) -> Dict[str, Any]:
    rules: Dict[str, Any] = {}
    for line in text.strip().splitlines():
        if not line.strip():
            continue
        name, sep, body = line.partition("::=")
        if not sep:
            raise GrammarError(f"bad rule line: {line!r}")
        toks, pos = [], 0
        body = body.strip()
        while pos < len(body):
            m = _TOK.match(body, pos)
            if not m:
                raise GrammarError(f"cannot tokenize near {body[pos:pos + 30]!r} in {name.strip()}")
            toks.append(m.group(1))
            pos = m.end()
        p = _Parser(toks)
        rules[name.strip()] = p.alt()
        if p.i != len(toks):
            raise GrammarError(f"trailing tokens in rule {name.strip()}")
    return rules


class _Parser:
    def __init__(self, toks: List[str]):
        self.t, self.i = toks, 0

    def peek(self) -> Optional[str]:
        return self.t[self.i] if self.i < len(self.t) else None

    def alt(self) -> Any:
        opts = [self.seq()]
        while self.peek() == "|":
            self.i += 1
            opts.append(self.seq())
        return ("alt", opts)

    def seq(self) -> Any:
        items = []
        while self.peek() not in (None, "|", ")"):
            items.append(self.rep())
        return ("seq", items)

    def rep(self) -> Any:
        a = self.atom()
        while self.peek() is not None and (self.peek() in ("*", "+", "?") or self.peek().startswith("{")):  # type: ignore[union-attr]
            q = self.t[self.i]
            self.i += 1
            if q == "*":
                a = ("rep", a, 0, None)
            elif q == "+":
                a = ("rep", a, 1, None)
            elif q == "?":
                a = ("rep", a, 0, 1)
            else:
                lo, _, hi = q[1:-1].partition(",")
                a = ("rep", a, int(lo), (int(hi) if hi else None) if "," in q else int(lo))
        return a

    def atom(self) -> Any:
        t = self.t[self.i]
        self.i += 1
        if t == "(":
            a = self.alt()
            if self.peek() != ")":
                raise GrammarError("missing )")
            self.i += 1
            return a
        if t.startswith('"'):
            return ("lit", bytes(t[1:-1], "ascii").decode("unicode_escape"))
        if t.startswith("["):
            return ("cls", *_parse_class(t))
        return ("ref", t)


def _unesc(s: str, i: int) -> Tuple[str, int]:
    if s[i] != "\\":
        return s[i], i + 1
    c = s[i + 1]
    if c == "x":
        return chr(int(s[i + 2:i + 4], 16)), i + 4
    return {"n": "\n", "t": "\t", "r": "\r"}.get(c, c), i + 2


def _parse_class(tok: str) -> Tuple[bool, List[Tuple[str, str]]]:
    s, i, neg = tok[1:-1], 0, False
    if s.startswith("^"):
        neg, i = True, 1
    ranges = []
    while i < len(s):
        a, i = _unesc(s, i)
        if i + 1 < len(s) and s[i] == "-":
            b, i = _unesc(s, i + 1)
            ranges.append((a, b))
        else:
            ranges.append((a, a))
    return neg, ranges


def accepts(grammar: str, text: str, root: str = "root") -> bool:
    """True when `text` is fully derivable from `root` (set-of-positions recognizer; no backtracking blow-up)."""
    rules = _parse_rules(grammar)
    if root not in rules:
        raise GrammarError(f"no {root!r} rule")
    memo: Dict[Tuple[str, int], Set[int]] = {}

    def run(node: Any, pos: int) -> Set[int]:
        kind = node[0]
        if kind == "alt":
            out: Set[int] = set()
            for o in node[1]:
                out |= run(o, pos)
            return out
        if kind == "seq":
            cur = {pos}
            for it in node[1]:
                nxt: Set[int] = set()
                for p in cur:
                    nxt |= run(it, p)
                cur = nxt
                if not cur:
                    break
            return cur
        if kind == "lit":
            s = node[1]
            return {pos + len(s)} if text.startswith(s, pos) else set()
        if kind == "cls":
            if pos >= len(text):
                return set()
            ch = text[pos]
            hit = any(a <= ch <= b for a, b in node[2])
            return {pos + 1} if hit != node[1] else set()
        if kind == "ref":
            key = (node[1], pos)
            if key not in memo:
                memo[key] = set()          # guards (non-existent) left recursion
                if node[1] not in rules:
                    raise GrammarError(f"undefined rule {node[1]!r}")
                memo[key] = run(rules[node[1]], pos)
            return memo[key]
        if kind == "rep":
            _, inner, lo, hi = node
            cur, out = {pos}, set()
            count = 0
            if lo == 0:
                out |= cur
            while cur and (hi is None or count < hi):
                nxt = set()
                for p in cur:
                    nxt |= {q for q in run(inner, p)}
                count += 1
                if count >= lo:
                    out |= nxt
                if nxt <= cur and count >= lo and hi is None:
                    break
                cur = nxt
                if count > len(text) + 2:
                    break
            return out
        raise GrammarError(f"bad node {node}")
    return len(text) in run(("ref", root), 0)


def check_grammar(grammar: str) -> List[str]:
    """Static problems: unparseable rules, undefined references, missing root."""
    try:
        rules = _parse_rules(grammar)
    except GrammarError as e:
        return [str(e)]
    problems: List[str] = []
    if "root" not in rules:
        problems.append("missing root rule")

    def refs(node: Any) -> Set[str]:
        if node[0] == "ref":
            return {node[1]}
        if node[0] in ("alt",):
            return set().union(*[refs(o) for o in node[1]]) if node[1] else set()
        if node[0] == "seq":
            return set().union(*[refs(o) for o in node[1]]) if node[1] else set()
        if node[0] == "rep":
            return refs(node[1])
        return set()
    for name, body in rules.items():
        for r in refs(body):
            if r not in rules:
                problems.append(f"{name}: undefined rule {r}")
    return problems
