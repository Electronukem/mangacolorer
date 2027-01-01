"""Loaded automatically by Python in the translator's processes (translate_client puts this folder on PYTHONPATH),
so the translator's own files stay as downloaded. Three changes to its text translation step:

1. Chinese and Spanish -> English (NLLB-200 600M) runs through CTranslate2 int8 instead of PyTorch fp32.
   Measured on a 12-bubble page: 2.6 s instead of 12.1 s on the CPU, same output. The CTranslate2 copy of the model is
   converted once from the downloaded one (~15 s, 600 MB) into MANGACOLOR_CT2_DIR.

2. Both CTranslate2 translators (that one and Sugoi for Japanese) run on the GPU when the app allows it, and on
   the CPU otherwise. The app writes "cuda" or "cpu" into MANGACOLOR_TRANSLATE_DEVICE_FILE: "cpu" while the
   high-quality colorizer is loaded, because the GPU (8 GB) has no room for both. A watcher moves the models
   between pages; the GPU needs the CUDA 12 cuBLAS DLLs (pip package nvidia-cublas-cu12). Measured: 0.25 s
   instead of 2.6 s for the same page, ~1 GB of GPU memory. Any CUDA error falls back to the CPU for good.

3. NLLB guesses the page's language only among the languages the app uses it for (MANGACOLOR_NLLB_LANGS,
   e.g. "zh,es"), not among all 200: a page of short Spanish lines could otherwise be taken for German.
"""
import importlib.abc
import importlib.util
import os
import sys
import threading
import time

# CUDA 12 runtime DLLs for CTranslate2 (from pip's nvidia-* packages in this venv), found through PATH
_NV = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
_NV_BINS = [os.path.join(_NV, d, "bin") for d in ("cublas", "cuda_nvrtc")]
if os.path.isdir(_NV_BINS[0]):
    os.environ["PATH"] = os.pathsep.join(_NV_BINS + [os.environ.get("PATH", "")])

_DEVICE_FILE = os.environ.get("MANGACOLOR_TRANSLATE_DEVICE_FILE")
_gpu_failed = False
_lock = threading.RLock()   # one translation or device move at a time
_models = []                # translator objects that hold a CTranslate2 model


def _wanted_device() -> str:
    if _gpu_failed or not _DEVICE_FILE or not os.path.isdir(_NV_BINS[0]):
        return "cpu"
    try:
        with open(_DEVICE_FILE) as f:
            return "cuda" if f.read().strip() == "cuda" else "cpu"
    except OSError:
        return "cpu"


def _build(path: str, device: str):
    import ctranslate2
    if device == "cuda":
        return ctranslate2.Translator(path, device="cuda", device_index=0, compute_type="int8_float16")
    return ctranslate2.Translator(path, device="cpu", compute_type="int8", inter_threads=1,
                                  intra_threads=max(1, (os.cpu_count() or 2) // 2))


def _ensure_device(obj):
    """Put obj.model on the device the app wants now."""
    global _gpu_failed
    want = _wanted_device()
    if getattr(obj, "_mc_device", None) == want or not getattr(obj, "_mc_path", None):
        return
    try:
        new = _build(obj._mc_path, want)
    except Exception as e:  # CUDA DLLs missing, out of memory, ...
        if want == "cpu":
            raise
        _gpu_failed = True
        print(f"[mangacolor] translator stays on the CPU: {e}", flush=True)
        new, want = _build(obj._mc_path, "cpu"), "cpu"
    old, obj.model, obj._mc_device = getattr(obj, "model", None), new, want
    del old
    print(f"[mangacolor] {type(obj).__name__} on {want}", flush=True)


def _watch():
    while True:
        time.sleep(0.5)
        with _lock:
            for obj in list(_models):
                if getattr(obj, "model", None) is not None:
                    try:
                        _ensure_device(obj)
                    except Exception as e:
                        print(f"[mangacolor] device move failed: {e}", flush=True)


def _register(obj, path, current=None):
    """current: the device obj.model is already on (None: it has no model yet)."""
    obj._mc_path, obj._mc_device = path, current
    with _lock:
        _ensure_device(obj)
        if obj not in _models:
            _models.append(obj)
    if not getattr(_register, "started", False):
        _register.started = True
        threading.Thread(target=_watch, daemon=True, name="mangacolor-device").start()


def _run_on_wanted_device(obj, fn):
    """Run fn() under the lock on the wanted device; a CUDA error retries once on the CPU."""
    global _gpu_failed
    with _lock:
        _ensure_device(obj)
        try:
            return fn()
        except RuntimeError as e:
            if obj._mc_device != "cuda":
                raise
            _gpu_failed = True
            print(f"[mangacolor] GPU translation failed, using the CPU from now on: {e}", flush=True)
            _ensure_device(obj)
            return fn()


# ------------------------------------------------------------------ Chinese and Spanish: NLLB through CTranslate2
def _patch_nllb(mod):
    cls = mod.NLLBTranslator

    async def _load(self, from_lang, to_lang, device):
        import ctranslate2
        from transformers import AutoTokenizer
        out = os.path.join(os.environ.get("MANGACOLOR_CT2_DIR", "ct2"),
                           self._TRANSLATOR_MODEL.split("/")[-1] + "-ct2-int8")
        if not os.path.exists(os.path.join(out, "model.bin")):
            self.logger.info(f"Converting {self._TRANSLATOR_MODEL} for CTranslate2 (one time, ~15 s)")
            ctranslate2.converters.TransformersConverter(self._TRANSLATOR_MODEL).convert(out, quantization="int8",
                                                                                         force=True)
        self.device = "cpu"
        self.tokenizer = AutoTokenizer.from_pretrained(self._TRANSLATOR_MODEL)
        _register(self, out)

    def _translate_batch(self, from_lang, to_lang, queries):
        try:
            self.tokenizer.src_lang = from_lang
            src = [self.tokenizer.convert_ids_to_tokens(self.tokenizer.encode(q)) for q in queries]
            res = _run_on_wanted_device(self, lambda: self.model.translate_batch(
                src, target_prefix=[[to_lang]] * len(src), beam_size=5, max_decoding_length=256))
            return [self.tokenizer.decode(self.tokenizer.convert_tokens_to_ids(r.hypotheses[0][1:]),
                                          skip_special_tokens=True) for r in res]
        except Exception as e:
            self.logger.error(f"Batch translation failed: {e}")
            return [""] * len(queries)

    import re
    opening = re.compile(r"(?<![\w¡¿])[ijl|](?=[A-ZÁÉÍÓÚÑ])")   # "iEspera!", "jNO": a misread ¡
    sentences = re.compile(r"(?<=[!?])\s+|(?<=[^.]\.)\s+")     # not after "..." (a pause, not an end)

    def _spanish(self, from_lang, to_lang, queries):
        """The OCR reads an opening ¡ as i/j/l, and NLLB often drops one sentence of two in a bubble ("¡Espera!
        ¿Adónde vas?" came back as "Where are you going?"). So ¡ is put back and each sentence is translated
        on its own, all in one batch."""
        parts = [[p for p in sentences.split(opening.sub("¡", q.strip())) if p] or [""] for q in queries]
        flat = [p for ps in parts for p in ps]
        done = iter(self._translate_batch(from_lang, to_lang, flat))
        return [" ".join(next(done) for _ in ps).strip() for ps in parts]

    orig_infer = cls._infer
    langs = [c for c in os.environ.get("MANGACOLOR_NLLB_LANGS", "").split(",") if c in mod.ISO_639_1_TO_FLORES_200]
    ident = None

    async def _infer(self, from_lang, to_lang, queries):
        # guess the page's language only among the ones NLLB is used for (mangacolor's SOURCES), see translate_client
        nonlocal ident
        if from_lang == "auto" and len(langs) > 1:
            if ident is None:
                from py3langid.langid import MODEL_FILE, LanguageIdentifier
                ident = LanguageIdentifier.from_model_file(MODEL_FILE)
                ident.set_languages(langs)
            from_lang = mod.ISO_639_1_TO_FLORES_200[ident.classify("\n".join(queries))[0]]
        elif from_lang == "auto" and langs:
            from_lang = mod.ISO_639_1_TO_FLORES_200[langs[0]]
        if from_lang == "spa_Latn":
            return _spanish(self, from_lang, to_lang, queries)
        return await orig_infer(self, from_lang, to_lang, queries)

    cls._load = _load
    cls._infer = _infer
    cls._translate_batch = _translate_batch


# ------------------------------------------------------------------ Japanese: Sugoi (already CTranslate2)
def _patch_sugoi(mod):
    cls = mod.JparacrawlTranslator
    orig_load, orig_infer = cls._load, cls._infer

    async def _load(self, from_lang, to_lang, device):
        await orig_load(self, from_lang, to_lang, "cpu")
        p = self.load_params
        _register(self, self._get_file_path(self._CT2_MODEL_FOLDERS[f"{p['from_lang']}-{p['to_lang']}"]), "cpu")

    async def _infer(self, from_lang, to_lang, queries):
        with _lock:
            _ensure_device(self)
            try:
                return await orig_infer(self, from_lang, to_lang, queries)
            except RuntimeError as e:
                global _gpu_failed
                if self._mc_device != "cuda":
                    raise
                _gpu_failed = True
                print(f"[mangacolor] GPU translation failed, using the CPU from now on: {e}", flush=True)
                _ensure_device(self)
                return await orig_infer(self, from_lang, to_lang, queries)

    async def _unload(self):
        with _lock:
            if self in _models:
                _models.remove(self)
            self.model = None
            del self.sentence_piece_processors

    cls._load, cls._infer, cls._unload = _load, _infer, _unload


_PATCHES = {"manga_translator.translators.nllb": _patch_nllb,
            "manga_translator.translators.sugoi": _patch_sugoi}


class _PatchAfterImport(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        patch = _PATCHES.get(name)
        if patch is None:
            return None
        sys.meta_path.remove(self)
        try:
            spec = importlib.util.find_spec(name)
        finally:
            sys.meta_path.insert(0, self)
        if spec is None or spec.loader is None:
            return spec
        exec_module = spec.loader.exec_module

        def exec_and_patch(module):
            exec_module(module)
            patch(module)

        spec.loader.exec_module = exec_and_patch
        return spec


sys.meta_path.insert(0, _PatchAfterImport())
