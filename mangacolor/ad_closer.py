"""Close the pop-up ad tabs some manga sites open when you click their page (DuckDuckGo browser for Windows).

From the standalone Unaddifier. How it decides:
  * You left-click inside a web page (not the tab bar or toolbar) with no Ctrl/Shift/Alt held.
  * Within WINDOW_S seconds a new tab appears.
  * The new tab goes to a different site than the page you clicked on (or stays blank), and that site is not on
    the allow list  ->  the tab is closed and you stay on your page.
It also catches the "tab-under" trick: the site opens the real page in a new tab and sends *your* tab to the ad.
Middle-click, Ctrl+click and Shift+click are never touched (that's how you open tabs on purpose).

Blocking pop-up downloads (a separate switch): a download keeps going after its tab is closed, so the Downloads
folder is watched instead. A file is moved out of it, to a folder where you can get it back, when it starts
downloading
  * within DOWNLOAD_AFTER_POPUP_S seconds after a pop-up ad (a tab opened to another site, or a tab-under), or
  * if it is a program or installer (.exe, .msi, .apk, ...) within DOWNLOAD_AFTER_CLICK_S seconds after a plain
    click on a page whose site is not on the allow list.

How it works: DuckDuckGo for Windows hides its tab bar from accessibility tools, but every tab is its own hidden
Chromium window ("Chrome_WidgetWin_1") inside the main window, and the visible one is the tab you are looking at.
Each still has Chromium's own invisible address bar and close button, which UI Automation can use.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path

BROWSER_EXES = ("duckduckgo.exe", "duckduckgo.webview.exe")
DEFAULT_ALLOW = ["duckduckgo.com", "youtube.com", "google.com", "microsoftonline.com", "live.com", "apple.com",
                 "github.com", "paypal.com"]
WINDOW_S = 2.0              # a new tab this soon after a click on a page counts as caused by it
WATCH_S = 3.0               # a kept same-site tab is watched this much longer, in case it jumps to an ad
MUTEX = "Local\\Unaddifier-single-instance"   # shared with the standalone Unaddifier: never both at once
DOWNLOAD_AFTER_POPUP_S = 10.0
DOWNLOAD_AFTER_CLICK_S = 5.0
PROGRAM_TYPES = {".exe", ".msi", ".msix", ".msixbundle", ".appx", ".appxbundle", ".apk", ".bat", ".cmd", ".com",
                 ".scr", ".pif", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".ps1", ".jar", ".hta", ".reg", ".lnk",
                 ".iso", ".img", ".dll"}
PARTIAL_TYPES = (".crdownload", ".partial", ".download", ".tmp")   # a download still in progress

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---------------------------------------------------------------- domains
_TWO_PART_SLD = {"co", "com", "net", "org", "gov", "edu", "ac", "or", "ne", "go"}


def host_of(address: str) -> str:
    """'example.com/path' or 'https://www.example.com:8080/x' -> 'example.com'."""
    t = (address or "").strip().lower()
    if not t:
        return ""
    if "://" in t:
        scheme, t = t.split("://", 1)
        if scheme not in ("http", "https"):
            return scheme + ":"
    elif t.startswith(("about:", "chrome:", "edge:")):
        return t.split("/")[0]
    if " " in t:  # someone is typing a search into the bar
        return ""
    h = t.split("/")[0].split("?")[0].split("#")[0]
    h = h.rsplit("@", 1)[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def site_of(host: str) -> str:
    if not host or host.endswith(":") or host.replace(".", "").isdigit():
        return host
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _TWO_PART_SLD and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in (x.lower().strip() for x in domains) if d)


# ---------------------------------------------------------------- windows and processes
EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
for _fn, _args, _res in (("WindowFromPoint", [wt.POINT], wt.HWND),
                         ("GetAncestor", [wt.HWND, ctypes.c_uint], wt.HWND),
                         ("GetForegroundWindow", [], wt.HWND),
                         ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
                         ("GetClassNameW", [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
                         ("IsWindowVisible", [wt.HWND], wt.BOOL),
                         ("GetWindowRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
                         ("EnumWindows", [EnumProc, wt.LPARAM], wt.BOOL),
                         ("EnumChildWindows", [wt.HWND, EnumProc, wt.LPARAM], wt.BOOL),
                         ("GetAsyncKeyState", [ctypes.c_int], ctypes.c_short),
                         ("PostThreadMessageW", [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
                         ("UnhookWindowsHookEx", [ctypes.c_void_p], wt.BOOL)):
    getattr(user32, _fn).argtypes, getattr(user32, _fn).restype = _args, _res
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CloseHandle.argtypes = [wt.HANDLE]


def _pid_name(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


_pid_cache: dict[int, bool] = {}


def is_browser_pid(pid: int) -> bool:
    if pid not in _pid_cache:
        _pid_cache[pid] = _pid_name(pid) in BROWSER_EXES
    return _pid_cache[pid]


def _pid(h) -> int:
    p = wt.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(p))
    return p.value


def _class(h) -> str:
    b = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, b, 256)
    return b.value


def find_tabs():
    """({tab hwnd: main window hwnd} for every DuckDuckGo tab, set of the visible tabs)."""
    tops = []
    user32.EnumWindows(EnumProc(lambda h, _: tops.append(h) or True), 0)
    tabs, visible = {}, set()
    for top in tops:
        if not is_browser_pid(_pid(top)) or not _class(top).startswith("HwndWrapper[DuckDuckGo"):
            continue
        kids = []
        user32.EnumChildWindows(top, EnumProc(lambda h, _: kids.append(h) or True), 0)
        for k in kids:
            if _class(k) == "Chrome_WidgetWin_1":
                tabs[k] = top
                if user32.IsWindowVisible(k):
                    visible.add(k)
    return tabs, visible


def _rect(h):
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


# ---------------------------------------------------------------- downloads folder
def downloads_folder() -> Path:
    """Where DuckDuckGo saves downloads: its own setting, else Windows' Downloads folder."""
    prefs = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    for pkg in prefs.glob("DuckDuckGo.DesktopBrowser_*"):
        f = pkg / "LocalState" / "DDGWebView" / "Default" / "Preferences"
        try:
            d = json.loads(f.read_text(encoding="utf-8")).get("download", {}).get("default_directory")
            if d and Path(d).is_dir():
                return Path(d)
        except (OSError, ValueError):
            pass
    try:
        from ctypes import oledll
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}").bytes_le)  # FOLDERID_Downloads
        path = ctypes.c_wchar_p()
        oledll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path))
        out = Path(path.value)
        ctypes.windll.ole32.CoTaskMemFree(path)
        return out
    except Exception:
        return Path.home() / "Downloads"


def _final_name(name: str) -> str:
    """'setup.exe.crdownload' -> 'setup.exe'"""
    low = name.lower()
    for ext in PARTIAL_TYPES:
        if low.endswith(ext):
            return name[:-len(ext)]
    return name


def _is_partial(name: str) -> bool:
    return name.lower().endswith(PARTIAL_TYPES) or name.lower().startswith("unconfirmed ")


# ---------------------------------------------------------------- mouse hook
WH_MOUSE_LL, WM_LBUTTONDOWN, WM_QUIT = 14, 0x0201, 0x0012
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


LowLevelMouseProc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, LowLevelMouseProc, ctypes.c_void_p, wt.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p


def _key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


# ---------------------------------------------------------------- one tab's hidden Chromium UI
class _Tab:
    def __init__(self, auto, hwnd):
        self.auto, self.hwnd, self._omni = auto, hwnd, None

    def address(self) -> str:
        try:
            if self._omni is None or not self._omni.Exists(0, 0):
                e = self.auto.ControlFromHandle(self.hwnd).EditControl(ClassName="OmniboxViewViews", searchDepth=16)
                self._omni = e if e.Exists(0.3, 0.05) else None
            return self._omni.GetValuePattern().Value if self._omni else ""
        except Exception:
            self._omni = None
            return ""

    def site(self) -> str:
        return site_of(host_of(self.address()))

    def close(self) -> bool:
        try:
            b = self.auto.ControlFromHandle(self.hwnd).ButtonControl(ClassName="TabCloseButton", searchDepth=16)
            if b.Exists(0.5, 0.05):
                b.GetInvokePattern().Invoke()
                return True
        except Exception:
            pass
        return False


# ---------------------------------------------------------------- the closer
class AdCloser:
    """configure()/stop() from any thread.
    state (closing ad tabs): "off", "on", "other" (the standalone Unaddifier is running and does it), "failed".
    dl_state (blocking pop-up downloads): "off", "on", "failed"."""

    def __init__(self, allow=None, say=print, quarantine: Path | None = None):
        self.allow = list(DEFAULT_ALLOW if allow is None else allow)
        self.say = say                       # say(text): a line for the activity log
        self.quarantine = quarantine or Path.home() / "Blocked downloads"
        self.state = self.dl_state = "off"
        self.closed = 0                      # ad tabs closed since start
        self.blocked = 0                     # downloads blocked since start
        self.error = ""
        self.downloads_dir: Path | None = None
        self.last_popup = -1e9               # time.monotonic() of the last pop-up ad seen (closed or not)
        self.last_click = (-1e9, "")         # (time, site) of the last plain click on a page
        self._closing = False                # this process closes ad tabs (it holds the Unaddifier lock)
        self._mutex = None
        self._stop = threading.Event()
        self._clicks: queue.Queue = queue.Queue()
        self._hook_tid = 0
        self._threads: list[threading.Thread] = []

    # -- on / off
    def configure(self, close_tabs: bool, block_downloads: bool):
        self.stop()
        if not (close_tabs or block_downloads):
            return
        try:
            import uiautomation  # noqa: F401  (checked here so a missing install shows in the panel)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.state = "failed" if close_tabs else "off"
            self.dl_state = "failed" if block_downloads else "off"
            return
        if close_tabs:
            m = kernel32.CreateMutexW(None, False, MUTEX)
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: the standalone Unaddifier is running
                kernel32.CloseHandle(m)
                self.state = "other"
            else:
                self._mutex, self._closing, self.state = m, True, "on"
        self._stop.clear()
        self._clicks = queue.Queue()
        self._threads = [threading.Thread(target=self._hook_loop, daemon=True, name="ad-closer-hook"),
                         threading.Thread(target=self._watch_loop, daemon=True, name="ad-closer")]
        if block_downloads:
            self.downloads_dir = downloads_folder()
            self.dl_state = "on"
            self._threads.append(threading.Thread(target=self._download_loop, daemon=True, name="ad-downloads"))
        for t in self._threads:
            t.start()

    def start(self):
        self.configure(True, self.dl_state == "on")

    def stop(self):
        self._stop.set()
        for t in self._threads:
            for _ in range(20):  # wake the hook thread's message loop (it may not have started it yet)
                if self._hook_tid:
                    user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
                t.join(0.1)
                if not t.is_alive():
                    break
        self._threads, self._hook_tid = [], 0
        if self._mutex:
            kernel32.CloseHandle(self._mutex)
            self._mutex = None
        self._closing = False
        if self.state != "failed":
            self.state = "off"
        if self.dl_state != "failed":
            self.dl_state = "off"

    # -- clicks (only plain left clicks on a DuckDuckGo window are kept)
    def _hook_loop(self):
        def proc(n_code, w_param, l_param):
            if n_code == 0 and w_param == WM_LBUTTONDOWN:
                info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (_key_down(VK_CONTROL) or _key_down(VK_SHIFT) or _key_down(VK_MENU)):
                    top = user32.GetAncestor(user32.WindowFromPoint(info.pt), 2)  # GA_ROOT
                    if is_browser_pid(_pid(top)):
                        self._clicks.put((time.monotonic(), info.pt.x, info.pt.y))
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        cb = LowLevelMouseProc(proc)  # referenced until the hook is removed
        self._hook_tid = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(WH_MOUSE_LL, cb, None, 0)
        if not hook:
            self.error = f"could not watch the mouse (error {ctypes.get_last_error()})"
            self.state = "failed" if self._closing else self.state
            self.dl_state = "failed" if self.dl_state == "on" else self.dl_state
            return
        msg = wt.MSG()
        while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hook)

    # -- watching the browser's tabs
    def _watch_loop(self):
        import uiautomation as auto
        auto.Logger.SetLogFile("")  # it would otherwise write @AutomationLog.txt into the working folder
        with auto.UIAutomationInitializerInThread():
            auto.SetGlobalSearchTimeout(0.5)
            self.auto, self.tabs, self.snaps, self.armed = auto, {}, (), None
            while not self._stop.is_set():
                try:
                    fg = user32.GetForegroundWindow()
                    idle = not self.armed and not is_browser_pid(_pid(fg))
                    while not self._clicks.empty():  # judged with a snapshot taken *before* the click
                        self._on_click(*self._clicks.get_nowait())
                    current = self._snapshot()
                    if self.armed:
                        self._check(current)
                except Exception as e:
                    print(f"ad closer: {type(e).__name__}: {e}")
                    self.armed, idle = None, True
                self._stop.wait(0.25 if idle else 0.1)

    def _tab(self, h) -> _Tab:
        if h not in self.tabs:
            self.tabs[h] = _Tab(self.auto, h)
        return self.tabs[h]

    def _snapshot(self):
        hw, visible = find_tabs()
        for h in list(self.tabs):
            if h not in hw:
                del self.tabs[h]
        # remember when it *finished*: a click only trusts snapshots completed before it
        self.snaps = (self.snaps + ((time.monotonic(), set(hw), visible),))[-3:]
        return hw

    def _on_click(self, t, x, y):
        if self.armed:  # already watching: a new click extends the window
            self.armed["t"] = t
            self.last_click = (t, self.armed["site"])
            return
        snap = next(((hw, vis) for done, hw, vis in reversed(self.snaps) if done <= t), None)
        if not snap:
            return
        known, visible = snap
        for h in visible:
            left, top, right, bottom = _rect(h)
            if left <= x < right and top <= y < bottom:  # the click landed on the page itself
                site = self._tab(h).site()
                self.last_click = (t, site)
                self.armed = {"t": t, "site": site, "orig": h, "known": set(known), "watch": set()}
                return

    def _is_ad(self, site: str, a) -> tuple[bool, str]:
        if not site or site.startswith("about:"):
            return True, "a blank page"
        if site == a["site"] or matches(site, self.allow):
            return False, site
        return True, site

    def _wait_for_site(self, tab: _Tab) -> str:
        deadline, site = time.monotonic() + 1.5, ""
        while time.monotonic() < deadline:
            site = tab.site()
            if site and not site.startswith("about:"):
                break
            time.sleep(0.08)
        return site

    def _close(self, h, label: str, under=False):
        self.last_popup = time.monotonic()
        if not self._closing:
            return  # only watching for the download blocker
        if self._tab(h).close():
            self.closed += 1
            self.say(f"Closed a pop-up ad tab ({label})" if not under else
                     f"Closed an ad that replaced your page ({label})")
        else:
            print(f"ad closer: could not close the tab ({label})")

    def _check(self, current):
        a = self.armed
        age = time.monotonic() - a["t"]
        if age > WINDOW_S + (WATCH_S if a["watch"] else 0):
            self.armed = None
            return
        for h in current:
            if h in a["known"] or age > WINDOW_S:
                continue
            a["known"].add(h)  # judge each new tab once
            site = self._wait_for_site(self._tab(h))
            ad, label = self._is_ad(site, a)
            if ad:
                self._close(h, label)
            elif site == a["site"]:
                a["watch"].add(h)
        if a["watch"]:
            # a kept same-site tab may still jump to an ad, or the site did a "tab-under"
            for h in list(a["watch"]) + [a["orig"]]:
                if h not in current:
                    a["watch"].discard(h)
                    continue
                s = self._tab(h).site()
                if s and not s.startswith("about:"):
                    ad, label = self._is_ad(s, a)
                    if ad:
                        a["watch"].discard(h)
                        self._close(h, label, under=h == a["orig"])

    # -- blocking pop-up downloads
    def _why_block(self, name: str, started: float) -> str:
        """Why a download that started at `started` (time.monotonic()) should be blocked, or ''."""
        if started - self.last_popup <= DOWNLOAD_AFTER_POPUP_S:
            return "right after a pop-up ad"
        t, site = self.last_click
        if (started - t <= DOWNLOAD_AFTER_CLICK_S and Path(_final_name(name)).suffix.lower() in PROGRAM_TYPES
                and not matches(site, self.allow)):
            return f"a program, right after a click on {site or 'a page'}"
        return ""

    def _download_loop(self):
        folder = self.downloads_dir

        def listing() -> set[str]:
            try:
                return {e.name for e in os.scandir(folder) if e.is_file()}
            except OSError:
                return set()

        seen = listing()
        partial: dict[str, str] = {}        # download in progress -> why it is blocked
        finished: list[tuple[float, str, str]] = []  # (when, name, why): blocked partial files just gone
        pending: dict[str, tuple[str, float]] = {}  # finished file -> (why, first try)
        while not self._stop.wait(0.4):
            now = time.monotonic()
            cur = listing()
            new, gone = cur - seen, seen - cur
            for name in gone:
                if name in partial:
                    finished.append((now, name, partial.pop(name)))
            finished = [f for f in finished if now - f[0] < 3]
            for name in sorted(new):
                if _is_partial(name):
                    why = self._why_block(name, now)
                    if why:
                        partial[name] = why
                    continue
                # a blocked download that just completed: its partial file was renamed to this one ("x.exe.crdownload"
                # -> "x.exe"; "Unconfirmed 123.crdownload" -> any name, so take the oldest blocked one)
                match = next((f for f in finished if _final_name(f[1]) == name), None) or \
                    next((f for f in finished if f[1].lower().startswith("unconfirmed ")), None)
                if match:
                    finished.remove(match)
                why = match[2] if match else self._why_block(name, now)
                if why:
                    pending[name] = (why, now)
            seen = cur
            for name, (why, since) in list(pending.items()):
                if self._quarantine(name, why) or now - since > 120:
                    pending.pop(name)

    def _quarantine(self, name: str, why: str) -> bool:
        """Move a blocked download out of the Downloads folder (kept, so it can be put back by hand)."""
        src = self.downloads_dir / name
        if not src.exists():
            return True
        try:
            self.quarantine.mkdir(parents=True, exist_ok=True)
            dst = self.quarantine / name
            n = 1
            while dst.exists():
                dst, n = self.quarantine / f"{Path(name).stem} ({n}){Path(name).suffix}", n + 1
            try:
                os.rename(src, dst)  # same drive: instant, and refused (no half copy) while the file is open
            except OSError as e:
                if getattr(e, "winerror", None) != 17:  # 17: another drive, so copy it over instead
                    raise
                shutil.copy2(src, dst)
                try:
                    os.remove(src)
                except OSError:
                    os.remove(dst)  # the original is still in use: no duplicate, try again later
                    raise
        except OSError:
            return False  # still being written or in use: try again on the next round
        self.blocked += 1
        self.say(f"Blocked a pop-up download: {name} ({why}). Moved to {self.quarantine}")
        return True
