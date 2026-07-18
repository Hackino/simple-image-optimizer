# Image Optimizer

A small, cross-platform desktop app (Windows · macOS · Linux) that takes one
image, several images, or a whole folder — **regardless of extension** — and runs
a pipeline of independently-selectable steps, writing the results into an
auto-versioned output folder. Built with Python + Tkinter; the only hard
dependency is [Pillow](https://python-pillow.org/).

![Image Optimizer screenshot](docs/screenshot.png)

## Features

Every step is a toggle — use any combination (even just one):

1. **Fix extension** — reads the *real* image format from the file's bytes and
   names the output with the correct extension. A file that is really a PNG but
   named `.jpg` is saved as `.png`.
2. **Resize** — *max longest edge* (keep aspect), *exact W×H* (fit or stretch),
   or *percentage*; with a "never upscale" option.
3. **Compress** — *quality* (JPEG/WebP), *target file size* (step quality down
   until under N kB, never below a floor), or *reduce by X%*.
4. **Output format** — `keep` each image's own (corrected) format, or force
   `JPEG` / `PNG` / `WebP`.
5. **Strip metadata** — drop EXIF / GPS / colour-profile data (smaller + private).
6. **JPEG background** — colour used to fill transparency when a transparent PNG
   is saved as JPEG (default white instead of black).

**Names are preserved** — only the extension changes (when fixing or converting).

> **Animated images** (multi-frame GIF/WebP) are always copied through untouched
> so their animation is never flattened — only their extension is corrected.

### While you work
- **Drag & drop** images or folders onto the input area (or use the buttons).
- **Folder tree** shows the full structure with per-folder image counts.
- **Live estimate** — select an image and see the projected output size at the
  current settings (`600×400 · 4.3 KB ≈→ 500×333 · 1.5 KB (−65%)`).
- **Cancel** a running batch; whatever finished is still written.
- **Before / after** — after a run, click a processed image to compare original
  vs. optimized side by side.
- **Open output folder** automatically when done (toggle), or with the button.

## Output folders

You choose an output location and a required **name**. Each run creates the next
`name_v1`, `name_v2`, `name_v3`, … subfolder there, so runs never overwrite each
other. Folder inputs keep their internal subfolder structure. A `_report.txt`
summarizing the run is written into every version folder.

## Install & run

You need **Python 3.9+**. Tkinter ships with the standard Python installer on
Windows and macOS; on Linux install it via your package manager (see below).

```bash
git clone https://github.com/ramimelhem/image-optimizer.git
cd image-optimizer
pip install -r requirements.txt
python app.py
```

Or install it as a command:

```bash
pip install .          # then run:
image-optimizer
```

### Platform notes

- **Windows** — double-click `run.pyw` to launch without a console window.
- **macOS** — use the `python.org` installer or `brew install python-tk` so
  Tkinter is available, then `python3 app.py`.
- **Linux** — install Tk first, e.g. `sudo apt install python3-tk`
  (Debian/Ubuntu) or `sudo dnf install python3-tkinter` (Fedora), then
  `python3 app.py`.

### Optional dependencies

- **[tkinterdnd2](https://pypi.org/project/tkinterdnd2/)** — enables drag & drop.
  `pip install tkinterdnd2` (the app works fine without it — just use the buttons).
- **[pngquant](https://pngquant.org/)** — lets PNGs hit a *target size / reduce-by*
  goal via lossy quantization. Without it, PNG compression is lossless only.
  Point the engine at the executable via `Options.pngquant`.

## Standalone builds (no Python needed)

Non-technical users can run a double-click binary — no Python or `pip` required.

- **Download** a prebuilt binary from the [Releases](https://github.com/ramimelhem/image-optimizer/releases)
  page (`ImageOptimizer-windows.exe` or the macOS `.app` zip), if published.
- **Build it yourself** on the OS you want to target (PyInstaller can't
  cross-compile):

  ```bash
  pip install pyinstaller pillow tkinterdnd2
  python build.py
  ```

  The result lands in `dist/` — `Image Optimizer.exe` on Windows,
  `Image Optimizer.app` on macOS, `Image Optimizer` on Linux.

Pushing a `vX.Y.Z` tag triggers the release workflow, which builds Windows and
macOS binaries and attaches them to the GitHub Release automatically.

## Use the engine directly

The engine (`optimizer.py`) has no GUI dependency and is easy to script:

```python
from optimizer import Options, optimize_batch

opts = Options(
    fix_extension=True,
    resize=True, resize_mode="longest_edge", max_edge=500,
    compress=True, compress_mode="target_size", target_kb=200, quality_floor=85,
    strip_metadata=True, out_format="keep",
)
out_dir, results, cancelled = optimize_batch([r"/path/to/photos"], r"/path/to/out",
                                             opts, name_prefix="web")
print("wrote", out_dir, "-", len(results), "files")
```

`estimate_image(path, opts)` returns the projected result for a single image
without writing anything.

## Project layout

| File | Purpose |
|------|---------|
| `app.py` | Tkinter GUI (`main()` entry point). |
| `optimizer.py` | The engine — `optimize_image` / `optimize_batch` / `estimate_image`. No GUI. |
| `run.pyw` | Windows double-click launcher (no console). |
| `build.py` | Builds a standalone `.exe` / `.app` with PyInstaller. |
| `tests/` | Headless engine tests (`pytest`). |

## Development

```bash
pip install pillow pytest
pytest -q
```

CI runs the engine tests on Windows, macOS, and Linux (Python 3.9 & 3.12).

## Contributing

Issues and pull requests are welcome. Please run `pytest -q` before submitting.

## License

[MIT](LICENSE) © Rami Melhem
