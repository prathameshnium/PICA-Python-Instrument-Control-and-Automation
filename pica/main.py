'''
===============================================================================
 PROGRAM:      PICA Launcher (LEGACY)

 PURPOSE:      A graphical dashboard for launching PICA measurement scripts.

 STATUS:       OUTDATED. Replaced by launcher v2 (pica/main_v2.py), which
               `pica-gui`, run_pica.py and run_pica_v2.py all open now.
               Kept because main_v2 imports its shared helpers from here
               (SCRIPT_PATHS among them); open it with View > Legacy
               Launcher, tools/legacy_stuff/run_pica_legacy.py or
               python -m pica.main. A new module needs a SCRIPT_PATHS entry
               here plus a CATALOG (and QUICK_CATALOG) entry in main_v2.py.

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre
=========================================================================
'''
import tkinter as tk
from tkinter import ttk, messagebox, Toplevel, Canvas, scrolledtext, font
import os
import sys
import subprocess
import platform
import re
from datetime import datetime
import runpy
import importlib.util
import multiprocessing
from multiprocessing import Process

# Run this file directly (python pica/main.py) and sys.path[0] is the pica
# folder, not the repo root, so "import pica.utils..." can bind to an older
# copy installed in site-packages instead of the one sitting next to this
# file. Put the repo root first so the launcher always uses its own tree.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# The release number lives in pica/__init__.py only. A stale pica_suite in
# site-packages has no __version__, so fall back rather than refuse to start.
try:
    from pica import __version__ as PICA_VERSION
except ImportError:
    PICA_VERSION = "unknown"

# The two utilities are located by path, not imported: importing them only to
# read __file__ pulled matplotlib, numpy and pyvisa into the launcher (and into
# every spawned module process, which re-imports this file) for nothing.
_UTILS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "utils")
GPIB_SCANNER_PATH = os.path.join(_UTILS_DIR, "GPIB_Instrument_Scanner_GUI.py")
VISA_SCANNER_PATH = os.path.join(_UTILS_DIR, "VISA_Instrument_Scanner_GUI.py")
PLOTTER_PATH = os.path.join(_UTILS_DIR, "PlotterUtil_GUI.py")
UTILS_AVAILABLE = (os.path.exists(GPIB_SCANNER_PATH)
                   and os.path.exists(PLOTTER_PATH))

# Pillow costs ~0.15 s to import and only the logo needs it, so it is looked
# up here and imported by _load_logo, after the window is up. This file is
# also re-imported by every spawned module process, which never draws a logo.
PIL_AVAILABLE = importlib.util.find_spec("PIL") is not None

# Only the flag is needed here; the scripts import pyvisa themselves. Looking
# it up instead of importing it saves ~0.7 s at every launch.
PYVISA_AVAILABLE = importlib.util.find_spec("pyvisa") is not None


def run_script_process(script_path, argv=None):
    """
    Wrapper function to execute a script using runpy in its own directory.
    This becomes the target for the new, isolated process.
    Note: os.chdir is acceptable here because this runs in a separate spawned process
    and does not affect the launcher's working directory.

    'argv' is an optional list of command-line arguments (e.g. data files to
    pre-load); it is placed in sys.argv exactly as a shell invocation would.
    """
    # PICA icon on the module's windows (shared helper, Tk-free to import).
    from pica.spawn_target import (use_pica_icon, bring_to_front_once,
                                   maximize_first_window_once,
                                   should_auto_maximize,
                                   optimize_tk_responsiveness,
                                   take_staged_flag, badge_staged_windows,
                                   fail_staged_run)
    use_pica_icon()
    bring_to_front_once()     # open in front of the launcher, not behind it
    if should_auto_maximize(script_path):
        maximize_first_window_once()
    optimize_tk_responsiveness()
    staged = take_staged_flag()     # only set for scripts from pica/staging/
    if staged:
        badge_staged_windows()
    log_session = None
    close_reason = "window closed"
    try:
        from pica import console_log
        default_source = "legacy-launcher-staged" if staged else "legacy-launcher"
        env_source = console_log.take_launch_source(default_source)
        log_session = console_log.install(
            script_path, source=env_source, staged=staged)
    except Exception:
        log_session = None
    try:
        script_path = os.path.abspath(script_path)
        script_dir = os.path.dirname(script_path)
        if script_dir:
            os.chdir(script_dir)
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except KeyboardInterrupt:
        close_reason = "interrupted"
        raise
    except SystemExit as e:
        try:
            from pica import console_log as _cl
            close_reason = _cl.handle_system_exit(log_session, e)
        except Exception:
            close_reason = "exit 1"
        raise
    except Exception as e:
        close_reason = "exception"
        if log_session is not None:
            import traceback
            log_session.write_traceback(traceback.format_exc())
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")
        if staged:
            if log_session is not None:
                log_session.close("exception")
            fail_staged_run()
    finally:
        if log_session is not None:
            log_session.close(close_reason)


def _start_in_front(proc):
    """Start a module process and let its window come to the front
    (Windows keeps a background process from taking focus otherwise)."""
    proc.start()
    from pica.spawn_target import allow_foreground
    allow_foreground(getattr(proc, "pid", None))
    return proc


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility using the package path."""
    if not UTILS_AVAILABLE:
        messagebox.showerror("Import Error", "Could not import pica.utils. Is the package installed?")
        return

    try:
        scanner_path = GPIB_SCANNER_PATH
        
        if not os.path.exists(scanner_path):
            messagebox.showerror("File Not Found", f"Scanner not found at:\n{scanner_path}")
            return
            
        # Run it
        return _start_in_front(Process(target=run_script_process, args=(scanner_path,)))
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")
        return None


def launch_plotter_utility():
    """Finds and launches the plotter utility using the package path."""
    if not UTILS_AVAILABLE:
        messagebox.showerror("Import Error", "Could not import pica.utils. Is the package installed?")
        return

    try:
        plotter_path = PLOTTER_PATH
        
        if not os.path.exists(plotter_path):
            messagebox.showerror("File Not Found", f"Plotter not found at:\n{plotter_path}")
            return
            
        # Run it
        _start_in_front(Process(target=run_script_process, args=(plotter_path,)))
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


_RESOURCE_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_RESOURCE_PARENT_DIR = os.path.join(_RESOURCE_SCRIPT_DIR, '..')
_RESOURCE_IS_SOURCE_CHECKOUT = os.path.exists(
    os.path.join(_RESOURCE_PARENT_DIR, 'pyproject.toml'))
try:
    _RESOURCE_PARENT_TOP = frozenset(
        os.path.normcase(name) for name in os.listdir(_RESOURCE_PARENT_DIR))
except OSError:
    _RESOURCE_PARENT_TOP = None


def resource_path(relative_path):
    """
    Get absolute path to resource, works for dev and for PyInstaller.
    """
    try:
        base_path = sys._MEIPASS
        return os.path.join(base_path, relative_path)
    except Exception:
        if isinstance(relative_path, str) and not os.path.isabs(relative_path):
            parts = relative_path.replace('\\', '/').split('/')
            if '..' in parts:
                relative_path = os.path.normpath(relative_path)
                parts = relative_path.replace('\\', '/').split('/')
            installed_path = os.path.join(_RESOURCE_SCRIPT_DIR, relative_path)
            if _RESOURCE_PARENT_TOP is not None:
                top = parts[0]
                if (top not in ('', '.', '..')
                        and '..' not in parts
                        and os.path.normcase(top) not in _RESOURCE_PARENT_TOP):
                    # Top-level entry is absent from the parent directory, so
                    # dev_path cannot exist and both remaining checks return
                    # installed_path.
                    return installed_path
        else:
            installed_path = os.path.join(_RESOURCE_SCRIPT_DIR, relative_path)

        dev_path = os.path.join(_RESOURCE_PARENT_DIR, relative_path)

        # In a source checkout, prefer the repo root over stale copies left
        # inside pica/ by a prior wheel build (setup.py build_py).
        if _RESOURCE_IS_SOURCE_CHECKOUT and os.path.exists(dev_path):
            return dev_path

        if os.path.exists(installed_path):
            return installed_path

        if os.path.exists(dev_path):
            return dev_path

        return installed_path


class _ScriptPaths(dict):
    """SCRIPT_PATHS: a plain dict whose look-ups also accept the old key of
    a renamed module (pica.module_info.LEGACY_KEYS).

    Only [] and .get() resolve the old name; iteration, len() and `in` see
    the current keys alone, so no module is listed twice.
    """

    def __missing__(self, key):
        # Imported on a miss only: every spawned module process re-imports
        # this file and never needs the module catalogue.
        from pica.module_info import canonical_key
        new = canonical_key(key)
        if new != key and dict.__contains__(self, new):
            return dict.__getitem__(self, new)
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


class PICALauncherApp:

    PROGRAM_VERSION = PICA_VERSION
    CLR_BG_DARK = '#B8A392'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_ACCENT_GREEN = '#B68B6E'
    # Module family marker colors (thin bar at the left of launch buttons).
    # Small marks tolerate strong colors: pale sand / vivid terracotta /
    # dark espresso are unmistakable even at 5 px wide.
    CLR_FAMILY_SENSING = '#D8C0A8'   # T_Sensing  (pale sand, lightest)
    CLR_FAMILY_CONTROL = '#B04A38'   # T_Control  (vivid terracotta red)
    CLR_FAMILY_MASTER = '#4A3222'    # Master     (dark espresso, darkest)
    # Universal hover highlight: deep maroon (same as the EXPERIMENTAL badge),
    # darker and redder than any resting fill so "hovered" is unmistakable
    CLR_HOVER = '#8B3A2F'
    CLR_TEXT = '#2C2825'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_LINK = '#2E5266'  # Sky Blue, for better contrast
    FONT_SIZE_BASE = 12
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 10, 'bold')
    FONT_SUBTITLE = ('Segoe UI', FONT_SIZE_BASE + 1, 'bold')
    FONT_INSTITUTE = ('Segoe UI', FONT_SIZE_BASE + 6, 'bold')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_INFO = ('Segoe UI', FONT_SIZE_BASE)
    FONT_INFO_ITALIC = ('Segoe UI', FONT_SIZE_BASE, 'italic')
    
    LOGO_FILE = resource_path("assets/LOGO/UGC_DAE_CSR_NBG.png")
    MANUAL_FILE = resource_path("docs/User_Manual.md")
    README_FILE = resource_path("README.md")
    LICENSE_FILE = resource_path("LICENSE")
    UPDATES_FILE = resource_path("CHANGELOG.md")
    REPO_URL = "https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/tree/main"
    LOGO_SIZE = 140

    SCRIPT_PATHS = {
        # Based on CHANGELOG.md, using the latest versions of scripts.
        "K6221 + 2182A DC Sweep I-V": resource_path("keithley/delta_mode/IV_K6221_DC_Sweep_GUI.py"),
        "Delta Mode R-T": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py"),
        "Delta Mode R-T (T_Sensing)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py"),
        "Delta Mode R-T (T_Sensing, CC34)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py"),
        # Non-Delta (separate GPIB) K6221 + K2182/2182A modules.
        "K6221_2182 I-V": resource_path("keithley/k6221_2182/IV_K6221_K2182_GUI.py"),
        "K6221_2182 R-T": resource_path("keithley/k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py"),
        "K6221_2182 R-T (T_Sensing)": resource_path("keithley/k6221_2182/RT_K6221_K2182_L350_T_Sensing_GUI.py"),
        "K6221_2182 R-T (L340)": resource_path("keithley/k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py"),
        "K6221_2182 R-T (T_Sensing, L340)": resource_path("keithley/k6221_2182/RT_K6221_K2182_L340_T_Sensing_GUI.py"),
        "K6221_2182 R-T (T_Sensing, CC34)": resource_path("keithley/k6221_2182/RT_K6221_K2182_CC34_T_Sensing_GUI.py"),
        "K6221_2182 R-T (CCR)": resource_path("keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py"),
        "K6221_2182 R-T (T_Sensing, CCR)": resource_path("keithley/k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py"),
        "K6221_2182 R vs Time": resource_path("keithley/k6221_2182/R_vs_Time_K6221_K2182_GUI.py"),
        "K2400 I-V": resource_path("keithley/k2400/IV_K2400_GUI.py"),
        "K2400 Direct Control": resource_path("keithley/k2400/K2400_DirectControl_GUI.py"),
        "K2400 Memristor Sweep": resource_path("keithley/k2400/Memristor_Sweep_K2400_GUI.py"),
        "K2400 Memristor Retention": resource_path("keithley/k2400/Memristor_Retention_K2400_GUI.py"),
        "K2400 Memristor Endurance": resource_path("keithley/k2400/Memristor_Endurance_K2400_GUI.py"),
        "Memristor Analysis": resource_path("utils/Memristor_Analysis_GUI.py"),
        "K2400 R-T": resource_path("keithley/k2400/RT_K2400_L350_T_Control_GUI.py"),
        "K2400 R-T (T_Sensing)": resource_path("keithley/k2400/RT_K2400_L350_T_Sensing_GUI.py"),
        "K2400 R-T (T_Sensing, CC34)": resource_path("keithley/k2400/RT_K2400_CC34_T_Sensing_GUI.py"),
        "K2400_2182 I-V": resource_path("keithley/k2400_2182/IV_K2400_K2182_GUI.py"),
        "K2400_2182 R-T": resource_path("keithley/k2400_2182/RT_K2400_K2182_T_Control_GUI.py"),
        "K2400_2182 R-T (T_Sensing)": resource_path("keithley/k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py"),
        "K2400_2182 R-T (T_Sensing, CC34)": resource_path("keithley/k2400_2182/RT_K2400_K2182_CC34_T_Sensing_GUI.py"),
        "K6517B I-V": resource_path("keithley/k6517b/High_Resistance/IV_K6517B_GUI.py"),
        "K6517B R-T": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py"),
        "K6517B R-T (T_Sensing)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py"),
        "K6517B R-T (T_Sensing, CC34)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py"),
        "K197A Monitor": resource_path("keithley/k197a/Monitor_K197A_GUI.py"),
        "TPG361 Pressure Log": resource_path("pfeiffer/Pressure_Log_TPG361_GUI.py"),
        "AFG3022B Function Generator": resource_path("tektronix/Function_Gen_AFG3022B_GUI.py"),
        "Pyroelectric Current": resource_path("keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py"),
        "K6517B Polling (Bias)": resource_path("keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py"),
        "Lakeshore Temp Control": resource_path("lakeshore/T_Control_L350_RangeControl_GUI.py"),
        "Lakeshore Step Control": resource_path("lakeshore/T_Control_L350_Step_GUI.py"),
        "Lakeshore Step Control (Advanced)": resource_path("lakeshore/T_Control_L350_Step_GUI_advanced.py"),
        "Lakeshore Direct Control": resource_path("lakeshore/T_Control_L350_DirectControl_GUI.py"),
        "Lakeshore Temp Monitor": resource_path("lakeshore/T_Sensing_L350_GUI.py"),
        # Model 340 ports: RANGE/HTR? take no loop number, CSET enables the
        # loop, MODE is 1/2/3, no TLIMIT/OUTMODE. Separate files on purpose.
        "Lakeshore 340 Temp Control": resource_path("lakeshore/T_Control_L340_RangeControl_GUI.py"),
        "Lakeshore 340 Direct Control": resource_path("lakeshore/T_Control_L340_DirectControl_GUI.py"),
        "Lakeshore 340 Temp Monitor": resource_path("lakeshore/T_Sensing_L340_GUI.py"),
        # Model 340 twins of every measurement module that used the 350.
        "Lakeshore 340 Step Control": resource_path("lakeshore/T_Control_L340_Step_GUI.py"),
        "Lakeshore 340 Step Control (Advanced)": resource_path("lakeshore/T_Control_L340_Step_GUI_advanced.py"),
        "Lakeshore 340 Sensor Curve Viewer": resource_path("lakeshore/Sensor_Curve_Viewer_L340_GUI.py"),
        "Delta Mode R-T (L340)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py"),
        "Delta Mode R-T (T_Sensing, L340)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_L340_Sensing_GUI.py"),
        # CCR-only: Lakeshore 350 dual-heater control + Lakeshore 340 A/B log.
        "Lakeshore CCR Temp Control": resource_path("lakeshore/T_Control_L350_L340_CCR_GUI.py"),
        "Lakeshore CCR Temp Monitor": resource_path("lakeshore/T_Sensing_CCR_GUI.py"),
        "Delta Mode R-T (CCR)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py"),
        "Delta Mode R-T (T_Sensing, CCR)": resource_path("keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py"),
        # Fixed-current Delta Mode R vs time, no temperature control (experimental).
        "Delta Mode vs Time": resource_path("keithley/delta_mode/Delta_vs_Time_K6221_K2182_GUI.py"),
        "K6221 Compliance Diagnostics": resource_path("keithley/delta_mode/Diagnostics_K6221_Compliance_GUI.py"),
        "K6517B R-T (CCR)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py"),
        "K6517B R-T (T_Sensing, CCR)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py"),
        "K2400 R-T (CCR)": resource_path("keithley/k2400/RT_K2400_CCR_T_Control_GUI.py"),
        "K2400 R-T (T_Sensing, CCR)": resource_path("keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py"),
        "K2400_2182 R-T (CCR)": resource_path("keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py"),
        "K2400_2182 R-T (T_Sensing, CCR)": resource_path("keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py"),
        "K2400 R-T (L340)": resource_path("keithley/k2400/RT_K2400_L340_T_Control_GUI.py"),
        "K2400 R-T (T_Sensing, L340)": resource_path("keithley/k2400/RT_K2400_L340_T_Sensing_GUI.py"),
        "K2400_2182 R-T (L340)": resource_path("keithley/k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py"),
        "K2400_2182 R-T (T_Sensing, L340)": resource_path("keithley/k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py"),
        "K6517B R-T (L340)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py"),
        "K6517B R-T (T_Sensing, L340)": resource_path("keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py"),
        "Pyroelectric Current (L340)": resource_path("keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py"),
        "K197A AC R-T (L340)": resource_path("keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py"),
        "K197A AC R-T (T_Sensing, L340)": resource_path("keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Sensing_GUI.py"),
        "SR830 AC R-T (L340)": resource_path("lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py"),
        "SR830 AC R-T (T_Sensing, L340)": resource_path("lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py"),
        "LCR Temp. Scan (T_Control, L340)": resource_path("keysight/Temprature_Scan_L340_E4980A_GUI.py"),
        "LCR Temp. Scan (T_Sensing, L340)": resource_path("keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py"),
        "LCR Temp. Step Freq. Scan (T_Control, L340)": resource_path("keysight/Step_Frequency_Scan_L340_E4980A_GUI.py"),
        "PPMS Sync Freq. Scan (L340)": resource_path("keysight/PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py"),
        "PPMS Dielectric Master (L340)": resource_path("keysight/PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py"),
        "Lakeshore Sensor Curve Loader": resource_path("lakeshore/Sensor_Curve_Loader_L340_L350_GUI.py"),
        "Cryocon Direct Control": resource_path("cryocon/T_Control_CC34_DirectControl_GUI.py"),
        "Cryocon Temp Monitor": resource_path("cryocon/T_Sensing_CC34_GUI.py"),
        "Cryocon Sensor Curve Loader": resource_path("cryocon/Sensor_Curve_Loader_CC34_GUI.py"),
        # Read-only companions to the loader: they browse and export the
        # curves an instrument already holds and cannot write to it.
        "Cryocon Sensor Curve Viewer": resource_path("cryocon/Sensor_Curve_Viewer_CC34_GUI.py"),
        # Diagnostic tools: read-only programs that interrogate an
        # instrument and write a log, rather than measuring a sample.
        # They exist because the Cryo-con SCPI set is shared across the
        # 24C/32/32B/34/62 family and the Model 34's own manual does not
        # document all of it - so what a command really does has to be
        # asked of the instrument, not read out of the wrong manual.
        "Cryocon Diagnostics": resource_path("cryocon/Diagnostics_CC34_GUI.py"),
        # Guided all-in-one wizard: runs all five host/interface/device/bus
        # diagnostics sequentially and exports one complete TXT / JSON report.
        "Full System Diagnostics": resource_path("utils/Diagnostics_Full_System_GUI.py"),
        # Not an instrument at all: it checks the Python underneath PICA --
        # interpreter version and bit-ness, and every dependency against the
        # minimum the project asks for.
        "Python Environment Diagnostics": resource_path("utils/Diagnostics_Python_Env_GUI.py"),
        # One layer below Python: what the machine has installed for talking
        # to instruments (NI-488.2, NI-VISA, Keysight IO) and the driver DLLs
        # themselves, 32- or 64-bit.
        "System and Driver Diagnostics": resource_path("utils/Diagnostics_System_Info_GUI.py"),
        # And below that: which interfaces exist at all -- GPIB cards and
        # USB-GPIB adapters, serial ports, USB controllers, network. It finds
        # interfaces; the Instrument Status window identifies instruments.
        "Communication Interface Diagnostics": resource_path("utils/Diagnostics_Comms_Interfaces_GUI.py"),
        # One step further down: each DEVICE -- connected now or not, its
        # driver, Device Manager error codes, the COM port it made, and the
        # LAN neighbours already in the ARP cache. For "I plugged it in and
        # nothing can see it". Query calls only; nothing is opened or sent.
        "Connected Device Diagnostics": resource_path("utils/Diagnostics_Connected_Devices_GUI.py"),
        # Novocontrol Alpha-AN over VISA: Python and VISA details, the
        # resource list, and *IDN? / INTTYP? on the analyzer. Queries only;
        # the *RST timing test stays in Alpha_VISA_Diagnostic_64bit.py.
        "Alpha-AN Diagnostics": resource_path("novocontrol/Diagnostics_AlphaAN_GUI.py"),
        "Lakeshore Sensor Curve Viewer": resource_path("lakeshore/Sensor_Curve_Viewer_L350_GUI.py"),
        "LCR C-V Measurement": resource_path("keysight/CV_KE4980A_GUI.py"),
        # Guided OPEN/SHORT correction of the E4980A (Advanced Options only).
        "LCR Open/Short Correction": resource_path("keysight/Correction_OpenShort_E4980A_GUI.py"),
        "LCR Frequency Scan": resource_path("keysight/Frequency_Scan_E4980A_GUI.py"), # Already present
        "LCR Temp. Step Freq. Scan (T_Control)": resource_path("keysight/Step_Frequency_Scan_E4980A_GUI.py"), # Already present
        # Field-stepped dielectric scan on the PPMS: T and H set by hand, one
        # E4980A sweep per field; thermometer (L350 / CC34 / none) read only.
        "LCR Field Step Freq. Scan (PPMS, manual H)": resource_path("keysight/Field_Step_Freq_Scan_E4980A_GUI.py"),
        "LCR Temp. Scan (T_Control)": resource_path("keysight/Temprature_Scan_E4980A_GUI.py"), # Already present
        "LCR Temp. Scan (T_Sensing)": resource_path("keysight/Temprature_Scan_Passive_E4980A_GUI.py"), # Already present
        "LCR Temp. Scan (T_Sensing, CC34)": resource_path("keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py"),
        # CCR-only: LS350 dual-heater ramp / passive cooldown + LS340 A/B log.
        "LCR Temp. Scan (CCR)": resource_path("keysight/Temprature_Scan_CCR_E4980A_GUI.py"),
        "LCR Temp. Scan (T_Sensing, CCR)": resource_path("keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py"),
        "LCR Temp. Step Freq. Scan (CCR)": resource_path("keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py"),
        # Continuous time-stamped sweeps, E4980A only; T from the PPMS log.
        "LCR Time Scan (Continuous)": resource_path("keysight/Time_Scan_Dielectric_E4980A_GUI.py"),
        "PPMS Sync Freq. Scan": resource_path("keysight/PPMS_Sync_Freq_Scan_E4980A_GUI.py"),
        "PPMS Sync Freq. Scan (CC34)": resource_path("keysight/PPMS_Sync_Freq_Scan_CC34_E4980A_GUI.py"),
        "PPMS Dielectric Master": resource_path("keysight/PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py"),
        "PPMS Dielectric Master (CC34)": resource_path("keysight/PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI.py"),
        "SR830 Lock-in Comms": resource_path("lockin/sr830/Comms_SR830_GUI.py"),
        "SR830 AC Resistivity": resource_path("lockin/sr830/AC_Resistivity_K6221_SR830_GUI.py"),
        "SR830 AC I-V": resource_path("lockin/sr830/IV_AC_K6221_SR830_GUI.py"),
        "SR830 AC Freq. Scan": resource_path("lockin/sr830/Frequency_Scan_K6221_SR830_GUI.py"),
        "SR830 AC R-T": resource_path("lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py"),
        "SR830 AC R-T (T_Sensing)": resource_path("lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py"),
        "SR830 AC R-T (T_Sensing, CC34)": resource_path("lockin/sr830/RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py"),
        "K197A AC I-V": resource_path("keithley/k6221_k197a/IV_AC_K6221_K197A_GUI.py"),
        "K197A AC Freq. Scan": resource_path("keithley/k6221_k197a/Frequency_Scan_K6221_K197A_GUI.py"),
        "K197A AC R-T": resource_path("keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py"),
        "K197A AC R-T (T_Sensing)": resource_path("keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Sensing_GUI.py"),
        "K197A AC R-T (T_Sensing, CC34)": resource_path("keithley/k6221_k197a/RT_AC_K6221_K197A_CC34_T_Sensing_GUI.py"),
        "Alpha-AN Freq. Scan": resource_path("novocontrol/Frequency_Scan_AlphaAN_GUI.py"),
        "Alpha-AN Freq. Scan (32-bit)": resource_path("novocontrol/Frequency_Scan_AlphaAN_32bit_GUI.py"),
        # Alpha-AN ports of the E4980A modules (22 Oct 2026, not yet run on
        # the hardware). Same temperature side, Alpha-AN in place of the LCR.
        "Alpha-AN Temp. Scan (T_Control)": resource_path("novocontrol/Temprature_Scan_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (T_Control, L340)": resource_path("novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (T_Sensing)": resource_path("novocontrol/Temprature_Scan_Passive_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (T_Sensing, L340)": resource_path("novocontrol/Temprature_Scan_Passive_L340_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (T_Sensing, CC34)": resource_path("novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (CCR)": resource_path("novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Scan (T_Sensing, CCR)": resource_path("novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Step Freq. Scan (CCR)": resource_path("novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Step Freq. Scan (T_Control)": resource_path("novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py"),
        "Alpha-AN Temp. Step Freq. Scan (T_Control, L340)": resource_path("novocontrol/Step_Frequency_Scan_L340_AlphaAN_GUI.py"),
        "Alpha-AN C-V Measurement": resource_path("novocontrol/CV_AlphaAN_GUI.py"),
        "Alpha-AN Calibration": resource_path("novocontrol/Correction_OpenShort_AlphaAN_GUI.py"),
        "Plotter Utility": resource_path("utils/PlotterUtil_GUI.py"),
        "PPMS Plotter Utility": resource_path("PPMS/PPMS_Plotter_GUI.py"),
        "GPIB Scanner": resource_path("utils/GPIB_Instrument_Scanner_GUI.py"),
        "GPIB Address Book": resource_path("utils/GPIB_Address_Book_GUI.py"),
        "GPIB Scanner (32-bit)": resource_path("utils/GPIB_Scanner_32bit_GUI.py"),
        "VISA Instrument Scanner": resource_path("utils/VISA_Instrument_Scanner_GUI.py"),
        "SCPI Console": resource_path("utils/SCPI_Console_GUI.py"),
        "PICA Console": resource_path("utils/PICA_Console_GUI.py"),
        "Data Stitching": resource_path("utils/Data_Stitching_GUI.py"),
        "PICA Help": resource_path("README.md"),
        "PE Plotter": resource_path("utils/PE_plotter.py"),
        "Quick Calc": resource_path("utils/Quick_Calc_GUI.py"),
        "Time Utility": resource_path("utils/Time_Utility_GUI.py"),
        "Unit Converter": resource_path("utils/Unit_Converter_GUI.py"),
        "Ohm's Law Calculator": resource_path("utils/Ohms_Law_Calculator_GUI.py"),
        "List Maker": resource_path("utils/List_Maker_GUI.py"),
        "PID Simulator": resource_path("utils/PID_Simulator_GUI.py"),
        "Sequence Visualizer": resource_path("PPMS/PPMS_SeqVisualizer_GUI.py"),
        "PPMS Time Estimator": resource_path("PPMS/PPMS_TimeEstimator_GUI.py"),
        "MD Ratio Calculator": resource_path("utils/MD_Ratio_Calculator_GUI.py"),
        "Module Workbench": resource_path("utils/Module_Workbench_GUI.py"),
    }
    SCRIPT_PATHS = _ScriptPaths(SCRIPT_PATHS)

    def __init__(self, root):
        """Constructor to initialize the main application window."""
        self.root = root
        self.root.title(
            f"PICA Launcher (Legacy, outdated) - v{self.PROGRAM_VERSION}")
        self.root.geometry("1100x750")
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass
        self.root.configure(bg=self.CLR_BG_DARK)
        
        # Initialize internal variables
        self.logo_image = None
        self.console_widget = None
        self._md_cache = {}
        
        # Setup UI
        self.setup_styles()
        self.create_widgets()
        
        # Background tasks
        self._pre_cache_markdown_files()
        self.log(f"PICA Launcher initialized (v{self.PROGRAM_VERSION})")
        # Auto-launch the GPIB/VISA scanner ~0.5 s after startup
        self.root.after(500, self._auto_launch_gpib)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure(
            '.',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_TEXT)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_TEXT,
            font=self.FONT_BASE)
        style.configure('TSeparator', background=self.CLR_FRAME_BG)
        style.configure(
            'TLabelframe',
            background=self.CLR_FRAME_BG,
            bordercolor=self.CLR_BG_DARK,
            borderwidth=2,
            padding=6)
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_TEXT,
            font=self.FONT_SUBTITLE)
        style.configure(
            'App.TButton',
            font=self.FONT_BASE,
            padding=(10, 5),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_FRAME_BG,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        # One shared hover color for all launch buttons: deep maroon, darker
        # than any resting fill, so "highlighted" is unmistakable.
        style.map(
            'App.TButton', background=[
                ('active', self.CLR_HOVER), ('hover', self.CLR_HOVER)], foreground=[
                ('active', '#FFFFFF'), ('hover', '#FFFFFF')])
        style.configure(
            'Scan.TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            foreground=self.CLR_TEXT_DARK,
            background=self.CLR_ACCENT_GREEN)
        style.map(
            'Scan.TButton', background=[
                ('active', '#8AB845'), ('hover', '#8AB845')])
        # --- Launch buttons: cream body, left-aligned so the family marker
        # bars line up down each column ---
        style.configure(
            'Launch.TButton',
            font=self.FONT_BASE,
            padding=(10, 5),
            anchor='w',
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_FRAME_BG,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'Launch.TButton', background=[
                ('active', self.CLR_HOVER), ('hover', self.CLR_HOVER)], foreground=[
                ('active', '#FFFFFF'), ('hover', '#FFFFFF')])
        style.configure(
            'Icon.TButton',
            font=('Segoe UI', 12),
            padding=(5, 9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_FRAME_BG,
            borderwidth=0)
        style.map(
            'Icon.TButton', background=[
                ('active', self.CLR_HOVER), ('hover', self.CLR_HOVER)], foreground=[
                ('active', '#FFFFFF'), ('hover', '#FFFFFF')])
        style.configure(
            "Vertical.TScrollbar",
            troughcolor=self.CLR_BG_DARK,
            background=self.CLR_FRAME_BG,
            arrowcolor=self.CLR_ACCENT_GOLD,
            bordercolor=self.CLR_BG_DARK)
        style.map("Vertical.TScrollbar", background=[
                  ('active', self.CLR_ACCENT_GOLD)])
        # --- Styles for the "Additional Tools" pop-up ---
        style.configure(
            'ToolsPopup.TFrame',
            background=self.CLR_FRAME_BG)
        style.configure(
            'ToolsPopupHeader.TFrame',
            background=self.CLR_BG_DARK)
        style.configure(
            'ToolsPopupTitle.TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_SUBTITLE)
        style.configure(
            'ToolsPopupSubtitle.TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_TEXT,
            font=self.FONT_INFO_ITALIC)

    def create_widgets(self):
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=0, minsize=380)
        self.root.grid_columnconfigure(1, weight=1)

        info_panel = self.create_resource_panel(self.root)
        info_panel.grid(row=0, column=0, sticky="nsew", padx=(15, 10), pady=15)
        launcher_container = self.create_launcher_panel(self.root)
        launcher_container.grid(
            row=0, column=1, sticky="nsew", padx=(
                10, 15), pady=15)

    def create_resource_panel(self, parent):
        info_frame = ttk.Frame(parent)
        info_frame.configure(padding=20)

        logo_canvas = Canvas(
            info_frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.pack(pady=(0, 15))
        # Defer image loading to make startup feel faster
        self.root.after(10, lambda: self._load_logo(logo_canvas))

        ttk.Label(
            info_frame,
            text="UGC-DAE Consortium for Scientific Research, Mumbai Centre",
            font=self.FONT_INSTITUTE,
            # Wrapped like the description below: on one line it set the
            # whole info panel ~880 px wide and squeezed the module grid.
            wraplength=360,
            justify='center',
            anchor='center').pack(
            pady=(0, 15))

        ttk.Label(
            info_frame,
            text="PICA: Python Instrument\nControl & Automation",
            font=self.FONT_TITLE,
            foreground=self.CLR_ACCENT_GOLD,
            justify='center',
            anchor='center').pack(
            pady=(0, 15))

        desc_text = "A modular software suite for automating laboratory measurements in physics research."
        ttk.Label(
            info_frame,
            text=desc_text,
            font=self.FONT_INFO,
            wraplength=360,
            justify='center',
            anchor='center').pack(
            pady=(0, 10))

        # --- Create a bold font for names ---
        bold_font = font.Font(
            family='Segoe UI',
            size=self.FONT_SIZE_BASE,
            weight='bold')

        ttk.Label(
            info_frame,
            text="Developed by Prathamesh Deshmukh",
            font=bold_font,
            justify='center',
            anchor='center').pack(
            pady=(5, 0))
        ttk.Label(
            info_frame,
            text="Vision & Guidance by Dr. Sudip Mukherjee",
            font=bold_font,
            justify='center',
            anchor='center').pack(
            pady=(0, 15))

        ttk.Separator(info_frame, orient='horizontal').pack(fill='x', pady=10)
        util_frame = ttk.Frame(info_frame)
        util_frame.pack(fill='x', expand=False, pady=5)
        
        # --- VISA/GPIB and Plotter moved to top-right icon toolbar ---
        util_frame.grid_columnconfigure((0, 1, 2), weight=1)

        ttk.Button(
            util_frame,
            text="Tools",
            style='App.TButton',
            command=self.open_tools_popup).grid(row=0, column=0, sticky='ew', padx=(0, 2))

        ttk.Button(
            util_frame,
            text="README",
            style='App.TButton',
            command=self.open_readme).grid(row=0, column=1, sticky='ew', padx=2)

        ttk.Button(
            util_frame,
            text="Manuals",
            style='App.TButton',
            command=self.open_manual_file).grid(row=0, column=2, sticky='ew', padx=(2, 0))

        bottom_frame = ttk.Frame(info_frame)
        bottom_frame.pack(side='bottom', fill='x', pady=(15, 0))

        # --- Version Label (Clickable) ---
        version_font = font.Font(family='Segoe UI', size=9, underline=True)
        version_label = ttk.Label(
            bottom_frame,
            text=f"PICA Launcher Version: {self.PROGRAM_VERSION}",
            font=version_font,
            foreground=self.CLR_LINK,
            cursor="hand2")
        version_label.pack(pady=(0, 5))
        version_label.bind("<Button-1>", lambda e: self.open_updates())

        # --- License Label (Clickable) ---
        license_font = font.Font(family='Segoe UI', size=9, underline=True)
        license_label = ttk.Label(
            bottom_frame,
            text="This project is licensed under the MIT License.",
            font=license_font,
            foreground=self.CLR_LINK,
            cursor="hand2")
        license_label.pack()
        license_label.bind("<Button-1>", lambda e: self.open_license())

        # --- Repo Link (Clickable) ---
        repo_font = font.Font(family='Segoe UI', size=9, underline=True)
        repo_label = ttk.Label(
            bottom_frame,
            text="View Project on GitHub",
            font=repo_font,
            foreground=self.CLR_LINK,
            cursor="hand2")
        repo_label.pack(pady=(5, 0))
        repo_label.bind("<Button-1>", self.open_repo)

        console_container = ttk.LabelFrame(
            info_frame, text="Console", padding=(5, 10))
        console_container.pack(side='bottom', fill='x', pady=(20, 0))
        self.console_widget = scrolledtext.ScrolledText(
            console_container,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_TEXT,
            font=self.FONT_CONSOLE,
            wrap='word',
            bd=0,
            relief='flat',
            # Tk's default 80 characters set the info panel ~740 px wide;
            # 40 asks for the panel's own width, and fill stretches it.
            width=40,
            height=7)
        self.console_widget.pack(fill='both', expand=True)
        return info_frame

    def _load_logo(self, canvas):
        """Loads the logo image after the main window is drawn."""
        if not (PIL_AVAILABLE and os.path.exists(self.LOGO_FILE)):
            self.log("Logo not loaded: PIL not available or file not found.")
            return

        try:
            from PIL import Image, ImageTk
            img = Image.open(self.LOGO_FILE)
            img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                          Image.Resampling.LANCZOS)
            # Keep a reference to the image to prevent garbage collection
            # Explicit master so the image lives in this window's Tk
            # interpreter, not Tk's default root (several roots exist
            # under the test suite).
            self.logo_image = ImageTk.PhotoImage(img, master=canvas)
            canvas.create_image(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                image=self.logo_image)
        except Exception as e:
            self.log(f"ERROR: Failed to load logo. {e}")

    # Maps a module family tag to its marker bar color; None -> transparent
    # spacer so unmarked labels still line up with marked ones.
    _FAMILY_COLORS = {
        'sensing': CLR_FAMILY_SENSING,
        'control': CLR_FAMILY_CONTROL,
        'master': CLR_FAMILY_MASTER,
    }

    def _get_family_marker(self, family):
        """Returns a small PhotoImage bar in the family color (cached).
        The image is 8px wide with a 5px colored bar and a transparent gap;
        an unknown/None family yields a fully transparent spacer."""
        if not hasattr(self, '_marker_images'):
            self._marker_images = {}
        if family not in self._marker_images:
            img = tk.PhotoImage(master=self.root, width=8, height=18)
            color = self._FAMILY_COLORS.get(family)
            if color:
                img.put(color, to=(0, 0, 5, 18))
            self._marker_images[family] = img
        return self._marker_images[family]

    def _create_launch_button(self, parent, text, script_key, family=None):
        return ttk.Button(
            parent,
            text=text,
            style='Launch.TButton',
            image=self._get_family_marker(family),
            compound='left',
            command=lambda: self.launch_script(
                self.SCRIPT_PATHS[script_key]))

    def _add_tooltip(self, widget, text):
        """Attach a lightweight hover tooltip to a widget."""
        tip = {'win': None}

        def show(_event):
            if tip['win'] is not None:
                return
            x = widget.winfo_rootx() + widget.winfo_width() // 2
            y = widget.winfo_rooty() + widget.winfo_height() + 4
            win = tk.Toplevel(widget)
            win.wm_overrideredirect(True)
            win.wm_geometry(f"+{x}+{y}")
            tk.Label(
                win,
                text=text,
                bg=self.CLR_CONSOLE_BG,
                fg=self.CLR_TEXT,
                font=('Segoe UI', 9),
                bd=1,
                relief='solid',
                padx=6,
                pady=2).pack()
            tip['win'] = win

        def hide(_event):
            if tip['win'] is not None:
                tip['win'].destroy()
                tip['win'] = None

        widget.bind("<Enter>", show)
        widget.bind("<Leave>", hide)

    def create_launcher_panel(self, parent):
        main_container = ttk.Frame(parent)
        main_container.grid_rowconfigure(1, weight=1)
        main_container.grid_columnconfigure(0, weight=1)

        # --- Top-right utility toolbar (small icon buttons) ---
        toolbar = ttk.Frame(main_container)
        toolbar.grid(row=0, column=0, columnspan=2, sticky='e', pady=(0, 2))

        plotter_button = ttk.Button(
            toolbar,
            text="📈",
            width=3,
            style='Icon.TButton',
            command=launch_plotter_utility)
        plotter_button.pack(side='right', padx=(2, 0))
        self._add_tooltip(plotter_button, "Plotter Utility")

        gpib_button = ttk.Button(
            toolbar,
            text="📟",
            width=3,
            style='Icon.TButton',
            command=self.run_gpib_test)
        gpib_button.pack(side='right', padx=(0, 2))
        self._add_tooltip(gpib_button, "VISA/GPIB Scanner")

        full_diag_button = ttk.Button(
            toolbar,
            text="☑",
            width=3,
            style='Icon.TButton',
            command=lambda: self.launch_script(
                self.SCRIPT_PATHS["Full System Diagnostics"]))
        full_diag_button.pack(side='right', padx=(0, 2))
        self._add_tooltip(full_diag_button, "Full System Diagnostics")

        # --- Create a scrollable area ---
        canvas = Canvas(
            main_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            main_container,
            orient="vertical",
            command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)

        def _on_mousewheel_windows(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        def _on_mousewheel_linux_macos(event):
            canvas.yview_scroll(-1 if event.num == 4 else 1, "units")

        def _bind_mousewheel(event):
            canvas.bind_all("<MouseWheel>", _on_mousewheel_windows)
            canvas.bind_all("<Button-4>", _on_mousewheel_linux_macos)
            canvas.bind_all("<Button-5>", _on_mousewheel_linux_macos)

        def _unbind_mousewheel(event):
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        # Tagged 'frame' so the <Configure> handler below can fit it to the
        # canvas width; untagged, the grid kept its natural width and its
        # right-hand column ran off the edge of the window.
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw",
                             tags='frame')
        canvas.configure(yscrollcommand=scrollbar.set)

        # Bind scrolling only while the pointer is over this panel, so it
        # works anywhere over the scrollable content (not just bare canvas).
        main_container.bind("<Enter>", _bind_mousewheel)
        main_container.bind("<Leave>", _unbind_mousewheel)

        canvas.grid(row=1, column=0, sticky='nsew', pady=10)
        scrollbar.grid(row=1, column=1, sticky='ns', pady=10)

        # --- Make the scrollable frame expand to the width of the canvas ---
        def _configure_scrollable_frame(event):
            canvas.itemconfig('frame', width=event.width)
            canvas.configure(scrollregion=canvas.bbox("all"))

        canvas.bind("<Configure>", _configure_scrollable_frame)
        # The grid's height changes as it is laid out and re-wrapped, after
        # the canvas last resized: keep the scroll range in step with it.
        scrollable_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

        # --- Container for the two columns inside the scrollable frame ---
        scrollable_frame.grid_columnconfigure(
            (0, 1), weight=1, uniform="group1")
        left_col = ttk.Frame(scrollable_frame)
        left_col.grid(row=0, column=0, sticky='new', padx=(0, 5), pady=(0, 15))
        right_col = ttk.Frame(scrollable_frame)
        right_col.grid(
            row=0, column=1, sticky='new', padx=(
                5, 5), pady=(
                0, 15))
        # The left_col / right_col below are only a starting hint: each
        # suite goes to whichever column is shorter so far (counted in rows,
        # see _create_suite_frame). Hard-wired, the left column held three
        # suites and the right one the other ~80 rows.
        self._suite_columns = [[left_col, 0], [right_col, 0]]

        # --- Left Column Suites ---
        self._create_suite_frame(left_col,
                                 'Low Resistance (10 nΩ to 100 MΩ)',
                                 "Current Driven",
                                 "Instruments: Keithley 6221/2182, Lakeshore 350 / 340 or Cryocon 34",
                                 [("Sweep Mode I-V ",
                                   "K6221 + 2182A DC Sweep I-V"),
                                  ("Delta Mode R vs. T (T_Control, L350)",
                                   "Delta Mode R-T", "control"),
                                     ("Delta Mode R vs. T (T_Sensing, L350)",
                                      "Delta Mode R-T (T_Sensing)", "sensing"),
                                     ("Delta Mode R vs. T (T_Control, L340)",
                                      "Delta Mode R-T (L340)", "control"),
                                     ("Delta Mode R vs. T (T_Sensing, L340)",
                                      "Delta Mode R-T (T_Sensing, L340)", "sensing"),
                                     ("Delta Mode R vs. T (T_Sensing, Cryocon 34)",
                                      "Delta Mode R-T (T_Sensing, CC34)", "sensing"),
                                     ("Delta Mode R vs. T (CCR Heating, L350 + L340)",
                                      "Delta Mode R-T (CCR)", "control"),
                                     ("Delta Mode R vs. T (CCR Passive, L350 + L340)",
                                      "Delta Mode R-T (T_Sensing, CCR)", "sensing"),
                                  ("Delta Mode R vs. Time",
                                   "Delta Mode vs Time"),
                                  ("Compliance & Filter Diagnostics",
                                   "K6221 Compliance Diagnostics"),
                                  ])
        self._create_suite_frame(left_col,
                                 'Mid Resistance (100 µΩ to 200 MΩ)',
                                 "Current Driven",
                                 "Instruments: Keithley 2400, Lakeshore 350 / 340 or Cryocon 34",
                                 [("I-V Sweep",
                                   "K2400 I-V"),
                                  ("R vs. T (T_Control, L350)",
                                   "K2400 R-T", "control"),
                                     ("R vs. T (T_Sensing, L350)",
                                      "K2400 R-T (T_Sensing)", "sensing"),
                                     ("R vs. T (T_Control, L340)",
                                      "K2400 R-T (L340)", "control"),
                                     ("R vs. T (T_Sensing, L340)",
                                      "K2400 R-T (T_Sensing, L340)", "sensing"),
                                     ("R vs. T (T_Sensing, Cryocon 34)",
                                      "K2400 R-T (T_Sensing, CC34)", "sensing"),
                                     ("R vs. T (CCR Heating, L350 + L340)",
                                      "K2400 R-T (CCR)", "control"),
                                     ("R vs. T (CCR Passive, L350 + L340)",
                                      "K2400 R-T (T_Sensing, CCR)", "sensing"),
                                  ])
        self._create_suite_frame(left_col,
                                 'Mid Resistance (Precision) (1 µΩ to 100 MΩ)',
                                 "Current Driven",
                                 "Instruments: Keithley 2400/2182, Lakeshore 350 / 340 or Cryocon 34",
                                 [("I-V Sweep",
                                   "K2400_2182 I-V"),
                                  ("R vs. T (T_Control, L350)",
                                   "K2400_2182 R-T", "control"),
                                     ("R vs. T (T_Sensing, L350)",
                                      "K2400_2182 R-T (T_Sensing)", "sensing"),
                                     ("R vs. T (T_Control, L340)",
                                      "K2400_2182 R-T (L340)", "control"),
                                     ("R vs. T (T_Sensing, L340)",
                                      "K2400_2182 R-T (T_Sensing, L340)", "sensing"),
                                     ("R vs. T (T_Sensing, Cryocon 34)",
                                      "K2400_2182 R-T (T_Sensing, CC34)", "sensing"),
                                     ("R vs. T (CCR Heating, L350 + L340)",
                                      "K2400_2182 R-T (CCR)", "control"),
                                     ("R vs. T (CCR Passive, L350 + L340)",
                                      "K2400_2182 R-T (T_Sensing, CCR)", "sensing"),
                                  ])

        # --- Right Column Suites ---
        self._create_suite_frame(right_col,
                                 'High Resistance (1 Ω to 10 PΩ)',
                                 "Voltage Driven",
                                 "Instruments: Keithley 6517B, Lakeshore 350 / 340 or Cryocon 34",
                                 [("I-V Sweep",
                                   "K6517B I-V"),
                                  ("R vs. T (T_Control, L350)",
                                   "K6517B R-T", "control"),
                                     ("R vs. T (T_Sensing, L350)",
                                      "K6517B R-T (T_Sensing)", "sensing"),
                                     ("R vs. T (T_Control, L340)",
                                      "K6517B R-T (L340)", "control"),
                                     ("R vs. T (T_Sensing, L340)",
                                      "K6517B R-T (T_Sensing, L340)", "sensing"),
                                     ("R vs. T (T_Sensing, Cryocon 34)",
                                      "K6517B R-T (T_Sensing, CC34)", "sensing"),
                                     ("R vs. T (CCR Heating, L350 + L340)",
                                      "K6517B R-T (CCR)", "control"),
                                     ("R vs. T (CCR Passive, L350 + L340)",
                                      "K6517B R-T (T_Sensing, CCR)", "sensing"),
                                  ])
        self._create_suite_frame(
            right_col, 'Pyroelectric Measurement (Keithley 6517B)', "Current Sensing", None, [
                ("PyroCurrent vs. T (L350)", "Pyroelectric Current"),
                ("PyroCurrent vs. T (L340)", "Pyroelectric Current (L340)"),
                ("Voltage Polling (Bias)", "K6517B Polling (Bias)")])
        self._create_suite_frame(
            right_col, 'Bench Multimeter Logging (Keithley 197A)', "Passive Logging",
            "Requires a Model 1973A / 1972A IEEE-488 interface card", [
                ("197A Reading Monitor", "K197A Monitor", "sensing")])
        self._create_suite_frame(
            right_col, 'Vacuum Gauge Logging (Pfeiffer TPG 361)', "Passive Logging",
            "RS-232 serial (ASRL), not GPIB -- pick the COM port in the module", [
                ("Pressure vs. Time", "TPG361 Pressure Log", "sensing")])
        # A source, not a measurement: this module sets the drive another
        # module measures against, so it carries no data file of its own.
        self._create_suite_frame(
            right_col, 'Signal Generation (Tektronix AFG 3022B)',
            "Waveform Source", "2 channels, 25 MHz", [
                ("Function Generator Direct Control",
                 "AFG3022B Function Generator", "control")])
        self._create_suite_frame(right_col,
                                 'Temperature Utilities (Lakeshore 350 / 340 / Cryocon 34)',
                                 "Control Utility",
                                 None,
                                 [("Temperature Ramp (L350)",
                                   "Lakeshore Temp Control", "control"),
                                  ("Temperature Ramp (L340)",
                                   "Lakeshore 340 Temp Control", "control"),
                                  ("CCR Heating (L350 dual heater + L340)",
                                   "Lakeshore CCR Temp Control", "control"),
                                  ("CCR Passive Monitor (L350 + L340)",
                                   "Lakeshore CCR Temp Monitor", "sensing"),
                                  ("Step-wise Control (Basic, L350)",
                                   "Lakeshore Step Control", "control"),
                                  ("Step-wise Control (Basic, L340)",
                                   "Lakeshore 340 Step Control", "control"),
                                  ("Step-wise Control (Advanced, L350)",
                                   "Lakeshore Step Control (Advanced)", "control"),
                                  ("Step-wise Control (Advanced, L340)",
                                   "Lakeshore 340 Step Control (Advanced)", "control"),
                                  ("Direct Control (L350)",
                                   "Lakeshore Direct Control", "control"),
                                  ("Direct Control (L340)",
                                   "Lakeshore 340 Direct Control", "control"),
                                  ("Temperature Monitor (L350)",
                                   "Lakeshore Temp Monitor", "sensing"),
                                  ("Temperature Monitor (L340)",
                                   "Lakeshore 340 Temp Monitor", "sensing"),
                                  ("Sensor Curve Loader (L340 / L350)",
                                   "Lakeshore Sensor Curve Loader",
                                   "control"),
                                  ("Sensor Curve Viewer (L350, read only)",
                                   "Lakeshore Sensor Curve Viewer", "sensing"),
                                  ("Sensor Curve Viewer (L340, read only)",
                                   "Lakeshore 340 Sensor Curve Viewer", "sensing"),
                                  ("Direct Control (Cryocon 34)",
                                   "Cryocon Direct Control", "control"),
                                  ("Temperature Monitor (Cryocon 34)",
                                   "Cryocon Temp Monitor", "sensing"),
                                  ("Sensor Curve Loader (Cryocon 34)",
                                   "Cryocon Sensor Curve Loader", "control"),
                                  ("Sensor Curve Viewer (Cryocon 34, read only)",
                                   "Cryocon Sensor Curve Viewer", "sensing")])
        self._create_suite_frame(right_col,
                                 'Impedance Spectroscopy',
                                 "Voltage Driven",
                                 "Instrument: Keysight E4980A",
                                 [("C-V Measurement",
                                   "LCR C-V Measurement"),
                                  ("Dielectric Frequency Scan", "LCR Frequency Scan"), # Already present
                                  ("Temp. Step Freq. Scan (T_Control, L350)", "LCR Temp. Step Freq. Scan (T_Control)", "control"), # Already present
                                  ("Field Step Freq. Scan (PPMS, manual H, T_Sensing L350/CC34)", "LCR Field Step Freq. Scan (PPMS, manual H)", "sensing"),
                                  ("Temp. Step Freq. Scan (T_Control, L340)", "LCR Temp. Step Freq. Scan (T_Control, L340)", "control"),
                                  ("Temp. Step Freq. Scan (PPMS, T_Sensing, L350)", "PPMS Sync Freq. Scan", "sensing"),
                                  ("Temp. Step Freq. Scan (PPMS, T_Sensing, L340)", "PPMS Sync Freq. Scan (L340)", "sensing"),
                                  ("Temp. Step Freq. Scan (PPMS, T_Sensing, Cryocon 34)", "PPMS Sync Freq. Scan (CC34)", "sensing"),
                                  ("Dielectric Master Tscan+Fscan (PPMS, L350)", "PPMS Dielectric Master", "master"),
                                  ("Dielectric Master Tscan+Fscan (PPMS, L340)", "PPMS Dielectric Master (L340)", "master"),
                                  ("Dielectric Master Tscan+Fscan (PPMS, Cryocon 34)", "PPMS Dielectric Master (CC34)", "master"),
                                  ("Dielectric Temp. Scan (T_Control, L350)", "LCR Temp. Scan (T_Control)", "control"), # Already present
                                  ("Dielectric Temp. Scan (T_Control, L340)", "LCR Temp. Scan (T_Control, L340)", "control"),
                                  ("Dielectric Temp. Scan (T_Sensing, L350)", "LCR Temp. Scan (T_Sensing)", "sensing"), # Already present
                                  ("Dielectric Temp. Scan (T_Sensing, L340)", "LCR Temp. Scan (T_Sensing, L340)", "sensing"),
                                  ("Dielectric Temp. Scan (T_Sensing, Cryocon 34)", "LCR Temp. Scan (T_Sensing, CC34)", "sensing"),
                                  ("Dielectric Temp. Scan (CCR Heating, L350 + L340)", "LCR Temp. Scan (CCR)", "control"),
                                  ("Dielectric Temp. Scan (CCR Passive, L350 + L340)", "LCR Temp. Scan (T_Sensing, CCR)", "sensing"),
                                  ("Temp. Step Freq. Scan (CCR, L350 + L340)", "LCR Temp. Step Freq. Scan (CCR)", "control"),
                                  ("Dielectric Time Scan (continuous, T from PPMS log)", "LCR Time Scan (Continuous)"),
                                  ])
        self._create_suite_frame(right_col,
                                 'Broadband Dielectric Spectroscopy',
                                 "Voltage Driven",
                                 "Instrument: Novocontrol Alpha-AN + ZG4",
                                 [("Frequency Scan (fixed T)",
                                   "Alpha-AN Freq. Scan"),
                                  ("Frequency Scan (fixed T, 32-bit GPIB)",
                                   "Alpha-AN Freq. Scan (32-bit)"),
                                  ("Calibration (REF, load-short, open)",
                                   "Alpha-AN Calibration"),
                                  ("C-V Measurement",
                                   "Alpha-AN C-V Measurement"),
                                  ("Temp. Step Freq. Scan (T_Control, L350)",
                                   "Alpha-AN Temp. Step Freq. Scan (T_Control)"),
                                  ("Temp. Step Freq. Scan (T_Control, L340)",
                                   "Alpha-AN Temp. Step Freq. Scan (T_Control, L340)"),
                                  ("Dielectric Temp. Scan (T_Control, L350)",
                                   "Alpha-AN Temp. Scan (T_Control)"),
                                  ("Dielectric Temp. Scan (T_Control, L340)",
                                   "Alpha-AN Temp. Scan (T_Control, L340)"),
                                  ("Dielectric Temp. Scan (T_Sensing, L350)",
                                   "Alpha-AN Temp. Scan (T_Sensing)"),
                                  ("Dielectric Temp. Scan (T_Sensing, L340)",
                                   "Alpha-AN Temp. Scan (T_Sensing, L340)"),
                                  ("Dielectric Temp. Scan (T_Sensing, Cryocon 34)",
                                   "Alpha-AN Temp. Scan (T_Sensing, CC34)"),
                                  ("Dielectric Temp. Scan (CCR Heating, L350 + L340)",
                                   "Alpha-AN Temp. Scan (CCR)", "control"),
                                  ("Dielectric Temp. Scan (CCR Passive, L350 + L340)",
                                   "Alpha-AN Temp. Scan (T_Sensing, CCR)", "sensing"),
                                  ("Temp. Step Freq. Scan (CCR, L350 + L340)",
                                   "Alpha-AN Temp. Step Freq. Scan (CCR)", "control")],
                                 experimental=True)
        self._create_suite_frame(right_col,
                                 'Lock-in Amplifier',
                                 "AC Current Driven",
                                 "Instruments: Keithley 6221 + SRS SR830",
                                 [("Comms and Control",
                                   "SR830 Lock-in Comms"),
                                  ("AC Resistivity (4-probe)",
                                   "SR830 AC Resistivity"),
                                  ("AC I-V Sweep", "SR830 AC I-V"),
                                  ("AC Frequency Scan",
                                   "SR830 AC Freq. Scan"),
                                  ("AC R vs. T (T_Control, L350)",
                                   "SR830 AC R-T", "control"),
                                  ("AC R vs. T (T_Sensing, L350)",
                                   "SR830 AC R-T (T_Sensing)", "sensing"),
                                  ("AC R vs. T (T_Control, L340)",
                                   "SR830 AC R-T (L340)", "control"),
                                  ("AC R vs. T (T_Sensing, L340)",
                                   "SR830 AC R-T (T_Sensing, L340)", "sensing"),
                                  ("AC R vs. T (T_Sensing, Cryocon 34)",
                                   "SR830 AC R-T (T_Sensing, CC34)",
                                   "sensing")],
                                 experimental=True)
        # No reference and no phase: R is a magnitude and an upper bound.
        # Kept apart from the lock-in suite so the two are never confused.
        self._create_suite_frame(right_col,
                                 'AC Transport without a Lock-in',
                                 "AC Current Driven",
                                 "Instruments: Keithley 6221 + Keithley 197A (AC volts)",
                                 [("AC I-V Sweep", "K197A AC I-V"),
                                  ("AC Frequency Scan",
                                   "K197A AC Freq. Scan"),
                                  ("AC R vs. T (T_Control, L350)",
                                   "K197A AC R-T", "control"),
                                  ("AC R vs. T (T_Sensing, L350)",
                                   "K197A AC R-T (T_Sensing)", "sensing"),
                                  ("AC R vs. T (T_Control, L340)",
                                   "K197A AC R-T (L340)", "control"),
                                  ("AC R vs. T (T_Sensing, L340)",
                                   "K197A AC R-T (T_Sensing, L340)", "sensing"),
                                  ("AC R vs. T (T_Sensing, Cryocon 34)",
                                   "K197A AC R-T (T_Sensing, CC34)",
                                   "sensing")],
                                 experimental=True)

        return main_container

    def _create_suite_frame(
            self,
            parent,
            title,
            measurement_type,
            instruments_text,
            buttons,
            experimental=False):
        """Helper to create a measurement suite frame, reducing code duplication."""
        columns = getattr(self, '_suite_columns', None)
        if columns:
            # Balance the two columns: a suite is its header (title, badge
            # row and a wrapped instrument line, ~3 rows) plus one row per
            # button, so the row count stands in for its height.
            target = min(columns, key=lambda c: c[1])
            parent = target[0]
            target[1] += 3 + len(buttons) + (1 if experimental else 0)
        frame = ttk.LabelFrame(parent, text=title, style='TLabelframe')
        frame.pack(fill='x', expand=True, pady=5)
        frame.columnconfigure(0, weight=1)

        # --- Header area for badge, text, and folder icon ---
        header_container = ttk.Frame(frame, style='TFrame')
        header_container.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        header_container.columnconfigure(
            0, weight=1)  # Allow text area to expand

        # Left part of the header (badge and instrument text)
        left_header = ttk.Frame(header_container, style='TFrame')
        left_header.grid(row=0, column=0, sticky='w')

        if measurement_type:
            badge_font = font.Font(family='Segoe UI', size=8, weight='bold')
            # Maroon badge: distinct from the lighter button family tints
            badge = tk.Label(
                left_header,
                text=measurement_type.upper(),
                bg=self.CLR_ACCENT_GOLD,
                fg=self.CLR_TEXT_DARK,
                font=badge_font,
                padx=6,
                pady=2)
            badge.pack(side='left', anchor='w')

        if instruments_text:
            instrument_label = ttk.Label(
                left_header,
                text=instruments_text,
                font=self.FONT_INFO,
                wraplength=200,
                justify='left')
            instrument_label.pack(
                side='left', anchor='w', padx=(
                    8, 0), fill='x', expand=True)

        # --- Folder Icon Button (moved to the top right) ---
        if buttons:
            first_script_key = buttons[0][1]
            folder_button = ttk.Button(
                header_container,
                text="📁",
                style='Icon.TButton',
                width=3,
                command=lambda: self.open_script_folder(first_script_key))
            folder_button.grid(row=0, column=1, sticky='e')

        # --- Experimental badge on its own row so it never widens the
        # header (uniform columns would push the whole module grid right) ---
        row_idx = 1
        if experimental:
            exp_font = font.Font(family='Segoe UI', size=8, weight='bold')
            exp_badge = tk.Label(
                frame,
                text="UNDER TEST · EXPERIMENTAL",
                bg='#8B3A2F',
                fg='#FFFFFF',
                font=exp_font,
                padx=6,
                pady=2)
            exp_badge.grid(row=row_idx, column=0, sticky='w', pady=(0, 4))
            row_idx += 1

        # --- Launch Buttons ---
        # Each entry is (label, script_key) or (label, script_key, family),
        # where family is 'sensing' | 'control' | 'master' for tinting.
        for i, entry in enumerate(buttons):
            btn_text, script_key = entry[0], entry[1]
            family = entry[2] if len(entry) > 2 else None
            self._create_launch_button(
                frame,
                btn_text,
                script_key,
                family).grid(
                row=row_idx + i,
                column=0,
                sticky='ew',
                pady=(
                    0,
                    2))

    def log(self, message):
        """Logs a message to the console widget with a timestamp."""
        if self.console_widget:
            timestamp = datetime.now().strftime("%H:%M:%S")
            log_entry = f"[{timestamp}] {message}\n"
            self.console_widget.config(state='normal')
            self.console_widget.insert('end', log_entry)
            self.console_widget.see('end')
            self.console_widget.config(state='disabled')

    def _open_path(self, path):
        abs_path = os.path.abspath(path)
        if not os.path.exists(abs_path):
            self.log(f"ERROR: Path not found: {abs_path}")
            messagebox.showwarning(
                "Path Not Found",
                f"The specified path does not exist:\n\n{abs_path}")
            return
        try:
            if platform.system() == "Windows":
                os.startfile(abs_path)
            elif platform.system() == "Darwin":
                subprocess.run(['open', abs_path], check=True)
            else:
                subprocess.run(['xdg-open', abs_path], check=True)
        except Exception as e:
            messagebox.showerror(
                "Error", f"Could not open path: {path}\n\nError: {e}")

    def _parse_markdown(self, content):
        """
        Parses markdown content into a list of (text, tags) for rendering.
        """
        return content.split('\n')

    def _show_file_in_window(self, file_path, title):
        lines = self._get_file_content_for_display(file_path)
        if lines is None:
            return

        win = self._create_display_window(title)
        text_area = self._configure_text_area(win)

        is_markdown = file_path.lower().endswith('.md')
        if is_markdown:
            self._render_markdown_content(text_area, lines)
        else:
            text_area.insert('1.0', "\n".join(lines))

        text_area.pack(expand=True, fill='both')
        text_area.config(state='disabled')
        ttk.Button(
            win,
            text="Close",
            style='App.TButton',
            command=win.destroy).pack(
            pady=10,
            padx=10,
            fill='x')

    def open_script_folder(self, script_key):
        """Opens the directory containing the script associated with the given key."""
        # Imported here, not at the top: every spawned module process
        # re-imports this file and never needs the module catalogue.
        from pica.module_info import canonical_key
        script_key = canonical_key(script_key)
        script_path = self.SCRIPT_PATHS.get(script_key)
        if not script_path:
            self.log(
                f"ERROR: Script key '{script_key}' not found in SCRIPT_PATHS.")
            messagebox.showwarning(
                "Key Not Found",
                f"The script key '{script_key}' is not defined.")
            return

        folder_path = os.path.dirname(os.path.abspath(script_path))
        if os.path.exists(folder_path):
            self._open_path(folder_path)
        else:
            self.log(f"ERROR: Folder path does not exist: {folder_path}")
            messagebox.showwarning(
                "Path Not Found",
                f"The folder for '{script_key}' could not be found.")

    def open_readme(self):
        self._show_file_in_window(self.README_FILE, "README")

    def open_updates(self):
        self._show_file_in_window(self.UPDATES_FILE, "Change Log")

    def open_manual_file(self):
        self._show_file_in_window(self.MANUAL_FILE, "User Manual")

    def open_license(self):
        self._show_file_in_window(self.LICENSE_FILE, "MIT License")

    def _create_tool_row(self, parent, text, script_key):
        """Helper to create one launch button in the Tools pop-up."""
        ttk.Button(
            parent,
            text=text,
            style='App.TButton',
            command=lambda: self.launch_script(self.SCRIPT_PATHS[script_key])
        ).pack(fill='x', pady=(0, 8))

    def open_tools_popup(self):
        """Creates a pop-up window listing the standalone utility scripts."""
        tools_win = Toplevel(self.root)
        tools_win.title("Additional Tools")
        tools_win.configure(bg=self.CLR_BG_DARK)
        tools_win.transient(self.root)
        tools_win.resizable(False, False)
        tools_win.grab_set()

        # --- Header ---
        header = ttk.Frame(tools_win, style='ToolsPopupHeader.TFrame', padding=(24, 18, 24, 12))
        header.pack(fill='x')
        ttk.Label(
            header,
            text="Additional Tools",
            style='ToolsPopupTitle.TLabel'
        ).pack(anchor='w')
        ttk.Label(
            header,
            text="Standalone utilities bundled with PICA",
            style='ToolsPopupSubtitle.TLabel'
        ).pack(anchor='w', pady=(2, 0))

        # --- Card body ---
        card = ttk.Frame(tools_win, style='ToolsPopup.TFrame', padding=(20, 16, 20, 16))
        card.pack(fill='both', expand=True, padx=24, pady=(0, 16))
        card.grid_columnconfigure((0, 1), weight=1, uniform="tools")

        tool_groups = [
            ("Communication", [
                ("Full System Diagnostics", "Full System Diagnostics"),
                ("GPIB Scanner", "GPIB Scanner"),
                ("VISA Instrument Scanner (Live Status)", "VISA Instrument Scanner"),
                ("GPIB Scanner (32-bit)", "GPIB Scanner (32-bit)"),
                ("SCPI Console", "SCPI Console"),
                ("PICA Parameter API Console", "PICA Console"),
            ]),
            ("Data Tools", [
                ("Data Stitching", "Data Stitching"),
            ]),
            ("PPMS Utilities", [
                ("PPMS Plotter Utility", "PPMS Plotter Utility"),
                ("Sequence Visualizer", "Sequence Visualizer"),
                ("PPMS Time Estimator", "PPMS Time Estimator"),
                ("MD Ratio Calculator", "MD Ratio Calculator"),
            ]),
            ("Mini Tools", [
                ("Quick Calc", "Quick Calc"),
                ("Time Utility", "Time Utility"),
                ("Unit Converter", "Unit Converter"),
                ("Ohm's Law Calculator", "Ohm's Law Calculator"),
                ("List Maker", "List Maker"),
                ("PID Simulator", "PID Simulator"),
            ]),
            ("P-E Measurement", [
                ("PE Plotter", "PE Plotter"),
            ]),
            ("Local Modules", [
                ("Module Workbench", "Module Workbench"),
            ]),
        ]
        for i, (group_title, tools) in enumerate(tool_groups):
            group_frame = ttk.LabelFrame(
                card, text=group_title, style='TLabelframe')
            group_frame.grid(
                row=i // 2,
                column=i % 2,
                sticky='new',
                padx=6,
                pady=6)
            for label, key in tools:
                self._create_tool_row(group_frame, label, key)

        # --- Footer ---
        footer = ttk.Frame(tools_win, style='ToolsPopupHeader.TFrame', padding=(24, 0, 24, 20))
        footer.pack(fill='x')
        ttk.Button(
            footer,
            text="Close",
            style='App.TButton',
            command=tools_win.destroy
        ).pack(fill='x')

        # Center the pop-up over the main window once its final size is known
        tools_win.update_idletasks()
        w, h = tools_win.winfo_width(), tools_win.winfo_height()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - (w // 2)
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - (h // 2)
        tools_win.geometry(f"+{x}+{y}")

    def open_repo(self, event=None):
        import webbrowser
        webbrowser.open(self.REPO_URL)

    def _confirm_second_copy(self, abs_path):
        """Double-click guard: True if the launch should go ahead.

        Only processes this launcher started are considered, and exited ones
        are pruned first, so a closed window, a different module or a copy
        started elsewhere never prompts. Checked on every click, so a click
        queued behind an open prompt is asked about again.
        """
        alive = []
        for p in getattr(self, 'launched_processes', []):
            try:
                if p.is_alive():
                    alive.append(p)
            except Exception:
                pass
        self.launched_processes = alive
        if not any(getattr(p, 'pica_script_path', None) == abs_path for p in alive):
            return True
        name = next((k for k, v in self.SCRIPT_PATHS.items()
                     if os.path.abspath(v) == abs_path),
                    os.path.basename(abs_path))
        if messagebox.askyesno(
                "Already running",
                f"{name} is already running. Launch another?",
                parent=self.root):
            return True
        self.log(f"Launch of '{name}' skipped: a copy is already running.")
        return False

    def launch_script(self, script_path):
        self.log(f"Launching: {os.path.basename(script_path)}")
        abs_path = os.path.abspath(script_path)
        if not os.path.exists(abs_path):
            self.log(f"ERROR: Script not found at {abs_path}")
            messagebox.showerror(
                "File Not Found",
                f"Script not found:\n\n{abs_path}")
            return
        if not self._confirm_second_copy(abs_path):
            return
        launch_args = (abs_path,)
        basename = os.path.basename(abs_path)
        if basename in ("VISA_Instrument_Scanner_GUI.py",
                        "Diagnostics_Full_System_GUI.py"):
            procs = getattr(self, 'launched_processes', [])
            alive_meas = []
            for p in procs:
                try:
                    alive = p.is_alive()
                except Exception:
                    alive = False
                if not alive:
                    continue
                p_path = str(getattr(p, 'pica_script_path', '')).replace('\\', '/')
                if '/utils/' not in p_path and '/PPMS/' not in p_path:
                    alive_meas.append(p)
            if alive_meas:
                if basename == "VISA_Instrument_Scanner_GUI.py":
                    proceed = messagebox.askyesno(
                        "Measurement in progress",
                        "A measurement launched from this window is still running.\n\n"
                        "Open VISA Instrument Scanner in standby mode (auto-scan disabled "
                        "so it will not probe the bus until you click Rescan)?",
                        icon='warning', default='no')
                    if not proceed:
                        self.log("VISA Instrument Scanner launch cancelled — measurement running.")
                        return
                launch_args = (abs_path, ["--measurement-active"])
        try:
            proc = _start_in_front(
                Process(target=run_script_process, args=launch_args))
            proc.pica_script_path = abs_path     # for the double-click guard
            self.launched_processes = getattr(self, 'launched_processes', [])
            self.launched_processes.append(proc)
            self.log(
                f"Successfully launched '{os.path.basename(script_path)}' in a new process.")
        except Exception as e:
            self.log(f"ERROR: Failed to launch script. Reason: {e}")
            messagebox.showerror(
                "Launch Error",
                f"An error occurred while launching the script:\n\n{e}")

    def run_gpib_test(self):
        if not PYVISA_AVAILABLE:
            self.log("ERROR: GPIB test failed, PyVISA is not available.")
            messagebox.showerror(
                "Dependency Missing",
                "The 'pyvisa' library is required.\n\nInstall via pip:\npip install pyvisa pyvisa-py")
            return
        abs_scanner = os.path.abspath(GPIB_SCANNER_PATH)
        if not self._confirm_second_copy(abs_scanner):
            return
        alive_meas = []
        for p in getattr(self, 'launched_processes', []):
            try:
                if not p.is_alive():
                    continue
            except Exception:
                continue
            p_path = str(getattr(p, 'pica_script_path', '')).replace('\\', '/')
            if '/utils/' not in p_path and '/PPMS/' not in p_path:
                alive_meas.append(p)
        if alive_meas:
            proceed = messagebox.askyesno(
                "Measurement in progress",
                "A measurement launched from this window is still running.\n\n"
                "Opening the GPIB / VISA Scanner can probe the GPIB bus and "
                "disturb a running measurement.\n\n"
                "Launch GPIB / VISA Scanner anyway?",
                icon='warning', default='no')
            if not proceed:
                self.log("GPIB / VISA Scanner launch cancelled — measurement running.")
                return
        proc = launch_gpib_scanner()
        if proc is not None:
            proc.pica_script_path = abs_scanner
            self.launched_processes = getattr(self, 'launched_processes', [])
            self.launched_processes.append(proc)

    def _auto_launch_gpib(self):
        """Automatically opens the VISA/GPIB Utils module shortly after startup."""
        self.log("Auto-launching VISA/GPIB Utils...")
        self.run_gpib_test()

    def _pre_cache_markdown_files(self):
        """
        Reads and parses key markdown/text files in the background.
        """
        files_to_cache = [
            (self.README_FILE, "README"),
            (self.UPDATES_FILE, "Change Log"),
            (self.LICENSE_FILE, "License")
        ]
        for file_path, name in files_to_cache:
            if file_path not in self._md_cache and os.path.exists(file_path):
                try:
                    with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                        content = f.read()
                    if file_path.lower().endswith('.md'):
                        self._md_cache[file_path] = content.split('\n')
                    else:
                        self._md_cache[file_path] = content.split(
                            '\n')  # Cache as list of lines
                    self.log(f"Pre-cached '{name}' for faster access.")
                except Exception as e:
                    self.log(f"Warning: Could not pre-cache '{name}'. {e}")

    def _get_file_content_for_display(self, file_path):
        abs_path = os.path.abspath(file_path)
        if not os.path.exists(abs_path):
            self.log(f"ERROR: File not found: {abs_path}")
            messagebox.showerror(
                "File Not Found",
                f"The specified file does not exist:\n\n{abs_path}")
            return None
        try:
            if file_path in self._md_cache:
                return self._md_cache[file_path]
            else:
                with open(abs_path, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                lines = self._parse_markdown(content)
                if file_path.lower().endswith('.md'):
                    self._md_cache[file_path] = lines
                return lines
        except Exception as e:
            messagebox.showerror(
                "Error Reading File",
                f"Could not read the file:\n\n{e}")
            return None

    def _create_display_window(self, title):
        win = Toplevel(self.root)
        win.title(title)
        win.geometry("800x600")
        win.configure(bg=self.CLR_BG_DARK)
        win.transient(self.root)
        win.grab_set()
        return win

    def _configure_text_area(self, win):
        text_area = scrolledtext.ScrolledText(
            win,
            wrap='word',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_TEXT,
            font=self.FONT_BASE,
            bd=0,
            padx=15,
            pady=10)
        text_area.tag_configure(
            "h1",
            font=(
                'Segoe UI',
                20,
                'bold'),
            foreground=self.CLR_ACCENT_GOLD,
            spacing3=15)
        text_area.tag_configure(
            "h3",
            font=(
                'Segoe UI',
                13,
                'bold'),
            foreground=self.CLR_TEXT,
            spacing3=10)
        text_area.tag_configure("p", spacing3=8)
        text_area.tag_configure(
            "list_l1",
            lmargin1=25,
            lmargin2=40,
            spacing3=4)
        text_area.tag_configure(
            "bold",
            font=(
                'Segoe UI',
                self.FONT_SIZE_BASE,
                'bold'))
        text_area.tag_configure(
            "hr",
            justify='center',
            spacing1=15,
            spacing3=15,
            foreground=self.CLR_FRAME_BG)
        return text_area

    def _render_markdown_content(self, text_area, lines):
        for line in lines:
            stripped = line.strip()
            if stripped.startswith('### '):
                text_area.insert('end', f"{stripped[4:]}\n", "h3")
            elif stripped.startswith('# '):
                text_area.insert('end', f"{stripped[2:]}\n", "h1")
            elif stripped.startswith('* '):
                line_content = stripped[2:]
                parts = re.split(r'(\*\*.*?\*\*)', line_content)
                text_area.insert('end', "• ", "list_l1")
                for part in parts:
                    if part.startswith('**') and part.endswith('**'):
                        text_area.insert('end', part[2:-2], ("list_l1", "bold"))
                    else:
                        text_area.insert('end', part, "list_l1")
                text_area.insert('end', '\n')
            elif stripped in ('---', '***', '___'):
                text_area.insert('end', f"{'-'*120}\n", "hr")
            else:
                parts = re.split(r'(\*\*.*?\*\*)', line)
                for part in parts:
                    if part.startswith('**') and part.endswith('**'):
                        text_area.insert('end', part[2:-2], ("p", "bold"))
                    else:
                        text_area.insert('end', part, "p")
                text_area.insert('end', '\n')


def main():
    """Initializes and runs the main application."""
    from pica.spawn_target import use_pica_icon, optimize_tk_responsiveness
    use_pica_icon()
    optimize_tk_responsiveness()
    root = tk.Tk()
    PICALauncherApp(root)
    root.mainloop()


if __name__ == '__main__':
    # This is ESSENTIAL for multiprocessing to work in a bundled executable
    multiprocessing.set_start_method('spawn', force=True)
    multiprocessing.freeze_support()

    main()