# Manga Colorizer (local)

Colorize black-and-white manga and translate Japanese or Chinese to English, entirely on your own PC. Nothing is uploaded anywhere.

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
Double-click **`Live Overlay.bat`**. The **control panel** opens on the monitor next to your reading one, and a rainbow icon appears in the system tray. There's no terminal window; its messages are in the panel's Activity log and in `outputs\live.log`.

Open manga in DuckDuckGo (or Chrome, Edge, Firefox…) on your vertical monitor and read as usual:
- Black-and-white pages turn color when you stop scrolling (about 0.3 s). Japanese or Chinese speech bubbles switch to English a few seconds later (Japanese ~3 s, Chinese ~7 s).
- Stay on a screen for a moment and it's redone in **high quality** by itself, about 10 s after you stop (8 s of colorizing, plus translation). Scrolling away cancels it right away, so it never holds up the next screen.
- While you scroll, the colors slide with the page. Newly revealed parts show briefly in black and white until they're processed.
- It only acts when a browser is the focused window on that monitor, and only paints grayscale manga. Colored UI, ads and your other apps are left alone.

| Hotkey | Does |
|---|---|
| Ctrl+Alt+C | overlay on/off |
| Ctrl+Alt+T | translation on/off |
| Ctrl+Alt+H | high quality for the current screen right now |
| Ctrl+Alt+A | select the reading area (drag a box; Enter = whole screen) |
| Ctrl+Alt+P | show the control panel |
| Ctrl+Alt+Q | quit |

**Control panel:** move it to any monitor and it opens there next time. Closing it hides it to the tray. Click the tray icon, press Ctrl+Alt+P, or start `Live Overlay.bat` again to bring it back. It shows:
- **Status:** what the overlay is doing right now, whether the colorizer, translator and high-quality model are ready, and GPU memory in use.
- **Switches:** overlay, colorize, translate (from **Japanese** or **Chinese**), and **High quality when I stay on a screen** (on by default).
- **This screen:** high quality now, redo, clear colors.
- **Where to read:** which monitor, a selected area or the whole screen, and which programs it works in.
- **High quality:** how long to wait on a screen, the number of steps, and the memory mode.

The tray icon's right-click menu has the main switches too. Settings are saved in `live_config.json`:
- `apps`: the programs it activates for.
- `tr_source` (`ja`): the language to translate from, `ja` or `zh`.
- `hq_delay_ms` (1500): how long to stay on a screen before high quality starts.
- `hq_steps` (2): 4 is slightly more refined but takes about twice as long.
- `hq_mode` (`auto`): see the notes below.

## 2. Web app: single pages and whole chapters
Double-click **`Start.bat`**. It opens http://127.0.0.1:7860.
- **Mode**: ⚡ Fast (~0.3 s/page) or ✨ High quality (much better colors, follows color hints like "pink hair, navy uniform"). HQ takes ~12 s/page at 4 steps (default) or ~7 s at 2 steps, which looks nearly the same.
- **Translate to English**: Off, From Japanese (~3 s/page) or From Chinese (~7 s/page).
- **Batch / chapters**: drop pages or `.zip`/`.cbz` chapters, or paste a folder path. Results go to `outputs\`, plus a `.cbz`.

## Under the hood
| Step | Model | Where |
|---|---|---|
| Fast colorize | AlacGAN (qweasdd/manga-colorization-v2, from [BinitDOX/Manga-Colorizer](https://github.com/BinitDOX/Manga-Colorizer)) + FFDNet denoiser | `models/` |
| HQ colorize | FLUX.2 [klein] 4B (Apache-2.0), 2–4 step image editing; 4-bit copy made on first use | `models/flux2-klein-4b/`, `models/flux2-klein-4b-nf4/` |
| Upscale (optional) | Real-ESRGAN x4plus anime 6B | `models/` |
| Translate | [manga-image-translator](https://github.com/zyddnys/manga-image-translator): text detection → 48px OCR → Sugoi V4 (Japanese) or NLLB-200 600M (Chinese), both offline → LaMa inpainting → manga2eng lettering | `mit/`, own venv `.venv-mit` |

Notes:
- Colors are painted at low resolution and transferred onto your full-resolution page, so line art and lettering stay exactly as drawn.
- HQ runs one of two ways, chosen automatically (`hq_mode`: `auto`, `nf4` or `stream`):
  - **4-bit (nf4):** the model stays on the GPU. Fastest (~7 s at 2 steps), but needs ~4.7 GB of GPU memory.
  - **Streamed:** the model stays in system RAM and is fed to the GPU block by block. Needs ~1.5 GB less and is ~1 s slower.

  It streams whenever the translator is running. The translator grows to ~3.2 GB of GPU memory, and on an 8 GB GPU the two together would overflow it. Windows then quietly borrows system RAM, making everything about 4× slower.
- The translator skips lines that are already in English (or another non-Japanese alphabet), so English scans aren't re-lettered. Detection is per line and can miss: an occasional English title may still get re-lettered.
- The translator runs as a local server on 127.0.0.1:5003/5004 (log: `outputs\translator.log`). Its built-in authentication between its own two processes is broken upstream, so it's disabled. Both ports only listen on this PC.
- Translation quality is that of an offline model: good for normal dialogue, rougher for slang, puns and very short fragments.
- Chinese uses NLLB-200 (distilled 600M, by Meta). It is downloaded the first time you translate Chinese (~2.5 GB, a couple of minutes), then loads in ~10 s. Like Sugoi it runs on the CPU, so it doesn't take GPU memory from colorizing. The 1.3B version was tried: barely better, twice as slow (16 s/page).

## Comparing versions: `evaluate.py`
Before changing a model or setting, run the same test pages through each version and compare them side by side:
```
.venv\Scripts\python.exe evaluate.py --variants fast hq-nf4 hq-nf4,steps=2 hq-stream
```
- **Test pages:** put them in `eval/pages/`. Black-and-white pages work as they are. Color pages (for example official color editions) are turned gray first, and their real colors become an answer key.
- **Viewer:** results go to `outputs\eval\`, and `outputs\eval\index.html` shows every run so far. Click an image, then use ← → to flip between versions of the same page.
- **Numbers per version:**
  - seconds per page;
  - peak GPU memory;
  - structure: does the diffusion model keep the page's layout? Low means it redrew things;
  - colorfulness;
  - color error against the real colors, when there's an answer key.
- **HQ options:** `mp=` (resolution), `steps=`, `cond=` (resolution of the page copy the model sees), `attn=default`.
- **Translator:** `--with-translator` keeps the translator loaded, as in the live overlay.

## Files
- `live.py`: the overlay · `mangacolor/live_panel.py`: its control panel · `app.py`: the web app · `evaluate.py`: comparisons
- `mangacolor/pipeline.py` (fast), `mangacolor/hq.py` (HQ), `mangacolor/translate_client.py` (translator)
- `setup.bat` / `download_models.py`: install, reinstall or repair everything

## License
MIT, see [LICENSE](LICENSE). A few vendored files keep their original permissive licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The FFDNet denoiser code (GPL-3.0), the translator (GPL-3.0) and the model weights are not in this repository: `setup.bat` downloads them, and each keeps its own license.
