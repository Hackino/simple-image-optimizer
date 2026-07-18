"""
build.py — produce a standalone, double-click desktop binary with PyInstaller.

    Windows -> dist/Image Optimizer.exe   (single file)
    macOS   -> dist/Image Optimizer.app   (app bundle)
    Linux   -> dist/Image Optimizer       (single file)

Build on the OS you want to target (PyInstaller does not cross-compile).

    pip install pyinstaller pillow tkinterdnd2
    python build.py

The result appears in ./dist and needs no Python installed to run.
"""
import shutil
import subprocess
import sys

APP_NAME = "Image Optimizer"


def main():
    if shutil.which("pyinstaller") is None:
        # fall back to the module form if the console script isn't on PATH
        base = [sys.executable, "-m", "PyInstaller"]
    else:
        base = ["pyinstaller"]

    args = base + [
        "--noconfirm",
        "--clean",
        "--windowed",              # no console window (GUI app)
        "--onefile",               # one self-contained executable
        "--name", APP_NAME,
    ]

    # bundle tkinterdnd2 + its native tkdnd libraries (drag-and-drop) if installed
    try:
        import tkinterdnd2  # noqa: F401
        args += ["--collect-all", "tkinterdnd2"]
        print("tkinterdnd2 found — drag & drop will be bundled.")
    except ImportError:
        print("tkinterdnd2 not installed — building without drag & drop "
              "(install it first if you want that feature).")

    args.append("app.py")
    print("Running:", " ".join(args))
    raise SystemExit(subprocess.call(args))


if __name__ == "__main__":
    main()
