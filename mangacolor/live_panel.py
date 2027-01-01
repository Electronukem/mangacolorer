"""Control panel for the live overlay: one window with its status, switches, actions, settings and log.

Put it on any monitor; it remembers where it was. Closing it hides it to the tray (the overlay keeps running).
It only talks to the `Controller` in live.py, which the tray menu and the hotkeys use too.
"""
from __future__ import annotations

import time

from PySide6 import QtCore, QtGui, QtWidgets

from mangacolor.translate_client import SOURCES

STEPS = [(2, "~8 s (recommended)"),
         (3, "~11 s · more refined"),
         (4, "~14 s · most refined")]
MODES = [("auto", "Automatic (recommended)"),
         ("nf4", "4-bit · fastest, more GPU memory"),
         ("stream", "Streamed · least GPU memory")]
MODE_NAMES = {"nf4": "4-bit", "stream": "streamed", "fp8": "8-bit"}

PANEL_LAYOUT = 2  # saved window sizes from another layout version are not reused

GREEN, AMBER, RED, GREY, BLUE = "#3ccf7a", "#f0b443", "#ef5b5b", "#7d8590", "#58a6ff"

STYLE = """
QWidget { background: #16181d; color: #e6e8eb; font-size: 10pt; }
QGroupBox { border: 1px solid #2c313a; border-radius: 8px; margin-top: 12px; padding: 8px 8px 6px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #9aa4b2; font-weight: bold; }
QPushButton { background: #252a33; border: 1px solid #353c48; border-radius: 6px; padding: 6px 10px; }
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


REF_THUMB = 52  # px, color reference thumbnails


def thumb_pixmap(rgb, size: int) -> QtGui.QPixmap:
    import numpy as np
    h, w = rgb.shape[:2]
    rgb = np.ascontiguousarray(rgb[..., :3])
    img = QtGui.QImage(rgb.data, w, h, 3 * w, QtGui.QImage.Format_RGB888).copy()
    return QtGui.QPixmap.fromImage(img.scaled(size, size, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))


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

        # Three columns, so the window is wide and short (it usually sits on a landscape screen).
        cols = QtWidgets.QHBoxLayout(self)
        cols.setContentsMargins(10, 2, 10, 10)
        cols.setSpacing(10)
        c1, c2, c3 = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        for c in (c1, c2, c3):
            c.setSpacing(6)
            cols.addLayout(c, 1)

        def group(title: str, col: QtWidgets.QVBoxLayout, layout_cls=QtWidgets.QVBoxLayout, stretch: int = 0):
            box = QtWidgets.QGroupBox(title)
            lay = layout_cls(box)
            lay.setSpacing(6)
            lay.setContentsMargins(6, 8, 6, 4)  # the style sheet's padding does the rest
            col.addWidget(box, stretch)
            return lay

        def indented(*widgets) -> QtWidgets.QHBoxLayout:
            """A row under a switch, lined up with the switch's text."""
            h = QtWidgets.QHBoxLayout()
            h.setContentsMargins(int(self.fontMetrics().height() * 1.9) + 11, 0, 0, 0)
            for w in widgets:
                h.addWidget(w)
            return h

        def muted(text: str) -> QtWidgets.QLabel:
            lab = QtWidgets.QLabel(text)
            lab.setObjectName("muted")
            f = QtGui.QFont(lab.font())
            f.setPointSizeF(10)  # the style sheet's size: it isn't applied yet, and the text would get cut off
            lab.setMinimumWidth(QtGui.QFontMetrics(f).horizontalAdvance(text) + 6)
            return lab

        # ================================ column 1: status and switches
        v = group("Status", c1)
        self.state = QtWidgets.QLabel("Starting…")
        self.state.setObjectName("state")
        self.detail = muted("")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(self.detail.fontMetrics().lineSpacing() * 2 + 4)
        self.detail.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        v.addWidget(self.state)
        v.addWidget(self.detail)
        v.setSpacing(2)
        self.r_color, self.r_tr, self.r_hq, self.r_area, self.r_ads = (
            Row("Colorizer"), Row("Translator"), Row("High quality"), Row("Reading area"), Row("Pop-ups"))
        for r in (self.r_color, self.r_tr, self.r_hq, self.r_area, self.r_ads):
            v.addWidget(r)
        gpu_row = Row("GPU memory")
        self.gpu = QtWidgets.QProgressBar()
        self.gpu.setRange(0, 1000)
        gpu_row.layout().replaceWidget(gpu_row.text, self.gpu)
        gpu_row.text.hide()
        gpu_row.dot.setStyleSheet("color: transparent;")
        v.addWidget(gpu_row)

        v = group("Switches", c1)
        v.setSpacing(2)
        self.c_on = Switch("Overlay on")
        self.c_col = Switch("Colorize")
        self.c_tr = Switch("Translate from")
        self.c_hq = Switch("High quality when I stay on a screen")
        self.c_skin = Switch("Fix skin")
        self.c_skin.setToolTip("Blue or green that touches skin, inside the same outline (part of a face or arm\n"
                               "painted blue or green), gets the skin's color. Shirts, sky, hair and plants behind a\n"
                               "drawn line keep their color.")
        self.c_skin.toggled.connect(ctl.set_fix_skin)
        self.c_ads = Switch("Close pop-up ad tabs")
        self.c_ads.setToolTip("DuckDuckGo browser only. When you click a page and it opens an ad in a new tab, the\n"
                              "tab is closed and you stay on your page. Ctrl+click or middle-click a link to open\n"
                              "a new tab on purpose.")
        self.c_on.toggled.connect(ctl.set_enabled)
        self.c_col.toggled.connect(ctl.set_colorize)
        self.c_tr.toggled.connect(ctl.set_translate)
        self.c_hq.toggled.connect(ctl.set_auto_hq)
        self.c_ads.toggled.connect(ctl.set_close_ads)
        self.c_dl = Switch("Block pop-up downloads")
        self.c_dl.setToolTip("DuckDuckGo browser only. A download that starts right after a pop-up ad, or a program\n"
                             "(.exe, .msi, .apk, …) that starts downloading right after you click a page, is moved\n"
                             "out of your Downloads folder to outputs\\blocked_downloads, where you can get it back.\n"
                             "Sites under “keep tabs to” may download programs.")
        self.c_dl.toggled.connect(ctl.set_block_downloads)
        self.src = QtWidgets.QComboBox()
        for code, (name, _model) in SOURCES.items():
            self.src.addItem(name, code)
        self.src.setToolTip("The language of the manga. Japanese uses the Sugoi model, Chinese and Spanish use NLLB-200.")
        self.src.activated.connect(lambda i: ctl.set_tr_source(self.src.itemData(i)))
        tr_row = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(tr_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.c_tr)
        h.addWidget(self.src)
        h.addStretch(1)
        self.c_tr.setToolTip("Ctrl+Alt+T")
        v.addWidget(with_key(self.c_on, "Ctrl+Alt+C"))
        v.addWidget(self.c_col)
        v.addWidget(tr_row)
        v.addWidget(self.c_hq)
        self.warm = QtWidgets.QComboBox()
        for name in ("Off", "Some", "Strong"):
            self.warm.addItem(name)
        self.warm.setToolTip("Light blue and pale green become light red, so a face or arm painted blue or green\n"
                             "comes out pinkish. Strong: all the way. Some: partway. Open skies, dark blue (hair,\n"
                             "navy clothes), leafy green and grays stay as they are.")
        self.warm.activated.connect(ctl.set_warm)
        skin_row = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(skin_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.c_skin)
        h.addSpacing(10)
        h.addWidget(muted("blue, green → warm"))
        h.addWidget(self.warm)
        h.addStretch(1)
        v.addWidget(skin_row)
        v.addWidget(self.c_ads)
        v.addWidget(self.c_dl)
        self.ad_allow = QtWidgets.QLineEdit()
        self.ad_allow.setToolTip("New tabs that go to these sites are never closed (separated by commas).")
        self.ad_allow.editingFinished.connect(lambda: ctl.set_ad_allow(self.ad_allow.text()))
        v.addLayout(indented(muted("keep tabs to"), self.ad_allow))
        c1.addStretch(1)

        # ================================ column 2: actions and where to read
        g = group("This screen", c2, QtWidgets.QGridLayout)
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

        # chapter previews: translate a chapter ahead from its page thumbnails
        g = group("Chapter previews", c2, QtWidgets.QGridLayout)
        self.pv_state = QtWidgets.QLabel("No pages captured")
        self.pv_state.setToolTip("On a page of thumbnails: capture, scroll, capture again… then Prepare.\n"
                                 "When you read those pages, their English shows up right away, and every page\n"
                                 "gets the same colors for the same characters.")
        self.b_pv_cap = QtWidgets.QPushButton("📷  Capture")
        self.b_pv_cap.setToolTip("Screenshot the reading area and keep every page thumbnail in it (Ctrl+Alt+V).\n"
                                 "Scroll and capture again to add more pages.")
        self.b_pv_tr = QtWidgets.QPushButton("Prepare")
        self.b_pv_tr.setObjectName("primary")
        self.b_pv_tr.setToolTip("In the background (Ctrl+Alt+B): translate the captured pages (when Translate is on)\n"
                                "and choose the chapter's colors from them (when Colorize is on), so the same\n"
                                "character gets the same colors on every page")
        self.b_pv_clear = QtWidgets.QPushButton("Clear")
        self.b_pv_clear.setToolTip("Forget the captured pages (for example before the next chapter)")
        self.b_pv_cap.clicked.connect(ctl.capture_previews)
        self.b_pv_tr.clicked.connect(ctl.translate_previews)
        self.b_pv_clear.clicked.connect(ctl.clear_previews)
        g.addWidget(self.pv_state, 0, 0, 1, 3)
        g.addWidget(self.b_pv_cap, 1, 0)
        g.addWidget(self.b_pv_tr, 1, 1)
        g.addWidget(self.b_pv_clear, 1, 2)

        # color references: pictures high quality takes its colors from
        v = group("Color references", c2)
        self.ref_strip = QtWidgets.QHBoxLayout()
        self.ref_strip.setSpacing(4)
        self.ref_strip.setContentsMargins(0, 0, 0, 0)
        strip = QtWidgets.QWidget()
        strip.setLayout(self.ref_strip)
        strip.setMinimumHeight(REF_THUMB + 8)
        v.addWidget(strip)
        h = QtWidgets.QHBoxLayout()
        self.b_ref_add = QtWidgets.QPushButton("Add…")
        self.b_ref_add.setToolTip("Pictures with the right colors: character art, a color cover, a colored page.\n"
                                  "High quality gives the same characters the same hair, eye and clothing colors.")
        self.b_ref_paste = QtWidgets.QPushButton("Paste")
        self.b_ref_paste.setToolTip("Add a picture you copied (in the browser: right-click it > Copy image)")
        self.b_ref_screen = QtWidgets.QPushButton("This screen")
        self.b_ref_screen.setToolTip("Keep the colors of the last high-quality screen for the pages after it")
        self.b_ref_clear = QtWidgets.QPushButton("Clear")
        self.b_ref_clear.setToolTip("Remove all your color references")
        self.b_ref_add.clicked.connect(self._add_refs)
        self.b_ref_paste.clicked.connect(ctl.paste_ref)
        self.b_ref_screen.clicked.connect(ctl.ref_from_screen)
        self.b_ref_clear.clicked.connect(ctl.clear_refs)
        for b in (self.b_ref_add, self.b_ref_paste, self.b_ref_screen, self.b_ref_clear):
            h.addWidget(b)
        v.addLayout(h)
        self.notes = QtWidgets.QLineEdit()
        self.notes.setPlaceholderText("Color notes, e.g. Mai: pink hair; Ken: red jacket")
        self.notes.setToolTip("Colors in words, used by high quality. A new note takes about half a minute\n"
                              "longer on the next high-quality screen (once).")
        self.notes.editingFinished.connect(lambda: ctl.set_color_notes(self.notes.text()))
        v.addWidget(self.notes)
        self._refs_shown = None
        c2.addStretch(1)

        f = group("Where to read", c3, QtWidgets.QFormLayout)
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

        # ================================ column 3: high-quality settings, log, window buttons
        f = group("High quality", c3, QtWidgets.QFormLayout)
        self.delay = QtWidgets.QDoubleSpinBox()
        self.delay.setRange(0.5, 30)
        self.delay.setSingleStep(0.5)
        self.delay.setDecimals(1)
        self.delay.setSuffix(" s on a screen")
        self.delay.valueChanged.connect(ctl.set_hq_delay)
        self.steps = QtWidgets.QComboBox()
        for n, label in STEPS:
            self.steps.addItem(label, n)
        self.steps.setToolTip("Seconds per screen. Slower settings take more steps and look a little more refined.")
        self.steps.activated.connect(lambda i: ctl.set_hq_steps(self.steps.itemData(i)))
        self.mode = QtWidgets.QComboBox()
        for m, label in MODES:
            self.mode.addItem(label, m)
        self.mode.setToolTip("Automatic uses 4-bit, or streamed while the translator is on, so the two fit in 8 GB")
        self.mode.activated.connect(lambda i: ctl.set_hq_mode(self.mode.itemData(i)))
        f.addRow("Start after", self.delay)
        f.addRow("Quality", self.steps)
        f.addRow("Memory", self.mode)

        v = group("Activity", c3, stretch=1)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(800)
        self.log.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.log.setMinimumHeight(80)
        v.addWidget(self.log)

        h = QtWidgets.QHBoxLayout()
        b_hide = QtWidgets.QPushButton("Hide to tray")
        b_hide.setToolTip("The overlay keeps running. Ctrl+Alt+P or the tray icon shows this window again.")
        b_quit = QtWidgets.QPushButton("Quit")
        b_quit.setObjectName("danger")
        b_quit.setToolTip("Stop the overlay and the translator (Ctrl+Alt+Q)")
        b_hide.clicked.connect(self.close)
        b_quit.clicked.connect(ctl.quit)
        h.addStretch(1)
        h.addWidget(b_hide)
        h.addWidget(b_quit)
        c3.addLayout(h)

        for combo, n in ((self.mon, 16), (self.steps, 17), (self.mode, 17)):  # not as wide as the longest choice
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(n)

        self.controls = [self.c_on, self.c_col, self.c_tr, self.src, self.c_hq, self.c_skin, self.warm, self.b_hq, self.b_redo, self.b_clear,
                         self.mon, self.b_area, self.b_whole, self.apps, self.delay, self.steps, self.mode,
                         self.b_pv_cap, self.b_pv_tr, self.b_pv_clear,
                         self.b_ref_add, self.b_ref_paste, self.b_ref_screen, self.b_ref_clear, self.notes]
        self.ad_controls = [self.c_ads, self.c_dl, self.ad_allow]  # work without the colorizer, so never disabled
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
        self.resize(self.width() + 30, self.height())
        screens = QtGui.QGuiApplication.screens()
        if geometry and len(geometry) >= 4:
            x, y, w, h = geometry[:4]
            screen = next((s for s in screens if s.geometry().intersects(QtCore.QRect(x, y, w, h))), None)
            if screen:
                if geometry[4:] == [PANEL_LAYOUT]:
                    self.setGeometry(x, y, w, h)
                else:  # saved with an older layout: keep the place, take the new (smaller) size
                    r = screen.availableGeometry()
                    self.resize(min(self.width(), r.width()), min(self.height(), r.height()))
                    self.move(min(x, r.right() - self.width()), min(y, r.bottom() - self.height()))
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
        return [g.x(), g.y(), g.width(), g.height(), PANEL_LAYOUT]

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

    # ------------------------------------------------------------------ color references
    def _add_refs(self):
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Add color references", "", "Pictures (*.png *.jpg *.jpeg *.webp *.bmp)")
        if files:
            self.ctl.add_ref_files(files)

    def _show_refs(self, eng):
        """Thumbnails of the references: yours (click one to remove it), then the chapter's (from the previews)."""
        self._refs_shown = eng.refs_version
        while self.ref_strip.count():
            w = self.ref_strip.takeAt(0).widget()
            if w:
                w.deleteLater()
        items = [(rgb, str(f)) for f, rgb in eng.user_refs] + [(rgb, None) for rgb in eng.chapter_refs]
        used = len(eng.color_refs() or [])
        for i, (rgb, path) in enumerate(items):
            b = QtWidgets.QToolButton()
            b.setAutoRaise(True)
            b.setIcon(QtGui.QIcon(thumb_pixmap(rgb, REF_THUMB)))
            b.setIconSize(QtCore.QSize(REF_THUMB, REF_THUMB))
            tip = "Click to remove" if path else "From the chapter previews (Clear there to remove)"
            if i >= used:
                tip = f"Not used: high quality takes the first {used}. " + tip
                b.setEnabled(False)
            b.setToolTip(tip)
            if path:
                b.clicked.connect(lambda _=False, p=path: self.ctl.remove_ref(p))
            self.ref_strip.addWidget(b)
        if not items:
            lab = QtWidgets.QLabel("None yet: each page gets its own colors.\nAdd character art or a colored page.")
            lab.setObjectName("muted")
            self.ref_strip.addWidget(lab)
        self.ref_strip.addStretch(1)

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
        self.c_skin.setChecked(cfg.fix_skin)
        self.warm.setCurrentIndex(max(0, min(2, cfg.warm)))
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
        for sw, val in ((self.c_ads, cfg.close_ads), (self.c_dl, cfg.block_downloads)):
            sw.blockSignals(True)
            sw.setChecked(val)
            sw.blockSignals(False)
        if not self.notes.hasFocus():
            self.notes.setText(cfg.color_notes)
        if not self.ad_allow.hasFocus():
            self.ad_allow.setText(", ".join(cfg.ad_allow))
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
        ads = self.ctl.ads
        parts, color = [], GREY
        if ads.state == "on":
            parts.append(f"{ads.closed} tab{'s' if ads.closed != 1 else ''} closed")
        elif ads.state == "other":
            parts.append("tabs: Unaddifier")
        if ads.dl_state == "on":
            parts.append(f"{ads.blocked} download{'s' if ads.blocked != 1 else ''} blocked")
        if "failed" in (ads.state, ads.dl_state):
            self.r_ads.set(RED, "Could not start · see Activity")
        elif parts:
            self.r_ads.set(GREEN, " · ".join(parts))
        else:
            self.r_ads.set(GREY, "Off")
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
            self.pv_state.setText(f"{eng.preview_phase or 'Preparing'}… {i} of {n} pages")
            self.pv_state.setStyleSheet(f"color: {BLUE};")
        elif total:
            todo = total - done
            parts = [f"{total} pages", f"{done} translated" if done else "", "colors chosen" if eng.chapter_refs else ""]
            self.pv_state.setText(" · ".join(p for p in parts if p))
            ready = (not todo or not cfg.translate) and (bool(eng.chapter_refs) or not cfg.colorize)
            self.pv_state.setStyleSheet(f"color: {GREEN if ready else AMBER};")
        else:
            self.pv_state.setText("No pages captured")
            self.pv_state.setStyleSheet("")
        self.b_pv_tr.setEnabled(bool(total) and eng.preview_progress is None)
        if self._refs_shown != eng.refs_version:
            self._show_refs(eng)
        if eng.gpu:
            used, total = eng.gpu
            self.gpu.setValue(int(1000 * used / total))
            self.gpu.setFormat(f"{used:.1f} of {total:.0f} GB")
            danger = used / total > 0.94
            self.gpu.setStyleSheet("QProgressBar::chunk { background: %s; }" % (RED if danger else "#2d5bd6"))
            self.gpu.setToolTip("Nearly full: Windows starts borrowing system RAM and everything slows down"
                                if danger else "")
