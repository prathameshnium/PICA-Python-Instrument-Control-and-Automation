"""Centralised, zero-dependency logo resolution and fast Tk loading for PICA.

Kept Tk-free and Pillow-free at import time so importing this module costs
only ``os`` and ``sys`` (important for launcher and subprocess startup).

Pre-scaled PNG variants (``UGC_DAE_CSR_NBG_140.png``, ``_110.png``,
``_104.png``, ``_64.png``) load straight into ``tkinter.PhotoImage`` without
importing Pillow (~0.5 s saved at startup). Any other requested size falls
back to Pillow LANCZOS downscaling from ``UGC_DAE_CSR_NBG.png`` (202x202).
"""
import os
import sys

DEFAULT_LOGO_FILENAME = "UGC_DAE_CSR_NBG.png"


def find_pica_root(start_file=None):
    """Return the absolute path to the ``pica`` package root, or ``None``.

    Resolution order:
    1. PyInstaller frozen bundle (``sys._MEIPASS``).
    2. Directory containing this module (O(1), covers installed & repo runs).
    3. Upward directory walk from ``start_file`` (or CWD) as a fallback.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for cand in (os.path.join(meipass, "pica"), meipass):
            if os.path.isdir(os.path.join(cand, "assets", "LOGO")):
                return cand

    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.isdir(os.path.join(pkg_dir, "assets", "LOGO")):
        return pkg_dir

    if start_file:
        here = os.path.dirname(os.path.abspath(start_file))
    else:
        here = os.path.abspath(os.getcwd())

    for _ in range(6):
        if os.path.isdir(os.path.join(here, "assets", "LOGO")):
            return here
        nested = os.path.join(here, "pica")
        if os.path.isdir(os.path.join(nested, "assets", "LOGO")):
            return nested
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return None


def resolve_logo_path(filename=DEFAULT_LOGO_FILENAME, size=None, start_file=None):
    """Return the absolute path to a logo file in ``pica/assets/LOGO``.

    If ``size`` is provided and a pre-scaled ``<stem>_<size>.png`` exists
    alongside ``filename``, that pre-scaled path is returned. Returns ``""``
    if the logo cannot be located.
    """
    root = find_pica_root(start_file=start_file)
    if not root:
        return ""
    logo_dir = os.path.join(root, "assets", "LOGO")
    if size is not None:
        stem, _ext = os.path.splitext(filename)
        prescaled = os.path.join(logo_dir, f"{stem}_{int(size)}.png")
        if os.path.isfile(prescaled):
            return prescaled
    path = os.path.join(logo_dir, filename)
    return path if os.path.isfile(path) else ""


def load_logo_photo(master, size, logo_path=None, filename=DEFAULT_LOGO_FILENAME):
    """Load the UGC-DAE CSR institute logo as a Tk ``PhotoImage`` fitted to ``size``.

    Tries native ``tk.PhotoImage`` on a pre-scaled ``_<size>.png`` (or a
    ``_<2*size>.png`` with ``subsample(2, 2)``) before importing Pillow.
    Returns ``None`` if the logo file is missing or cannot be decoded.
    """
    import tkinter as tk

    path = logo_path or resolve_logo_path(filename=filename)
    if not path:
        return None

    stem, _ext = os.path.splitext(path)
    sz = int(size)

    if stem.endswith(f"_{sz}") and os.path.isfile(path):
        try:
            return tk.PhotoImage(file=path, master=master)
        except tk.TclError:
            pass

    prescaled = f"{stem}_{sz}.png"
    if os.path.isfile(prescaled):
        try:
            return tk.PhotoImage(file=prescaled, master=master)
        except tk.TclError:
            pass

    prescaled_2x = f"{stem}_{sz * 2}.png"
    if os.path.isfile(prescaled_2x):
        try:
            base = tk.PhotoImage(file=prescaled_2x, master=master)
            return base.subsample(2, 2)
        except tk.TclError:
            pass

    if not os.path.isfile(path):
        return None

    try:
        from PIL import Image, ImageTk
        with Image.open(path) as img:
            img = img.copy()
        img.thumbnail((sz, sz), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(img, master=master)
    except Exception:
        return None
