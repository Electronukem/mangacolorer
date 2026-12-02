"""Fetch the model weights into ./models (skips files that already exist).
   python download_models.py        fast-mode models (~150 MB) + FFDNet denoiser code
   python download_models.py --hq   also the High-quality diffusion model (~16 GB)"""
import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
MODELS.mkdir(exist_ok=True)

# name -> (source kind, source)
WEIGHTS = {
    # AlacGAN colorizer generator (qweasdd/manga-colorization-v2, linked from BinitDOX/Manga-Colorizer README)
    "generator.zip": ("gdrive", "1qmxUEKADkEM4iYLp1fpPLLKnfZ6tcF-t"),
    # FFDNet RGB denoiser (shipped in the Manga-Colorizer repo; Drive link from its legacy readme as fallback)
    "net_rgb.pth": ("gdrive", "161oyQcYpdkVdw8gKz_MA8RD-Wtg9XDp3"),
    # Real-ESRGAN anime upscaler, official release (plain state dict)
    "RealESRGAN_x4plus_anime_6B.pth": (
        "url", "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.2.4/RealESRGAN_x4plus_anime_6B.pth"),
}
# FFDNet denoiser code (GPL-3.0, Matias Tassano), kept out of this MIT repo: fetched unmodified from a pinned
# BinitDOX/Manga-Colorizer commit into third_party/denoising/ and loaded from there by mangacolor/pipeline.py.
FFDNET_BASE = ("https://raw.githubusercontent.com/BinitDOX/Manga-Colorizer/"
               "623f5a2a9dc3bb4fc0c8edbfa2d22de43f8f6ea7/Backend/denoising/")
FFDNET_FILES = {
    "models.py": "c69a8620b8400c1b219b4db6a3034b349e16a6214f58575d9608652f3a41b216",
    "functions.py": "e4508e3736810506f7f0db241550d485e44ec9c6d0fda614d9e56a9a423397a6",
}
LOCAL_COPIES = {"net_rgb.pth": ROOT / "upstream" / "Backend" / "denoising" / "models" / "net_rgb.pth"}


def download_hq():
    """FLUX.2 [klein] 4B (Apache-2.0), ~16 GB, for High-quality mode."""
    from huggingface_hub import snapshot_download
    dst = MODELS / "flux2-klein-4b"
    print("[*] FLUX.2 klein 4B (~16 GB, resumes if interrupted)...")
    snapshot_download("black-forest-labs/FLUX.2-klein-4B", local_dir=dst,
                      ignore_patterns=["*.jpg", "flux-2-klein-4b.safetensors"])  # skip the duplicate single-file copy
    print(f"[+] {dst}")


def download_ffdnet_code():
    dst = ROOT / "third_party" / "denoising"
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "__init__.py").touch()
    for name, sha in FFDNET_FILES.items():
        f = dst / name
        if f.exists() and hashlib.sha256(f.read_bytes()).hexdigest() == sha:
            print(f"[=] FFDNet {name} already present")
            continue
        with urllib.request.urlopen(FFDNET_BASE + name, timeout=60) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError(f"FFDNet {name}: checksum mismatch, not saved")
        f.write_bytes(data)
        print(f"[+] FFDNet {name}")


def main():
    download_ffdnet_code()
    if "--hq" in sys.argv:
        download_hq()
    for name, (kind, src) in WEIGHTS.items():
        dst = MODELS / name
        if dst.exists() and dst.stat().st_size > 0:
            print(f"[=] {name} already present")
            continue
        local = LOCAL_COPIES.get(name)
        if local and local.exists():
            shutil.copy2(local, dst)
        elif kind == "gdrive":
            import gdown
            gdown.download(id=src, output=str(dst), quiet=False)
        else:
            urllib.request.urlretrieve(src, dst)
        print(f"[+] {name}: {dst.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
