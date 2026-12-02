# Manga Colorizer (local)

Colorize black-and-white manga and translate Japanese to English, entirely on your own PC. Nothing is uploaded anywhere.

- **Live overlay:** colorizes (and translates) whatever manga is on your screen as you scroll, in any browser.
- **Web app:** single pages or whole chapters (`.zip`/`.cbz`), with a fast mode and a high-quality diffusion mode.

## Install
Requirements: Windows 10/11, an NVIDIA GPU (8 GB VRAM is enough), [Python 3.12](https://www.python.org/downloads/) with the `py` launcher, and [git](https://git-scm.com/). About 40 GB of disk space.

```
git clone https://github.com/Electronukem/mangacolorer.git
cd mangacolorer
setup.bat
```
`setup.bat` creates the Python environments, downloads the models (the high-quality model is ~16 GB) and installs the translator. Re-run it any time to repair.

## 1. Live overlay: read in any browser, colorized and translated as you scroll
Double-click **`Live Overlay.bat`**. A rainbow icon appears in the system tray.

Open manga in DuckDuckGo (or Chrome, Edge, Firefox…) on your vertical monitor and read as usual:
- Black-and-white pages turn color when you stop scrolling (about 0.3 s). Japanese speech bubbles switch to English a couple of seconds later.
- While you scroll, the colors slide with the page. Newly revealed parts show briefly in black and white until they're processed.
- It only acts when a browser is the focused window on that monitor, and only paints grayscale manga. Colored UI, ads and your other apps are left alone.

| Hotkey | Does |
|---|---|
| Ctrl+Alt+C | overlay on/off |
| Ctrl+Alt+T | translation on/off |
| Ctrl+Alt+H | re-do the current screen in **High quality** (~18 s) |
| Ctrl+Alt+A | select the reading area (drag a box; Enter = whole screen) |
| Ctrl+Alt+Q | quit |

The same options are in the tray icon's right-click menu. Settings are saved in `live_config.json`; for example, `apps` lists the programs it activates for.

## 2. Web app: single pages and whole chapters
Double-click **`Start.bat`**. It opens http://127.0.0.1:7860.
- **Mode**: ⚡ Fast (~0.3 s/page) or ✨ High quality (~15 s/page, much better colors, follows color hints like "pink hair, navy uniform").
- **Translate Japanese → English**: checkbox (~2–3 s/page).
- **Batch / chapters**: drop pages or `.zip`/`.cbz` chapters, or paste a folder path. Results go to `outputs\`, plus a `.cbz`.

## Under the hood
| Step | Model | Where |
|---|---|---|
| Fast colorize | AlacGAN (qweasdd/manga-colorization-v2, from [BinitDOX/Manga-Colorizer](https://github.com/BinitDOX/Manga-Colorizer)) + FFDNet denoiser | `models/` |
| HQ colorize | FLUX.2 [klein] 4B (Apache-2.0), 4-step image editing | `models/flux2-klein-4b/` |
| Upscale (optional) | Real-ESRGAN x4plus anime 6B | `models/` |
| Translate | [manga-image-translator](https://github.com/zyddnys/manga-image-translator): text detection → 48px OCR → Sugoi V4 (offline JA→EN) → LaMa inpainting → manga2eng lettering | `mit/`, own venv `.venv-mit` |

Notes:
- Colors are painted at low resolution and transferred onto your full-resolution page, so line art and lettering stay exactly as drawn.
- HQ streams its weights from system RAM block by block, so it needs about 2 GB of VRAM and can share the 8 GB GPU with the translator.
- The translator runs as a local server on 127.0.0.1:5003/5004 (log: `outputs\translator.log`). Its built-in authentication between its own two processes is broken upstream, so it's disabled. Both ports only listen on this PC.
- Translation quality is that of an offline model: good for normal dialogue, rougher for slang, puns and very short fragments.

## Files
- `live.py`: the overlay · `app.py`: the web app
- `mangacolor/pipeline.py` (fast), `mangacolor/hq.py` (HQ), `mangacolor/translate_client.py` (translator)
- `setup.bat` / `download_models.py`: install, reinstall or repair everything

## License
MIT, see [LICENSE](LICENSE). A few vendored files keep their original permissive licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The FFDNet denoiser code (GPL-3.0), the translator (GPL-3.0) and the model weights are not in this repository: `setup.bat` downloads them, and each keeps its own license.
