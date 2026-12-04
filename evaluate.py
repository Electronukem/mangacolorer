"""Compare colorizer variants on a fixed set of test pages, then browse the results side by side.

    python evaluate.py                                  # default variants on eval/pages
    python evaluate.py --variants fast hq-nf4 hq-fp8 hq-stream --name modes
    python evaluate.py --variants hq-nf4,mp=0.5 hq-nf4,steps=3,cond=0.4
        HQ options: mp (output megapixels), steps, cond (megapixels of the page copy the model sees),
        attn=default (PyTorch's attention pick instead of cuDNN)
    python evaluate.py --with-translator                # run with the translator loaded, as in the live overlay
    python evaluate.py --viewer                         # only rebuild outputs/eval/index.html

Test pages: put images in eval/pages/. Black-and-white pages are colorized as they are. Color pages (for example
official color editions) are turned gray first and the original is kept as the answer key, which adds a
color-accuracy score.

Each variant runs in its own process, so memory measurements don't leak into one another. Results go to
outputs/eval/<run>/<variant>/, and outputs/eval/index.html shows every run so far.

Metrics:
  s/page      median seconds per page, excluding the first (which includes one-time GPU warm-up)
  GPU GB      peak memory in use on the whole GPU while the variant ran, as nvidia-smi reports it (so the
              translator and other programs count too)
  structure   HQ only: how well the diffusion model's own repaint keeps the page's lines and content
              (correlation of edge maps, 1 = identical layout). Low values mean redrawn or invented content.
  colorful    Hasler-Suesstrunk colorfulness of the result (0 = gray, ~30 = moderate, 60+ = vivid)
  color err   only for pages with an answer key: mean color difference (Lab a*b* distance) from the real colors
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
PAGES = ROOT / "eval" / "pages"
OUT = ROOT / "outputs" / "eval"
DEFAULT_VARIANTS = ["fast", "hq-nf4", "hq-nf4,steps=2"]
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


# ------------------------------------------------------------------ metrics
def chroma(rgb: np.ndarray) -> float:
    rgb = rgb.astype(np.int16)
    return float((rgb.max(2) - rgb.min(2)).mean())


def colorfulness(rgb: np.ndarray) -> float:
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    rg, yb = r - g, 0.5 * (r + g) - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _edges(gray: np.ndarray) -> np.ndarray:
    import cv2
    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.0)
    return np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)).ravel()


def structure(gray_in: np.ndarray, raw_rgb: np.ndarray) -> float:
    import cv2
    h, w = raw_rgb.shape[:2]
    a = _edges(cv2.resize(gray_in, (w, h), interpolation=cv2.INTER_AREA))
    b = _edges(cv2.cvtColor((raw_rgb * 255 if raw_rgb.dtype != np.uint8 else raw_rgb).astype(np.uint8),
                            cv2.COLOR_RGB2GRAY))
    return float(np.corrcoef(a, b)[0, 1])


def color_error(out_rgb: np.ndarray, truth_rgb: np.ndarray) -> float:
    import cv2
    w = 512
    h = round(out_rgb.shape[0] * w / out_rgb.shape[1])
    lab = [cv2.cvtColor(cv2.resize(x, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255, cv2.COLOR_RGB2LAB)
           for x in (out_rgb, truth_rgb)]
    return float(np.hypot(lab[0][..., 1] - lab[1][..., 1], lab[0][..., 2] - lab[1][..., 2]).mean())


class GpuPeak:
    """Samples whole-GPU memory use (nvidia-smi) in the background; .peak in GB."""

    def __init__(self, every: float = 0.25):
        self.peak, self._stop, self._every = 0.0, threading.Event(), every
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop.is_set():
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=5,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
                self.peak = max(self.peak, int(out.split()[0]) / 1024)
            except Exception:
                pass
            self._stop.wait(self._every)

    def stop(self) -> float:
        self._stop.set()
        return self.peak


# ------------------------------------------------------------------ variants
def parse_variant(name: str) -> tuple[str, str | None, dict]:
    m = re.fullmatch(r"(fast|hq)(?:-(nf4|fp8|stream))?((?:,\w+=[\w.]+)*)", name)
    opts = dict(kv.split("=") for kv in m.group(3).split(",")[1:]) if m else {}
    if not m or set(opts) - {"mp", "steps", "cond", "attn"} or (m.group(1) == "fast" and (m.group(2) or opts)):
        sys.exit(f"Unknown variant {name!r}. Examples: fast, hq-nf4, hq-fp8, hq-stream, hq-nf4,mp=0.5,steps=3,cond=0.4")
    kind, mode = m.group(1), m.group(2)
    return kind, (mode or "nf4") if kind == "hq" else None, opts


def make_runner(name: str):
    """-> (load_seconds, fn(rgb uint8) -> (result uint8, raw float RGB or None))"""
    kind, mode, opts = parse_variant(name)
    t0 = time.time()
    if kind == "fast":
        from mangacolor.pipeline import MangaPipeline, Settings
        p = MangaPipeline()
        return time.time() - t0, lambda img: (p.colorize(img, Settings()), None)
    from mangacolor.hq import HQColorizer, HQSettings
    hq = HQColorizer(mode=mode, attention=opts.get("attn", "cudnn"))
    s = HQSettings()
    if "mp" in opts:
        s.megapixels = float(opts["mp"])
    if "steps" in opts:
        s.steps = int(opts["steps"])
    if "cond" in opts:
        s.cond_megapixels = float(opts["cond"])
    return time.time() - t0, lambda img: (hq.colorize(img, s), hq.last_raw)


def load_pages() -> list[dict]:
    files = sorted(f for f in PAGES.iterdir() if f.suffix.lower() in IMG_EXT) if PAGES.is_dir() else []
    if not files:
        sys.exit(f"No test pages: put images in {PAGES}")
    pages = []
    for f in files:
        rgb = np.asarray(Image.open(f).convert("RGB"))
        truth = rgb if chroma(rgb) > 4 else None  # a color page: its original colors are the answer key
        gray = np.asarray(Image.fromarray(rgb).convert("L"))
        pages.append({"name": f.stem, "gray": gray, "truth": truth})
    return pages


def save_jpg(arr: np.ndarray, path: Path, max_side: int = 1600):
    im = Image.fromarray(arr if arr.dtype == np.uint8 else (arr * 255 + 0.5).clip(0, 255).astype(np.uint8))
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=90)


def worker(variant: str, run_dir: Path):
    """Runs one variant over all pages (in its own process) and writes results.json."""
    import torch
    pages = load_pages()
    gpu = GpuPeak()
    load_s, fn = make_runner(variant)
    vdir = run_dir / variant
    rows = []
    for p in pages:
        torch.cuda.synchronize()
        t = time.time()
        out, raw = fn(np.stack([p["gray"]] * 3, axis=2))
        torch.cuda.synchronize()
        row = {"page": p["name"], "seconds": round(time.time() - t, 2), "colorful": round(colorfulness(out), 1)}
        save_jpg(out, vdir / f"{p['name']}.jpg")
        if raw is not None:
            row["structure"] = round(structure(p["gray"], raw), 3)
            save_jpg(raw, vdir / f"{p['name']}.raw.jpg")
        if p["truth"] is not None:
            row["color_err"] = round(color_error(out, p["truth"]), 2)
        rows.append(row)
        print(f"  {variant:14s} {p['name']:20s} {row['seconds']:6.2f}s  " +
              "  ".join(f"{k}={v}" for k, v in row.items() if k not in ("page", "seconds")), flush=True)
    secs = [r["seconds"] for r in rows]
    summary = {
        "variant": variant, "load_s": round(load_s, 1),
        "s_per_page": round(statistics.median(secs[1:] or secs), 2), "first_page_s": secs[0],
        "gpu_gb": round(gpu.stop(), 2),
        "torch_peak_gb": round(torch.cuda.max_memory_reserved() / 2**30, 2),
    }
    for k in ("structure", "colorful", "color_err"):
        vals = [r[k] for r in rows if k in r]
        if vals:
            summary[k] = round(sum(vals) / len(vals), 3 if k == "structure" else 1)
    (vdir / "results.json").write_text(json.dumps({"summary": summary, "pages": rows}, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ viewer
def build_viewer():
    runs = []
    for res in sorted(OUT.glob("*/*/results.json")):
        d = json.loads(res.read_text(encoding="utf-8"))
        run = res.parent.parent
        meta = json.loads((run / "run.json").read_text(encoding="utf-8")) if (run / "run.json").exists() else {}
        runs.append({"run": run.name, "dir": res.parent.name, "meta": meta, **d})
    inputs = {}
    for f in sorted(OUT.glob("*/_input/*.jpg")):
        inputs.setdefault(f.stem, f"{f.parent.parent.name}/_input/{f.name}")
    truths = {f.stem: f"{f.parent.parent.name}/_truth/{f.name}" for f in sorted(OUT.glob("*/_truth/*.jpg"))}
    data = json.dumps({"runs": runs, "inputs": inputs, "truths": truths})
    (OUT / "index.html").write_text(VIEWER.replace("/*DATA*/null", data), encoding="utf-8")
    return OUT / "index.html"


VIEWER = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Colorizer comparison</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#16161a;--panel:#202026;--line:#33333c;--text:#e8e8ee;--dim:#9a9aa8;--accent:#7cc4ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{padding:16px 20px;border-bottom:1px solid var(--line)}h1{font-size:18px;margin:0 0 4px}
.hint{color:var(--dim);font-size:13px}
table{border-collapse:collapse;margin:14px 20px;font-variant-numeric:tabular-nums}
th,td{padding:5px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{color:var(--dim);font-weight:500;cursor:pointer;user-select:none}th:first-child,td:first-child,td:nth-child(2){text-align:left}
tr.on td:first-child{color:var(--accent)}td .best{color:#8fe39a;font-weight:600}
.pages{padding:6px 20px 40px}
.page{margin:18px 0}.page h2{font-size:14px;color:var(--dim);font-weight:500;margin:0 0 8px}
.row{display:flex;gap:10px;overflow-x:auto;padding-bottom:6px}
figure{margin:0;flex:0 0 auto;width:var(--w,300px)}figure img{width:100%;display:block;border-radius:4px;cursor:zoom-in;background:#000}
figcaption{font-size:12px;color:var(--dim);margin-top:4px}figcaption b{color:var(--text);font-weight:500}
.controls{display:flex;gap:16px;align-items:center;padding:0 20px;flex-wrap:wrap}
label{cursor:pointer}
#lb{position:fixed;inset:0;background:#000e;display:none;flex-direction:column;align-items:center;justify-content:center}
#lb.open{display:flex}#lb img{max-width:96vw;max-height:88vh;object-fit:contain}
#lb .cap{margin-top:8px;color:var(--text)}#lb .cap span{color:var(--dim)}
</style></head><body>
<header><h1>Colorizer comparison</h1>
<div class="hint">Tick variants in the table to show them below. Click an image to enlarge, then use ← → to flip between
variants on the same page (the best way to see differences), ↑ ↓ to change page, Esc to close.
"raw" is the diffusion model's own repaint before its colors are moved onto your original page.</div></header>
<table id="sum"></table>
<div class="controls">
<label><input type="checkbox" id="raw"> show raw repaints</label>
<label>size <input type="range" id="size" min="180" max="700" value="300"></label>
</div>
<div class="pages" id="pages"></div>
<div id="lb"><img id="lbimg" alt=""><div class="cap" id="lbcap"></div></div>
<script>
const D = /*DATA*/null;
const cols=[["variant","Variant"],["run","Run"],["s_per_page","s/page",1],["first_page_s","1st page s",1],["load_s","load s",1],
 ["gpu_gb","GPU GB",1],["structure","structure",-1],["colorful","colorful",0],["color_err","color err",1]];
const runs=D.runs.map((r,i)=>({...r,id:i,on:true,label:r.summary.variant+(D.runs.filter(x=>x.summary.variant===r.summary.variant).length>1?" ("+r.run+")":"")}));
let sortKey=null,sortDir=1;
function best(k,dir){const v=runs.map(r=>r.summary[k]).filter(x=>x!=null);if(!v.length||!dir)return null;return dir>0?Math.min(...v):Math.max(...v)}
function drawTable(){
 const t=document.getElementById("sum");
 let rs=[...runs];if(sortKey)rs.sort((a,b)=>((a.summary[sortKey]??a[sortKey]??1e9)>(b.summary[sortKey]??b[sortKey]??1e9)?1:-1)*sortDir);
 t.innerHTML="<tr><th></th>"+cols.map(c=>`<th data-k="${c[0]}">${c[1]}</th>`).join("")+"</tr>"+rs.map(r=>{
  return `<tr class="${r.on?"on":""}"><td><input type="checkbox" data-id="${r.id}" ${r.on?"checked":""}></td>`+cols.map(c=>{
   const v=c[0]==="run"?r.run+(r.meta.with_translator?" +translator":""):r.summary[c[0]];
   const b=c[2]!==undefined?best(c[0],c[2]):null;
   return `<td>${v==null?"–":(b!==null&&v===b&&runs.length>1?`<span class="best">${v}</span>`:v)}</td>`}).join("")+"</tr>"}).join("");
 t.querySelectorAll("th[data-k]").forEach(th=>th.onclick=()=>{sortDir=sortKey===th.dataset.k?-sortDir:1;sortKey=th.dataset.k;drawTable()});
 t.querySelectorAll("input").forEach(cb=>cb.onchange=()=>{runs[cb.dataset.id].on=cb.checked;drawTable();drawPages()});
}
let flat=[];
function drawPages(){
 const showRaw=document.getElementById("raw").checked, el=document.getElementById("pages");
 const names=Object.keys(D.inputs).sort();flat=[];
 el.innerHTML=names.map((n,pi)=>{
  const items=[{src:D.inputs[n],title:"input",meta:""}];
  if(D.truths[n])items.push({src:D.truths[n],title:"real colors",meta:""});
  for(const r of runs.filter(r=>r.on)){const p=r.pages.find(p=>p.page===n);if(!p)continue;
   const m=[`${p.seconds}s`,p.structure!=null?`structure ${p.structure}`:"",`colorful ${p.colorful}`,p.color_err!=null?`err ${p.color_err}`:""].filter(Boolean).join(" · ");
   items.push({src:`${r.run}/${r.dir}/${n}.jpg`,title:r.label,meta:m});
   if(showRaw&&p.structure!=null)items.push({src:`${r.run}/${r.dir}/${n}.raw.jpg`,title:r.label+" raw",meta:""});}
  flat.push(items);
  return `<div class="page"><h2>${n}</h2><div class="row">`+items.map((it,ii)=>
   `<figure><img loading="lazy" src="${it.src}" data-p="${pi}" data-i="${ii}" alt=""><figcaption><b>${it.title}</b> ${it.meta}</figcaption></figure>`).join("")+"</div></div>"}).join("");
 el.querySelectorAll("img").forEach(im=>im.onclick=()=>openLb(+im.dataset.p,+im.dataset.i));
}
let cur=[0,0];const lb=document.getElementById("lb");
function openLb(p,i){cur=[p,i];const it=flat[p][i];document.getElementById("lbimg").src=it.src;
 document.getElementById("lbcap").innerHTML=`${it.title} <span>${it.meta} · ${Object.keys(D.inputs).sort()[p]} (${i+1}/${flat[p].length})</span>`;lb.classList.add("open")}
lb.onclick=()=>lb.classList.remove("open");
document.onkeydown=e=>{if(!lb.classList.contains("open"))return;let[p,i]=cur;
 if(e.key==="Escape")return lb.classList.remove("open");
 if(e.key==="ArrowRight")i=(i+1)%flat[p].length;else if(e.key==="ArrowLeft")i=(i-1+flat[p].length)%flat[p].length;
 else if(e.key==="ArrowDown"){p=Math.min(p+1,flat.length-1);i=Math.min(i,flat[p].length-1)}else if(e.key==="ArrowUp"){p=Math.max(p-1,0);i=Math.min(i,flat[p].length-1)}else return;
 e.preventDefault();openLb(p,i)};
document.getElementById("raw").onchange=drawPages;
document.getElementById("size").oninput=e=>document.documentElement.style.setProperty("--w",e.target.value+"px");
drawTable();drawPages();
</script></body></html>"""


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variants", nargs="+", default=DEFAULT_VARIANTS)
    ap.add_argument("--name", help="run name (default: date-time)")
    ap.add_argument("--with-translator", action="store_true", help="keep the translator loaded on the GPU meanwhile")
    ap.add_argument("--viewer", action="store_true", help="only rebuild the viewer")
    ap.add_argument("--worker", nargs=2, metavar=("VARIANT", "RUN_DIR"), help=argparse.SUPPRESS)
    a = ap.parse_args()

    if a.worker:
        return worker(a.worker[0], Path(a.worker[1]))
    if a.viewer:
        return print(build_viewer())

    for v in a.variants:
        parse_variant(v)
    pages = load_pages()
    run_dir = OUT / (a.name or time.strftime("%Y%m%d-%H%M%S"))
    for p in pages:
        save_jpg(p["gray"], run_dir / "_input" / f"{p['name']}.jpg")
        if p["truth"] is not None:
            save_jpg(p["truth"], run_dir / "_truth" / f"{p['name']}.jpg")
    (run_dir / "run.json").write_text(json.dumps({"variants": a.variants, "with_translator": a.with_translator,
                                                  "pages": len(pages)}), encoding="utf-8")
    tr = None
    if a.with_translator:
        from mangacolor.translate_client import Translator
        print("Starting the translator...", flush=True)
        tr = Translator()
        tr.start()
        tr.translate(np.full((256, 256, 3), 255, np.uint8))  # load its models onto the GPU
    print(f"{len(pages)} pages -> {run_dir}", flush=True)
    try:
        for v in a.variants:
            r = subprocess.run([sys.executable, __file__, "--worker", v, str(run_dir)], cwd=ROOT)
            if r.returncode:
                print(f"  {v}: FAILED (exit code {r.returncode})", flush=True)
                continue
            s = json.loads((run_dir / v / "results.json").read_text(encoding="utf-8"))["summary"]
            print("  " + "  ".join(f"{k}={val}" for k, val in s.items()), flush=True)
    finally:
        if tr:
            tr.stop()
    print(f"Viewer: {build_viewer()}")


if __name__ == "__main__":
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    main()
