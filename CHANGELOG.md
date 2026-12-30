# Changelog

All notable changes to PICA are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Each release is also on the [releases page](https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/releases).

## [Unreleased]

### Added
- **Cryocon 34 Diagnostics v1.2**: a checklist of what is verified on the lab unit and what is still to check, printed by a button and at the end of every log. New opt-in Settings test (writes each loop setting with the loops off, reads it back, restores it), a sensor-dropout watch, loop 2 and `SYSTEM:HTRREAD?` probes, and an over-temperature summary. The STOP test no longer engages loop 2, sends `CONTROL` only after its settings read back, never restores a setpoint into an engaged loop, and cleans up if it is interrupted.
- **Lakeshore CCR Temp Control v2.4, controller and heater selectors**: runs with LS350 + LS340, LS350 only, or LS340 only (Loop 1 heats, sensors A and B logged). The heater selector picks Out 1, Out 2 or both on the LS350. If the heating LS340 stops answering, PICA keeps retrying at longer intervals until Stop. The Parameter API sets the new lists like any other field; the zone/fixed choice is now the field `PID mode`. LS340 heating is tested against a simulated instrument only, not yet on the CCR.
- **Full System Diagnostics** (`pica/utils/Diagnostics_Full_System_GUI.py`): guided all-in-one diagnostic wizard that runs Python Environment, System and Drivers, Communication Interfaces, Connected Devices and Drivers, and the read-only VISA Instrument Scanner sequentially step by step (or all remaining in order), merging every finding into a copyable and saveable `.txt` or `.json` complete context report. Wired into Tools → Diagnostic Tools, Advanced Options, PICA Utils (`Ctrl+U`), and `Ctrl+F` search; honours `--measurement-active` to keep active runs safe.
- **Keithley 6221 + 2182 (non-Delta, separate GPIB)**: 9 new modules in `pica/keithley/k6221_2182/` (I-V, R vs. Time, L350/L340/CCR T-Control and T-Sensing, and CC34 T-Sensing).
- **VISA Instrument Scanner** (`pica/utils/VISA_Instrument_Scanner_GUI.py`): standalone live-streaming VISA/GPIB scanner kept alongside the classic GPIB scanner.
- **Delta Mode filter controls** (`pica/keithley/delta_mode/`): pre-start status check, logging, and checkboxes for 2182 Analog (`LPAS`, default OFF), 2182 Digital (`DFIL`, default ON), and 6221 Averaging (`SENS1:AVER`, default OFF), plus non-output SCPI probes in `Diagnostics_K6221_Compliance_GUI.py`.
- **Hidden-desktop test runner** (`tools/run_tests_hidden.py`): runs the whole suite, with the real-window tests (`PICA_REAL_WINDOWS=1`), on an invisible Windows desktop so no windows pop up on screen. Output goes to a log in the temp folder (its path is printed), and a test stuck for more than 5 minutes dumps its stack into the log. Windows only; elsewhere it runs pytest normally. Beeps are not silenced.
- **CCR modules, LS340 A/B in the main data file** (#53 L): every CCR data file ends with `T_ColdHead_LS340A (K)`, `T_SampleStage_LS340B (K)` and `LS340_Dropout`, plus a header line naming the module, version, sensor mapping (A = cold head, B = sample stage) and companion files.
- **CCR modules, LS340 dropout recovery** (#53 I): a lost LS340 writes NaN plus `LS340_Dropout = 1` and never stops the run. After 3 failed readings it tries device clear, `*CLS`, then closing and reopening the session (with `*IDN?` re-checked), backing off from 30 s up to 300 s. It never sends `*RST`.
- **CCR modules, diagnostics and metadata** (#53 M): `<data>_diagnostics.csv` (LS350 T and setpoint, outputs, heaters and ranges, LS340 A/B and status, zone, handover, dropout flag, events) replaces `<data>_LS340.csv`. `<data>_metadata.json` is written at Start and completed at the end: times, end status, program and PICA versions, all parameters, `*IDN?` strings, sensor mapping and passive mode.
- **CCR diagnostics, extra columns**: the shared diagnostics file can take extra module columns after its fixed ones (no extras, no change). The CCR step frequency scans (E4980A and Alpha-AN) use this to keep their wide diagnostics: Step, Target_K, Phase, Ramp_Goal_K, Ramp_Rate_K_min, Heater1_W, Heater2_W, Freq_Hz, D and Analyzer_Status. The heating CCR modules (T-Control, Delta, K2400, K2400+K2182, K6517B, E4980A and Alpha-AN T-scans) add Heater1_W and Heater2_W, computed from readings they already take, so no extra instrument queries.
- **CCR parameter API and PICA Console** (#53 X, experimental): every `_CCR` module accepts `--set "Field=value"`, `--cmd "A=1; B=2; start"`, `--start`, and a dry run `--check [--json]` that fills a hidden window and starts nothing. Values go through the same widgets, validation and Start button as typing them. Without a `--` flag a module opens exactly as before. **PICA Console** (Tools menu) previews a pasted command (target module, each field old and new, fill only or fill and Start) before launching it.
- **External Parameter API runner (`pica/utils/parameter_api_runner.py`)**: drives mapped non-CCR GUIs (`python -m pica.utils.parameter_api_runner <module> --set/--cmd/--check/--list-modules`) without editing measurement files. `--start` is fail-closed via `START_ALLOWLIST` (empty by default until bench-verified; exit codes: `0` ok, `1` check/apply error, `2` bad arguments or blocked `--start`). **PICA Parameter API Console** now previews and launches CCR, mapped non-CCR, and utility modules.
- **Temp. Step Freq. Scan (CCR, L350 + L340)** (#53 T, experimental): E4980A and Alpha-AN editions. At each temperature setpoint, the LS350 dual-heater ramp stabilises the sample, then a full frequency sweep runs. Same CCR files as the other CCR modules, plus a stabilisation summary and one file per setpoint.
- **Data Stitching tool** (#53 U, experimental): merges columns from several files on a common key column (e.g. LS350 resistance files with LS340 temperature files) by Exact, Tolerance or opt-in Interpolation matching. Sources are opened read-only, output always goes to a new file, and every copied value is re-read and verified against its source. A report is saved next to the output.
- **Delta Mode R vs. Time** (#53 V, experimental): K6221 + 2182A Delta Mode at a fixed current against elapsed time, with a display-only running average, an optional duration limit and an optional read-only LS350 temperature column.
- **CCR Passive modules, Cooling / Natural warming switch**: every CCR Passive edition (Lakeshore, Delta Mode, K2400, K2400 + 2182, K6517B, E4980A, Alpha-AN) has a "Passive mode" choice, locked during a run. The measurement is identical; the choice is written as `# Passive mode: <choice>` as row 2 of the data file (so every data row in these files moves down by one row), sets the optional auto-stop direction, and sets the banner and log wording ("PASSIVE COOLING ..." / "PASSIVE NATURAL WARMING ...").
- **CCR modules, "Big readout:" selector** (#53 N): all 18 CCR modules can show the LS350 sample sensor, LS340 A (cold head) or LS340 B (sample stage) as the large live temperature. Display only: the data file, its headers and the LS350 control input do not change; the LS350 reading moves into the LS340 card it swaps with.
- **Plotter Utility v2.2, drop points**: leave chosen points of the active file out of the plot by data row (e.g. `5, 12, 40-45`; data row 1 = the first row below the column names), with Restore and Clear. The file itself is never changed. Saving a figure with points dropped also writes `<figure>_dropped_rows.txt` next to it, listing what was left out.
- **Launcher double-launch prompt** (#53 S): clicking Launch for a module this launcher started that is still running asks "<module> is already running. Launch another?"; Yes always launches.
- **CCR modules (Lakeshore 350 + 340)** (#53, Sections E and F): Lakeshore CCR Temp Control (both LS350 heaters, Output 2 below 6 K, matched-power handover to Output 1) and Lakeshore CCR Temp Monitor (passive cooldown, live K/min), plus CCR heating (T control) and CCR cooling (T_Sensing) editions of Delta Mode R-T, K2400 R-T, K2400 + 2182 R-T, K6517B R-T, E4980A Temp. Scan and Alpha-AN Temp. Scan. LS340 sensors A and B go to a separate `_LS340.csv` side log. The K2400 editions keep Rear/Front terminals (and 2/4-wire sensing on the K2400-only pair). None has run on the CCR yet; zone values are untested starting points.
- **E4980A frequency scan**: "Custom bands" in Advanced Options (up to 10 From-To, Step bands; shared points measured once).
- **Launcher v2 Advanced Options**: one row per measurement with a ▶ button per controller; typo-tolerant Filter box; Measure / Rig / Controller / Temperature chips; All at once / By category / Grid views; Recently used rail.
- **Dielectric Time Scan (continuous)**: E4980A-only module that sweeps the frequency list until Stop, time-stamping every point; temperature is matched later from the PPMS log.
- **Keithley 2400 I-V GUI**: Front/Rear terminal selection, 2-wire/4-wire sensing, and `-Max to Max` sweep mode.
- **Lakeshore 350 / 340 Range Control**: PID control updates, dual-heater option on the Lakeshore 350, and CCR PID support.
- **PPMS Dielectric Master (E4980A / L350)**: cooling-branch support alongside warming.
- **Launcher v2**: continuous temperature/pressure logging toggled by a long press on Reload.
- **Launcher v2 – System Under Use** (#53, Section G): a borderless centered system-first hero (`CCR — Closed-Cycle Refrigerator`, `Multifunctional Probe (MFP / PPMS)`, `LN2 Probe`, `All Systems`) with a quiet inline Temperature Controller picker in the subtitle (CCR defaults to Lake Shore 350 & 340; MFP / PPMS defaults to Cryo-con 34 with all three controllers available; LN2 Probe defaults to Lake Shore 340 with all three controllers available; All Systems starts with an empty controller filter). Narrows the Quick Select dropdowns and needed-instrument chips, preserves still-valid selections on switch, and persists the choice per PC in `pica/launcher_system.json` (git-ignored). Quick Select now also lists the Lakeshore 340, Cryo-con 34, and PPMS L340 temperature variants; Advanced Options stays unfiltered.

### Changed
- **CCR Temp Control**: `Send HTRSET 1` compares the limit read back with the one sent and says so in the log and the banner if they differ.
- **CCR heating, better records of a run** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules): `<data>_metadata.json` now has `heater_settings` (zone table or fixed settings, Out 1 current limit and power, ramp rate and rate table, the new tick boxes, lag guard, TLIMIT read and written, curve limit, mode of outputs 3 and 4) and `heater_changes`: time, elapsed seconds and the values sent for every zone change, handover, upshift, live zone table, fixed setting and ramp rate change (500 at most, further ones are counted). The file is written again at each change, so a crashed run keeps them. If the disk fails or needs more than 1 s, the rest is written at the end of the run. The diagnostics file has four new last columns, `Active_P`, `Active_I`, `Active_D` and `Active_MOUT_pct`: the values last sent to the heater in use, `NaN` when no heater is on. The main data file is unchanged. In CCR Temp Control, notes use `;` instead of `,`, and a sensor status with two parts is written with `;` in all CCR programs, so that the plotter keeps every row. The "TLIMIT is off" warning appears once instead of twice in the dielectric programs. Tested with a simulated controller only.
- **CCR heating, ramp rate that depends on the temperature** (new box **Change the ramp rate with temperature**, off by default, in the 8 CCR ramp programs; the two step frequency scans set a rate for each step already): during the whole ramp the program uses the lower of the asked rate and the rate table, for example `50:1, 65:0.5, else:0.5`, and changes it 0.5 K past each bound. Each change starts from the present setpoint, which is read twice, so the setpoint does not jump. A lost command is tried again at the next reading. The rate does not change while the lag guard has paused the ramp or in the hold at the target. With the box off every command is the same as before.
- **CCR heating, warning when Out 1 is too weak** (all 10 CCR heating programs): at Start, a line in the log and in the status says when the ramp will probably stop below the target with the compressor on, for example "this ramp may stop near 60 K (estimate)" with 25 W. The estimate comes from runs in our CCR. It never blocks a run. Tested with a simulated controller only.
- **CCR heating, two new options for the heater** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules; both boxes are off by default, and then every command is the same as before):
  - **Match P and MOUT to the current limit**: the zone table is taken as made for 1 A, and P and MOUT of Out 1 are multiplied by 1/limit (by 1/limit squared when the LS350 display is set to power). For example P 30 and MOUT 10 % become P 17.3 and MOUT 5.77 % at 1.732 A, so the heater reacts with the same watts per kelvin. The table on the screen does not change; the log shows what was sent. Out 2 is never changed. In CCR Temp Control, `Copy present PID from controller` turns the values back into those for 1 A.
  - **Keep heater power at a zone change**: when two zones have the same heater and range but another PID, MOUT is shifted so that the heater power does not jump, and then goes slowly to the MOUT of the new zone. If the heater output cannot be read, the MOUT of the zone is used and the log says so.
  - An output that was off now gets its setpoint ramp before its range, so that it does not start with an old setpoint. Tested with a simulated controller only.
- **CCR heating, current of every heater range** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules): the line under the zone table shows the current next to the power, for example `Out 1: R5 = 1 A (25 W), R4 = 316 mA (2.5 W)`, from the limit read back from the LS350, and all five ranges appear when the mouse is on a range. Out 2 has no current setting in the LS350 (0.1 A at most, 0.25 W into 25 ohm): for less, choose a lower range. The LS340 shows Loop 1 in the same way and takes its 50 V limit into account. The heater facts (current, power, voltage, load, codes) are comments in the programs, with manual name, section and page. No command to an instrument changed.
- **CCR programs, a wrong reply can no longer mean "heater off"** (all 18 CCR programs): the answer to `RANGE?` must be one digit from 0 to 5. Before, a late answer to another question, such as `+000.0` from `HTR?`, was read as range 0. Now the bus is cleared once and the range is asked again; if the answer is still wrong, it counts as a failed reading. The heater status (`HTRST?`) is checked in the same way. In CCR Temp Control the Safety Max cutoff now also works while another reply is missing or wrong, as in the other programs. Tested with a simulated controller only.
- **CCR heating, zones can be changed during a run** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules): **+ Add** and **- Remove** stay active during a run. Nothing is sent before **Apply live**; until then the window shows "Changed, not applied yet". Apply live checks the whole table first and names the wrong row next to the button ("Not applied: Row 2: ..."); the old table then stays active and the run goes on. If the output, range, PID and MOUT of the present zone stay the same, nothing is sent to the heater, a finished Out 2 -> Out 1 handover is not undone, and a range upshift or a MOUT ramp-down goes on. Two neighbouring rows with the same settings, as in the default preset at 6 K and 18 K, no longer cause any command. The LS340 names and **Swap A/B** are locked during a run, locked text boxes turn grey, a preset logs the other settings that it changes, and **Start** and **Stop** (and **Pause**, **Skip**) are always in view at the bottom of the left side. Tested with a simulated controller only, bench check pending.
- **CCR heating, Out 1 current limit in the GUI** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules): every CCR heating window now shows the live Out 1 current limit read from the LS350 (`Out 1 limit: <x> A = <W> on R5 (read from the LS350 at HH:MM)`, or `not read yet` before the first read or after a disconnect/failed read) alongside `Out 2: 0.1 A at most (0.25 W), fixed by the LS350; choose a lower range for less` (hidden in LS340-only mode), and adds an opt-in **Change Out 1 current limit** control (OFF by default; CCR Temp Control reuses section 4) with **Max current** (`0.707 A`, `1 A`, `1.414 A`, `1.732 A`, `User`), **User current (A)** (0.1 to 1.732 A, starting at 1.0 A; `Read HTRSET` in CCR Temp Control copies the stored User current only when User is active), live power preview while typing, and an optional **Heater rated for (W)** guard (always editable when idle on an LS350) checked before connecting and against the LS350 read-back at Start even with the box off (and before `Send HTRSET 1`, which also requires both ranges to read back 0). With the box off, `HTRSET 1,` is never written; when on, `apply_out1_limit()` parses `HTRSET? 1` strictly, refuses non-25 ohm setups, writes nothing when already at the requested limit, turns both heaters off (`RANGE 0` read back) before writing, waits 0.15 s, checks read-back (warning clearly when a write is unconfirmed or did not stick, stopping the start cleanly with both heaters off, files closed, and no pop-up), and computes full-scale watts from the read-back. This limit stays in the LS350 after the run, also for other programs. Start also logs a PID/MOUT scaling note above 1 A and a note when the LS350 reports power display; all new fields are locked during a run and exposed via the Parameter API (`--check` writes nothing). Tested with a simulated controller only, bench check pending.
- **CCR heating, safe temperature limits by default** (all 10 CCR heating programs bumped one patch version; shared block updated in all 18 CCR modules): Safety Max / Safety Cutoff defaults to 315 K across all CCR presets (the LN2 preset keeps 340 K) and **LS350 TLIMIT** is ON by default. At Start before any heater goes on, `apply_tlimit()` reads `TLIMIT?` first, writes `floor(Safety Max)` only when the instrument limit is 0 or higher, never raises a lower limit, and verifies read-back (stopping the start cleanly with both heaters off and no pop-up if read-back differs). `start_warnings()` logs read-only checks for TLIMIT at or below target, curve upper end (`INCRV?`/`CRVHDR?`), limits on other inputs, and active outputs 3/4, putting the first two on the status line; unticking **LS350 TLIMIT** writes nothing, passive programs are unchanged, and LS340-only mode sends nothing to an LS350. Tested with a simulated controller only, bench check pending.
- **CCR heating, new default preset for compressor-on operation** (all 10 CCR heating programs; shared block updated in all 18 CCR modules): the default preset is now Out 1 only on R5 (P 30, I 10, D 0, MOUT 10 %) at all temperatures so PID and MOUT do not change at 6 K or 18 K and Out 2 stays off (0.25 W on Out 2 reached only about 3.5 K with the compressor on); the old dual-heater and Out 1 presets remain selectable by name. In CCR Temp Control, the default ramp rate is now 1 K/min (was 1.5) and LS350 Fixed mode defaults to the same Out 1 setting while LS340-only mode keeps its old Fixed settings (P 2, I 2, D 0, MOUT 0, R5); preset descriptions and info text note that 75 W depends on the current limit. Tested with a simulated controller only, bench check pending.
- **Dependencies are pinned to exact versions** (`pyproject.toml`, `requirements.txt`), so a new release of a package no longer changes PICA by itself. PyMeasure is 0.15.0: 0.16.0 reads Keithley 6517B replies in a different way, so an overflow or volts after a power cut could be saved as a resistance or current, and its Keithley 2400 driver was rewritten. If you have 0.16.0, run `pip install pymeasure==0.15.0`. Python 3.15 is not supported for now: PyMeasure 0.15.0 needs pandas 2, which has no Python 3.15 package.
- **Alpha-AN programs checked against the manual** (*Alpha-A User's Manual*, Novocontrol, Issue 7/2019 Rev. 3.5; page numbers below). Tested with a simulated analyzer only, not yet on the hardware.
  - **C-V**: when DC bias plus AC peak passes 4.15 V, the V1 input is AC coupled (`IAC=1 1`) and read back before any voltage is applied; the ZG4 cannot measure more than 4.24 V with DC coupling and gives no warning (pp. 85-87, 107). In that case each bias step waits at least 2 s, frequencies below 1 Hz are refused and below 1 kHz warned (tan delta may be off by up to about 0.5/f). The log and file header say which coupling was used. C-V files measured above about 4 V bias with earlier versions should be checked.
  - **C-V Start dialog**: says when AC coupling will be used, the lowest usable frequency and which frequencies lose accuracy.
  - **Load-short calibration**: done for the chosen wire mode, which is set and read back first; the Alpha keeps separate data for 2-, 3- and 4-wire (pp. 81, 106). Earlier versions always calibrated 2-wire.
  - **All calibrations**: the result is taken from `ZTSTAT?` (p. 138), so a failed calibration is no longer reported as done and an out-of-limits one shows a warning. The generator is parked before you are asked to reconnect the sample or the cables; between the short and the 100 ohm standard it is not, as in the manual (p. 187). Nothing is sent while a calibration runs.
  - **Open correction**: measured with the cables off the ZG4, as in the manual (pp. 82-84), not with the empty cell connected. New file format `PICA_ALPHAAN_ZOPEN v2`; v1 files are refused.
  - **Very low frequencies**: the wait for one point now covers 18 signal periods + 60 s (was 4), enough for the 4 to 6 periods and the current-range changes in the manual (pp. 89-90, 122). Lowest frequency 3 uHz (p. 103), was 30 uHz.
  - **Error codes**: all codes of Tab. 22 (pp. 170-171) are explained in the log.
  - **Parameter API**: limits match the analyzer (3 Vrms, 3 uHz to 20 MHz, bias +/-20 V, integration time 1000 s).
- **E4980A programs, clearer status warnings**: a non-zero measurement status is now named with what to do, e.g. status 3 "signal source overloaded ... lower the AC voltage" (User's Guide, Edition 16, p. 265 and 446-447). Log text only; data files and checks are unchanged.
- **Launcher v2, Cite PICA dialog**: redesigned as a tabbed card (**APA**, **BibTeX**, **Methods**) with a fixed-size citation box, one primary **Copy** button, **Save .bib…**, a **DOI** bar, and an optional switch to the OSF preprint citation (`10.17605/OSF.IO/7QK2S`).
- **Launcher v2**: separates **Ultra-Low Resistance (~1 µΩ – 100 MΩ)** (separate GPIB) from **Delta Mode** (RS-232 linked), adds safe **Relaunch PICA** (blocked while measurement windows are open), adds a **Folder** button per module in `Ctrl+F` search, extracts standalone `GPIB_Address_Book_GUI.py`, and wires the Instrument Status panel / VISA Instrument Scanner.
- **Fast `*IDN?` scan**: all 18 CCR modules stream `*IDN?` replies (900 ms timeout, skipping secondary GPIB addresses, early-stop, soft green confirmed highlight, VISA Scanner button) and log silent instruments as `[no reply]` instead of red errors; the 5 non-CCR Lake Shore T-control GUIs also skip secondary GPIB addresses and report `[no reply]`.
- **CCR LCR modules (E4980A, Alpha-AN)**: Scan VISA also queries `*IDN?` and auto-selects the LCR meter, Lakeshore 350 and Lakeshore 340; an address picked by hand is kept.
- **CCR Passive modules**: larger live temperature readouts (LS350 34 pt, LS340 A/B cards 15 pt).
- **Launcher**: a newly launched module window opens in front of the launcher instead of behind it.
- **Renamed** (#53 P, O): "Delta Mode I-V Sweep" is now **K6221 + 2182A DC Sweep I-V** (it is a single-polarity DC sweep, not Delta mode; the old key still works as an alias), and the CCR "Cooling" editions are now **CCR Passive** (launcher labels, module window titles and the `# Sample:` data-file header line).
- **PPMS Sync Freq Scan (T-step) and Dielectric Master** (#53 A, B): Setpoint-agnostic mode is on by default; the T-step modules start the first `.seq` ramp (initial cooldown) at 3 K/min.
- **Launcher v2** (#53 Q): the selected system and controller are shown as accent-coloured text, with no box behind them.
- **Faster module launch**: a pre-imported spare process; launched modules no longer import Tk or the launcher.
- **CI**: docs-only changes skip lint, tests and CodeQL; uv caching and job timeouts.
- **GitHub release zip** excludes screenshots and logos, like the PyPI package.
- **Docs**: User Manual 3.4 is now a full develop-from-source walkthrough (virtual environment per shell, Linux packages, editable install, tests, flake8, building the docs); the README says NI-VISA is not needed for the tests.
- **Quick Calc**: the decimal result is now the large answer, with the exact fraction (where there is one) shown smaller beside it; `_` works as a short name for `ans`; Shift+Up copies the line above. a very small result (for example 1e-15) is no longer shown as the fraction 0/1.
- **Classic launcher script** moved to `tools/legacy_stuff/run_pica_legacy.py`.
- **Docs**: README, User Manual and docs home page note that PICA has been submitted to conda-forge ([staged-recipes #35555](https://github.com/conda-forge/staged-recipes/pull/35555)); pip stays the install route until it is accepted.

### Fixed
- **CCR heating: a handover no longer ends the run as a false heater trip** (all 10 CCR heating programs; the shared code is the same in all 18 CCR modules). In the lab (29 Dec 2026, Lake Shore 350, firmware 1.7) 4 of 4 changes from Out 2 to Out 1 stopped the run. Likely, not proven: this controller lets only one output use a sensor input, so setting up the new output switched the old one off. Tested with a simulated controller only, bench check pending.
  - Handover: the old output is switched off before the new one is set up.
  - Start: the output that will heat first is set up last, so that it keeps its sensor input.
  - Zones with both outputs on one input are checked at Start by asking the controller. If it did not accept both, the run does not start and the heaters stay off. A live zone table with such a zone is refused unless this check passed; the run goes on with the old table.
  - CCR Temp Control: the same check for fixed settings. Changing the output with live fixed settings gives the new output its sensor input and starts its ramp from the present temperature; before, it did not ramp. A start error after the heaters were touched gives a beep and a red status text instead of a pop-up.
- **K6517B, damaged replies** (16 programs): in the lab on 23 and 29 Dec 2026 the 6517B's replies arrived with characters doubled (`KKEITHHLLEY`, `++22.644167E+09`), so runs did not start or logged `nan`, and on 24 Dec some 5.4e3 ohm points were saved as 5.4e33. The programs now open it with a line feed as terminator, as Scan & Identify in the CCR programs always did: in the lab 0 of 40 replies were damaged with it, 40 of 40 without. The 11 GUI programs also (1) ask for the name five times and say "replies arrive damaged" instead of "wrong address"; (2) treat a reading with a doubled character as a missed reading, never as a value; (3) in the programs that use the voltage source, ask `:OUTP?` after switching it on and do not start if it is off; (4) send no device clear while the source is on, unless `:OUTP?` gets no answer: on 29 Dec the source was off after it in 4 of 4 runs; (5) ramp to 0 V before the clear at the end of a run. The CCR programs no longer log "source 0 V / OFF" when nothing was sent. The launcher and the scanners ask a garbled 6517B again with a line feed. The terminator is confirmed in the lab (quick fix of 29 Dec, one 22-minute run); the rest is tested on simulated instruments only.
- **PICA also runs with PyMeasure 0.10.0** (32 Keithley 2400 and 6517B programs), so a lab PC with that older version needs no package change; 0.15.0 stays the pinned version. With 0.10.0 the check that refuses volts saved as ohms or amps after a 6517B power cut never saw the reply (8 programs), a closed Keithley link stayed open until Python dropped it, and a damaged reply to the error query at Start could end in a timeout or never end. The Python Environment check now accepts both versions. Nothing changes with 0.15.0. Tested on simulated instruments with the lab PC's package versions, not yet on the hardware.
- **Alpha-AN programs, no more noise saved as valid data after a short power cut**: a restarted Alpha measures at 0 V and still calls the point valid (seen on the instrument on 28 Dec 2026). Every Alpha-AN program now asks for the generator voltage (`ACV?`) after each point. A point taken at 0 V is not used: the console says so, all settings are sent again and the point is measured again (at most 3 times, then it is discarded and the run goes on); the C-V programs also ramp the DC bias back in the usual steps. If the check cannot work on an instrument, it says so and stays off until the next Start. The step frequency scans (L350, L340) now also read the temperature and check Max Temp and the 340 K limit at every reconnect attempt. Voltages below 2 mV are checked by the frequency instead, because `ACV?` shows only three decimals. Tested with a simulated analyzer only.
- **CCR heating, step and passive scans with the Alpha-AN** stopped at Start with `need to escape, but no escapechar set` on Python 3.10: the Alpha ends its ID text with an invisible NUL character (lab logs of 23 Oct and 28 Dec 2026), and it could not be written to the data file. The measuring programs that use the Alpha through 64-bit VISA (15) now remove it from the ID text and from the status text after a failed point, and the Alpha diagnostics window from its headline. Commands to the Alpha and measured data do not change. Tested with a simulated Alpha that answers like the real one, not yet on the bench.
- **After the lab tests of 28 Dec 2026** (checked on simulated instruments, not yet on the bench):
  - *K6517B, 8 programs*: zero correction after `*RST` was refused with error -200 because no reading had been taken. One reading now comes first, and "Zero Correction Complete" appears only if the meter accepted it.
  - *Delta Mode, 8 programs*: a console warning when the 6221 is at its voltage limit (open current lead) or the 2182 overflows, with what to check. The run goes on and the data files do not change. A late status number (`136`, `1`) is no longer read as volts.
  - *Delta Mode L340/L350 T-Control and CCR*: no device clear after a missed reading any more, since it ends a running Delta (6221 manual p. 8-4). The check that the 6221 is off waits up to 5 s: it needs 2.4 s after an abort.
  - *K2400, 22 programs*: the lab 2400 keeps an unread reply and gives it to the next question. Old replies are now dropped at Start, after a missed compliance answer and before the output-off check. If that fails, the output is not called off and the next reading is `nan`, never an older value. The three memristor programs send nothing to another instrument at the 2400's address.
  - *K6221 DC and AC programs*: a late reply is dropped (device clear, at most 1 s) before the next question.
  - *K6221 DC Sweep*: the time estimate uses the measured 5.65 s per point plus the step delay.
  - *Diagnostics*: exact version pins are read, so a wrong PyMeasure is reported; no more "GPIB will not work" while a driver loads; the Keysight 82357B is listed under GPIB adapters.
- **K2400 Direct Control**: if switching the output off fails at Disconnect or when the window is closed, a warning box, the console and the status line say that the output may still be on; before, it said "Output switched off". Tested on a simulated 2400 only.
- **CCR step frequency scan v1.1 and passive scan v1.4.1 with the Alpha-AN**: the same reconnect as in the heating scan. In the step scan a silent Alpha could keep the heaters on for more than 3 minutes without a check of the safety cutoff; now at most 13 s apart during a reconnect in simulation (60 s for the command that finds the Alpha silent, 2 minutes or more if it dies during a point, so tick "LS350 TLIMIT"). The step scan measures a missed frequency again. In all three programs (heating scan v1.4.3) a very late answer of the Alpha no longer spoils every later reconnect, and a late "OK" no longer hides a generator that refused to switch off at Stop. Tested with a simulated Alpha only.
- **CCR heating scan with the Alpha-AN v1.4.2**: after a missed point PICA reconnects to the Alpha and sets it up again with the Start settings, until it is back or Stop; since 23 Dec 2026 all later points were NaN after a lost link or a restart of the Alpha. The ramp and the temperature log go on meanwhile, and the safety cutoff is checked during a reconnect (at most 13 s apart in simulation; longer if the Lake Shore 350 is silent too). In all three CCR programs with the Alpha-AN no point is taken before the Alpha is completely set up again; before, points could be measured with reset settings (0 V, two-wire) after a reconnect that failed part way. Tested with a simulated Alpha only.
- **Memristor Sweep, Endurance and Retention (Keithley 2400)**: if the output could not be switched off at the end, the last message, the status, the title and (when the window is closed during a run) a warning box say OUTPUT NOT CONFIRMED OFF; before, the last message was always "Output is OFF". Closing the window asks only once. Tested on a simulated 2400 only.
- **R-T heating with the Lake Shore 350 (Keithley 2400, 6221 + 2182, Delta Mode, 6517B)**: Start refuses more than 350 K as Safety Cutoff (heating) or Start Temp (cooling), as the E4980A and Alpha-AN heating scans already do; before, a typing mistake such as 3200 K was accepted. The parameter tool `--check` uses the same limit. A run to 350 K with a cutoff above 350 K is no longer possible in these four.
- **PPMS Sync Fscan, exported `.seq`** (3 programs): the PPMS now stays at the first setpoint for the plan's Initial wait (one more timed `WAITFOR` at step 1). Before, it went on while PICA was still in its initial sleep, so the first setpoints were never scanned; export older files again. With an Initial wait of 0 the file is as before. A log warning appears if the Initial wait differs from the Initial sleep of the run. Waits like "inf" or "nan" are refused. Not yet run on a PPMS.
- **CCR Temp Control v2.4.1, tripped heater**: after an open or shorted heater, `TLIMIT` or a power cut had switched the heater off, the next zone, handover or range change switched it on again. The run now stops, both heaters are switched off and read back, and a red banner says why, as in the five CCR resistance programs that heat. A range is never sent to an output that went off by itself, also not by a retried heater change or "Apply live". "Apply live" in fixed mode drops a zone change that was not finished. Tested with simulated instruments only.
- **CCR dielectric programs with the E4980A** (3 programs): if a DC bias was used, it is read back as off at the end. If that is not confirmed, a red banner says so and the window stays open once. After a reconnect that failed, Stop opens a new link and switches the bias off. A run without DC bias shows no such alarm. Tested with simulated instruments only.
- **6517B I-V, Polling and pyroelectric (Lakeshore 340)**: after a lost link, a second close or a new Start with a silent 6517B no longer turns "output off not confirmed" into "Output is OFF"; the warning stays until a shutdown is read back. The Lakeshore 340 heater is read back as off at the end, as with the 350. The poling script waits up to 10 s for its final reading. Tested with simulated instruments only.
- **CCR R-T with Keithley 2400, 2400 + 2182 and 6221 + 2182** (6 programs): the source is read back after Stop and tried once more. If it is not confirmed off, the banner, the console and a warning at window close say so; before, a source that ignored the command was called clean, and the 6221 programs showed "RUN FINISHED". Tested with simulated instruments only.
- **CCR heating with Delta Mode, Keithley 2400, 2400 + 2182, 6221 + 2182 and 6517B, and CCR Temp Control**: after an automatic heater range 4 to 5 change, a return below 18 K used the P of range 4 on range 5, about 3 times too strong. P and a fixed MOUT are now rescaled, as the dielectric CCR programs already do. In all 10 heating programs a zone change that has to be repeated keeps its heater range. Tested with simulated instruments only.
- **CCR dielectric scans with the Alpha-AN** (3 programs): if the generator is not confirmed off, the banner says so and the window stays open once. After a lost link that did not come back, Stop opens the Alpha once more to switch it off; before, this was called clean. Tested with a simulated Alpha only.
- **R-T windows with a 2182 (non-Delta 6221 + 2182 and 2400 + 2182; L350, L340 and CC34, 10 modules)**: the window no longer stands still during a 2182 reading (about 4 s, up to 30 s if the 2182 was silent). The reading is started, and its reply is fetched when the 2182 reports it is ready, so the shared GPIB bus stays free: Stop acts at once, and in the T-control modules the safety cutoff is checked every second meanwhile. If the serial poll does not work with an adapter, `*ESR?` is used instead. Data files are unchanged. **Delta T-control (L350, L340)**: the cutoff is checked before the 6221 is asked, and a silent 6221 is given up after 10 s (25 s before). Stop followed by a quick Start can no longer leave two measuring loops running (these two and the four 6221 + 2182 Lake Shore modules). Tested on a simulated bus only.
- **K6221/2182 I-V Sweep v1.8** (`IV_K6221_DC_Sweep_GUI.py`): checks that the instrument is a 6221 before anything is written to it. The 2182 now makes a new, repeat-filtered reading for each point; before, earlier points could be mixed in, so an up/down loop could show a false hysteresis. A point takes about 3 to 6 s. Overflow and missed readings are saved as NaN, three missed in a row end the sweep, and a last column `Compliance` (1 / 0 / ?) is added. Compliance must be 0.1 to 105 V. Closing the window waits until the output is off. Tested on a simulated 6221 and 2182 only.
- **Delta Mode, negative current**: all 8 Delta modules refuse a negative Apply Current at Start and say why (the 6221 switches between +I and -I by itself). Six of them accepted it before; by the 6221 manual the value is out of range, so the source could have stayed at its 1 mA default. Delta is also no longer armed when the 6221 answers -222 (out of range) to the current or the compliance.
- **Alpha-AN passive T-scans (Lakeshore 350, 340 and Cryocon 34)**: a data file open in Excel no longer holds up the other files. Its rows wait and are written when it is free; if it is still locked at Stop they go to a `_RESCUED_` file next to it. Rows that cannot be saved at all (disk full, share gone) stay in memory and are tried again at the next Start and when the window closes.
- **Alpha-AN frequency scan, 32-bit**: after a reset it also waits through a GPIB timeout, not only through "no listener", and each transfer waits at most 3 s instead of up to 100 s.
- **Alpha-AN programs, wrong address**: no device clear goes to an instrument before it has identified itself as the Alpha.
- **Alpha-AN heated T-scans (Lakeshore 350 and 340)**: the console warns at Start when a point below 0.3 Hz delays the temperature check.
- **Alpha-AN diagnostics (window, 32-bit and 64-bit tools)**: an instrument that does not identify itself as an Alpha gets `*IDN?` and nothing else, and is named in the result.
- **6517B Polling**: the meter is put in its amps function (20 mA range) before the output goes on. `*RST` left it in volts; if zero check was also off (the two Keithley manuals disagree on that), its input is nearly an open circuit and a sample wired from V SOURCE HI to INPUT was hardly poled. Tested with simulated instruments only.
- **6517B I-V and R-T with Cryocon 34**: an overflow (no measurable current) is saved as NaN. It used to end the I-V sweep, and in the Cryocon program to restart the 6517B at every point. The I-V sweep asks once more after one late or damaged reply; a second miss still ends it with the output off. Tested with simulated instruments only.
- **6517B, all programs outside the CCR pair**: nothing but `*IDN?` is sent to another instrument, or one that does not answer, at the 6517B's address. In the window programs a late reading at Stop no longer gives a false "output not confirmed OFF" warning. After a power cut volts can no longer be saved as amps (pyroelectric) or as ohms (I-V, R-T, CCR too). Pyroelectric: the heater goes off before the 6517B is shut down. R-T L340 T-Control: new last column `LS340 Reading Status`. Tested with simulated instruments only.
- **6517B R-T and pyroelectric, SR830 R-T, heated E4980A T-scans (Lakeshore 340 and 350)**: a late or damaged meter reply (E4980A: an incomplete one) is one missed reading (NaN) and no longer ends the run. A 6517B overflow is saved as NaN, and the pyroelectric programs keep the temperature of that row. Tested with simulated instruments only.
- **K6221 + 2182 I-V**: closing the window while the 2182 does not answer waits until the 6221 is off and read back, without freezing, and warns if that is not confirmed. Tested with simulated instruments only.
- **K2400, K2400 + 2182 and K6221 + 2182 R-T with Lakeshore 340, 350 or Cryocon 34** (15 programs): the source is read back after Stop. If it is not confirmed off, also after a Stop while the link is lost, the console and the plot title say so, and closing the window warns. Before, there was no clear warning. Tested with simulated instruments only.
- **K2400 R-T with Lakeshore 340 or 350 (T-Control and T-Sensing)**: a Keithley 2400 reply that comes after its timeout can no longer shift every later voltage by one question until Stop. The 2400 is cleared after a missed answer and its output is checked before the next reading. Tested with simulated instruments only.
- **PPMS Dielectric Master**: refuses a final cooldown too short to catch a first Fscan step near base.
- **E4980A frequency scan**: a lost link, a power cut of the meter or a damaged reply no longer ends the sweep. The meter is set up again and the same frequency is measured again after 1, 2, 5, 10, 30, then every 60 s until Stop. If the DC bias cannot be read back as off at the end, a warning says so. Tested with a simulated meter only.
- **E4980A step frequency scans (Lakeshore 350, 340 and CCR), heated and passive T-scans (Lakeshore 350 and 340, Cryocon 34), CCR T-scans and C-V**: after 10 s or more without a point, and after every failed one, the meter is asked whether it is still in R-X mode. If it was switched off and on while a setpoint was reached, it is set up again; before, its Cp-D numbers were saved as R and X. A set-up that is interrupted half way is never measured with (also PPMS and Field Step programs). Tested with a simulated meter only.
- **E4980A step frequency scans (Lakeshore 350 and 340), Field Step scan and frequency scan**: a full or lost disk or a locked file no longer ends the run. Rows wait in memory and are written when the file is free, or go to a `_RESCUED_` file at the end. If that fails too, the banner says ROWS NOT SAVED and they are tried again at the next Start and when the window closes. Tested with a simulated meter only.
- **E4980A, all scan programs**: a reply without its status number is measured again instead of saved as good, and with a delay per frequency of 10 s or more the R-X mode is checked after the delay too. Tested with a simulated meter only.
- **E4980A step frequency scans (Lakeshore 350 and 340)**: while the meter does not answer, and during a pause inside a sweep, the temperature is still read and logged, and the maximum-temperature and 340 K stops still act. Tested with simulated instruments only.
- **E4980A PPMS Dielectric Master, T-scan** (3 programs): after the meter had not answered for a while, the first point was saved with the temperature from before the outage (at 2 K/min, 2 K off after a minute and 120 K after an hour). The temperature is now read again before the point is repeated. In all 6 E4980A PPMS programs a row never gets a temperature older than 60 s any more; it gets a new reading or `NaN`.
- **E4980A PPMS programs and Field Step scan** (7 programs): the meter is asked for its mode after any 10 s without a point, for example a pause, and after every failed point. A meter switched off and on meanwhile could have its Cp-D numbers saved as R and X.
- **E4980A C-V** (window and simple script): after a reconnect the point waits its settle delay again, and the measurement and its bias and current monitors are repeated together.
- **E4980A warm-up**: the data sheet gives its accuracy only 30 minutes after switch-on (pages 3 and 10). Points taken in the first 30 minutes, also after a power cut during a run, can be less accurate.
- **E4980A passive T-scan (Lakeshore 350)**: a lost link keeps the points already measured; the 400 K stop is checked with a second reading.
- **Passive T-scans, E4980A and Alpha-AN with Cryocon 34 or Lakeshore 340, Alpha-AN with Lakeshore 350**: the same second reading before the 400 K stop. The two E4980A ones also keep the points measured before a lost link.
- **A locked data file no longer loses rows or stops a run** (25 more programs: frequency scans, C-V, I-V, AC resistivity, SR830 and 197A monitors, Alpha-AN step scans and heated T-scans, pyroelectric). Rows are kept in order and written once the file is free, or to a `_RESCUED_` file at the end. In the E4980A and Alpha-AN frequency scans a locked file used to leave the DC bias or AC signal on until Stop.
- **"Output is OFF" / "bias 0 V, off" only after a read-back**: K2400, K2400 + 2182, K6221 + 2182 and K6221 DC sweep I-V, E4980A C-V and dielectric time scan. Otherwise they say NOT CONFIRMED.
- **R vs. Time and Delta Mode R vs. Time**: a silent meter no longer ends the run after 3 misses. The console and the status line say so, the values are NaN, and it is asked again at growing intervals until Stop.
- **A lost link no longer ends a run** (42 LS350/LS340 programs outside the CCR set, heating and passive: Delta, K2400, K2400 + 2182, K6221 + 2182, K6517B, pyroelectric, SR830 and 197A AC R-T, E4980A and Alpha-AN T-scans, Range Control, Step, Step advanced, Temp Monitor). PICA tries again after 1, 2, 5, 10, 30, then every 60 s until Stop. While the controller is silent its heater stays as it was; no command could reach it, so set its own temperature limit (`TLIMIT`) for unattended heating. If only the meter is silent, temperature is still logged (measured value = NaN) and the cutoffs still act. Nothing is switched on again by itself; the E4980A and Alpha-AN are set up again with the Start settings.
- **CCR heating programs** (10 modules): the same retry until Stop instead of ending after 3 misses. The dwell time starts afresh after a gap. A heater that went off meanwhile (power cut, `TLIMIT`) still ends the run.
- **CCR heating, heater switch near 6 K**: a command lost during the switch is remembered and the switch is finished at the next reading. The old heater is read back as off before the new one goes on, so both are never on together. Settings the LS350 refuses three times end the run.
- **Cryocon 34 Direct Control v1.6**: live polling asks in the background, so the window no longer freezes while the instrument does not answer.
- **Passive CCR programs keep trying** (8 modules): when the LS350 stops answering, the run no longer ends after 3 misses. PICA tries again after 1, 2, 5, 10, 30, then every 60 s until Stop. In the five Keithley ones a silent meter is also asked again at growing intervals while temperature is still logged (measured value = NaN); nothing is switched on again by itself. The Cryocon 34 T-scan and Temp Monitor also resume while the sensor shows dashes.
- **CCR heating, "Lag pause" box** (off by default): if the heater output changed while the ramp was paused, the setpoint went straight to the final target. It now stays held, and pause and resume act on both outputs in a zone that heats with both. A pause or resume that was not sent is logged and tried again.
- **Cryocon Temp Monitor**: after a lost link, nothing is logged until the channel is confirmed to be in Kelvin again.
- **Data file open in another program**: the K2400, K2400 + 2182, K6221 + 2182, K6221 + 197A, Delta sensing and K6517B LS350/LS340 programs, the Temp Monitors and the heated E4980A T-scans hold the rows and write them once the file is free, or to a `_RESCUED_` file at Stop. In the heated E4980A T-scans a locked file could stop the end-of-run heater-off from being reached.
- **Rows from the previous run**: E4980A T-scans and Temp Monitors no longer write readings left over at Stop into the next run's file.
- **"Output is off" is now checked** (8 K6221 + SR830 programs, K6221 + 197A CC34): the last message comes after the shutdown and says "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL" when `OUTP?` or the heater read-back does not confirm it.
- **LS340 T-scans (E4980A, Alpha-AN)**: "Heater OFF" is shown only when `RANGE?` reads back 0.
- **Lakeshore 350 / 340 Direct Control**: live polling stops with a log line when the instrument does not answer, instead of freezing the window. The heater is left as it is.
- **Keithley 2182 filter in the K2400+2182 and non-Delta K6221+2182 modules**: the digital filter now repeats (10 new conversions per reading) with its window off, so small voltage steps are no longer averaged into the next point and a noisy signal cannot keep restarting the filter (2182/2182A User's Manual, 2182A-900-01 Rev. B, p. 3-9 and 3-12). Points take a few seconds longer; the 2182 reply timeout is 30 s. Not yet run on hardware.
- **Delta Mode compliance command** (8 programs in `pica/keithley/delta_mode/`): the compliance limit is now sent as `SOUR:CURR:COMP`, the command in the 6221 manual, instead of `SOUR:DELT:PROT`, which the manual does not list (6220/6221 Reference Manual, 622x-901-01 Rev. C, p. 3-17 and p. 14-8: 0.1 to 105 V, default 10 V; Delta commands: p. 5-31). Compliance values other than the 6221 default of 10 V may not have taken effect before.
- **CI hang in the launcher double-launch test**: under `PICA_REAL_WINDOWS=1` the test's fake process had no pid, so a real error dialog opened and CI waited forever. Fixed in the test.
- **CCR modules, version lines**: Delta and Lakeshore CCR modules 2.3, K2400 / K2400 + 2182 / K6517B 1.3, E4980A and Alpha-AN T-scans 1.4.
- **CCR Passive modules, auto-stop direction**: the optional stop temperature only worked for a cooldown (`T <= stop T`). It now follows the Passive mode: Cooling stops at `T <= stop T`, Natural warming at `T >= stop T`. The field is renamed "Stop at T (K, opt)"; left blank, the run logs until Stop, as before.
- **CCR modules, plot and address**: Start clears the previous run's curve, and a stale address is cleared after Scan / Identify instead of staying selected.
- **Delta Mode passive R-T (Lakeshore 350 / 340)**: the plot no longer freezes on a second Start.
- **CCR modules, swapped VISA address** (pre-lab checks): a CCR module that finds the wrong instrument at an address now closes it without sending any shutdown, ramp-down or output-off commands. Covers the Delta Mode pair (K6221 `*IDN?` check, no `SOUR:SWE:ABOR` / `SOUR:CLE:IMM`), the K6517B pair (no ramp-down or `OUTP OFF`) and the E4980A pair (the instrument is only kept after `*IDN?` passes, so no bias or display writes).
- **K2400 + 2182 modules (all 8)**: replaced `wait_for_srq()` with polled `:TRAC:CLE` + `:READ?`, fixing immediate `Measurement aborted` failures.
- **Launcher v2 Home Recent**: restored the Home Recent modules list.
- **CCR K6517B editions**: Zero Check (`:SYST:ZCH ON`) is switched back on after `OUTP OFF` at shutdown, protecting the electrometer input between runs; the header pill now reads `HIGH-R` instead of `LOW-R`.
- **CCR Delta Mode editions**: the safety cut-off is checked before the idle, lag-watchdog, MOUT-bleed and handover logic, and the `ERROR`, `COMPLETE` and `SAFETY CUTOFF` banners are no longer overwritten by the next status update.
- **CCR Lakeshore Temp Control**: in fixed mode with only Output 2 on, the setpoint query, lag watchdog and saturation checks now follow Output 2 instead of falling back to Output 1; switching an output off in a live fixed-mode edit clears its range / MOUT state and stops the MOUT bleed.
- **CCR Alpha-AN editions**: sample names are restricted to ASCII and the save location is checked before connecting, so a non-ASCII name can no longer crash the WinDETA (`cp1252`) export after `*RST`; Stop no longer reports `COMPLETE` or opens run files (passive edition).
- **CCR modules, run controls**: the **When done** options are disabled while a run is active (T-control editions), Stop no longer ends as `COMPLETE` (E4980A, Alpha-AN) and ramp, zone, window and stop-temperature entries reject `nan` / `inf`.
- **Frequency scan modules (E4980A, Alpha-AN)**: UI layout and colours.
- **Frequency scan Y-axis picker** (#53 J): its text was drawn white on white while it had focus, so it looked blank until the first point; it now stays readable, and R, X, Cp, G, D are listed first.
- **Launcher v2 dropdowns**: a Quick Select (or any launcher) dropdown that opened under a resting mouse pointer moved the highlight to the row under the pointer, so the arrow keys started from the wrong item. Rows now highlight only when the mouse actually moves.
- **Source distribution**: Python bytecode caches (`*.pyc`, `__pycache__`) are excluded; 1.0.8's sdist shipped one by accident.
- **Docs**: broken and outdated links fixed (project web page moved to GitHub Pages; PEP 8, Zenodo and Codecov links updated).


## [1.0.8] - 2026-10-27

### Added
- **Alpha-AN modules (experimental)**: C-V, calibration (REF, load-short, open), temperature-step frequency scan (Lakeshore 350 / 340), dielectric temperature scan with T control (Lakeshore 350 / 340) and T sensing (Lakeshore 350 / 340, Cryo-con 34), all writing WinDETA-compatible files. Not yet run on hardware.
- **Alpha-AN frequency scan**: custom comma-separated frequency list (range-checked, 3e-5 Hz to 20 MHz) with a List Maker button; greyed out unless chosen.
- **Alpha-AN frequency scan**: third preset, the E4980A list (377 pts, 40 Hz - 2 MHz); 115 pts stays the default.
- **Alpha-AN frequency scan, 64-bit edition**: runs through 64-bit VISA (Keysight or NI), next to the 32-bit `gpib-32.dll` edition.
- **Alpha-AN temperature-step frequency scan**: frequency list dropdown (E4980A list by default, 115 pts, 40 pts or a custom list).
- **Alpha-AN modules**: a button that copies the console output, for pasting into a bug report.
- **Alpha-AN Diagnostics (read-only)**: one-button VISA check (Python bitness, programs holding the bus, VISA resources, `*IDN?` and `INTTYP?` at the given address) in the Diagnostic Tools, now a small window instead of a console.
- **Connected Devices and Drivers (read-only)**: new diagnostic for "I plugged it in and nothing sees it". Asks Windows about every USB / COM / LAN device (connected, driver installed, driver running, error code), lists COM ports with their owners and third-party driver packages, and reports which devices appeared or disappeared between two runs.
- **Ohm's Law Calculator**: type any two of V, I and R, the third (and the power) is worked out as you type, each with its own unit picker.
- **Plotter Utility**: "Comment lines at top" box, detected on load and editable per file, with an Auto button to go back to the detected count.
- **Instrument Status**: a Secondary addresses Show / Hide switch hides the copies a Lakeshore 340 / 350 answers on all 31 GPIB secondary addresses (applies from the next Reload; off by default).
- **Docs**: Programmatic Surface section in the User Manual, a Research Impact page, a Read the Docs badge and a uv install tip in the README.

### Changed
- **Faster launcher start**: pyvisa, matplotlib and Pillow are imported only when first needed, the logos ship pre-scaled, the launcher window appears once, after its first layout, and a launched module no longer imports tkinter, Pillow and the launcher just to start.
- **Instrument Status**: the scan table fills in as each address answers, with how long each one took, instead of after the whole scan.
- **Smaller PyPI package**: the wheel is 3.3 MB, down from 9.9 MB in 1.0.7. The README screenshots and unused logos no longer ship in the package, and scipy is no longer a required dependency (PICA never imported it).
- **New PICA icon** in the title bar and taskbar of every PICA window.
- **Alpha-AN frequency scan**: window shows the edition (32-bit or 64-bit); REF calibration explains itself before starting; the per-point wait scales with the measurement time, so slow low-frequency points no longer time out.
- **Launcher**: `pica-gui` and `python run_pica.py` now open launcher v2 as Advanced Options alone (every module on one screen, with the Instrument Status window). A Home button brings up Quick Select; closing Advanced Options quits; the standalone VISA/GPIB scanner is no longer auto-opened at startup. `python run_pica_v2.py` and `python -m pica.main_v2` still open on Quick Select.
- **Classic launcher**: outdated, kept as the legacy launcher page (View > Legacy Launcher (v1, outdated), `tools/legacy_stuff/run_pica_legacy.py` or `python -m pica.main`).
- **Quick Calc**: matching brackets coloured by nesting level; matplotlib loads in the background so the window opens at once.
- **Plotter Utility and PPMS helpers**: faster replots and file loading, same output.
- **CI**: Windows test jobs on Python 3.14 and 3.15 as well (3.15 is a pre-release); third-party GitHub Actions pinned to a commit.

### Fixed
- **Alpha-AN**: the first command after `*RST` is retried until the Alpha answers (1.4 s through NI-488.2, 4.1 s through 64-bit VISA on the lab PC) instead of failing; a read-only install folder no longer stops a run before any output (the log falls back to the working or home folder); `*RST` and set commands are never sent to a non-Alpha address such as the E4991B.
- **Plotter Utility**: files re-saved from Excel (UTF-8 BOM, UTF-16) and Windows-native exports (cp1252, e.g. WinDETA) now load.
- **Memristor sweep**: plot legend splits into columns after 25 entries instead of running off the plot.
- **Pfeiffer TPG 361 logger**: a wrong port or baud rate no longer leaves the COM port busy for the next Start.
- **Cryo-con 34 direct control**: corrected commands.
- **Quick Calc**: very large numbers.
- **Classic launcher layout**: module grid no longer runs off the right edge, and the info panel no longer takes half the screen.
- **Launcher**: Advanced Options opened from Quick Select waits for the launcher's own bus scan before auto-opening the standalone scanner, so two processes never scan the bus at once.

## [1.0.7] - 2026-10-17

### Added

- **Linux documentation** (docs only update): Full Linux install guide in the README and the user manual (venv, tkinter, `pyvisa-py`, USB-TMC / serial / GPIB setup, known differences), with a clear warning that running against real instruments on Linux is not yet verified. New "Linux report" issue template; the Windows bug-report template points Linux users to it. The old "Windows only" warning is retired; the platform list states what is verified on each OS.
- **Memristor modules (Keithley 2400)**: Switching I-V sweep (bipolar, unipolar and ladder shapes with current compliance, optional pause between loops), retention (write then timed reads) and endurance (pulse cycling) programs in `pica/keithley/k2400/`, plus a read-only **Memristor Analysis** utility (V set / V reset, retention ratio, endurance window). Events go to a separate `_log.txt`; data files hold data only.
- **Pull request template**: checklist for tests, sibling-copy updates, ASCII-safe headers and no real sample data.

### Changed

- **C-V module v2 (Keysight E4980A)**: Rewritten sweep builder with bipolar, unipolar and ladder shapes, optional pause at 0 V between ladder entries, bus-error retry (1, 2, 5, 10, 30, 60 s then every minute), a separate event log, and fields the chosen shape ignores greyed out.
- **K6221 / 2182 I-V**: Custom list sweeps (paste from the List Maker) and µA units.
- **Launcher v2**: Module search (`Ctrl+F`, fuzzy, over every program), hover cards in Advanced Options (`pica/module_info.py`), View menu, PICA Utils restyled (`Ctrl+U`), Help menu opens the manual, README, change log and license in an in-app viewer with **About** / **Cite PICA** copy buttons, pressure-gauge address moved to Advanced Options, Advanced Options opens about twice as fast.
- **Utilities**: Quick Calc typesets each line as it is typed (fractions, powers, radicals; parsed, never executed); Time Utility gains notes and a saved event log on a monotonic clock.
- **Packaging**: PyPI classifiers for Windows, Linux, Python 3.10-3.13 and Science/Research; the wheel no longer installs README, LICENSE and docs loose into site-packages; `setup.cfg` removed. CITATION and README now cite the Zenodo concept DOI. The release number now lives only in `pica/__init__.py` (`pica.__version__`), which pyproject, the launchers, the CLI and the docs read. License metadata uses PEP 639 (`license = "MIT"`, `license-files`).
- **CI**: Windows jobs on every claimed Python (3.10, 3.11, 3.12, 3.13); a dedicated "GUI smoke test (Linux, Xvfb)" job opens every launcher program with a real Tk on Python 3.13 and fails if windows were skipped; a new job builds the sdist and wheel, runs `twine check --strict` and checks the installed version against CITATION.cff.
- **Docs**: platform tables use plain words instead of check marks; remaining emoji removed. Linux notes corrected: the 32-bit Alpha-AN scan shows a "No GPIB driver" error instead of opening, and the memristor modules are silent on Linux. The README's Advanced Options and Search section is shorter.

### Fixed

- **K6221 / 2182 I-V**: Zero-crossing fixes and a plotter-safe header.
- **Pfeiffer TPG 361 logger**: Idempotent Start, worker owns the serial link, no cross-talk between a stopping run and the next one.
- **Launcher v2**: Focus-ring colour error.
- **CITATION.cff**: Second author's ORCID written as a full `https://orcid.org/` URL, as the CFF schema requires.

## [1.0.6] - 2026-10-06

### Added

- **Novocontrol Alpha-A Support (experimental)**: New broadband dielectric spectroscopy frequency-scan module (GUI + `Instrument_Control` CLI template) with WinDETA-compatible exports and a dedicated GPIB runbook (`docs/Novocontrol_GPIB_Runbook.md`).
- **AC Measurement Modules (experimental)**: Ten new four-probe AC modules built around the Keithley 6221 as the AC current source, in two matched sets of five — I-V (current-amplitude sweep at fixed frequency), frequency scan, R-T under Lakeshore 350 control, and passive R-T against the Lakeshore 350 and the Cryo-con 34.
  - **6221 + SR830** (`pica/lockin/sr830/`): phase-sensitive detection. `R = X / I_rms` with `I_rms = I_peak / sqrt(2)`; the 6221 phase marker on trigger-link line 3 is the SR830's reference, and every point checks `LIAS?` and compares `FREQ?` against the programmed frequency so an unplugged reference cable is reported as an error rather than as a plausible resistance.
  - **6221 + Keithley 197A** (`pica/keithley/k6221_k197a/`): the same measurement with a broadband true-RMS DMM in place of the lock-in. `R = V_rms / I_rms`, magnitude only — there is no reference, so nothing outside the drive frequency is rejected and the resistance is an **upper bound**. The spread across the averaged readings is logged next to the mean, a drive outside the meter's AC volts band is flagged on every point, and the 197-dialect command set carries the same UNVERIFIED warning as `Monitor_K197A_GUI.py`.
  - Both sets write the PICA commented-header `.dat` format with optional bar / van der Pauw resistivity, take the current off in the thread that put it on on every exit path (finished, stopped or thrown), and put the heater back to off with it in the T-Control modules. The passive modules never write to their thermometer.
- **Cryo-con 34 Support (experimental)**: Temperature sensing, direct control, a sensor-curve loader and viewer (`CALCUR`), and a read-only diagnostic console (`pica/cryocon/`). Cryo-con 34 sensing variants of the Delta, K2400, K2400 + 2182 and K6517B R-T programs, the E4980A passive temperature scan, and the PPMS dielectric programs.
- **Lakeshore 340 Support (experimental)**: L340 ports of temperature sensing, direct control, range control and step control (standard and advanced), plus L340 variants of the Delta, K2400, K2400 + 2182 and K6517B R-T programs, the pyroelectric module, and the E4980A temperature-scan, step-frequency-scan and PPMS dielectric programs. New sensor-curve loader for the 340/350 and a curve viewer for each.
- **PPMS Dielectric Master (Tscan + Fscan)**: Unattended multi-day protocol combining passive warming temperature scans and temperature-stepped frequency scans on the E4980A, with the thermometer read-only and per-run cooldowns. The PPMS-synchronised frequency scan now logs the measured temperature per row, resynchronises after a desync, and filters thermometer glitches. New **Field Step Frequency Scan** for fields and temperatures set by hand on the PPMS.
- **E4980A Open/Short Correction**: Guided correction that backs up what the meter holds, redoes OPEN / SHORT one screen at a time, verifies the residuals and logs every command.
- **Keithley 2400 Direct Control**: Bench workbench that holds one operating point with a live reading (source, compliance, ranges, NPLC, sensing, terminals, filter).
- **New Instruments**: Keithley 197A monitor, SR830 comms console, Pfeiffer TPG 361 pressure logger (USB / Ethernet, no GPIB), and Tektronix AFG 3022B function generator control.
- **Diagnostic Tools (read-only)**: Comms interfaces, Python environment and system info panels in the Tools menu; GPIB Lifeline console that talks to the NI-488.2 DLL directly when PyVISA cannot; 32-bit GPIB scanner (GUI + CLI) and a 32-bit Alpha-A frequency-scan build.
- **Calculators**: Magnetodielectric (MD) ratio calculator and a multi-PID setpoint simulator for CCR / LN2 probes.
- **PICA Utils Portable**: The instrument-free utilities (plotters, PPMS planning tools, calculators) frozen into one standalone Windows `.exe`; CI builds it and attaches it to each release.
- **SCPI Console**: Interactive console for raw SCPI commands to any VISA instrument.
- **List Maker** (`pica/utils/List_Maker_GUI.py`, Calculators group): builds a comma-separated list for pasting into any scan program. Linear, log or 1/x spacing (even in 1/x, output in x), by point count or step size, optional whole-numbers mode (round half away from zero, consecutive repeats dropped before the pattern is applied). A pattern then goes on top: loop (up then back down), sawtooth, square, sine, or a hysteresis loop with 4 quadrants (+max to -max and back) or 5 (virgin curve first), each with a cycle count; turning points are repeated by default. Live plot with a log-y toggle, decimals / scientific / separator controls, copy and save-as-text. A second tab reads a pasted list back and reports its count, range, spacing type and step.
- **Launcher v2 (`python run_pica_v2.py`)**: Opens on a Quick Select screen — category / module / protocol, each with its own description — with the full module grid moved to an Advanced Options window (`Ctrl+Shift+A`). Status strip moved to the bottom of both windows; on Quick Select it carries the temperature, a pressure placeholder and an Instrument Status button. That window holds the per-instrument lights (with a dot key), the raw VISA/GPIB scan table, and a shortcut to the standalone scanner — which now starts half a second after the launcher's own scan instead of alongside it. An instrument that answers but is not in the known list appears as its own chip, named from its `*IDN?` reply and marked new. The console is now a log the launcher owns rather than a panel in the rail: Quick Select opens it from a Console button on the strip, Advanced Options carries one inline, and a view opened later still shows what happened at startup. Quick Select narrows the instruments it shows at each level — category, module, then protocol — each with its live status dot, shown on the status strip at reading size. Quick Select now gathers all frequency scans into one "Frequency Scan vs. Temperature" module, so the T-Control step scan is findable. The standalone VISA/GPIB scanner is no longer auto-opened at startup; it opens with Advanced Options instead. The Instrument Status window opens at startup once the first scan lands, and its scan table now accounts for every VISA resource — identified, silent, or skipped with the reason it was skipped. Launching a protocol repaints the status panel in every open window (no rescan while a module is starting). Advanced Options now opens maximised, reflows to four card columns on a wide screen, carries its family legend in the header, and uses the compact strip with the Instrument Status button. Cryo-con 34 protocols are offered in Quick Select under the LCR meter and the electrometer only, beside the Lakeshore 350 ones. Advanced Options carries the same File / Tools / View / Help menu bar as the main window, so it is a complete launcher on its own. The resistance ranges in the Quick Select module names are marked approximate with a "~".
- **PPMS Helper Utilities**: Plotter (transport & AC susceptibility channels), sequence visualizer, and time estimator.

### Changed

- **I-V Modules (K2400, K2400 + 2182, K6517B)**: Rewritten sweep logic with "0 to Max", "Loop" and "Custom List" sweeps (paste a list straight from the List Maker); every sweep hits Max exactly and never overshoots.
- **Plotting Engine**: Removed blitting (fixes high-DPI scaling issues), movable legends, scroll fixes, AM/PM timestamps.
- **Launcher**: Tools categorised for easier navigation.
- **Testing**: Frequency-scan outputs validated against reference WinDETA exports; new plot-refresh and UI regression tests.

### Fixed

- **I-V Modules (K2400)**: The K2400 I-V module now tells the 2400 to measure volts — after `*RST` it measured current only, so the voltage column read `+9.91E+37`.
- **Launcher**: the pyroelectric current module was listed as having no temperature role in both launchers' catalogues; it drives the Lakeshore 350 (`SETP` + `RAMP`), so it is now marked T Control and its card names the Lakeshore alongside the K6517B.

## [1.0.5] - 2026-06-24

### Added

- **Dielectric Spectroscopy (Keysight E4980A)**: New frequency scan, temperature scan (Lakeshore 350 control), passive temperature scan and step frequency scan programs; the C-V module was reworked.
- **Lakeshore 350**: New direct-control program (setpoint, ramp, heater range, PID and zones) and a step controller that stabilises at each setpoint and then hands off to an external measurement.
- **Utilities**: P-E loop plotter, Quick Calc, Time Utility and Unit Converter; the Plotter Utility now reads dielectric data files.
- **Launcher**: Impedance-spectroscopy and utilities sections, step-control entry, zoomable layout and a live temperature poll in the dashboard.

### Changed

- **Keithley 6517B**: New high-voltage poling program; pyroelectric module updated. Plotting in the 6517B modules simplified (blitting removed) to fix redraw errors.
- **T-Control Modules**: Heater range 5 and a 5 K stabilisation window in the Delta, K2400, K2400 + 2182, K6517B and pyroelectric T-Control programs.
- **Documentation**: User Manual aligned with Read the Docs; `pip install pica-suite` instructions added.

## [1.0.4] - 2026-03-15

### Added

- **Documentation Infrastructure**: Read the Docs integration added alongside the GitHub Pages site.
- **Preprint & Publications**: Preprint page launched with downloadable PDF via an automated LaTeX build workflow (GitHub Actions); Academia.edu link added.

### Changed

- **CI/CD**: Workflows updated (Node.js 24 enforced, lint/docs workflow fixes, automated preprint build).
- **Maintenance**: Requirements/dependency updates and README badge refresh.

## [1.0.3] - 2026-01-26

### Added

- **Distribution**: Published the official package to PyPI as `pica-suite`.
- **Documentation**: Full online documentation site launched via GitHub Pages.

### Changed

- **GUI Theme**: Refreshed with the **Latte** theme — a lighter, warmer color palette for improved readability and reduced eye strain during long measurement sessions.

### Fixed

- **Maintenance**: General bug fixes and performance improvements in measurement modules and real-time plotting logic.

## [1.0.0] - 2025-12-15

Initial public release.

### Changed

- **Versioning**: Version numbering has been reset from legacy development builds (v17.0) to v1.0.0 to standardize the package for public distribution and citation.
- **JOSS Submission**: Cleaned up documentation, performed fresh install tests, and completed other proofreading in preparation for submission to the Journal of Open Source Software (JOSS).

---

## Pre-1.0 development history

Lab builds before the public release, under the old version numbering.

### [17.0] - 2025-12-02 

**Changed**

- **Directory Structure**: Refactored codebase into a professional project structure; moved numerous files to appropriate subdirectories for better organization.
- **Versioning**: Standardized version naming conventions. Adopted Semantic Versioning (v17.0).

**Research & Documentation**

- **Paper Draft**: Completed and presented the first draft of the research paper to Dr. Sudip Mukherjee.
- **Feedback**: Received critical feedback regarding the inclusion of ATMS (Advanced Transport Measurement Systems).

### [Community] - 2025-12-01

- **Launch**: PICA project posted on Hacker News.
---
### Version 15.0 
*Released: November 22, 2025*
*Status: Tested and operational. Minor cosmetic updates pending.*

**JOSS Submission & Professionalization**

-   **Code Cleanup**: Comprehensive refactoring and cleanup of the codebase to meet professional standards for JOSS submission.

**A Note on Recent Updates and Testing**:

> This software suite is actively used for daily laboratory measurements and is regularly tested on the physical instruments. Recently, a suite of automated tests has been integrated to improve code quality and stability. While these tests validate the core logic, the changes made to support them require a new round of thorough manual testing on the hardware to identify and resolve any practical bugs that may have been introduced. This process is currently underway, and further updates will be provided upon its completion.

---

### Version 14.0 and 14.1
*Released: November 15, 2025*
-   **Improved "Getting Started" Guide:** Clarified installation and launch instructions.
-   **Enhanced Documentation:** Overhauled the main project `README.md` to provide a more comprehensive overview, including a new "Architecture" section that details the frontend-backend separation and the role of `multiprocessing`.
-   **Synchronized Executable README:** Updated `PICA_README.md` for the standalone executable.

**GUI Enhancements & New Measurement Modes**
-   **Major GUI Version Bumps:** Updated numerous frontend scripts to their latest stable versions.
-   **New Passive "Sensing" Modes:** Introduced "T-Sensing" modes for resistance logging during external temperature changes.
    -   New `Delta Mode R-T (T_Sensing)` module.
    -   New `K2400 R-T (T_Sensing)` module.
    -   New `K2400_2182 R-T (T_Sensing)` module.
    -   New `K6517B R-T (T_Sensing)` module.
-   **Plotter Utility Upgrade:** Enhanced `PlotterUtil_GUI.py` to support simultaneous multi-file plotting.

---

### Version 13.10 (Lab Baseline)
*Released: October 10, 2025*

**Milestone: Base Laboratory Deployment**
-   **Status:** A stable base version for the laboratory is in place. Almost all core instrument communication and measurement loops are working perfectly.
-   **Context:** This release (`b545cef`) marked the completion of functional development before the focus shifted to cosmetic UI improvements and standardization.

---

### Version 13.9
*Released: October 09, 2025*

**Documentation & Launcher Synchronization**
-   **Documentation Overhaul:** Synchronized `README.md` and `Change_Logs.md`.
-   **Executable-Specific README:** Created `PICA_README.md`.
-   **Launcher Script Update:** Updated `PICA.py` to reflect versioning.

---

### Version 13.8
*Released: October 09, 2025*

**Build System & Documentation Overhaul**
-   **New Build System:** Introduced `Picachu.py` for creating standalone Windows executables via Nuitka.
-   **Automated Releases:** Implemented GitHub Actions `build-exe.yml` for automated compilation.
-   **Build Script Refinements:** Optimized `resource_path` for bundled assets.

---

### Version 13.7
*Released: October 08, 2025*

**GUI Standardization & Modernization**
-   **Major UI/UX Overhaul:** Refactored key frontends (Delta Mode R-T, High-Resistance R-T, Lakeshore Control) to align with the modern, dark-themed UI standard.
-   **Backend Refinements:** Updated `IV_K6517B_L350_T_Control_Backend_v6.py` and `T_Control_L350_Simple_Backend_v10.py` with improved stability logic.

---

### Version 13.6
*Released: October 07, 2025*

**New Measurement GUIs & UI Standardization**
-   **New LCR C-V GUI:** Integrated `CV_KE4980A_GUI_v2.py`.
-   **New K2400/2182 Suites:** Added standardized I-V and R-T frontends.
-   **UI/UX Overhaul:** Standardized all new frontends with a consistent dark-themed design.

---

### Version 13.5
*Released: October 06, 2025*

**Project-Wide Refactoring**
-   **Major Refactoring:** Reorganized all scripts into instrument-specific folders (e.g., `Keithley_2400`, `Delta_mode_Keithley_6221_2182`).
-   **New Structure:** Separated logic into `Backends` and `GUI` sub-folders.

---

### Version 13.4
*Released: October 05, 2025*

**PICA Launcher & Script Integration**
-   **Enhancement:** Upgraded to `PICA.py` with a two-column layout.
-   **New Feature:** Integrated markdown documentation viewer and automatic GPIB/VISA scanner.

---

### Version 13.3
*Released: October 05, 2025*

-   **Enhancement:** Updated launcher to distinguish between "Active" and "Passive" R-T modes.
-   **New Scripts:** Integrated specialized scripts for Keithley 2400 R-T measurements.

---

### Version 13.2
*Released: October 05, 2025*

-   **Enhancement:** Integrated new professional frontends for the Keithley 2400/2182 measurement suite.

---

### Version 13.1
*Released: October 04, 2025*

-   **Enhancement:** Validated `Delta_Mode_Active_Temp_Control_V2.py` and `Delta_Mode_IV_Ambient.py`.

---

### Version 13.0 (Delta Mode Milestone)
*Released: October 03, 2025*

-   **New Program:** Developed `Delta_Mode_Active_Temp_Control.py` for automated temperature ramping.
-   **New Program:** Created `Delta_Mode_IV_Ambient.py`.

---
## Historical Development Archive

> **Note on Project Origins:**
> The PICA software suite underwent an extensive offline development phase on isolated laboratory instrument control systems before its full migration to GitHub. The timeline below reconstructs the development history from raw commit logs and code diffs.

### Phase 3: Expansion & Refinement (Sept 2025)
*Focus on High Resistance & Temperature Control*
-   **Sep 18, 2025:** Refined backend logic for High-Resistance Module (6517B).
-   **Sep 17, 2025:** Developed comprehensive front-end/back-end for High-Resistance R vs. T. Integrated linearized drivers for Lakeshore 350.
-   **Sep 10, 2025:** Major cleanup of `IV_Measurement` scripts and creation of `Lockin_Only.py`.
-   **Sep 06, 2025:** **First Major Refactor.** Reorganized loose scripts into categorized folders (`IV_2400_Only`, `Pyroelectricity`, `Temprature_Controller`).

### Phase 2: Modularization (July - Aug 2024)
*Transitioning from Scripts to Modules*
-   **Aug 15, 2024:** Added `Lakeshore_340_Continue_test.py` to support the older Lakeshore 340 model.
-   **July 27, 2024:** **Structural reorganization.** Moved root-level scripts into categorized folders (`Pyroelectricity`, `LCR Keysight E 4980 A`). Renamed `Keithley_6517B.py` to `Pyroelectricity/Keithley_6517B.py`.

### Phase 1: The "Bulk Upload" Era (Mar 2024)
*Migration of Offline Work*
-   **Mar 22, 2024:** Added Poling capabilities (`Poling_Keithley6517B.py`).
-   **Mar 12, 2024:** Updates to `IV_Measurement.py` and `IV_Combine_2400-2182.py` logic.
-   **Mar 11, 2024:** **Massive Feature Commit.** Added `LCR_CV.py` (Capacitance-Voltage), `Live_Data_Final-pyro.py`, and `IV_Measurement.py`.
-   **Mar 03, 2024:** **Core Drivers Added.** Initial upload of `Keithley_6517B.py`, `Lakeshore350.py`, and `Pyroelectric.py` drivers. This marks the end of the first major offline development block.

### Phase 0: Implementation & Testing (Dec 2023)
*Proof of Concept & Raw SCPI Implementation*
-   **Dec 09, 2023:** Updates to `IV_Front_End.py` and `README`.
-   **Dec 08, 2023:** **Project Birth (Version Control).**
    -   *Commit:* `963c8fd` - "Create Combine_2400-2182.py".
    -   *Technical Detail:* This initial script implemented raw SCPI buffer operations (`trace:data?`, `assert_trigger`).
    -   *Commit:* `f45dba8` - "Create GPIB_TEST.py". Established the first connectivity test for instrument communication.

### Phase -1: Inception & Feasibility (June 2022)
*Concept, Learning, and Prototyping*
-   **June 10, 2022:** **First Tangible Prototype.** Initial proof-of-concept scripts for I-V characterization and shared ("Emailing code for IV.pdf"). This marked the validation of the Python-based control approach before formal development began.
-   **June 09, 2022:** **Environment Setup & Skill Acquisition.** Due to the air-gapped nature of the laboratory computers, the initial Python environment was established by manually downloading dependencies (PyVISA, NumPy, Matplotlib) and installing them offline. This phase involved guided learning of instrument control concepts (e.g., "Python in Origin", SCPI basics) alongside specific training provided by the PI.

-   **Collaboration Note:** The project's realization was significantly aided by colleagues (from UGC-DAE CSR,Mumbai) who assisted in rectifying technical issues and developing the necessary cryogenic probes and hardware fixtures required for measurements.
-   **June 2022:** **Project Ideation.** Dr. Sudip Mukherjee (Principal Investigator) proposed the initiative for laboratory automation from manual methods to Python-based control. He provided critical roadmap materials, including reference videos, instrument handling protocols, and conceptual designs for the GUI layouts and hardware integration.

[Unreleased]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.8...HEAD
[1.0.8]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.7...v1.0.8
[1.0.7]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.6...v1.0.7
[1.0.6]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.5...v1.0.6
[1.0.5]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.4...v1.0.5
[1.0.4]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.3...v1.0.4
[1.0.3]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/compare/v1.0.1...v1.0.3
[1.0.0]: https://github.com/prathameshnium/PICA-Python-Instrument-Control-and-Automation/releases
