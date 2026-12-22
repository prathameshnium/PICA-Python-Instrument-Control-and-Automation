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
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pica.utils.api_maps import (  # noqa: E402,F401
    ALL_MAPPED_MODULES as MAPPED_MODULES,
    EXCLUDED_NON_CCR_MODULES,
    IV_K2400_LOOP_CANONICAL,
)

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
    r"TCPIP\d*::[^:\s]+(?:::[^:\s]+)*::(?:INSTR|SOCKET))$",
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
    if kind in ("disabled_entry", "attr_path", "attr_float_list", "bool_var", "var_choice", "var_entry"):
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
    if kind in ("bool_var", "check_widget"):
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
        if kind in ("entry", "disabled_entry", "list", "var_entry", "scale"):
            return str(target.get())
        if kind == "text":
            return target.get("1.0", "end").strip()
        if kind == "bool_var":
            return "on" if bool(target.get()) else "off"
        if kind == "check_widget":
            return "on" if bool(target.instate(["selected"])) else "off"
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
        if kind == "attr_float_list":
            items = list(getattr(app, spec["attr"], ()) or ())
            return ", ".join(f"{float(x):g}" for x in items)
        if kind in ("listbox_floats", "listbox_strings"):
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
    if kind in ("bool_var", "check_widget"):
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
    if kind in ("listbox_floats", "attr_float_list"):
        return _parse_listbox_floats(spec, value)
    if kind == "listbox_strings":
        parts = [p.strip() for p in re.split(r"[,;\r\n]+", str(value)) if p.strip()]
        if not parts:
            raise ApiError(f"'{spec['name']}' needs at least one item.")
        return parts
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
    if spec.get("is_visa"):
        return _validate_visa_value(spec, value)
    if spec.get("is_dir"):
        return _validate_directory_value(spec, value)
    if spec.get("numeric") or kind == "scale":
        num_spec = spec if spec.get("numeric") else dict(spec, numeric="float")
        return _parse_numeric_value(num_spec, value)
    if spec.get("numeric_list"):
        _parse_listbox_floats(spec, value)
        return str(value).strip()
    if spec.get("custom_validator"):
        try:
            spec["custom_validator"](value)
        except ApiError:
            raise
        except ValueError as e:
            raise ApiError(str(e))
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
    elif kind == "var_entry":
        target.set(normalized_value)
        _call_on_change(app, spec)
    elif kind == "bool_var":
        target.set(normalized_value == "on")
        _call_on_change(app, spec)
    elif kind == "check_widget":
        if (normalized_value == "on") != bool(target.instate(["selected"])):
            target.invoke()
        else:
            _call_on_change(app, spec)
    elif kind == "radio_var":
        raw_val = spec["value_map"][normalized_value]
        target.set(raw_val)
        _call_on_change(app, spec)
    elif kind == "scale":
        target.set(float(normalized_value))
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
    elif kind == "attr_float_list":
        setattr(app, spec["attr"], list(normalized_value))
        _call_on_change(app, spec)
    elif kind == "listbox_floats":
        target.delete(0, "end")
        for v in normalized_value:
            target.insert("end", f"{v:.2f}")
        _call_on_change(app, spec)
    elif kind == "listbox_strings":
        target.delete(0, "end")
        for item in normalized_value:
            target.insert("end", str(item))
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

    # Check active_when and mode_bounds against final modes so inactive/out-of-range values fail atomically
    for spec, normalized in resolved:
        msg = _check_active_when(spec, final_modes)
        if msg:
            errors.append(msg)
            continue
        mb = spec.get("mode_bounds")
        if mb:
            dep_name, table = mb
            cur_mode = final_modes.get(dep_name, "")
            bounds = None
            for m_label, bpair in table.items():
                if _lookup_key(m_label) == _lookup_key(cur_mode):
                    bounds = bpair
                    break
            if bounds is not None:
                lo, hi = bounds
                try:
                    num = float(str(normalized).strip())
                except ValueError:
                    num = None
                if num is not None:
                    if lo is not None and num <= lo:
                        errors.append(
                            f"'{spec['name']}' must be > {lo:g} when '{dep_name}' is '{cur_mode}', got {num:g}."
                        )
                    elif hi is not None and num > hi:
                        errors.append(
                            f"'{spec['name']}' must be <= {hi:g} when '{dep_name}' is '{cur_mode}', got {num:g}."
                        )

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


def _snapshot_field(app, spec):
    """Capture raw state before writing so apply_request can roll back atomically."""
    kind = spec["kind"]
    try:
        target = _resolve_target(app, spec)
        if kind in ("entry", "disabled_entry", "list", "var_entry", "var_choice", "scale"):
            return target.get()
        if kind == "text":
            return target.get("1.0", "end").rstrip("\n")
        if kind == "bool_var":
            return bool(target.get())
        if kind == "check_widget":
            return bool(target.instate(["selected"]))
        if kind == "radio_var":
            return target.get()
        if kind == "attr_path":
            lbl_text = None
            lbl_attr = spec.get("label_attr")
            if lbl_attr and hasattr(app, lbl_attr):
                try:
                    lbl_text = getattr(app, lbl_attr).cget("text")
                except Exception:
                    lbl_text = None
            return (getattr(app, spec["attr"], ""), lbl_text)
        if kind == "attr_float_list":
            return list(getattr(app, spec["attr"], ()) or ())
        if kind in ("listbox_floats", "listbox_strings"):
            return list(target.get(0, "end"))
    except Exception:
        return None
    return None


def _restore_field(app, spec, saved, trigger_callbacks=True):
    """Best-effort rollback of a field after a later write fails."""
    kind = spec["kind"]
    try:
        target = _resolve_target(app, spec)
        if kind == "entry":
            was_dis = widget_is_disabled(target)
            if was_dis:
                target.config(state="normal")
            if str(target.get()) != str(saved):
                target.delete(0, "end")
                target.insert(0, str(saved))
            if was_dis:
                target.config(state="disabled")
        elif kind == "disabled_entry":
            target.config(state="normal")
            try:
                if str(target.get()) != str(saved):
                    target.delete(0, "end")
                    target.insert(0, str(saved))
            finally:
                target.config(state="disabled")
        elif kind == "text":
            was_dis = widget_is_disabled(target)
            if was_dis:
                target.config(state="normal")
            cur = target.get("1.0", "end").rstrip("\n")
            if cur != str(saved):
                target.delete("1.0", "end")
                target.insert("1.0", str(saved))
            if was_dis:
                target.config(state="disabled")
        elif kind == "list":
            was_dis = widget_is_disabled(target)
            if was_dis and not trigger_callbacks:
                target.config(state="normal")
            if trigger_callbacks or str(target.get()) != str(saved):
                target.set(str(saved))
            if trigger_callbacks:
                try:
                    choices = [str(v) for v in (target.cget("values") or ())]
                except Exception:
                    choices = []
                if str(saved) in choices:
                    try:
                        target.event_generate("<<ComboboxSelected>>")
                    except Exception:
                        pass
                else:
                    _fire_binding(target, "<KeyRelease>")
                _call_on_change(app, spec)
            elif was_dis:
                target.config(state="disabled")
        elif kind in ("var_choice", "var_entry", "radio_var"):
            if trigger_callbacks or target.get() != saved:
                target.set(saved)
            if trigger_callbacks:
                _call_on_change(app, spec)
        elif kind == "bool_var":
            if trigger_callbacks or bool(target.get()) != bool(saved):
                target.set(bool(saved))
            if trigger_callbacks:
                _call_on_change(app, spec)
        elif kind == "check_widget":
            cur_sel = bool(target.instate(["selected"]))
            if bool(saved) != cur_sel:
                if trigger_callbacks:
                    target.invoke()
                else:
                    target.state(["selected" if saved else "!selected"])
        elif kind == "scale":
            if trigger_callbacks or float(target.get()) != float(saved):
                target.set(float(saved))
            if trigger_callbacks:
                _call_on_change(app, spec)
        elif kind == "attr_path":
            val, lbl_text = saved
            setattr(app, spec["attr"], val)
            lbl_attr = spec.get("label_attr")
            if lbl_attr and lbl_text is not None and hasattr(app, lbl_attr):
                try:
                    getattr(app, lbl_attr).config(text=lbl_text)
                except Exception:
                    pass
        elif kind == "attr_float_list":
            setattr(app, spec["attr"], list(saved))
            if trigger_callbacks:
                _call_on_change(app, spec)
        elif kind in ("listbox_floats", "listbox_strings"):
            if trigger_callbacks or list(target.get(0, "end")) != list(saved):
                target.delete(0, "end")
                for item in saved:
                    target.insert("end", str(item))
            if trigger_callbacks:
                _call_on_change(app, spec)
    except Exception:
        pass


def apply_request(app, stem, sets, start=False, echo=True, module_ns=None, root=None):
    """Validate atomically, apply sets (mode fields first with rollback), then optionally start."""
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

    if start and not module_spec.get("start_button"):
        return fail(
            f"'{stem}' has no Start button (interactive/direct-control tool); --start is not supported.",
            "Nothing was filled or started.",
            outcome="rejected",
        )

    errors, warnings, resolved = validate_request(app, module_spec, sets)
    report["warnings"].extend(warnings)
    if errors:
        for err in errors:
            fail(err, "Nothing was filled or started.", outcome="rejected")
        return report

    # Apply mode-switching fields first so dependent fields are enabled regardless of flag order.
    # Snapshot every mapped field up front so rollback restores both callback-driven widget
    # states (via <<ComboboxSelected>> / callbacks) and all raw field values atomically.
    ordered = [item for item in resolved if item[0].get("is_mode")] + [
        item for item in resolved if not item[0].get("is_mode")
    ]
    all_snapshots = [(fspec, _snapshot_field(app, fspec)) for fspec in module_spec["fields"]]
    applied_by_name = {}
    rollback_stack = []

    def _rollback_all():
        with intercept_messageboxes(module_ns=module_ns):
            # Pass 1: undo written fields in reverse order WITH callbacks / <<ComboboxSelected>>
            # so mode-dependent enabled/disabled states and labels return to the original mode.
            for prev_spec, prev_saved in reversed(rollback_stack):
                _restore_field(app, prev_spec, prev_saved, trigger_callbacks=True)
            # Pass 2: restore all raw values without callbacks so side-effect edits (e.g. PID
            # presets overwriting P/I/D entries or swapped polarity values) are completely undone.
            for fspec, fsaved in all_snapshots:
                if fsaved is not None:
                    _restore_field(app, fspec, fsaved, trigger_callbacks=False)
        report["sets"] = []

    with intercept_messageboxes(module_ns=module_ns) as write_dialogs:
        for spec, normalized in ordered:
            saved = _snapshot_field(app, spec)
            old = read_field_value(app, spec)
            before_dialogs = len(write_dialogs)
            rollback_stack.append((spec, saved))
            try:
                write_field_value(app, spec, normalized)
            except ApiError as e:
                _rollback_all()
                return fail(str(e), "Changes rolled back; not started.", outcome="rejected")
            except Exception as e:
                _rollback_all()
                return fail(
                    f"Failed writing '{spec['name']}': {type(e).__name__}: {e}",
                    "Changes rolled back; not started.",
                    outcome="rejected",
                )
            new_dialogs = write_dialogs[before_dialogs:]
            blocked = [
                d for d in new_dialogs
                if d["kind"] in ("confirm_blocked", "showerror")
            ]
            if blocked:
                _rollback_all()
                d0 = blocked[0]
                msg = (
                    f"Setting '{spec['name']}' triggered a blocking dialog "
                    f"({d0['title']}: {d0['message']})."
                )
                return fail(msg, "Changes rolled back; not started.", outcome="rejected")
            for d in new_dialogs:
                if d["kind"] == "showwarning":
                    report["warnings"].append(f"{d['title']}: {d['message']}".strip(": "))
            new = read_field_value(app, spec)
            applied_by_name[spec["name"]] = {"name": spec["name"], "old": old, "new": new}
            _say(app, f"PARAMETER API: {spec['name']}: '{old}' -> '{new}'", echo=echo)

    # Report sets in caller's original order
    for spec, _normalized in resolved:
        if spec["name"] in applied_by_name:
            report["sets"].append(applied_by_name[spec["name"]])

    if start:
        btn_attr = module_spec.get("start_button")
        if not btn_attr:
            return fail(
                f"'{stem}' has no Start button (interactive/direct-control tool); --start is not supported.",
                "Not started.",
                outcome="rejected",
            )
        button = getattr(app, btn_attr, None)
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
    import importlib
    spawn_target = importlib.import_module("pica.spawn_target")
    gui_cls = ns[gui_class_name]
    live_globals = gui_cls.__init__.__globals__
    if "run_script_process" in live_globals:
        live_globals["run_script_process"] = spawn_target.run_script_process
    return live_globals


def run_check_in_process(stem, sets):
    """Build a hidden window with stubbed VISA, validate & fill sets, destroy."""
    import tkinter as tk

    module_spec = MAPPED_MODULES[stem]
    orig_atexit_register = atexit.register
    with stub_visa_for_check():
        atexit.register = lambda fn, *a, **k: fn
        root = None
        try:
            _script_path, ns = load_module_namespace(stem)
            gui_cls = ns[module_spec["gui_class"]]
            root = tk.Tk()
            root.withdraw()
            root.state = lambda *a, **k: "withdrawn"
            app = gui_cls(root)
            return check_app(app, stem, sets)
        finally:
            atexit.register = orig_atexit_register
            if root is not None:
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
