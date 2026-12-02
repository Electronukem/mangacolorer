"""High-quality mode: FLUX.2 [klein] 4B (Apache-2.0) instruction-based image editing.

Fitting a 4B transformer + 4B Qwen3 text encoder into an 8 GB laptop GPU:
  * transformer weights are *stored* in fp8 and upcast to bf16 one layer at a time while
    computing (diffusers layerwise casting) -> ~4 GB resident instead of 7.75 GB
  * the text encoder only runs when the prompt changes; its layers are streamed from system
    RAM to the GPU (group offload), and the resulting prompt embeddings are cached
  * Klein is step-distilled: 4 steps, no classifier-free guidance
The model repaints a ~1 MP copy of the page; colors are then transferred onto the full-res
original (pipeline.transfer_color) so line art and lettering stay exactly as drawn.
"""
from __future__ import annotations

import gc
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

from .pipeline import MODELS, transfer_color

KLEIN_DIR = MODELS / "flux2-klein-4b"

BASE_PROMPT = (
    "Colorize this black-and-white manga page into a fully colored anime-style page. "
    "Keep every line, panel border, speech bubble, sound effect and piece of text exactly as it is; "
    "only add color. Use clean, vibrant, natural colors with soft cel shading, realistic skin tones, "
    "and consistent colors for each character's hair, eyes and clothes. Speech bubbles stay white."
)
# Measured: with a plain "use image 2 as color reference" prompt, a busy reference page can bleed its
# content into a sparse page (structure correlation 0.90 -> 0.42). This wording reduces that (-> 0.54)
# but does not eliminate it, so page-to-page anchoring is opt-in and marked experimental in the UI.
REF_PROMPT = (
    " The second image is ONLY a color palette reference from another page: reuse its colors for matching "
    "characters, hair, eyes, clothing and objects, but never copy, paste or blend any of its shapes, people, "
    "objects or background into this page. The output must contain only the content of the first image."
)


def is_available() -> bool:
    return (KLEIN_DIR / "model_index.json").exists() and (KLEIN_DIR / "transformer").is_dir()


@dataclass
class HQSettings:
    hint: str = ""            # free-text color hints, e.g. "the girl has pink hair and a blue school uniform"
    megapixels: float = 0.8   # working resolution of the diffusion model (0.5 - 1.0); 0.8 fits an 8 GB GPU with headroom
    steps: int = 4
    seed: int = 0
    keep_lines: bool = True


class HQColorizer:
    def __init__(self, device: str = "cuda", low_vram: bool = True):
        from diffusers import Flux2KleinPipeline

        if not is_available():
            raise RuntimeError(f"FLUX.2 klein weights not found in {KLEIN_DIR}. Run: setup.bat (or download_models.py --hq)")
        self.device = torch.device(device)
        self._lock = threading.Lock()
        self._prompt_cache: dict[str, torch.Tensor] = {}

        pipe = Flux2KleinPipeline.from_pretrained(KLEIN_DIR, dtype=torch.bfloat16)
        pipe.set_progress_bar_config(disable=True)
        # Inference only. Without this, any call made with autograd enabled would keep every streamed-in
        # text-encoder layer alive on the GPU (autograd holds the weights), filling VRAM.
        for m in (pipe.transformer, pipe.text_encoder, pipe.vae):
            m.requires_grad_(False)
        from diffusers.hooks import apply_group_offloading
        cpu = torch.device("cpu")
        # Transformer: fp8 storage, bf16 compute.
        pipe.transformer.enable_layerwise_casting(storage_dtype=torch.float8_e4m3fn, compute_dtype=torch.bfloat16)
        if low_vram:
            # Shares the GPU with other models (e.g. the translator): keep the 3.9 GB of weights in system RAM
            # and stream each transformer block to the GPU just before it runs.
            # low_cpu_mem_usage: pin each block on the fly. Pinning all 3.9 GB up front (on top of the text
            # encoder's 8 GB) exceeds what Windows lets a process page-lock and fails with "out of memory".
            apply_group_offloading(pipe.transformer, onload_device=self.device, offload_device=cpu,
                                   offload_type="block_level", num_blocks_per_group=1, use_stream=True,
                                   low_cpu_mem_usage=True)
        else:
            pipe.transformer.to(self.device)  # resident: fastest
        pipe.vae.to(self.device)
        pipe.vae.enable_tiling()  # decode in tiles: ~0.5 GB less peak VRAM, and a bit faster here
        # Text encoder: stays in system RAM, streamed to the GPU block by block when used.
        # (leaf level: Qwen3's decoder layers are nested, so block-level offload would onload all 8 GB at once
        #  and Windows would silently spill VRAM into system RAM, making everything ~10x slower)
        # low_vram: other GPU processes (the translator) also page-lock memory, so pin on the fly here too.
        apply_group_offloading(pipe.text_encoder, onload_device=self.device, offload_device=cpu,
                               offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=low_vram)
        self.pipe = pipe

    # -------------------------------------------------------------- helpers
    @torch.inference_mode()
    def _embeds(self, prompt: str) -> torch.Tensor:
        if prompt not in self._prompt_cache:
            emb, _ = self.pipe.encode_prompt(prompt=prompt, device=self.device, num_images_per_prompt=1)
            if len(self._prompt_cache) > 16:
                self._prompt_cache.clear()
            self._prompt_cache[prompt] = emb.detach()
            torch.cuda.empty_cache()  # hand the text encoder's scratch memory back before denoising
        return self._prompt_cache[prompt]

    @staticmethod
    def _fit(img: Image.Image, megapixels: float) -> Image.Image:
        w, h = img.size
        scale = min(1.0, (megapixels * 1024 * 1024 / (w * h)) ** 0.5)
        nw, nh = max(16, int(w * scale) // 16 * 16), max(16, int(h * scale) // 16 * 16)
        return img.resize((nw, nh), Image.LANCZOS)

    # -------------------------------------------------------------- public
    @torch.inference_mode()
    def colorize(self, image: np.ndarray, s: HQSettings | None = None,
                 reference: np.ndarray | None = None) -> np.ndarray:
        """image: HxW(x3) uint8 RGB page. reference: optional colored image to match colors to."""
        s = s or HQSettings()
        if image.ndim == 3 and image.shape[2] == 4:
            image = image[..., :3]
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        H, W = gray.shape

        page = self._fit(Image.fromarray(gray).convert("RGB"), s.megapixels)
        images = [page]
        prompt = BASE_PROMPT
        if reference is not None:
            # keep the reference small: it costs attention tokens on every step
            images.append(self._fit(Image.fromarray(reference[..., :3]).convert("RGB"), 0.4))
            prompt += REF_PROMPT
        if s.hint.strip():
            prompt += " Color notes: " + s.hint.strip()

        with self._lock:
            emb = self._embeds(prompt)
            out = self.pipe(
                image=images, prompt_embeds=emb,
                height=page.height, width=page.width,
                num_inference_steps=int(s.steps), guidance_scale=1.0,
                generator=torch.Generator(device=self.device).manual_seed(int(s.seed)),
            ).images[0]
        color = np.asarray(out.convert("RGB"), dtype=np.float32) / 255.0

        if s.keep_lines:
            rgb = transfer_color(gray.astype(np.float32) / 255.0, color)
        else:
            rgb = cv2.resize(color, (W, H), interpolation=cv2.INTER_LANCZOS4)
        return (rgb * 255.0 + 0.5).clip(0, 255).astype(np.uint8)

    def unload(self):
        self.pipe = None
        self._prompt_cache.clear()
        gc.collect()
        torch.cuda.empty_cache()
