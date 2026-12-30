---
myst:
  html_meta:
    description: "Complete user manual for PICA v1.0.8 — installation, VISA/GPIB setup, safety, and every measurement module: ultra-low resistance (delta mode), I-V, high-resistance electrometry, pyroelectric current, dielectric spectroscopy, and temperature control."
    keywords: "PICA user manual, PyVISA setup, NI-VISA, delta mode, Keithley 6221 2182, Keithley 2400, Keithley 6517B electrometer, Keysight E4980A LCR, Lakeshore 350, Lakeshore 340, Cryo-con 34, Novocontrol Alpha-AN, GPIB, PPMS, pyroelectric measurement, dielectric spectroscopy, impedance spectroscopy, C-V measurement, resistivity measurement, I-V characterization, temperature control, laboratory automation, Python instrument control"
---

# PICA: Advanced High-Precision Transport Measurement Automation with Python

*Comprehensive Guide for Version 1.0.8*

---

:::{note}
**v1.0.8 is now live!** Novocontrol Alpha-AN C-V, calibration and temperature modules (experimental), a faster launcher and a smaller PyPI package (3.3 MB wheel, down from 9.9 MB). Install or upgrade via pip:

```bash
pip install --upgrade pica-suite
```
:::

---

## Table of Contents

1. [Overview](#1-overview)
2. [Design Philosophy & Architecture](#2-design-philosophy--architecture)
3. [Installation & Setup](#3-installation--setup)
   * [Try PICA Without Instruments](#35-try-pica-without-instruments)
4. [Safety Precautions](#4-safety-precautions)
5. [Core Utilities](#5-core-utilities)
   * [Launcher v2: Quick Select and Advanced Options](#55-launcher-v2-quick-select-and-advanced-options)
6. [Supported Measurement Modules](#6-supported-measurement-modules)
   * [Ultra Low Resistance Measurements](#61-ultra-low-resistance-measurements)
   * [General Transport (Standard I-V & R-T)](#62-general-transport-standard-i-v--r-t)
   * [High Precision Transport](#63-high-precision-transport-mid-resistance-range)
   * [Electrometry & High Resistance](#64-electrometry--high-resistance)
   * [Pyroelectric Current Measurements](#65-pyroelectric-current-measurements)
   * [High Voltage Poling](#66-high-voltage-poling)
   * [Dielectric Spectroscopy](#67-dielectric-spectroscopy)
   * [Broadband Dielectric Spectroscopy](#68-broadband-dielectric-spectroscopy)
   * [Standalone Temperature Utilities](#69-standalone-temperature-utilities)
   * [Bench Multimeter Logging (Keithley 197A)](#610-bench-multimeter-logging-keithley-197a)
   * [AC Transport (Keithley 6221 AC Current Source)](#611-ac-transport-keithley-6221-ac-current-source)
   * [Memristor Switching (Keithley 2400)](#612-memristor-switching-keithley-2400)
7. [Releases and Versions](#7-releases-and-versions)
8. [Common Issues & Troubleshooting](#8-common-issues--troubleshooting)
9. [Technical Reference](#9-technical-reference)
   * [Programmatic Surface](#95-programmatic-surface)
10. [Citation & Open Source](#10-citation--open-source)
   * [Preprint](#101-preprint)
11. [Future Development](#11-future-development)
12. [Adding a New Instrument](#12-adding-a-new-instrument)
13. [Authors & Acknowledgments](#13-authors--acknowledgments)
14. [License](#14-license)
15. [Appendix A: Project File Structure](#15-appendix-a-project-file-structure)

---

## 1. Overview

High-precision, low-noise transport measurements are essential for advancing research in spintronics and materials characterization. To enable such progress, highly precise and accurate automation software is required. PICA (Python-based Instrument Control and Automation) is a modular, open-source software suite designed to automate advanced transport measurements for electronic devices and material samples. It runs on a standard Windows laboratory PC, and its installation, tests and windows are also verified on Linux.
It provides an extensible, unified graphical user interface (GUI) for orchestrating high-precision instruments, specifically current source (DC/AC) units, nanovoltmeters, high resistance electrometers, impedance analysers, and temperature controllers. Built on the robust Python scientific ecosystem, PICA leverages community standard libraries as an alternative to licensed commercial software for instrument control.
The launcher starts each measurement module in its own process, so a hung instrument cannot freeze the launcher or the other modules, and most modules acquire data in a worker thread so their windows stay responsive. It performs automated protocols, including temperature-dependent wide range resistance measurement (10<sup>-8</sup> - 10<sup>16</sup> Ω, the combined specified range of the Keithley 6221/2182 delta system and the 6517B electrometer), current voltage (I-V) characterisation, capacitance/dielectric constant characterisation, and pyroelectric current measurement. Temperature is controlled or logged through a Lakeshore 350/340 or Cryo-con 34, and measurements can run inside a cryostat such as a PPMS, which sets the temperature and field while PICA reads the probe thermometer, without rewiring the setup between protocols.

## 2. Design Philosophy & Architecture

PICA was constructed on a core philosophy of **robustness, modularity, and accessibility**, prioritizing open standards over proprietary "black box" solutions.

### 2.1 The Choice of Python
Python was selected as the foundational language for PICA due to its ubiquity in the scientific community:
* **Scientific Ecosystem:** Libraries like `NumPy` (array operations), `Pandas` (used by the legacy CLI scripts), and `Matplotlib` (publication-quality plotting) create a seamless workflow from acquisition to analysis.
* **PyVISA Integration:** The [`PyVISA`](https://github.com/pyvisa/pyvisa) library provides platform-independent wrappers for VISA drivers, allowing communication via simple, readable commands (e.g., ``instrument.query('*IDN?')``) rather than complex low-level protocols.
* **Portability:** Python and PyVISA are available on Windows, Linux and macOS. PICA is validated with real instruments on Windows. On Linux, installation, tests and GUIs are verified, but measurements against real instruments are not yet (see [Installing on Linux](#installing-on-linux)).

### 2.2 The Case for GUIs
While early automation scripts often rely on Command Line Interfaces (CLIs), the final PICA suite prioritizes full-featured GUIs built with `Tkinter`. This strategic decision was guided by:
* **Error Prevention:** GUIs employ input validation and dropdown menus to restrict parameters to safe/logical ranges, preventing the "invalid command" errors common in CLI environments.
* **Real-Time Feedback:** Embedded `Matplotlib` plots provide immediate visualization of incoming data. This allows researchers to spot physical anomalies, noise, or connection issues instantly, potentially saving hours of wasted experimental time.
* **Workflow Visualization:** A visual interface helps new users and students mentally map the experimental workflow, reducing the learning curve.

### 2.3 Operational Transparency (No "Black Box")
To foster trust and reproducibility, PICA rejects the opaque nature of proprietary software. Every measurement module has an **Embedded Console Log**:
* **Status Streaming:** Displays a real-time stream of operations, such as "Ramping temperature to 300 K" or "Connecting to GPIB0::4::INSTR".
* **Immediate Diagnostics:** Instantly reports VISA timeouts or command errors, providing exact context for hardware failures rather than generic error codes.

### 2.4 Architecture: Process Isolation
The launcher starts every program in its own process with Python's `multiprocessing` library.
* **Launcher:** Lists the programs, scans the bus and shows instrument status.
* **Each measurement program:** Runs in a **separate process**, with its own window, plots and instrument connections.
If a measurement program hangs on a hardware timeout or crashes, the launcher and the other open programs keep running, and the hung program can be closed on its own.

### 2.5 Self-Contained and Modular Programs
In PICA, each program is designed to be self-contained. This architectural choice reduces dependency chains and mitigates the excessive abstraction layers that can make other projects difficult to understand or modify. Each program (i.e., each Python file or module) can operate independently, thereby facilitating debugging and maintenance.

This approach, however, leads to a considerable degree of code repetition because there are relatively few abstractions. Nevertheless, this trade-off can be advantageous in experimental environments, where the primary objectives are comprehensibility, maintainability, usability, and stability over extended periods, rather than strict adherence to principles of code elegance or minimal redundancy. In such contexts, scripts may remain functional without requiring updates for many years.

## 3. Installation & Setup

### 3.1 System Prerequisites

#### System Requirements & Compatibility

**Platforms:**
- **Windows 10 / 11 (x86_64):** fully supported, and used daily in the lab with real instruments.
- **Linux:** installation, tests and GUIs verified, but measurements against real instruments not yet verified. See [Installing on Linux](#installing-on-linux).
- **macOS:** not tested.

:::{note}
The 32-bit Novocontrol Alpha-AN frequency scan and the 32-bit GPIB scanner call Windows' `gpib-32.dll` directly, so they run on Windows only.
:::

#### Software Dependencies
1.  **Python 3.10 to 3.14** (all tested).
2.  **Dependencies:** installed automatically by `pip install pica-suite` (NumPy, pandas, Matplotlib, PyVISA, PyVISA-py, PyMeasure, Pillow, psutil, zeroconf).

:::{warning}
**A VISA Backend is Required:** [`PyVISA`](https://github.com/pyvisa/pyvisa) is a Python wrapper, not a driver. For PICA to communicate with hardware, you **must** install a VISA backend on your system first. If you attempt to run the software on a clean machine without a VISA implementation, it will fail to find the instruments. This is the most common failure point for new instrument control setups.

Choose one of the following:
- **NI-VISA:** The industry standard from National Instruments. Download and install it from the [NI website](https://www.ni.com/en/support/downloads/drivers/download.ni-visa.html#575764).
- **PyVISA-py:** A backend written in pure Python. It can be used as a fallback but may have limitations compared to vendor-specific drivers like NI-VISA. For `pyvisa-py` to discover all resources and avoid warnings (e.g., for TCPIP or HiSLIP instruments), `psutil` and `zeroconf` might be needed. These packages are already included in PICA's dependencies (`requirements.txt`). Note that for direct GPIB communication via `pyvisa-py`, a separate GPIB library (e.g., from your GPIB adapter vendor) might still be required. [PyVISA-py GitHub](https://github.com/pyvisa/pyvisa-py)

**Before proceeding, verify your VISA installation.** For more details and troubleshooting, refer to the "[Common Issues & Troubleshooting](#8-common-issues--troubleshooting)" section.
:::

### 3.2 Getting Started

PICA is structured as a standard Python package. The steps below are for Windows, the platform PICA is validated on in the lab. For Linux, see [Installing on Linux](#installing-on-linux).

**Option A: install from PyPI (recommended)**

```bash
pip install pica-suite
```

To upgrade an existing installation, run `pip install --upgrade pica-suite`.

> **conda-forge (coming soon).** PICA has been submitted to conda-forge ([review in progress](https://github.com/conda-forge/staged-recipes/pull/35555)). It cannot be installed with conda yet; use pip above until then. Once it is available:
> ```bash
> conda install -c conda-forge pica-suite
> ```
> conda installs PICA and its Python dependencies only. The VISA driver (NI-VISA or Keysight IO Libraries) is installed separately, as with pip. The conda package needs Python 3.11 or newer (conda-forge's minimum); on Python 3.10, install with pip.

**Option B: install from source**

1.  **Clone the Repository**
    ```bash
    git clone https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation.git
    cd PICA-Python-Instrument-Control-and-Automation
    ```

2.  **Create Virtual Environment & Install**
    ```bash
    # Create and activate a virtual environment
    python -m venv venv
    venv\Scripts\activate
    
    # Install the package and its dependencies
    pip install .
    ```

    To update PICA to the latest version, run the following command in the project directory:
    ```bash
    pip install --upgrade .
    ```
    If you are already in your virtual environment and want to force Python to reinstall the package (overwriting the old one), run this in your root project folder:
    ```bash
    pip install --force-reinstall .
    ```

    *Note: Ensure you have the NI-VISA drivers installed on your host machine to allow [`PyVISA`](https://github.com/pyvisa/pyvisa) to communicate with the hardware.*

#### Installing on Linux

:::{warning}
**Talking to real instruments from Linux has not been verified yet.** Installation, the full test suite and the GUI windows have been checked on Linux, but no measurement has yet been run against real hardware from a Linux machine. Lab use so far has been on Windows. If something does not work, please [open a Linux issue](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/issues/new?template=linux_report.md) with your distribution, your VISA backend and the instrument model.
:::

**What has been checked:**

| Check | Ubuntu 24.04, CI on every code push (full suite on Python 3.10, GUI smoke test on 3.13) | Ubuntu 26.04, Python 3.14 (manual) |
|---|---|---|
| `pip install` | Yes | Yes |
| Test suite (mocked instruments) | Yes | Yes |
| Programs in the launcher, plus both launchers, open | Yes, real Tk windows under xvfb (`tests/test_gui_windows_open_for_real.py`); all except the 32-bit Alpha-AN scan, see below | Yes, same exception |
| Measurement against real instruments | No, not yet verified | No, not yet verified |

**1. Install the system packages.** Tkinter and the emoji font are usually not part of a minimal install. Without the font, the icons on buttons show as empty boxes.

```bash
# Debian / Ubuntu
sudo apt install python3-venv python3-tk fonts-noto-color-emoji

# Fedora
sudo dnf install python3-tkinter google-noto-color-emoji-fonts

# Arch
sudo pacman -S tk noto-fonts-emoji
```

**2. Create a virtual environment and install PICA.**

```bash
python3 -m venv ~/pica-venv
source ~/pica-venv/bin/activate
pip install pica-suite
```

**3. Set up a VISA backend.** On Linux, PICA uses the pure-Python [`pyvisa-py`](https://github.com/pyvisa/pyvisa-py) backend, which `pip install pica-suite` installs for you. Each kind of connection needs one extra piece:

| Connection | What you need |
|---|---|
| Ethernet (LAN / VXI-11 / raw socket) | Nothing extra |
| Serial (RS-232 / USB-serial adapter) | Nothing extra (`pyserial` is installed with PICA, via PyMeasure) |
| USB (USB-TMC instruments) | `pip install pyusb`, plus a udev rule giving your user access to the device ([pyvisa-py docs](https://pyvisa.readthedocs.io/projects/pyvisa-py/en/latest/)) |
| GPIB card | The [linux-gpib](https://linux-gpib.sourceforge.io/) kernel driver for your card, then `pip install "pica-suite[gpib]"` |

NI-VISA also exists for Linux, but only for a few distributions. See [NI's Linux support page](https://www.ni.com/en/support/documentation/compatibility/21/ni-hardware-and-operating-system-compatibility.html).

To use serial ports, your user must be in the `dialout` group. Log out and back in after running this:

```bash
sudo usermod -aG dialout $USER
```

Check that the backend sees your instruments:

```bash
pyvisa-info
python -c "import pyvisa; print(pyvisa.ResourceManager('@py').list_resources())"
```

**4. Run PICA.** Start it the same way as on Windows (see [Running the Software](#33-running-the-software)):

```bash
pica-gui
```

**Differences from Windows:**
- **Sleep during overnight runs.** On Windows, the long unattended programs (the E4980A temperature, frequency and PPMS scans, the Alpha-AN temperature and temperature-step frequency scans, the Cryo-con 34 R-T modules and the pressure logger) stop the PC from sleeping during a run; other modules do not. On Linux none can, so block sleep yourself, for example by launching PICA through `systemd-inhibit`:
  ```bash
  systemd-inhibit --what=idle:sleep --why="PICA measurement" pica-gui
  ```
- **Alert sounds.** Most modules fall back to the system bell on Linux for the end-of-run and alarm beeps, and it may be muted. The three Keithley 2400 memristor modules beep only on Windows and are silent on Linux. The on-screen banners and logs still appear.
- **Different fonts.** Linux draws the windows with its default fonts, usually DejaVu. The layout is the same, but the text is slightly wider.
- **Windows-only modules.** The **32-bit** Novocontrol Alpha-AN frequency scan and the **32-bit GPIB scanner** call Windows' `gpib-32.dll` directly, so they will not work on Linux. The 32-bit Alpha-AN scan does not open its window: it shows a "No GPIB driver" error and exits. The 32-bit GPIB scanner opens but reports that the driver is Windows-only. The regular Alpha-AN module goes through VISA and is not affected.


### 3.3 Running the Software

1.  **Graphical Launcher (Recommended)**
    The central dashboard for accessing all modules, the plotter, and the scanner.
    ```bash
    pica-gui
    ```

    It opens on **Advanced Options**, the full card grid: every module PICA
    ships, grouped by measurement range and instrument, with the
    **Instrument Status** window beside it. Closing Advanced Options quits
    PICA. Each module can be launched directly from its card, and for
    developer convenience each card has a folder button in its top-right
    corner, a shortcut to the module's Python scripts for rapid
    modifications. The **Home** button (house icon, top right of the window)
    brings up **Quick Select**, the guided route. From a source checkout,
    `python run_pica.py` does the same as `pica-gui`. See
    [Launcher v2](#55-launcher-v2-quick-select-and-advanced-options).

    > You can also run any of the individual GUI measurement modules independently. This is useful for quickly accessing a specific measurement without opening the main launcher. To do this, simply run the Python script for the desired module.
    > For example:
    > ```bash
    > python -m pica.keithley.k6517b.High_Resistance.IV_K6517B_GUI
    > ```

2.  **Opening on Quick Select**
    **Quick Select** is three dropdowns (category, module, protocol) that
    narrow a measurement down in plain language. It leaves some modules out
    (the Lakeshore 340 variants and most Cryo-con 34 ones, the temperature
    utilities, the bench multimeter, the pressure log, the function
    generator, the Keithley 2400 memristor modules and the diagnostic tools);
    Advanced Options lists them all. To open the launcher on Quick Select
    instead of Advanced Options:
    ```bash
    python -m pica.main_v2
    ```
    This works after `pip install pica-suite`. From a source checkout,
    `python run_pica_v2.py` does the same.
    The classic launcher is outdated and kept as the legacy launcher page:
    View > Legacy Launcher (v1, outdated), or `python tools/legacy_stuff/run_pica_legacy.py`.

3.  **Command Line Interface (CLI)**
    For headless operation, without the GUI.
    ```bash
    pica-cli
    ```

:::{important}
**Template Scripts:** The instrument control modules (CLIs) provided are designed as **template scripts**. Users are expected to edit these scripts to adapt them to their specific experimental requirements and custom workflows. They are also excellent for developing **custom measurement protocols, sequences, and for learning instrument automation**. These scripts are typically named with an 'Instrument_Control' suffix to denote their programmatic nature. This approach ensures maximum flexibility and customization for advanced research applications.
:::

:::{note}
**Legacy CLI Notice:** The PICA CLI (`pica-cli`) is retained to support legacy headless workflows. While fully functional for specific protocols, this interface is **less frequently maintained** and may not support recent features available in the GUI.

We **strongly recommend** new users utilize the PICA GUI for the most complete and supported experience.
:::

### 3.4 Development Dependencies for Testing (Optional)

This section is for working on PICA itself or running its test suite. Lab users who only run measurements do not need it. You need Python 3.10 or newer; the lab PCs run 3.10, so code must stay 3.10-compatible. No instruments and no VISA backend (NI-VISA) are needed: every instrument is mocked in the tests.

**1. Get the source and make a virtual environment.** On Windows, clone into a short folder path (for example `C:\dev`), since some file paths in the repository are long. Use a fresh environment: do not also `pip install pica-suite` into it, because the two installs replace each other.

```bash
git clone https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation.git
cd PICA-Python-Instrument-Control-and-Automation
python -m venv venv
```

Then activate it. Use the line for your shell:

```text
venv\Scripts\activate.bat            (Windows Command Prompt)
venv\Scripts\Activate.ps1            (Windows PowerShell; if scripts are blocked, first run
                                      Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass)
source venv/Scripts/activate         (Git Bash)
source venv/bin/activate             (Linux)
```

On Linux, first install the system packages from step 1 of [Installing on Linux](#installing-on-linux) (Tk is needed even for the tests), and use `python3 -m venv venv` in place of `python -m venv venv`. macOS is not tested.

**2. Install PICA in editable mode with the development tools.** Edits to the source then take effect without reinstalling:

```bash
pip install -e .
pip install -r requirements-dev.txt
```

**3. Run the test suite.**

```bash
python -B -m pytest -p no:cacheprovider
```

To see statement and branch coverage as well (without `PICA_REAL_WINDOWS=1`, real-window tests are skipped so the local total reads lower than CI; on Windows you can include them quietly via `python tools/run_tests_hidden.py -- --cov=pica --cov-report=term-missing`):

```bash
python -B -m pytest --cov=pica --cov-report=term-missing -p no:cacheprovider
```

The full suite takes a few minutes. It usually ends without a "N passed" line, so read the exit code instead: 0 means no test failed (skips are expected). Tests that open real windows are skipped unless `PICA_REAL_WINDOWS` is set to `1`. Expect many PICA windows to flash open and shut while they run:

```powershell
# Windows PowerShell (the variable stays set for this terminal session)
$env:PICA_REAL_WINDOWS = "1"; python -B -m pytest -p no:cacheprovider
```

```bash
# Linux or Git Bash
PICA_REAL_WINDOWS=1 python -B -m pytest -p no:cacheprovider
# Linux without a display, as in CI
PICA_REAL_WINDOWS=1 xvfb-run --auto-servernum python -B -m pytest -p no:cacheprovider
```

On Windows, `tools/run_tests_hidden.py` runs the suite with `PICA_REAL_WINDOWS=1` on an invisible desktop, so the windows never appear on screen. The output goes to a log file in your temp folder (the path is printed), and a test stuck for more than 5 minutes dumps its stack into that log. Anything after the options is passed to pytest. On other systems it simply runs pytest. Beeps are not silenced.

```bash
python tools/run_tests_hidden.py                 # whole suite
python tools/run_tests_hidden.py tests/test_x.py -k name
python tools/run_tests_hidden.py --log my.log -- -x
```

To run one module's tests on their own (most test files also run as plain Python):

```bash
python -B -m pytest -p no:cacheprovider tests/test_iv_k2400_run_path.py
python -B tests/test_iv_k2400_run_path.py
```

**4. Check style before a pull request.** CI runs `flake8` on pushes and pull requests to `main`. This is the check that fails the build (syntax errors and undefined names); `--extend-exclude` keeps a virtual environment inside the checkout out of the scan:

```bash
flake8 . --extend-exclude venv,.venv --count --select=E9,F63,F7,F82 --show-source --statistics
```

**5. Build this manual locally (optional).** The documentation site is built with Sphinx from the `docs/` folder:

```bash
pip install -r docs/requirements.txt
sphinx-build -b html docs docs/_build/html
```

Then open `docs/_build/html/index.html` in a browser.

Branch naming, the pull-request checklist and how to add a new instrument module are in [CONTRIBUTING.md](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/CONTRIBUTING.md).

### 3.5 Try PICA Without Instruments

You can look around PICA without any instruments connected, on Windows or Linux. This walk-through takes about 15 minutes.

**1. Install and open the launcher.**

```bash
pip install pica-suite
pica-gui
```

The launcher opens on **Advanced Options**, which lists every measurement module grouped by instrument. The **Home** button (top right) brings up **Quick Select**, where you choose a measurement in three steps (category, module, protocol).

**2. Open a measurement module.** Click any module on a card, for example **K2400 I-V**. The module opens in its own window and shows its settings form, live plot area and console. Fill in the form to see what a run asks for. Starting a run needs a connected instrument, so stop at the form.

**3. Look for instruments.** Open the **VISA/GPIB scanner** from the launcher's top-right toolbar. With nothing connected it finds no instruments; on a lab PC it lists every instrument on the bus.

**4. Plot a real data file.** Open the **Plotter Utility** from the same toolbar and add [`examples/Low_R_Test_10ohm_20251218_163101_IV.dat`](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/examples/Low_R_Test_10ohm_20251218_163101_IV.dat), an I-V sweep of a 10 Ω test resistor recorded with the Keithley 6221/2182A module. Choose `Set Current (A)` for X and `Measured Voltage (V)` or `Resistance (Ohm)` for Y. The [Data File Format](#94-data-file-format) section explains the file layout.

**5. Try the PID simulator.** The temperature modules hold setpoints with a PID loop. The simulator shows how the PID settings change the approach to a setpoint on CCR and LN2 probes:

```bash
python -m pica.utils.PID_Simulator_GUI
```

**6. Run the test suite.** The tests drive the real module code against mocked instruments. They need a copy of the source, installed in a fresh virtual environment (not the one from step 1, because the PyPI install and the source install replace each other; see [section 3.4](#34-development-dependencies-for-testing-optional)):

```bash
git clone https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation.git
cd PICA-Python-Instrument-Control-and-Automation
pip install -e .
pip install -r requirements-dev.txt
python -B -m pytest -p no:cacheprovider
```

## 4. Safety Precautions

:::{warning}
**Safety Instructions:** Always switch off the instrument and verify that the output current, voltage, and any other relevant parameters are set to zero before modifying the connections to the Device Under Test (DUT). Failure to follow appropriate safety procedures may result in electric shock or other hazards. Adopt a safety-first approach at all times, and ensure that all instrument parameters remain within the specified safe operating limits defined either by the instrument manufacturer or by your measurement setup.
:::

## 5. Core Utilities

### 5.1 VISA Instrument Scanner

*File Reference: `pica/utils/VISA_Instrument_Scanner_GUI.py` (live-streaming) and `pica/utils/GPIB_Instrument_Scanner_GUI.py` (classic)*

Reachable from the launcher's toolbar and Tools menu and from the modules, this utility scans for connected hardware. It uses `ResourceManager.list_resources()` to find devices and sends a standard `*IDN?` query to verify communication. This allows users to verify their hardware configuration before starting any experiment. The VISA scanner also includes an address guide (a reference table kept in the script, which a lab can edit to match its rack).

The launcher (`pica-gui`) does not open it at startup: its own Instrument Status window already scans the bus, and a second process scanning at the same time is avoided. Advanced Options opened from Quick Select does open it about 1.5 s later, once the launcher's own scan has finished (§5.5). The outdated classic launcher (`python tools/legacy_stuff/run_pica_legacy.py`) still opens it about half a second after startup. Checking the bus first is motivated by the fact that initiating a measurement without first verifying the instrument connection is highly likely to fail and may result in non-informative error messages, such as a VISA connection timeout.

:::{figure} Images/screenshots/01_GPIB_Scanner.png
:alt: GPIB Scanner
:width: 300px
:align: center

The PICA Instrument Scanner utility, which automatically detects and identifies connected instruments.
:::

### 5.2 PICA Plotter Utility

*File Reference: `pica/utils/PlotterUtil_GUI.py`*

A standalone, multiprocessing-enabled tool for detailed data analysis. Unlike the minimalist embedded plots in the measurement modules, this utility allows:

  * **Comparative Analysis:** Overlaying multiple `.csv` or `.dat` files.
  * **Live Updates:** Monitoring active experiments by auto-refreshing data from disk.
  * **Flexible Axis Control:** Toggling linear/log scales to analyze data spanning orders of magnitude.
  * **Comment lines:** the number of comment lines at the top of a file is detected on load and shown in the *Comment lines at top* box; change it to re-read that file, or press **Auto** to go back to the detected count.
  * **Any common encoding:** UTF-8, files re-saved from Excel (UTF-8 with BOM, UTF-16) and Windows-native exports such as WinDETA's (cp1252) load as they are.
  * **Drop points** *(v2.2)*: type data rows of the active file (e.g. `5, 12, 40-45`; data row 1 is the first row below the column names) and press **Drop** to leave them out of the plot; **Restore** puts rows back and **Clear** restores all. The file itself is never changed. Saving a figure with points dropped also writes `<figure>_dropped_rows.txt` beside it, listing what was left out.

:::{figure} Images/screenshots/02_Plotter_Utility.png
:alt: Plotter Utility
:width: 600px
:align: center

The PICA Plotter Utility, a tool for data visualization and comparative analysis of multiple datasets including live plotting.
:::

#### 5.2.1 Data Stitching Tool

*File Reference: `pica/utils/Data_Stitching_GUI.py`* (Tools menu, experimental)

Merges columns from several files on a common key column (time, temperature, ...). The first file supplies the output rows. Matching is Exact, Tolerance (nearest key within +/- a tolerance; rows outside it stay empty) or, opt-in, Interpolation (linear, inside the measured range only, every value flagged). Source files are opened read-only, the output always goes to a new file, and every copied value is re-read and checked against its source. A report is saved next to the output.

### 5.3 Embedded Document Viewer

To ensure the software is self-contained (useful for offline lab computers), PICA includes an in-app viewer for project documentation: this User Manual, the README, the Change Log and the License.

### 5.4 Measurement Module Interface

Each measurement module is a single window with two panels, the control panel on the left and the plot panel on the right, separated by a draggable divider. Upon launching a measurement module, it is recommended to first widen the control panel, as it is required for configuring all experimental parameters. Typical settings include specifying the sample file name, selecting the file storage location, choosing the instrument address via a selection box, and defining voltage and temperature step sizes, delays, and other experimental parameters.

The control panel also contains a console located below the parameter settings. This console can be scrolled and provides a continuous, time-stamped log of the module's readings, status and errors; the instrument commands themselves can be read in the module's single source file. The right-hand plot panel is a simplified plotting interface that can display one to four plots, depending on the specific module. The plots are updated in real time, and some modules allow switching the axes to a logarithmic scale to improve data visualization. The plotting interface is intentionally kept minimalistic, with limited functionality, to reduce unnecessary user interaction with the measurement setup and to keep the measurement program simple by omitting nonessential features.

At the right end of the header bar, at the top of the window, two icon buttons open the [VISA Instrument Scanner](#51-visa-instrument-scanner) (📟) and the [PICA Plotter Utility](#52-pica-plotter-utility) (📈). Nearly every measurement module carries them (the Voltage Polling module has the scanner only), so rapid testing and diagnostics are one click away. The VISA/GPIB scanner allows the user to quickly verify whether instruments are properly connected and recognized by the system, while the plotter utility offers additional plotting capabilities beyond those available in the default plot window.


### 5.5 Launcher v2: Quick Select and Advanced Options

*File Reference: `pica/main_v2.py` (run with `pica-gui`, or `python run_pica.py` from a source checkout, to open on Advanced Options; `python -m pica.main_v2` or `python run_pica_v2.py` to open on Quick Select)*

Launcher v2 is PICA's launcher (`pica-gui`). It replaces the classic
launcher (`pica/main.py`), which is outdated and kept as the legacy launcher
page (View > Legacy Launcher (v1, outdated), or
`python tools/legacy_stuff/run_pica_legacy.py`). It exists because PICA has two kinds
of user who want opposite things from it: someone meeting the instrument rack
for the first time wants to be asked what they are measuring, and someone who
runs the rack every day wants every module on one screen. v2 gives each a
window of its own.

**Quick Select (the main screen).** Three dropdowns, answered in the order a
person naturally thinks about a measurement:

1. **Category** — *DC Resistance*, *AC Resistance*, *Impedance Spectroscopy*
   or *Pyroelectric*.
2. **Module** — the resistance range or the measurement style. Under DC
   Resistance: *Delta Mode* (10 nΩ – 100 MΩ, RS-232 linked), *Ultra-Low
   Resistance* (~1 µΩ – 100 MΩ, separate GPIB), *Resistance, High
   Precision* (1 µΩ – 100 MΩ), *Normal Resistance* (100 µΩ – 200 MΩ) and
   *High Resistance* (1 Ω – 10 PΩ). All of these ranges are approximate.
3. **Protocol** — the individual measurement, e.g. an I–V sweep, an R vs. T
   where PICA drives the temperature, or an R vs. T where PICA only reads it.

Each choice also narrows the instrument list shown on the status strip, with
each instrument's own light: picking a category shows everything its modules can
use, picking a module shows that module's hardware, and picking a protocol
shows only what that script talks to — an I–V sweep drops the temperature
controller entirely, and a T Sensing (Cryocon 34) protocol drops the Lakeshore.
"Do I have the hardware for this, and is it switched on?" is therefore
answered where the choice is being made.

Each choice writes a short description of itself into the panel below, so all
three levels — what the measurement is, what range it covers, what the
protocol does — are on screen at once before anything is launched. The
descriptions name every instrument in full ("Keithley 2400", not "K2400"),
since this screen is the one place in PICA that assumes no prior familiarity
with the rack. The protocol block ends with a *You enter* line listing the
fields that program's form will ask for — the same list the hover card and
the Ctrl+F search show, from the same entry in `pica/module_info.py`.

The **Cryo-con 34** appears in Quick Select under the LCR meter, the
Alpha-AN, the electrometer and the two AC benches (lock-in and DMM), where its protocols sit
next to the Lakeshore 350 ones. The delta-mode and Keithley 2400 modules are
Lakeshore 350 only here; their Cryo-con twins still exist and are in Advanced
Options.

**Recently used (left rail of the main window).** The last programs launched
on this PC, newest first, each with its role tag and the same **▶** button
Advanced Options uses: one click opens it again. Clicking the *name* instead
fills the three Quick Select dropdowns with it (when the rig in use lists it),
so its description can be read before launching. The rail shows as many as
fit whole (two or three on a 1080p screen); **clear** empties the list. The
list is kept in `pica/local_data/recent_modules.json` — a per-PC folder that
is never committed. Deleting the file (or the folder) only empties the list;
a missing, corrupt or read-only file never stops the launcher or a launch.

**Launching a module twice.** If a module this launcher started is still
running and its Launch button is clicked again, the launcher asks
*"<module> is already running. Launch another?"*; **Yes** always launches.
There is no prompt once the earlier window is closed, for a different module,
or for a copy started outside the launcher.

A newly launched module window opens in front of the launcher.

> **Two shortcuts find any program.** **`Ctrl+Shift+A`** opens **Advanced
> Options**: every module PICA ships, nothing filtered. **`Ctrl+F`** opens
> **Search**: a fuzzy search over every program PICA can start, by name,
> instrument or input field. Both are described below.

**Advanced Options (`Ctrl+Shift+A`, or the View menu).** Every module PICA
ships, grouped by measurement range and instrument, with the folder shortcut
on each card. Nothing here is range-limited — this is the expert route, and
the one to use for the temperature utilities, the bench multimeter, the
pressure log, the function generator and the memristor modules, which Quick
Select does not list. Each measurement is **one row**, however many editions
it comes in: "R vs. T" carries a **Reads T only** tag (the controller is only
read; the heater is left alone) with **▶ LS350 / ▶ LS340 / ▶ CC34** buttons,
and a **Controls T** tag (the program drives the heater) with its own
buttons; **Master** marks the PPMS master sequences, and **CCR** the
closed-cycle programs that drive the Lakeshore 350 and 340 together — they
sit in the row of their measurement with **▶ Heating ↑** / **▶ Passive**
buttons (Delta Mode R vs. T; the K2400, K2400 + 2182 and K6517B R vs. T
rows; Dielectric Temp. Scan for the E4980A and Alpha-AN; CCR Heating under
Temperature Ramp, the CCR passive monitor under Temperature Monitor; *Passive* means no heater, so it logs a cooldown or a natural warm-up). Every button opens its
program on **one click** — its text names the controller it opens with, or
says **▶ Open** when there is none to choose. Above the grid:

- **Filter** box: type any part of a name, an instrument or a controller.
  Spelling slips are forgiven ("dielectic"), lab shorthand works ("lcr",
  "k2400rt", "ls340", "ccr cooling"). The window **jumps to the best match**
  and fills its button; **Enter** opens it, **↓ / ↑** step to the next match
  (switching the category page when it lies on another), **Esc** clears.
- **I want to measure**: Resistance, Dielectric, Pyroelectric, Temperature
  only, Logging & sources, Diagnostics — each chip shows how many programs a
  click would leave.
- **Rig**: CCR, MFP / PPMS or LN2 probe. It starts on the System Under Use
  chosen in Quick Select (with its controller) and follows it; programs that
  cannot run on that rig are dimmed, by the same rules Quick Select uses.
  Click the chosen rig again to see every rig.
- **Controller / Temperature / Hide experimental** chips narrow further;
  **Clear all** resets everything.

Filters *dim* what does not match rather than hide it, and the
**Categories** sidebar counts what is left; a click on a category jumps to
it. **View** switches between **All at once**
(the cards, in up to four columns on a wide screen), **By category** (one
category as wide rows) and **Grid** (measurements down, role and controller
across, so a missing edition shows as a gap). The bottom strip is the compact
one, with the Instrument Status button in place of the chips. A **Home** button (house icon, beside the scanner
and plotter icons in its top-right corner) brings the Quick Select window to
the front. `pica-gui` and `python run_pica.py` open the launcher as this
window alone: Quick Select stays hidden until Home brings it up, closing
Advanced Options quits PICA, and the standalone scanner is not opened.

**Hover cards (Advanced Options).** Rest the pointer on any ▶ button or row name for
about a second and a card opens beside it. It is headed by the program's
full name, instruments first (*Keithley 2400 + 2182 — R vs. T (T Control,
L350)*), and has four lines: what the program
*measures* (the quantity, and whether the module drives the temperature or
only reads it), the *instruments* it opens, written out in full, the *input
fields* its form asks for (sample name, start and end temperature, ramp rate,
source current, compliance, VISA addresses and so on), and the *script* it
runs. A
note is added where one warning matters before launch — experimental, writes
no data file, needs a reference cable. Move the pointer away and the card
closes; click the row to launch. The text is kept in `pica/module_info.py`,
one entry per launchable program, so a new module is described by adding one
entry there.

**Search (`Ctrl+F`, or View → Search Modules…).** Press `Ctrl+F` in the main
window or in Advanced Options and a search box opens in the middle of that
window (from any other PICA window it opens over the main window). Type a few
letters and the matches appear under the box, best match first, each by its
full name — instruments first, so *Keithley 2400 — I-V Sweep* and *Keithley
6517B — I-V Sweep* are never confused — with the card of the highlighted
match beside the list. `↑` `↓` move through the list, `Enter` launches, `Esc`
or a click outside closes it and puts you back where you were; what you typed
is kept for the next `Ctrl+F`. Every program PICA can start is searchable:
all the measurement modules, the five diagnostic tools and every PICA Util.
The search is fuzzy and looks at everything: full names, categories,
instrument names, the Quick Select descriptions and the fields each program
asks for. So
`k2400 rt` finds the Keithley 2400 R vs. T modules, `butterfly` finds C-V,
`cc34` or `cryocon` the Cryo-con editions, `safety cutoff` every module with
that field, and a misspelt `resistence` still finds the resistance modules.
The rack's shorthand is understood (`lcr`, `iv`, `rt`, `l340`, `lockin`,
`passive`), and the PICA Utils — plotters, scanners, SCPI console,
calculators — are in the list as well. Each module row also includes a
**Folder** button to open its directory.

**Relaunch PICA** (toolbar and File menu) restarts the launcher and is blocked
while measurement windows are open.

**Console.** Everything the launcher does is logged, whether or not anything
is showing it. Quick Select keeps it behind the **Console** button on the
strip, which opens it in a window of its own; Advanced Options carries a
three-line console inside its strip. A console opened after the fact still shows the lines
written at startup, and every open view updates together.

**View menu.** Every window the launcher can show is in one place: Main
Window, Advanced Options (`Ctrl+Shift+A`), Search Modules (`Ctrl+F`) and
Console, followed by the two other ways into PICA, the text-menu **PICA CLI**
(opened in a terminal window) and the **Legacy Launcher (v1, outdated)**,
the classic launcher (also `python tools/legacy_stuff/run_pica_legacy.py`).

**PICA Utils (`Ctrl+U`, or Tools → PICA Utils…).** Every standalone utility
in one window, grouped as Plotting, PPMS Utilities, Communication and
Calculators. A second `Ctrl+U` brings the open window forward; Esc closes it.
**Quick Calc** is a worksheet: each line is typeset as it is typed (fractions
stacked, powers raised, roots under a radical) with its value on the right, as
an exact fraction where it is one. A line can name a value (`R = 4.7e3`) or a
function (`f(x) = x^2 + 1`) for the lines below, and `ans` is the line above.
`^` is a power; `2pi`, `3(x+1)` and `I R` multiply; RAD / DEG sets the
trigonometry.

**Pressure gauge.** The Pfeiffer TPG 361 address is set from the
**Gauge Address Setup** row on the Vacuum Gauge Logging card in Advanced
Options, or by searching for `pressure`. It is not in the Tools menu.

**Help menu.** User Manual, README, Change Log and License open in a viewer
inside the launcher (with **Open on GitHub** as a fallback). **About PICA**
lists the PICA release, launcher version and environment as selectable text
with a **Copy Info** button for bug reports; **Cite PICA** shows the Zenodo
software citation in **APA**, **BibTeX**, and **Methods** tabs with one-click
copy, **Save .bib…**, and a **DOI** bar (with an optional switch to the OSF
preprint record).

**Status strip.** Both windows carry a band along their bottom edge. On Quick
Select it holds the temperature snapshot, a pressure tile (reading "no gauge
configured" until a Pfeiffer TPG 361 address has been set; after that it shows
the pressure from each scan), the instruments the current choice needs (each
with its light), and the **Console**, **Reload** and **Instrument Status**
buttons (a long press on **Reload** toggles continuous temperature/pressure logging). The status button reads, for example, *Instrument Status 3/10 on the
bus*. Advanced Options uses a compact strip with the readings, a three-line
console and the Instrument Status button, but no chips.

**Instrument Status window.** It opens by itself a moment after the launcher
starts, and fills in when the first scan lands (so it still appears, and still
explains itself, when PyVISA is missing or the VISA backend errors). After
that it is opened from the strip button — launching a measurement does not
raise it, which would only bury the module you just asked for. A launch from
Quick Select or Search repaints the bottom panel of every open window; it does not rescan, because a module that has just started is opening its own
connections and the launcher must stay off the bus. Press **Reload** for a
deliberate rescan. The window is the launcher's own VISA scanner:

* every known instrument as a chip with its light. The dot key reads
  **● on** (green, blinking: on the bus and answering), **● off** (grey: not
  found on the last scan). The Novocontrol Alpha-AN and the Keysight E4991B
  are probed like every other instrument (one `*IDN?` per scan). An address
  hand-listed in `pica/launcher_protected_gpib.json` is never opened; older
  launchers wrote the Alpha's address there automatically, so delete that
  entry on a PC where the Alpha still shows as skipped.
* an instrument that answers but matches nothing in the reference table gets
  a chip of its own, named from its `*IDN?` reply and marked **(new)** — so a
  newly racked instrument shows up without anyone editing PICA first.
* the instruments the current Quick Select choice needs are marked with an
  accent bar.
* below the chips, the **VISA / GPIB scan** table: every resource, what it was
  identified as, the raw reply and how long it took to answer. It is filled
  from the pass that lit the dots — no address is opened twice to build it —
  one row at a time as each address answers, so a slow scan shows where the
  time goes.
* **Secondary addresses: Show | Hide.** The Lakeshore 340 and 350 answer on
  all 31 GPIB secondary addresses of their own (`GPIB0::12::5::INSTR` …).
  *Hide* skips them; it applies from the next **Reload**, so switching it never
  puts anything on the bus by itself. *Show* is the default.
* **Full VISA / GPIB Scanner** opens the standalone scanner utility
  (§5.1), unchanged, for its address guide (the SCPI Console, in the Tools
  menu, is the place to send commands by hand). It is not opened at startup,
  because it repeats, in a second process and a second pass over the bus,
  what this window already shows. When Advanced Options is opened from
  Quick Select it does open about 1.5 s later (waiting for the launcher's
  own scan to finish), but not when `pica-gui` or `run_pica.py` start in
  Advanced Options. It is in the Tools menu and on the toolbar.

:::{important}
The strip is filled by a single read-only scan at startup, and again only when
**Reload** is pressed. The launcher never polls in the background, so once a
measurement is running it stays off the GPIB bus. Pressing Reload while any
measurement started from the launcher is still running raises a confirmation
first.
:::

### 5.6 Diagnostic Tools

The launcher's **Tools** menu holds read-only checks for when an instrument
does not show up. None of them sends a set command to an instrument.

* **Full System Diagnostics** *(guided, all checks)*: steps sequentially
  through Python Environment, System and Drivers, Communication Interfaces,
  Connected Devices and Drivers, and the read-only VISA Instrument Scanner,
  merging every finding into one copyable and saveable `.txt` or `.json`
  complete context report.
  Press **Stop** at any time to pause without erasing finished steps (unstarted
  steps remain resumable via **Run All Remaining**), or **Skip Step** on an
  unrun step. When launched while a measurement is active
  (`--measurement-active`), VISA enumeration in Steps 1 and 3 is unticked by
  default, **Run All Remaining** skips Step 5, and running Step 5 individually
  asks for confirmation first. Note that saved reports include host name, file
  paths, and LAN neighbours — review before sharing publicly.
* **Python Environment Check:** installed packages and whether Python is 32- or 64-bit.
* **System and Drivers:** NI-488.2, VISA and the DLLs PICA relies on.
* **Communication Interfaces:** the GPIB, USB, serial and LAN interfaces this PC has.
* **Connected Devices and Drivers** *(new in v1.0.8)*: one step further down,
  for "I plugged it in and nothing sees it". For every USB, COM and LAN
  device it asks Windows whether the device is connected, has a driver, and
  whether that driver is running, with the Windows error code if not. It
  also lists each COM port with the device that owns it, the third-party
  driver packages installed (FTDI, NI, Keysight, Prolific, ...) and the LAN
  neighbours Windows knows about. Press **Run Check** again after plugging
  something in to see exactly which devices appeared or disappeared.
* **Cryocon 34 Diagnostics** and **Novocontrol Alpha-AN Diagnostics:**
  query-only surveys of those two instruments.

## 6. Supported Measurement Modules

The modules drive instruments whose specified ranges together span 24 orders of magnitude in resistance (10 nΩ to 10 PΩ), with a pyroelectric current resolution of 10<sup>-15</sup> A and capacitance measured from 20 Hz to 2 MHz.

| Module | Configuration / Instrument | Use Case | Range |
| :--- | :--- | :--- | :--- |
| **Ultra Low Resistance Measurements** | **Keithley 6221** + **K2182** + Lakeshore 350/340 | Superconductors & metallic films; cancels thermal EMFs by current reversal (Keithley Delta mode). | 10 nΩ - 100 MΩ |
| **Mid-Resistance (Standard)** | **Keithley 2400** SourceMeter + Lakeshore 350/340 | Semiconductors, oxides, general transport. | 100 µΩ - 200 MΩ |
| **Mid-Resistance (High-Precision)** | **Keithley 2400** + **K2182** + Lakeshore 350/340 | Detecting subtle phase transitions. | 1 µΩ - 100 MΩ |
| **High-Resistance** | **Keithley 6517B** Electrometer + Lakeshore 350/340 | High bandgap materials, polymers, & ceramics. | 1 Ω - 10 PΩ |
| **Capacitance / Dielectric Analysis** | **Keysight E4980A** + Lakeshore 350/340 | C-V analysis, dielectric constant and magnetocapacitance/magnetodielectric characterization. | 20 Hz - 2 MHz |
| **Broadband Dielectric** | **Novocontrol Alpha-AN** + ZG4 | Permittivity, electric modulus & AC conductivity (WinDETA-compatible). Experimental. | 20 Hz - 10 MHz |
| **Memristor switching** | **Keithley 2400** | Switching I-V, retention and endurance of resistive-switching devices. | ±200 V source, hardware never-exceed voltage and current compliance set per run |
| **Pyroelectric** | **K6517B** + Lakeshore 350/340 | Current vs Temp (detecting Curie temperature). | 10<sup>-15</sup> A Resolution |

*While the current implementation drives specific instruments, the underlying framework is highly customizable. Researchers need only replace specific SCPI commands to utilize the suite with different models.*

PICA is designed to be versatile while being optimized for specific classes of instruments. The following modules represent the core capabilities of the suite, supporting a resistance scale spanning **24 orders of magnitude** (10 nΩ to 10 PΩ) depending on the hardware used.
Pyroelectric measurement performed using an electrometer enables highly sensitive characterization of ferroelectric phase transitions by detecting extremely small pyroelectric currents, with a resolution on the order of 10<sup>-15</sup> A. The
impedance analyzer enables the characterization of dielectric anomalies over the frequency range from 20 Hz to 2 MHz and is utilized for magnetocapacitance/magnetodielectric and photoinduced characterization across a wide variety of multiferroic systems. 

### 6.1 Ultra Low Resistance Measurements

**Target Hardware:** Keithley 6221 (Current Source) + K2182 (Nanovoltmeter).
**Typical Range:** 10 nΩ to 100 MΩ.

  * **Scientific Objective:** Ideal for superconductors, metallic films, and low-impedance devices. It actively cancels thermal offsets (Seebeck EMFs) generated in leads and contacts.
  * **Principle:** Uses the Keithley **Delta mode** (current reversal).
  * **Delta Mode R vs. Time** *(experimental)*: a fixed current, R plotted against elapsed time with a display-only running average, until Stop or an optional duration limit. An optional Lake Shore 350 column logs temperature read only; no temperature is controlled.
  * **Separate-GPIB K6221 + 2182 (non-Delta):** 9 modules in `pica/keithley/k6221_2182/` (I-V, R vs. Time, L350/L340/CCR T-Control and T-Sensing, and CC34 T-Sensing) for instruments wired over separate GPIB addresses.
  * **Delta Mode filter controls:** pre-start check, logging, and checkboxes for 2182 Analog (`LPAS`, default OFF), 2182 Digital (`DFIL`, default ON), and 6221 Averaging (`SENS1:AVER`, default OFF). `Diagnostics_K6221_Compliance_GUI.py` probes these commands without enabling output.

:::{tip}
**If the 6221 stays in Delta Mode** (output on, front panel or GPIB not responding, or PICA shows *K6221 MAY STILL BE ON*):

  * **By hand:** press **LOCAL**, then **EXIT** (or **OUTPUT OFF**) on the 6221. A power cycle is normally not needed.
  * **By software:** click **Start** again. All 8 Delta Mode modules first clear the 6221 (GPIB device clear, abort, source off), check that it is disarmed with the output off, and only then set up the new run. If it is still armed, Start is refused.
  * **On Stop, after an error, or on closing the window** the modules do the same and reopen the connection once if it is dead. *Shutdown clean: K6221 verified OFF* means that the 6221 itself reported Delta Mode disarmed and the output off. If it did not, a red warning stays on screen: check the 6221 before touching the sample leads.
:::

:::{note}
**Understanding "Delta Mode":** The term "Delta Mode" refers specifically to a technique used by Keithley Models 6220 and 6221 Current Sources in conjunction with the Model 2182/2182A Nanovoltmeter for very low resistance measurements. This method is described in detail in the [Keithley Low Level Measurements Handbook](https://www.tek.com/en/documents/product-article/keithley-low-level-measurements-handbook---7th-edition). In this documentation, "Ultra Low Resistance Measurements" is used as the general scientific term, while "Delta Mode" may appear when specifically referencing the Keithley-specific method or program files.

1. Source +I, measure V1.
2. Source -I, measure V2.
3. Compute V\_corr = (V1 - V2) / 2.

The 6221 runs the sequence itself: it talks to the 2182 over an RS-232 cable and synchronises each reading through a Trigger Link cable. Both cables are needed.
:::

:::{figure} Images/screenshots/K6221_IV_Sweep.png
:alt: Delta Mode IV Sweep
:width: 600px
:align: center

I-V sweep measurement using the Sweep Mode, designed for low-resistance measurements with a Keithley 6221 and 2182. Sweep types: linear or logarithmic Start to Stop, or a Custom List of currents (µA) pasted from the List Maker; the 105 mA source limit is checked before the instruments are touched.
:::

:::{figure} Images/screenshots/K6221_RT_Control.png
:alt: Delta Mode RT Control
:width: 600px
:align: center

Ultra Low Resistance Measurement R-T measurement with active temperature control, using a Keithley 6221, K2182, and a temperature controller.
:::

:::{figure} Images/screenshots/K6221_RT_Sensing.png
:alt: Delta Mode RT Sensing
:width: 600px
:align: center

Ultra Low Resistance Measurement R-T measurement in sensing mode, where the system logs resistance and temperature while an external system manages temperature.
:::

### 6.2 General Transport (Standard I-V & R-T)

**Target Hardware:** Keithley 2400 SourceMeter (SMU).
**Typical Range:** 100 µΩ to 200 MΩ.

  * **Scientific Objective:** General transport characterization for semiconductors, oxides, and devices.
  * **Capabilities:**
      * **I-V Sweep:** Linear sweeps (including -Max to Max), hysteresis loops, or custom current lists, with selectable Front/Rear terminals and 2-wire/4-wire sensing.
      * **R-T Active Control:** Applies constant DC current while coordinating with a temperature controller (e.g., Lake Shore 350) to ramp temperature.

:::{figure} Images/screenshots/K2400_IV_Sweep.png
:alt: K2400 IV Sweep
:width: 600px
:align: center

A standard I-V sweep performed with a Keithley 2400 SourceMeter, suitable for general-purpose device and sample characterization.
:::

:::{figure} Images/screenshots/K2400_RT_Control.png
:alt: K2400 RT Control
:width: 600px
:align: center

Resistance-Temperature (R-T) measurement with active temperature control, using a Keithley 2400 and a Lakeshore 350 controller.
:::

:::{figure} Images/screenshots/K2400_RT_Sensing.png
:alt: K2400 RT Sensing
:width: 600px
:align: center

Resistance-Temperature (R-T) measurement in sensing mode, where the system logs resistance and temperature while an external system/controller manages temperature.
:::

### 6.3 High Precision Transport (mid resistance range)

**Target Hardware:** Keithley 2400 (Source) + K2182 (Nanovoltmeter).
**Typical Range:** 1 µΩ to 100 MΩ.

  * **Scientific Objective:** Detects subtle phase transitions in semiconductors and oxides where standard SMU resolution is insufficient.
  * **Advantage:** Combines the stable sourcing of the SMU with the nanovolt-level sensitivity of a dedicated voltmeter, utilizing a true 4-wire configuration to eliminate lead resistance errors.

:::{figure} Images/screenshots/K2400_2182_IV.png
:alt: K2400_2182 IV
:width: 600px
:align: center

High-precision I-V characterization using a Keithley 2400 as a current source and a Keithley 2182 nanovoltmeter for sensitive mid-range resistance measurements.
:::

:::{figure} Images/screenshots/K2400_2182_RT_Control.png
:alt: K2400 2182 RT Control
:width: 600px
:align: center

High-precision R-T measurement with active temperature control, combining the K2400, K2182, and a L350 temperature controller.
:::

:::{figure} Images/screenshots/K2400_2182_RT_Sensing.png
:alt: K2400 2182 RT Sensing
:width: 600px
:align: center

High-precision R-T measurement in sensing mode, leveraging the K2400 and K2182 for enhanced accuracy for mid-range resistance measurements.
:::

### 6.4 Electrometry & High Resistance

**Target Hardware:** Keithley 6517B Electrometer.
**Typical Range:** 1 Ω to 10 PΩ (10<sup>16</sup> Ω).

  * **Scientific Objective:** Characterization of insulators, polymers, and ceramics (Electrometry).
  * **Principle (Voltage Driven):** Applies a high voltage and measures the resulting leakage current (pA/fA range).
  * **Note:** PICA manages instrument settling times, allowing for a necessary initial delay for the system to stabilize. This is crucial in high-impedance setups to ensure steady-state ohmic currents are accurately recorded.

**A screencast demonstrating the high resistance IV module is available at [this link](https://drive.google.com/file/d/13W-Z4N-08t9m0xxuR30sjTLmUVG1VyQd/view?usp=sharing).**

:::{figure} Images/screenshots/K6517B_IV.png
:alt: K6517B IV
:width: 600px
:align: center

High-resistance I-V measurement performed with a Keithley 6517B Electrometer, designed for characterizing insulating materials.
:::

:::{figure} Images/screenshots/K6517B_RT_Control.png
:alt: K6517B RT Control
:width: 600px
:align: center

High-resistance R-T measurement with active temperature control using a Keithley 6517B.
:::

:::{figure} Images/screenshots/K6517B_RT_Sensing.png
:alt: K6517B RT Sensing
:width: 600px
:align: center

High-resistance R-T measurement in passive sensing mode using a Keithley 6517B.
:::

### 6.5 Pyroelectric Current Measurements

**Target Hardware:** Keithley 6517B Electrometer + Temperature Controller.
**Sensitivity:** Down to 1 fA (10<sup>-15</sup> A).

This module automates the measurement of pyroelectric currents (Ip) as a function of temperature, commonly used to characterize ferroelectric phase transitions and identify **Curie Temperatures** (Tc).

  * **Workflow:**
    1.  **Poling (Optional):** Apply bias field while cooling.
    2.  **Heating:** Remove bias; heat sample at a linear rate.
    3.  **Measurement:** Record the depolarization current peak indicative of phase transition.
  * **Best Practice:** For measurements in the fA range, ensure your setup utilises proper shielding (e.g., double-layer Faraday cage).

:::{figure} Images/screenshots/Pyroelectric_Current.png
:alt: Pyroelectric Current
:width: 600px
:align: center

Pyroelectric current measurement as a function of temperature, captured with a Keithley 6517B to identify ferroelectric phase transitions via measuring pyroelectric current.
:::

### 6.6 High Voltage Poling

**Target Hardware:** Keithley 6517B (Voltage Source).
**Capabilities:** High Voltage Sourcing.

This utility provides a dedicated interface for **In-situ and ex-situ electrical poling** of materials.

  * **Objective:** Establish a uniform ferroelectric polarization state in samples before characterization.
  * **Applications:** Preparing samples for pyroelectric current measurements, converse magnetoelectric studies, and ex-situ neutron diffraction studies on poled materials.

### 6.7 Dielectric Spectroscopy

**Target Hardware:** Keysight E4980A Precision LCR Meter.
**Frequency Range:** 20 Hz to 2 MHz.
**Temperature Range:** set by the cryostat (validated 5 K – 380 K in a PPMS).

  *   **Scientific Objective:** Measures Capacitance (C) and Loss Tangent (tan delta) as a function of frequency or DC bias voltage (C-V Analysis).

:::{figure} Images/screenshots/Keysight_CV.png
:alt: Keysight CV
:width: 600px
:align: center

Capacitance-Voltage (C-V) characterization of a device or a sample using a Keysight E4980A LCR meter.
:::

:::{note}
**C-V module v2.0** (October 2026). Every C-V file is self-describing: the `#` header records the instrument identity and options, the sweep (mode, loop shape, step, cycles, hold and ramp settings, the hard 20 V cap), the frequency order with "file k of N", the LCR settings read back from the instrument, and one `waveform:` line in words. Each row carries `t_s`, a `Timestamp`, `Cycle`, `Segment`, the four monitors (`Vdc_mon`, `Idc_mon`, `Vac_mon`, `Iac_mon`), the raw `R_raw`, `X_raw` and `Status`, after the legacy columns. The 18 derived columns are NaN when the status is -1 or 1. The file ends with `# END reason=...`. Loop shapes: positive first, negative first, unipolar +/-, and a ladder (one bipolar cycle per listed amplitude, as in the memristor sweep module; the Cycle column is the ladder entry number). Frequencies are measured in the order typed. Bus errors are retried forever (1, 2, 5, 10, 30, 60 s, then every 60 s) with RETRY and RECONNECT lines in `<sample>_<ts>_CV_log.txt`; nothing modal appears during or after a run. The DC bias is a voltage source with no current compliance; `Idc_mon(A)` is the DC current through the sample. The plain script `CV_KE4980A_Simple_Instrument_Control.py` runs the same path without a window.
:::

**Dielectric Time Scan (continuous)** (`Time_Scan_Dielectric_E4980A_GUI.py`, launcher key "LCR Time Scan (Continuous)"). E4980A only, no thermometer: Start sweeps the frequency list over and over until Stop, and every point is time-stamped (date-time, epoch seconds, elapsed seconds) right after it is read. Temperature comes from the PPMS log and is matched afterwards by time stamp. The default list is 100 Hz to 2 kHz in 100 Hz steps (20 points); a custom or List Maker list is used exactly as typed. Files: one per frequency (`<sample>-<f>Hz.txt`), `<sample>_Master.txt` (every point in measurement order) and `<sample>_RunInfo.txt`, all written to disk after every point. VISA errors never end the run; the meter is reconnected and the same point repeated.

**E4980A frequency scan** (`Frequency_Scan_E4980A_GUI.py`): Advanced Options also accepts up to 10 custom bands (From-To, Step); shared points are measured once. In the E4980A and Alpha-AN frequency scans the plot's Y-axis picker lists **R, X, Cp, G, D** first, then the other saved columns.

**PPMS Dielectric Master** (`PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py`) combines passive temperature scans and temperature-stepped frequency scans across both warming and cooling branches. In the Master and PPMS Sync Freq Scan (T-step) modules, **Setpoint-agnostic** mode is on by default; in the T-step modules the first ramp of a generated `.seq` (the initial cooldown) defaults to 3 K/min.

### 6.8 Broadband Dielectric Spectroscopy

**Target Hardware:** Novocontrol Alpha-AN Impedance Analyzer with a ZG4 sample interface, over GPIB through VISA. *Status: experimental.*
**Frequency Range:** **Start / End / Factor (WinDETA-style)** by default, 20 Hz to 3 MHz with factor 1.4 (37 points). The same box offers three fixed series, 115 points from 20 Hz to 1 MHz, 40 points from 20 Hz to 10 MHz, or the E4980A list (377 points, 40 Hz to 2 MHz), and **Custom list** to type your own.
**Other Alpha-AN modules (experimental):** C-V, calibration (REF, load-short, open), temperature-step frequency scan (Lakeshore 350 / 340; same frequency list box and default), and dielectric temperature scans with T control (Lakeshore 350 / 340) or T sensing (Lakeshore 350 / 340, Cryo-con 34). All are under **Novocontrol Alpha-AN** in the launcher.
**Editions:** the regular module goes through VISA and is labelled **64-bit (VISA)**; its twin for PCs with only a 32-bit `gpib-32.dll` is labelled **32-bit (NI-488.2 GPIB)**. The label is in the window title and header.

  *   **Scientific Objective:** Measures the complex permittivity (ε', ε''), electric modulus (M', M'') and AC conductivity (σ', σ'') of a dielectric sample at fixed temperature. Output is written in a **WinDETA-compatible** format so it opens directly in Novocontrol's WinFIT analysis tool, alongside a PICA `.dat` for the built-in Plotter.

  *   **Custom Frequency List:** pick **Custom list** and type frequencies in Hz separated by commas (spaces, semicolons and new lines also work), e.g. `20, 100, 1e3, 1e4, 1e5`. Points run in the order typed. A line under the box shows the point count and span, or why the list would be refused: every value must be within the Alpha-AN range of 3e-6 Hz to 20 MHz, at most 1000 points. The **List Maker** button next to the box opens the List Maker utility to build a list; paste its output into the box. The box and button are greyed out unless **Custom list** is selected.

  *   **Reference Calibration:** Use the dedicated **Run REF Calibration** button before a measurement session. It must run with the **sample disconnected** from the ZG4. Before anything is sent, the GUI explains what the calibration does and what to disconnect; OK starts it, Cancel sends nothing. Calibration data is stored inside the mainframe and survives resets, so a sweep runs on the most recent calibration; the GUI logs the calibration's age but never blocks on it.

:::{note}
The module **never applies DC bias** and never transmits a bias command (the analyzer does have DC bias; its maximum is not yet confirmed). A stale reference calibration shows up as a step or kink in ε'(f) at a reference-capacitor switch boundary rather than as uniform noise; re-run the REF calibration if you see one.
:::

### 6.9 Standalone Temperature Utilities

**Target Hardware:** Lake Shore 350 and 340 Temperature Controllers, Cryo-con 34 (experimental).

PICA also includes standalone utilities for monitoring and controlling temperature, independent of other measurement modules.

  * **Temperature Monitor:** A simple interface for logging temperature from multiple types of sensors.
  * **Temperature Control:** A dedicated module for setting temperature ramps, controlling heater outputs, and managing control loops.
  * **Range Control (L350 / L340):** Zone-based PID control with CCR PID support and a dual-heater option on the Lakeshore 350.
  * **CCR (L350 + L340):** Temp Control and Temp Monitor, plus heating / cooling editions of Delta Mode R-T, K2400 R-T, K2400 + 2182 R-T, K6517B R-T, E4980A Temp. Scan and Alpha-AN Temp. Scan, all on one Lakeshore 350 + 340 backend.
    * **Heating** uses LS350 heater zones (Out 1 only by default: R5, P 30, I 10, MOUT 10 % for compressor-on operation, one setting across all temperatures, simulated from lab data and not yet run; Out 2 -> Out 1 handover presets remain optional); **cooling** logs a passive cooldown and never turns a heater on.
    * **Safe temperature limits by default** (all 10 CCR heating programs): **Safety Max / Safety Cutoff** defaults to **315 K** (the Cernox curve on input A ends at 325 K; CCR presets use 315 K while the LN2 preset keeps 340 K), and **LS350 TLIMIT** is ON by default. At Start, the program reads `TLIMIT?` first, writes `floor(Safety Max)` only when the instrument limit is 0 (off) or higher, never raises a lower limit, and checks the read-back before turning any heater on; it also logs read-only checks for TLIMIT vs target, curve upper end, limits on other inputs, and active analog outputs 3/4. Unticking **LS350 TLIMIT** leaves TLIMIT untouched, and LS340-only mode sends nothing to an LS350.
    * **Out 1 current limit in the GUI** (all 10 CCR heating programs): an always-visible line near the zone table shows the Out 1 current limit, R5 power, and read time from the LS350 (`Out 1 limit: not read yet` before the first read or after a disconnect/failed read), alongside `Out 2: 0.1 A at most (0.25 W), fixed by the LS350; choose a lower range for less`. Ticking **Change Out 1 current limit** (OFF by default; in Lakeshore CCR Temp Control this is in section 4) lets you pick **Max current** (`0.707 A`, `1 A`, `1.414 A`, `1.732 A`, or `User` 0.1 to 1.732 A, starting at 1.0 A) with a live power preview while typing. An optional **Heater rated for (W)** guard is editable whenever idle on an LS350 and is checked before connecting and against the LS350 read-back at Start even with the box off (and before `Send HTRSET 1`, which also requires both heater ranges to be 0). With the box off, `HTRSET 1` is never written. When on, the program checks that `HTRSET? 1` is 25 ohm, turns both heaters off (`RANGE 0`, read back) before writing `HTRSET 1`, waits 0.15 s, verifies the read-back (stopping cleanly with both heaters off and no pop-up if unconfirmed or mismatched), and computes heater watts from the read-back. This limit stays in the LS350 after the run, also for other programs. Start also logs a PID/MOUT note when the limit is above 1 A and a note when the LS350 uses power display. All new fields are locked during a run and work with the Parameter API (`--check` writes nothing). Tested with a simulated controller only, bench check pending.
    * **What was sent to the heater, and when** (all 10 CCR heating programs): open `<data>_metadata.json`. `heater_settings` shows the settings at Start, `heater_changes` every later change with its time and values. In `<data>_diagnostics.csv` the last four columns are the P, I, D and MOUT in use (`NaN` when no heater is on).
    * **Change the ramp rate with temperature** (8 CCR ramp programs, off by default): tick it to use the rate table during the whole ramp. `50:1, 65:0.5, else:0.5` means at most 1 K/min below 50 K, then 0.5 K/min. The program never ramps faster than the rate you ask for. The rate does not change while the lag guard has paused the ramp, or during the hold at the target. The box **Rate cap** next to it only looks at the table once, at Start.
    * **"This ramp may stop near 60 K (estimate)"**: Out 1 is probably too weak for the target with the compressor on. Check the Out 1 current limit and the heater rating. It is only a warning; the run starts.
    * **Match P and MOUT to the current limit** (all 10 CCR heating programs, off by default): tick it when the Out 1 limit is not 1 A and your zone table was made for 1 A, as the presets are. P and MOUT are divided by the limit in ampere before they are sent (30 and 10 % become 17.3 and 5.77 % at 1.732 A). The table on the screen stays as it is. Leave the box off for a table that you made at another limit.
    * **Keep heater power at a zone change** (all 10 CCR heating programs, off by default): with different PID values in the zones, the heater power no longer jumps when a zone changes. MOUT takes over the difference and then goes slowly to the value of the new zone. It has no effect when all rows are equal, as in the default preset.
    * **Current of each heater range** (all 10 CCR heating programs): the line under the zone table shows current and power, for example `Out 1: R5 = 1 A (25 W), R4 = 316 mA (2.5 W)`. Out 1 uses the limit read from the LS350 (`not read yet` before that). Out 2 always gives 0.1 A at most and has no current setting; choose a lower range for less. Hold the mouse on a range to see all five.
    * **Changing the zones during a run** (all 10 CCR heating programs): edit a row, press **+ Add** (a copy of the last row with an empty "Up to K") or **- Remove** (the last row stays). Nothing is sent until you press **Apply live**; until then "Changed, not applied yet" is shown. If something is wrong, the reason and the row are shown next to the button, nothing is sent, and the run goes on with the old table. If the settings of the present zone stay the same, the heater gets no command. The preset list and **Reset** are locked during a run. In CCR Temp Control, "Zone table applied at" appears when the LS350 has the new settings.
    * **Lakeshore CCR Temp Control, controllers and heater**: **Controllers** picks LS350 + LS340, LS350 only, or LS340 only; **Heater** picks Out 1, Out 2 or both on the LS350 (the LS340 has one, Loop 1). In LS340-only mode the LS340 heats and its A and B sensors are logged; the heater cable must be on the LS340, the slowest ramp is 0.1 K/min, and if it stops answering its heater stays on while PICA keeps retrying (1 s up to 60 s apart) until you press Stop. Through the Parameter API set `Controllers` first, since it reloads the zones and the safety maximum, for example `--set "Controllers=LS340 only (LS340 heats, A/B logged)" --set "LS340 Input=B"`; the heater is then picked for you.
    * The LS340 A and B readings are the last columns of the main data file: `T_ColdHead_LS340A (K)`, `T_SampleStage_LS340B (K)` and `LS340_Dropout`. A header line names the sensor mapping (A = cold head, B = sample stage). If the LS340 stops answering, its columns read NaN with `LS340_Dropout = 1` and the run goes on. After 3 failed readings PICA tries device clear, `*CLS`, then closing and reopening the session, waiting 30 s and then longer (up to 300 s) between tries. It never sends `*RST`, which would reset the control loop.
    * Each run also writes `<data>_diagnostics.csv` (LS350 temperature and setpoint, active output, both heaters and ranges, LS340 A/B and status, zone, handover, dropout flag and events) and `<data>_metadata.json` (start and end time, end status, program and PICA versions, every run parameter, the instruments' `*IDN?` strings, the sensor mapping and, in Passive editions, the passive mode). The metadata file is written at Start, so a crashed run still leaves one. Heating modules add `Heater1_W` and `Heater2_W` at the end of the diagnostics rows. The CCR step frequency scans also add `Step`, `Target_K`, `Phase`, `Ramp_Goal_K`, `Ramp_Rate_K_min`, `Heater1_W`, `Heater2_W`, `Freq_Hz`, `D` and `Analyzer_Status`; `D` is NaN and `Freq_Hz` and `Analyzer_Status` are blank on rows taken outside a sweep.
    * **Temp. Step Freq. Scan (CCR, L350 + L340)** (E4980A and Alpha-AN, experimental): at each temperature setpoint, in the order typed, the LS350 heater zones (Out 1 only by default, Out 2 -> Out 1 handover optional) bring the sample to the setpoint and wait for stability, then a full frequency sweep runs. It writes one file per setpoint and a stabilisation summary as well as the CCR files above.
    * **Parameter API** (experimental): every `_CCR` module can be filled, and optionally started, from a command prompt, for example `python RT_K2400_CCR_T_Control_GUI.py --cmd "Sample Name=Sample_A; Ramp Rate (K/min)=2; start"`. `--set "Field=value"` sets one field and can be repeated; `--start` presses Start; `--check --json` is a dry run in a hidden window that lists every field with its old and new value and starts nothing. Field names are the visible labels (case and a trailing `:` ignored), and fields are filled in the order given. A bad name or value stops everything before any field is filled. The values go through the module's own widgets, validation and Start button. Without a `--` flag the module opens normally. Mapped non-CCR GUIs use `python -m pica.utils.parameter_api_runner <module> ...` (`--list-modules` lists them); `--start` stays disabled until a module is added to `START_ALLOWLIST` after bench verification (exit codes: `0` ok, `1` check/apply error, `2` bad arguments or blocked `--start`). **PICA Parameter API Console** (Tools menu) previews and launches CCR, mapped non-CCR, and utility modules.
    * The K2400 editions keep Rear (default) / Front terminals and, on the K2400-only pair, 2-wire / 4-wire sensing (default 4-wire), set before the output is turned on and written to the data-file header.
    * The dielectric editions write the same per-frequency files as the other T-scans (PICA `.dat` and/or WinDETA for the Alpha-AN). Their heater logic runs between points, so long low-frequency points delay it; keep **LS350 TLIMIT** ticked (on by default) for a hardware limit.
    * If an address answers with the wrong instrument (swapped cables or addresses), the CCR modules close it without sending any shutdown, ramp-down or output-off commands. Alpha-AN sample names must be plain ASCII, and Ramp / zone / window / stop-temperature entries must be finite numbers.
    * **Scan VISA** on the E4980A and Alpha-AN CCR editions also queries `*IDN?` and picks the LCR meter, Lakeshore 350 and Lakeshore 340; an address you picked by hand is kept, and a stale one is cleared. Start clears the previous run's curve.
    * The CCR Passive editions have a **Cooling / Natural warming** switch (locked during a run). It is written to the data file as `# Passive mode: ...` in row 2, so every data row sits one row lower than before. It also sets the status banner and log wording and the direction of the optional **Stop at T (K, opt)**: Cooling stops once T falls to the stop temperature, Natural warming once T rises to it. Left blank, the run logs until you press Stop.
    * Every CCR module has a **Big readout:** selector choosing which sensor is shown as the large live temperature: LS350 sample, LS340 A (cold head) or LS340 B (sample stage). It is display only: the data file, its headers and the LS350 control input do not change, and the LS350 reading moves into the LS340 card it swaps with.
    * The zone values are starting points. The new default has not been run on the CCR yet.
  * **Step-wise Control (Basic):** A step-sequence controller that ramps to each setpoint, waits for stabilization, and hands off to an external measurement.
  * **Step-wise Control (Advanced)** *(new in v1.0.6)*: A self-contained advanced version of the step-sequence controller. It adds an **adaptive ramp rate** (computed per step and hard-capped by an editable low-temperature rate table, taming overshoot on LN2-dewar probes below 100 K), an optional **approach-from-one-side** mode for hysteresis-sensitive measurements, configurable **stability criteria** (tolerance band, rolling window, drift limit, timeout), and per-setpoint summary logging alongside safety features such as a hard kill-switch temperature and a soft Max-Temp limit with graceful abort.
  * **Lakeshore 340 versions** *(v1.0.6, experimental)*: sensing, direct control, range control and step control (standard and advanced) in `pica/lakeshore/`, as separate `*_L340_*` programs.
  * **Cryo-con 34** *(v1.0.6, experimental)*: temperature sensing, direct control and a read-only diagnostic console in `pica/cryocon/`.
  * **Sensor curve tools** *(v1.0.6)*: loaders that write a sensor calibration curve into the Lakeshore 340/350 or the Cryo-con 34, and viewers that read back the curves a controller holds.

:::{figure} Images/screenshots/Lakeshore_Temp_Monitor.png
:alt: Lakeshore Temp Monitor
:width: 600px
:align: center

The standalone Temperature Monitor utility, used for logging data from a Lakeshore 350 controller.
:::

:::{figure} Images/screenshots/Lakeshore_Temp_Control.png
:alt: Lakeshore Temp Control
:width: 600px
:align: center

The standalone Temperature Control utility, providing a dedicated interface for managing temperature ramps and heater outputs on a Lakeshore 350.
:::

### 6.10 Bench Multimeter Logging (Keithley 197A)

**Target Hardware:** Keithley 197A Autoranging Microvolt DMM.

A single-instrument logger for the Keithley 197A. It sets the measurement
function and range, then polls the meter and records the reading against time
with a live plot, until stopped. Six functions are exposed (DC volts,
AC volts, 2-wire ohms, DC amps, AC amps and dB; no 4-wire ohms), with autorange
as the default. The module ships in the usual two forms, a Tkinter GUI
(`Monitor_K197A_GUI.py`) and a headless twin
(`Monitor_K197A_Instrument_Control.py`).

Two things set this module apart from every other one in PICA, and both matter
before you use it:

  * **The interface card is required.** The 197A has no built-in IEEE-488 bus.
    Remote control is only possible with an add-on Model 1973A (or 1972A)
    interface fitted to the meter. Those cards speak IEEE-488-1978, which
    predates both IEEE 488.2 and SCPI, so there is no `*IDN?` identify query
    and no colon-prefixed command anywhere in this module. If nothing answers
    at the configured address, the module reports a plain diagnosis naming the
    missing card rather than raising an error, and points you at the GPIB
    Scanner utility.
  * **The command table is UNVERIFIED.** The single-letter device-dependent
    commands (`F` for function, `R` for range, `X` to execute) are collected in
    one dictionary at the top of each file, marked as unverified. They have not
    been confirmed against hardware or against a machine-readable manual; the
    authoritative source is the printed Model 1973/1972 IEEE-488 Interface
    Instruction Manual. Correct that one dictionary from the manual before
    trusting any reading. Use the SCPI Console utility if you need to try
    command strings against the meter by hand. Every data file written by the module carries the line
    `# Command table verified against manual: NO` in its header as a reminder.

The reply format is likewise undocumented to us, so readings are parsed
defensively: the first floating point number in the reply is taken as the
value, and both the parsed value and the full raw string are written to the
data file. A reply with no number in it is logged and written with a blank
value rather than stopping the run. Units come from the selected function, not
from the reply.

The poll interval is a GUI field defaulting to 1.0 s, with a hard floor of
0.34 s because the meter's own maximum is 3 readings per second. Anything
faster is clamped, and the clamp is announced in the console.

The meter is at GPIB address 20, `GPIBx::20::INSTR`, where the board number `x`
(0 or 1) depends on the PC. The default is `GPIB1::20::INSTR`. It is editable in
the GUI; if nothing answers, run the GPIB Scanner utility to find the address.

### 6.11 AC Transport (Keithley 6221 AC Current Source)

**Target Hardware:** Keithley 6221 AC/DC current source, paired either with an
SRS SR830 DSP lock-in amplifier or with a Keithley 197A bench DMM. Optional
thermometry from a Lakeshore 350, a Lakeshore 340 or a Cryo-con 34.

Fourteen modules in two matched sets of seven. Each set covers the same four-probe
AC measurement in the same four situations, so a measurement can be moved
between the two detectors without changing anything else:

| Protocol | 6221 + SR830 | 6221 + 197A |
| --- | --- | --- |
| AC I-V (current sweep, fixed *f*) | `IV_AC_K6221_SR830_GUI.py` | `IV_AC_K6221_K197A_GUI.py` |
| AC frequency scan (fixed *I*) | `Frequency_Scan_K6221_SR830_GUI.py` | `Frequency_Scan_K6221_K197A_GUI.py` |
| R–T, this module drives the ramp | `RT_AC_K6221_SR830_L350_T_Control_GUI.py` | `RT_AC_K6221_K197A_L350_T_Control_GUI.py` |
| R–T, passive (Lakeshore 350) | `RT_AC_K6221_SR830_L350_T_Sensing_GUI.py` | `RT_AC_K6221_K197A_L350_T_Sensing_GUI.py` |
| R–T, this module drives the ramp (Lakeshore 340) | `RT_AC_K6221_SR830_L340_T_Control_GUI.py` | `RT_AC_K6221_K197A_L340_T_Control_GUI.py` |
| R–T, passive (Lakeshore 340) | `RT_AC_K6221_SR830_L340_T_Sensing_GUI.py` | `RT_AC_K6221_K197A_L340_T_Sensing_GUI.py` |
| R–T, passive (Cryo-con 34) | `RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py` | `RT_AC_K6221_K197A_CC34_T_Sensing_GUI.py` |

The SR830 set lives in `pica/lockin/sr830/`, beside the existing
`AC_Resistivity_K6221_SR830_GUI.py`; the 197A set lives in
`pica/keithley/k6221_k197a/`.

**The current is set, not measured.** The 6221 is a true current source, so
in both sets the current through the sample comes from the setting.
`SOUR:WAVE:AMPL` is a **peak** amplitude while every voltage here is RMS, so
the conversion happens once, explicitly:

```
I_rms = I_peak / sqrt(2)
```

Dividing an RMS voltage by a peak current gives a resistance wrong by exactly
`sqrt(2) = 1.414` — large enough to matter, small enough to look plausible.
That factor is pinned by the test suite in the ten Lakeshore 350 and Cryo-con modules.

**With the SR830 (phase sensitive).** `R = X / I_rms`, the in-phase
and therefore resistive part; the magnitude `sqrt(X^2 + Y^2) / I_rms`
is logged beside it, and the two agreeing to a fraction of a percent is the
evidence that the phasing is right and the contact is ohmic. The lock-in needs
a reference and the 6221 supplies it as a 1 µs TTL phase-marker pulse:

> **6221 TRIGGER LINK line 3 → SR830 REF IN.** This cable is not optional.
> Without it the SR830 free-runs and every number it returns is meaningless.

Each point reads `LIAS?` and compares the SR830's `FREQ?` against the
frequency programmed into the 6221, so a missing reference cable is reported
as an error and written into the file's `Flags` column rather than logged as a
plausible resistance. Overloads and a reading above 90 % of the sensitivity
full scale are flagged the same way.

**With the 197A (magnitude only).** `R = V_rms / I_rms`.
The 197A on AC volts is a broadband true-RMS converter with no reference
input: there is no X, no Y and no phase. Nothing outside the drive
frequency is rejected, so mains hum, thermal EMF at the wrong phase, amplifier
noise and the harmonics of a non-ohmic contact all add in quadrature and
always upward — `V_measured = sqrt(V_signal^2 + V_noise^2) >= V_signal` —
which makes the reported resistance an **upper bound**. Use this pairing
when the voltage is comfortably above the meter's noise floor and no lock-in
is free; use the SR830 pairing for anything small. Three consequences are
visible in the module:

  * the spread across the averaged readings is logged next to the mean,
    because with no reference it is the only noise estimate there is;
  * a drive outside the meter's AC volts band is flagged on every point, since
    outside it the meter simply rolls the signal off and the resistance is low
    by an unknown factor;
  * everything in §6.10 about the 197A still applies — the Model 1973A/1972A
    interface card is required, and the command table is **UNVERIFIED**
    against the printed interface manual.

**Temperature.** The T-Control modules stabilise at the start temperature, arm
`SETP` and `RAMP` on the Lakeshore 350 or 340, open the heater and log along the
ramp, with a safety cutoff beyond the end temperature. The heater is put back
to off when the run ends, is stopped, or throws — in the same thread that
opened it, on every exit path, exactly as the current is. The T-Sensing
modules never write to their thermometer at all: whatever is driving the
temperature keeps driving it. The Cryo-con variants verify that the chosen
channel is displaying Kelvin before the run starts, parse the Cryo-con status
strings (`-------`, `.......`) rather than handing them to `float()`, and
retry the first `*IDN?` of a session.

Every module writes the standard PICA commented-header `.dat` file (§9.4),
with optional bar or van der Pauw resistivity and sheet resistance columns,
and takes the 6221 output off on every exit path.

*Status: experimental. The pairings work and the conversions are tested, but
neither set has been through a full measurement campaign.*

### 6.12 Memristor Switching (Keithley 2400)

**Target Hardware:** Keithley 2400 SourceMeter, sourcing voltage with a current compliance.
*New in v1.0.7.*

Three measurement programs in `pica/keithley/k2400/` and one analysis utility:

  * **Switching I-V sweep** (`Memristor_Sweep_K2400_GUI.py`): voltage loops with a separate maximum voltage and current compliance for the positive and negative sides. Loop shapes: bipolar (positive or negative side first), unipolar + or −, and a ladder that runs one bipolar loop per listed amplitude. An optional pause can be set between loops.
  * **Retention** (`Memristor_Retention_K2400_GUI.py`): writes one state (SET for the low-resistance state, RESET for the high-resistance state, or nothing for a control run), then reads the resistance against time since the write. Master mode runs control, LRS and HRS one after another on one connection, with a rest at 0 V between them.
  * **Endurance** (`Memristor_Endurance_K2400_GUI.py`): SET, read, RESET, read, repeated for N cycles, with each write done as a sweep or a pulse. One summary row per cycle, plus full I-V data for the cycles you list.
  * **Memristor Analysis** (`pica/utils/Memristor_Analysis_GUI.py`, in PICA Utils): reads the files the three programs write and reports V set / V reset, the retention ratio and drift, and the endurance window against cycle number. It only reads: it never changes or writes a file.

Shared behaviour:

  * A **never-exceed voltage** is set on the 2400 itself (its hardware voltage protection) in addition to the software limits.
  * Data files hold data only: a commented header, the column row and the data. Retries, reconnects and the end reason go to a separate `_log.txt` file next to the data.
  * A bus error is retried at growing intervals, and the run continues after a reconnect. Nothing modal appears during or after a run.
  * The run-end beep uses Windows' `winsound`. On Linux these three programs are silent; the console and banners still report the end of the run.

## 7. Releases and Versions

For downloadable release builds, please visit the [Releases page](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/releases).

## 8. Common Issues & Troubleshooting

This section covers the most common issues encountered when using PICA.

### 8.1 VISA Timeout Error or Resource Not Found

This is the most frequent issue and usually indicates a problem with the connection between the computer and the instrument. Follow these steps to resolve it:

1.  **Check Physical Connections:** Ensure all cables (GPIB, USB, Ethernet) are securely connected to both the instrument and the computer.
2.  **Use the VISA Scanner:** Run the **VISA Instrument Scanner** utility from the PICA launcher.
    *   If the instrument appears in the list, the connection is working. Note the correct VISA address.
    *   If the instrument does **not** appear, PICA cannot see it. Proceed to the next steps.
3.  **Power Cycle the Instrument:** Turn the instrument off, wait a few seconds, and turn it back on. This can often resolve temporary communication hangs.
4.  **Restart the Computer:** If the problem persists, a full restart can resolve driver or backend issues.
    *   Shut down the computer completely, leaving the instrument turned off.
    *   Start the computer.
    *   Once the system is fully booted, run the PICA VISA scanner.
    *   Turn on the instrument.
5.  **Check Drivers and Communication Mode:**
    *   Ensure you have the correct VISA backend installed (see the `A VISA Backend is Required` warning in the [Installation & Setup](#3-installation--setup) section).
    *   If using a different communication interface (e.g., switching from GPIB to USB), verify that the necessary drivers are installed and that the instrument is configured for that mode.

### 8.2 Instrument Control and Delays
An important parameter to consider during concurrent control of instruments is the delay. The time between each step should be sufficient to ensure that all instruments (whether two or three) have completed their commanded actions. Sending a new command before an instrument has had time to process the previous one will definitely cause errors. It is also important to introduce proper delays for the system to reach equilibrium. Furthermore, during the initial setup, instruments should be given adequate delay time for all their internal components to stabilize and enter a ready state. In PICA, sufficient internal delays are provided in all modules. However, it was observed that some systems might need more delay time. Therefore, a parameter for initial delay is available in those modules' GUI. Users should provide an appropriate initial delay time. This initial delay time parameter is in addition to the basic delay already contained in the module.

### 8.3 Forcing a Re-installation for Debugging
You can force a clean re-installation of the package from the source directory.

This command removes the old installation and replaces it with a fresh build.
```bash
pip install . --force-reinstall
```

## 9. Technical Reference

### 9.1 File Naming Convention

To ensure data integrity and easy sorting, PICA automatically generates filenames using a standardized format. This allows for easier parsing by external analysis tools.
Format: `[SampleName]_[YYYYMMDD_HHMMSS]_[Identifier].dat`
Example: `SampleA_20251204_143000_IV.dat`

Some modules write more than one file per run (for example a separate `_log.txt` for events, or a summary file next to the raw data); each name starts with the same sample name and timestamp.

### 9.2 GPIB Address Guide

PICA uses standard VISA resource strings. The addresses below are the ones on the authors' rack (bus as seen on 21 Oct 2026), and several GUIs use them as defaults. Your rack will almost certainly differ: find the real addresses with the built-in **Instrument Scanner** or on each instrument's front panel, and pick them from the address dropdown in each module. The **Address Book** button, in the GPIB Scanner and in the v2 launcher's Instrument Status window, shows every address 0-30 as in use, reserved, free, avoid or never.

  * **SRS SR830 lock-in:** `GPIB1::8::INSTR`
  * **Tektronix AFG3022B:** `GPIB1::11::INSTR`
  * **Lake Shore 350:** `GPIB1::12::INSTR`
  * **Keithley 6221:** `GPIB1::13::INSTR`
  * **Keysight E4980A:** `GPIB1::17::INSTR`
  * **Lake Shore 340:** `GPIB1::19::INSTR`
  * **Keithley 197A:** `GPIB1::20::INSTR` (no `*IDN?`; answers with a reading)
  * **Cryo-con 34:** `GPIB1::23::INSTR`
  * **Keithley 2400:** `GPIB1::24::INSTR`
  * **Keithley 6517B:** `GPIB1::27::INSTR`
  * **Keithley 2182:** address 7 (not seen on recent scans)
  * **Novocontrol Alpha-AN:** `GPIB0::10` on the BDS PC (WinALPHA auto-detect; not SCPI; the launcher sends it only `*IDN?`)
  * **Keysight E4991B:** `GPIB0::17` on the BDS PC (WinALPHA auto-detect)

Free addresses, safest first: 26, 29, 25, 28, 2, 3, 4, 6. Avoid 1, 9, 10, 14, 15, 16, 18 and 22 (other makers' factory defaults, and 15 is an old Lakeshore address). Never assign 0, 21 or 30.

### 9.3 Repository Mirroring

This project is manually backed up weekly to a [GitLab repository](https://gitlab.com/prathameshnium/pica-python-instrument-control-and-automation).

### 9.4 Data File Format

The data file starts with commented header lines (starting with `#`) that hold metadata such as the sample name, the date and the run parameters. These are followed by a row of column names and then the data rows. The example below, from `examples/`, has a single header line; files from current modules carry more.

This structure makes it easy to import the data into various analysis programs like Origin, or to parse it programmatically with libraries like Pandas.

**Example: Ultra Low Resistance (I-V) Module**

```text
# Sample: Low_R_Test_10ohm
Set Current (A),Measured Voltage (V),Resistance (Ohm)
-1.000000e-05,-1.037917e-04,1.037917e+01
-9.797980e-06,-1.017006e-04,1.037975e+01
```
Most other data files generated by PICA follow a similar structure.

### 9.5 Programmatic Surface

PICA is used through its GUI, not as a function library. There is no importable measurement API: each module is a self-contained program. This section lists the small part of the package that *can* be driven from Python or a shell, for scripted launches and tooling.

#### 9.5.1 Entry points

| Call | What it does |
| :--- | :--- |
| `pica-gui` | The launcher (`pica.main_v2:main_advanced`), opened as Advanced Options alone: every module grouped by instrument. Home brings up Quick Select; closing Advanced Options quits. From a source checkout, `python run_pica.py` does the same. |
| `python -m pica.main_v2` | The same launcher (`pica.main_v2:main`) opened on Quick Select (category, module, protocol in three steps). From a source checkout, `python run_pica_v2.py`. |
| `python -m pica.main` or `python tools/legacy_stuff/run_pica_legacy.py` | The outdated classic launcher (`pica.main:main`), kept as the legacy launcher page (also View > Legacy Launcher in the launcher). Lists every module grouped by instrument. |
| `pica-cli` | A text menu (`pica.cli:main`) that runs a module as a subprocess with optional arguments. Kept for legacy headless use; the GUI launcher (`pica-gui`) is the maintained path. |
| `python pica/<family>/<...>/<Module>_GUI.py` | Runs one module directly. Every module is its own program and imports nothing from `pica`. |
| `pica.__version__` | The release number. It lives only in `pica/__init__.py`; `pyproject.toml` reads it from there. |

**Opening a GUI measurement module from a script.** This does the same as clicking the module in the launcher or running its file: the module gets its own Python process and opens on its settings form. GUI modules ignore command-line arguments, so a script cannot pre-fill the form or press **Start**; the user fills in the settings and starts the run in the window. The launcher uses `run_script_process(script_path, argv=None)` for this. It changes into the module's folder, sets `sys.argv`, and runs the file as `__main__`.

```python
from multiprocessing import Process
from pica.main import PICALauncherApp, run_script_process

if __name__ == "__main__":  # required on Windows, where child processes re-import this file
    path = PICALauncherApp.SCRIPT_PATHS["K6221 + 2182A DC Sweep I-V"]
    Process(target=run_script_process, args=(path, [])).start()
```

#### 9.5.2 The module registry

Two dictionaries describe every module without opening it. They are the closest thing PICA has to API metadata.

* `pica.main.PICALauncherApp.SCRIPT_PATHS` maps a module name to the absolute path of its file. It lives in the outdated classic launcher's module but is the registry launcher v2 uses too.
* `pica.module_info.MODULE_INFO` maps the same name to a dict with `what` (what the module measures and how), `instruments` (which instruments it drives), `inputs` (the settings its form asks for) and, for some modules, `note`.

```python
import sys
from pica.main import PICALauncherApp
from pica.module_info import MODULE_INFO

sys.stdout.reconfigure(encoding="utf-8")  # descriptions contain symbols such as Ω and µ

for name, path in sorted(PICALauncherApp.SCRIPT_PATHS.items()):
    info = MODULE_INFO.get(name, {})
    print(f"{name}\n  file: {path}\n  what: {info.get('what', '')}\n")
```

This prints every launcher entry with its file and its full description; it is the quickest way to see the whole protocol set in one place. Launcher v2 shows the full entry, with what the module measures, its instruments and its input fields, on the card that opens when the pointer rests on a module in Advanced Options.

## 10. Citation & Open Source

**Collaborative Ecosystem:**
PICA is open-source ([MIT License](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/LICENSE)) to foster transparency. By providing the source code, the measurement protocols become auditable, ensuring that experimental conditions are reproducible and not hidden behind a proprietary "black box." We encourage other research groups to adapt these scripts for their specific hardware configurations.

For the full preprint, please refer to the [Preprint section](#101-preprint).

### 10.1 Preprint

The full preprint of the PICA software suite, detailing its design, implementation, and applications, is available for review.

*   **Preprint Page:** [https://prathameshnium.github.io/PICA-Python-Instrument-Control-and-Automation/publications/](https://prathameshnium.github.io/PICA-Python-Instrument-Control-and-Automation/publications/)
*   **Direct PDF Download:** [https://prathameshnium.github.io/PICA-Python-Instrument-Control-and-Automation/publications/pica-paper.pdf](https://prathameshnium.github.io/PICA-Python-Instrument-Control-and-Automation/publications/pica-paper.pdf) (alternate link at [Academia.edu](https://www.academia.edu/165176821/PICA_Advanced_High_Precision_Transport_Measurement_Automation_with_Python))


**Citation:**

```bibtex
@software{Deshmukh_PICA_2026,
  author       = {Deshmukh, Prathamesh Keshao and Mukherjee, Sudip},
  title        = {{PICA: Advanced High-Precision Transport Measurement Automation with Python}},
  month        = oct,
  day          = 27,
  year         = 2026,
  publisher    = {Zenodo},
  version      = {1.0.8},
  doi          = {10.5281/zenodo.18377216},
  url          = {https://doi.org/10.5281/zenodo.18377216}
}
```

## 11. Future Development

### 11.1 AC Resistivity (Lock-In)

*Status: Under Development. The first modules have landed and are described in
[§6.11](#611-ac-transport-keithley-6221-ac-current-source) — I-V, frequency
scan and R-T, with either the SR830 or a Keithley 197A as the voltmeter. What
remains is a full measurement campaign against a known sample, and the
verification of the 197A command table against its printed interface manual.*

  * **Instruments:** Keithley 6221 (AC Source) + SRS SR830 (DSP Lock-In Amplifier).
  * **Predicted Resistance Range:** \~ 20 nΩ to 1 MΩ.
  * **Scientific Objective:** Probes frequency-dependent transport phenomena.
  * **Use Case:** Useful for distinguishing between different conduction mechanisms by analyzing the frequency response of the sample's resistance.
  * **Workflow:** The Keithley 6221 provides a precise AC excitation current, while the Lock-In Amplifier (SR830) extracts the signal amplitude and phase with high noise rejection, allowing for accurate ac resistivity measurements.

### 11.2 Standalone Executables

In the future, we also plan to develop executable (`.exe`) versions of the PICA software suite. This will remove the need for users to manage Python environments and dependencies, further simplifying the setup process and facilitating rapid adoption in laboratories.

### 11.3 New Utilities and Analysis Modules
A multi-PID setpoint simulator for CCR and LN2 probes now ships as `pica/utils/PID_Simulator_GUI.py` (v1.0.6). We plan to add more utility modules, such as simple data analysis modules. These additions will help to streamline the entire process from measurement to analysis, making PICA a more self-contained ecosystem.


## 12. Adding a New Instrument

The procedure for adding a new instrument module to PICA is described in the [CONTRIBUTING.md](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/CONTRIBUTING.md#adding-a-new-instrument-module) file. Please refer to that guide for detailed, step-by-step instructions.


## 13. Authors & Acknowledgments

:::{figure} LOGO/UGC_DAE_CSR_NBG.png
:alt: UGC DAE CSR Logo
:width: 150px
:align: center
:::

- **Lead Developer:** [**Prathamesh Deshmukh**](https://www.researchgate.net/profile/Prathamesh-Deshmukh-6)
- **Principal Investigator:** [**Dr. Sudip Mukherjee**](https://www.csr.res.in/Faculty/profile/889/893/Dr.SudipMukherjee) ([archived 1 Nov 2026](https://web.archive.org/web/20261101143946/https://www.csr.res.in/Faculty/profile/889/893/Dr.SudipMukherjee))
- **Affiliation:** [UGC DAE Consortium for Scientific Research, Mumbai Centre](https://www.csr.res.in/Mumbai_Centre), Bhabha Atomic Research Centre, Mumbai, 400 085, Maharashtra, India

*Note: at the centre, PICA runs the ITMS, which provides the Electrical Transport and Broadband Dielectric Spectrometer facilities listed on the [CSR Mumbai user facility portal](https://www.csruserportal.com/Intro/csrMumbaiFacilities) ([archived 1 Nov 2026](https://web.archive.org/web/20261101142758/https://www.csruserportal.com/Intro/csrMumbaiFacilities)).*

### Funding
Financial support for this work was provided under SERB-CRG project grant No. CRG/2022/005676 from the Anusandhan National Research Foundation (ANRF).

## 14. License

This project is licensed under the MIT License - see the [LICENSE](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/LICENSE) file for details.

## 15. Appendix A: Project File Structure

For developers and advanced users, the following reference outlines the PICA directory structure (v1.0.8; test files and assets abridged).

:::{note}
To add a new module to the launcher, register its file in `SCRIPT_PATHS` in
`pica/main.py` (the registry the launcher shares with the outdated classic
launcher), then add it to `CATALOG` in `pica/main_v2.py` so it
appears in Advanced Options, and to `QUICK_CATALOG` in the same file if it also
belongs on the Quick Select screen. Then describe it in `pica/module_info.py`
(three lines: what it measures, which instruments it opens, what it asks for)
— that one entry feeds the hover card, the Ctrl+F search and the "You
enter" line on Quick Select, and a test fails if a catalogue row has no entry
or a launchable program is missing from the search.
:::

```text
PICA (Root Directory)/
    .coveragerc
    .gitignore
    .readthedocs.yaml
    CHANGELOG.md
    CITATION.cff
    CODE_OF_CONDUCT.md
    CONTRIBUTING.md
    LICENSE
    MANIFEST.in
    PICA_Utils_Portable.spec
    README.md
    codecov.yml
    tools/
        pica_utils_portable.py
        legacy_stuff/
            run_pica_legacy.py  <-- Classic launcher (outdated)
    pyproject.toml
    requirements-dev.txt
    requirements.txt
    run_pica.py             <-- Launcher, opens on Advanced Options (as pica-gui)
    run_pica_v2.py          <-- Launcher, opens on Quick Select
    setup.py
    .github/
        workflows/
            build_portable_utils.yml
            build_preprint.yml
            codeql.yml
            docs.yml
            draft-pdf.yml
            lint.yml
            test.yml
    docs/
        Instruments_Manuals_Lists.md
        Novocontrol_GPIB_Runbook.md
        Research_Impact.md
        User_Manual.md
        conf.py
        index.md
        requirements.txt
        robots.txt
    examples/
        Low_R_Test_10ohm_20251218_163101_IV.dat
        examples.md
    paper/
        paper.bib
        paper.md
    publications/
        index.html
    pica/
        cli.py
        main.py                 <-- Classic launcher (outdated); SCRIPT_PATHS used by main_v2
        main_v2.py              <-- Launcher (pica-gui)
        module_info.py          <-- Per-program descriptions, full names + fuzzy search (hover cards, Ctrl+F)
        assets/                 <-- Images, logos, icons
        PPMS/                   <-- PPMS helper utilities
            PPMS_Plotter_GUI.py
            PPMS_SeqVisualizer_GUI.py
            PPMS_TimeEstimator_GUI.py
        cryocon/                <-- Temperature control and sensing (Cryo-con 34)
            Diagnostics_CC34_GUI.py
            Sensor_Curve_Loader_CC34_GUI.py
            Sensor_Curve_Viewer_CC34_GUI.py
            T_Control_CC34_DirectControl_GUI.py
            T_Sensing_CC34_GUI.py
        keithley/
            delta_mode/         <-- Ultra low resistance (K6221 + K2182)
                Delta_RT_K6221_K2182_CC34_Sensing_GUI.py
                Delta_RT_K6221_K2182_L340_Sensing_GUI.py
                Delta_RT_K6221_K2182_L340_T_Control_GUI.py
                Delta_RT_K6221_K2182_L350_Sensing_GUI.py
                Delta_RT_K6221_K2182_L350_T_Control_GUI.py
                IV_K6221_DC_Sweep_GUI.py
                Instrument_Control/
                    Delta_K6221_K2182_L350_T_Sensing_Instrument_Control.py
                    Delta_K6221_K2182_Simple_Instrument_Control.py
            k197a/              <-- Bench DMM logging (K197A)
                Monitor_K197A_GUI.py
                Instrument_Control/
                    Monitor_K197A_Instrument_Control.py
            k2400/              <-- Mid resistance and memristor switching (K2400)
                IV_K2400_GUI.py
                K2400_DirectControl_GUI.py
                Memristor_Endurance_K2400_GUI.py
                Memristor_Retention_K2400_GUI.py
                Memristor_Sweep_K2400_GUI.py
                RT_K2400_CC34_T_Sensing_GUI.py
                RT_K2400_L340_T_Control_GUI.py
                RT_K2400_L340_T_Sensing_GUI.py
                RT_K2400_L350_T_Control_GUI.py
                RT_K2400_L350_T_Sensing_GUI.py
                Instrument_Control/
                    IV_K2400_Loop_Instrument_Control.py
            k2400_2182/         <-- Mid resistance, high precision (K2400 + K2182)
                IV_K2400_K2182_GUI.py
                RT_K2400_K2182_CC34_T_Sensing_GUI.py
                RT_K2400_K2182_L340_T_Control_GUI.py
                RT_K2400_K2182_L340_T_Sensing_GUI.py
                RT_K2400_K2182_L350_T_Sensing_GUI.py
                RT_K2400_K2182_T_Control_GUI.py
                Instrument_Control/
                    IV_K2400_K2182_Instrument_Control.py
            k6221_2182/         <-- Ultra low resistance, separate GPIB (non-Delta, 9 GUIs)
            k6221_k197a/        <-- AC transport with a DMM (K6221 + K197A)
                Frequency_Scan_K6221_K197A_GUI.py
                IV_AC_K6221_K197A_GUI.py
                RT_AC_K6221_K197A_CC34_T_Sensing_GUI.py
                RT_AC_K6221_K197A_L340_T_Control_GUI.py
                RT_AC_K6221_K197A_L340_T_Sensing_GUI.py
                RT_AC_K6221_K197A_L350_T_Control_GUI.py
                RT_AC_K6221_K197A_L350_T_Sensing_GUI.py
            k6517b/
                High_Resistance/ <-- High resistance (K6517B)
                    IV_K6517B_GUI.py
                    RT_K6517B_CC34_T_Sensing_GUI.py
                    RT_K6517B_L340_T_Control_GUI.py
                    RT_K6517B_L340_T_Sensing_GUI.py
                    RT_K6517B_L350_T_Control_GUI.py
                    RT_K6517B_L350_T_Sensing_GUI.py
                    Instrument_Control/
                        IV_K6517B_L350_T_Control_Instrument_Control.py
                        IV_K6517B_Simple_Instrument_Control.py
                Pyroelectricity/ <-- Pyroelectric current and poling (K6517B)
                    Polling_K6517B_GUI.py
                    Pyroelectric_K6517B_L340_GUI.py
                    Pyroelectric_K6517B_L350_GUI.py
                    Instrument_Control/
                        Current_K6517B_Simple_Instrument_Control.py
                        Poling_K6517B_Instrument_Control.py
                        PyroDataVisualization_Simple_Instrument_Control.py
                        Pyroelectric_K6517B_Working_Instrument_Control.py
        keysight/               <-- Capacitance and dielectric (E4980A)
            CV_KE4980A_GUI.py
            Correction_OpenShort_E4980A_GUI.py
            Field_Step_Freq_Scan_E4980A_GUI.py
            Frequency_Scan_E4980A_GUI.py
            PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI.py
            PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py
            PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py
            PPMS_Sync_Freq_Scan_CC34_E4980A_GUI.py
            PPMS_Sync_Freq_Scan_E4980A_GUI.py
            PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py
            Step_Frequency_Scan_E4980A_GUI.py
            Step_Frequency_Scan_L340_E4980A_GUI.py
            Temprature_Scan_E4980A_GUI.py
            Temprature_Scan_L340_E4980A_GUI.py
            Temprature_Scan_Passive_CC34_E4980A_GUI.py
            Temprature_Scan_Passive_E4980A_GUI.py
            Temprature_Scan_Passive_L340_E4980A_GUI.py
            Time_Scan_Dielectric_E4980A_GUI.py
            Instrument_Control/
                CV_KE4980A_Simple_Instrument_Control.py
        lakeshore/              <-- Temperature control and sensing (L350 / L340)
            Sensor_Curve_Loader_L340_L350_GUI.py
            Sensor_Curve_Viewer_L340_GUI.py
            Sensor_Curve_Viewer_L350_GUI.py
            T_Control_L340_DirectControl_GUI.py
            T_Control_L340_RangeControl_GUI.py
            T_Control_L340_Step_GUI.py
            T_Control_L340_Step_GUI_advanced.py
            T_Control_L350_DirectControl_GUI.py
            T_Control_L350_RangeControl_GUI.py
            T_Control_L350_Step_GUI.py
            T_Control_L350_Step_GUI_advanced.py
            T_Sensing_L340_GUI.py
            T_Sensing_L350_GUI.py
            Instrument_Control/
                T_Control_L350_Simple_Instrument_Control.py
        lockin/
            sr830/              <-- AC transport with a lock-in (K6221 + SR830)
                AC_Resistivity_K6221_SR830_GUI.py
                Comms_SR830_GUI.py
                Frequency_Scan_K6221_SR830_GUI.py
                IV_AC_K6221_SR830_GUI.py
                RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py
                RT_AC_K6221_SR830_L340_T_Control_GUI.py
                RT_AC_K6221_SR830_L340_T_Sensing_GUI.py
                RT_AC_K6221_SR830_L350_T_Control_GUI.py
                RT_AC_K6221_SR830_L350_T_Sensing_GUI.py
                Instrument_Control/
                    Comms_SR830_Instrument_Control.py
        novocontrol/            <-- Broadband dielectric (Alpha-AN)
            Alpha_GPIB_Diagnostic_32bit.py
            Alpha_VISA_Diagnostic_64bit.py
            Diagnostics_AlphaAN_GUI.py
            Frequency_Scan_AlphaAN_32bit_GUI.py
            Frequency_Scan_AlphaAN_GUI.py
            CV_AlphaAN_GUI.py
            Correction_OpenShort_AlphaAN_GUI.py
            Step_Frequency_Scan_AlphaAN_GUI.py         (+ _L340_)
            Temprature_Scan_AlphaAN_GUI.py             (+ _L340_)
            Temprature_Scan_Passive_AlphaAN_GUI.py     (+ _L340_, _CC34_)
            Instrument_Control/
                AlphaAN_FreqScan_Instrument_Control.py
                CV_AlphaAN_Simple_Instrument_Control.py
        pfeiffer/               <-- Pressure logging (TPG 361)
            Pressure_Log_TPG361_GUI.py
        tektronix/              <-- Function generator (AFG 3022B)
            Function_Gen_AFG3022B_GUI.py
        utils/                  <-- Scanners, diagnostics, plotters and calculators
            Diagnostics_Comms_Interfaces_GUI.py
            Diagnostics_Connected_Devices_GUI.py
            Diagnostics_Full_System_GUI.py
            Diagnostics_Python_Env_GUI.py
            Diagnostics_System_Info_GUI.py
            GPIB_Instrument_Scanner_GUI.py
            GPIB_Lifeline_CLI.py
            GPIB_Scanner_32bit_CLI.py
            GPIB_Scanner_32bit_GUI.py
            GPIB_VISA_InterfaceTest_Simple_Instrument_Control.py
            GUI_Basic_Format.py
            List_Maker_GUI.py
            MD_Ratio_Calculator_GUI.py
            Ohms_Law_Calculator_GUI.py
            Memristor_Analysis_GUI.py
            PE_plotter.py
            PID_Simulator_GUI.py
            PlotterUtil_GUI.py
            Quick_Calc_GUI.py
            SCPI_Console_GUI.py
            Time_Utility_GUI.py
            Unit_Converter_GUI.py
            VISA_Instrument_Scanner_GUI.py
            parser.py
    tests/                      <-- Automated test suite (pytest, mocked VISA)
        conftest.py
        test_*.py               (111 files)
```