# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the portable PICA Utils launcher.

Builds ONE windowed .exe that carries Python, tkinter, numpy, pandas,
matplotlib and the eight bundled utilities inside it — the target machine
needs nothing installed.

Build locally with:  pyinstaller --noconfirm PICA_Utils_Portable.spec
"""

block_cipher = None

a = Analysis(
    ['tools/pica_utils_portable.py'],
    pathex=['.'],
    binaries=[],
    # Bundle only the runtime logo files (skip archival masters and unused
    # logos, saving ~2.95 MB in the single-file EXE).
    datas=[
        ('pica/assets/LOGO/PICA_LOGO_ICON.ico', 'pica/assets/LOGO'),
        ('pica/assets/LOGO/UGC_DAE_CSR_NBG.png', 'pica/assets/LOGO'),
        ('pica/assets/LOGO/UGC_DAE_CSR_NBG_140.png', 'pica/assets/LOGO'),
        ('pica/assets/LOGO/UGC_DAE_CSR_NBG_110.png', 'pica/assets/LOGO'),
        ('pica/assets/LOGO/UGC_DAE_CSR_NBG_104.png', 'pica/assets/LOGO'),
        ('pica/assets/LOGO/UGC_DAE_CSR_NBG_64.png', 'pica/assets/LOGO'),
    ],
    hiddenimports=[
        # Keep the three bundled PPMS tools pinned explicitly for PyInstaller.
        'pica.PPMS.PPMS_Plotter_GUI',
        'pica.PPMS.PPMS_SeqVisualizer_GUI',
        'pica.PPMS.PPMS_TimeEstimator_GUI',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Nothing bundled here talks to hardware or does numerics beyond numpy /
    # pandas; dropping these keeps the single file to a sane size.
    excludes=[
        'pyvisa', 'pyvisa_py', 'pymeasure', 'serial', 'zeroconf', 'psutil',
        'scipy', 'IPython', 'jupyter', 'notebook', 'pytest',
        'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'wx',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PICA_Utils_Portable',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # UPX is not on the GitHub runners; skip it everywhere
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='pica/assets/LOGO/PICA_LOGO_ICON.ico',
)
