PICA Console Logs
=================

This folder stores automatic, verbatim copies of the console pane and of
everything printed to the terminal, from PICA modules launched via:
  - Launcher v2 (Quick Select / Advanced Options / Warm Spare)
  - Module Workbench (Run button; filenames include _STAGED)
  - PICA Console (Launch module)
  - Legacy Launcher (v1)

Direct terminal runs (`python Some_Module_GUI.py`) and dry runs (`--check`) do
not write files here.

File Naming
-----------
  YYYY-MM-DD_HH-MM-SS_<ModuleName>.txt
  YYYY-MM-DD_HH-MM-SS_<ModuleName>_STAGED.txt   (staged run / override)

If two instances of the same module open in the same second, `_2`, `_3`, ... is
appended. Files are created lazily on the first console line or exception, so
console-less utilities (e.g. Quick Calc) leave no empty files.

Log Format (Compact, UTF-8 with BOM for Notepad)
------------------------------------------------
  # PICA Console Log | Module: <Name> | Started: YYYY-MM-DD HH:MM:SS | PID: <pid> | Source: <source> | PICA: <version> | Program: <version>
  [HH:MM:SS] ... exact text shown in the module's console ...
  # --- YYYY-MM-DD ---                 (inserted on midnight rollover for overnight runs)
  # [HH:MM:SS] console cleared         (inserted when the GUI console is cleared; earlier lines stay)
  [OUT] ...                            (what the module printed to the terminal: instrument
                                        backends report failed commands there)
  [STDERR] ...                         (stderr lines / tracebacks, only when emitted)
  # Ended: YYYY-MM-DD HH:MM:SS | window closed

Note: No `# Ended:` footer means the process is still running, was force-killed,
or exited via a hard crash / power cut. Routine GUI line-trimming does not clear
the log file, so the file retains full history. Modules that already mirror
stderr into their own console (e.g. Novocontrol Alpha-AN modules using
`TerminalTee`) will show those lines both as `[OUT]` / `[STDERR]` and in their
console output.

Location & Environment Overrides
--------------------------------
  - In a source checkout: `pica/logs/` (this folder)
  - In a pip install or frozen build: per-user app data folder
      Windows: %LOCALAPPDATA%\PICA\logs
      Linux:   ~/.local/share/pica/logs
  - Override folder:  PICA_LOG_DIR=<path>
  - Disable logging:  PICA_NO_CONSOLE_LOG=1

Privacy Notice
--------------
Console logs capture real sample names, instrument addresses, and local file
paths. Generated `.txt` / `.log` files in this folder are gitignored and are
never included in PyPI wheels or Module Workbench context-bundle `.zip` exports.
Do not commit personal or lab run logs to public repositories.
