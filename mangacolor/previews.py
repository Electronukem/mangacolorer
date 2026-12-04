"""Translate a chapter ahead of time from its preview thumbnails.

Many reading sites show all pages of a chapter as a grid of thumbnails before you read them one by one.

1. capture(): a screenshot of the reading area; every page thumbnail in it is cut out (pages cut off at the
   top or bottom edge are skipped: scroll and capture again to get them). Pages already captured are skipped.
2. translate(): each thumbnail is enlarged (Real-ESRGAN anime, 4x) to about reading size and translated. The
   result is kept as "patches": the boxes where the translator replaced text, with the English lettering.
3. apply(): while you read, each screen is matched against the captured pages (ORB features + RANSAC, so the
   page may be at any size and position on screen). The matched page's English boxes are warped onto the
   screen, so the translation shows up at once instead of after the translator has run.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

import cv2
import numpy as np

WORK_WIDTH = 1000         # enlarged thumbnail width (about the width of a page while reading)
MATCH_WIDTH = 500         # images are matched at this width (pages) or this scale (screens)
MIN_INLIERS = 30          # feature matches that must agree before a page counts as found


@dataclass
class PreviewPage:
    thumb: np.ndarray                        # RGB thumbnail as captured
    key: np.ndarray                          # 16x16 gray hash, to skip pages captured twice
    big: np.ndarray | None = None            # RGB, enlarged to WORK_WIDTH
    english: np.ndarray | None = None        # `big` translated (same size)
    mask: np.ndarray | None = None           # uint8, 255 inside the boxes the translator changed
    kp: list = field(default_factory=list)   # ORB keypoints/descriptors of `big` at MATCH_WIDTH
    des: np.ndarray | None = None
    failed: str = ""


def _hash(rgb: np.ndarray) -> np.ndarray:
    g = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (16, 16), interpolation=cv2.INTER_AREA)
    return g > g.mean()


def find_thumbnails(rgb: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Rectangles (x, y, w, h) of page-like pictures that differ from the page background and are fully
    inside the screenshot."""
    H, W = rgb.shape[:2]
    border = np.concatenate([rgb[:4].reshape(-1, 3), rgb[-4:].reshape(-1, 3), rgb[:, :4].reshape(-1, 3),
                             rgb[:, -4:].reshape(-1, 3)])
    q = (border // 8).astype(np.int32)
    codes, counts = np.unique(q[:, 0] * 1024 + q[:, 1] * 32 + q[:, 2], return_counts=True)
    c = codes[counts.argmax()]
    bg = np.array([c // 1024, (c // 32) % 32, c % 32]) * 8 + 4
    diff = np.abs(rgb.astype(np.int16) - bg).max(2) > 24
    m = cv2.morphologyEx(diff.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(m)
    out = []
    for x, y, w, h, area in stats[1:]:
        if w < 90 or h < 110 or not (0.9 <= h / w <= 2.4):
            continue                                       # UI, captions, buttons
        if area < 0.55 * w * h:
            continue                                       # not a filled rectangle
        if y <= 1 or y + h >= H - 1 or x <= 1 or x + w >= W - 1:
            continue                                       # cut off by the screenshot edge
        out.append((int(x), int(y), int(w), int(h)))
    return sorted(out, key=lambda r: (r[1] // 40, r[0]))   # reading order: rows, then left to right


class PreviewBatch:
    def __init__(self):
        self.pages: list[PreviewPage] = []
        self.lock = threading.Lock()
        self.orb = cv2.ORB_create(nfeatures=1500, fastThreshold=12)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

    # ------------------------------------------------------------------ 1. capture
    def capture(self, rgb: np.ndarray) -> int:
        """Add the thumbnails in this screenshot; returns how many were new."""
        new = 0
        for x, y, w, h in find_thumbnails(rgb):
            thumb = np.ascontiguousarray(rgb[y:y + h, x:x + w])
            key = _hash(thumb)
            with self.lock:
                if any((p.key != key).sum() <= 18 for p in self.pages):
                    continue
                self.pages.append(PreviewPage(thumb, key))
            new += 1
        return new

    def clear(self):
        with self.lock:
            self.pages = []

    def forget_translations(self):
        """After a change of language: keep the captured pages, translate them again."""
        with self.lock:
            for p in self.pages:
                p.english = p.mask = p.des = None
                p.kp = []

    def counts(self) -> tuple[int, int]:
        """(pages captured, pages translated)"""
        with self.lock:
            return len(self.pages), sum(p.english is not None for p in self.pages)

    # ------------------------------------------------------------------ 2. translate
    def translate(self, enlarge, translate, progress=None, cancel: threading.Event | None = None):
        """enlarge(rgb) -> 4x RGB; translate(rgb) -> same-size RGB with the text in English."""
        with self.lock:
            todo = [p for p in self.pages if p.english is None]
        for i, p in enumerate(todo):
            if cancel is not None and cancel.is_set():
                return
            if progress:
                progress(i, len(todo))
            try:
                big = enlarge(p.thumb)
                big = cv2.resize(big, (WORK_WIDTH, round(big.shape[0] * WORK_WIDTH / big.shape[1])),
                                 interpolation=cv2.INTER_AREA)
                english = translate(big)
                mask = self._changed_boxes(big, english)
                g = cv2.cvtColor(big, cv2.COLOR_RGB2GRAY)
                s = MATCH_WIDTH / g.shape[1]
                kp, des = self.orb.detectAndCompute(cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), None)
                with self.lock:
                    p.big, p.english, p.mask = big, english, mask
                    p.kp, p.des = [(k.pt[0] / s, k.pt[1] / s) for k in kp], des
            except Exception as e:
                p.failed = str(e)[:200]
        if progress:
            progress(len(todo), len(todo))

    @staticmethod
    def _changed_boxes(before: np.ndarray, after: np.ndarray) -> np.ndarray:
        """Filled boxes around everything the translator changed (erased text + English lettering)."""
        d = (np.abs(before.astype(np.int16) - after).max(2) > 40).astype(np.uint8)
        d = cv2.morphologyEx(d, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
        d = cv2.dilate(d, np.ones((15, 15), np.uint8))
        mask = np.zeros_like(d)
        n, _, stats, _ = cv2.connectedComponentsWithStats(d)
        for x, y, w, h, area in stats[1:]:
            if area >= 150:
                cv2.rectangle(mask, (int(x), int(y)), (int(x + w), int(y + h)), 255, -1)
        return mask

    # ------------------------------------------------------------------ 3. use while reading
    def apply(self, screen: np.ndarray) -> tuple[np.ndarray, int] | None:
        """If this screen shows translated pages, returns (screen with their English boxes on it, pages used)."""
        with self.lock:
            ready = [p for p in self.pages if p.english is not None and p.des is not None and len(p.kp) > 10]
        if not ready:
            return None
        g = cv2.cvtColor(screen, cv2.COLOR_RGB2GRAY)
        s = MATCH_WIDTH / max(1, g.shape[1]) * 1.1
        kp, des = self.orb.detectAndCompute(cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), None)
        if des is None or len(kp) < 20:
            return None
        pts = np.float32([(k.pt[0] / s, k.pt[1] / s) for k in kp])
        out, used = screen.copy(), 0
        H, W = screen.shape[:2]
        for p in ready:
            pairs = self.matcher.knnMatch(p.des, des, k=2)
            good = [m for m, *rest in pairs if rest and m.distance < 0.78 * rest[0].distance]
            if len(good) < MIN_INLIERS:
                continue
            src = np.float32([p.kp[m.queryIdx] for m in good])
            dst = pts[[m.trainIdx for m in good]]
            M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=6)
            if M is None or inl is None or int(inl.sum()) < MIN_INLIERS:
                continue
            scale = float(np.hypot(M[0, 0], M[0, 1]))
            if not 0.3 < scale < 3.0 or abs(M[0, 1]) > 0.05 * scale:
                continue                                   # implausible: pages aren't rotated
            mask = cv2.warpAffine(p.mask, M, (W, H), flags=cv2.INTER_NEAREST)
            if not mask.any():
                continue                                   # the part on screen has no text
            eng = cv2.warpAffine(p.english, M, (W, H), flags=cv2.INTER_LINEAR)
            m = mask > 0
            out[m] = eng[m]
            used += 1
        return (out, used) if used else None
