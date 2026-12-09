"""Vision gate client (OpenAI-compatible llama-server, normally Gemma on :8081). Fail closed when it is down."""
from __future__ import annotations

import base64
import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PROMPT = ("You are a strict Minecraft Bedrock model reviewer. The image is a 2x2 sheet: FRONT, RIGHT, BACK, TOP. "
          "Judge: clean readable silhouette, no floating parts, plausible proportions. "
          "Reply on the first line with exactly PASS or FAIL, then one short reason line.")


class EyesOffline(RuntimeError):
    pass


@dataclass
class Verdict:
    passed: bool
    reason: str


Reviewer = Callable[[Path, str], Verdict]


def parse_verdict(text: str) -> Verdict:
    first, _, rest = text.strip().partition("\n")
    word = first.strip().upper().rstrip(".:")
    if word not in ("PASS", "FAIL"):
        return Verdict(False, f"unparseable reviewer reply (treated as FAIL): {text.strip()[:120]}")
    return Verdict(word == "PASS", rest.strip()[:300])


def http_reviewer(base_url: str, timeout: float = 180.0) -> Reviewer:
    def review(sheet: Path, question: str) -> Verdict:
        img = base64.b64encode(Path(sheet).read_bytes()).decode()
        body = {"messages": [{"role": "user", "content": [
                    {"type": "text", "text": f"{PROMPT}\n{question}"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]}],
                "temperature": 0, "max_tokens": 120}
        req = urllib.request.Request(f"{base_url}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return parse_verdict(json.loads(r.read())["choices"][0]["message"]["content"])
        except OSError as e:
            raise EyesOffline(f"vision server unreachable at {base_url}: {e}") from e
    return review
