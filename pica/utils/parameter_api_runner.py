"""External Parameter API runner for non-CCR PICA measurement GUIs (Option 1B).

Drives unmodified, hardware-validated measurement modules through reviewed
per-module field maps with explicit physical units, VISA stubbing during
--check dry runs, semantic limit checks, safe dialog interception, and an
explicit --start allow-list.

Usage:
    python -m pica.utils.parameter_api_runner <module> --check [--json] [--set ...]
    python -m pica.utils.parameter_api_runner <module> --set "Field=value" [--cmd "..."]
    python -m pica.utils.parameter_api_runner --list-modules [--json]

No measurement module file is modified by this runner. Every module stays
self-contained; --start stays disabled for each mapped module until it passes
a supervised bench run and is explicitly added to START_ALLOWLIST.
"""

import atexit
import contextlib
import json
import math
import os
import re
import runpy
import sys
import types

PICA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(PICA_DIR)

API_TRUE = ("on", "true", "yes", "1")
API_FALSE = ("off", "false", "no", "0")
API_APPLY_DELAY_MS = 400
API_HELP_FLAGS = ("-h", "--help")

# Explicit allow-list for --start. Intentionally empty until a mapped module
# passes a supervised bench run on real hardware.
START_ALLOWLIST = frozenset()

_VISA_ADDR_RE = re.compile(
    r"^(?:GPIB\d*::\d+(?:::\d+)?::INSTR|ASRL\d+::INSTR|COM\d+|"
    r"USB\d*::[^:\s]+::[^:\s]+::[^:\s]+(?:::[^:\s]+)?::INSTR|"
    r"TCPIP\d*::[^:\s]+::[^:\s]+(?:::[^:\s]+)?::(?:INSTR|SOCKET))$",
    re.IGNORECASE,
)


# ==============================================================================
# GRAMMAR (kept in sync with the CCR PARAMETER API BLOCK and PICA_Console_GUI)
# ==============================================================================

class ApiError(ValueError):
    """A command-line request the parameter API cannot carry out."""


def api_clean(text):
    """Visible label -> field name: single spaces, no trailing ':'."""
    return " ".join(str(text).split()).rstrip(':').strip()


def api_key(name):
    """Field name -> lookup key (no case, spaces or trailing ':')."""
    return api_clean(name).lower()


def api_split_command(text):
    """'A=1; B=2; start' -> ([('A', '1'), ('B', '2')], True)."""
    pairs, start = [], False
    for part in str(text).split(';'):
        part = part.strip()
        if not part:
            continue
        if '=' not in part:
            if part.lower() == 'start':
                start = True
                continue
            raise ApiError(f"'{part}' is neither 'Field=value' nor 'start'.")
        pairs.append(api_split_pair(part))
    return pairs, start


def api_split_pair(text):
    """'Field=value' -> ('Field', 'value'); the value may contain '='."""
    if '=' not in text:
        raise ApiError(f"'{text}' is not 'Field=value'.")
    name, value = text.split('=', 1)
    if not api_clean(name):
        raise ApiError(f"'{text}' has no field name before '='.")
    return api_clean(name), value.strip()


def api_parse_argv(argv):
    """Command-line words -> {'sets', 'start', 'check', 'json', 'help'}.

    Raises ApiError for anything it does not understand.
    """
    req = {'sets': [], 'start': False, 'check': False, 'json': False, 'help': False}
    words = list(argv)
    i = 0
    while i < len(words):
        word = words[i]
        flag, eq, inline = word.partition('=')
        if flag in ('--set', '--cmd'):
            if eq:
                value = inline
            elif i + 1 < len(words):
                i += 1
                value = words[i]
            else:
                raise ApiError(f"{flag} needs a value, e.g. {flag} \"Sample Name=Sample_A\".")
            if flag == '--set':
                req['sets'].append(api_split_pair(value))
            else:
                pairs, start = api_split_command(value)
                req['sets'].extend(pairs)
                req['start'] = req['start'] or start
        elif word == '--start':
            req['start'] = True
        elif word in ('--check', '--list-fields'):
            req['check'] = True
        elif word == '--json':
            req['json'] = True
        elif word in API_HELP_FLAGS:
            req['help'] = True
        else:
            raise ApiError(f"Unknown argument '{word}'. Use --set, --cmd, --start, --check or --help.")
        i += 1
    seen = set()
    for name, _value in req['sets']:
        if api_key(name) in seen:
            raise ApiError(f"Field '{name}' is set twice.")
        seen.add(api_key(name))
    if req['check'] and req['start']:
        req['start'] = False      # a dry run never starts
    return req


def _lookup_key(name):
    """Normalized lookup key that treats Greek mu (U+03BC) like micro sign (U+00B5)."""
    return api_key(str(name).replace("\u03bc", "\u00b5"))


# ==============================================================================
# REVIEWED PER-MODULE FIELD MAPS (Pilot 1-3)
# ==============================================================================

def _field(
    name,
    kind,
    getter,
    *,
    aliases=(),
    unit="",
    numeric=None,
    numeric_list=False,
    min_val=None,
    max_val=None,
    strict_min=False,
    nonzero=False,
    min_abs=None,
    max_abs=None,
    is_dir=False,
    is_visa=False,
    is_mode=False,
    active_when=None,
    custom_validator=None,
    choices=(),
    choice_aliases=None,
    allow_unlisted=False,
    on_change=None,
    attr=None,
    label_attr=None,
    label_fmt="{value}",
    value_map=None,
    disabled_widget_attrs=(),
):
    return {
        "name": name,
        "kind": kind,
        "getter": getter,
        "aliases": tuple(aliases),
        "unit": unit,
        "numeric": numeric,
        "numeric_list": bool(numeric_list),
        "min_val": min_val,
        "max_val": max_val,
        "strict_min": bool(strict_min),
        "nonzero": bool(nonzero),
        "min_abs": min_abs,
        "max_abs": max_abs,
        "is_dir": bool(is_dir),
        "is_visa": bool(is_visa),
        "is_mode": bool(is_mode),
        "active_when": active_when,
        "custom_validator": custom_validator,
        "choices": choices,
        "choice_aliases": dict(choice_aliases or {}),
        "allow_unlisted": bool(allow_unlisted),
        "on_change": on_change,
        "attr": attr,
        "label_attr": label_attr,
        "label_fmt": label_fmt,
        "value_map": dict(value_map or {}),
        "disabled_widget_attrs": tuple(disabled_widget_attrs),
    }


def _validate_ramp_table_text(value):
    """Validate Low-T caps syntax ('77:0.3, 100:0.5, else:5') identically to Step_Frequency."""
    text = str(value).strip()
    if not text:
        raise ApiError("Low-T Caps (K:K/min) cannot be empty.")
    has_entry = False
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ApiError(
                f"Low-T Caps entry '{part}' must be 'TempK:Rate' or 'else:Rate'."
            )
        lhs, rhs = [p.strip() for p in part.split(":", 1)]
        if "_" in lhs or "_" in rhs:
            raise ApiError(f"Low-T Caps entry '{part}' contains an invalid underscore.")
        try:
            rate = float(rhs)
        except ValueError:
            raise ApiError(f"Low-T Caps rate '{rhs}' must be a positive number.")
        if not math.isfinite(rate) or rate <= 0:
            raise ApiError(f"Low-T Caps rate '{rhs}' must be a positive finite number.")
        if lhs.lower() != "else":
            try:
                temp = float(lhs)
            except ValueError:
                raise ApiError(f"Low-T Caps threshold '{lhs}' must be a temperature in K or 'else'.")
            if not math.isfinite(temp) or temp <= 0:
                raise ApiError(f"Low-T Caps threshold '{lhs}' must be a positive temperature in K.")
        has_entry = True
    if not has_entry:
        raise ApiError("Low-T Caps (K:K/min) needs at least one 'TempK:Rate' entry.")


IV_K2400_LOOP_CANONICAL = "Loop (0 \u2192 Max \u2192 0 \u2192 -Max \u2192 0)"

MAPPED_MODULES = {
    "IV_K2400_GUI": {
        "rel_path": "keithley/k2400/IV_K2400_GUI.py",
        "title": "K2400 I-V sweep",
        "gui_class": "MeasurementAppGUI",
        "start_button": "start_button",
        "required_flags": (),
        "running_check": lambda app: bool(getattr(app, "is_running", False)),
        "data_path_getter": lambda app: str(getattr(app, "data_filepath", None) or ""),
        "fields": (
            _field("Sample Name", "entry", lambda a: a.entries["Sample Name"]),
            _field(
                "Max Current (uA)",
                "entry",
                lambda a: a.entries["Max Current"],
                aliases=("Max Current (\u00b5A)",),
                unit="uA",
                numeric="float",
                nonzero=True,
                max_abs=1.05e6,
                active_when=("Sweep Type", "!=", "Custom List"),
            ),
            _field(
                "Step Current (uA)",
                "entry",
                lambda a: a.entries["Step Current"],
                aliases=("Step Current (\u00b5A)",),
                unit="uA",
                numeric="float",
                min_val=0.0,
                strict_min=True,
                max_val=1.05e6,
                active_when=("Sweep Type", "!=", "Custom List"),
            ),
            _field(
                "Num Loops",
                "entry",
                lambda a: a.entries["Num Loops"],
                aliases=("Loops",),
                numeric="int",
                min_val=1,
            ),
            _field(
                "Compliance (V)",
                "entry",
                lambda a: a.entries["Compliance"],
                unit="V",
                numeric="float",
                min_val=200e-6,
                max_val=210.0,
            ),
            _field(
                "Delay (s)",
                "entry",
                lambda a: a.entries["Delay"],
                unit="s",
                numeric="float",
                min_val=0.0,
            ),
            _field(
                "Sweep Type",
                "list",
                lambda a: a.sweep_type_cb,
                is_mode=True,
                choices=(
                    "-Max to Max",
                    "0 to Max",
                    IV_K2400_LOOP_CANONICAL,
                    "Custom List",
                ),
                choice_aliases={
                    "Loop (0 -> Max -> 0 -> -Max -> 0)": IV_K2400_LOOP_CANONICAL,
                    "Loop": IV_K2400_LOOP_CANONICAL,
                },
                on_change="_on_sweep_type_change",
            ),
            _field(
                "Custom Current List (uA)",
                "text",
                lambda a: a.custom_list_text,
                aliases=("Custom Current List (\u00b5A)", "Custom List"),
                unit="uA",
                numeric_list=True,
                max_abs=1.05e6,
                active_when=("Sweep Type", "==", "Custom List"),
            ),
            _field(
                "Keithley 2400 VISA",
                "list",
                lambda a: a.keithley_combobox,
                aliases=("K2400 VISA",),
                allow_unlisted=True,
                is_visa=True,
            ),
            _field(
                "Terminals",
                "list",
                lambda a: a.terminals_cb,
                choices=("Rear", "Front"),
            ),
            _field(
                "Sensing",
                "list",
                lambda a: a.sense_mode_cb,
                choices=("4-Wire", "2-Wire"),
            ),
            _field(
                "Save Location",
                "attr_path",
                lambda a: a,
                aliases=("Save Path", "Save Dir"),
                attr="file_location_path",
                is_dir=True,
            ),
        ),
    },
    "RT_K2400_L350_T_Control_GUI": {
        "rel_path": "keithley/k2400/RT_K2400_L350_T_Control_GUI.py",
        "title": "K2400 + LS350 R-T active",
        "gui_class": "RT_GUI_Active",
        "start_button": "start_button",
        "required_flags": (("PYMEASURE_AVAILABLE", "PyMeasure/PyVISA"),),
        "running_check": lambda app: (
            str(getattr(app, "experiment_state", "idle")).strip().lower() != "idle"
        ),
        "data_path_getter": lambda app: str(getattr(app, "data_filepath", None) or ""),
        "fields": (
            _field("Sample Name", "entry", lambda a: a.entries["Sample Name"]),
            _field(
                "Save Location",
                "disabled_entry",
                lambda a: a.entries["Save Location"],
                aliases=("Save Path", "Save Dir"),
                is_dir=True,
            ),
            _field(
                "Start Temp (K)",
                "entry",
                lambda a: a.entries["Start Temp (K)"],
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "End Temp (K)",
                "entry",
                lambda a: a.entries["End Temp (K)"],
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Ramp Rate (K/min)",
                "entry",
                lambda a: a.entries["Ramp Rate (K/min)"],
                unit="K/min",
                numeric="float",
                nonzero=True,
                min_abs=0.001,
                max_abs=100.0,
            ),
            _field(
                "Safety Cutoff (K)",
                "entry",
                lambda a: a.entries["Safety Cutoff (K)"],
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Source Current (mA)",
                "entry",
                lambda a: a.entries["Source Current (mA)"],
                unit="mA",
                numeric="float",
                nonzero=True,
                max_abs=1050.0,
            ),
            _field(
                "Compliance (V)",
                "entry",
                lambda a: a.entries["Compliance (V)"],
                unit="V",
                numeric="float",
                min_val=200e-6,
                max_val=210.0,
            ),
            _field(
                "Logging Delay (s)",
                "entry",
                lambda a: a.entries["Logging Delay (s)"],
                unit="s",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Terminals",
                "list",
                lambda a: a.terminals_cb,
                choices=("Rear", "Front"),
            ),
            _field(
                "Sensing",
                "list",
                lambda a: a.sense_mode_cb,
                choices=("4-Wire", "2-Wire"),
            ),
            _field(
                "Lakeshore VISA",
                "list",
                lambda a: a.ls_cb,
                aliases=("LS VISA",),
                allow_unlisted=True,
                is_visa=True,
            ),
            _field(
                "Keithley 2400 VISA",
                "list",
                lambda a: a.k2400_cb,
                aliases=("K2400 VISA",),
                allow_unlisted=True,
                is_visa=True,
            ),
        ),
    },
    "Step_Frequency_Scan_E4980A_GUI": {
        "rel_path": "keysight/Step_Frequency_Scan_E4980A_GUI.py",
        "title": "E4980A + LS350 step f-scan",
        "gui_class": "CombinedGUI",
        "start_button": "start_button",
        "required_flags": (("PYVISA_AVAILABLE", "PyVISA"),),
        "running_check": lambda app: bool(getattr(app, "is_running", False)),
        "data_path_getter": lambda app: str(getattr(app, "data_filepath", None) or ""),
        "fields": (
            _field(
                "Setpoints (K)",
                "listbox_floats",
                lambda a: a.listbox,
                aliases=("Temperature Setpoints (K)", "Setpoints"),
                unit="K",
                min_val=0.0,
                strict_min=True,
                max_val=340.0,
                on_change="_sort_listbox",
            ),
            _field(
                "Order",
                "var_choice",
                lambda a: a.sort_var,
                is_mode=True,
                choices=("Ascending", "Descending"),
                on_change="_sort_listbox",
            ),
            _field(
                "Tolerance (K)",
                "entry",
                lambda a: a.entries["tol"]["entry"],
                aliases=("Tolerance (\u00b1K)",),
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Window (s)",
                "entry",
                lambda a: a.entries["soak"]["entry"],
                aliases=("Soak (s)",),
                unit="s",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Drift Lim (K/min)",
                "entry",
                lambda a: a.entries["drift"]["entry"],
                unit="K/min",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Timeout (min)",
                "entry",
                lambda a: a.entries["stab_timeout"]["entry"],
                aliases=("Timeout (min, 0=off)",),
                unit="min",
                numeric="float",
                min_val=0.0,
            ),
            _field(
                "Poll Delay (s)",
                "entry",
                lambda a: a.entries["delay"]["entry"],
                unit="s",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Ramp Mode",
                "radio_var",
                lambda a: a.ramp_mode_var,
                is_mode=True,
                value_map={"Adaptive": "adaptive", "Fixed": "fixed"},
                on_change="_on_ramp_mode_changed",
                disabled_widget_attrs=("rb_adaptive", "rb_fixed"),
            ),
            _field(
                "Step Factor",
                "entry",
                lambda a: a.entries["step_factor"]["entry"],
                numeric="float",
                min_val=0.0,
                strict_min=True,
                active_when=("Ramp Mode", "==", "Adaptive"),
            ),
            _field(
                "First-Step x",
                "entry",
                lambda a: a.entries["first_factor"]["entry"],
                numeric="float",
                min_val=0.0,
                strict_min=True,
                max_val=1.0,
                active_when=("Ramp Mode", "==", "Adaptive"),
            ),
            _field(
                "Min Rate (K/min)",
                "entry",
                lambda a: a.entries["min_rate"]["entry"],
                unit="K/min",
                numeric="float",
                min_val=0.0,
                strict_min=True,
                active_when=("Ramp Mode", "==", "Adaptive"),
            ),
            _field(
                "Max Rate (K/min)",
                "entry",
                lambda a: a.entries["max_rate"]["entry"],
                unit="K/min",
                numeric="float",
                min_val=0.0,
                strict_min=True,
                active_when=("Ramp Mode", "==", "Adaptive"),
            ),
            _field(
                "Fixed Rate (K/min)",
                "entry",
                lambda a: a.entries["rate"]["entry"],
                unit="K/min",
                numeric="float",
                min_val=0.0,
                strict_min=True,
                active_when=("Ramp Mode", "==", "Fixed"),
            ),
            _field(
                "Low-T Caps (K:K/min)",
                "entry",
                lambda a: a.ramp_table_entry,
                aliases=("Low-T Caps", "Ramp Table"),
                custom_validator=_validate_ramp_table_text,
            ),
            _field(
                "Approach Band (K)",
                "entry",
                lambda a: a.entries["app_band"]["entry"],
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Approach Rate (K/min)",
                "entry",
                lambda a: a.entries["app_rate"]["entry"],
                unit="K/min",
                numeric="float",
                min_val=0.0,
                strict_min=True,
            ),
            _field(
                "Approach Mode",
                "list",
                lambda a: a.approach_cb,
                choices=(
                    "Two-stage (default)",
                    "Always from below",
                    "Always from above",
                ),
            ),
            _field(
                "Max Temp (K)",
                "entry",
                lambda a: a.entries["max_temp"]["entry"],
                unit="K",
                numeric="float",
                min_val=0.0,
                strict_min=True,
                max_val=340.0,
            ),
            _field(
                "Heater Range",
                "list",
                lambda a: a.heater_cb,
                choices=("0 (Off)", "1", "2", "3", "4", "5 (Max)"),
            ),
            _field(
                "Auto PID",
                "bool_var",
                lambda a: a.var_auto_pid,
                aliases=("Auto PID per setpoint",),
            ),
            _field(
                "Lakeshore VISA",
                "list",
                lambda a: a.ls_cb,
                aliases=("LS VISA",),
                allow_unlisted=True,
                is_visa=True,
            ),
            _field(
                "Sample Name",
                "entry",
                lambda a: a.lcr_entries["sample_name"],
            ),
            _field(
                "AC Bias (V)",
                "entry",
                lambda a: a.lcr_entries["ac_bias"],
                unit="V",
                numeric="float",
                min_val=0.0,
            ),
            _field(
                "DC Bias (V)",
                "entry",
                lambda a: a.lcr_entries["dc_bias"],
                unit="V",
                numeric="float",
            ),
            _field(
                "Freq Delay (s)",
                "entry",
                lambda a: a.lcr_entries["delay"],
                unit="s",
                numeric="float",
                min_val=0.0,
            ),
            _field(
                "Aperture",
                "list",
                lambda a: a.aper_cb,
                choices=("SHOR", "MED", "LONG"),
            ),
            _field(
                "Cable (m)",
                "list",
                lambda a: a.cable_cb,
                choices=("0", "1", "2", "4"),
                unit="m",
            ),
            _field(
                "LCR VISA",
                "list",
                lambda a: a.lcr_cb,
                aliases=("E4980A VISA",),
                allow_unlisted=True,
                is_visa=True,
            ),
            _field("ALC", "bool_var", lambda a: a.var_alc),
            _field("Open/Short Corr", "bool_var", lambda a: a.var_corr),
            _field(
                "Save Location",
                "attr_path",
                lambda a: a,
                aliases=("Save Dir", "Save Path"),
                attr="save_dir",
                label_attr="save_dir_lbl",
                label_fmt="Save dir: {value}",
                is_dir=True,
            ),
        ),
    },
}


def resolve_module_stem(word):
    """Module stem, filename, or path (any case) -> canonical stem or None."""
    base = os.path.basename(str(word).replace("\\", "/"))
    stem = base[:-3] if base.lower().endswith(".py") else base
    for known in MAPPED_MODULES:
        if known.lower() == stem.lower():
            return known
    return None


def module_script_path(stem):
    """Canonical mapped stem -> absolute path to its *_GUI.py file."""
    rel = MAPPED_MODULES[stem]["rel_path"]
    return os.path.join(PICA_DIR, *rel.split("/"))


def is_start_allowed(stem):
    """True only when stem is explicitly present in START_ALLOWLIST."""
    return stem in START_ALLOWLIST


# ==============================================================================
# VISA STUBBING FOR --check DRY RUNS
# ==============================================================================

class _DummyResourceManager:
    """Offline ResourceManager used during --check so no VISA backend opens."""

    def __init__(self, *args, **kwargs):
        self._closed = False

    def list_resources(self, *args, **kwargs):
        return ()

    def open_resource(self, *args, **kwargs):
        raise RuntimeError("VISA is disabled during --check dry run.")

    def close(self):
        self._closed = True


def _make_stub_pyvisa():
    mod = types.ModuleType("pyvisa")

    class VisaIOError(Exception):
        pass

    errors_mod = types.ModuleType("pyvisa.errors")
    errors_mod.VisaIOError = VisaIOError
    mod.VisaIOError = VisaIOError
    mod.errors = errors_mod
    mod.ResourceManager = _DummyResourceManager
    return mod, errors_mod


@contextlib.contextmanager
def stub_visa_for_check():
    """Keep --check completely offline while preserving installed pyvisa/pymeasure.

    If pyvisa is already loaded or installed, patches only ResourceManager so
    pymeasure imports normally (matching real launch code paths). Falls back to
    a lightweight stub module if pyvisa is not installed. Restores every
    pyvisa* and pymeasure* entry in sys.modules on exit.
    """
    saved_modules = {
        k: v for k, v in sys.modules.items()
        if k == "pyvisa" or k.startswith("pyvisa.")
        or k == "pymeasure" or k.startswith("pymeasure.")
    }
    patched_rm = None
    visa_mod = sys.modules.get("pyvisa")
    if visa_mod is None:
        try:
            import pyvisa as real_pyvisa
            visa_mod = real_pyvisa
        except Exception:
            visa_mod = None

    if visa_mod is not None and hasattr(visa_mod, "ResourceManager"):
        patched_rm = (visa_mod, visa_mod.ResourceManager)
        visa_mod.ResourceManager = _DummyResourceManager
        yielded = visa_mod
    else:
        stub_mod, stub_errors = _make_stub_pyvisa()
        sys.modules["pyvisa"] = stub_mod
        sys.modules["pyvisa.errors"] = stub_errors
        yielded = stub_mod

    try:
        yield yielded
    finally:
        if patched_rm is not None:
            mod_obj, orig_rm = patched_rm
            try:
                mod_obj.ResourceManager = orig_rm
            except Exception:
                pass
        for k in list(sys.modules):
            if (k == "pyvisa" or k.startswith("pyvisa.")
                    or k == "pymeasure" or k.startswith("pymeasure.")):
                if k not in saved_modules:
                    sys.modules.pop(k, None)
        for k, v in saved_modules.items():
            sys.modules[k] = v


# ==============================================================================
# WIDGET INSPECTION, VALIDATION, AND MUTATION
# ==============================================================================

def widget_is_disabled(widget):
    """True when a person could not edit widget (greyed out)."""
    if widget is None:
        return True
    try:
        if widget.instate(["disabled"]):
            return True
        cls = widget.winfo_class()
        if cls in ("TEntry", "TSpinbox") and bool(widget.instate(["readonly"])):
            return True
        return False
    except Exception:
        try:
            return str(widget.cget("state")) == "disabled"
        except Exception:
            return False


def _resolve_target(app, spec):
    try:
        return spec["getter"](app)
    except Exception as e:
        raise ApiError(
            f"Mapped field '{spec['name']}' could not be located on GUI: {e}"
        )


def field_is_disabled(app, spec):
    kind = spec["kind"]
    if kind in ("disabled_entry", "attr_path", "bool_var", "var_choice"):
        return False
    if kind == "radio_var":
        attrs = spec.get("disabled_widget_attrs") or ()
        if not attrs:
            return False
        widgets = [getattr(app, attr, None) for attr in attrs]
        widgets = [w for w in widgets if w is not None]
        return bool(widgets) and all(widget_is_disabled(w) for w in widgets)
    try:
        w = _resolve_target(app, spec)
    except ApiError:
        return True
    return widget_is_disabled(w)


def field_choices(app, spec):
    kind = spec["kind"]
    if kind == "bool_var":
        return ["on", "off"]
    if kind == "radio_var":
        return list(spec["value_map"].keys())
    if kind in ("list", "var_choice"):
        if spec.get("allow_unlisted"):
            return []
        raw = spec.get("choices")
        if callable(raw):
            return [str(v) for v in raw(app)]
        if raw:
            return [str(v) for v in raw]
        try:
            w = _resolve_target(app, spec)
            return [str(v) for v in (w.cget("values") or ())]
        except Exception:
            return []
    return []


def read_field_value(app, spec):
    """Current field value as human-readable text."""
    kind = spec["kind"]
    try:
        target = _resolve_target(app, spec)
        if kind in ("entry", "disabled_entry", "list"):
            return str(target.get())
        if kind == "text":
            return target.get("1.0", "end").strip()
        if kind == "bool_var":
            return "on" if bool(target.get()) else "off"
        if kind == "var_choice":
            return str(target.get())
        if kind == "radio_var":
            cur = str(target.get())
            for label, raw in spec["value_map"].items():
                if str(raw).lower() == cur.lower():
                    return label
            return cur
        if kind == "attr_path":
            return str(getattr(app, spec["attr"], "") or "")
        if kind == "listbox_floats":
            items = list(target.get(0, "end"))
            return ", ".join(str(x) for x in items)
    except Exception:
        return ""
    return ""


def find_field_spec(module_spec, name):
    """Lookup field spec by canonical name or unique alias (normalizing mu)."""
    key = _lookup_key(name)
    for spec in module_spec["fields"]:
        if _lookup_key(spec["name"]) == key:
            return spec
    hits = [
        spec for spec in module_spec["fields"]
        if any(_lookup_key(a) == key for a in spec.get("aliases", ()))
    ]
    return hits[0] if len(hits) == 1 else None


def unknown_field_message(module_spec, name):
    words = [
        w for w in _lookup_key(name).replace("(", " ").replace(")", " ").split()
        if len(w) > 2
    ]
    near = [
        f["name"] for f in module_spec["fields"]
        if any(w in _lookup_key(f["name"]) for w in words)
    ]
    hint = (
        f" Did you mean: {', '.join(near[:6])}?"
        if near
        else " Run with --check to list the fields."
    )
    return f"Unknown field '{name}'.{hint}"


def _check_numeric_bounds(spec, num):
    unit = f" {spec['unit']}" if spec.get("unit") else ""
    if spec.get("nonzero") and num == 0:
        raise ApiError(f"'{spec['name']}' must not be zero.")
    if spec.get("min_val") is not None:
        lo = spec["min_val"]
        if (num <= lo) if spec.get("strict_min") else (num < lo):
            op = ">" if spec.get("strict_min") else ">="
            raise ApiError(f"'{spec['name']}' must be {op} {lo:g}{unit}, got {num:g}{unit}.")
    if spec.get("max_val") is not None and num > spec["max_val"]:
        raise ApiError(
            f"'{spec['name']}' must be <= {spec['max_val']:g}{unit}, got {num:g}{unit}."
        )
    if spec.get("min_abs") is not None and abs(num) < spec["min_abs"]:
        raise ApiError(
            f"'{spec['name']}' magnitude must be >= {spec['min_abs']:g}{unit}, got {num:g}{unit}."
        )
    if spec.get("max_abs") is not None and abs(num) > spec["max_abs"]:
        raise ApiError(
            f"'{spec['name']}' magnitude must be <= {spec['max_abs']:g}{unit}, got {num:g}{unit}."
        )


def _parse_numeric_value(spec, value):
    raw = str(value).strip()
    unit_hint = f" in {spec['unit']}" if spec.get("unit") else ""
    if "_" in raw:
        raise ApiError(
            f"'{spec['name']}' expects a plain number{unit_hint} (no underscores), got '{value}'."
        )
    if spec["numeric"] == "int":
        try:
            ival = int(raw)
        except ValueError:
            raise ApiError(
                f"'{spec['name']}' expects a whole number{unit_hint}, got '{value}'."
            )
        _check_numeric_bounds(spec, ival)
        return str(ival)
    try:
        fval = float(raw)
    except ValueError:
        raise ApiError(
            f"'{spec['name']}' expects a plain number{unit_hint}, got '{value}'."
        )
    if not math.isfinite(fval):
        raise ApiError(f"'{spec['name']}' must be a finite number, got '{value}'.")
    _check_numeric_bounds(spec, fval)
    return raw


def _parse_listbox_floats(spec, value):
    cleaned = str(value).replace(",", " ").replace(";", " ")
    tokens = cleaned.split()
    if not tokens:
        raise ApiError(
            f"'{spec['name']}' needs at least one value (e.g. '100, 150, 200')."
        )
    parsed = []
    for tok in tokens:
        if "_" in tok:
            raise ApiError(
                f"'{spec['name']}': '{tok}' contains an invalid underscore."
            )
        try:
            v = float(tok)
        except ValueError:
            unit = spec["unit"] or "numeric"
            raise ApiError(
                f"'{spec['name']}': '{tok}' is not a plain number in {unit}."
            )
        if not math.isfinite(v):
            raise ApiError(f"'{spec['name']}': '{tok}' must be finite.")
        _check_numeric_bounds(spec, v)
        parsed.append(v)
    return parsed


def _normalize_visa_address(value):
    text = str(value).strip()
    if "  ->  " in text:
        return text.split("  ->  ", 1)[0].strip()
    return text


def _validate_visa_value(spec, value):
    text = str(value).strip()
    if not text:
        raise ApiError(f"'{spec['name']}' cannot be empty.")
    addr = _normalize_visa_address(text)
    if not _VISA_ADDR_RE.match(addr):
        raise ApiError(
            f"'{spec['name']}' does not look like a VISA address: '{value}' "
            "(expected e.g. GPIB0::24::INSTR, ASRL3::INSTR, USB0::..., TCPIP0::...)."
        )
    return text


def _validate_directory_value(spec, value):
    path = str(value).strip()
    if not path:
        raise ApiError(f"'{spec['name']}' cannot be empty.")
    if not os.path.isabs(path):
        raise ApiError(
            f"'{spec['name']}' must be an absolute folder path, got '{value}'."
        )
    if not os.path.isdir(path):
        raise ApiError(f"'{spec['name']}' folder does not exist: '{path}'.")
    return path


def check_field_value(app, spec, value):
    """Validate and normalize value for spec. Raises ApiError on mismatch."""
    kind = spec["kind"]
    if kind == "bool_var":
        low = str(value).strip().lower()
        if low in API_TRUE:
            return "on"
        if low in API_FALSE:
            return "off"
        raise ApiError(
            f"'{spec['name']}' is a boolean option: use on/off, true/false, "
            f"yes/no or 1/0, not '{value}'."
        )
    if kind == "radio_var":
        key = _lookup_key(value)
        for label, raw in spec["value_map"].items():
            if _lookup_key(label) == key or _lookup_key(raw) == key:
                return label
        shown = ", ".join(spec["value_map"].keys())
        raise ApiError(
            f"'{spec['name']}' cannot take '{value}'. Choices: {shown}."
        )
    if kind == "listbox_floats":
        return _parse_listbox_floats(spec, value)
    if kind in ("list", "var_choice"):
        alias_map = {
            _lookup_key(k): v for k, v in spec.get("choice_aliases", {}).items()
        }
        normalized = alias_map.get(_lookup_key(value), value)
        if spec.get("is_visa"):
            return _validate_visa_value(spec, normalized)
        choices = field_choices(app, spec)
        if choices:
            for choice in choices:
                if _lookup_key(choice) == _lookup_key(normalized):
                    return choice
            shown = ", ".join(choices[:12]) + (" ..." if len(choices) > 12 else "")
            raise ApiError(
                f"'{spec['name']}' cannot take '{value}'. Choices: {shown}."
            )
        return str(normalized).strip()
    if spec.get("is_dir"):
        return _validate_directory_value(spec, value)
    if spec.get("numeric"):
        return _parse_numeric_value(spec, value)
    if spec.get("numeric_list"):
        _parse_listbox_floats(spec, value)
        return str(value).strip()
    if spec.get("custom_validator"):
        spec["custom_validator"](value)
    return str(value)


def _fire_binding(widget, sequence):
    """Run widget's own key handler directly (same technique as CCR API block)."""
    try:
        script = widget.bind(sequence)
    except Exception:
        return
    if not script:
        return
    script = script.replace("%#", "0")
    for code in "bfhkstwxyAEKNTXYD":
        script = script.replace("%" + code, "??")
    script = script.replace("%W", str(widget))
    try:
        widget.tk.eval(script)
    except Exception:
        pass


def _call_on_change(app, spec):
    cb_name = spec.get("on_change")
    if not cb_name:
        return
    cb = getattr(app, cb_name, None)
    if callable(cb):
        cb()


def write_field_value(app, spec, normalized_value):
    """Write a validated value into the live GUI widget/attribute."""
    kind = spec["kind"]
    if field_is_disabled(app, spec):
        raise ApiError(
            f"'{spec['name']}' is greyed out right now; change the mode that enables it first."
        )
    target = _resolve_target(app, spec)

    if kind == "entry":
        target.delete(0, "end")
        target.insert(0, normalized_value)
        _fire_binding(target, "<KeyRelease>")
    elif kind == "disabled_entry":
        target.config(state="normal")
        try:
            target.delete(0, "end")
            target.insert(0, normalized_value)
        finally:
            target.config(state="disabled")
    elif kind == "text":
        target.delete("1.0", "end")
        target.insert("1.0", normalized_value)
        _fire_binding(target, "<KeyRelease>")
    elif kind == "list":
        target.set(normalized_value)
        try:
            choices = [str(v) for v in (target.cget("values") or ())]
        except Exception:
            choices = []
        if normalized_value in choices:
            try:
                target.event_generate("<<ComboboxSelected>>")
            except Exception:
                pass
        else:
            _fire_binding(target, "<KeyRelease>")
        _call_on_change(app, spec)
    elif kind == "var_choice":
        target.set(normalized_value)
        _call_on_change(app, spec)
    elif kind == "bool_var":
        target.set(normalized_value == "on")
        _call_on_change(app, spec)
    elif kind == "radio_var":
        raw_val = spec["value_map"][normalized_value]
        target.set(raw_val)
        _call_on_change(app, spec)
    elif kind == "attr_path":
        setattr(app, spec["attr"], normalized_value)
        label_attr = spec.get("label_attr")
        if label_attr:
            lbl = getattr(app, label_attr, None)
            if lbl is not None:
                try:
                    lbl.config(text=spec["label_fmt"].format(value=normalized_value))
                except Exception:
                    pass
    elif kind == "listbox_floats":
        target.delete(0, "end")
        for v in normalized_value:
            target.insert("end", f"{v:.2f}")
        _call_on_change(app, spec)
    else:
        raise ApiError(f"Unsupported mapped field kind '{kind}'.")


# ==============================================================================
# SAFE DIALOG & CALLBACK EXCEPTION INTERCEPTION FOR --start
# ==============================================================================

@contextlib.contextmanager
def intercept_messageboxes(module_ns=None):
    """Capture Tk dialog calls during --start without blocking.

    Error/warning/info dialogs are recorded; confirmation prompts (askyesno,
    askokcancel, askretrycancel, askquestion, askyesnocancel) and interactive
    input dialogs (simpledialog / filedialog) are NEVER auto-accepted.
    """
    events = []
    patches = []

    def _make_info(kind):
        def _handler(title=None, message=None, **kw):
            events.append({
                "kind": kind,
                "title": "" if title is None else str(title),
                "message": "" if message is None else str(message),
            })
            return "ok"
        return _handler

    def _make_confirm(kind):
        def _handler(title=None, message=None, **kw):
            events.append({
                "kind": "confirm_blocked",
                "dialog": kind,
                "title": "" if title is None else str(title),
                "message": "" if message is None else str(message),
            })
            if kind == "askquestion":
                return "no"
            if kind == "askyesnocancel":
                return None
            return False
        return _handler

    def _make_input_block(kind, ret_val):
        def _handler(title=None, prompt=None, **kw):
            events.append({
                "kind": "confirm_blocked",
                "dialog": kind,
                "title": "" if title is None else str(title),
                "message": "" if prompt is None else str(prompt),
            })
            return ret_val
        return _handler

    mb_targets = []
    try:
        import tkinter.messagebox as tk_mb
        mb_targets.append(tk_mb)
    except Exception:
        pass
    if isinstance(module_ns, dict):
        ns_mb = module_ns.get("messagebox")
        if ns_mb is not None and ns_mb not in mb_targets:
            mb_targets.append(ns_mb)

    for mb in mb_targets:
        for name in ("showerror", "showwarning", "showinfo"):
            if hasattr(mb, name):
                patches.append((mb, name, getattr(mb, name)))
                setattr(mb, name, _make_info(name))
        for name in (
            "askyesno", "askokcancel", "askretrycancel", "askyesnocancel", "askquestion"
        ):
            if hasattr(mb, name):
                patches.append((mb, name, getattr(mb, name)))
                setattr(mb, name, _make_confirm(name))

    for mod_name, fn_names, ret_val in (
        ("tkinter.simpledialog", ("askstring", "askinteger", "askfloat"), None),
        (
            "tkinter.filedialog",
            ("askdirectory", "askopenfilename", "askopenfilenames", "asksaveasfilename"),
            "",
        ),
    ):
        mod_obj = sys.modules.get(mod_name)
        if mod_obj is None:
            continue
        for fn in fn_names:
            if hasattr(mod_obj, fn):
                patches.append((mod_obj, fn, getattr(mod_obj, fn)))
                setattr(mod_obj, fn, _make_input_block(fn, ret_val))

    try:
        yield events
    finally:
        for obj, name, orig in reversed(patches):
            try:
                setattr(obj, name, orig)
            except Exception:
                pass


@contextlib.contextmanager
def capture_tk_callback_exceptions(root):
    """Capture uncaught exceptions routed through root.report_callback_exception."""
    caught = []
    if root is None or not hasattr(root, "report_callback_exception"):
        yield caught
        return
    orig = root.report_callback_exception

    def _hook(exc, val, tb):
        caught.append((exc, val, tb))

    root.report_callback_exception = _hook
    try:
        yield caught
    finally:
        try:
            root.report_callback_exception = orig
        except Exception:
            pass


# ==============================================================================
# REPORTING, APPLY, CHECK, AND EXECUTION
# ==============================================================================

def _safe_print(text, stream=None):
    """Print human-readable output without failing on cp1252 Windows consoles."""
    target = sys.stdout if stream is None else stream
    enc = getattr(target, "encoding", None) or "utf-8"
    try:
        print(text, file=target, flush=True)
    except UnicodeEncodeError:
        safe = str(text).encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, file=target, flush=True)


def _say(app, message, error=False, echo=True):
    if echo:
        try:
            _safe_print(message, stream=sys.stderr if error else sys.stdout)
        except Exception:
            pass
    try:
        app.log(message)
    except Exception:
        pass


def fields_report(app, module_spec):
    out = []
    for spec in module_spec["fields"]:
        out.append({
            "name": spec["name"],
            "aliases": list(spec.get("aliases", ())),
            "kind": spec["kind"],
            "unit": spec.get("unit", ""),
            "value": read_field_value(app, spec),
            "choices": field_choices(app, spec),
            "disabled": field_is_disabled(app, spec),
        })
    return out


def _check_active_when(spec, final_mode_values):
    rule = spec.get("active_when")
    if not rule:
        return None
    dep_name, op, target_val = rule
    cur_val = final_mode_values.get(dep_name, "")
    match = _lookup_key(cur_val) == _lookup_key(target_val)
    if op == "==" and not match:
        return (
            f"'{spec['name']}' is only active when '{dep_name}' is '{target_val}' "
            f"(currently '{cur_val}')."
        )
    if op == "!=" and match:
        return (
            f"'{spec['name']}' is inactive when '{dep_name}' is '{target_val}'."
        )
    return None


def validate_request(app, module_spec, sets):
    """Atomic pre-check: names, alias duplicates, values, modes, VISA duplicates."""
    errors = []
    warnings = []
    resolved = []
    seen_canonical = {}

    for raw_name, raw_value in sets:
        spec = find_field_spec(module_spec, raw_name)
        if spec is None:
            errors.append(unknown_field_message(module_spec, raw_name))
            continue
        canonical = spec["name"]
        if canonical in seen_canonical:
            errors.append(
                f"Field '{canonical}' is set twice (via '{seen_canonical[canonical]}' and '{raw_name}')."
            )
            continue
        seen_canonical[canonical] = raw_name
        try:
            normalized = check_field_value(app, spec, raw_value)
        except ApiError as e:
            errors.append(str(e))
            continue
        resolved.append((spec, normalized))

    if errors:
        return errors, warnings, []

    # Compute final effective mode values (from sets if given, else live GUI)
    final_modes = {}
    for spec in module_spec["fields"]:
        if spec.get("is_mode"):
            final_modes[spec["name"]] = read_field_value(app, spec)
    for spec, normalized in resolved:
        if spec.get("is_mode"):
            final_modes[spec["name"]] = str(normalized)

    # Check active_when against final modes so inactive/ignored values fail atomically
    for spec, _normalized in resolved:
        msg = _check_active_when(spec, final_modes)
        if msg:
            errors.append(msg)

    # Check duplicate VISA addresses across instruments in final state
    visa_by_addr = {}
    set_map = {spec["name"]: normalized for spec, normalized in resolved}
    for spec in module_spec["fields"]:
        if not spec.get("is_visa"):
            continue
        val = set_map.get(spec["name"], read_field_value(app, spec))
        addr = _normalize_visa_address(val)
        if not addr:
            continue
        key = addr.upper()
        if key in visa_by_addr and (
            spec["name"] in set_map or visa_by_addr[key] in set_map
        ):
            errors.append(
                f"Duplicate VISA address '{addr}' assigned to both "
                f"'{visa_by_addr[key]}' and '{spec['name']}'."
            )
        else:
            visa_by_addr[key] = spec["name"]

    # Warn if listbox_floats rounding/deduplication collapses setpoints
    for spec, normalized in resolved:
        if spec["kind"] == "listbox_floats":
            formatted = [f"{v:.2f}" for v in normalized]
            unique_fmt = set(formatted)
            if len(unique_fmt) < len(normalized):
                warnings.append(
                    f"'{spec['name']}': rounding to 0.01 K / deduplication reduced "
                    f"{len(normalized)} values to {len(unique_fmt)} unique setpoint(s)."
                )

    return errors, warnings, resolved


def apply_request(app, stem, sets, start=False, echo=True, module_ns=None, root=None):
    """Validate atomically, apply sets (mode fields first), then optionally start."""
    module_spec = MAPPED_MODULES[stem]
    report = {
        "module": stem,
        "runner": "parameter_api_runner",
        "start_allowed": is_start_allowed(stem),
        "outcome": "filled",
        "sets": [],
        "errors": [],
        "warnings": [],
        "started": False,
        "data_path": "",
    }

    def fail(message, tail, outcome="rejected"):
        report["outcome"] = outcome
        report["errors"].append(message)
        _say(app, f"PARAMETER API ERROR: {message} {tail}", error=True, echo=echo)
        return report

    if start and not is_start_allowed(stem):
        return fail(
            f"--start is not yet enabled for '{stem}' (not in START_ALLOWLIST). "
            "Launch without --start to pre-fill the window, then inspect and press Start manually.",
            "Nothing was filled or started.",
            outcome="rejected",
        )

    errors, warnings, resolved = validate_request(app, module_spec, sets)
    report["warnings"].extend(warnings)
    if errors:
        for err in errors:
            fail(err, "Nothing was filled or started.", outcome="rejected")
        return report

    # Apply mode-switching fields first so dependent fields are enabled regardless of flag order
    ordered = [item for item in resolved if item[0].get("is_mode")] + [
        item for item in resolved if not item[0].get("is_mode")
    ]
    applied_by_name = {}
    for spec, normalized in ordered:
        try:
            old = read_field_value(app, spec)
            write_field_value(app, spec, normalized)
        except ApiError as e:
            return fail(str(e), "Filling stopped here; not started.", outcome="rejected")
        new = read_field_value(app, spec)
        applied_by_name[spec["name"]] = {"name": spec["name"], "old": old, "new": new}
        _say(app, f"PARAMETER API: {spec['name']}: '{old}' -> '{new}'", echo=echo)

    # Report sets in caller's original order
    for spec, _normalized in resolved:
        if spec["name"] in applied_by_name:
            report["sets"].append(applied_by_name[spec["name"]])

    if start:
        btn_attr = module_spec.get("start_button")
        button = getattr(app, btn_attr, None) if btn_attr else None
        if button is None or widget_is_disabled(button):
            return fail(
                "The Start button is not available right now.",
                "Not started.",
                outcome="rejected",
            )
        _say(app, "PARAMETER API: pressing Start.", echo=echo)
        tk_root = root if root is not None else getattr(app, "root", None)
        invoke_exc = None
        with intercept_messageboxes(module_ns=module_ns) as dialogs, \
                capture_tk_callback_exceptions(tk_root) as cb_excs:
            try:
                button.invoke()
            except Exception as e:
                invoke_exc = e

        dialog_msgs = []
        for ev in dialogs:
            if ev["kind"] in ("showerror", "showwarning"):
                dialog_msgs.append(f"{ev['title']}: {ev['message']}".strip(": "))
            elif ev["kind"] == "confirm_blocked":
                dialog_msgs.append(
                    f"Blocked confirmation dialog ({ev['title']}): {ev['message']}".strip(": ")
                )

        running_now = bool(module_spec["running_check"](app))
        report["data_path"] = module_spec["data_path_getter"](app) if running_now else ""
        report["started"] = running_now

        if invoke_exc is not None or cb_excs:
            exc_msgs = []
            if invoke_exc is not None:
                exc_msgs.append(f"Start raised an exception: {invoke_exc}")
            for _exc_t, exc_v, _tb in cb_excs:
                exc_msgs.append(f"Start callback raised an exception: {exc_v}")
            if running_now:
                exc_msgs.append(
                    "WARNING: GUI still reports running state after Start exception; "
                    "check instrument output immediately."
                )
            for msg in exc_msgs:
                report["errors"].append(msg)
                _say(app, f"PARAMETER API ERROR: {msg}", error=True, echo=echo)
            report["warnings"].extend(dialog_msgs)
            report["outcome"] = "failed"
            return report

        if running_now:
            if dialog_msgs:
                report["warnings"].extend(dialog_msgs)
                report["outcome"] = "started_with_warnings"
            else:
                report["outcome"] = "start_accepted"
            return report

        if not dialog_msgs:
            dialog_msgs.append(
                "Start button was invoked but the measurement did not enter a running state."
            )
        for msg in dialog_msgs:
            report["errors"].append(msg)
            _say(app, f"PARAMETER API ERROR: Start rejected ({msg})", error=True, echo=echo)
        report["outcome"] = "rejected"
        return report

    return report


def check_app(app, stem, sets):
    """Dry run against an already-constructed hidden app instance."""
    module_spec = MAPPED_MODULES[stem]
    before_fields = fields_report(app, module_spec)
    report = apply_request(app, stem, sets, start=False, echo=False)
    report["fields"] = before_fields
    report["outcome"] = "checked" if not report["errors"] else "rejected"
    return report


def load_module_namespace(stem):
    """Load an unmodified PICA module file via runpy without running __main__."""
    script_path = module_script_path(stem)
    script_dir = os.path.dirname(script_path)
    prev_cwd = os.getcwd()
    inserted = False
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
        inserted = True
    try:
        os.chdir(script_dir)
        ns = runpy.run_path(script_path, run_name="__pica_api_loaded__")
    finally:
        os.chdir(prev_cwd)
        if inserted:
            try:
                sys.path.remove(script_dir)
            except ValueError:
                pass
    return script_path, ns


def rebind_picklable_helpers(ns, gui_class_name):
    """Point module live globals' run_script_process at picklable spawn_target version.

    Modules loaded via runpy.run_path(..., run_name='__pica_api_loaded__') define a
    local run_script_process function that Windows multiprocessing 'spawn' cannot
    pickle. Rebinding it in gui_cls.__init__.__globals__ restores Plotter / GPIB /
    VISA Scanner child-process buttons without modifying the module source.
    """
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    from pica import spawn_target
    gui_cls = ns[gui_class_name]
    live_globals = gui_cls.__init__.__globals__
    if "run_script_process" in live_globals:
        live_globals["run_script_process"] = spawn_target.run_script_process
    return live_globals


def run_check_in_process(stem, sets):
    """Build a hidden window with stubbed VISA, validate & fill sets, destroy."""
    import tkinter as tk

    module_spec = MAPPED_MODULES[stem]
    with stub_visa_for_check():
        _script_path, ns = load_module_namespace(stem)
        gui_cls = ns[module_spec["gui_class"]]
        root = tk.Tk()
        root.withdraw()
        root.state = lambda *a, **k: "withdrawn"
        app = None
        try:
            app = gui_cls(root)
            return check_app(app, stem, sets)
        finally:
            if app is not None:
                atexit_cb = getattr(app, "_atexit_shutdown", None)
                if atexit_cb is not None:
                    try:
                        atexit.unregister(atexit_cb)
                    except Exception:
                        pass
            try:
                root.destroy()
            except Exception:
                pass


def print_check_report(report, as_json):
    if as_json:
        print(json.dumps(report), flush=True)
        return
    _safe_print(
        f"{report['module']}: {len(report['fields'])} mapped fields "
        f"(start_allowed={report['start_allowed']})"
    )
    for f in report["fields"]:
        unit = f" [{f['unit']}]" if f.get("unit") else ""
        extra = f"  ({', '.join(f['choices'][:8])})" if f["choices"] else ""
        grey = "  (greyed out)" if f["disabled"] else ""
        _safe_print(f"  {f['name']}{unit} = '{f['value']}'{extra}{grey}")
    for s in report["sets"]:
        _safe_print(f"  would set {s['name']}: '{s['old']}' -> '{s['new']}'")
    for w in report.get("warnings", []):
        _safe_print(f"  WARNING: {w}")
    for e in report["errors"]:
        _safe_print(f"  ERROR: {e}")
    _safe_print(
        "Check OK (fields & limits validated; nothing was started)."
        if not report["errors"]
        else "Check FAILED: nothing was started."
    )


def _setup_interactive_hooks(script_path, source=None):
    """Apply standard PICA window & console-log hooks for interactive launches."""
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)
    log_session = None
    try:
        from pica import spawn_target
        spawn_target.use_pica_icon()
        spawn_target.bring_to_front_once()
        if spawn_target.should_auto_maximize(script_path):
            spawn_target.maximize_first_window_once()
        spawn_target.optimize_tk_responsiveness()
    except Exception:
        pass
    try:
        from pica import console_log
        launch_source = source or console_log.take_launch_source("parameter-api")
        log_session = console_log.install(script_path, source=launch_source, staged=False)
    except Exception:
        log_session = None
    return log_session


def _extract_runner_flags(words):
    """Extract runner-only flags (--source) without touching --set/--cmd values."""
    source = None
    filtered = []
    i = 0
    while i < len(words):
        w = words[i]
        if w in ("--set", "--cmd"):
            filtered.append(w)
            if i + 1 < len(words):
                filtered.append(words[i + 1])
                i += 2
                continue
            i += 1
            continue
        if w.startswith(("--set=", "--cmd=")):
            filtered.append(w)
            i += 1
            continue
        if w == "--source" and i + 1 < len(words):
            source = words[i + 1]
            i += 2
            continue
        if w.startswith("--source="):
            source = w.split("=", 1)[1]
            i += 1
            continue
        filtered.append(w)
        i += 1
    return source, filtered


RUNNER_HELP = """PICA External Parameter API Runner (Option 1B)
Usage:
  python -m pica.utils.parameter_api_runner <module> --check [--json] [--set ...]
  python -m pica.utils.parameter_api_runner <module> --set "Field=value" [--cmd "..."]
  python -m pica.utils.parameter_api_runner --list-modules [--json]

Flags:
  --set "Field=value"      fill one reviewed field (repeatable)
  --cmd "A=1; B=2; start"  fill several fields; 'start' requests --start
  --start                  press Start (only for modules in START_ALLOWLIST)
  --check, --list-fields   dry run in a hidden window with VISA stubbed off
  --json                   JSON output for --check or --list-modules
  --list-modules           list mapped non-CCR modules and --start status
  -h, --help               show this help"""


def main(argv=None):
    words = list(sys.argv[1:] if argv is None else argv)
    if not words or words[0] in API_HELP_FLAGS:
        print(RUNNER_HELP, flush=True)
        return 0

    if words[0] == "--list-modules":
        as_json = "--json" in words[1:]
        rows = [
            {
                "module": stem,
                "rel_path": spec["rel_path"],
                "title": spec["title"],
                "start_allowed": is_start_allowed(stem),
                "field_count": len(spec["fields"]),
            }
            for stem, spec in MAPPED_MODULES.items()
        ]
        if as_json:
            print(json.dumps({"modules": rows}), flush=True)
        else:
            for r in rows:
                flag = (
                    "start=ENABLED"
                    if r["start_allowed"]
                    else "start=DISABLED (--check/fill only)"
                )
                _safe_print(
                    f"  {r['module']} ({r['field_count']} fields, {flag}) - {r['title']}"
                )
        return 0

    source, words = _extract_runner_flags(words)

    if not words or words[0].startswith("-"):
        print(
            "PARAMETER API ERROR: First argument must be a mapped module name "
            "(run with --list-modules).",
            file=sys.stderr,
            flush=True,
        )
        return 2

    target_word = words[0]
    api_words = words[1:]
    stem = resolve_module_stem(target_word)
    if stem is None:
        known = ", ".join(MAPPED_MODULES)
        print(
            f"PARAMETER API ERROR: '{target_word}' is not a mapped module. "
            f"Mapped modules: {known}.",
            file=sys.stderr,
            flush=True,
        )
        return 2

    try:
        req = api_parse_argv(api_words)
    except ApiError as e:
        print(f"PARAMETER API ERROR: {e} Nothing was started.", file=sys.stderr, flush=True)
        return 2

    if req["help"]:
        print(RUNNER_HELP, flush=True)
        return 0

    if req["check"]:
        try:
            report = run_check_in_process(stem, req["sets"])
        except Exception as e:
            report = {
                "module": stem,
                "runner": "parameter_api_runner",
                "start_allowed": is_start_allowed(stem),
                "outcome": "failed",
                "fields": [],
                "sets": [],
                "errors": [f"Check failed: {e}"],
                "warnings": [],
                "started": False,
                "data_path": "",
            }
        print_check_report(report, req["json"])
        return 1 if report["errors"] else 0

    if req["start"] and not is_start_allowed(stem):
        print(
            f"PARAMETER API ERROR: --start is not yet enabled for '{stem}' "
            "(not in START_ALLOWLIST). Launch without --start to pre-fill the "
            "window, then inspect and press Start manually. Nothing was started.",
            file=sys.stderr,
            flush=True,
        )
        return 2

    script_path = module_script_path(stem)
    log_session = _setup_interactive_hooks(script_path, source=source)
    close_reason = "window closed"
    outcome_holder = {}
    try:
        import tkinter as tk
        os.chdir(os.path.dirname(script_path))
        _, ns = load_module_namespace(stem)
        spec = MAPPED_MODULES[stem]
        for flag_name, dep_label in spec.get("required_flags", ()):
            if not ns.get(flag_name, True):
                print(
                    f"PARAMETER API ERROR: {stem} requires {dep_label}, which is not installed.",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
        rebind_picklable_helpers(ns, spec["gui_class"])
        gui_cls = ns[spec["gui_class"]]
        root = tk.Tk()
        app = gui_cls(root)

        def _do_apply():
            rep = apply_request(
                app,
                stem,
                req["sets"],
                start=req["start"],
                echo=True,
                module_ns=ns,
                root=root,
            )
            outcome_holder["report"] = rep
            _say(
                app,
                f"PARAMETER API OUTCOME: outcome={rep['outcome']} "
                f"started={rep['started']}"
                + (f" data_path={rep['data_path']}" if rep["data_path"] else ""),
                error=bool(rep["errors"]),
                echo=True,
            )

        root.after(API_APPLY_DELAY_MS, _do_apply)
        root.mainloop()
        rep = outcome_holder.get("report")
        return 1 if (rep and rep.get("errors")) else 0
    except KeyboardInterrupt:
        close_reason = "interrupted"
        raise
    except Exception as e:
        close_reason = "exception"
        if log_session is not None:
            import traceback
            log_session.write_traceback(traceback.format_exc())
        print(f"PARAMETER API ERROR: {e}", file=sys.stderr, flush=True)
        return 1
    finally:
        if log_session is not None:
            log_session.close(close_reason)


if __name__ == "__main__":
    raise SystemExit(main())
