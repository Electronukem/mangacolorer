"""Manga Colorizer: a local web UI. Run:  .venv\\Scripts\\python app.py   (or double-click Start.bat)"""
import os

os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"   # nothing leaves this machine
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["DISABLE_TELEMETRY"] = "1"

import random
import re
import threading
import time
import zipfile
from pathlib import Path

import gradio as gr
import numpy as np
import torch
from PIL import Image

from mangacolor import hq, translate_client
from mangacolor.pipeline import MangaPipeline, Settings, is_already_colored

ROOT = Path(__file__).resolve().parent
OUTPUTS = ROOT / "outputs"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
ARCHIVE_EXT = {".zip", ".cbz"}
FAST = "⚡ Fast"
HQ = "✨ High quality (diffusion)"

print("[*] Loading models...")
PIPE = MangaPipeline()
DEVICE_LABEL = (f"GPU: {torch.cuda.get_device_name(0)}" if PIPE.device.type == "cuda" else "CPU (slow)")
print(f"[+] Ready on {DEVICE_LABEL}")

_hq = None
_hq_lock = threading.Lock()


def get_hq() -> "hq.HQColorizer":
    """The diffusion model is big (~16 GB on disk), so it's only loaded the first time HQ mode is used.
    Next to the translator (up to ~3.2 GB of GPU memory) the 4-bit model would overflow an 8 GB GPU, which makes
    Windows spill into system RAM (~4x slower), so it is streamed instead (~1.5 GB less, ~1 s/page slower)."""
    global _hq
    with _hq_lock:
        want = "stream" if _tr is not None else "auto"
        if _hq is not None and want == "stream" and _hq.mode != "stream":
            _hq.unload()
            _hq = None
        if _hq is None:
            if not hq.is_available():
                raise gr.Error("High-quality model isn't downloaded yet. Run setup.bat, then restart.")
            if PIPE.device.type != "cuda":
                raise gr.Error("High-quality mode needs an NVIDIA GPU.")
            gr.Info("Loading the high-quality model (first time only, about a minute)…")
            translate_client.set_translator_device(False)  # no room on the GPU for both
            t = time.time()
            _hq = hq.HQColorizer(mode=want)
            print(f"[+] HQ model loaded ({_hq.mode}) in {time.time() - t:.0f}s")
    return _hq


_tr = None
_tr_lock = threading.Lock()


def get_translator() -> "translate_client.Translator":
    """Starts the local translation server (Japanese/Chinese/Spanish -> English) the first time translation is used."""
    global _tr
    with _tr_lock:
        if _tr is None:
            if not translate_client.is_installed():
                raise gr.Error("Translator isn't installed yet. Run setup.bat, then restart.")
            gr.Info("Starting the translator (first time only, ~30 s)…")
            tr = translate_client.Translator()
            translate_client.set_translator_device(_hq is None)  # GPU unless the HQ model already took it
            tr.start()
            tr.translate(np.full((256, 256, 3), 255, np.uint8))  # load its models
            _tr = tr
    return _tr


# ---------------------------------------------------------------- shared
OPT_NAMES = ["mode", "hint", "megapixels", "seed", "size", "denoise", "sigma", "keep_lines", "upscale",
             "skip_colored", "fmt", "translate", "steps"]


def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def load_rgb(path_or_file) -> np.ndarray:
    with Image.open(path_or_file) as im:
        return np.array(im.convert("RGB"))


def save(img: np.ndarray, path: Path, fmt: str) -> Path:
    path = path.with_suffix({"PNG": ".png", "JPG": ".jpg", "WEBP": ".webp"}[fmt])
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.fromarray(img)
    if fmt == "JPG":
        im.save(path, quality=95, subsampling=0)
    elif fmt == "WEBP":
        im.save(path, quality=95, method=4)
    else:
        im.save(path, compress_level=4)
    return path


def process(image: np.ndarray, o: dict, reference: np.ndarray | list | None = None) -> np.ndarray:
    upscale = {"Off": 1, "2x": 2, "4x": 4}[o["upscale"]]
    source = TR_CHOICES.get(o["translate"])
    if source:
        # translate first (on the black & white page), then colorize the English version
        image = get_translator().translate(np.ascontiguousarray(image[..., :3]) if image.ndim == 3
                                           else np.dstack([image] * 3), source=source)
    if o["mode"] == HQ:
        if o["skip_colored"] and is_already_colored(image):
            rgb = image[..., :3]
        else:
            s = hq.HQSettings(hint=o["hint"] or "", megapixels=float(o["megapixels"]), seed=int(o["seed"]),
                              steps=int(o["steps"]), keep_lines=bool(o["keep_lines"]))
            try:
                rgb = get_hq().colorize(image, s, reference=reference)
            except torch.OutOfMemoryError:
                torch.cuda.empty_cache()
                raise gr.Error("Ran out of GPU memory. Lower 'Diffusion resolution' in the HQ options "
                               "and close other GPU-heavy apps.")
        return PIPE.upscale(rgb, upscale)
    return PIPE.colorize(image, Settings(size=int(o["size"]), denoise=bool(o["denoise"]),
                                         denoise_sigma=int(o["sigma"]), keep_lines=bool(o["keep_lines"]),
                                         upscale=upscale, skip_colored=bool(o["skip_colored"])))


# ---------------------------------------------------------------- single page
def colorize_one(image, reference, *vals):
    if image is None:
        raise gr.Error("Drop a manga page first.")
    o = dict(zip(OPT_NAMES, vals))
    t = time.time()
    out = process(image, o, reference if o["mode"] == HQ else None)
    took = time.time() - t
    path = save(out, OUTPUTS / "single" / time.strftime("page_%Y%m%d_%H%M%S"), o["fmt"])
    h, w = out.shape[:2]
    extra = f" · seed {int(o['seed'])}" if o["mode"] == HQ else ""
    return (image, out), str(path), f"Done in {took:.1f}s · {w}×{h}{extra} · saved to {path}"


# ---------------------------------------------------------------- batch
def collect_jobs(files, folder):
    """Returns a list of (display_name, relative_output_path, opener) tuples."""
    jobs = []

    def add_archive(arc: Path):
        zf = zipfile.ZipFile(arc)
        names = sorted((n for n in zf.namelist()
                        if Path(n).suffix.lower() in IMG_EXT and not n.startswith("__MACOSX")), key=natural_key)
        for n in names:
            jobs.append((f"{arc.name}/{n}", Path(arc.stem) / n, lambda zf=zf, n=n: zf.open(n)))

    for f in files or []:
        p = Path(f if isinstance(f, str) else f.name)
        if p.suffix.lower() in ARCHIVE_EXT:
            add_archive(p)
        elif p.suffix.lower() in IMG_EXT:
            jobs.append((p.name, Path(p.name), lambda p=p: p))

    if folder and folder.strip():
        root = Path(folder.strip().strip('"'))
        if not root.is_dir():
            raise gr.Error(f"Folder not found: {root}")
        for p in sorted(root.rglob("*"), key=lambda q: natural_key(str(q))):
            if p.suffix.lower() in IMG_EXT:
                jobs.append((str(p.relative_to(root)), Path(root.name) / p.relative_to(root), lambda p=p: p))
            elif p.suffix.lower() in ARCHIVE_EXT:
                add_archive(p)
    return jobs


def colorize_batch(files, folder, reference, anchor, make_archive, *vals, progress=gr.Progress()):
    o = dict(zip(OPT_NAMES, vals))
    jobs = collect_jobs(files, folder)
    if not jobs:
        raise gr.Error("Add some images / .zip / .cbz files, or enter a folder path.")
    hq_mode = o["mode"] == HQ
    if hq_mode:
        get_hq()  # load up front so the progress bar reflects real page times
    refs = [reference] if hq_mode and reference is not None else []
    anchored = False
    run_dir = OUTPUTS / time.strftime("batch_%Y%m%d_%H%M%S")
    written, gallery, errors = [], [], []
    t0 = time.time()
    for name, rel, opener in progress.tqdm(jobs, desc="Colorizing"):
        try:
            page = load_rgb(opener())
            out = process(page, o, refs or None)
            if hq_mode and anchor and not anchored and not is_already_colored(page):
                refs.append(out)  # the first colored page is a color reference for the rest
                anchored = True
            path = save(out, run_dir / rel, o["fmt"])
            written.append(path)
            gallery.append((str(path), name))
        except gr.Error:
            raise
        except Exception as e:  # keep going on a bad page
            errors.append(f"{name}: {e}")
    took = time.time() - t0

    download = None
    if make_archive and written:
        # pack everything from this run into one .cbz (a .cbz is just a .zip, any reader opens it)
        arc = run_dir.with_suffix(".cbz")
        with zipfile.ZipFile(arc, "w", zipfile.ZIP_STORED) as zf:
            for p in written:
                zf.write(p, p.relative_to(run_dir))
        download = str(arc)

    msg = (f"Colorized {len(written)}/{len(jobs)} pages in {took:.1f}s "
           f"({took / max(len(jobs), 1):.1f}s/page) → {run_dir}")
    if errors:
        msg += "\n\nFailed:\n" + "\n".join(errors)
    return gallery, download, msg


def open_outputs():
    OUTPUTS.mkdir(exist_ok=True)
    os.startfile(OUTPUTS)  # Windows Explorer


# ---------------------------------------------------------------- UI
CSS = """
#title {text-align:center; margin-bottom:0}
#sub {text-align:center; opacity:.7; margin-top:4px}
footer {display:none !important}
"""
HQ_READY = hq.is_available()
TR_OFF = "Off"
TR_CHOICES = {TR_OFF: None, **{f"From {name}": code for code, (name, _m) in translate_client.SOURCES.items()}}

with gr.Blocks(title="Manga Colorizer") as demo:
    gr.Markdown("# 🎨 Manga Colorizer", elem_id="title")
    gr.Markdown(f"Runs 100% locally · {DEVICE_LABEL}", elem_id="sub")

    mode = gr.Radio([FAST, HQ], value=FAST, label="Mode", interactive=HQ_READY,
                    info="Fast: ~0.3 s/page (AlacGAN). High quality: ~7–14 s/page (FLUX.2 klein 4B), much "
                         "better colors, follows your color hints. First HQ run loads the model (~30 s)." + ("" if HQ_READY else
                         "  ⚠ HQ model not downloaded. Run setup.bat to enable it."))
    translate = gr.Radio(list(TR_CHOICES), value=TR_OFF, label="Translate to English",
                         interactive=translate_client.is_installed(),
                         info="Erases the text in speech bubbles and letters in an English translation (offline, "
                              "a few s/page; first use starts the translator, ~30 s; the first Chinese or "
                              "Spanish page downloads its model, ~2.5 GB, once).")

    with gr.Group(visible=False) as hq_box:
        with gr.Row():
            hint = gr.Textbox(label="Color hints (optional)", scale=3, lines=1,
                              placeholder="e.g. the girl has long pink hair, green eyes and a navy school uniform; sunset sky")
            seed = gr.Number(0, label="Seed", precision=0, minimum=0, scale=1,
                             info="Change for a different variation.")
            steps = gr.Slider(2, 4, value=4, step=1, label="Steps", scale=1,
                              info="4 = best. 2 = about twice as fast, nearly the same.")
            megapixels = gr.Slider(0.5, 1.0, value=0.8, step=0.1, label="Diffusion resolution (MP)", scale=2,
                                   info="At 4 steps: 0.5 ≈ 8 s · 0.8 ≈ 14 s per page. 0.8+ picks better colors.")

    with gr.Accordion("More settings", open=False):
        with gr.Row():
            keep_lines = gr.Checkbox(True, label="Keep original sharp linework & lettering",
                                     info="Colors are applied onto your full-res page; lines and text stay exactly as drawn.")
            skip_colored = gr.Checkbox(True, label="Skip pages that are already in color")
        with gr.Row():
            size = gr.Slider(384, 1024, value=576, step=32, label="Fast mode: color detail (network width, px)",
                             info="576 = what the model was trained on.")
            denoise = gr.Checkbox(True, label="Fast mode: denoise first")
            sigma = gr.Slider(0, 75, value=25, step=1, label="Fast mode: denoise strength")
        with gr.Row():
            upscale = gr.Radio(["Off", "2x", "4x"], value="Off", label="AI upscale (Real-ESRGAN anime)",
                               info="Only useful for small/low-res source pages.")
            fmt = gr.Radio(["PNG", "JPG", "WEBP"], value="JPG", label="Output format")

    opts = [mode, hint, megapixels, seed, size, denoise, sigma, keep_lines, upscale, skip_colored, fmt, translate, steps]

    with gr.Tab("Single page"):
        with gr.Row():
            with gr.Column(scale=2):
                inp = gr.Image(type="numpy", label="Black & white page (drop / paste / click)",
                               sources=["upload", "clipboard"], height=520)
                with gr.Accordion("Color reference image (HQ mode, optional)", open=False, visible=False) as ref_box:
                    ref = gr.Image(type="numpy", label="A colored page / character art to copy colors from",
                                   sources=["upload", "clipboard"], height=220)
                with gr.Row():
                    btn = gr.Button("Colorize", variant="primary", size="lg", scale=3)
                    reroll = gr.Button("🎲 Another variation", size="lg", scale=2, visible=False)
            with gr.Column(scale=3):
                out = gr.ImageSlider(type="numpy", label="Before ↔ After (drag the slider)", height=560)
                status = gr.Markdown()
                dl = gr.File(label="Download")
        btn.click(colorize_one, [inp, ref] + opts, [out, dl, status])
        inp.upload(colorize_one, [inp, ref] + opts, [out, dl, status])
        reroll.click(lambda: random.randint(1, 2**31 - 1), None, seed).then(
            colorize_one, [inp, ref] + opts, [out, dl, status])

    with gr.Tab("Batch / chapters"):
        with gr.Row():
            with gr.Column():
                files = gr.File(file_count="multiple", file_types=["image", ".zip", ".cbz"],
                                label="Drop pages, or whole chapters as .zip / .cbz")
                folder = gr.Textbox(label="…or a folder path on this PC (subfolders included)",
                                    placeholder=r"C:\Manga\My Series\Chapter 12")
                with gr.Group(visible=False) as bref_box:
                    anchor = gr.Checkbox(True, label="Same colors on every page: use the first colored page as a "
                                                     "color reference for the rest",
                                         info="Keeps each character's hair, eye and clothing colors the same "
                                              "through the chapter (about 2.5 s more per page).")
                    bref = gr.Image(type="numpy", label="Color reference (optional)", height=180,
                                    sources=["upload", "clipboard"])
                make_archive = gr.Checkbox(True, label="Also pack the results into a .cbz")
                bbtn = gr.Button("Colorize all", variant="primary", size="lg")
                bstatus = gr.Markdown()
                bdl = gr.File(label="Download .cbz")
                gr.Button("Open outputs folder").click(open_outputs)
            with gr.Column(scale=2):
                gallery = gr.Gallery(label="Results", columns=4, height=720, object_fit="contain")
        bbtn.click(colorize_batch, [files, folder, bref, anchor, make_archive] + opts, [gallery, bdl, bstatus])

    def on_mode(m):
        on = m == HQ
        return [gr.update(visible=on)] * 4

    mode.change(on_mode, mode, [hq_box, ref_box, reroll, bref_box])

    gr.Markdown(f"Results are saved to `{OUTPUTS}`")

if __name__ == "__main__":
    demo.queue(default_concurrency_limit=1).launch(
        server_name="127.0.0.1", server_port=7860, inbrowser=True,
        theme=gr.themes.Soft(), css=CSS, allowed_paths=[str(OUTPUTS)],
    )
