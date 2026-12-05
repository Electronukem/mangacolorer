"""Control panel for the live overlay: one window with its status, switches, actions, settings and log.

Put it on any monitor; it remembers where it was. Closing it hides it to the tray (the overlay keeps running).
It only talks to the `Controller` in live.py, which the tray menu and the hotkeys use too.
"""
from __future__ import annotations

import time

from PySide6 import QtCore, QtGui, QtWidgets

from mangacolor.translate_client import SOURCES

STEPS = [(2, "2 steps · ~8 s (recommended)"),
         (3, "3 steps · ~11 s"),
         (4, "4 steps · ~14 s, most refined")]
MODES = [("auto", "Automatic (recommended)"),
         ("nf4", "4-bit · fastest, more GPU memory"),
         ("stream", "Streamed · least GPU memory")]
MODE_NAMES = {"nf4": "4-bit", "stream": "streamed", "fp8": "8-bit"}

GREEN, AMBER, RED, GREY, BLUE = "#3ccf7a", "#f0b443", "#ef5b5b", "#7d8590", "#58a6ff"

STYLE = """
QWidget { background: #16181d; color: #e6e8eb; font-size: 10pt; }
QGroupBox { border: 1px solid #2c313a; border-radius: 8px; margin-top: 14px; padding: 10px 10px 8px 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #9aa4b2; font-weight: bold; }
QPushButton { background: #252a33; border: 1px solid #353c48; border-radius: 6px; padding: 7px 10px; }
QPushButton:hover { background: #2e3540; }
QPushButton:pressed { background: #1f242c; }
QPushButton:disabled { color: #5c6470; }
QPushButton#primary { background: #2d5bd6; border-color: #3d6bea; font-weight: bold; }
QPushButton#primary:hover { background: #3a68e4; }
QPushButton#primary:disabled { background: #252a33; border-color: #353c48; color: #5c6470; font-weight: normal; }
QPushButton#danger:hover { background: #5a2626; border-color: #7a3434; }
QComboBox, QDoubleSpinBox, QLineEdit { background: #1f232a; border: 1px solid #353c48; border-radius: 5px;
                                       padding: 4px 6px; font-size: 10pt; }
QComboBox QAbstractItemView { background: #1f232a; selection-background-color: #2d5bd6; }
QPlainTextEdit { background: #0f1115; border: 1px solid #2c313a; border-radius: 6px;
                 font-family: Consolas, monospace; font-size: 9pt; color: #b8c0cc; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #353c48; border-radius: 3px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
QProgressBar { background: #1f232a; border: 1px solid #353c48; border-radius: 5px; text-align: center;
               height: 16px; font-size: 9pt; }
QProgressBar::chunk { background: #2d5bd6; border-radius: 4px; }
QLabel#state { font-size: 15pt; font-weight: bold; }
QLabel#muted { color: #9aa4b2; }
QLabel#key { color: #7d8590; font-size: 9pt; }
"""


class Switch(QtWidgets.QAbstractButton):
    """On/off switch with a sliding knob."""

    def __init__(self, text: str):
        super().__init__()
        self.setCheckable(True)
        self.setText(text)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def sizeHint(self):
        fm = self.fontMetrics()
        return QtCore.QSize(int(fm.height() * 1.9) + 14 + fm.horizontalAdvance(self.text()), fm.height() + 10)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        h = self.fontMetrics().height()
        track = QtCore.QRectF(1, (self.height() - h) / 2, h * 1.9, h)
        on, enabled = self.isChecked(), self.isEnabled()
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor("#2d5bd6" if on and enabled else "#2a3a66" if on else "#353c48"))
        p.drawRoundedRect(track, h / 2, h / 2)
        d = h - 6
        x = track.right() - d - 3 if on else track.left() + 3
        p.setBrush(QtGui.QColor("#ffffff" if enabled else "#7d8590"))
        p.drawEllipse(QtCore.QRectF(x, track.top() + 3, d, d))
        p.setPen(QtGui.QColor("#e6e8eb" if enabled else "#5c6470"))
        p.drawText(QtCore.QRectF(track.right() + 10, 0, self.width(), self.height()),
                   QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, self.text())
        p.end()


class Row(QtWidgets.QWidget):
    """'● Name ........ text' status line."""

    def __init__(self, name: str):
        super().__init__()
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 1, 0, 1)
        self.dot = QtWidgets.QLabel("●")
        self.dot.setFixedWidth(self.dot.fontMetrics().horizontalAdvance("●") + 6)
        lab = QtWidgets.QLabel(name)
        lab.setObjectName("muted")
        lab.setFixedWidth(max(lab.fontMetrics().horizontalAdvance(t) for t in ("Reading area", "GPU memory",
                                                                               "High quality")) + 16)
        self.text = QtWidgets.QLabel("")
        lay.addWidget(self.dot)
        lay.addWidget(lab)
        lay.addWidget(self.text, 1)

    def set(self, color: str, text: str):
        self.dot.setStyleSheet(f"color: {color};")
        self.text.setText(text)


def with_key(widget: QtWidgets.QWidget, key: str) -> QtWidgets.QWidget:
    w = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(widget, 1)
    k = QtWidgets.QLabel(key)
    k.setObjectName("key")
    lay.addWidget(k)
    return w


class ControlPanel(QtWidgets.QWidget):
    def __init__(self, ctl):
        super().__init__(None, QtCore.Qt.Window)
        self.ctl = ctl
        self.setWindowTitle("Manga Overlay")
        self.setWindowIcon(ctl.icon)
        self.setStyleSheet(STYLE)
        self._hide_hint_shown = False

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 6, 12, 12)
        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(12)
        outer.addLayout(cols, 1)
        left, right = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        root = left

        # ---- status
        box = QtWidgets.QGroupBox("Status")
        v = QtWidgets.QVBoxLayout(box)
        self.state = QtWidgets.QLabel("Starting…")
        self.state.setObjectName("state")
        self.detail = QtWidgets.QLabel("")
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(self.detail.fontMetrics().lineSpacing() * 2 + 4)
        self.detail.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        v.addWidget(self.state)
        v.addWidget(self.detail)
        v.addSpacing(4)
        self.r_color, self.r_tr, self.r_hq, self.r_area = (Row("Colorizer"), Row("Translator"),
                                                           Row("High quality"), Row("Reading area"))
        for r in (self.r_color, self.r_tr, self.r_hq, self.r_area):
            v.addWidget(r)
        gpu_row = Row("GPU memory")
        self.gpu = QtWidgets.QProgressBar()
        self.gpu.setRange(0, 1000)
        gpu_row.layout().replaceWidget(gpu_row.text, self.gpu)
        gpu_row.text.hide()
        gpu_row.dot.setStyleSheet("color: transparent;")
        v.addWidget(gpu_row)
        root.addWidget(box)

        # ---- switches
        box = QtWidgets.QGroupBox("Switches")
        v = QtWidgets.QVBoxLayout(box)
        self.c_on = Switch("Overlay on")
        self.c_col = Switch("Colorize")
        self.c_tr = Switch("Translate to English")
        self.c_hq = Switch("High quality when I stay on a screen")
        self.c_on.toggled.connect(ctl.set_enabled)
        self.c_col.toggled.connect(ctl.set_colorize)
        self.c_tr.toggled.connect(ctl.set_translate)
        self.c_hq.toggled.connect(ctl.set_auto_hq)
        v.addWidget(with_key(self.c_on, "Ctrl+Alt+C"))
        v.addWidget(self.c_col)
        v.addWidget(with_key(self.c_tr, "Ctrl+Alt+T"))
        src = QtWidgets.QHBoxLayout()
        src.setContentsMargins(int(self.c_tr.fontMetrics().height() * 1.9) + 11, 0, 0, 4)
        lab = QtWidgets.QLabel("from")
        lab.setObjectName("muted")
        self.src = QtWidgets.QComboBox()
        for code, (name, _model) in SOURCES.items():
            self.src.addItem(name, code)
        self.src.setToolTip("The language of the manga. Japanese uses the Sugoi model, Chinese uses NLLB-200.")
        self.src.activated.connect(lambda i: ctl.set_tr_source(self.src.itemData(i)))
        src.addWidget(lab)
        src.addWidget(self.src)
        src.addStretch(1)
        v.addLayout(src)
        v.addWidget(self.c_hq)
        root.addWidget(box)

        # ---- actions
        box = QtWidgets.QGroupBox("This screen")
        g = QtWidgets.QGridLayout(box)
        self.b_hq = QtWidgets.QPushButton("✨  High quality now")
        self.b_hq.setObjectName("primary")
        self.b_hq.setToolTip("Redo the current screen with the high-quality model right away (Ctrl+Alt+H)")
        self.b_redo = QtWidgets.QPushButton("↻  Redo")
        self.b_redo.setToolTip("Colorize (and translate) the current screen again")
        self.b_clear = QtWidgets.QPushButton("Clear colors")
        self.b_clear.setToolTip("Remove the colors until the page moves or you press Redo")
        self.b_hq.clicked.connect(ctl.hq_now)
        self.b_redo.clicked.connect(ctl.redo)
        self.b_clear.clicked.connect(ctl.clear)
        g.addWidget(self.b_hq, 0, 0, 1, 2)
        g.addWidget(self.b_redo, 1, 0)
        g.addWidget(self.b_clear, 1, 1)
        root.addWidget(box)

        # ---- chapter previews: translate a chapter ahead from its page thumbnails
        box = QtWidgets.QGroupBox("Chapter previews")
        g = QtWidgets.QGridLayout(box)
        self.pv_help = QtWidgets.QLabel("On a page of thumbnails: capture, scroll, capture again… then translate. "
                                        "When you read those pages, their English shows up right away.")
        self.pv_help.setObjectName("muted")
        self.pv_help.setWordWrap(True)
        self.pv_state = QtWidgets.QLabel("No pages captured")
        self.b_pv_cap = QtWidgets.QPushButton("📷  Capture previews")
        self.b_pv_cap.setToolTip("Screenshot the reading area and keep every page thumbnail in it (Ctrl+Alt+V)")
        self.b_pv_tr = QtWidgets.QPushButton("Translate previews")
        self.b_pv_tr.setObjectName("primary")
        self.b_pv_tr.setToolTip("Translate all captured pages in the background (Ctrl+Alt+B)")
        self.b_pv_clear = QtWidgets.QPushButton("Clear")
        self.b_pv_clear.setToolTip("Forget the captured pages (for example before the next chapter)")
        self.b_pv_cap.clicked.connect(ctl.capture_previews)
        self.b_pv_tr.clicked.connect(ctl.translate_previews)
        self.b_pv_clear.clicked.connect(ctl.clear_previews)
        g.addWidget(self.pv_help, 0, 0, 1, 3)
        g.addWidget(self.pv_state, 1, 0, 1, 3)
        g.addWidget(self.b_pv_cap, 2, 0)
        g.addWidget(self.b_pv_tr, 2, 1)
        g.addWidget(self.b_pv_clear, 2, 2)
        root.addWidget(box)
        root.addStretch(1)
        root = right

        box = QtWidgets.QGroupBox("Where to read")
        f = QtWidgets.QFormLayout(box)
        self.mon = QtWidgets.QComboBox()
        self.mon.activated.connect(lambda i: ctl.set_monitor(self.mon.itemData(i)))
        f.addRow("Monitor", self.mon)
        h = QtWidgets.QHBoxLayout()
        self.b_area = QtWidgets.QPushButton("Select area…")
        self.b_area.setToolTip("Drag a box over the part of the screen where pages appear (Ctrl+Alt+A)")
        self.b_whole = QtWidgets.QPushButton("Whole screen")
        self.b_area.clicked.connect(ctl.pick_area)
        self.b_whole.clicked.connect(ctl.whole_screen)
        h.addWidget(self.b_area)
        h.addWidget(self.b_whole)
        f.addRow("Area", h)
        self.apps = QtWidgets.QLineEdit()
        self.apps.setToolTip("Only works while one of these programs is showing on the reading monitor.\n"
                             "Part of the program's file name, separated by commas. Empty = always.")
        self.apps.editingFinished.connect(lambda: ctl.set_apps(self.apps.text()))
        f.addRow("Only in", self.apps)
        root.addWidget(box)

        # ---- settings
        box = QtWidgets.QGroupBox("High quality")
        f = QtWidgets.QFormLayout(box)
        self.delay = QtWidgets.QDoubleSpinBox()
        self.delay.setRange(0.5, 30)
        self.delay.setSingleStep(0.5)
        self.delay.setDecimals(1)
        self.delay.setSuffix(" s on a screen")
        self.delay.valueChanged.connect(ctl.set_hq_delay)
        self.steps = QtWidgets.QComboBox()
        for n, label in STEPS:
            self.steps.addItem(label, n)
        self.steps.activated.connect(lambda i: ctl.set_hq_steps(self.steps.itemData(i)))
        self.mode = QtWidgets.QComboBox()
        for m, label in MODES:
            self.mode.addItem(label, m)
        self.mode.setToolTip("Automatic uses 4-bit, or streamed while the translator is on, so the two fit in 8 GB")
        self.mode.activated.connect(lambda i: ctl.set_hq_mode(self.mode.itemData(i)))
        f.addRow("Start after", self.delay)
        f.addRow("Quality", self.steps)
        f.addRow("Memory", self.mode)
        root.addWidget(box)

        # ---- log
        box = QtWidgets.QGroupBox("Activity")
        v = QtWidgets.QVBoxLayout(box)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(800)
        self.log.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.log.setMinimumHeight(110)
        v.addWidget(self.log)
        root.addWidget(box, 1)
        root = outer

        # ---- bottom
        h = QtWidgets.QHBoxLayout()
        hint = QtWidgets.QLabel("Ctrl+Alt+P shows this window")
        hint.setObjectName("key")
        b_hide = QtWidgets.QPushButton("Hide to tray")
        b_quit = QtWidgets.QPushButton("Quit")
        b_quit.setObjectName("danger")
        b_quit.setToolTip("Stop the overlay and the translator (Ctrl+Alt+Q)")
        b_hide.clicked.connect(self.close)
        b_quit.clicked.connect(ctl.quit)
        h.addWidget(hint, 1)
        h.addWidget(b_hide)
        h.addWidget(b_quit)
        root.addLayout(h)

        self.controls = [self.c_on, self.c_col, self.c_tr, self.src, self.c_hq, self.b_hq, self.b_redo, self.b_clear,
                         self.mon, self.b_area, self.b_whole, self.apps, self.delay, self.steps, self.mode,
                         self.b_pv_cap, self.b_pv_tr, self.b_pv_clear]
        for line in ctl.hub.history():
            self.add_log(line)
        ctl.hub.line.connect(self.add_log)
        ctl.changed.connect(self.sync)
        self.timer = QtCore.QTimer(self, interval=250, timeout=self.refresh)
        self.timer.start()
        self.sync()
        self.refresh()

    # ------------------------------------------------------------------ placement
    def place(self, geometry: list | None, avoid: dict | None):
        """Restore the saved position, or put it on the monitor next to the reading one."""
        self.adjustSize()  # the layout's own size, at this screen's font scaling
        self.resize(self.width() + 40, max(self.height(), 600))
        screens = QtGui.QGuiApplication.screens()
        if geometry and any(s.geometry().intersects(QtCore.QRect(*geometry)) for s in screens):
            self.setGeometry(*geometry)
            return

        def is_reading(s):
            return avoid and s.geometry().contains(QtCore.QPoint(avoid["left"] + 5, avoid["top"] + 5))

        others = [s for s in screens if not is_reading(s)] or screens
        if avoid:  # the monitor next to the reading one (usually the one you work on)
            c = QtCore.QPoint(avoid["left"] + avoid["width"] // 2, avoid["top"] + avoid["height"] // 2)
            a = min(others, key=lambda s: (s.geometry().center() - c).manhattanLength())
        else:
            a = max(others, key=lambda s: s.availableGeometry().width() * s.availableGeometry().height())
        r = a.availableGeometry()
        h = min(self.height(), r.height() - 60)
        w = min(self.width(), r.width() - 40)
        self.resize(w, h)
        self.move(r.right() - w - 40, r.top() + max(20, (r.height() - h) // 2))

    def geometry_list(self) -> list:
        g = self.geometry()
        return [g.x(), g.y(), g.width(), g.height()]

    def bring_up(self):
        self.show()
        self.setWindowState(self.windowState() & ~QtCore.Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.ctl.quitting:  # Quit: let it close
            e.accept()
            return
        e.ignore()
        self.hide()
        self.ctl.save_panel(self.geometry_list())
        if not self._hide_hint_shown:
            self._hide_hint_shown = True
            self.ctl.tray_message("Still running in the tray. Click the rainbow icon (or Ctrl+Alt+P) "
                                  "to open the control panel again.")

    # ------------------------------------------------------------------ updates
    def add_log(self, line: str):
        self.log.appendPlainText(line)
        sb = self.log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def sync(self):
        """Switches and settings follow the config (also when changed by a hotkey or the tray menu)."""
        ctl, cfg, eng = self.ctl, self.ctl.cfg, self.ctl.engine
        for w in self.controls:
            w.blockSignals(True)
        self.c_on.setChecked(bool(eng and eng.enabled))
        self.c_col.setChecked(cfg.colorize)
        self.c_tr.setChecked(cfg.translate)
        self.src.setCurrentIndex(max(0, self.src.findData(cfg.tr_source)))
        self.c_hq.setChecked(cfg.auto_hq)
        self.delay.setValue(cfg.hq_delay_ms / 1000)
        self.steps.setCurrentIndex(max(0, self.steps.findData(cfg.hq_steps)))
        self.mode.setCurrentIndex(max(0, self.mode.findData(cfg.hq_mode)))
        if not self.apps.hasFocus():
            self.apps.setText(", ".join(cfg.apps))
        self.mon.clear()
        for idx, text in ctl.monitor_choices():
            self.mon.addItem(text, idx)
        self.mon.setCurrentIndex(max(0, self.mon.findData(cfg.monitor)))
        for w in self.controls:
            w.blockSignals(False)
        ready = eng is not None
        for w in self.controls:
            w.setEnabled(ready)
        if ready:
            self.c_tr.setEnabled(eng.translator is not None)
            self.src.setEnabled(eng.translator is not None)
            hq_ok = eng.hq_state != "missing"
            for w in (self.c_hq, self.b_hq, self.delay, self.steps, self.mode):
                w.setEnabled(hq_ok)

    def refresh(self):
        eng, cfg = self.ctl.engine, self.ctl.cfg
        if eng is None:
            self.state.setText("Starting…")
            self.state.setStyleSheet(f"color: {AMBER};")
            self.detail.setText("Loading the colorizer")
            self.r_color.set(AMBER, "Loading…")
            return
        now = time.time()
        # headline
        if not eng.enabled:
            st, col, det = "Off", GREY, "Turn the overlay on to start (Ctrl+Alt+C)."
        elif eng.capture_error:
            st, col = "Can't see the screen", RED
            det = f"Retrying every second. {eng.capture_error}"
        elif not eng.app_ok:
            st, col = "Waiting for your browser", AMBER
            det = ("Open your browser on the reading monitor." if not eng.fg_app else
                   f"The program showing there ({eng.fg_app}) isn't in the “Only in” list.")
        elif eng.job:
            st, col = f"{eng.job}…  {now - eng.job_since:.0f} s", BLUE
            det = "Scroll on any time: the next screen gets fast colors right away."
        else:
            st, col = "Watching", GREEN
            det = "Pages are colored when you stop scrolling."
            if eng.last_hq_s:
                det += f"  Last high quality: {eng.last_hq_s:.0f} s."
        self.state.setText(st)
        self.state.setStyleSheet(f"color: {col};")
        self.detail.setText(det)
        # components
        self.r_color.set(GREEN if cfg.colorize else GREY,
                         "Ready · fast colors in ~0.3 s" if cfg.colorize else "Off (translation only)")
        tr = eng.tr_state
        if tr == "missing":
            self.r_tr.set(GREY, "Not installed (run setup.bat)")
        elif tr == "starting":
            self.r_tr.set(AMBER, "Starting… (about 30 s)")
        elif tr == "failed":
            self.r_tr.set(RED, "Failed to start · see outputs\\translator.log")
        elif tr == "ready" and cfg.translate:
            self.r_tr.set(GREEN, f"Ready · {SOURCES.get(cfg.tr_source, ('?',))[0]} → English")
        elif tr == "ready":
            self.r_tr.set(GREY, "Off (still loaded)")
        else:
            self.r_tr.set(GREY, "Off")
        hs = eng.hq_state
        mode = MODE_NAMES.get(getattr(eng.hq, "mode", ""), "")
        if hs == "missing":
            self.r_hq.set(GREY, "Model not downloaded (run setup.bat)")
        elif hs == "loading":
            self.r_hq.set(AMBER, "Loading… (about 40 s)")
        elif hs == "failed":
            self.r_hq.set(RED, "Failed to load · see Activity")
        elif hs == "ready":
            auto = "automatic" if cfg.auto_hq else "on request only"
            self.r_hq.set(GREEN, f"Ready · {mode} · {auto}")
        elif cfg.auto_hq and eng.tr_state == "starting":
            self.r_hq.set(AMBER, "Loads after the translator")
        else:
            self.r_hq.set(GREY, "Loads when first used" if not cfg.auto_hq else "Waiting…")
        r = eng.rect
        whole = "whole screen" if not cfg.area else "selected area"
        self.r_area.set(BLUE, f"{r['width']}×{r['height']} · {whole}")
        total, done = eng.previews.counts()
        if eng.preview_progress is not None:
            i, n = eng.preview_progress
            self.pv_state.setText(f"Translating previews… {i} of {n} pages")
            self.pv_state.setStyleSheet(f"color: {BLUE};")
        elif total:
            todo = total - done
            self.pv_state.setText(f"{total} pages captured · {done} translated"
                                  + (f" · {todo} to go" if todo else " ✓"))
            self.pv_state.setStyleSheet(f"color: {GREEN if not todo else AMBER};")
        else:
            self.pv_state.setText("No pages captured")
            self.pv_state.setStyleSheet("")
        self.b_pv_tr.setEnabled(bool(total - done) and eng.preview_progress is None
                                and eng.translator is not None)
        if eng.gpu:
            used, total = eng.gpu
            self.gpu.setValue(int(1000 * used / total))
            self.gpu.setFormat(f"{used:.1f} of {total:.0f} GB")
            danger = used / total > 0.94
            self.gpu.setStyleSheet("QProgressBar::chunk { background: %s; }" % (RED if danger else "#2d5bd6"))
            self.gpu.setToolTip("Nearly full: Windows starts borrowing system RAM and everything slows down"
                                if danger else "")
