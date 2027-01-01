"""Live Manga Overlay: colorizes (and translates Japanese, Chinese or Spanish to English) whatever manga is on your
vertical monitor, in any browser (DuckDuckGo included), as you read.

How it works
  * Screen capture of the reading monitor (~30 fps). The overlay window is excluded from capture
    (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE), so we always see the original page underneath.
  * The overlay is a transparent, click-through, always-on-top window: mouse wheel / clicks go to the browser.
  * While you scroll, the last processed result is slid along with the page (scroll offset measured by
    phase correlation, refined to the exact pixel), so colors stay glued to the art.
  * When the page stops moving, the screen is colorized (fast mode, ~0.3 s); translation runs in the
    background (a few seconds) and replaces it when ready.
  * If you stay on a screen (~1.5 s), it is redone in high quality (FLUX.2 klein, ~7 s); scrolling away
    cancels that job so the GPU is free for the new screen.
  * Only grayscale regions are painted: colored UI, thumbnails and ads are left untouched.

Control panel (mangacolor/live_panel.py): a normal window, on any monitor, with the status, switches, actions,
settings and an activity log (also written to outputs/live.log). Closing it hides it to the tray.

Hotkeys (also in the tray icon menu)
  Ctrl+Alt+C  overlay on/off            Ctrl+Alt+T  translation on/off
  Ctrl+Alt+H  High-quality colorize the current screen now (also happens by itself after ~1.5 s on a screen)
  Ctrl+Alt+A  select the reading area   Ctrl+Alt+P  show the control panel
  Ctrl+Alt+V  capture chapter previews  Ctrl+Alt+B  translate the captured previews
  Ctrl+Alt+Q  quit
"""
from __future__ import annotations

import os

os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"   # 1 Qt pixel == 1 physical pixel, same as screen capture
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import sys
import threading
import time


def worth_showing(line: str) -> bool:
    """Printed lines that go to the control panel's Activity log: our own ("[+] ...", "[-] ...") and errors.
    Library chatter (warnings, progress bars) only goes to outputs/live.log."""
    s = line.strip()
    return s.startswith("[") or any(w in s for w in ("Error", "Exception", "Traceback"))


class LogStream:
    """Stand-in for sys.stdout/stderr, installed before any library loads: libraries (torch's logging, for
    one) keep a reference to the stream they saw at import time, and with pythonw (no terminal) that would be
    None. Lines are kept until the control panel's log is attached. Progress bars redraw with '\r': only their
    final state is logged."""

    def __init__(self, original):
        self.original, self.buf, self.hub, self.pending = original, "", None, []
        self._lock = threading.Lock()

    def attach(self, hub):
        with self._lock:
            self.hub, pending, self.pending = hub, self.pending, []
        for when, line in pending:
            hub.add(line, when, show=worth_showing(line))

    def _line(self, line: str):
        if self.hub is not None:
            self.hub.add(line, show=worth_showing(line))
        elif line.strip():
            self.pending = (self.pending + [(time.time(), line)])[-300:]

    def write(self, s: str):
        if self.original is not None:
            try:
                self.original.write(s)
            except Exception:
                pass
        with self._lock:
            lines = []
            for ch in s:
                if ch == "\n":
                    lines.append(self.buf)
                    self.buf = ""
                elif ch == "\r":
                    self.buf = ""
                else:
                    self.buf += ch
        for line in lines:
            self._line(line)
        return len(s)

    def flush(self):
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    def fileno(self):
        if self.original is None:
            raise OSError("no console")
        return self.original.fileno()


if not isinstance(sys.stdout, LogStream):
    sys.stdout, sys.stderr = LogStream(sys.stdout), LogStream(sys.stderr)

import ctypes
import json
import queue
import traceback
import warnings
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import mss
import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

warnings.filterwarnings("ignore", message=r"The torch\.cuda\.\*DtypeTensor")  # FFDNet's old-style tensors

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from mangacolor import ad_closer  # noqa: E402
from mangacolor import hq as hqmod  # noqa: E402
from mangacolor import translate_client  # noqa: E402
from mangacolor.previews import PreviewBatch  # noqa: E402
from mangacolor.pipeline import MangaPipeline, Settings  # noqa: E402

WARM_NAMES = ("Off", "Some", "Strong")

CONFIG_PATH = ROOT / "live_config.json"
LOG_PATH = ROOT / "outputs" / "live.log"
REF_DIR = ROOT / "outputs" / "color_refs"
BLOCKED_DIR = ROOT / "outputs" / "blocked_downloads"   # downloads stopped by "Block pop-up downloads"   # color reference pictures (character art, colored pages)
CHAPTER_REFS = 2                            # pages of a chapter's previews used as its color reference
WDA_EXCLUDEFROMCAPTURE = 0x11
SMALL = 4            # shift estimation works on a 1/4-size copy, then is refined at full resolution


# ============================================================== config
@dataclass
class Config:
    monitor: int = 0                    # mss monitor index (1-based); 0 = auto (first portrait monitor)
    area: list | None = None            # [x, y, w, h] within the monitor; None = whole monitor
    colorize: bool = True
    translate: bool = True
    tr_source: str = "ja"               # language to translate from: "ja" Japanese, "zh" Chinese, "es" Spanish
    size: int = 576                     # fast colorizer working width
    gray_threshold: int = 22            # max channel spread for a pixel to count as "grayscale manga"
    follow_max_speed: int = 60          # px per frame: faster scrolling hides the overlay until it settles
    settle_ms: int = 120                # how long the page must be still before (re)processing
    auto_hq: bool = True                # redo the screen in high quality by itself once you stay on it
    hq_delay_ms: int = 1500             # ...for this long (quick pauses while scrolling don't start a 7 s job)
    hq_steps: int = 2                   # diffusion steps: 2 = ~7 s per screen; 4 = slightly more refined, ~13 s
    hq_mode: str = "auto"               # "auto", "nf4" (fastest, most GPU memory) or "stream" (least GPU memory)
    panel: list | None = None           # control panel window [x, y, w, h, layout]; None = next to the reading monitor
    fix_skin: bool = True               # blue or green that bled into skin becomes skin
    warm: int = 2                       # light blue and pale green turned light red: 0 off, 1 some, 2 strong
    color_notes: str = ""               # high quality: color hints in words, e.g. "Mai: pink hair; Ken: red jacket"
    block_downloads: bool = False       # move downloads started by pop-up ads out of the Downloads folder
    close_ads: bool = False             # close pop-up ad tabs in the DuckDuckGo browser (mangacolor/ad_closer.py)
    ad_allow: list = field(default_factory=lambda: list(ad_closer.DEFAULT_ALLOW))  # new tabs to these are kept
    # Only active while one of these programs is the window showing on the reading monitor (it doesn't need focus)
    # (substring of the .exe name). Empty list = always active.
    apps: list = field(default_factory=lambda: ["duckduckgo", "chrome", "msedge", "firefox", "brave",
                                                "opera", "vivaldi", "arc"])

    @classmethod
    def load(cls) -> "Config":
        try:
            return cls(**json.loads(CONFIG_PATH.read_text()))
        except Exception:
            return cls()

    def save(self):
        CONFIG_PATH.write_text(json.dumps(asdict(self), indent=2))


def pick_monitor(cfg: Config) -> dict:
    with mss.MSS() as s:
        mons = s.monitors[1:]
    if 1 <= cfg.monitor <= len(mons):
        m = mons[cfg.monitor - 1]
    else:
        portrait = [m for m in mons if m["height"] > m["width"]]
        m = (portrait or mons)[0]
    rect = {k: m[k] for k in ("left", "top", "width", "height")}
    if cfg.area:
        x, y, w, h = cfg.area
        rect = {"left": rect["left"] + x, "top": rect["top"] + y, "width": w, "height": h}
    return rect


# ============================================================== image helpers
def small_gray(rgb: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return cv2.resize(g, (g.shape[1] // SMALL, g.shape[0] // SMALL), interpolation=cv2.INTER_AREA).astype(np.float32)


def frame_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute difference of two small grays; infinite if they differ in size (reading area changed)."""
    return float(np.abs(a - b).mean()) if a.shape == b.shape else float("inf")


def gray_alpha(rgb: np.ndarray, thr: int) -> np.ndarray:
    """255 where the source looks like grayscale manga, 0 over colored content (UI, ads, color pages)."""
    spread = rgb.max(2).astype(np.int16) - rgb.min(2).astype(np.int16)
    m = (spread <= thr).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # drop speckles
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))  # fill holes inside art
    return (cv2.GaussianBlur(m.astype(np.float32), (0, 0), 1.5) * 255).astype(np.uint8)


def looks_like_manga(frame: np.ndarray, thr: int) -> bool:
    """Mostly grayscale, with plenty of white paper and some dark ink (rules out dark-mode apps)."""
    small = frame[::4, ::4]
    gray_px = (small.max(2).astype(np.int16) - small.min(2)) <= thr
    if gray_px.mean() < 0.3:
        return False
    lum = small.mean(2)[gray_px]
    return (lum > 190).mean() > 0.2 and (lum < 90).mean() > 0.01


_user32, _kernel32 = ctypes.windll.user32, ctypes.windll.kernel32


_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
# declared, so window handles above 2**31 aren't rejected as too big for a C int
for _fn, _args in (("IsWindowVisible", [wintypes.HWND]), ("IsIconic", [wintypes.HWND]),
                   ("GetWindowLongW", [wintypes.HWND, ctypes.c_int]),
                   ("GetWindowRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]),
                   ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)])):
    getattr(_user32, _fn).argtypes = _args
ctypes.windll.dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def _exe_name(hwnd) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = ""
    h = _kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        buf, size = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            name = os.path.basename(buf.value).lower()
        _kernel32.CloseHandle(h)
    return name


def visible_app(rect: dict) -> tuple[str, bool]:
    """(exe name of the window you can see in the middle of the reading area, whether it covers >= 30% of it).

    This is the window that is on top there, whether or not it has keyboard focus: with several monitors you
    can scroll the browser with the mouse wheel while another program (a game, the control panel) is the
    focused one. Click-through windows (this overlay, game/recording overlays), hidden, minimized and cloaked
    windows (other virtual desktops) are looked through."""
    cx, cy = rect["left"] + rect["width"] // 2, rect["top"] + rect["height"] // 2
    found = []

    def cb(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        if _user32.GetWindowLongW(hwnd, -20) & 0x20:  # GWL_EXSTYLE & WS_EX_TRANSPARENT: click-through
            return True
        cloaked = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)  # DWMWA_CLOAKED
        if cloaked.value:
            return True
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.left <= cx < r.right and r.top <= cy < r.bottom:
            found.append((hwnd, (r.left, r.top, r.right, r.bottom)))
            return False  # windows are enumerated front to back: this is the one on top
        return True

    _user32.EnumWindows(_EnumProc(cb), 0)
    if not found:
        return "", False
    hwnd, (l, t, r, b) = found[0]
    ix = max(0, min(r, rect["left"] + rect["width"]) - max(l, rect["left"]))
    iy = max(0, min(b, rect["top"] + rect["height"]) - max(t, rect["top"]))
    return _exe_name(hwnd), ix * iy >= 0.3 * rect["width"] * rect["height"]


class ShiftEstimator:
    def __init__(self):
        self.window = None

    def __call__(self, base_s, cur_s, base_f, cur_f):
        """Returns (dx, dy) in full-res pixels that moves base onto cur, or None if they don't match."""
        if base_s.shape != cur_s.shape:
            return None  # reading area was resized
        if self.window is None or self.window.shape != base_s.shape:
            self.window = cv2.createHanningWindow(base_s.shape[::-1], cv2.CV_32F)
        (sx, sy), resp = cv2.phaseCorrelate(base_s, cur_s, self.window)
        dx0, dy0 = int(round(sx * SMALL)), int(round(sy * SMALL))
        h, w = cur_f.shape
        if abs(dy0) > h * 0.8 or abs(dx0) > w * 0.5:
            return None
        best, best_err = None, 1e9
        for dy in range(dy0 - SMALL, dy0 + SMALL + 1):        # exact-pixel refinement
            for dx in ((dx0,) if dx0 == 0 else range(dx0 - SMALL, dx0 + SMALL + 1)):
                b = base_f[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
                c = cur_f[max(0, dy):h - max(0, -dy), max(0, dx):w - max(0, -dx)]
                if b.size < 0.2 * h * w:
                    continue
                err = float(np.abs(b[::3, ::3].astype(np.int16) - c[::3, ::3]).mean())
                if err < best_err:
                    best, best_err = (dx, dy), err
        return best if best_err < 4.0 else None


# ============================================================== results / layers
@dataclass
class Layer:
    frame_s: np.ndarray       # small gray of the frame it was computed from
    frame_f: np.ndarray       # full-res gray of that frame
    image: QtGui.QImage       # RGBA overlay
    kind: str                 # "fast" | "translated" | "hq"
    seq: int
    offset: tuple | None = None
    fresh: bool = True        # not yet aligned to the current screen


def qimage_to_rgb(img: QtGui.QImage) -> np.ndarray:
    img = img.convertToFormat(QtGui.QImage.Format_RGB888)
    arr = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())
    return np.ascontiguousarray(arr[:, :img.width() * 3].reshape(img.height(), img.width(), 3))


def to_qimage(rgb: np.ndarray, alpha: np.ndarray) -> QtGui.QImage:
    rgba = np.ascontiguousarray(np.dstack([rgb, alpha]))
    img = QtGui.QImage(rgba.data, rgba.shape[1], rgba.shape[0], rgba.strides[0], QtGui.QImage.Format_RGBA8888)
    return img.copy()  # own the memory


# ============================================================== overlay window
class Overlay(QtWidgets.QWidget):
    def __init__(self):
        super().__init__(None, QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint | QtCore.Qt.Tool
                         | QtCore.Qt.WindowTransparentForInput | QtCore.Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.layers: list[Layer] = []
        self.status = ""
        self.status_until = 0.0

    def place(self, rect: dict):
        self.setGeometry(rect["left"], rect["top"], rect["width"], rect["height"])
        self.show()
        ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)

    def set_status(self, text: str, secs: float = 2.5):
        self.status, self.status_until = text, time.time() + secs
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        for L in self.layers:
            if L.offset is not None:
                p.drawImage(QtCore.QPoint(*L.offset), L.image)
        if self.status and time.time() < self.status_until:
            f = p.font(); f.setPointSize(10); f.setBold(True); p.setFont(f)
            r = p.fontMetrics().boundingRect(self.status).adjusted(-10, -5, 10, 5)
            r.moveTopRight(QtCore.QPoint(self.width() - 12, 12))
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setBrush(QtGui.QColor(20, 20, 30, 200)); p.setPen(QtCore.Qt.NoPen)
            p.drawRoundedRect(r, 8, 8)
            p.setPen(QtGui.QColor(255, 255, 255)); p.drawText(r, QtCore.Qt.AlignCenter, self.status)
        p.end()


class AreaPicker(QtWidgets.QWidget):
    """Full-screen drag-to-select on the reading monitor."""
    picked = QtCore.Signal(object)

    def __init__(self, mon: dict):
        super().__init__(None, QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint | QtCore.Qt.Tool)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setGeometry(mon["left"], mon["top"], mon["width"], mon["height"])
        self.setCursor(QtCore.Qt.CrossCursor)
        self.a = self.b = None

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 110))
        p.setPen(QtGui.QColor(255, 255, 255))
        f = p.font(); f.setPointSize(14); p.setFont(f)
        p.drawText(self.rect().adjusted(0, 40, 0, 0), QtCore.Qt.AlignHCenter,
                   "Drag over the area where manga pages appear  ·  Esc to cancel  ·  Enter = whole screen")
        if self.a and self.b:
            r = QtCore.QRect(self.a, self.b).normalized()
            p.setCompositionMode(QtGui.QPainter.CompositionMode_Clear); p.fillRect(r, QtCore.Qt.transparent)
            p.setCompositionMode(QtGui.QPainter.CompositionMode_SourceOver)
            p.setPen(QtGui.QPen(QtGui.QColor(90, 160, 255), 3)); p.drawRect(r)
        p.end()

    def mousePressEvent(self, e): self.a = self.b = e.position().toPoint(); self.update()
    def mouseMoveEvent(self, e): self.b = e.position().toPoint(); self.update()

    def mouseReleaseEvent(self, e):
        r = QtCore.QRect(self.a, e.position().toPoint()).normalized()
        self.close()
        if r.width() > 50 and r.height() > 50:
            self.picked.emit([r.x(), r.y(), r.width(), r.height()])

    def keyPressEvent(self, e):
        if e.key() == QtCore.Qt.Key_Escape:
            self.close()
        elif e.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.close(); self.picked.emit(None)


# ============================================================== global hotkeys
class Hotkeys(QtCore.QAbstractNativeEventFilter):
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000

    def __init__(self, bindings: dict):
        super().__init__()
        self.actions = {}
        for i, (key, fn) in enumerate(bindings.items(), start=1):
            if ctypes.windll.user32.RegisterHotKey(None, i, self.MOD_ALT | self.MOD_CONTROL | self.MOD_NOREPEAT,
                                                   ord(key)):
                self.actions[i] = fn
            else:
                print(f"[-] Ctrl+Alt+{key} is already used by another program")

    def nativeEventFilter(self, event_type, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x0312 and msg.wParam in self.actions:  # WM_HOTKEY
            QtCore.QTimer.singleShot(0, self.actions[msg.wParam])
            return True, 0
        return False, 0


# ============================================================== engine
class Engine(QtCore.QObject):
    layers_changed = QtCore.Signal(list)
    status = QtCore.Signal(str, float)

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.enabled = True
        self.rect = pick_monitor(cfg)
        self.pipe = MangaPipeline()
        self.hq = None
        self._hq_load_lock = threading.Lock()
        self.hq_cancel = threading.Event()  # the latest automatic HQ job's; set when the screen moves
        self.hq_auto_running = False
        self._tr_cache = None  # (small gray of a screen, language, its translation): HQ reuses the translation
        self.translator = translate_client.Translator() if translate_client.is_installed() else None
        self.translator_ready = False
        self.reprocess = False      # set to force the current screen to be processed again
        self.shift = ShiftEstimator()
        self.seq = 0
        self.fast_q: queue.Queue = queue.Queue(maxsize=1)
        self.slow_q: queue.Queue = queue.Queue(maxsize=1)
        self.layers: dict[str, Layer] = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        # state shown in the control panel (read by the GUI thread, written by the worker threads)
        self.app_ok, self.fg_app = True, ""
        self.capture_error = None                # last screen-watcher error, until a screenshot works again
        self.tr_state = "missing" if self.translator is None else "off"     # off | starting | ready | failed
        self.hq_state = "missing" if not hqmod.is_available() else "off"    # off | loading | ready | failed
        self.job, self.job_since = None, 0.0     # what the slow worker is doing right now
        self.last_hq_s = None
        self.gpu = None                          # (used GB, total GB) for the whole GPU
        self.previews = PreviewBatch()           # chapter pages captured from a preview grid, translated ahead
        self.preview_progress = None             # (done, total) while translating previews
        self.preview_cancel = threading.Event()
        self.preview_phase = ""
        # color references: pictures you added (outputs/color_refs) + colors picked from the chapter previews
        self.user_refs: list[tuple[Path, np.ndarray]] = []
        self.chapter_refs: list[np.ndarray] = []
        self.refs_version = 0                    # bumped on every change, so the control panel redraws them
        self.last_hq_rgb = None                  # the last high-quality screen, for "use this screen's colors"
        self.reload_refs()
        for target in (self._capture_loop, self._fast_worker, self._slow_worker, self._gpu_poll):
            threading.Thread(target=target, daemon=True).start()
        if self.translator and cfg.translate:
            threading.Thread(target=self._start_translator, daemon=True).start()  # then loads HQ
        else:
            threading.Thread(target=self._preload_hq, daemon=True).start()

    # ---------------------------------------------------------- helpers
    def _update_tr_device(self):
        """Translation models on the GPU (~10x faster than the CPU) unless the high-quality colorizer is loaded or
        about to be: the two don't fit in 8 GB together. The translator switches between pages."""
        hq_expected = (self.hq is not None or self.hq_state == "loading"
                       or (self.cfg.colorize and self.cfg.auto_hq and hqmod.is_available()))
        try:
            translate_client.set_translator_device(not hq_expected)
        except OSError as e:
            print("[-] translator device:", e)

    def _start_translator(self):
        self.tr_state = "starting"
        self.status.emit("Starting translator…", 30)
        self._update_tr_device()
        try:
            self.translator.start()
            self.status.emit("Loading translation models…", 30)
            self.translator.translate(np.full((256, 256, 3), 255, np.uint8))  # load models now, not on page 1
            self.translator_ready, self.tr_state = True, "ready"
            self.reprocess = True  # translate whatever is on screen right now
            self.status.emit("Translator ready", 2)
        except Exception as e:
            print("[-] translator:", e)
            self.tr_state = "failed"
            self.status.emit("Translator failed to start (see outputs/translator.log)", 6)
        # HQ loads after the translator, so it can see how much GPU memory is left and pick its mode
        self._preload_hq()

    def _preload_hq(self):
        if self.cfg.colorize and self.cfg.auto_hq and hqmod.is_available():
            try:
                self._ensure_hq()
            except Exception as e:
                traceback.print_exc()
                self.hq_state = "failed"
                self.status.emit(f"High-quality model failed to load: {e}"[:80], 6)

    def _hq_mode(self) -> str:
        if self.cfg.hq_mode != "auto":
            return self.cfg.hq_mode
        # Measured: the translator grows to ~3.2 GB of GPU memory on text-heavy screens. Next to it the 4-bit model
        # (~4.7 GB peak) overflowed the 8 GB GPU; Windows then spills into system RAM and HQ took 26-33 s instead
        # of 7. Streaming needs ~1.5 GB less and is only ~1 s per screen slower (8 s), so use it with translation.
        return "stream" if self.translator_ready else "auto"

    def _ensure_hq(self, allow_reload: bool = False):
        with self._hq_load_lock:
            want = self._hq_mode()
            if allow_reload and self.hq is not None and (
                    (want == "stream" and self.hq.mode != "stream")       # translation came on after a 4-bit load
                    or (want in hqmod.MODES and self.hq.mode != want)):  # mode changed in the control panel
                self.hq.unload()
                self.hq = None
            if self.hq is None:
                self.hq_state = "loading"
                self._update_tr_device()  # translator off the GPU first
                self.status.emit("Loading high-quality model…", 40)
                try:
                    self.hq = hqmod.HQColorizer(mode=want)
                except Exception:
                    self.hq_state = "failed"
                    raise
                self.hq_state = "ready"
                print(f"[+] High-quality model loaded ({self.hq.mode}, {self.hq.load_seconds:.0f} s)")
                self.status.emit("High quality ready", 2)
        return self.hq

    @staticmethod
    def _put_latest(q: queue.Queue, item):
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        q.put(item)

    def _publish(self):
        order = {"fast": 0, "translated": 1, "hq": 2}
        with self.lock:
            out = sorted(self.layers.values(), key=lambda L: (order[L.kind], L.seq))
        self.layers_changed.emit(out)

    def _colorize(self, rgb: np.ndarray, hq: bool = False, cancel: threading.Event | None = None) -> np.ndarray:
        if not self.cfg.colorize:
            return rgb
        if hq:
            return self._ensure_hq(allow_reload=True).colorize(rgb, self._hq_settings(), reference=self.color_refs(),
                                                               cancel=cancel)
        return self.pipe.colorize(rgb, Settings(size=self.cfg.size, skip_colored=False, fix_skin=self.cfg.fix_skin,
                                                 warm=self.cfg.warm))

    def _hq_settings(self) -> hqmod.HQSettings:
        return hqmod.HQSettings(steps=self.cfg.hq_steps, hint=self.cfg.color_notes, fix_skin=self.cfg.fix_skin,
                                 warm=self.cfg.warm)

    # ---------------------------------------------------------- color references
    def color_refs(self) -> list[np.ndarray] | None:
        """What high quality takes its colors from: your pictures first, then the chapter's."""
        refs = [r for _, r in self.user_refs] + list(self.chapter_refs)
        return refs[:hqmod.REF_MAX] or None

    def reload_refs(self):
        refs = []
        for f in sorted(REF_DIR.glob("*.png")) if REF_DIR.is_dir() else []:
            img = cv2.imread(str(f), cv2.IMREAD_COLOR)
            if img is not None:
                refs.append((f, np.ascontiguousarray(img[..., ::-1])))
        self.user_refs = refs
        self.refs_version += 1

    def add_ref(self, rgb: np.ndarray) -> Path:
        REF_DIR.mkdir(parents=True, exist_ok=True)
        h, w = rgb.shape[:2]
        s = min(1.0, 1200 / max(h, w))  # plenty: it is used at ~0.1 MP
        if s < 1:
            rgb = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
        f = REF_DIR / time.strftime("ref_%Y%m%d_%H%M%S.png")
        n = 1
        while f.exists():
            f, n = REF_DIR / time.strftime(f"ref_%Y%m%d_%H%M%S_{n}.png"), n + 1
        cv2.imwrite(str(f), np.ascontiguousarray(rgb[..., 2::-1]))
        self.reload_refs()
        return f

    def _chapter_colors(self, cancel: threading.Event):
        """The chapter's colors, from its preview pages: a page already in color (a color cover, say) is used as it
        is; otherwise the first pages are colorized in high quality, each with the colors chosen so far, and kept
        as the reference for every page you read after."""
        with self.previews.lock:
            pages = [p for p in self.previews.pages]
        def in_color(rgb):
            return float(((rgb.max(2).astype(np.int16) - rgb.min(2)) > 40).mean()) > 0.10
        refs = [self.pipe.upscale(p.thumb, 4) for p in pages if in_color(p.thumb)][:CHAPTER_REFS]
        todo = [p for p in pages if not in_color(p.thumb)][:CHAPTER_REFS - len(refs)]
        if todo:
            hq = self._ensure_hq()  # no reload here: the screen worker may be using the model right now
            for i, p in enumerate(todo):
                if cancel.is_set():
                    return
                self.preview_progress = (i, len(todo))
                big = p.big if p.big is not None else self.pipe.upscale(p.thumb, 4)
                mine = [r for _, r in self.user_refs]
                refs.append(hq.colorize(big, self._hq_settings(), reference=(mine + refs)[:hqmod.REF_MAX] or None,
                                        cancel=cancel))
                hq.release_scratch()
        self.chapter_refs = refs
        self.refs_version += 1

    def _make_layer(self, frame, out_rgb, kind, seq) -> Layer:
        g = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
        alpha = gray_alpha(frame, self.cfg.gray_threshold)
        # Leave blank paper alone: where the screen is white and our output is still (near-)white, show the
        # original. Keeps margins/backgrounds clean; English text and erased Japanese still get drawn.
        out_white = (out_rgb.min(2) > 232) & ((out_rgb.max(2).astype(np.int16) - out_rgb.min(2)) < 28)
        keep = ~((g > 240) & out_white)
        keep = cv2.dilate(keep.astype(np.uint8), np.ones((3, 3), np.uint8))
        alpha = (alpha * keep).astype(np.uint8)
        return Layer(small_gray(frame), g, to_qimage(out_rgb, alpha), kind, seq)

    # ---------------------------------------------------------- capture / tracking
    def _app_ok(self) -> bool:
        if not self.cfg.apps:
            return True
        name, on_monitor = visible_app(self.rect)
        self.fg_app = name if on_monitor else ""
        return on_monitor and any(a in name for a in self.cfg.apps)

    def _capture_loop(self):
        """Keeps watching the screen whatever happens: an error (a screenshot failing for a moment, say while a
        game switches its display mode) is logged and the watcher starts over, instead of stopping for good
        with the control panel frozen on its last state."""
        last_err = None
        while not self.stop.is_set():
            try:
                self._watch_screen()
            except Exception as e:
                err = f"{type(e).__name__}: {e}"[:200]
                if err != last_err:  # log each different error once
                    traceback.print_exc()
                    print(f"[-] screen watcher restarting after: {err}")
                    last_err = err
                self.capture_error = err
                time.sleep(1)

    def _watch_screen(self):
        last_s, still_since, requested_s, hq_requested_s = None, time.time(), None, None
        area_shape = None
        app_ok, app_checked = True, 0.0
        with mss.MSS() as sct:
            while not self.stop.is_set():
                t0 = time.time()
                if not self.enabled:
                    time.sleep(0.1); continue
                if t0 - app_checked > 0.25:
                    ok, app_checked = self._app_ok(), t0
                    self.app_ok = ok
                    if ok != app_ok:
                        app_ok = ok
                        with self.lock:
                            for L in self.layers.values():
                                L.offset, L.fresh = None, True
                        self._publish()
                        last_s = requested_s = None
                if not app_ok:
                    time.sleep(0.1); continue
                frame = np.asarray(sct.grab(self.rect))[..., 2::-1]  # BGRA -> RGB
                frame = np.ascontiguousarray(frame)
                self.capture_error = None
                cur_s = small_gray(frame)
                cur_f = None
                if cur_s.shape != area_shape:  # capture area changed (Ctrl+Alt+A), even while another app had focus
                    area_shape = cur_s.shape
                    last_s = requested_s = hq_requested_s = None
                moving = last_s is not None and frame_diff(cur_s, last_s) > 0.6
                speed = 0
                if moving:
                    still_since = time.time()
                    self.hq_cancel.set()  # you moved on: drop/stop the automatic HQ job (queued or running)
                    try:
                        (_, sy), _ = cv2.phaseCorrelate(last_s, cur_s)
                        speed = abs(sy) * SMALL
                    except cv2.error:
                        speed = 1e9
                last_s = cur_s

                # slide every layer along with the page (or hide it if it can't be matched)
                changed = False
                with self.lock:
                    for L in self.layers.values():
                        if not (moving or L.fresh):
                            continue  # screen unchanged since this layer was last aligned
                        L.fresh = False
                        if moving and speed > self.cfg.follow_max_speed:
                            off = None
                        else:
                            if cur_f is None:
                                cur_f = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
                            off = (0, 0) if frame_diff(cur_s, L.frame_s) < 0.6 else \
                                self.shift(L.frame_s, cur_s, L.frame_f, cur_f)
                        if off != L.offset:
                            L.offset, changed = off, True
                if changed:
                    self._publish()

                # page has settled on something we haven't processed yet -> process it
                settled = (time.time() - still_since) * 1000 >= self.cfg.settle_ms
                if self.reprocess:
                    self.reprocess, requested_s, hq_requested_s = False, None, None
                if settled and (requested_s is None or frame_diff(cur_s, requested_s) > 0.6):
                    requested_s = cur_s
                    if looks_like_manga(frame, self.cfg.gray_threshold):
                        self.seq += 1
                        self._put_latest(self.fast_q, (self.seq, frame))
                        if self.cfg.translate and self.translator_ready:
                            self._put_latest(self.slow_q, (self.seq, frame, "translated", None))
                # stayed on this screen a while -> redo it in high quality (once per screen)
                if (self.cfg.auto_hq and self.cfg.colorize and self.hq is not None
                        and (time.time() - still_since) * 1000 >= self.cfg.hq_delay_ms
                        and (hq_requested_s is None or frame_diff(cur_s, hq_requested_s) > 0.6)):
                    hq_requested_s = cur_s
                    if looks_like_manga(frame, self.cfg.gray_threshold):
                        self.seq += 1
                        self.hq_cancel = threading.Event()  # one per job, so a queued job can be dropped too
                        self._put_latest(self.slow_q, (self.seq, frame, "hq-auto", self.hq_cancel))
                time.sleep(max(0.0, 1 / 30 - (time.time() - t0)))

    # ---------------------------------------------------------- workers
    def _fast_worker(self):
        while not self.stop.is_set():
            seq, frame = self.fast_q.get()
            try:
                L = self._make_layer(frame, self._colorize(frame), "fast", seq)
                with self.lock:
                    self.layers["fast"] = L
                    # a translated/HQ layer from an older screen stays only where it still matches
                self._publish()
                if self.cfg.translate:
                    self._from_previews(frame, seq)
            except Exception:
                traceback.print_exc()

    def _from_previews(self, frame: np.ndarray, seq: int):
        """If this screen shows pages translated ahead from their preview thumbnails, show their English now
        (the normal translation still follows and replaces it with sharper lettering)."""
        try:
            r = self.previews.apply(frame)
        except Exception:
            traceback.print_exc()
            return
        if r is None:
            return
        L = self._make_layer(frame, self._colorize(r[0]), "translated", seq)
        with self.lock:
            old = self.layers.get("translated")
            if old is None or old.seq < seq:
                self.layers["translated"] = L
        self._publish()

    # ---------------------------------------------------------- previews: translate a chapter ahead
    def capture_previews(self) -> int:
        """Screenshot of the reading area; its page thumbnails are added (repeats skipped)."""
        with mss.MSS() as sct:
            frame = np.ascontiguousarray(np.asarray(sct.grab(self.rect))[..., 2::-1])
        new = self.previews.capture(frame)
        total, _done = self.previews.counts()
        self.status.emit(f"Captured {new} new page{'s' if new != 1 else ''} ({total} in all)"
                         if new else f"No new pages found ({total} in all)", 3)
        return new

    def translate_previews(self):
        """Prepare the captured pages in a background thread: translate them (if translation is on) and pick the
        chapter's colors from them (if coloring is on)."""
        if self.preview_progress is not None:
            return  # already running
        want_tr = self.cfg.translate and self.translator is not None
        want_col = self.cfg.colorize and hqmod.is_available()
        if not (want_tr or want_col):
            self.status.emit("Turn on Translate or Colorize first", 4)
            return
        self.preview_cancel = threading.Event()
        threading.Thread(target=self._prepare_previews, args=(self.preview_cancel, want_tr, want_col),
                         daemon=True).start()

    def _prepare_previews(self, cancel: threading.Event, want_tr: bool, want_col: bool):
        total, done = self.previews.counts()
        self.preview_progress = (0, max(1, total - done))
        try:
            if want_tr and done < total:
                self.preview_phase = "Translating previews"
                self._translate_previews(cancel)
            if want_col and not cancel.is_set():
                self.preview_phase = "Choosing the chapter's colors"
                self.preview_progress = (0, CHAPTER_REFS)
                t = time.time()
                self._chapter_colors(cancel)
                if not cancel.is_set():
                    print(f"[+] Chapter colors chosen from {len(self.chapter_refs)} preview page"
                          f"{'s' if len(self.chapter_refs) != 1 else ''} ({time.time() - t:.0f} s)")
            if not cancel.is_set():
                self.status.emit("Chapter ready", 3)
                self.hq_cancel.set()
                self.reprocess = True  # redo the screen you're on with the new translation and colors
        except hqmod.Cancelled:
            pass
        except Exception as e:
            traceback.print_exc()
            self.status.emit(f"Preparing the previews failed: {e}"[:80], 5)
        finally:
            self.preview_progress, self.preview_phase = None, ""

    def _translate_previews(self, cancel: threading.Event):
        if self.tr_state in ("off", "failed"):
            self._start_translator_only()
        while self.tr_state == "starting" and not cancel.is_set():
            time.sleep(0.3)
        if self.tr_state != "ready":
            self.status.emit("The translator isn't running: preview translation stopped", 5)
            return
        tr = translate_client.Translator()  # own HTTP session; the server is the same
        source = self.cfg.tr_source
        t = time.time()
        self.previews.translate(lambda rgb: self.pipe.upscale(rgb, 4),
                                lambda rgb: tr.translate(rgb, source=source),
                                progress=lambda i, n: setattr(self, "preview_progress", (i, n)), cancel=cancel)
        if not cancel.is_set():
            total, done = self.previews.counts()
            print(f"[+] Previews translated: {done} of {total} pages ({time.time() - t:.0f} s)")

    def _start_translator_only(self):
        """Start the translator for previews even if live translation is off."""
        self.tr_state = "starting"
        self._update_tr_device()
        try:
            self.translator.start()
            self.translator_ready, self.tr_state = True, "ready"
        except Exception as e:
            print("[-] translator:", e)
            self.tr_state = "failed"

    def clear_previews(self):
        self.preview_cancel.set()
        self.previews.clear()
        if self.chapter_refs:
            self.chapter_refs = []
            self.refs_version += 1
        self.status.emit("Previews cleared", 2)

    def _translated(self, frame: np.ndarray) -> np.ndarray:
        """Translation of this screen, reusing the last one if the screen hasn't changed since."""
        key = small_gray(frame)
        src = self.cfg.tr_source
        c = self._tr_cache
        if c is not None and c[1] == src and frame_diff(c[0], key) < 0.6:
            return c[2]
        out = self.translator.translate(frame, source=src)
        self._tr_cache = (key, src, out)
        return out

    def _slow_worker(self):
        while not self.stop.is_set():
            seq, frame, kind, cancel = self.slow_q.get()
            hq = kind in ("hq", "hq-auto")
            if cancel is not None and cancel.is_set():
                continue  # automatic HQ for a screen you've already scrolled away from
            try:
                t = time.time()
                self.hq_auto_running = cancel is not None
                src = frame
                if self.cfg.translate and self.translator_ready:
                    if kind == "hq":
                        self.status.emit("Translating…", 30)
                    self.job, self.job_since = "Translating", time.time()
                    src = self._translated(frame)
                if hq:
                    self.status.emit("High quality…", 30)
                    self.job, self.job_since = "High quality", time.time()
                out = self._colorize(src, hq=hq, cancel=cancel)
                L = self._make_layer(frame, out, "hq" if hq else kind, seq)
                with self.lock:
                    if hq:
                        self.layers.pop("translated", None)
                    self.layers[L.kind] = L
                self._publish()
                if hq:
                    self.last_hq_rgb = out
                    self.last_hq_s = time.time() - t
                    self.status.emit(f"High quality ({self.last_hq_s:.0f} s)", 1.5)
            except hqmod.Cancelled:
                self.status.emit("", 0)
            except Exception as e:
                traceback.print_exc()
                self.status.emit(f"{kind} failed: {e}"[:80], 5)
            finally:
                self.job = None
                self.hq_auto_running = False
                if hq and self.hq is not None:
                    self.hq.release_scratch()  # leave room for the translator's next page

    def _gpu_poll(self):
        import torch
        while not self.stop.is_set():
            try:
                free, total = torch.cuda.mem_get_info()
                self.gpu = ((total - free) / 2**30, total / 2**30)
            except Exception:
                self.gpu = None
            self.stop.wait(2)

    # ---------------------------------------------------------- actions
    def hq_now(self):
        with mss.MSS() as sct:
            frame = np.ascontiguousarray(np.asarray(sct.grab(self.rect))[..., 2::-1])
        self.seq += 1
        self._put_latest(self.slow_q, (self.seq, frame, "hq", None))
        self.status.emit("High quality queued…", 5)

    def clear(self):
        with self.lock:
            self.layers.clear()
        self._publish()

    def set_rect(self, rect: dict):
        self.rect = rect
        self.clear()


# ============================================================== app
def make_icon(size: int = 64) -> QtGui.QIcon:
    """The rainbow ring (tray, control panel; assets/live_overlay.ico is the same drawing at 256 px)."""
    pm = QtGui.QPixmap(size, size); pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm); p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    g = QtGui.QConicalGradient(32, 32, 0)
    for i, c in enumerate(["#ff5f6d", "#ffc371", "#47e891", "#3fa7ff", "#b37bff", "#ff5f6d"]):
        g.setColorAt(i / 5, QtGui.QColor(c))
    p.setBrush(g); p.setPen(QtCore.Qt.NoPen); p.drawEllipse(4, 4, 56, 56)
    p.setBrush(QtGui.QColor("white")); p.drawEllipse(22, 22, 20, 20); p.end()
    return QtGui.QIcon(pm)


# ============================================================== log (replaces the terminal)
class LogHub(QtCore.QObject):
    """Everything printed (ours, libraries', tracebacks) goes to outputs/live.log; status messages, our own
    lines and errors also go to the control panel."""
    line = QtCore.Signal(str)

    def __init__(self):
        super().__init__()
        self._hist: list[str] = []
        self._lock = threading.Lock()
        LOG_PATH.parent.mkdir(exist_ok=True)
        self._file = open(LOG_PATH, "w", encoding="utf-8", buffering=1)

    def add(self, text: str, when: float | None = None, show: bool = True):
        text = text.rstrip()
        if not text:
            return
        line = f"{time.strftime('%H:%M:%S', time.localtime(when))}  {text}"
        with self._lock:
            self._file.write(line + "\n")
            if show:
                self._hist = (self._hist + [line])[-800:]
        if show:
            self.line.emit(line)

    def history(self) -> list[str]:
        with self._lock:
            return list(self._hist)


# ============================================================== controller (panel, tray and hotkeys share it)
class Controller(QtCore.QObject):
    changed = QtCore.Signal()
    QUIET = {"Translating…", "High quality…", "High quality queued…"}  # too frequent for the activity log

    def __init__(self, app: QtWidgets.QApplication, cfg: Config, hub: LogHub):
        super().__init__()
        self.app, self.cfg, self.hub = app, cfg, hub
        self.icon = make_icon()
        self.engine: Engine | None = None
        self.overlay: Overlay | None = None
        self.panel = None
        self.tray = None
        self.quitting = False
        self.ads = ad_closer.AdCloser(cfg.ad_allow, say=self.hub.add, quarantine=BLOCKED_DIR)

    def start_ad_closer(self):
        if self.cfg.close_ads or self.cfg.block_downloads:
            self.ads.configure(self.cfg.close_ads, self.cfg.block_downloads)
            self._report_ads()

    def _report_ads(self):
        st = self.ads.state
        if self.cfg.close_ads:
            if st == "on":
                self.hub.add("Closing pop-up ad tabs in DuckDuckGo")
            elif st == "other":
                self.hub.add("Pop-up ad tabs: the separate Unaddifier program is running and already closes them")
            elif st == "failed":
                self.hub.add(f"[-] Could not start closing ad tabs: {self.ads.error}")
        if self.cfg.block_downloads:
            if self.ads.dl_state == "on":
                self.hub.add(f"Blocking pop-up downloads into {self.ads.downloads_dir}")
            elif self.ads.dl_state == "failed":
                self.hub.add(f"[-] Could not start blocking pop-up downloads: {self.ads.error}")

    def start_engine(self):
        print("[*] Loading colorizer…")
        self.engine = Engine(self.cfg)
        self.overlay = Overlay()
        self.overlay.place(self.engine.rect)
        print(f"[+] Watching {self.engine.rect['width']}×{self.engine.rect['height']} "
              f"at ({self.engine.rect['left']}, {self.engine.rect['top']})")
        self.engine.layers_changed.connect(self._on_layers)
        self.engine.status.connect(self._on_status)
        self.changed.emit()

    def _on_layers(self, layers):
        self.overlay.layers = layers if self.engine.enabled else []
        self.overlay.update()

    def _on_status(self, text: str, secs: float):
        self.overlay.set_status(text, secs)
        if text and text not in self.QUIET:
            self.hub.add(text)

    def _say(self, text: str):
        self.overlay.set_status(text, 1.5)
        self.hub.add(text)

    def tray_message(self, text: str):
        if self.tray:
            self.tray.showMessage("Live Manga Overlay", text, self.icon, 4000)

    # ---- switches
    def set_enabled(self, on: bool):
        e = self.engine
        if e is None or e.enabled == on:
            return
        e.enabled = on
        if not on:
            e.hq_cancel.set()
            e.clear()
        else:
            e.reprocess = True
        self._say("Overlay ON" if on else "Overlay OFF")
        self.changed.emit()

    def toggle_enabled(self):
        if self.engine:
            self.set_enabled(not self.engine.enabled)

    def set_colorize(self, on: bool):
        if self.cfg.colorize == on:
            return
        self.cfg.colorize = on; self.cfg.save()
        if on and self.cfg.auto_hq and self.engine.tr_state != "starting":
            threading.Thread(target=self.engine._preload_hq, daemon=True).start()
        self.engine._update_tr_device()
        self.engine.hq_cancel.set()
        self.engine.clear()
        self.engine.reprocess = True
        self._say("Colorize ON" if on else "Colorize OFF")
        self.changed.emit()

    def set_translate(self, on: bool):
        e, cfg = self.engine, self.cfg
        if cfg.translate == on:
            return
        cfg.translate = on; cfg.save()
        if on and e.translator and e.tr_state in ("off", "failed"):
            threading.Thread(target=e._start_translator, daemon=True).start()
        if not on:
            with e.lock:
                e.layers.pop("translated", None)
            e._publish()
        e.reprocess = True
        self._say("Translation ON" if on else "Translation OFF")
        self.changed.emit()

    def toggle_translate(self):
        self.set_translate(not self.cfg.translate)

    def set_tr_source(self, source: str):
        if source == self.cfg.tr_source or source not in translate_client.SOURCES:
            return
        self.cfg.tr_source = source; self.cfg.save()
        e = self.engine
        e.preview_cancel.set()
        e.previews.forget_translations()  # translated in the old language
        with e.lock:
            e.layers.pop("translated", None)
        e._publish()
        e.hq_cancel.set()
        e.reprocess = True  # translate (and redo high quality on) the current screen in the new language
        name = translate_client.SOURCES[source][0]
        self._say(f"Translating from {name}")
        if translate_client.SOURCES[source][1] == "nllb":
            self.hub.add(f"The first {name} page loads its translation model (the very first time it is "
                         "downloaded, ~2.5 GB), so it takes longer.")
        self.changed.emit()

    def set_fix_skin(self, on: bool):
        if self.cfg.fix_skin == on:
            return
        self.cfg.fix_skin = on; self.cfg.save()
        if self.engine:
            self.engine.hq_cancel.set()
            self.engine.reprocess = True
        self._say("Fix skin ON" if on else "Fix skin OFF")
        self.changed.emit()

    def set_warm(self, level: int):
        level = max(0, min(2, int(level)))
        if self.cfg.warm == level:
            return
        self.cfg.warm = level; self.cfg.save()
        if self.engine:
            self.engine.hq_cancel.set()
            self.engine.reprocess = True
        self._say("Blue & green to warm: " + WARM_NAMES[level])
        self.changed.emit()

    def set_auto_hq(self, on: bool):
        if self.cfg.auto_hq == on:
            return
        self.cfg.auto_hq = on; self.cfg.save()
        self.engine._update_tr_device()
        if on:
            if self.engine.tr_state != "starting":  # otherwise it loads right after the translator
                threading.Thread(target=self.engine._preload_hq, daemon=True).start()
            self.engine.reprocess = True
        else:
            self.engine.hq_cancel.set()
        self._say("Auto high quality ON" if on else "Auto high quality OFF")
        self.changed.emit()

    def set_close_ads(self, on: bool):
        if self.cfg.close_ads == on and (self.ads.state != "off") == on:
            return
        self.cfg.close_ads = on; self.cfg.save()
        self.ads.configure(self.cfg.close_ads, self.cfg.block_downloads)
        self._report_ads() if on else self.hub.add("Not closing ad tabs")
        self.changed.emit()

    def set_block_downloads(self, on: bool):
        if self.cfg.block_downloads == on and (self.ads.dl_state != "off") == on:
            return
        self.cfg.block_downloads = on; self.cfg.save()
        self.ads.configure(self.cfg.close_ads, self.cfg.block_downloads)
        self._report_ads() if on else self.hub.add("Not blocking pop-up downloads")
        self.changed.emit()

    def set_ad_allow(self, text: str):
        sites = [s for s in (ad_closer.host_of(t) for t in text.replace(";", ",").split(",")) if s]
        if sites != self.cfg.ad_allow:
            self.cfg.ad_allow = sites; self.cfg.save()
            self.ads.allow = list(sites)
            self.hub.add("New tabs always kept for: " + (", ".join(sites) if sites else "(none)"))
            self.changed.emit()

    # ---- color references
    def _refs_changed(self, what: str):
        e = self.engine
        e.refs_version += 1
        e.hq_cancel.set()
        e.reprocess = True  # redo the screen you're on with the new colors
        self._say(what)
        self.changed.emit()

    def add_ref_files(self, paths: list[str]):
        added = 0
        for p in paths:
            img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)  # (imread can't open non-ASCII paths)
            if img is None:
                self.hub.add(f"[-] Not a picture: {Path(p).name}")
                continue
            self.engine.add_ref(np.ascontiguousarray(img[..., ::-1]))
            added += 1
        if added:
            self._refs_changed(f"Added {added} color reference{'s' if added != 1 else ''}")

    def paste_ref(self):
        """A picture copied in the browser (right-click > Copy image), or picture files copied in Explorer."""
        cb = QtWidgets.QApplication.clipboard()
        md = cb.mimeData()
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md and md.hasUrls() else []
        if files:
            self.add_ref_files(files)
            return
        img = cb.image()
        if img.isNull():
            self._say("Nothing to paste: copy a picture first (right-click it in the browser > Copy image)")
            return
        self.engine.add_ref(qimage_to_rgb(img))
        self._refs_changed("Added the copied picture as a color reference")

    def ref_from_screen(self):
        rgb = self.engine.last_hq_rgb
        if rgb is None:
            self._say("No high-quality screen yet: wait for one (or press High quality now), then try again")
            return
        self.engine.add_ref(rgb)
        self._refs_changed("This screen's colors are now a color reference")

    def remove_ref(self, path):
        try:
            Path(path).unlink()
        except OSError as e:
            self.hub.add(f"[-] Could not remove {Path(path).name}: {e}")
        self.engine.reload_refs()
        self._refs_changed("Color reference removed")

    def clear_refs(self):
        for f, _ in self.engine.user_refs:
            try:
                f.unlink()
            except OSError:
                pass
        self.engine.reload_refs()
        self._refs_changed("Color references cleared")

    def set_color_notes(self, text: str):
        text = " ".join(text.split())
        if text == self.cfg.color_notes:
            return
        self.cfg.color_notes = text; self.cfg.save()
        self._refs_changed("Color notes saved" if text else "Color notes cleared")
        if text:
            self.hub.add("New color notes: the next high-quality screen takes about half a minute longer (once)")

    # ---- this screen
    def hq_now(self):
        if self.engine:
            self.engine.hq_now()

    # ---- chapter previews
    def capture_previews(self):
        if self.engine:
            self.engine.capture_previews()

    def translate_previews(self):
        if self.engine:
            self.engine.translate_previews()

    def clear_previews(self):
        if self.engine:
            self.engine.clear_previews()

    def redo(self):
        if self.engine:
            self.engine.hq_cancel.set()
            self.engine.reprocess = True

    def clear(self):
        if self.engine:
            self.engine.hq_cancel.set()
            self.engine.clear()

    # ---- where to read
    def monitor_choices(self) -> list[tuple[int, str]]:
        with mss.MSS() as s:
            mons = s.monitors[1:]
        auto = pick_monitor(Config())
        out = [(0, f"Automatic: {auto['width']}×{auto['height']}")]
        for i, m in enumerate(mons, start=1):
            shape = "portrait" if m["height"] > m["width"] else "landscape"
            out.append((i, f"{i}: {m['width']}×{m['height']} {shape}"))
        return out

    def _apply_rect(self):
        self.engine.set_rect(pick_monitor(self.cfg))
        self.overlay.place(self.engine.rect)
        self.engine.reprocess = True
        self.changed.emit()

    def set_monitor(self, idx: int):
        if idx == self.cfg.monitor:
            return
        self.cfg.monitor, self.cfg.area = idx, None
        self.cfg.save()
        self._apply_rect()
        self._say(f"Reading on {'the automatic monitor' if idx == 0 else f'monitor {idx}'}")

    def whole_screen(self):
        self.cfg.area = None; self.cfg.save()
        self._apply_rect()
        self._say("Reading area: whole screen")

    def pick_area(self):
        picker = AreaPicker(pick_monitor(Config(monitor=self.cfg.monitor)))

        def done(area):
            self.cfg.area = area; self.cfg.save()
            self._apply_rect()
            self._say("Reading area set" if area else "Reading area: whole screen")

        picker.picked.connect(done)
        picker.show(); picker.activateWindow(); picker.setFocus()
        self._picker = picker  # keep alive

    def set_apps(self, text: str):
        apps = [a.strip().lower().removesuffix(".exe") for a in text.split(",") if a.strip()]
        if apps != self.cfg.apps:
            self.cfg.apps = apps; self.cfg.save()
            self.hub.add("Works in: " + (", ".join(apps) if apps else "any program"))
            self.changed.emit()

    # ---- high-quality settings
    def set_hq_delay(self, secs: float):
        self.cfg.hq_delay_ms = int(round(secs * 1000)); self.cfg.save()

    def set_hq_steps(self, n: int):
        if n != self.cfg.hq_steps:
            self.cfg.hq_steps = int(n); self.cfg.save()
            self.hub.add(f"High quality: {n} steps")

    def set_hq_mode(self, mode: str):
        if mode != self.cfg.hq_mode:
            self.cfg.hq_mode = mode; self.cfg.save()
            self.hub.add(f"High-quality memory mode: {mode} (switches at the next high-quality screen)")

    # ---- window
    def show_panel(self):
        if self.panel:
            self.panel.bring_up()

    def save_panel(self, geometry: list):
        if geometry != self.cfg.panel:
            self.cfg.panel = geometry; self.cfg.save()

    def quit(self):
        """Quit for real: stop the translator, end the event loop; main() then ends the process.
        (QApplication.quit() alone isn't enough in Qt 6: it first asks every window to close, and the control
        panel refuses, since closing it normally just hides it to the tray. The process stayed alive, invisible,
        and a new start then only "showed" it.)"""
        self.quitting = True
        if self.panel and self.panel.isVisible():
            self.save_panel(self.panel.geometry_list())
        if self.engine:
            self.engine.stop.set()
            self.engine.preview_cancel.set()
            self.engine.hq_cancel.set()
            if self.engine.translator:
                self.engine.translator.stop()
        self.ads.stop()  # removes the mouse hook and frees the Unaddifier lock
        if self.tray:
            self.tray.hide()
        self.app.exit(0)


def build_tray(ctl: Controller) -> QtWidgets.QSystemTrayIcon:
    tray = QtWidgets.QSystemTrayIcon(ctl.icon)
    tray.setToolTip("Live Manga Overlay (click for the control panel)")
    menu = QtWidgets.QMenu()
    menu.addAction("Control panel…   (Ctrl+Alt+P)").triggered.connect(ctl.show_panel)
    menu.addSeparator()
    acts = {}
    for key, text, fn in (("on", "Overlay on   (Ctrl+Alt+C)", ctl.set_enabled),
                          ("col", "Colorize", ctl.set_colorize),
                          ("tr", "Translate to English   (Ctrl+Alt+T)", ctl.set_translate),
                          ("hq", "High quality when I stay on a screen", ctl.set_auto_hq),
                          ("skin", "Fix skin", ctl.set_fix_skin),
                          ("ads", "Close pop-up ad tabs (DuckDuckGo)", ctl.set_close_ads),
                          ("dl", "Block pop-up downloads (DuckDuckGo)", ctl.set_block_downloads)):
        a = menu.addAction(text); a.setCheckable(True); a.toggled.connect(fn); acts[key] = a
    warm_menu = menu.addMenu("Turn blue and green warmer")
    warm_group = QtGui.QActionGroup(warm_menu)
    warm_acts = []
    for i, name in enumerate(WARM_NAMES):
        a = warm_menu.addAction(name); a.setCheckable(True); warm_group.addAction(a)
        a.triggered.connect(lambda _=False, i=i: ctl.set_warm(i)); warm_acts.append(a)
    src_menu = menu.addMenu("Translate from")
    src_group = QtGui.QActionGroup(src_menu)
    src_acts = {}
    for code, (name, _model) in translate_client.SOURCES.items():
        a = src_menu.addAction(name); a.setCheckable(True); src_group.addAction(a)
        a.triggered.connect(lambda _=False, c=code: ctl.set_tr_source(c)); src_acts[code] = a
    menu.addSeparator()
    menu.addAction("High-quality colorize this screen now   (Ctrl+Alt+H)").triggered.connect(ctl.hq_now)
    menu.addAction("Select reading area…   (Ctrl+Alt+A)").triggered.connect(ctl.pick_area)
    menu.addSeparator()
    menu.addAction("Capture chapter previews   (Ctrl+Alt+V)").triggered.connect(ctl.capture_previews)
    menu.addAction("Prepare captured previews   (Ctrl+Alt+B)").triggered.connect(ctl.translate_previews)
    menu.addSeparator()
    menu.addAction("Quit   (Ctrl+Alt+Q)").triggered.connect(ctl.quit)

    def sync():
        e, cfg = ctl.engine, ctl.cfg
        for key, val in (("on", bool(e and e.enabled)), ("col", cfg.colorize), ("tr", cfg.translate),
                         ("hq", cfg.auto_hq), ("skin", cfg.fix_skin), ("ads", cfg.close_ads),
                         ("dl", cfg.block_downloads)):
            acts[key].blockSignals(True); acts[key].setChecked(val); acts[key].blockSignals(False)
        if cfg.tr_source in src_acts:
            src_acts[cfg.tr_source].setChecked(True)
        if 0 <= cfg.warm < len(warm_acts):
            warm_acts[cfg.warm].setChecked(True)
        if e:
            acts["tr"].setEnabled(e.translator is not None)
            src_menu.setEnabled(e.translator is not None)
            acts["hq"].setEnabled(e.hq_state != "missing")

    ctl.changed.connect(sync)
    sync()
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: ctl.show_panel()
                           if reason == QtWidgets.QSystemTrayIcon.Trigger else None)
    tray._menu = menu  # keep alive
    return tray


SINGLE_INSTANCE = "mangacolorer-live-overlay"


def already_running() -> bool:
    """If the overlay is already running, ask it to show its control panel and return True."""
    from PySide6 import QtNetwork
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def listen_for_second_launch(ctl: Controller):
    from PySide6 import QtNetwork
    QtNetwork.QLocalServer.removeServer(SINGLE_INSTANCE)
    server = QtNetwork.QLocalServer()
    server.newConnection.connect(lambda: (server.nextPendingConnection(), ctl.show_panel()))
    server.listen(SINGLE_INSTANCE)
    return server


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    if already_running():
        return
    hub = LogHub()
    sys.stdout.attach(hub)
    sys.stderr.attach(hub)
    cfg = Config.load()
    ctl = Controller(app, cfg, hub)
    server = listen_for_second_launch(ctl)

    from mangacolor.live_panel import ControlPanel
    panel = ControlPanel(ctl)
    ctl.panel = panel
    panel.place(cfg.panel, pick_monitor(cfg))
    panel.show()
    app.processEvents()

    try:
        ctl.start_engine()
    except Exception as e:
        traceback.print_exc()
        QtWidgets.QMessageBox.critical(panel, "Live Manga Overlay", f"Could not start the colorizer:\n\n{e}\n\n"
                                       f"Details are in {LOG_PATH}")
        return

    ctl.tray = build_tray(ctl)
    ctl.tray.show()
    ctl.start_ad_closer()
    hot = Hotkeys({"C": ctl.toggle_enabled, "T": ctl.toggle_translate, "H": ctl.hq_now, "A": ctl.pick_area,
                   "P": ctl.show_panel, "Q": ctl.quit, "V": ctl.capture_previews, "B": ctl.translate_previews})
    app.installNativeEventFilter(hot)
    app._keep = (hot, server, panel, ctl)
    app.exec()
    # Quit pressed (or Ctrl+Alt+Q): end the process now. The translator is already stopped; waiting for the
    # worker threads and CUDA to wind down could leave an invisible process behind.
    server.close()
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # no console when started with pythonw: leave the error where the user can find it
        LOG_PATH.parent.mkdir(exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(traceback.format_exc())
        ctypes.windll.user32.MessageBoxW(None, traceback.format_exc()[-1500:], "Live Manga Overlay failed", 0x10)
        raise
