"""Japanese/Chinese/Spanish -> English manga translation via a local manga-image-translator server.

The translator lives in its own venv (.venv-mit, pinned dependencies) and runs as a separate process:
text detection -> OCR (48px model, reads Japanese, Chinese and Latin letters incl. ñ, accents, ¿ ¡) -> offline
translation (Sugoi V4 for Japanese, NLLB-200 for Chinese and Spanish) -> LaMa inpainting of the original text ->
English typesetting. Everything runs on this PC.
"""
from __future__ import annotations

import atexit
import copy
import io
import json
import socket
import os
import subprocess
import time
import urllib.request
from pathlib import Path

import numpy as np
import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MIT_DIR = ROOT / "mit"
MIT_PY = ROOT / ".venv-mit" / "Scripts" / "python.exe"
MIT_PATCH = Path(__file__).resolve().parent / "mit_patch"
LOG = ROOT / "outputs" / "translator.log"
DEVICE_FILE = ROOT / "outputs" / "translator_device.txt"  # read by mit_patch/sitecustomize.py
PORT = 5003
URL = f"http://127.0.0.1:{PORT}"

CONFIG = {
    # skip_lang: leave lines that are already English or in another non-CJK script alone (Sugoi only reads
    # Japanese; without this, English scans get re-lettered with OCR mistakes). Chinese is not skipped: short
    # kanji-only Japanese lines (sound effects) can be detected as Chinese.
    "translator": {"translator": "sugoi", "target_lang": "ENG",
                   "skip_lang": "ENG,KOR,VIN,CSY,NLD,FRA,DEU,HUN,ITA,POL,PTB,ROM,RUS,ESP,TRK,UKR,ARA,SRP,HRV,THA,IND,FIL"},
    "detector": {"detector": "default", "detection_size": 1536},
    "ocr": {"ocr": "48px"},
    "inpainter": {"inpainter": "lama_large", "inpainting_size": 1536},
    # manga2eng: comic-style lettering fitted to the whole bubble; measured 2.1 s/page vs 4.1 s for "default"
    "render": {"renderer": "manga2eng", "direction": "horizontal", "alignment": "center"},
    "colorizer": {"colorizer": "none"},
}


# Source languages: (name shown in the UI, translation model). The server picks the model per request and keeps
# the ones it has used loaded (on the CPU, so the GPU stays free for colorizing).
SOURCES = {
    "ja": ("Japanese", "sugoi"),      # Sugoi V4: trained on Japanese manga/light-novel text; Japanese only
    "zh": ("Chinese", "nllb"),        # NLLB-200 distilled 600M (Meta), incl. simplified + traditional Chinese; runs
                                      # through CTranslate2 int8 (mit_patch/sitecustomize.py): 12-bubble page 8 s,
                                      # was 16 s. The 1.3B model was barely better and twice as slow.
    "es": ("Spanish", "nllb"),        # same NLLB model as Chinese
}

# Per-language changes to CONFIG["translator"]. Spanish: the language filters guess each line's language, and
# short Spanish lines ("Bien", "Hola", "¡Corre!") are often taken for German, Afrikaans, English... and would be
# left untranslated. So nothing is skipped (an English line in a Spanish scan just gets re-lettered).
SOURCE_TRANSLATOR = {
    "es": {"skip_lang": None, "no_text_lang_skip": True},
}


def config_for(source: str) -> dict:
    cfg = copy.deepcopy(CONFIG)
    cfg["translator"]["translator"] = SOURCES[source][1]
    cfg["translator"].update(SOURCE_TRANSLATOR.get(source, {}))
    return cfg


def _tie_to_this_process(proc: subprocess.Popen):
    """Put the server (and the worker it spawns) in a Windows job object that is killed when this process
    exits for any reason, including closing the console window, so it never lingers holding GPU memory."""
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    info = EXTENDED()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
    h = k32.OpenProcess(0x0101, False, proc.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    ok = k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(h))
    k32.CloseHandle(wintypes.HANDLE(h))
    return job if ok else None  # keep the handle open for our lifetime; the OS closes it when we exit


def set_translator_device(gpu: bool):
    """Run the translation models (Sugoi, NLLB) on the GPU (~10x faster) or the CPU. Use the CPU while the
    high-quality colorizer is loaded: both together don't fit in 8 GB. The running translator switches between
    pages (it checks twice a second)."""
    DEVICE_FILE.parent.mkdir(exist_ok=True)
    DEVICE_FILE.write_text("cuda" if gpu else "cpu")


def is_installed() -> bool:
    return MIT_PY.exists() and (MIT_DIR / "server" / "main.py").exists()


class Translator:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.session = requests.Session()

    # ------------------------------------------------------------ server
    def alive(self) -> bool:
        """Front server answers AND its worker instance (port+1, started by the server) accepts connections."""
        try:
            with urllib.request.urlopen(URL + "/", timeout=1) as r:
                if r.status != 200:
                    return False
            socket.create_connection(("127.0.0.1", PORT + 1), timeout=1).close()
            return True
        except Exception:
            return False

    def start(self, wait: float = 180) -> bool:  # --use-gpu-limited: GPU for detect/OCR/inpaint; Sugoi (CTranslate2, CUDA-12 build) on CPU
        """Start the translation server (if it isn't already running) and wait until it answers."""
        if self.alive():
            return True
        if not is_installed():
            raise RuntimeError("Translator not installed (run setup.bat)")
        LOG.parent.mkdir(exist_ok=True)
        log = open(LOG, "ab")
        env = {k: v for k, v in os.environ.items() if k not in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
        env["PYTHONIOENCODING"] = "utf-8"
        # mit_patch/sitecustomize.py: Chinese (NLLB) through CTranslate2 int8 on the CPU, ~4.5x faster (see there)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(MIT_PATCH), env.get("PYTHONPATH")]))
        env["MANGACOLOR_CT2_DIR"] = str(ROOT / "models")
        env["MANGACOLOR_TRANSLATE_DEVICE_FILE"] = str(DEVICE_FILE)
        # NLLB guesses the page's language: only among the ones it is used for here (Chinese vs. Spanish is
        # never wrong; among all 200 languages a page of short Spanish lines could be taken for German)
        env["MANGACOLOR_NLLB_LANGS"] = ",".join(c for c, (_n, m) in SOURCES.items() if m == "nllb")
        if not DEVICE_FILE.exists():
            set_translator_device(False)
        # env: the first run downloads its models (detector, OCR, Sugoi, LaMa), so no offline flags here
        self.proc = subprocess.Popen(
            [str(MIT_PY), "main.py", "--use-gpu-limited", "--nonce", "None", "--host", "127.0.0.1", "--port", str(PORT)],
            cwd=MIT_DIR / "server", env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._job = _tie_to_this_process(self.proc)
        atexit.register(self.stop)
        t0 = time.time()
        while time.time() - t0 < wait:
            if self.proc.poll() is not None:
                raise RuntimeError(f"Translator server exited (code {self.proc.returncode}); see {LOG}")
            if self.alive():
                return True
            time.sleep(0.5)
        raise RuntimeError(f"Translator server did not start within {wait:.0f}s; see {LOG}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            # main.py starts a worker instance as a child process: take down the whole tree
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
        self.proc = None

    # ------------------------------------------------------------ work
    def translate(self, rgb: np.ndarray, source: str = "ja", timeout: float = 600) -> np.ndarray:
        """RGB uint8 page/screen -> same-size RGB uint8 with its Japanese, Chinese or Spanish (`source`: "ja" /
        "zh" / "es") text replaced by English. The first page in a language loads that language's model (Chinese
        or Spanish, the very first time: downloads NLLB, ~2.5 GB), hence the long timeout."""
        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format="PNG", compress_level=1)
        r = self.session.post(URL + "/translate/with-form/image",
                              files={"image": ("page.png", buf.getvalue(), "image/png")},
                              data={"config": json.dumps(config_for(source))}, timeout=timeout)
        r.raise_for_status()
        out = np.array(Image.open(io.BytesIO(r.content)).convert("RGB"))
        if out.shape[:2] != rgb.shape[:2]:
            out = np.array(Image.fromarray(out).resize((rgb.shape[1], rgb.shape[0]), Image.LANCZOS))
        return out
