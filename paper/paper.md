---
title: 'PICA: Advanced High-Precision Transport Measurement Automation with Python'
tags:
  - python
  - hardware control
  - automation
  - pyvisa
  - condensed matter physics
  - cryogenics
  - scpi
  - instrumentation
authors:
  - name: Prathamesh Deshmukh
    orcid: 0009-0008-3278-0837
    affiliation: "1,2"
  - name: Sudip Mukherjee
    orcid: 0000-0003-4734-9157
    affiliation: "1,2"
    corresponding: true
    email: sudipm@csr.res.in
affiliations:
  - name: UGC-DAE Consortium for Scientific Research, Mumbai Centre, Bhabha Atomic Research Centre, Mumbai, 400 085, Maharashtra, India
    index: 1
    ror: 04cmez398
  - name: Savitribai Phule Pune University, Ganeshkhind Road, Pune, 411 007, Maharashtra, India
    index: 2
    ror: 044g6d731
date: 7 November 2026
bibliography: paper.bib

---

# Summary

High-precision, low-noise transport measurements are essential for advancing research in spintronics and materials characterisation. To enable such progress, highly precise and accurate automation software is required. PICA (Python-based Instrument Control and Automation) is a modular open-source software suite designed to automate advanced transport measurements for electronic devices and material samples. PICA is a graphical application for standard laboratory workstations. 
It provides an extensible, unified graphical user interface (GUI)-based standalone program to coordinate high-precision instruments, specifically ultra-low current source (DC/AC) units, nanovoltmeters, high-resistance electrometers, impedance analyser/precision LCR meters, and temperature controllers. Built on the robust Python scientific ecosystem, PICA leverages community standard libraries as an alternative to licensed commercial software for instrument control.
A central dashboard launches each measurement module in its own process, so a hung instrument or driver cannot freeze the dashboard or the other modules, and most modules acquire data in a worker thread so that their windows stay responsive. This allows the system to perform automated protocols, including temperature-dependent wide ranges of resistance measurement ($10^{-8}$ to $10^{16}$ Ω, the combined specified operating range of the Keithley 6221/2182 delta-mode system and the Keithley 6517B electrometer), current-voltage (I-V) characterisation, capacitance/dielectric characterisation and pyroelectric current measurement. In PPMS experiments the temperature and magnetic field are set on the Quantum Design PPMS, and PICA reads the probe thermometer at each point.

# Statement of need

Advancements in experimental physics and device manufacturing depend on the precise characterisation of material properties under extreme physical conditions (e.g. low temperature and high magnetic/electric fields). For automating experiments, researchers usually choose between expensive proprietary graphical programming environments and developing custom measurement scripts, often on top of libraries such as PyVISA and PyMeasure.

PICA is designed for experimental physicists and materials scientists who measure electrical resistance, current-voltage curves, dielectric response, and pyroelectric current as functions of temperature, frequency, and magnetic field, and who require validated measurement protocols that can be executed without writing or modifying source code.

# State of the field

While powerful ecosystem libraries such as PyVISA [@grecco2023pyvisa] and PyMeasure [@pymeasure_2025] provide the foundational drivers for instrument communication, they are fundamentally software libraries that require the user to write and maintain code, creating a barrier to entry for researchers requiring direct data acquisition without the overhead of developing and maintaining a custom codebase.
PICA addresses this gap by functioning as a turnkey application rather than as a library. It offers a "ready-to-run" graphical interface that abstracts the underlying control logic, allowing experimentalists to focus on data acquisition without needing to develop custom software scripts for the supported hardware configurations.

Main features:

* **Accessibility:** A user-friendly GUI dashboard that allows researchers without coding experience to configure and run a complex measurement protocol immediately using the suite's pre-packaged measurement modules.

* **Fault Tolerance:** PICA prevents hardware timeouts or driver crashes from freezing the main dashboard by isolating control logic from the user interface, which is a critical advantage over single-threaded scripts.

*  **Headless scripts (legacy):** Command-line (CLI) versions of the core measurement protocols, maintained less often than the GUI modules, allow researchers to utilise PICA's measurement protocol and logic for headless automation or integration into other workflows without GUI overhead.

*  **Operational Transparency:** Unlike a black box solution, each measurement module in PICA shows a real-time, time-stamped log of its readings, status and errors (for example `[10:05:25] T: 300.000 K | R: 1.2345e+02 Ω | V: 1.2345e-03 V`), and its instrument commands can be read in its single self-contained module file, thereby aiding debugging, ensuring the scientific reproducibility of experimental results, and allowing researchers to verify measurement protocols and troubleshoot hardware instantly.

*  **Open Source Extensibility:** PICA's modular design allows researchers to easily integrate new instrument drivers or experimental protocols by copying the verified module closest to their task and editing its instrument commands. This ensures that the software remains adaptable, allowing researchers to extend support for their unique instrument configurations.


# Research impact statement

PICA's architecture is designed to be highly configurable, enabling users to readily adapt it to their specific requirements and to implement user-defined protocols in addition to the standard measurement protocols already provided. It eliminates the need for reconfiguring the measurement setup to achieve comprehensive characterisation, enabling continuous operation across the full range from ultra-low-resistance measurements (with the current reversal technique effectively removing constant offsets and improving the signal-to-noise ratio) for superconductors to high-impedance electrometric measurements for high-band gap insulators (covering 24 orders of magnitude in resistance), using a single unified framework.
Pyroelectric measurement performed using an electrometer enables a highly sensitive characterisation of ferroelectric phase transitions by detecting extremely small pyroelectric currents, with a resolution on the order of $10^{-15}$ A. The impedance analyser enables the characterisation of dielectric anomalies over the frequency range from 20 Hz to 2 MHz and is utilised for magnetocapacitance/magnetodielectric and photoinduced characterisation across a wide variety of multiferroic systems. Thus, the primary objective of PICA is to serve as a robust software platform that enables advanced high‑precision characterisation of materials.

The system is currently validated with the following hardware: the AC-DC current source (Model: 6221, Keithley), the Nanovoltmeter (Model: 2182, Keithley), the Electrometer (Model: 6517B, Keithley), the DC Source Measure Unit (Model: 2400, Keithley), the impedance analyser (Model: E4980A, Keysight), and the temperature controllers (Models: 350 and 340, Lake Shore; Model: 34, Cryo-con). 
Modules for the Novocontrol Alpha-AN dielectric analyser, the Stanford Research SR830 lock-in amplifier and the Keithley 197A multimeter are under development.
While the current implementation drives specific instruments, the underlying framework is highly customisable. Researchers using different hardware models need only replace the specific SCPI (Standard Commands for Programmable Instruments) commands with their instrument equivalent commands to utilise the suite.

* **Operational Validation:** PICA's protocols are actively used for transport measurements at cryogenic temperature using a laboratory-built, custom-designed, multifunctional cryostatic probe in conjunction with the Physical Property Measurement System (PPMS, DynaCool, Quantum Design) (temperature range: 5 to 380 K; magnetic field: up to 14 T) at the UGC-DAE Consortium for Scientific Research, Mumbai Centre, where PICA runs the Electrical Transport and Broadband Dielectric Spectrometer facilities listed on the centre's [user facility portal](https://www.csruserportal.com/Intro/csrMumbaiFacilities) ([archived 1 Nov 2026](https://web.archive.org/web/20261101142758/https://www.csruserportal.com/Intro/csrMumbaiFacilities)), validating the software's core architecture in a real-world research environment and providing a stable, tested foundation for the university and researchers to build upon. Data acquired with PICA have been presented in peer-reviewed work that cites PICA [@mukherjee2026memristor].


# Software design

PICA is built on a modular architecture characterised by self-contained modules, ensuring future extensibility. This design allows individual measurement protocols to be modified independently or added without impacting the core system stability.


### Process Isolation and Concurrency 

Unlike simple script-based automation, PICA decouples the User Interface (UI) from the instrumentation control logic. It utilises Python's standard `multiprocessing` library to spawn isolated processes for measurement tasks.

* **Stability:** If an instrument hangs or a communication bus times out, the isolated process can be terminated safely without freezing the main GUI or losing previous data.

* **Responsiveness:** The `tkinter`-based frontend remains responsive for live data plotting (using `matplotlib` [@hunter2007matplotlib]) even while the backend waits for hardware triggers. NumPy [@harris2020numpy] is used for array handling in the plotting and analysis code.

* **Data Integrity:** Experimental data integrity is prioritised through a "write on acquisition" strategy. Each point is written to a `CSV` file as it is acquired; most modules flush the file after each point, and the newer modules also force it to disk with `os.fsync()`, so recorded points survive a program crash and, in those modules, a power failure.

### Hardware Abstraction Layer

PICA utilises **PyVISA** [@grecco2023pyvisa] to abstract the low-level communication protocols (GPIB, USB, Ethernet). Each measurement module follows the same initialisation and shutdown sequence:

1. **Connection Verification:** A built-in "VISA (Virtual Instrument Software Architecture) Instrument Scanner" queries the bus (`*IDN?`) to map the connected instrument addresses.

2.  **Instrument Reset Protocol:** To eliminate the influence of all previous experiments, all stored data, instrument buffers, and existing settings or configurations are explicitly reset, thereby providing a clean initial state before each measurement.

3.  **Graceful Shutdown:** A "Safety Shutdown Routine" logic ensures that sources are ramped down to zero and heaters are disabled safely, even if the software is interrupted unexpectedly.

### Testing

To ensure measurement reliability, all modules for validated hardware were thoroughly tested with the corresponding hardware. Additionally, to facilitate development without constant access to physical instruments, PICA includes a testing suite that uses `pytest`. Its roughly 4,500 test cases run the real module code against fake instruments that record every command sent, allowing verification of backend logic streams, class structure, and command sequences in a continuous integration environment.

# AI usage disclosure

The core instrument-control algorithms, measurement protocols and primary programs were designed and written by the authors before any AI assistance was used. In later development, Gemini (Google, model: gemini-2.5-pro) and Claude (Anthropic) assisted with code generation and refactoring, tests against mocked instruments, user-interface improvements and documentation. The authors defined every measurement protocol and its instrument-level control: command sequences, timing, ramp rates and shutdown behaviour. For new modules, the AI tools worked from existing hardware-verified PICA modules as reference implementations, so the suite itself served as their context. The correctness of hardware control can only be confirmed on the physical instruments, and every change was reviewed, run and understood by a maintainer.
For this manuscript, Gemini and Claude were used only for language and grammar editing. All AI-generated content was rigorously reviewed and validated by the authors, who retain full responsibility for the accuracy and integrity of this work.

# Acknowledgements

We acknowledge the financial support provided under the SERB-CRG project grant No. CRG/2022/005676 from the Anusandhan National Research Foundation (ANRF), a statutory body of the Department of Science and Technology (DST), Government of India.


# References
