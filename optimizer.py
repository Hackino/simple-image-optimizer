"""
optimizer.py — image pipeline engine (no GUI)
=============================================

A per-image pipeline whose stages are each independently selectable:

  1. Open & identify   -> read the TRUE format from the binary (Pillow's
                          im.format), captured before exif_transpose.
  2. Fix extension     -> name the output with the canonical extension for the
                          true format (a real PNG named .jpg becomes .png).
  3. Resize            -> none | longest_edge | exact | percent
  4. Compress/convert  -> quality | target_size | reduce_by ; output format
                          keep | JPEG | PNG | WebP (chosen format wins the ext).

If no resize/compress/convert is selected, "fix extension" alone just rewrites
the bytes under the correct name (a plain copy when the extension is already
right and nothing else changes).

Batch output is written into an auto-versioned subfolder (v1, v2, v3, ...) inside
a chosen output root, preserving each file's name and (for folder input) its
relative subpath.

Resize/compress details: LANCZOS resize, JPEG optimize+progressive, target-size
quality stepping with a floor, PNG lossless -> optional pngquant fallback.

Requires: Pillow.  pngquant optional (for oversized PNGs).
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Optional

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = None  # allow very large source images

# ---------------------------------------------------------------------------
# format <-> extension mapping
# ---------------------------------------------------------------------------

# Pillow format name -> canonical (lower-case, dotted) extension
FORMAT_TO_EXT = {
    "JPEG": ".jpg",
    "JPEG2000": ".jp2",
    "PNG": ".png",
    "WEBP": ".webp",
    "GIF": ".gif",
    "BMP": ".bmp",
    "TIFF": ".tiff",
    "ICO": ".ico",
    "PPM": ".ppm",
    "TGA": ".tga",
}

# extensions we treat as "images" when scanning a folder
KNOWN_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".gif", ".bmp",
    ".tif", ".tiff", ".ico", ".jp2", ".ppm", ".tga", ".heic", ".heif",
}

# output-format choice -> (Pillow save format, canonical ext)
OUTPUT_FORMATS = {
    "JPEG": ("JPEG", ".jpg"),
    "PNG": ("PNG", ".png"),
    "WEBP": ("WEBP", ".webp"),
}


def canonical_ext(pillow_format: str) -> str:
    """Canonical extension for a Pillow format name (fallback: lower-cased name)."""
    if not pillow_format:
        return ""
    return FORMAT_TO_EXT.get(pillow_format.upper(), "." + pillow_format.lower())


# ---------------------------------------------------------------------------
# options
# ---------------------------------------------------------------------------


@dataclass
class Options:
    # --- fix extension ---
    fix_extension: bool = True

    # --- resize ---
    resize: bool = False
    resize_mode: str = "longest_edge"   # longest_edge | exact | percent
    max_edge: int = 700                 # longest_edge
    no_upscale: bool = True             # longest_edge / percent
    exact_w: int = 0                    # exact
    exact_h: int = 0                    # exact
    keep_aspect: bool = True            # exact (fit within box vs stretch)
    percent: float = 50.0              # percent

    # --- compress / convert ---
    compress: bool = False
    compress_mode: str = "quality"      # quality | target_size | reduce_by
    quality: int = 85                   # quality (1..100)
    target_kb: int = 200                # target_size (kilobytes)
    quality_floor: int = 85             # target_size / reduce_by floor
    reduce_pct: float = 40.0           # reduce_by (aim output ~pct smaller)

    # output format: "keep" | "JPEG" | "PNG" | "WEBP"
    out_format: str = "keep"

    # --- extras ---
    strip_metadata: bool = False        # drop EXIF/GPS/ICC on output
    bg_color: str = "#ffffff"           # fill for transparency when flattening to JPEG

    # tooling
    pngquant: str = ""                  # path to pngquant.exe (optional)


@dataclass
class FileResult:
    src: str
    dst: str = ""
    ok: bool = False
    true_format: str = ""
    src_ext: str = ""
    dst_ext: str = ""
    ext_fixed: bool = False
    orig_size: tuple = (0, 0)
    new_size: tuple = (0, 0)
    orig_bytes: int = 0
    new_bytes: int = 0
    actions: list = field(default_factory=list)
    status: str = ""            # "ok" | "copied-corrupt" | "error"
    error: str = ""

    @property
    def saved_bytes(self) -> int:
        return max(0, self.orig_bytes - self.new_bytes)


# ---------------------------------------------------------------------------
# encoding helpers
# ---------------------------------------------------------------------------


def _parse_color(c: str) -> tuple:
    """'#rrggbb' / '#rgb' / 'rrggbb' -> (r, g, b); white on anything unparseable."""
    c = (c or "").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, IndexError):
        return (255, 255, 255)


def _flatten(im: Image.Image, bg_color: str) -> Image.Image:
    """Composite any transparency over a solid background, returning an RGB image.

    Without this, alpha pixels become black when saving to JPEG.
    """
    if im.mode == "RGB":
        return im
    has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    if has_alpha:
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, _parse_color(bg_color))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def _jpeg_bytes(im: Image.Image, q: int, bg: str = "#ffffff", meta: Optional[dict] = None) -> bytes:
    b = io.BytesIO()
    _flatten(im, bg).save(b, "JPEG", quality=q, optimize=True, progressive=True, **(meta or {}))
    return b.getvalue()


def _webp_bytes(im: Image.Image, q: int, meta: Optional[dict] = None) -> bytes:
    b = io.BytesIO()
    # WebP keeps alpha; no need to force RGB
    im.save(b, "WEBP", quality=q, method=6, **(meta or {}))
    return b.getvalue()


def _png_lossless_bytes(im: Image.Image, meta: Optional[dict] = None) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG", optimize=True, **(meta or {}))
    return b.getvalue()


def _pngquant_bytes(png_in: bytes, pngquant: str, floor_q: int) -> Optional[bytes]:
    if not pngquant or not os.path.exists(pngquant):
        return None
    q = f"--quality={max(0, min(100, floor_q))}-100"
    with tempfile.TemporaryDirectory() as td:
        inp = os.path.join(td, "in.png")
        outp = os.path.join(td, "out.png")
        with open(inp, "wb") as f:
            f.write(png_in)
        r = subprocess.run(
            [pngquant, q, "--strip", "--force", "--output", outp, "--", inp],
            capture_output=True,
        )
        if r.returncode == 0 and os.path.exists(outp):
            with open(outp, "rb") as f:
                return f.read()
    return None


def _lossy_bytes(im: Image.Image, save_fmt: str, q: int,
                 bg: str = "#ffffff", meta: Optional[dict] = None) -> bytes:
    """Lossy encode for JPEG/WEBP at quality q."""
    if save_fmt == "WEBP":
        return _webp_bytes(im, q, meta)
    return _jpeg_bytes(im, q, bg, meta)


def _quality_steps(top: int, floor: int) -> list:
    """Descending quality ladder from top down to floor (inclusive)."""
    top = max(1, min(100, top))
    floor = max(1, min(top, floor))
    steps = list(range(top, floor - 1, -2))
    if steps and steps[-1] != floor:
        steps.append(floor)
    return steps or [floor]


# ---------------------------------------------------------------------------
# per-stage logic
# ---------------------------------------------------------------------------


def _apply_resize(im: Image.Image, o: Options, res: FileResult) -> Image.Image:
    w, h = im.size
    mode = o.resize_mode

    if mode == "longest_edge":
        m = max(w, h)
        if m > o.max_edge or (not o.no_upscale and m != o.max_edge):
            s = o.max_edge / m
            nw, nh = max(1, round(w * s)), max(1, round(h * s))
            im = im.resize((nw, nh), Image.LANCZOS)
            res.actions.append(f"resize-edge{o.max_edge}")
    elif mode == "percent":
        p = o.percent / 100.0
        if p > 0 and not (o.no_upscale and p > 1.0):
            nw, nh = max(1, round(w * p)), max(1, round(h * p))
            im = im.resize((nw, nh), Image.LANCZOS)
            res.actions.append(f"resize-{o.percent:g}%")
    elif mode == "exact":
        tw, th = int(o.exact_w or w), int(o.exact_h or h)
        tw, th = max(1, tw), max(1, th)
        if o.keep_aspect:
            # fit within the box, preserve aspect, never upscale if no_upscale
            s = min(tw / w, th / h)
            if o.no_upscale:
                s = min(s, 1.0)
            nw, nh = max(1, round(w * s)), max(1, round(h * s))
        else:
            nw, nh = tw, th
        if (nw, nh) != (w, h):
            im = im.resize((nw, nh), Image.LANCZOS)
            res.actions.append(f"resize-{nw}x{nh}")
    return im


def _encode(im: Image.Image, o: Options, true_format: str, res: FileResult,
            meta: Optional[dict] = None):
    """Return (bytes, save_format, ext). Handles compress modes + format choice."""
    bg = o.bg_color
    # decide the save format
    if o.out_format in OUTPUT_FORMATS:
        save_fmt, ext = OUTPUT_FORMATS[o.out_format]
    else:  # keep
        save_fmt = (true_format or "PNG").upper()
        # Only JPEG/WebP/PNG have real encoders here. Anything else (static
        # GIF/BMP/TIFF/ICO ...) is PNG-encoded below, so label it PNG too — the
        # output extension must match the bytes we actually write.
        if save_fmt not in ("JPEG", "WEBP", "PNG"):
            save_fmt = "PNG"
        ext = canonical_ext(save_fmt)

    limit_lossy = save_fmt in ("JPEG", "WEBP")

    if not o.compress:
        # no compression requested: re-encode in the target format at high quality
        if limit_lossy:
            data = _lossy_bytes(im, save_fmt, 95, bg, meta)
            res.actions.append(f"{save_fmt.lower()}-q95")
        else:
            data = _png_lossless_bytes(im, meta)
            res.actions.append("png-lossless")
        return data, save_fmt, ext

    mode = o.compress_mode

    if mode == "quality":
        q = max(1, min(100, o.quality))
        if limit_lossy:
            data = _lossy_bytes(im, save_fmt, q, bg, meta)
            res.actions.append(f"{save_fmt.lower()}-q{q}")
        else:
            # PNG has no "quality"; use pngquant near the requested quality if present
            lossless = _png_lossless_bytes(im, meta)
            quant = _pngquant_bytes(lossless, o.pngquant, min(q, 100))
            if quant is not None and len(quant) < len(lossless):
                data = quant
                res.actions.append(f"png-quant~{q}")
            else:
                data = lossless
                res.actions.append("png-lossless")
        return data, save_fmt, ext

    # target-size and reduce-by share the "step quality until under a byte target" core
    if mode == "target_size":
        target = max(1, o.target_kb) * 1000
    else:  # reduce_by
        pct = max(0.0, min(99.0, o.reduce_pct)) / 100.0
        target = int(res.orig_bytes * (1.0 - pct)) or 1

    if limit_lossy:
        chosen, chosen_q = None, None
        for q in _quality_steps(95, o.quality_floor):
            data = _lossy_bytes(im, save_fmt, q, bg, meta)
            chosen, chosen_q = data, q
            if len(data) < target:
                res.actions.append(f"{save_fmt.lower()}-q{q}")
                return data, save_fmt, ext
        res.actions.append(f"{save_fmt.lower()}-q{chosen_q}(floor)")
        return chosen, save_fmt, ext
    else:
        lossless = _png_lossless_bytes(im, meta)
        if len(lossless) < target:
            res.actions.append("png-lossless")
            return lossless, save_fmt, ext
        quant = _pngquant_bytes(lossless, o.pngquant, o.quality_floor)
        if quant is not None and len(quant) < target:
            res.actions.append("png-quant")
            return quant, save_fmt, ext
        res.actions.append("png-lossless(floor)")
        return (quant or lossless), save_fmt, ext


# ---------------------------------------------------------------------------
# single image
# ---------------------------------------------------------------------------


def _transform(src: str, o: Options):
    """Open + resize + encode a single image IN MEMORY (no disk write).

    Returns (res, data) where:
      - res is a FileResult with all size/format fields and the target extension,
      - data is the bytes to write, or None meaning "copy the source bytes as-is".
    res.status is 'ok' | 'copied-corrupt' | 'error'.
    """
    res = FileResult(src=src)
    res.src_ext = os.path.splitext(src)[1].lower()
    try:
        res.orig_bytes = os.path.getsize(src)
    except OSError:
        res.orig_bytes = 0

    # open & identify
    try:
        im = Image.open(src)
        true_format = im.format or ""        # capture BEFORE exif_transpose (nulls .format)
        res.true_format = true_format
        res.orig_size = im.size
        animated = getattr(im, "is_animated", False)   # multi-frame GIF/WebP/APNG
        src_exif = im.info.get("exif")
        src_icc = im.info.get("icc_profile")
        im = ImageOps.exif_transpose(im)
        if im.mode in ("P", "PA"):
            im = im.convert("RGBA")
        im.load()
    except Exception as e:
        # unreadable / not an image: signal a plain copy, keep original name+ext
        res.dst_ext = res.src_ext
        res.new_bytes = res.orig_bytes
        res.new_size = res.orig_size
        res.status = "copied-corrupt"
        res.error = str(e)[:120]
        return res, None

    fixed_ext = canonical_ext(true_format) if true_format else res.src_ext

    # animated images (GIF/WebP/APNG): copy through untouched so we never flatten
    # them to a single still frame. Only the extension is corrected.
    if animated:
        target_ext = fixed_ext if o.fix_extension else res.src_ext
        res.ext_fixed = o.fix_extension and (target_ext.lower() != res.src_ext.lower())
        res.dst_ext = target_ext
        res.new_size = res.orig_size
        res.new_bytes = res.orig_bytes
        res.actions.append("animated-copied")
        res.status = "ok"
        res.ok = True
        return res, None

    # resize
    if o.resize:
        im = _apply_resize(im, o, res)
    res.new_size = im.size

    # metadata to carry through (dropped entirely when stripping)
    meta = {}
    if not o.strip_metadata:
        if src_exif:
            meta["exif"] = src_exif
        if src_icc:
            meta["icc_profile"] = src_icc

    nothing_changes = (not o.resize) and (not o.compress) and o.out_format == "keep"

    # pure passthrough: nothing to change AND not asked to strip metadata -> copy bytes
    if nothing_changes and not o.strip_metadata:
        target_ext = fixed_ext if o.fix_extension else res.src_ext
        res.ext_fixed = o.fix_extension and (target_ext.lower() != res.src_ext.lower())
        res.dst_ext = target_ext
        res.new_bytes = res.orig_bytes
        res.actions.append("ext-fixed" if res.ext_fixed else "copy")
        res.status = "ok"
        res.ok = True
        return res, None

    # otherwise re-encode (also the path when stripping metadata with no other change)
    data, save_fmt, enc_ext = _encode(im, o, true_format, res, meta)
    if o.strip_metadata:
        res.actions.append("stripped")

    if o.out_format in OUTPUT_FORMATS:
        target_ext = enc_ext                 # explicit format wins
    elif o.fix_extension:
        target_ext = enc_ext                 # canonical for the (kept) true format
    else:
        target_ext = res.src_ext or enc_ext

    res.ext_fixed = target_ext.lower() != res.src_ext.lower()
    res.dst_ext = target_ext
    res.new_bytes = len(data)
    res.status = "ok"
    res.ok = True
    return res, data


def optimize_image(src: str, dst_dir: str, o: Options,
                   rel_name: Optional[str] = None) -> FileResult:
    """Process one image, writing the result into dst_dir.

    rel_name: output base name (defaults to the source's basename). The extension
    is decided by the fix_extension / out_format rules in _transform.
    """
    base = os.path.splitext(os.path.basename(rel_name or src))[0]
    subdir = os.path.dirname(rel_name) if rel_name else ""
    out_dir = os.path.join(dst_dir, subdir) if subdir else dst_dir

    res, data = _transform(src, o)

    os.makedirs(out_dir, exist_ok=True)
    dst = _unique(os.path.join(out_dir, base + (res.dst_ext or res.src_ext)))
    try:
        if data is None:                     # copy source bytes unchanged
            shutil.copy2(src, dst)
        else:
            with open(dst, "wb") as f:
                f.write(data)
    except Exception as e:
        res.status = "error"
        res.error = (res.error + "; " if res.error else "") + f"write:{e}"
        return res

    res.dst = dst
    return res


def estimate_image(src: str, o: Options) -> FileResult:
    """Compute the projected result for one image WITHOUT writing anything."""
    res, data = _transform(src, o)
    if data is not None:
        res.new_bytes = len(data)
    return res


def _unique(path: str) -> str:
    """Avoid clobbering if two source names collide after extension fixing."""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{root} ({i}){ext}"):
        i += 1
    return f"{root} ({i}){ext}"


# ---------------------------------------------------------------------------
# batch + versioned output
# ---------------------------------------------------------------------------


def _sanitize_name(name: str) -> str:
    """Make a filesystem-safe folder prefix from user input."""
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if c in bad else c for c in (name or "")).strip(" .")
    return cleaned


def version_folder_name(prefix: str, n: int) -> str:
    prefix = _sanitize_name(prefix)
    return f"{prefix}_v{n}" if prefix else f"v{n}"


def next_version_dir(out_root: str, prefix: str = "") -> str:
    """Path of the next '{prefix}_v{n}' subfolder inside out_root (not created).

    With no prefix, falls back to plain 'v{n}'.
    """
    n = 1
    while os.path.exists(os.path.join(out_root, version_folder_name(prefix, n))):
        n += 1
    return os.path.join(out_root, version_folder_name(prefix, n))


def iter_folder_images(folder: str):
    """Yield (abs_path, rel_path) for image files under folder, recursively."""
    for root, _, files in os.walk(folder):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext in KNOWN_IMAGE_EXTS or ext == "":
                ap = os.path.join(root, fn)
                rel = os.path.relpath(ap, folder)
                yield ap, rel


def build_jobs(inputs: Iterable[str], nest_folder_name: bool = False) -> list:
    """Normalize a mix of file paths and folders into (abs_path, rel_name) jobs.

    - A file  -> rel_name is just its basename.
    - A folder -> every image inside; rel_name mirrors the folder's internal
      subpath directly (so v{n} reproduces the folder's contents). Set
      nest_folder_name=True to place them under a top folder named after the
      source folder (useful when combining several folders to avoid collisions).
    """
    jobs = []
    for item in inputs:
        if os.path.isdir(item):
            top = os.path.basename(os.path.normpath(item)) or "folder"
            for ap, rel in iter_folder_images(item):
                jobs.append((ap, os.path.join(top, rel) if nest_folder_name else rel))
        elif os.path.isfile(item):
            jobs.append((item, os.path.basename(item)))
    return jobs


def optimize_batch(inputs: Iterable[str], out_root: str, o: Options,
                   progress: Optional[Callable[[int, int, FileResult], None]] = None,
                   name_prefix: str = "",
                   should_cancel: Optional[Callable[[], bool]] = None):
    """Process all inputs into the next '{name_prefix}_v{n}' folder in out_root.

    Returns (out_dir, [FileResult, ...], cancelled).
    progress(done, total, last_result) is called after each file if given.
    should_cancel() is polled before each file; returning True stops the batch
    (results processed so far are still written and reported).
    """
    inputs = list(inputs)
    # a single folder mirrors its contents directly into the version folder;
    # multiple inputs get folder-name prefixes so same-named files don't collide.
    nest = len(inputs) > 1
    jobs = build_jobs(inputs, nest_folder_name=nest)
    total = len(jobs)
    out_dir = next_version_dir(out_root, name_prefix)
    os.makedirs(out_dir, exist_ok=True)

    results = []
    cancelled = False
    for i, (src, rel_name) in enumerate(jobs, 1):
        if should_cancel and should_cancel():
            cancelled = True
            break
        try:
            r = optimize_image(src, out_dir, o, rel_name=rel_name)
        except Exception as e:  # never let one file kill the batch
            r = FileResult(src=src, status="error", error=str(e)[:160])
        results.append(r)
        if progress:
            progress(i, total, r)

    _write_report(out_dir, o, results, cancelled=cancelled)
    return out_dir, results, cancelled


def _write_report(out_dir: str, o: Options, results: list, cancelled: bool = False):
    lines = ["Image Optimizer report", "=" * 40]
    if cancelled:
        lines.append("** RUN CANCELLED — partial results below **")
    ok = [r for r in results if r.ok]
    fixed = [r for r in ok if r.ext_fixed]
    corrupt = [r for r in results if r.status == "copied-corrupt"]
    errors = [r for r in results if r.status == "error"]
    saved = sum(r.saved_bytes for r in ok)
    lines.append(f"output folder     : {out_dir}")
    lines.append(f"processed         : {len(ok)}/{len(results)}")
    lines.append(f"extensions fixed  : {len(fixed)}")
    lines.append(f"corrupt (copied)  : {len(corrupt)}")
    lines.append(f"errors            : {len(errors)}")
    lines.append(f"total bytes saved : {saved/1024:.0f} kB")
    lines.append("")
    for r in results:
        name = os.path.basename(r.dst or r.src)
        if r.status == "error":
            lines.append(f"  ERROR  {name}  :: {r.error}")
        elif r.status == "copied-corrupt":
            lines.append(f"  COPY   {name}  :: unreadable, copied ({r.error})")
        else:
            fx = f" [{r.src_ext}->{r.dst_ext}]" if r.ext_fixed else ""
            lines.append(
                f"  OK     {name}{fx}  {r.orig_size}->{r.new_size}  "
                f"{r.orig_bytes/1024:.0f}kB->{r.new_bytes/1024:.0f}kB  "
                f"[{','.join(r.actions)}]"
            )
    with open(os.path.join(out_dir, "_report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
