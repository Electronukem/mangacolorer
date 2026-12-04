"""High-quality mode: FLUX.2 [klein] 4B (Apache-2.0) instruction-based image editing.

Fitting a 4B transformer + 4B Qwen3 text encoder into an 8 GB laptop GPU. Transformer modes:
  * "nf4"    4-bit NF4 weights (bitsandbytes), ~2.5 GB, kept on the GPU
  * "fp8"    fp8 weights upcast to bf16 per layer while computing, ~3.9 GB, kept on the GPU
  * "stream" fp8 weights kept in system RAM and streamed to the GPU block by block (~1.5 GB VRAM, slowest)
The text encoder is only needed when the prompt changes: prompt embeddings are cached on disk, so it is
loaded (streamed from system RAM, never resident) only for a prompt that has never been seen.
Klein is step-distilled: 4 steps, no classifier-free guidance.
The model repaints a ~1 MP copy of the page; colors are then transferred onto the full-res
original (pipeline.transfer_color) so line art and lettering stay exactly as drawn.
"""
from __future__ import annotations

import gc
import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

from .pipeline import MODELS, transfer_color

KLEIN_DIR = MODELS / "flux2-klein-4b"
NF4_DIR = MODELS / "flux2-klein-4b-nf4"          # pre-quantized transformer, written on first nf4 load
EMBED_DIR = MODELS / "hq-prompt-cache"           # prompt embeddings, so the 8 GB text encoder rarely loads
MODES = ("nf4", "fp8", "stream")
NF4_NEEDS_GB = 5.3  # free GPU memory "auto" wants before choosing nf4 (measured peak ~4.7 GB at 0.8 MP + margin)


class Cancelled(Exception):
    """colorize() was cancelled through its `cancel` event."""


def pick_mode() -> str:
    """nf4 when it fits in the GPU memory that is free right now, else stream (slower, ~1.5 GB).
    Windows would otherwise silently spill into system RAM and everything would get ~10x slower."""
    torch.cuda.empty_cache()
    free, _ = torch.cuda.mem_get_info()
    return "nf4" if free / 2**30 >= NF4_NEEDS_GB else "stream"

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
    cond_megapixels: float | None = None  # resolution of the page copy the model looks at (None: same as output)
    seed: int = 0
    keep_lines: bool = True


class HQColorizer:
    def __init__(self, device: str = "cuda", mode: str = "auto", low_vram: bool | None = None,
                 attention: str = "cudnn"):
        t0 = time.time()
        from diffusers import Flux2KleinPipeline

        if not is_available():
            raise RuntimeError(f"FLUX.2 klein weights not found in {KLEIN_DIR}. Run: setup.bat (or download_models.py --hq)")
        if low_vram is not None:  # old interface
            mode = "stream" if low_vram else "fp8"
        if mode == "auto":
            mode = pick_mode()
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode = mode
        self.attention = attention  # "cudnn": ~2x faster attention than PyTorch's default pick on Windows
        self.device = torch.device(device)
        self._lock = threading.Lock()
        self._prompt_cache: dict[str, torch.Tensor] = {}

        transformer = self._load_nf4() if mode == "nf4" else None
        # No text encoder at load: prompt embeddings normally come from the disk cache (see _embeds).
        kw = {"transformer": transformer} if transformer is not None else {}
        pipe = Flux2KleinPipeline.from_pretrained(KLEIN_DIR, text_encoder=None, tokenizer=None,
                                                  dtype=torch.bfloat16, **kw)
        pipe.set_progress_bar_config(disable=True)
        for m in (pipe.transformer, pipe.vae):
            m.requires_grad_(False)
        if mode in ("fp8", "stream"):
            # fp8 storage, bf16 compute
            pipe.transformer.enable_layerwise_casting(storage_dtype=torch.float8_e4m3fn, compute_dtype=torch.bfloat16)
        if mode == "stream":
            from diffusers.hooks import apply_group_offloading
            # Keep the 3.9 GB of weights in system RAM and stream each transformer block to the GPU just
            # before it runs. low_cpu_mem_usage: pin each block on the fly; pinning everything up front
            # exceeds what Windows lets a process page-lock and fails with "out of memory".
            apply_group_offloading(pipe.transformer, onload_device=self.device, offload_device=torch.device("cpu"),
                                   offload_type="block_level", num_blocks_per_group=1, use_stream=True,
                                   low_cpu_mem_usage=True)
        elif mode == "fp8":
            pipe.transformer.to(self.device)
        pipe.vae.to(self.device)
        pipe.vae.enable_tiling()  # decode in tiles: ~0.5 GB less peak VRAM, and a bit faster here
        self.pipe = pipe
        self.load_seconds = time.time() - t0

    def _load_nf4(self):
        """4-bit transformer. Quantizing from the bf16 checkpoint takes a while and needs ~8 GB of RAM,
        so the quantized model is saved once (~2.5 GB) and loaded directly afterwards."""
        from diffusers import BitsAndBytesConfig, Flux2Transformer2DModel
        if (NF4_DIR / "config.json").exists():
            return Flux2Transformer2DModel.from_pretrained(NF4_DIR, torch_dtype=torch.bfloat16,
                                                          device_map={"": self.device.index or 0})
        q = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
        tr = Flux2Transformer2DModel.from_pretrained(KLEIN_DIR, subfolder="transformer", quantization_config=q,
                                                    torch_dtype=torch.bfloat16, device_map={"": self.device.index or 0})
        tr.save_pretrained(NF4_DIR)
        return tr

    def _ensure_text_encoder(self):
        """Loaded only when a prompt is not in the disk cache. Stays in system RAM; its layers are streamed
        to the GPU while encoding (leaf level: Qwen3's layers are nested, so block level would onload all
        8 GB at once and Windows would silently spill VRAM into system RAM, ~10x slower)."""
        if self.pipe.text_encoder is not None:
            return
        from transformers import AutoTokenizer, Qwen3ForCausalLM
        from diffusers.hooks import apply_group_offloading
        te = Qwen3ForCausalLM.from_pretrained(KLEIN_DIR / "text_encoder", dtype=torch.bfloat16)
        te.requires_grad_(False)
        apply_group_offloading(te, onload_device=self.device, offload_device=torch.device("cpu"),
                               offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=True)
        self.pipe.register_modules(text_encoder=te, tokenizer=AutoTokenizer.from_pretrained(KLEIN_DIR / "tokenizer"))

    # -------------------------------------------------------------- helpers
    @torch.inference_mode()
    def _embeds(self, prompt: str) -> torch.Tensor:
        if prompt in self._prompt_cache:
            return self._prompt_cache[prompt]
        f = EMBED_DIR / (hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:24] + ".pt")
        emb = None
        if f.exists():
            try:
                d = torch.load(f, map_location="cpu", weights_only=True)
                if d.get("prompt") == prompt:
                    emb = d["embeds"]
            except Exception:
                emb = None
        if emb is None:
            self._ensure_text_encoder()
            emb, _ = self.pipe.encode_prompt(prompt=prompt, device=self.device, num_images_per_prompt=1)
            emb = emb.detach().cpu()
            EMBED_DIR.mkdir(exist_ok=True)
            torch.save({"prompt": prompt, "embeds": emb}, f)
            torch.cuda.empty_cache()  # hand the text encoder's scratch memory back before denoising
        emb = emb.to(self.device, torch.bfloat16)
        if len(self._prompt_cache) > 16:
            self._prompt_cache.clear()
        self._prompt_cache[prompt] = emb
        return emb

    @staticmethod
    def _fit(img: Image.Image, megapixels: float) -> Image.Image:
        w, h = img.size
        scale = min(1.0, (megapixels * 1024 * 1024 / (w * h)) ** 0.5)
        nw, nh = max(16, int(w * scale) // 16 * 16), max(16, int(h * scale) // 16 * 16)
        return img.resize((nw, nh), Image.LANCZOS)

    # -------------------------------------------------------------- public
    @torch.inference_mode()
    def colorize(self, image: np.ndarray, s: HQSettings | None = None,
                 reference: np.ndarray | None = None, cancel: threading.Event | None = None) -> np.ndarray:
        """image: HxW(x3) uint8 RGB page. reference: optional colored image to match colors to.
        cancel: when set, stops after the current diffusion step and raises Cancelled."""
        s = s or HQSettings()
        if image.ndim == 3 and image.shape[2] == 4:
            image = image[..., :3]
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        H, W = gray.shape

        page = self._fit(Image.fromarray(gray).convert("RGB"), s.megapixels)
        # the output size comes from `page`; the model may look at a smaller copy (fewer tokens, faster)
        cond = page if not s.cond_megapixels else self._fit(Image.fromarray(gray).convert("RGB"), s.cond_megapixels)
        images = [cond]
        prompt = BASE_PROMPT
        if reference is not None:
            # keep the reference small: it costs attention tokens on every step
            images.append(self._fit(Image.fromarray(reference[..., :3]).convert("RGB"), 0.4))
            prompt += REF_PROMPT
        if s.hint.strip():
            prompt += " Color notes: " + s.hint.strip()

        from torch.nn.attention import SDPBackend, sdpa_kernel
        backends = [SDPBackend.EFFICIENT_ATTENTION, SDPBackend.MATH]  # PyTorch's choice here (no flash on Windows)
        if self.attention == "cudnn":
            backends.insert(0, SDPBackend.CUDNN_ATTENTION)
        def check_cancel(_pipe, _i, _t, kw):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            return kw

        with self._lock, sdpa_kernel(backends, set_priority=True):
            check_cancel(None, 0, 0, None)
            emb = self._embeds(prompt)
            out = self.pipe(
                image=images, prompt_embeds=emb,
                height=page.height, width=page.width,
                num_inference_steps=int(s.steps), guidance_scale=1.0,
                generator=torch.Generator(device=self.device).manual_seed(int(s.seed)),
                callback_on_step_end=check_cancel if cancel is not None else None,
            ).images[0]
        color = np.asarray(out.convert("RGB"), dtype=np.float32) / 255.0
        self.last_raw = color  # the model's own repaint, before color transfer (used by evaluate.py)

        if s.keep_lines:
            rgb = transfer_color(gray.astype(np.float32) / 255.0, color)
        else:
            rgb = cv2.resize(color, (W, H), interpolation=cv2.INTER_LANCZOS4)
        return (rgb * 255.0 + 0.5).clip(0, 255).astype(np.uint8)

    def release_scratch(self):
        """Give the GPU memory cached for this model's activations (~2 GB) back to the driver, so another
        process (the translator) can use it between pages. The weights stay loaded."""
        torch.cuda.empty_cache()

    def unload(self):
        self.pipe = None
        self._prompt_cache.clear()
        gc.collect()
        torch.cuda.empty_cache()
