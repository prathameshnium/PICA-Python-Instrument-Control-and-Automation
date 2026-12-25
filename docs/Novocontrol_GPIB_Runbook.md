# Novocontrol Alpha-AN over GPIB: setup and troubleshooting

Goal: establish Python ↔ Alpha-AN communication on a Windows PC. This guide
assumes an NI GPIB interface (e.g. NI PCI-GPIB) with NI-488.2 and a VISA
library (NI-VISA or the Keysight IO Libraries) installed, and 64-bit Python
3.10 or newer with PICA installed. PCs that have only a 32-bit GPIB stack and
no usable VISA are covered at the end.

## Ground rules — the tools are gentle by design

The Alpha is delicate and expensive, and GPIB lock-ups are not always
explainable after the fact. All PICA tooling therefore follows these rules:

- **Refresh/scan sends nothing.** The SCPI Console's Refresh only *lists*
  VISA addresses; no instrument is opened or queried until you press
  **Connect**, which sends exactly one read-only `*IDN?`.
- **One attempt per operation.** No retries, no automatic recovery — a
  failure is reported once and the tool waits for you.
- **Every state-changing write asks for confirmation** (anything not ending
  in `?`), in both the GUI and the lifeline terminal. Queries send freely.
- **DCV/DCE and RSTH are blocked outright** in both tools: DCV/DCE set the
  DC bias (only the Alpha-AN C-V module, `CV_AlphaAN_GUI.py`, applies DC
  bias; a console never does) and RSTH is a hard reset.
- **One program on the bus.** Never run WinDETA (or NI MAX's communicator)
  and a PICA tool at the same time.

## First connection, in order

1. **Close WinDETA** and any other GPIB program.
2. Optional sanity check without Python: open **NI MAX** (installed with
   NI-488.2) → Devices and Interfaces → the GPIB board should be listed as
   `GPIB0`. Don't use "Scan for Instruments" if you want to stay fully
   hands-off — the PICA tools don't need it.
3. GUI: `python pica/utils/SCPI_Console_GUI.py` → the log names the active
   VISA backend (NI or Keysight, whichever is registered as primary) →
   **Refresh** lists addresses only. Select the `GPIB0::N::INSTR` entry or
   type it (the Alpha's address is in WinDETA's device settings; 10 is used
   as the example below, i.e. `GPIB0::10::INSTR`). **Term auto-sets to EOI** for GPIB
   addresses → **Connect**.
4. `*IDN?` should return `NOVOCONTROL … Alpha`. Then try `INTTYP?` — the ZG4
   interface reports code 5. Both are read-only.
5. If the GUI cannot connect, drop to the lifeline (stdlib-only, bypasses
   pyvisa and talks to the NI-488.2 DLL directly):

       python pica/utils/GPIB_Lifeline_CLI.py --address 10

   `--address` is **required** — there is no bus sweep; the tool sends a
   single `*IDN?` to that one address and opens an interactive terminal.
   Everything is saved to `gpib_lifeline_report_<timestamp>.txt`.

## Troubleshooting

- **Refresh lists no GPIB resources** → type the address manually
  (`GPIB0::10::INSTR`) and press Connect anyway; listing depends on the VISA
  resource database, not the instrument.
- **`*IDN?` times out (ENOL / no listener)** → check Alpha power, cable
  seating, the address in WinDETA's device settings, and that no other GPIB
  program is running. Try `--board 1` in the lifeline if NI MAX shows the
  board at a different index.
- **Lifeline: "No loadable NI-488.2 DLL"** → repair the NI-488.2
  installation (it places `gpib-32.dll` in System32), or point at a specific
  DLL with `--dll <path>`.
- After any driver install or repair, the acceptance test is: **start
  WinDETA and confirm it still talks to the Alpha**, close it, then continue
  with Python.

## Notes specific to the Alpha

- EOI-only framing: no newline terminators in either direction (the GUI
  auto-selects Term = EOI for GPIB addresses). Responses are padded with
  CR/NUL/DLE bytes; the tools strip them.
- Commands, limits and error codes are in the *Alpha-A User's Manual*,
  Novocontrol Technologies, Issue 7/2019 Rev. 3.5: GPIB basics and the commands PICA
  uses pp. 94-138, error codes pp. 170-171, technical data pp. 172-175. It covers serial numbers
  above 700; for older units compare the *Alpha and Beta User's Manual*,
  Issue 4/2014 Rev. 3.40.
- It answers IEEE-488.2 common commands (`*IDN?`, `*RST`) plus the
  proprietary set from the Alpha manual (`INTTYP?`, `GFR=`, `MST`, `ZRE?` …)
  used by `pica/novocontrol/`.
- `*RST` parks the generator and **preserves** the stored calibration tables
  (per the Alpha manual and `pica/novocontrol`) — but like every
  state-changing write it requires an explicit yes before it is sent.
- **Very low frequencies take long.** Below 1 Hz one point needs 4 to 6 signal
  periods, plus about one more for each decade of current range the Alpha has
  to switch (Alpha-A manual, pp. 89-90 and p. 122). At 0.01 Hz that is 10
  minutes or more per point. PICA waits up to 18 periods + 60 s (fewer
  periods below 4.5 uHz). Sweeps that
  start at a high frequency settle on the right range faster (p. 122).
- **Load-short calibration belongs to one wire mode.** The Alpha keeps separate
  data for 2-, 3- and 4-wire (p. 81). Calibrate in the mode you will scan in.
- **C-V and the V1 input.** When DC bias plus AC peak passes about 4.15 V, the
  C-V program switches the V1 input to AC coupling (`IAC=1 1`, pp. 85-87 and
  p. 107). It then waits at least 2 s after each bias step, and tan delta may
  be off by up to about 0.5/f (0.05 at 10 Hz, 0.0005 at 1 kHz).
- **C-V samples can stay charged.** After a point the Alpha normally opens its
  current input (p. 120), so the sample sees the bias only while a point is
  measured, and ramping the bias to 0 V may not discharge it. Short the sample
  before touching it. Use 2-wire mode above about 4 V until 4-wire has been
  compared with a known capacitor.
- In the lifeline terminal, `:safe` parks the analyzer with the documented
  sequence `MBK, ACV=0, ZCONSPL=0` (same order as
  `pica/novocontrol` `safe_state()`).

## When the PC has only a 32-bit GPIB stack (no usable VISA)

Some PCs end up with a working 32-bit `gpib-32.dll` and no VISA
GPIB interface at all. There, `pyvisa.ResourceManager().list_resources()`
returns `()` however healthy the bus is, so the SCPI Console and the Scanner
GUI show nothing. Neither of the two tools below uses pyvisa or VISA: both are
stdlib-only ctypes onto the driver DLL, and both run under 32-bit and 64-bit
Python. They report which they are, and a 64-bit interpreter that finds a
32-bit DLL says `WRONG BITNESS` rather than failing obscurely.

1. **Census first — nothing is spoken to.** Either the window or the CLI:

       py -3.10-32 pica\utils\GPIB_Scanner_32bit_GUI.py
       py -3.10-32 pica\utils\GPIB_Scanner_32bit_CLI.py

   (`py -3-32` works too if a different 32-bit Python 3 is installed.)

   The window is also in both launchers: as **GPIB Scanner (32-bit)** under
   PICA Utils, and as **GPIB Scanner (32-bit, no VISA)** in the Launcher v2
   Tools menu. The launchers start it in their own
   interpreter, so if the launcher itself is 64-bit the window will say so
   and offer **Reopen in 32-bit Python**, which restarts it through
   `py -3.10-32`. Nothing is scanned until you press **Scan the bus**, and
   `*IDN?` is only ever sent to one address at a time, by the button beside
   it.

   Probes primary addresses 1 to 30 on boards 0 and 1 with `ibln` only: it
   asserts a listen address and watches the NDAC handshake line. No data, no
   `*IDN?`, no device clear, no interface clear. An Alpha that answers only
   its own command set still shows up as a listener. Output is teed to
   `gpib_scan_report_<timestamp>.txt`.

2. **Then talk to the one address the census found.**

       py -3.10-32 pica\utils\GPIB_Lifeline_CLI.py --address 10

   Single read-only `*IDN?`, then the interactive terminal with the usual
   safety rules. For the Alpha, silence to `*IDN?` is not a fault: try
   `INTTYP?`, which should report interface code 5 for the ZG4.

The scanner will also send one read-only `*IDN?` to addresses you name
explicitly, and only those:

       py -3.10-32 pica\utils\GPIB_Scanner_32bit_CLI.py --idn 24

3. **Then measure.** The frequency scan has a 32-bit twin,
   `pica\novocontrol\Frequency_Scan_AlphaAN_32bit_GUI.py`, listed in both
   launchers as **Frequency Scan (fixed T, 32-bit GPIB)**. It is the same program
   as the VISA edition with the transport swapped for raw NI-488.2: same
   command flow, same safety ceilings, same ack protocol, same WinDETA
   export. Differences worth knowing:

   - It needs matplotlib (and Pillow for the logo) installed in the 32-bit
     interpreter. A 64-bit run refuses to open and says so.
   - **Scan Instruments** lists listeners via `ibln` and sends nothing; it no
     longer auto-selects by `*IDN?`. Pick the Alpha's address and press
     Connect, which sends the same read-only `*IDN?` and `INTTYP?` pair as
     before.
   - The 60 s VISA timeout becomes T100s, because NI-488.2 timeouts are
     discrete and rounding down onto T30s would abort slow low-frequency
     points.
   - `wait_for_srq` becomes `ibwait` on the RQS mask, and `read_stb` becomes
     `ibrsp`. Completion is still SRQ-driven, so `ZTSTAT?` is still never
     polled during a measurement.

   The two editions are separate files, so a fix to the sweep logic, the
   safety ceilings or the export format has to be made in **both**.

Note on DLL location: from a 32-bit process Windows redirects
`C:\Windows\System32` to `SysWOW64`, so the System32 path is what actually
loads the 32-bit `gpib-32.dll`. Both tools also list `SysWOW64` explicitly, so
a 64-bit run at least reports that the 32-bit library is present. `--dll
<path>` overrides the search in either tool.
