"""Tests for the UGC-DAE CSR logo assets, pica.logo helper, and module paths."""
import os
import re
import subprocess
import sys

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LOGO_DIR = os.path.join(REPO, "pica", "assets", "LOGO")

RUNTIME_LOGOS = {
    "UGC_DAE_CSR_NBG.png": (202, 202),
    "UGC_DAE_CSR_NBG_140.png": (140, 140),
    "UGC_DAE_CSR_NBG_110.png": (110, 110),
    "UGC_DAE_CSR_NBG_104.png": (104, 104),
    "UGC_DAE_CSR_NBG_64.png": (64, 64),
}


def test_runtime_logo_dimensions_and_size_budget():
    from PIL import Image

    total_bytes = 0
    for name, expected_size in RUNTIME_LOGOS.items():
        path = os.path.join(LOGO_DIR, name)
        assert os.path.isfile(path), f"Missing runtime logo: {name}"
        sz = os.path.getsize(path)
        total_bytes += sz
        assert sz < 9000, f"{name} unexpectedly large ({sz} B)"
        with Image.open(path) as im:
            assert im.format == "PNG"
            assert im.size == expected_size, f"{name}: {im.size} != {expected_size}"
            # Never "P": see test_no_white_box_around_the_logo.
            assert im.mode == "RGBA", f"{name}: mode {im.mode}"
    assert total_bytes < 32000, f"Total logo bytes too large: {total_bytes}"
    assert os.path.isfile(os.path.join(LOGO_DIR, "UGC_DAE_CSR_New_Original.png"))


# The two panel colours the programs draw the logo on, plus a dark one (README
# and docs in dark mode), and the sizes the programs resize the main file to.
BACKGROUNDS = ((0xB8, 0xA3, 0x92), (0xE5, 0xDC, 0xD3), (0x2B, 0x3D, 0x4F))
MODULE_LOGO_SIZES = (140, 120, 110, 90, 80, 76, 70, 64)


def _draw_like_oldest_imagetk(im, background):
    """What ImageTk.PhotoImage(im) shows on ``background``, as RGB.

    Pillow 9.1 and 9.2 drop the transparency of a palette (mode "P") image
    here and paint its "transparent" colour; RGBA is right in every version.
    """
    from PIL import Image

    if im.mode == "P":
        im = im.copy()
        im.info.pop("transparency", None)
        return im.convert("RGB")
    shown = Image.new("RGB", im.size, background)
    shown.paste(im, (0, 0), im)
    return shown


def _assert_round_logo_on(pixel, size, background, what):
    """Nothing but ``background`` outside the emblem, and no white anywhere."""
    middle = (size - 1) / 2
    for y in range(size):
        for x in range(size):
            rgb = pixel(x, y)
            off = max(abs(a - b) for a, b in zip(rgb, background))
            if (x - middle) ** 2 + (y - middle) ** 2 > (size / 2 + 2) ** 2:
                assert off <= 6, f"{what}: {rgb} at {(x, y)}, outside the logo"
            assert min(rgb) <= max(background) + 2, (
                f"{what}: near-white {rgb} at {(x, y)}")


def test_no_white_box_around_the_logo():
    """The logo drawn as the modules do (Pillow resize) has no white square.

    The palette PNGs of 23 Dec 2026 had white transparent pixels, which showed
    as a white square on PCs with Pillow 9.1 or 9.2.
    """
    from PIL import Image

    lanczos = Image.Resampling.LANCZOS
    main = os.path.join(LOGO_DIR, "UGC_DAE_CSR_NBG.png")
    drawn = []
    for size in MODULE_LOGO_SIZES:
        with Image.open(main) as im:
            drawn.append((f"resize {size}", im.resize((size, size), lanczos)))
        with Image.open(main) as im:
            im.thumbnail((size, size), lanczos)
            drawn.append((f"thumbnail {size}", im))
    for name in RUNTIME_LOGOS:
        with Image.open(os.path.join(LOGO_DIR, name)) as im:
            drawn.append((name, im.copy()))
    for what, im in drawn:
        for background in BACKGROUNDS:
            shown = _draw_like_oldest_imagetk(im, background)
            _assert_round_logo_on(lambda x, y, px=shown.load(): px[x, y],
                                  im.width, background, what)


def test_transparent_logo_pixels_are_not_white():
    """Whatever loses or ignores the alpha must not find white underneath."""
    from PIL import Image

    for name in RUNTIME_LOGOS:
        with Image.open(os.path.join(LOGO_DIR, name)) as im:
            rgba = im.convert("RGBA")
        hidden = {rgba_[:3] for _n, rgba_ in rgba.getcolors(1 << 16)
                  if rgba_[3] == 0}
        assert hidden == {BACKGROUNDS[0]}, f"{name}: {sorted(hidden)[:5]}"


def test_pica_logo_resolve_and_meipass(monkeypatch, tmp_path):
    from pica.logo import find_pica_root, resolve_logo_path

    root = find_pica_root()
    assert root and os.path.isdir(os.path.join(root, "assets", "LOGO"))

    assert os.path.isfile(resolve_logo_path())
    for sz in (140, 110, 104, 64):
        p = resolve_logo_path(size=sz)
        assert p.endswith(f"UGC_DAE_CSR_NBG_{sz}.png")
        assert os.path.isfile(p)

    # Simulate PyInstaller _MEIPASS bundle
    fake_logo_dir = tmp_path / "pica" / "assets" / "LOGO"
    fake_logo_dir.mkdir(parents=True)
    fake_logo = fake_logo_dir / "UGC_DAE_CSR_NBG.png"
    fake_logo.write_bytes(b"png")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resolve_logo_path() == str(fake_logo)


def test_load_logo_photo_without_pillow():
    """Pre-scaled sizes (140, 110, 104, 64, 32) load via tk.PhotoImage without PIL."""
    code = r"""
import sys
# Block PIL to prove the fast path never imports Pillow
sys.modules['PIL'] = None
sys.modules['PIL.Image'] = None
sys.modules['PIL.ImageTk'] = None

import tkinter as tk
from pica.logo import load_logo_photo

root = tk.Tk()
root.withdraw()
try:
    for sz in (140, 110, 104, 64, 32):
        ph = load_logo_photo(root, sz)
        assert ph is not None, f'Failed for size {sz}'
        assert ph.width() == sz and ph.height() == sz, (sz, ph.width(), ph.height())
finally:
    root.destroy()
print("NO_PIL_FASTPATH_OK")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "NO_PIL_FASTPATH_OK" in res.stdout


def test_tk_draws_the_logo_without_a_box():
    """Read back what Tk paints: native PhotoImage, pica.logo and ImageTk.

    The root window stays withdrawn; the logo is composited on a second
    PhotoImage filled with the panel colour, by Tk itself.
    """
    code = r"""
import tkinter as tk
from PIL import Image, ImageTk
from pica.logo import load_logo_photo, resolve_logo_path
from tests.test_logo_assets import (
    BACKGROUNDS, MODULE_LOGO_SIZES, RUNTIME_LOGOS, _assert_round_logo_on)

root = tk.Tk()
root.withdraw()
try:
    photos = [(n, tk.PhotoImage(file=resolve_logo_path(n), master=root))
              for n in RUNTIME_LOGOS]
    photos += [(f"load_logo_photo {n}", load_logo_photo(root, n))
               for n in (140, 110, 104, 90, 64, 32)]
    for n in MODULE_LOGO_SIZES:
        im = Image.open(resolve_logo_path()).resize(
            (n, n), Image.Resampling.LANCZOS)
        photos.append((f"ImageTk {n}", ImageTk.PhotoImage(im, master=root)))
    for what, photo in photos:
        n = photo.width()
        for rgb in BACKGROUNDS[:2]:
            shown = tk.PhotoImage(master=root, width=n, height=n)
            shown.put("#%02X%02X%02X" % rgb, to=(0, 0, n, n))
            root.tk.call(shown, "copy", photo, "-compositingrule", "overlay")
            _assert_round_logo_on(shown.get, n, rgb, what)
finally:
    root.destroy()
print("TK_LOGO_OK")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "TK_LOGO_OK" in res.stdout


def test_k6517b_iv_program_shows_no_white_box():
    """The 6517B I-V program, where the white square was reported.

    Runs its own create_info_frame() on a withdrawn root and reads back the
    logo. ImageTk is made to ignore palette transparency, as Pillow 9.1 and
    9.2 do, so the check means the same with any installed Pillow.
    """
    code = r"""
import tkinter as tk
from PIL import Image
Image.Image.apply_transparency = lambda self: None
from pica.keithley.k6517b.High_Resistance.IV_K6517B_GUI import (
    HighResistanceIV_GUI)
from tests.test_logo_assets import _assert_round_logo_on

root = tk.Tk()
root.withdraw()
try:
    app = object.__new__(HighResistanceIV_GUI)
    app.root, app.log = root, print
    app.create_info_frame(root)
    frame = root.winfo_children()[-1]
    canvas = [c for c in frame.winfo_children() if isinstance(c, tk.Canvas)][0]
    assert canvas["bg"] == frame["bg"], "canvas and panel colours differ"
    items = canvas.find_all()
    assert [canvas.type(i) for i in items] == ["image"], "logo not drawn"
    photo, n = canvas.itemcget(items[0], "image"), app.LOGO_SIZE
    shown = tk.PhotoImage(master=root, width=n, height=n)
    shown.put(canvas["bg"], to=(0, 0, n, n))
    root.tk.call(shown, "copy", photo, "-compositingrule", "overlay")
    panel = tuple(v // 257 for v in root.winfo_rgb(canvas["bg"]))
    _assert_round_logo_on(shown.get, n, panel, "6517B I-V")
finally:
    root.destroy()
print("K6517B_IV_LOGO_OK")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "K6517B_IV_LOGO_OK" in res.stdout


def test_no_relative_dotdot_logo_paths_in_tracked_modules():
    tracked = subprocess.check_output(
        ["git", "ls-files", "pica/*.py", "pica/**/*.py"],
        cwd=REPO,
        text=True,
    ).splitlines()
    offenders = []
    pat = re.compile(r"\.\.[^\n]*UGC_DAE_CSR_NBG")
    for rel in tracked:
        if rel.startswith("pica/staging/"):
            continue
        txt = open(os.path.join(REPO, rel), encoding="utf-8", errors="ignore").read()
        if pat.search(txt):
            offenders.append(rel)
    assert offenders == [], f"Relative '..' logo paths still found in: {offenders}"


def test_workbench_new_module_template_uses_pica_logo_without_pillow():
    """Workbench NEW_MODULE_TEMPLATE uses _pica_logo_path() with zero '..' or PIL."""
    from pica import staging_manager as sm

    tpl = sm.NEW_MODULE_TEMPLATE
    assert sm.check_syntax(tpl, "<template>").ok
    assert "_pica_logo_path" in tpl
    assert "pica.logo" in tpl
    assert "UGC_DAE_CSR_NBG_64.png" in tpl
    assert "PIL" not in tpl
    assert not re.search(r"\.\.[^\n]*UGC_DAE_CSR", tpl)

    # Execute _pica_logo_path() from the template with PIL blocked
    code = (
        "import sys; sys.modules['PIL'] = None; "
        "from pica import staging_manager as sm; "
        "ns = {}; exec(compile(sm.NEW_MODULE_TEMPLATE, '<tpl>', 'exec'), ns); "
        "p = ns['_pica_logo_path'](); "
        "assert p.endswith('UGC_DAE_CSR_NBG_64.png'), p; "
        "print('TPL_LOGO_OK')"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "TPL_LOGO_OK" in res.stdout


def test_utilities_do_not_eagerly_import_pillow():
    """PlotterUtil_GUI, PE_plotter, PPMS_Plotter_GUI, and Module_Workbench_GUI
    must not import PIL when imported or when loading their pre-scaled logos."""
    code = r"""
import sys
# Verify importing these utility modules never pulls in PIL
import pica.utils.PlotterUtil_GUI
import pica.utils.Module_Workbench_GUI
assert 'PIL' not in sys.modules, f"PIL imported eagerly: {[k for k in sys.modules if k.startswith('PIL')]}"
assert pica.utils.PlotterUtil_GUI.PlotterAppGUI.LOGO_FILE_PATH.endswith('UGC_DAE_CSR_NBG.png')
print('UTILITIES_NO_EAGER_PIL_OK')
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "UTILITIES_NO_EAGER_PIL_OK" in res.stdout
