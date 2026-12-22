# pica/staging: local modules and quick fixes

This folder is for scripts that belong to **this computer only**: your own
modules, and edited copies of PICA modules. Only this README is part of PICA.
Everything else here is ignored by git and left out of the PyPI packages, so
it is never uploaded, and it is **not backed up** either.

Open it with **Tools > Module Workbench** in the launcher (also in PICA Utils,
`Ctrl+U`), or work on the files directly.

## Your own modules

Put any `.py` file here, or in a folder below here. The Workbench finds it by
itself; nothing has to be registered. Run it from the **Run Output** tab.

## Quick fixes: cloning a stock module

**Clone Stock Module...** copies a PICA module here, byte for byte. Edit the
copy; the original is never changed. A name that is already taken gets a
number (`X_2.py`), so nothing is overwritten.

The copy goes to the same **depth** below `pica/` as the original:

| Stock module | Clone |
| --- | --- |
| `pica/lakeshore/X.py` | `pica/staging/X.py` |
| `pica/keithley/k2400/X.py` | `pica/staging/k2400/X.py` |
| `pica/keithley/k6517b/High_Resistance/X.py` | `pica/staging/k6517b/High_Resistance/X.py` |

Institute logos now resolve at any depth via `pica.logo` / `_pica_logo_path()`,
but stock modules still find the plotter and the scanner through relative paths
(`..`, `../..`). At the same depth those still lead to `pica/`. If you copy a
file here by hand, keep the depth too.

## Overrides: running the copy from the launcher

Switch **Override** ON and the launcher (v2) starts the staged file whenever
that stock module is launched. Its windows carry `[STAGED]` in the title, and
the launcher console and title bar say that an override is on.

- Only one staged file can override a given stock module. Switching one on
  switches the other off.
- If the staged file is missing or has a syntax error, or `manifest.json` is
  missing or damaged, the stock module runs as usual.
- The Module Workbench itself cannot be overridden, so there is always a way
  to switch an override off.
- To launch stock modules only, whatever is set here, start PICA with the
  environment variable `PICA_NO_STAGED_OVERRIDES=1`.
- The classic launcher (v1), the PICA CLI, and tools opened from inside
  another module's window always use the stock files.

The Workbench also shows whether the stock module has changed since you cloned
it (**Stock updated**), for example after a PICA update. Compare the two in the
**Diff** tab, then choose the same target again to accept the new stock file
as the base, or use **Reset to Stock** to start over from it.

## manifest.json

Written by the Workbench. You do not need to edit it; deleting it loses only
the names, notes and override settings, never a script.

```json
{
  "version": 1,
  "modules": {
    "k2400/IV_K2400_GUI.py": {
      "display_name": "K2400 I-V (staged)",
      "based_on_key": "K2400 I-V",
      "base_sha256": "9f2c...",
      "override_active": true,
      "notes": "longer settling time",
      "updated_at": "2026-12-22T10:15:00.000000",
      "diff_target_path": null
    }
  }
}
```

- `based_on_key`: the launcher's name for the stock module, or `null`.
- `base_sha256`: SHA-256 of the stock file when it was cloned.
- `diff_target_path`: a comparison file you chose, or `null` for the stock one.

## Iteration snapshots and .zip context bundles

While debugging or iterating on a staged module (or the unnamed Quick
Scratchpad), use **Snapshot** to record numbered versions (`v1`, `v2`, ...)
under `pica/staging/_history/`. Each snapshot saves its code, iteration note,
incremental diff from the previous snapshot (`diff_vs_prev.patch`), diff
against the reference file (`diff_vs_ref.patch`), and the latest captured run
output (`run_output.log`). `_history/` is ignored by module discovery and git.

Use **Export .zip...** (for one module/scratchpad, or **Export All Staging
.zip...** in the **History** tab) to bundle the current state, notes, logs,
and every iteration snapshot with a `SUMMARY.md` timeline into one archive
you can carry off an offline lab PC.

## Applying unified diffs and Parameter API

- **Apply Diff...** pastes or loads a standard unified `.patch` / `.diff` into
  the editor in a single undoable step (`Ctrl+Z` reverts it) and immediately
  runs syntax checking.
- `Module_Workbench_GUI.py` also supports PICA's Parameter API (`--set`,
  `--cmd`, `--check --json`, `--start`, `--help`) and is listed in **PICA
  Console** (`pica/utils/PICA_Console_GUI.py`).

## Before using a staged module on a real sample

A staged script controls instruments exactly like a stock one, but nobody else
has tested it. Try it without a sample first. **Stop** in the Workbench ends
the program at once: it does **not** switch off heaters or source outputs. Use
the module's own Stop button for that.
