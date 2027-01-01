"""Local manga colorization pipeline.

Models (all run locally):
  * AlacGAN generator from qweasdd/manga-colorization-v2 (as used by BinitDOX/Manga-Colorizer)
  * FFDNet denoiser (cleans screentone / JPEG noise before colorizing)
  * Real-ESRGAN x4plus anime 6B (optional upscaling)

Differences from the upstream Flask server:
  * models are loaded once and kept on the GPU, inference in fp16 where it is safe
  * "keep original linework": the network colors a ~576px copy of the page, and its
    colors are transferred back onto the full-resolution original, so pages stay sharp
    without needing a slow 4x upscale
  * every checkpoint is loaded with weights_only=True (no pickled code is executed)
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from .nets.alac_gan import Colorizer
from .rrdbnet import RRDBNet

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
GENERATOR_PATH = MODELS / "generator.zip"
DENOISER_PATH = MODELS / "net_rgb.pth"
UPSCALER_PATH = MODELS / "RealESRGAN_x4plus_anime_6B.pth"
THIRD_PARTY = ROOT / "third_party"  # FFDNet code (GPL-3.0), downloaded unmodified by download_models.py


@dataclass
class Settings:
    size: int = 576            # width the network colors at (portrait pages); 576 = training size
    denoise: bool = True
    denoise_sigma: int = 25
    keep_lines: bool = True    # transfer colors onto the full-resolution original
    upscale: int = 1           # 1, 2 or 4 (Real-ESRGAN)
    skip_colored: bool = True  # pass through pages that are already in color
    fix_skin: bool = True      # blue or green that bled into skin becomes skin (fix_skin)
    warm: int = 0              # light blue and pale green turned light red: 0 off, 1 some, 2 strong (warm_cold)


def _strip_module(sd: dict) -> dict:
    return {k[7:] if k.startswith("module.") else k: v for k, v in sd.items()}


def is_already_colored(rgb: np.ndarray, threshold: float = 1.0) -> bool:
    """Same test as upstream: mean distance from the image's own grayscale version."""
    if rgb.ndim == 2:
        return False
    small = cv2.resize(rgb, (256, int(256 * rgb.shape[0] / rgb.shape[1]) or 1), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)[..., None].astype(np.int16)
    return float(np.abs(small.astype(np.int16) - gray).mean()) > threshold


class MangaPipeline:
    def __init__(self, device: str | None = None, half: bool = True):
        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = torch.device(device)
        self.half = half and self.device.type == "cuda"
        self.dtype = torch.float16 if self.half else torch.float32
        self._lock = threading.Lock()  # one GPU job at a time
        if self.device.type == "cuda":
            torch.backends.cudnn.benchmark = False

        # Colorizer
        self.colorizer = Colorizer()
        sd = torch.load(GENERATOR_PATH, map_location="cpu", weights_only=True)
        self.colorizer.generator.load_state_dict(_strip_module(sd))
        self.colorizer.to(self.device, self.dtype).eval()

        # Denoiser (small, kept in fp32 for accuracy)
        if not (THIRD_PARTY / "denoising" / "models.py").exists():
            raise RuntimeError("FFDNet code missing: run setup.bat (or: python download_models.py)")
        if str(THIRD_PARTY) not in sys.path:
            sys.path.insert(0, str(THIRD_PARTY))
        from denoising.models import FFDNet  # upstream package layout: denoising/{models,functions}.py
        self.denoiser = FFDNet(num_input_channels=3)
        sd = torch.load(DENOISER_PATH, map_location="cpu", weights_only=True)
        self.denoiser.load_state_dict(_strip_module(sd))
        self.denoiser.to(self.device).eval()

        self._upscaler = None  # loaded on first use

    # ------------------------------------------------------------------ models
    @property
    def upscaler(self) -> RRDBNet:
        if self._upscaler is None:
            net = RRDBNet(3, 3, scale=4, num_feat=64, num_block=6, num_grow_ch=32)
            sd = torch.load(UPSCALER_PATH, map_location="cpu", weights_only=True)
            sd = sd.get("params_ema", sd.get("params", sd))
            net.load_state_dict(sd)
            self._upscaler = net.to(self.device, self.dtype).eval()
        return self._upscaler

    # ------------------------------------------------------------------ steps
    @torch.inference_mode()
    def denoise(self, gray: np.ndarray, sigma: int) -> np.ndarray:
        """gray: HxW float32 in [0,1]. Runs FFDNet at <=1200px like upstream (the colorizer
        works at ~576px anyway); returns the denoised page at that working size."""
        h, w = gray.shape
        scale = min(1.0, 1200 / max(h, w))
        work = cv2.resize(gray, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else gray
        wh, ww = work.shape
        x = torch.from_numpy(work).to(self.device)[None, None].expand(1, 3, wh, ww)
        x = F.pad(x, (0, ww % 2, 0, wh % 2), mode="replicate")
        sig = torch.tensor([sigma / 255.0], device=self.device)
        out = (x - self.denoiser(x, sig)).clamp_(0, 1)[:, :, :wh, :ww].mean(1)[0]
        return out.float().cpu().numpy()

    @torch.inference_mode()
    def _run_colorizer(self, gray: np.ndarray, size: int) -> np.ndarray:
        """gray: HxW float32 [0,1]. Returns RGB float32 [0,1] at the network's working resolution
        (aspect preserved, same aspect as input)."""
        size = max(256, (size // 32) * 32)
        h, w = gray.shape
        if h >= w:   # portrait: fix width (upstream behaviour)
            nw, nh = size, math.ceil(h * size / w)
        else:        # landscape / double-page spread: fix height at 1.5x size
            nh, nw = int(size * 1.5), math.ceil(w * size * 1.5 / h)
        img = cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA)
        ph, pw = (-nh) % 32, (-nw) % 32
        img = np.pad(img, ((0, ph), (0, pw)), mode="constant", constant_values=1.0)  # white pad

        x = torch.from_numpy(img).to(self.device, self.dtype)[None, None]
        hint = torch.zeros(1, 4, *x.shape[2:], device=self.device, dtype=self.dtype)
        fake, _ = self.colorizer(torch.cat([x, hint], 1))
        out = (fake[0].float() * 0.5 + 0.5).clamp_(0, 1)[:, :nh, :nw]
        return out.permute(1, 2, 0).cpu().numpy()

    @torch.inference_mode()
    def _run_upscaler(self, rgb: np.ndarray, tile: int = 256, pad: int = 16) -> np.ndarray:
        """rgb: HxWx3 float32 [0,1] -> 4x RGB uint8, processed in overlapping tiles.

        Every tile is fed at the same fixed shape (the image is reflect-padded once), so cuDNN
        tunes its kernels a single time instead of once per odd-sized edge tile."""
        net = self.upscaler
        x = torch.from_numpy(rgb).permute(2, 0, 1)[None].to(self.device, self.dtype)
        _, _, h, w = x.shape
        ny, nx = math.ceil(h / tile), math.ceil(w / tile)
        x = F.pad(x, (pad, nx * tile - w + pad, pad, ny * tile - h + pad), mode="replicate")
        out = torch.empty(3, ny * tile * 4, nx * tile * 4, device=self.device, dtype=torch.uint8)
        s = tile * 4
        for iy in range(ny):
            for ix in range(nx):
                t = net(x[:, :, iy * tile: iy * tile + tile + 2 * pad, ix * tile: ix * tile + tile + 2 * pad])
                t = t[0, :, pad * 4: pad * 4 + s, pad * 4: pad * 4 + s]
                out[:, iy * s:(iy + 1) * s, ix * s:(ix + 1) * s] = (t.float().clamp_(0, 1) * 255 + 0.5).to(torch.uint8)
        return out[:, :h * 4, :w * 4].permute(1, 2, 0).cpu().numpy()

    # ------------------------------------------------------------------ public
    def colorize(self, image: np.ndarray, s: Settings | None = None) -> np.ndarray:
        """image: HxW or HxWx3/4 uint8 (RGB). Returns HxWx3 uint8 RGB."""
        s = s or Settings()
        if image.ndim == 3 and image.shape[2] == 4:
            image = image[..., :3]
        if s.skip_colored and is_already_colored(image):
            rgb = image
        else:
            gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
            gray = gray.astype(np.float32) / 255.0
            H, W = gray.shape
            with self._lock:
                src = self.denoise(gray, s.denoise_sigma) if s.denoise else gray
                color = self._run_colorizer(src, s.size)
            if s.fix_skin:
                color, _ = fix_skin(gray, color)
            color = warm_cold(gray, color, s.warm)
            if s.keep_lines:
                rgb = transfer_color(gray, color)
            else:
                rgb = color
            rgb = (rgb * 255.0 + 0.5).clip(0, 255).astype(np.uint8)
        return self.upscale(rgb, s.upscale)

    def upscale(self, rgb: np.ndarray, factor: int) -> np.ndarray:
        """Real-ESRGAN anime upscale of an RGB uint8 image by 2 or 4 (any other factor: unchanged)."""
        if factor not in (2, 4):
            return rgb
        with self._lock:
            up = self._run_upscaler(rgb.astype(np.float32) / 255.0)
        if factor == 2:
            up = cv2.resize(up, (rgb.shape[1] * 2, rgb.shape[0] * 2), interpolation=cv2.INTER_AREA)
        return up


def paper_mask(gray_full: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Where there is no ink line, at `size` (w, h). Lines are found on the full-resolution page (a slight blur
    first, so screentone dots don't count as lines) and a working pixel counts as ink if a line crosses it:
    shrinking the page first would wash thin lines out, and areas would leak into each other through them."""
    ink = (cv2.GaussianBlur(gray_full.astype(np.float32), (0, 0), 1.0) < 0.55).astype(np.float32)
    return cv2.resize(ink, size, interpolation=cv2.INTER_AREA) < 0.15


def fix_skin(gray_full: np.ndarray, rgb: np.ndarray, max_ratio: float = 3.0) -> tuple[np.ndarray, int]:
    """Blue or green that bled into skin is turned back into skin.

    The colorizers sometimes paint part of a face or arm blue or green next to correctly colored skin. Here
    every blue or green area is checked against the line art: if it touches skin-colored pixels without an ink
    line in between (so it is part of the same face or arm), it gets that skin's color. A shirt, sky, hair or
    plant is separated from the skin by a drawn line and is left alone. Guards: dark areas (eyes, dark hair,
    clothing) are skipped, and so is an area much larger than the skin it touches (`max_ratio`): more likely
    a separate thing joined through a gap in the line art.

    gray_full: HxW float 0-1 page at full resolution; rgb: colors (float 0-1) at any smaller size.
    Returns (rgb, pixels changed).
    """
    lab = cv2.cvtColor(rgb.astype(np.float32), cv2.COLOR_RGB2LAB)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    chroma = np.hypot(a, b)
    hue = np.degrees(np.arctan2(b, a)) % 360
    paper = paper_mask(gray_full, (rgb.shape[1], rgb.shape[0]))
    skin = paper & (L > 45) & (chroma > 7) & (chroma < 60) & (hue >= 20) & (hue <= 85)
    skin = cv2.morphologyEx(skin.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)).astype(bool)
    blue = paper & (chroma > 4) & (hue >= 100) & (hue <= 320)     # green, cyan, blue, violet
    if not skin.any() or not blue.any():
        return rgb, 0

    n_s, skin_lab, skin_stats, _ = cv2.connectedComponentsWithStats(skin.astype(np.uint8), connectivity=4)
    n_b, blue_lab, blue_stats, _ = cv2.connectedComponentsWithStats(blue.astype(np.uint8), connectivity=4)
    # which skin area each blue pixel touches (skin labels grown by one pixel, not across ink)
    grown = cv2.dilate(skin_lab.astype(np.float32), np.ones((3, 3), np.uint8)).astype(np.int32)
    contact = blue & (grown > 0)
    if not contact.any():
        return rgb, 0
    pairs = blue_lab[contact].astype(np.int64) * n_s + grown[contact]
    pair_ids, pair_counts = np.unique(pairs, return_counts=True)
    best = {}                                             # blue label -> (contact pixels, skin label)
    for pid, cnt in zip(pair_ids, pair_counts):
        bl, sl = divmod(int(pid), n_s)
        if cnt >= 3 and cnt > best.get(bl, (0, 0))[0]:
            best[bl] = (int(cnt), sl)
    if not best:
        return rgb, 0
    bl_ids = np.array(list(best))
    L_mean = np.bincount(blue_lab.ravel(), weights=L.ravel(), minlength=n_b)
    out_ab = lab.copy()
    changed = np.zeros(L.shape, bool)
    skin_L = np.bincount(skin_lab.ravel(), weights=L.ravel(), minlength=n_s)
    for bl in bl_ids:
        _, sl = best[bl]
        b_area, s_area = blue_stats[bl, cv2.CC_STAT_AREA], skin_stats[sl, cv2.CC_STAT_AREA]
        bL, sL = L_mean[bl] / b_area, skin_L[sl] / s_area
        if b_area > max_ratio * s_area or bL < 50 or abs(bL - sL) > 25:
            continue
        x, y, w_, h_ = blue_stats[bl, :4]
        m = blue_lab[y:y + h_, x:x + w_] == bl
        sx, sy, sw, sh = skin_stats[sl, :4]
        sm = skin_lab[sy:sy + sh, sx:sx + sw] == sl
        out_ab[y:y + h_, x:x + w_, 1][m] = np.median(a[sy:sy + sh, sx:sx + sw][sm])
        out_ab[y:y + h_, x:x + w_, 2][m] = np.median(b[sy:sy + sh, sx:sx + sw][sm])
        changed[y:y + h_, x:x + w_] |= m
    if not changed.any():
        return rgb, 0
    # soften the edge of each fixed area so no hard seam shows
    w = cv2.GaussianBlur(changed.astype(np.float32), (0, 0), 1.2)[..., None]
    fixed = cv2.cvtColor(out_ab, cv2.COLOR_LAB2RGB)
    w = np.maximum(w, changed[..., None].astype(np.float32))
    return (rgb * (1 - w) + fixed * w).clip(0, 1).astype(np.float32), int(changed.sum())


WARM_LEVELS = {0: 0.0, 1: 0.6, 2: 1.0}  # Off, Some, Strong: how far light blue moves toward light red
WARM_HUE = 25.0                         # Lab hue of a light red
SKY_AREA = 0.015                        # a blue area without lines this big (share of the picture)...
SKY_FILL = 0.35                         # ...this solid (share of its bounding box), with a flat top, is sky


def warm_cold(gray_full: np.ndarray, rgb: np.ndarray, level: int) -> np.ndarray:
    """Light blue and pale green are turned light red, so a face or arm the colorizer painted blue or green
    comes out pinkish instead. Open skies (and lawns, walls) are the exception: a big, solid area with no lines
    in it and a flat top (under a panel border or window frame) keeps its color. Also kept: dark blue (hair,
    navy clothes), grays, and saturated green (leaves, grass: the green on skin is pale or grayish).

    level 2 (Strong): all the way to light red; 1 (Some): 60% of the way; 0: nothing changes.
    gray_full: HxW float 0-1 page at full resolution; rgb: colors (float 0-1) at any smaller size.
    """
    strength = WARM_LEVELS.get(level, 0.0)
    if strength <= 0:
        return rgb
    lab = cv2.cvtColor(rgb.astype(np.float32), cv2.COLOR_RGB2LAB)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    chroma = np.hypot(a, b)
    hue = np.degrees(np.arctan2(b, a)) % 360
    # how blue: 1 between hues 185 and 300 (cyan to violet), fading to 0 at 160 and 330
    w = np.clip(np.minimum((hue - 160) / 25, (330 - hue) / 30), 0, 1)
    # pale green (hue 110-185, fading in from 95): only when grayish, fading out between chroma 14 and 24
    green = np.clip(np.minimum((hue - 95) / 15, (200 - hue) / 15), 0, 1) * np.clip((24 - chroma) / 10, 0, 1)
    w = np.maximum(w, green)
    w *= np.clip((chroma - 3) / 5, 0, 1)            # gray stays gray
    w *= np.clip((L - 35) / 15, 0, 1)               # dark blue stays
    if not (w > 0).any():
        return rgb
    paper = paper_mask(gray_full, (rgb.shape[1], rgb.shape[0]))
    blue = (paper & (w > 0.5)).astype(np.uint8)
    n, ids, stats, _ = cv2.connectedComponentsWithStats(blue, connectivity=4)
    area = stats[:, cv2.CC_STAT_AREA].astype(np.float64)
    box = (stats[:, cv2.CC_STAT_WIDTH] * stats[:, cv2.CC_STAT_HEIGHT]).astype(np.float64)
    sky = (area > SKY_AREA * blue.size) & (area >= SKY_FILL * box)
    sky[0] = False
    for i in np.flatnonzero(sky):        # a sky sits under a straight edge (panel border, window frame): flat top
        x, y, w_, _ = stats[i, :4]
        sky[i] = (ids[y:y + 6, x:x + w_] == i).mean(axis=1).max() >= 0.6   # a soft line edge: look 6 rows
    if sky.any():
        keep = cv2.dilate(sky[ids].astype(np.uint8), np.ones((5, 5), np.uint8)).astype(np.float32)
        w *= 1 - keep
    w = cv2.GaussianBlur(w.astype(np.float32), (0, 0), 1.0) * strength
    c = np.minimum(chroma, 22) * 0.9 + 5              # a light red, never a loud one
    out = lab.copy()
    out[..., 1] = a * (1 - w) + c * np.cos(np.radians(WARM_HUE)) * w
    out[..., 2] = b * (1 - w) + c * np.sin(np.radians(WARM_HUE)) * w
    return cv2.cvtColor(out, cv2.COLOR_LAB2RGB).clip(0, 1).astype(np.float32)


def transfer_color(gray_full: np.ndarray, color_small: np.ndarray) -> np.ndarray:
    """Put the colors of a low-res colorized page onto the full-resolution grayscale original.

    Works in Lab: lightness comes from the sharp original (lines, tones, text), the a/b color
    channels come from the network output, upsampled smoothly. A small amount of the network's
    own lightness is blended in so colored regions keep the shading the model painted.
    """
    H, W = gray_full.shape
    color_up = cv2.resize(color_small, (W, H), interpolation=cv2.INTER_CUBIC).clip(0, 1)
    lab = cv2.cvtColor(color_up.astype(np.float32), cv2.COLOR_RGB2LAB)
    L_orig = cv2.cvtColor(np.repeat(gray_full[..., None], 3, 2).astype(np.float32), cv2.COLOR_RGB2LAB)[..., 0]
    # Detail from the original, low-frequency shading from the model.
    L_model = lab[..., 0]
    blur = lambda a: cv2.GaussianBlur(a, (0, 0), sigmaX=max(H, W) / 400)
    L = L_orig + 0.6 * (blur(L_model) - blur(L_orig))
    lab[..., 0] = L.clip(0, 100)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB).clip(0, 1)
