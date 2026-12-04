<div align="center">

<img src="docs/icon.png" width="80" alt="">

# Manga Colorizer

**Read black-and-white manga in color, and in English, as you scroll. Free, and it all runs on your own computer.**

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![NVIDIA graphics card, 8 GB](https://img.shields.io/badge/NVIDIA-8%20GB%20graphics%20card-76B900?logo=nvidia&logoColor=white)
![Works offline](https://img.shields.io/badge/works-offline-2d5bd6)
[![Free, MIT license](https://img.shields.io/badge/free-MIT%20license-yellow)](LICENSE)

<img src="docs/hero.jpg" width="820" alt="A black-and-white manga page with Japanese speech bubbles, and the same page in color with the bubbles in English">

<sub>Left: a black-and-white page with Japanese text. Right: the same page after this app colored it and translated it to English. (The demo page is original art made for this project.)</sub>

</div>

## What is this?

You read manga on your computer as usual, on any website, in any browser. This app watches the pages on your screen and:

- 🎨 **Colors them in.** Black-and-white pages turn color a moment after you stop scrolling.
- ✨ **Then improves the colors.** If you stay on a page, it is redone in much better color a few seconds later.
- 🈯 **Translates them.** Japanese or Chinese speech bubbles are replaced with English.
- 🔒 **Keeps everything on your computer.** No account, no subscription, nothing is uploaded. It even works without internet once it's installed.

It doesn't change the website. It paints the colors and the English text in a see-through layer on top of the page, so it works with every manga site and reader.

There is also a separate page in your browser for **coloring and translating manga files** (single pages or whole chapters) and saving the results.

## Will it work on my computer?

You need:

- **Windows 10 or 11**
- **An NVIDIA graphics card with at least 8 GB of memory**, like most gaming PCs and gaming laptops from the last few years.
- **About 40 GB of free disk space**
- **Internet for the one-time setup** (it downloads about 30 GB)

<details>
<summary><b>How do I check my graphics card?</b></summary>

1. Press **Ctrl + Shift + Esc** to open Task Manager.
2. Click **Performance**, then **GPU** on the left. If there are several, pick the one that says NVIDIA.
3. The name is at the top right (for example "NVIDIA GeForce RTX 3070"). Its memory is shown as **Dedicated GPU memory**: you need 8 GB or more.

AMD and Intel graphics, and Macs, aren't supported.
</details>

## How to install

This takes a few clicks, then a long wait while it downloads.

### 1. Install Python 3.12
Python is a free program that runs this app. Open the [Python 3.12 download page](https://www.python.org/downloads/release/python-31210/), scroll down to **Files**, and click **Windows installer (64-bit)**:

<img src="docs/setup/1-python.png" width="720" alt="The list of Python downloads, with 'Windows installer (64-bit)' outlined">

Open the downloaded file and click **Install Now**. (The page mentions a newer 3.12 version; you can ignore that, because the newer ones have no installer.)

### 2. Install Git
Git is a free tool the setup uses to download one of its parts. Open [git-scm.com/download/win](https://git-scm.com/download/win) and click **Click here to download**:

<img src="docs/setup/2-git.png" width="640" alt="The Git download page, with 'Click here to download' outlined">

Open the downloaded file and keep clicking **Next**, then **Install**. The default options are fine.

### 3. Download this app
At the top of this page, click the green **Code** button, then **Download ZIP**:

<img src="docs/setup/3-download-zip.png" width="330" alt="The Code menu on this page, with 'Download ZIP' outlined">

Unzip the downloaded file (right-click it, **Extract All…**) somewhere with plenty of space, for example `C:\MangaColorizer`.

### 4. Run the setup
Open the unzipped folder and double-click **`setup.bat`**. A black window shows its progress. It downloads about 30 GB, so it can take an hour or more. If it stops for any reason, just run it again: it picks up where it left off.

> If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**. This happens with any program downloaded from the internet that isn't from a big company.

It's finished when the window says **Setup complete**:

<img src="docs/setup/4-setup-done.png" width="640" alt="The setup window: 'Desktop shortcut created: Live Manga Overlay. Setup complete.'">

Press any key to close the window. You'll now find **Live Manga Overlay** <img src="docs/icon.png" width="20" alt=""> on your desktop.

## How to use it

### Read manga in color

1. Double-click **Live Manga Overlay** on your desktop. A small control window opens, and a rainbow circle appears near your clock (if you don't see it, click the small **^** arrow next to the clock). The first start takes about a minute.
2. Open a manga in your browser and read as usual.
3. When you stop scrolling, the page turns color. A few seconds later the speech bubbles switch to English, and if you stay on the page, the colors get better.

<p align="center"><img src="docs/panel.png" width="640" alt="The control window: what the app is doing, on/off switches, buttons and settings"></p>

**The control window** shows what the app is doing and lets you change things:

- **Switches** to turn coloring, translating and the better colors on or off.
- **Translate from:** choose **Japanese** or **Chinese** to match your manga.
- **High quality now:** redo the page on screen with the better colors right away.
- **Where to read:** if you have several screens, choose the one you read on. **Select area** lets you mark the part of the screen where the pages appear.

You can move the window to another screen; it remembers where you put it. Closing it doesn't stop the app; click the rainbow circle near your clock to bring it back. To stop the app completely, click **Quit**.

**Keyboard shortcuts** work even while you're in the browser:

| Press | To |
|---|---|
| Ctrl + Alt + C | turn the colors on or off |
| Ctrl + Alt + T | turn translation on or off |
| Ctrl + Alt + H | get the better colors for this page now |
| Ctrl + Alt + P | show the control window |
| Ctrl + Alt + V | capture chapter previews (see below) |
| Ctrl + Alt + B | translate the captured previews |
| Ctrl + Alt + Q | quit |

### Translate a whole chapter before you read it

Many sites show all the pages of a chapter as small pictures before you read them one by one. The app can translate the chapter from those, so when you then read each page, its English appears right away instead of after a few seconds:

1. Open the page with the small pictures of the chapter.
2. In the control window, under **Chapter previews**, click **Capture previews** (or press Ctrl + Alt + V). If there are more pages further down, scroll down and capture again. Pages it already has are skipped, and pages cut off at the edge of the screen are picked up by the next capture.
3. Click **Translate previews** (or press Ctrl + Alt + B). It works in the background, a couple of seconds per page; the control window shows how far it is.
4. Read the chapter as usual.

This works when the text in the small pictures is big enough to read. Click **Clear** before the next chapter. The normal translation still runs on each page too, and replaces the early English with sharper lettering a few seconds later.

### Color or translate manga files

Double-click **`Start.bat`** in the app's folder. A page opens in your browser:

1. Drop in a page, or a whole chapter (a folder, a `.zip` or a `.cbz` comic file).
2. Choose **Fast** (instant) or **High quality** (better colors, a few seconds per page). In high quality you can also type hints like "pink hair, navy school uniform".
3. Choose whether to translate, and from which language.
4. The results are saved in the **`outputs`** folder.

## Good to know

<img src="docs/modes.jpg" alt="The same page in black and white, with fast colors, and with high-quality colors">

- **Two kinds of color.** The quick colors (middle) appear instantly so you're never waiting. The high-quality colors (right) take about 8 seconds and look much better. When you stay on a page, the app switches to them by itself.
- **It only colors black-and-white manga.** Pages that are already in color, pictures, ads and the rest of the website are left alone.
- **It works while your browser is showing on your reading screen**, even if you're using another program on a different screen: you can scroll the manga with the mouse wheel without clicking it first. If another program covers the reading screen, the colors are hidden until the browser is back.
- **The first Chinese page takes a few minutes**, because the Chinese translator (2.5 GB) downloads the first time you use it. After that it takes a few seconds per page.
- **Translations come from a translator that runs on your computer.** They're good for normal conversation and rougher with jokes, slang and very short lines.
- **Colors are a guess.** The app doesn't know a character's "real" colors, so the same character may get different colors on different pages.

## If something goes wrong

| Problem | Try this |
|---|---|
| Nothing gets colored | Make sure your browser is showing on the screen chosen under **Where to read**, and isn't covered by another window. The top of the control window says what the app is waiting for. |
| Colors are in the wrong place | Use **Select area** in the control window and drag a box over the part of the screen where the pages appear. |
| Everything is slow | Close games or other programs that use the graphics card. The **GPU memory** bar in the control window shows how full it is. |
| `setup.bat` stopped with an error | Run it again. Most errors are interrupted downloads. If it says Python or Git is missing, install them (steps 1–2 above). |
| The control window disappeared | Click the rainbow circle near the clock, or press Ctrl + Alt + P. |

## Technical details

<details>
<summary><b>How it works</b></summary>

| Step | Model | Where |
|---|---|---|
| Fast colors | AlacGAN (qweasdd/manga-colorization-v2, via [BinitDOX/Manga-Colorizer](https://github.com/BinitDOX/Manga-Colorizer)) + FFDNet denoiser | `models/` |
| High quality | [FLUX.2 [klein] 4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) (Apache-2.0), 2–4 step image editing; a 4-bit copy is made on first use | `models/flux2-klein-4b/`, `models/flux2-klein-4b-nf4/` |
| Upscale (optional) | Real-ESRGAN x4plus anime 6B | `models/` |
| Translate | [manga-image-translator](https://github.com/zyddnys/manga-image-translator): text detection → 48px OCR → Sugoi V4 (Japanese) or NLLB-200 600M (Chinese) → LaMa inpainting → manga2eng lettering | `mit/`, own venv `.venv-mit` |

- The overlay captures the reading monitor (~30 fps) with a click-through window that is excluded from screen capture, follows scrolling by phase correlation, and processes a screen once it is still.
- Colors are painted at low resolution and transferred onto the full-resolution page, so lines and lettering stay exactly as drawn.
- High quality runs either fully on the GPU in 4-bit (nf4, ~7 s at 2 steps, ~4.7 GB) or streamed from system RAM block by block (~1.5 GB less, ~1 s slower). `hq_mode: auto` streams whenever the translator is loaded: the translator grows to ~3.2 GB of GPU memory, and both together would overflow 8 GB, where Windows silently spills into system RAM (~4× slower).
- Both translation models run through CTranslate2 (int8), on the GPU when there's room and on the CPU while the high-quality colorizer is loaded (the two don't fit in 8 GB together). This is a small patch loaded into the translator's processes, `mangacolor/mit_patch/sitecustomize.py`; upstream runs Chinese (NLLB) with PyTorch fp32 on the CPU. The app writes `cuda` or `cpu` to `outputs\translator_device.txt` and the translator moves its models between pages. Measured on a 12-bubble Chinese page: translation step 12.1 s → 2.6 s (CPU) → 0.25 s (GPU); whole page 16 s → 5 s (CPU) → 3 s (GPU). The GPU needs NVIDIA's CUDA 12 cuBLAS package in `.venv-mit` (`setup.bat` installs it, ~0.9 GB).
- Lines detected as English or another non-CJK script are skipped (`skip_lang`); detection is per line and can miss.
- The translator runs as a local server on 127.0.0.1:5003/5004 (log: `outputs\translator.log`). Its built-in authentication between its own two processes is broken upstream, so it's disabled. Both ports only listen on this PC.
- Settings live in `live_config.json` (`apps`, `tr_source`, `hq_delay_ms`, `hq_steps`, `hq_mode`, …). The overlay's full log is `outputs\live.log`.
- Install with git instead of the ZIP: `git clone https://github.com/Electronukem/mangacolorer.git`, then `setup.bat`.
</details>

<details>
<summary><b>Comparing versions: <code>evaluate.py</code></b></summary>

Before changing a model or setting, run the same test pages through each version and compare them side by side:
```
.venv\Scripts\python.exe evaluate.py --variants fast hq-nf4 hq-nf4,steps=2 hq-stream
```
- **Test pages:** put them in `eval/pages/`. Black-and-white pages work as they are. Color pages (for example official color editions) are turned gray first, and their real colors become an answer key.
- **Viewer:** `outputs\eval\index.html` shows every run so far. Click an image, then use ← → to flip between versions of the same page.
- **Measured per version:** seconds per page, peak GPU memory, structure (does the diffusion model keep the page's layout?), colorfulness, and color error against the real colors when there's an answer key.
- **Options:** `mp=` (resolution), `steps=`, `cond=` (resolution of the page copy the model sees), `attn=default`; `--with-translator` keeps the translator loaded, as in the live overlay.
</details>

<details>
<summary><b>Files</b></summary>

| | |
|---|---|
| `live.py`, `mangacolor/live_panel.py` | live overlay and its control window |
| `app.py` | the browser page for files |
| `evaluate.py` | comparisons |
| `mangacolor/pipeline.py`, `hq.py`, `translate_client.py` | fast colors, high quality, translator client |
| `setup.bat`, `download_models.py` | install, reinstall or repair everything |
</details>

## License

Free to use, change and share under the MIT license, see [LICENSE](LICENSE). A few included files keep their original permissive licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The FFDNet denoiser code (GPL-3.0), the translator (GPL-3.0) and the AI models are not in this repository: `setup.bat` downloads them, and each keeps its own license. The demo images in `docs/` were made with this project and are covered by the MIT license.
