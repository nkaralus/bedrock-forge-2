"""Optional high-detail image backend for concept art and texture detail (clean-room from the approved RAG 2 card
`HFImageEngine`): an in-process diffusers engine whose generate() is serialised and whose failures all raise EngineError.

Nothing imports torch/diffusers until a generation is requested, so the add-on tooling works without them. The backend
is opt-in (`paint_pbr` spec backend="hf_image"); the procedural painter stays the default and the fallback."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

IMAGE_BACKENDS = ("sdxl", "sd15", "flux")
# Test and alternate-engine injection point: (prompt, width, height, seed, backend) -> PIL.Image or None.
GENERATE: Optional[Callable[..., Any]] = None


class EngineError(RuntimeError):
    pass


class HFImageEngine:
    """Serialised (one image at a time) wrapper around a diffusers pipeline loaded from a local models folder."""

    def __init__(self, models_dir: Path, backend: str = "sdxl", lora: Optional[str] = None,
                 pipeline_factory: Optional[Callable[[Path, str], Any]] = None):
        if backend not in IMAGE_BACKENDS:
            raise EngineError(f"invalid image backend {backend!r}; use one of {list(IMAGE_BACKENDS)}")
        self.models_dir, self.backend, self.lora = Path(models_dir), backend, lora
        self._factory = pipeline_factory
        self._lock = threading.Lock()
        self._pipe: Any = None
        if not self.models_dir.is_dir():
            raise EngineError(f"models folder is not readable: {self.models_dir.name!r}")
        if lora is not None and not (self.models_dir / "lora" / f"{lora}.safetensors").is_file():
            raise EngineError(f"LoRA {lora!r} not found in the models folder")

    def _load(self) -> Any:
        if self._pipe is None:
            if self._factory is not None:
                self._pipe = self._factory(self.models_dir, self.backend)
            else:
                try:
                    import torch  # noqa: F401
                    from diffusers import AutoPipelineForText2Image  # type: ignore
                except ImportError as e:
                    raise EngineError("diffusers and torch are not installed; the hf_image backend is unavailable") from e
                self._pipe = AutoPipelineForText2Image.from_pretrained(str(self.models_dir / self.backend))
        return self._pipe

    def generate(self, prompt: str, width: int = 64, height: int = 64, seed: int = 1) -> Any:
        """One image per call; concurrent callers wait. Returns a PIL image or raises EngineError with the cause."""
        if not prompt or not (8 <= width <= 1024 and 8 <= height <= 1024):
            raise EngineError("prompt must be non-empty and the size within 8..1024 px")
        with self._lock:
            try:
                img = self._load()(prompt=prompt, width=width, height=height, seed=seed)
            except EngineError:
                raise
            except Exception as e:  # noqa: BLE001 - one error type, message keeps the cause
                raise EngineError(f"image generation error: {type(e).__name__}: {str(e)[:160]}") from e
        if img is None:
            raise EngineError("the pipeline returned no image")
        return img

    def release(self) -> None:
        self._pipe = None
        free_gpu()


def free_gpu() -> None:
    """Return the GPU to its baseline after an image generation: drop Python garbage, then the CUDA cache when torch is loaded."""
    import gc
    import sys
    gc.collect()
    torch = sys.modules.get("torch")   # never import torch just to clean up
    if torch is not None and getattr(torch, "cuda", None) is not None:
        try:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:  # noqa: BLE001 - cleanup must never mask the real result
            pass


def generate_concept_image(prompt: str, width: int, height: int, seed: int, backend: str = "sdxl", models_dir: Optional[Path] = None) -> Any:
    """Concept-art entry: one image, and the GPU is released in finally: whatever happens (VRAM delta back to 0)."""
    try:
        return generate_detail(prompt, width, height, seed, backend, models_dir)
    finally:
        free_gpu()


def generate_detail(prompt: str, width: int, height: int, seed: int, backend: str = "sdxl", models_dir: Optional[Path] = None) -> Any:
    """Entry used by paint_pbr. Uses the injected GENERATE when set, otherwise a real HFImageEngine."""
    if backend not in IMAGE_BACKENDS:
        raise EngineError(f"invalid image backend {backend!r}; use one of {list(IMAGE_BACKENDS)}")
    if GENERATE is not None:
        img = GENERATE(prompt, width, height, seed, backend)
        if img is None:
            raise EngineError("the pipeline returned no image")
        return img
    if models_dir is None and os.environ.get("FORGE2_IMAGE_MODELS"):
        models_dir = Path(os.environ["FORGE2_IMAGE_MODELS"])
    if models_dir is None:
        raise EngineError("no image models folder configured (set FORGE2_IMAGE_MODELS)")
    eng = HFImageEngine(models_dir, backend)
    try:
        return eng.generate(prompt, width, height, seed)
    finally:
        eng.release()
