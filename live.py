"""Live Manga Overlay: colorizes (and translates JA->EN) whatever manga is on your vertical monitor, in any
browser (DuckDuckGo included), as you read.

How it works
  * Screen capture of the reading monitor (~30 fps). The overlay window is excluded from capture
    (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE), so we always see the original page underneath.
  * The overlay is a transparent, click-through, always-on-top window: mouse wheel / clicks go to the browser.
  * While you scroll, the last processed result is slid along with the page (scroll offset measured by
    phase correlation, refined to the exact pixel), so colors stay glued to the art.
  * When the page stops moving, the screen is colorized (fast mode, ~0.3 s); translation runs in the
    background (a few seconds) and replaces it when ready.
  * Only grayscale regions are painted: colored UI, thumbnails and ads are left untouched.

Hotkeys (also in the tray icon menu)
  Ctrl+Alt+C  overlay on/off            Ctrl+Alt+T  translation on/off
  Ctrl+Alt+H  High-quality colorize the current screen (~15 s)
  Ctrl+Alt+A  select the reading area   Ctrl+Alt+Q  quit
"""
from __future__ import annotations

import os

os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"   # 1 Qt pixel == 1 physical pixel, same as screen capture
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import ctypes
import json
import queue
import sys
import threading
import time
import traceback
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import mss
import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from mangacolor import hq as hqmod  # noqa: E402
from mangacolor import translate_client  # noqa: E402
from mangacolor.pipeline import MangaPipeline, Settings  # noqa: E402

CONFIG_PATH = ROOT / "live_config.json"
WDA_EXCLUDEFROMCAPTURE = 0x11
SMALL = 4            # shift estimation works on a 1/4-size copy, then is refined at full resolution


# ============================================================== config
@dataclass
class Config:
    monitor: int = 0                    # mss monitor index (1-based); 0 = auto (first portrait monitor)
    area: list | None = None            # [x, y, w, h] within the monitor; None = whole monitor
    colorize: bool = True
    translate: bool = True
    size: int = 576                     # fast colorizer working width
    gray_threshold: int = 22            # max channel spread for a pixel to count as "grayscale manga"
    follow_max_speed: int = 60          # px per frame: faster scrolling hides the overlay until it settles
    settle_ms: int = 120                # how long the page must be still before (re)processing
    # Only active while one of these programs is the focused window on the reading monitor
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


def foreground_app(rect: dict) -> tuple[str, bool]:
    """(exe name of the focused window, whether that window overlaps the reading area by >= 30%)."""
    hwnd = _user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = ""
    h = _kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        buf, size = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            name = os.path.basename(buf.value).lower()
        _kernel32.CloseHandle(h)
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    ix = max(0, min(r.right, rect["left"] + rect["width"]) - max(r.left, rect["left"]))
    iy = max(0, min(r.bottom, rect["top"] + rect["height"]) - max(r.top, rect["top"]))
    return name, ix * iy >= 0.3 * rect["width"] * rect["height"]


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
        for target in (self._capture_loop, self._fast_worker, self._slow_worker):
            threading.Thread(target=target, daemon=True).start()
        if self.translator and cfg.translate:
            threading.Thread(target=self._start_translator, daemon=True).start()

    # ---------------------------------------------------------- helpers
    def _start_translator(self):
        self.status.emit("Starting translator…", 30)
        try:
            self.translator.start()
            self.status.emit("Loading translation models…", 30)
            self.translator.translate(np.full((256, 256, 3), 255, np.uint8))  # load models now, not on page 1
            self.translator_ready = True
            self.reprocess = True  # translate whatever is on screen right now
            self.status.emit("Translator ready", 2)
        except Exception as e:
            print("[-] translator:", e)
            self.status.emit("Translator failed to start (see outputs/translator.log)", 6)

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

    def _colorize(self, rgb: np.ndarray, hq: bool = False) -> np.ndarray:
        if not self.cfg.colorize:
            return rgb
        if hq:
            if self.hq is None:
                self.status.emit("Loading high-quality model (~30 s)…", 40)
                self.hq = hqmod.HQColorizer(low_vram=self.translator is not None)
            return self.hq.colorize(rgb, hqmod.HQSettings())
        return self.pipe.colorize(rgb, Settings(size=self.cfg.size, skip_colored=False))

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
        name, on_monitor = foreground_app(self.rect)
        return on_monitor and any(a in name for a in self.cfg.apps)

    def _capture_loop(self):
        last_s, still_since, requested_s = None, time.time(), None
        app_ok, app_checked = True, 0.0
        with mss.MSS() as sct:
            while not self.stop.is_set():
                t0 = time.time()
                if not self.enabled:
                    time.sleep(0.1); continue
                if t0 - app_checked > 0.25:
                    ok, app_checked = self._app_ok(), t0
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
                cur_s = small_gray(frame)
                cur_f = None
                moving = last_s is not None and float(np.abs(cur_s - last_s).mean()) > 0.6
                speed = 0
                if moving:
                    still_since = time.time()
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
                            off = (0, 0) if float(np.abs(cur_s - L.frame_s).mean()) < 0.6 else \
                                self.shift(L.frame_s, cur_s, L.frame_f, cur_f)
                        if off != L.offset:
                            L.offset, changed = off, True
                if changed:
                    self._publish()

                # page has settled on something we haven't processed yet -> process it
                settled = (time.time() - still_since) * 1000 >= self.cfg.settle_ms
                if self.reprocess:
                    self.reprocess, requested_s = False, None
                if settled and (requested_s is None or float(np.abs(cur_s - requested_s).mean()) > 0.6):
                    requested_s = cur_s
                    if looks_like_manga(frame, self.cfg.gray_threshold):
                        self.seq += 1
                        self._put_latest(self.fast_q, (self.seq, frame))
                        if self.cfg.translate and self.translator_ready:
                            self._put_latest(self.slow_q, (self.seq, frame, "translated"))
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
            except Exception:
                traceback.print_exc()

    def _slow_worker(self):
        while not self.stop.is_set():
            seq, frame, kind = self.slow_q.get()
            try:
                t = time.time()
                src = frame
                if self.cfg.translate and self.translator_ready:
                    if kind == "hq":
                        self.status.emit("Translating…", 30)
                    src = self.translator.translate(frame)
                if kind == "hq":
                    self.status.emit("High-quality colorizing… (~15 s)", 60)
                out = self._colorize(src, hq=(kind == "hq"))
                L = self._make_layer(frame, out, kind, seq)
                with self.lock:
                    if kind == "hq":
                        self.layers.pop("translated", None)
                    self.layers[kind] = L
                self._publish()
                if kind == "hq":
                    self.status.emit(f"High quality done ({time.time() - t:.0f}s)", 3)
            except Exception as e:
                traceback.print_exc()
                self.status.emit(f"{kind} failed: {e}"[:80], 5)

    # ---------------------------------------------------------- actions
    def hq_now(self):
        with mss.MSS() as sct:
            frame = np.ascontiguousarray(np.asarray(sct.grab(self.rect))[..., 2::-1])
        self.seq += 1
        self._put_latest(self.slow_q, (self.seq, frame, "hq"))
        self.status.emit("High quality queued…", 5)

    def clear(self):
        with self.lock:
            self.layers.clear()
        self._publish()

    def set_rect(self, rect: dict):
        self.rect = rect
        self.clear()


# ============================================================== app
def make_icon() -> QtGui.QIcon:
    pm = QtGui.QPixmap(64, 64); pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm); p.setRenderHint(QtGui.QPainter.Antialiasing)
    g = QtGui.QConicalGradient(32, 32, 0)
    for i, c in enumerate(["#ff5f6d", "#ffc371", "#47e891", "#3fa7ff", "#b37bff", "#ff5f6d"]):
        g.setColorAt(i / 5, QtGui.QColor(c))
    p.setBrush(g); p.setPen(QtCore.Qt.NoPen); p.drawEllipse(4, 4, 56, 56)
    p.setBrush(QtGui.QColor("white")); p.drawEllipse(22, 22, 20, 20); p.end()
    return QtGui.QIcon(pm)


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    cfg = Config.load()
    print("[*] Loading colorizer…")
    engine = Engine(cfg)
    overlay = Overlay()
    overlay.place(engine.rect)
    print(f"[+] Watching {engine.rect}")

    def on_layers(layers):
        overlay.layers = layers if engine.enabled else []
        overlay.update()

    engine.layers_changed.connect(on_layers)
    engine.status.connect(overlay.set_status)

    # ---- actions
    def toggle_enabled():
        engine.enabled = not engine.enabled
        act_on.setChecked(engine.enabled)
        if not engine.enabled:
            engine.clear()
        overlay.set_status("Overlay ON" if engine.enabled else "Overlay OFF", 1.5)

    def toggle_translate():
        cfg.translate = not cfg.translate; cfg.save()
        act_tr.setChecked(cfg.translate)
        if cfg.translate and engine.translator and not engine.translator_ready:
            threading.Thread(target=engine._start_translator, daemon=True).start()
        if not cfg.translate:
            with engine.lock:
                engine.layers.pop("translated", None)
            engine._publish()
        engine.reprocess = True
        overlay.set_status("Translation ON" if cfg.translate else "Translation OFF", 1.5)

    def toggle_colorize():
        cfg.colorize = not cfg.colorize; cfg.save()
        act_col.setChecked(cfg.colorize)
        engine.clear()
        engine.reprocess = True

    def pick_area():
        with mss.MSS() as s:
            mons = s.monitors[1:]
        base = Config(monitor=cfg.monitor)  # whole monitor rect
        mon = pick_monitor(base)
        picker = AreaPicker(mon)

        def done(area):
            cfg.area = area; cfg.save()
            engine.set_rect(pick_monitor(cfg)); overlay.place(engine.rect)
            overlay.set_status("Reading area set" if area else "Reading area: whole screen", 2)

        picker.picked.connect(done)
        picker.show(); picker.activateWindow(); picker.setFocus()
        app._picker = picker  # keep alive

    def quit_app():
        engine.stop.set()
        if engine.translator:
            engine.translator.stop()
        tray.hide()
        app.quit()

    # ---- tray
    tray = QtWidgets.QSystemTrayIcon(make_icon())
    tray.setToolTip("Live Manga Overlay")
    menu = QtWidgets.QMenu()
    act_on = menu.addAction("Overlay on   (Ctrl+Alt+C)"); act_on.setCheckable(True); act_on.setChecked(True)
    act_on.triggered.connect(lambda: toggle_enabled())
    act_col = menu.addAction("Colorize"); act_col.setCheckable(True); act_col.setChecked(cfg.colorize)
    act_col.triggered.connect(lambda: toggle_colorize())
    act_tr = menu.addAction("Translate Japanese → English   (Ctrl+Alt+T)"); act_tr.setCheckable(True)
    act_tr.setChecked(cfg.translate); act_tr.setEnabled(engine.translator is not None)
    act_tr.triggered.connect(lambda: toggle_translate())
    menu.addSeparator()
    menu.addAction("High-quality colorize this screen   (Ctrl+Alt+H)").triggered.connect(engine.hq_now)
    menu.addAction("Select reading area…   (Ctrl+Alt+A)").triggered.connect(pick_area)
    menu.addSeparator()
    menu.addAction("Quit   (Ctrl+Alt+Q)").triggered.connect(quit_app)
    tray.setContextMenu(menu)
    tray.show()
    tray.showMessage("Live Manga Overlay", "Running. Scroll manga on your vertical monitor. "
                     "Right-click this icon for options.", make_icon(), 4000)

    hot = Hotkeys({"C": toggle_enabled, "T": toggle_translate, "H": engine.hq_now, "A": pick_area, "Q": quit_app})
    app.installNativeEventFilter(hot)
    app._keep = (hot, tray, menu, overlay, engine)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
