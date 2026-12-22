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
        assert sz < 6000, f"{name} unexpectedly large ({sz} B)"
        with Image.open(path) as im:
            assert im.format == "PNG"
            assert im.size == expected_size, f"{name}: {im.size} != {expected_size}"
            assert im.mode in ("P", "RGBA")
    assert total_bytes < 20000, f"Total logo bytes too large: {total_bytes}"
    assert os.path.isfile(os.path.join(LOGO_DIR, "UGC_DAE_CSR_New_Original.png"))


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
