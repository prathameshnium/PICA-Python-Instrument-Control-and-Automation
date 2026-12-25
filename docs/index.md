---
myst:
  html_meta:
    description: "PICA is an open-source Python suite for laboratory instrument control and automation — GPIB/VISA and SCPI orchestration of Keithley, Keysight, Lake Shore, Cryo-con, Novocontrol, Stanford Research, Tektronix and Pfeiffer instruments for cryogenic transport, resistivity, I-V, dielectric, and pyroelectric measurements."
    keywords: "PICA, Python instrument control, laboratory automation, lab automation software, measurement automation, open source, GPIB, PyVISA, PyMeasure, SCPI, Keithley, Keysight E4980A, Lakeshore 350, Cryo-con, Novocontrol, cryogenics, transport measurements, resistivity, I-V characterization, dielectric spectroscopy, impedance spectroscopy, pyroelectric current, temperature control, condensed matter physics, materials science"
---

# PICA Documentation

PICA (**Python Instrument Control and Automation**) is a modular, open-source Python suite for automating high-precision transport measurements. It supports a resistance range spanning **24 orders of magnitude** (10 nΩ – 10 PΩ), pyroelectric current detection down to 1 fA, and capacitance spectroscopy from 20 Hz – 2 MHz.

[![GitHub Release](https://img.shields.io/github/v/release/prathameshnium/PICA-Python-Instrument-Control-and-Automation)](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/blob/main/LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.18377216.svg)](https://doi.org/10.5281/zenodo.18377216)
[![Read the Docs](https://img.shields.io/readthedocs/pica-python-instrument-control-and-automation/latest?logo=readthedocs&logoColor=white)](https://pica-python-instrument-control-and-automation.readthedocs.io/en/latest/)

---

## Quick Start

**Recommended: install from PyPI**

```bash
pip install pica-suite
```

**conda-forge (coming soon):** PICA has been submitted to conda-forge ([review in progress](https://github.com/conda-forge/staged-recipes/pull/35555)). Once it is available, `conda install -c conda-forge pica-suite` will also work (Python 3.11 or newer). Until then, use pip.

**Or install from source** (inside a clone of the repository):

```bash
pip install .
```

Then launch the GUI:

```bash
pica-gui
```

It opens on Advanced Options, every module on one screen (the Home button brings up Quick Select). To open on Quick Select instead, run `python -m pica.main_v2`. The outdated classic launcher is still reachable from View > Legacy Launcher (v1, outdated).

**Platforms:** Windows 10/11 is fully supported and used daily with real instruments. On Linux, installation, the test suite and every GUI are verified; measurements against real instruments are not yet verified. macOS has not been tested.

---

## Key Features

- **Unified GUI** — Single launcher for all measurement modules
- **Wide resistance range** — 10 nΩ to 10 PΩ across four hardware configurations
- **Real-time plotting** — Live visualization during acquisition
- **Process isolation** — each measurement program runs in its own process, so a hung or crashed program does not take down the launcher
- **Open source** — MIT licensed, fully auditable SCPI commands

---

## Getting Help

- [Full User Manual](User_Manual.md)
- [Try PICA Without Instruments](User_Manual.md#35-try-pica-without-instruments)
- [GitHub Issues](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/issues)
- [Releases](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/releases)
- [Preprint](https://prathameshnium.github.io/PICA-Python-Instrument-Control-and-Automation/publications/)
- Listed in: [Python lab automation landscape](https://pymeasure.github.io/python-lab-automation-landscape/) (PyMeasure)

---

```{toctree}
:maxdepth: 3
:caption: Contents

User_Manual
Instruments_Manuals_Lists
Research_Impact
```