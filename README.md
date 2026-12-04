<div align="center">

<img src="docs/icon.png" width="80" alt="">

# Manga Colorizer

**Colorize black-and-white manga and translate it to English, live, as you read. Entirely on your own PC.**

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![NVIDIA GPU, 8 GB](https://img.shields.io/badge/NVIDIA-8%20GB%20GPU-76B900?logo=nvidia&logoColor=white)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Runs offline](https://img.shields.io/badge/runs-100%25%20offline-2d5bd6)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

<img src="docs/hero.jpg" width="820" alt="A black-and-white manga page with Japanese speech bubbles, and the same page in color with the bubbles in English">

<sub>Demo page: original art drawn by the bundled FLUX.2 model, Japanese lines written for the demo. The colors and the translation on the right are this tool's own output, untouched.</sub>

</div>

## What it does

- 🖥️ **Live overlay.** Read manga in any browser, and the pages on your screen turn color when you stop scrolling. A see-through window over the page does the painting, so it works with every site and reader.
- ⚡ **Fast colors in ~0.3 s**, then ✨ **high quality by itself** if you stay on a screen. Scrolling away cancels it, so the next screen is never held up.
- 🈯 **Translates Japanese or Chinese to English.** It erases the original text and letters in the translation, in the speech bubbles themselves.
- 🎛️ **Control panel** on any monitor, plus a tray icon and hotkeys.
- 📚 **Web app** for single pages and whole chapters (`.zip`/`.cbz`), with color hints like "pink hair, navy uniform".
- 🔒 **Nothing leaves your PC.** No accounts, no cloud APIs. The models run locally on your GPU and CPU.

## Fast or high quality

<img src="docs/modes.jpg" alt="The translated page in black and white, with fast colors, and with high-quality colors">

| | Fast | High quality |
|---|---|---|
| Model | AlacGAN | FLUX.2 [klein] 4B |
| Time per screen | ~0.3 s | ~8 s at 2 steps, ~14 s at 4 |
| Good for | instant color while you scroll | the screen you're actually reading |

The live overlay uses both: fast colors right away, then high quality once you've stayed on a screen for 1.5 s.

## Install

You need Windows 10/11, an NVIDIA GPU with 8 GB of memory, [Python 3.12](https://www.python.org/downloads/) with the `py` launcher, [git](https://git-scm.com/), and about 40 GB of disk space.

```
git clone https://github.com/Electronukem/mangacolorer.git
cd mangacolorer
setup.bat
```

`setup.bat` creates the Python environments, downloads the models (the high-quality one is ~16 GB), installs the translator and puts a **Live Manga Overlay** shortcut on your desktop. Run it again any time to repair.

## 1. Live overlay

Double-click **Live Manga Overlay** on your desktop (or `Live Overlay.bat`). The control panel opens next to your reading monitor, and a rainbow icon appears in the tray. Then read manga in your browser as usual:

- Black-and-white pages turn color when you stop scrolling. Speech bubbles switch to English a few seconds later: Japanese in ~3 s, Chinese in ~7 s.
- Stay on a screen and it's redone in high quality, about 10 s after you stop.
- While you scroll, the colors slide with the page. Newly revealed parts show in black and white until they're processed.
- It only acts while a browser is the focused window on the reading monitor, and only paints grayscale manga. Colored pages, ads and your other apps are left alone.

<p align="center"><img src="docs/panel.png" width="640" alt="The control panel: status, switches, actions, reading area and high-quality settings, and an activity log"></p>

**The control panel** opens wherever you last left it. Closing it hides it to the tray; click the tray icon or press Ctrl+Alt+P to bring it back. It has:
- **Status:** what the overlay is doing, whether each model is ready, and GPU memory in use.
- **Switches:** overlay, colorize, translate (from **Japanese** or **Chinese**), and automatic high quality.
- **This screen:** high quality now, redo, clear colors.
- **Where to read:** which monitor, a selected area or the whole screen, and which programs it works in.
- **High quality:** how long to wait on a screen, 2–4 steps, and the memory mode.
- **Activity:** what it has done. The full log is in `outputs\live.log`.

| Hotkey | Does |
|---|---|
| Ctrl+Alt+C | overlay on/off |
| Ctrl+Alt+T | translation on/off |
| Ctrl+Alt+H | high quality for this screen now |
| Ctrl+Alt+A | select the reading area (drag a box; Enter = whole screen) |
| Ctrl+Alt+P | show the control panel |
| Ctrl+Alt+Q | quit |

Settings are saved in `live_config.json`:
- `apps`: the programs it works in.
- `tr_source` (`ja`): the language to translate from, `ja` or `zh`.
- `hq_delay_ms` (1500): how long to stay on a screen before high quality starts.
- `hq_steps` (2): 4 is slightly more refined and takes about twice as long.
- `hq_mode` (`auto`): see [Under the hood](#under-the-hood).

## 2. Web app: pages and whole chapters

Double-click **`Start.bat`**. It opens http://127.0.0.1:7860 in your browser.
- **Mode:** Fast (~0.3 s/page) or High quality (~12 s/page at 4 steps, ~7 s at 2). High quality follows color hints like "pink hair, navy uniform".
- **Translate to English:** Off, From Japanese (~3 s/page) or From Chinese (~7 s/page).
- **Chapters:** drop pages or `.zip`/`.cbz` files, or paste a folder path. Results go to `outputs\`, plus a `.cbz`.

## Under the hood

| Step | Model | Where |
|---|---|---|
| Fast colors | AlacGAN (qweasdd/manga-colorization-v2, via [BinitDOX/Manga-Colorizer](https://github.com/BinitDOX/Manga-Colorizer)) + FFDNet denoiser | `models/` |
| High quality | [FLUX.2 [klein] 4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) (Apache-2.0), 2–4 step image editing; a 4-bit copy is made on first use | `models/flux2-klein-4b/`, `models/flux2-klein-4b-nf4/` |
| Upscale (optional) | Real-ESRGAN x4plus anime 6B | `models/` |
| Translate | [manga-image-translator](https://github.com/zyddnys/manga-image-translator): text detection → 48px OCR → Sugoi V4 (Japanese) or NLLB-200 600M (Chinese) → LaMa inpainting → manga2eng lettering | `mit/`, own venv `.venv-mit` |

- **Line art stays sharp.** Colors are painted at low resolution and transferred onto your full-resolution page, so lines and lettering stay exactly as drawn.
- **High quality fits next to the translator in 8 GB.** It runs one of two ways (`hq_mode`: `auto`, `nf4` or `stream`):
  - **4-bit (nf4):** the model stays on the GPU. Fastest (~7 s at 2 steps), but needs ~4.7 GB of GPU memory.
  - **Streamed:** the model stays in system RAM and is fed to the GPU block by block. Needs ~1.5 GB less and is ~1 s slower.

  `auto` streams whenever the translator is running, because the translator grows to ~3.2 GB of GPU memory. On an 8 GB GPU the two together would overflow it, and Windows would quietly borrow system RAM, making everything about 4× slower.
- **Translation runs on the CPU,** so it doesn't take GPU memory from colorizing. Chinese uses NLLB-200 (distilled 600M, by Meta). It downloads the first time you translate Chinese (~2.5 GB). The 1.3B version was tried: barely better, and twice as slow.
- **English scans aren't re-lettered.** The translator skips lines already in English or another non-CJK alphabet. Detection is per line and can miss, so an occasional English title may still be re-lettered.
- **Translation quality** is that of an offline model: good for normal dialogue, rougher for slang, puns and very short fragments.
- The translator runs as a local server on 127.0.0.1:5003/5004 (log: `outputs\translator.log`). Its built-in authentication between its own two processes is broken upstream, so it's disabled. Both ports only listen on this PC.

## Comparing versions: `evaluate.py`

Before changing a model or setting, run the same test pages through each version and compare them side by side:
```
.venv\Scripts\python.exe evaluate.py --variants fast hq-nf4 hq-nf4,steps=2 hq-stream
```
- **Test pages:** put them in `eval/pages/`. Black-and-white pages work as they are. Color pages (for example official color editions) are turned gray first, and their real colors become an answer key.
- **Viewer:** `outputs\eval\index.html` shows every run so far. Click an image, then use ← → to flip between versions of the same page.
- **Measured per version:** seconds per page, peak GPU memory, structure (does the diffusion model keep the page's layout? Low means it redrew things), colorfulness, and color error against the real colors when there's an answer key.
- **High-quality options:** `mp=` (resolution), `steps=`, `cond=` (resolution of the page copy the model sees), `attn=default`.
- **Translator:** `--with-translator` keeps the translator loaded, as in the live overlay.

## Files

| | |
|---|---|
| `live.py`, `mangacolor/live_panel.py` | live overlay and its control panel |
| `app.py` | web app |
| `evaluate.py` | comparisons |
| `mangacolor/pipeline.py`, `hq.py`, `translate_client.py` | fast colors, high quality, translator client |
| `setup.bat`, `download_models.py` | install, reinstall or repair everything |

## License

MIT, see [LICENSE](LICENSE). A few vendored files keep their original permissive licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The FFDNet denoiser code (GPL-3.0), the translator (GPL-3.0) and the model weights are not in this repository: `setup.bat` downloads them, and each keeps its own license. The demo images in `docs/` were made with this project and are covered by the same MIT license.
