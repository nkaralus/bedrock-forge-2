"""Vision gate client (OpenAI-compatible llama-server, normally Gemma on :8081). Fail closed when it is down."""
from __future__ import annotations

import base64
import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

PROMPT = ("You are a strict Minecraft Bedrock model reviewer. The image is a 2x2 sheet: FRONT, RIGHT, BACK, TOP. "
          "Judge: clean readable silhouette, no floating parts, plausible proportions. "
          "Reply on the first line with exactly PASS or FAIL, then one short reason line.")


STRICT_PROMPT = (
    "You review a Minecraft-style character model. Image 1 is its front view and image 2 a 3/4 view.{tex} "
    "Answer each question with yes or no, one per line, exactly in this format:\n"
    "TEXTURED: do the surfaces show a pattern or picture (not one plain colour)?\n"
    "SHADED: does the surface show light and dark variation, such as weave, grain, edges or highlights?\n"
    "GROUNDED: are all parts attached to the body, with none floating apart?\n"
    "VERDICT: PASS if all three answers are yes, otherwise FAIL\nREASON: one short sentence")
# Articulation (bones, pivots) and floating parts are objective, so quality.precheck decides them in code; the vision
# model only judges what code cannot: whether the surface really looks textured and shaded.
CRITERIA = ("TEXTURED", "SHADED", "GROUNDED")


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


def parse_strict(text: str) -> Verdict:
    """PASS only when all four criteria are 'yes' and VERDICT is PASS; anything missing or unclear is FAIL."""
    fields = {}
    for line in text.splitlines():
        k, sep, v = line.partition(":")
        if sep:
            fields.setdefault(k.strip().upper(), v.strip())
    bad = [c for c in CRITERIA if not fields.get(c, "").lower().startswith("yes")]
    verdict = fields.get("VERDICT", "").upper().rstrip(".")
    reason = fields.get("REASON", "")[:300]
    if bad:
        return Verdict(False, f"failed criteria {bad}: {reason}"[:300])
    if verdict != "PASS":
        return Verdict(False, f"verdict not PASS ({verdict or 'missing'}): {reason}"[:300])
    return Verdict(True, reason)


def strict_images(sheet: Path) -> list:
    """Front (top-left) and 3/4 (bottom-right) quadrants of the 2x2 sheet, upscaled so a small vision model can read them."""
    import io
    from PIL import Image
    with Image.open(sheet) as im:
        im = im.convert("RGB")
        w, h = im.size
        out = []
        for box in ((0, 0, w // 2, h // 2), (w // 2, h // 2, w, h)):
            buf = io.BytesIO()
            im.crop(box).resize((w, h), Image.NEAREST).save(buf, format="PNG")
            out.append(buf.getvalue())
    return out


def http_reviewer(base_url: str, timeout: float = 180.0, strict: bool = True,
                  extra_image: Optional[bytes] = None) -> Reviewer:
    def review(sheet: Path, question: str) -> Verdict:
        pics = strict_images(sheet) if strict else [Path(sheet).read_bytes()]
        content = [{"type": "text", "text": (STRICT_PROMPT.format(tex=" Image 3 is its flat texture map." if extra_image else "") if strict else PROMPT) + chr(10) + question}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b).decode()}} for b in pics]
        if extra_image:
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(extra_image).decode()}})
        body = {"messages": [{"role": "user", "content": content}], "temperature": 0, "max_tokens": 2048,
                "chat_template_kwargs": {"enable_thinking": False}}
        req = urllib.request.Request(f"{base_url}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                choice = json.loads(r.read())["choices"][0]
                text = choice["message"].get("content") or ""
                if not text.strip():
                    return Verdict(False, f"reviewer produced no answer (finish_reason={choice.get('finish_reason')}); failing closed")
                return parse_strict(text) if strict else parse_verdict(text)
        except OSError as e:
            raise EyesOffline(f"vision server unreachable at {base_url}: {e}") from e
    return review
