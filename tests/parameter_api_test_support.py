"""
Shared support for the parameter API / PICA Console tests (Issue #53 X):

  tests/test_parameter_api_ccr.py   (the PARAMETER API BLOCK in the 16 _CCR modules)
  tests/test_pica_console.py        (pica/utils/PICA_Console_GUI.py)

The suite never opens a window, so the real GUI classes are built on a
small fake tkinter: widgets that keep their children, options, grid cell,
text, variables and bindings, enough for the module's own create_widgets()
to run unchanged and for the API block to walk the widget tree exactly as
it walks a real one. Nothing here talks to an instrument.

This file is not collected by pytest (no test_ prefix).
"""

import importlib.util
import itertools
import os
import sys
import types
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.figure  # noqa: E402,F401  (imported before the fake Tk goes in)
import matplotlib.gridspec  # noqa: E402,F401

# (file, GUI class) of every _CCR module: the 14 files of
# tests/test_ccr_modules.py CCR_FILES, then its 2 STEP_SCAN_FILES (Issue #53 T).
CCR_MODULES = (
    ("pica/lakeshore/T_Control_L350_L340_CCR_GUI.py", "CCRTempControlGUI"),
    ("pica/lakeshore/T_Sensing_CCR_GUI.py", "CCRTempMonitorGUI"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py", "DeltaCCRTControlGUI"),
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py", "DeltaCCRSensingGUI"),
    ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py", "K6517BCCRTControlGUI"),
    ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py", "K6517BCCRSensingGUI"),
    ("pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py", "DielectricCCRHeatingGUI"),
    ("pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py", "DielectricCCRSensingGUI"),
    ("pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py", "DielectricCCRHeatingGUI"),
    ("pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py", "DielectricCCRSensingGUI"),
    ("pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py", "K2400CCRTControlGUI"),
    ("pica/keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py", "K2400CCRSensingGUI"),
    ("pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py", "K2400K2182CCRTControlGUI"),
    ("pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py", "K2400K2182CCRSensingGUI"),
    ("pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py", "K6221K2182CCRTControlGUI"),
    ("pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py", "K6221K2182CCRSensingGUI"),
    ("pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py", "StepFreqScanCCRGUI"),
    ("pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py", "StepFreqScanCCRGUI"),
)
CCR_FILES = tuple(rel for rel, _cls in CCR_MODULES)
API_START = "# ==============================================================================\n# PARAMETER API BLOCK"
API_END = "# END OF PARAMETER API BLOCK"


def read_text(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def api_block(rel):
    text = read_text(rel)
    return text[text.index(API_START):text.index(API_END) + len(API_END)]


# ------------------------------------------------------------------ fake Tk

class TclError(Exception):
    pass


_ids = itertools.count(1)


class FakeVar:
    """tk.StringVar & co.: a value, a Tcl-style name and write traces."""

    _cast = staticmethod(lambda v: v)

    def __init__(self, master=None, value=None, name=None):
        self._name = name or f"PY_VAR{next(_ids)}"
        self._value = self._default() if value is None else value
        self._traces = []

    def _default(self):
        return ""

    def __str__(self):
        return self._name

    def get(self):
        return self._cast(self._value)

    def set(self, value):
        self._value = value
        for cb in list(self._traces):
            cb(self._name, "", "write")

    def trace_add(self, mode, callback):
        self._traces.append(callback)
        return f"trace{next(_ids)}"

    def trace(self, mode, callback):
        return self.trace_add(mode, callback)

    trace_variable = trace

    def trace_remove(self, *args):
        pass

    trace_vdelete = trace_remove


class StringVar(FakeVar):
    _cast = staticmethod(str)


class BooleanVar(FakeVar):
    _cast = staticmethod(lambda v: bool(int(v)) if isinstance(v, str) and v.isdigit() else bool(v))

    def _default(self):
        return False


class IntVar(FakeVar):
    _cast = staticmethod(int)

    def _default(self):
        return 0


class DoubleVar(FakeVar):
    _cast = staticmethod(float)

    def _default(self):
        return 0.0


class FakeEvent:
    def __init__(self, widget):
        self.widget = widget
        self.x = self.y = self.x_root = self.y_root = 0
        self.char = self.keysym = ""
        self.delta = 0
        self.width = self.height = 100


class FakeTcl:
    """widget.tk: runs the script api_fire_binding hands it."""

    def __init__(self):
        self.widgets = {}

    def eval(self, script):
        parts = script.split(" ", 2)
        if parts[0] != "FAKEBIND":
            return ""
        widget = self.widgets[parts[1]]
        widget._fire(parts[2])
        return ""

    def call(self, *args):
        return ""

    def __getattr__(self, name):
        return lambda *a, **k: ""


TCL = FakeTcl()


def _noop(*_args, **_kwargs):
    return 0


class FakeWidget:
    """One widget: children, options, grid cell, state flags, bindings."""

    TK_CLASS = "Frame"

    def __init__(self, master=None, cnf=None, **kw):
        self.master = master
        self.tk = TCL
        self._children = []
        self._opts = dict(cnf or {}, **kw)
        self._grid = None
        self._bindings = {}
        self._states = set()
        self._text = ""
        self._destroyed = False
        parent = master if isinstance(master, FakeWidget) else None
        self._w = f"{parent._w if parent else ''}.w{next(_ids)}"
        TCL.widgets[self._w] = self
        if parent is not None:
            parent._children.append(self)
        if 'state' in kw:
            self._set_state_option(kw['state'])

    # -- identity
    def __str__(self):
        return self._w

    def winfo_class(self):
        return self.TK_CLASS

    def winfo_children(self):
        return [c for c in self._children if not c._destroyed]

    def winfo_exists(self):
        return not self._destroyed

    def winfo_toplevel(self):
        w = self
        while isinstance(w.master, FakeWidget):
            w = w.master
        return w

    # -- options
    def _set_state_option(self, value):
        value = str(value)
        self._states.discard('disabled')
        self._states.discard('readonly')
        if value in ('disabled', 'readonly'):
            self._states.add(value)

    def configure(self, cnf=None, **kw):
        kw = dict(cnf or {}, **kw)
        if 'state' in kw:
            self._set_state_option(kw['state'])
        self._opts.update(kw)
        if 'text' in kw and self.TK_CLASS in ('Text',):
            pass
        return None

    config = configure

    def cget(self, key):
        if key == 'state':
            if 'disabled' in self._states:
                return 'disabled'
            return 'readonly' if 'readonly' in self._states else 'normal'
        value = self._opts.get(key, "")
        return value

    def __setitem__(self, key, value):
        self.configure(**{key: value})

    def __getitem__(self, key):
        return self.cget(key)

    def keys(self):
        return list(self._opts)

    # -- ttk state flags
    def _flag(self, flag):
        if flag == 'selected':
            return self._selected()
        return flag in self._states

    def _selected(self):
        return False

    def instate(self, spec, callback=None):
        ok = all((not self._flag(f[1:])) if f.startswith('!') else self._flag(f) for f in spec)
        return callback() if (ok and callback) else ok

    def state(self, spec=None):
        if spec is None:
            return tuple(self._states)
        for f in spec:
            if f.startswith('!'):
                self._states.discard(f[1:])
            else:
                self._states.add(f)
        return ()

    # -- geometry
    def grid(self, cnf=None, **kw):
        kw = dict(cnf or {}, **kw)
        self._grid = {'row': kw.get('row', 0), 'column': kw.get('column', 0),
                      'columnspan': kw.get('columnspan', 1)}

    grid_configure = grid

    def grid_info(self):
        return dict(self._grid) if self._grid else {}

    def grid_remove(self):
        pass

    def grid_forget(self):
        self._grid = None

    # -- bindings / events
    def bind(self, sequence=None, func=None, add=None):
        if func is None:
            return f"FAKEBIND {self._w} {sequence}" if self._bindings.get(sequence) else ""
        funcs = self._bindings.setdefault(sequence, [])
        if not add:
            funcs.clear()
        funcs.append(func)
        return f"bind{next(_ids)}"

    def _fire(self, sequence):
        for func in list(self._bindings.get(sequence, ())):
            func(FakeEvent(self))

    def event_generate(self, sequence, **kw):
        if sequence.startswith('<<'):          # virtual events reach the widget
            self._fire(sequence)

    def destroy(self):
        for c in self.winfo_children():
            c.destroy()
        self._destroyed = True

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return _noop


class Tk(FakeWidget):
    TK_CLASS = "Tk"

    def __init__(self, *args, **kwargs):
        super().__init__(None)
        self.after_calls = []

    def after(self, ms, func=None, *args):
        self.after_calls.append((ms, func, args))
        return f"after#{len(self.after_calls)}"

    def after_idle(self, func, *args):
        return self.after(0, func, *args)

    def mainloop(self, *args):
        pass

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080


class Label(FakeWidget):
    TK_CLASS = "Label"


class Entry(FakeWidget):
    TK_CLASS = "Entry"

    def _var(self):
        var = self._opts.get('textvariable')
        return var if isinstance(var, FakeVar) else None

    def get(self, *args):
        var = self._var()
        return var.get() if var is not None else self._text

    def _put(self, text):
        var = self._var()
        if var is not None:
            var.set(text)
        else:
            self._text = text

    def insert(self, index, text):
        cur = str(self.get())
        pos = len(cur) if index in ('end', 'insert') else int(index)
        self._put(cur[:pos] + str(text) + cur[pos:])

    def delete(self, first, last=None):
        cur = str(self.get())
        a = 0 if first in (0, '0') else int(first) if str(first).isdigit() else len(cur)
        b = len(cur) if last in ('end', None) else int(last)
        self._put(cur[:a] + cur[b:])


class Text(FakeWidget):
    TK_CLASS = "Text"

    def get(self, first='1.0', last='end'):
        return self._text + "\n"

    def insert(self, index, text, *tags):
        self._text = self._text + str(text) if index != '1.0' else str(text) + self._text

    def delete(self, first, last=None):
        self._text = ""

    def index(self, idx):
        return f"{self._text.count(chr(10)) + 1}.0"


class Button(FakeWidget):
    TK_CLASS = "Button"

    def invoke(self):
        if 'disabled' in self._states:
            return None
        cmd = self._opts.get('command')
        return cmd() if cmd else None


class Checkbutton(Button):
    TK_CLASS = "Checkbutton"

    def _selected(self):
        var = self._opts.get('variable')
        if not isinstance(var, FakeVar):
            return False
        on = self._opts.get('onvalue', True)
        return str(var.get()) == str(on) or (on is True and var.get() is True) or \
            (on in (True, 1) and var.get() in (1, True, '1'))

    def invoke(self):
        if 'disabled' in self._states:
            return None
        var = self._opts.get('variable')
        if isinstance(var, FakeVar):
            on = self._opts.get('onvalue', True)
            off = self._opts.get('offvalue', False)
            var.set(off if self._selected() else on)
        return super().invoke()


class Radiobutton(Button):
    TK_CLASS = "Radiobutton"

    def _selected(self):
        var = self._opts.get('variable')
        return isinstance(var, FakeVar) and str(var._value) == str(self._opts.get('value'))

    def invoke(self):
        if 'disabled' in self._states:
            return None
        var = self._opts.get('variable')
        if isinstance(var, FakeVar):
            var.set(self._opts.get('value'))
        return super().invoke()


class Canvas(FakeWidget):
    TK_CLASS = "Canvas"

    def create_window(self, *a, **k):
        return next(_ids)

    def bbox(self, *a):
        return (0, 0, 100, 100)


def _ttk(cls, tk_class):
    return type(cls.__name__, (cls,), {'TK_CLASS': tk_class})


class Combobox(Entry):
    TK_CLASS = "TCombobox"

    def set(self, value):
        self._put(str(value))

    def current(self, index=None):
        values = list(self._opts.get('values') or ())
        if index is None:
            try:
                return values.index(self.get())
            except ValueError:
                return -1
        self.set(values[index])


class Treeview(FakeWidget):
    TK_CLASS = "Treeview"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.rows = {}

    def insert(self, parent, index, iid=None, **kw):
        iid = iid or f"I{next(_ids)}"
        self.rows[iid] = dict(kw)
        return iid

    def get_children(self, item=None):
        return tuple(self.rows)

    def delete(self, *items):
        for i in items:
            self.rows.pop(i, None)

    def item(self, iid, option=None, **kw):
        return self.rows[iid] if option is None else self.rows[iid].get(option)


class Style:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: ""


def _generic_module(name, prefix):
    """A tkinter-like module whose unknown classes become plain widgets."""
    mod = types.ModuleType(name)

    def __getattr__(attr):
        if attr.startswith('__'):
            raise AttributeError(attr)
        if attr.isupper():
            return attr.lower()
        tk_class = {'LabelFrame': 'Labelframe', 'PanedWindow': 'Panedwindow'}.get(attr, attr)
        cls = type(attr, (FakeWidget,), {'TK_CLASS': prefix + tk_class})
        setattr(mod, attr, cls)
        return cls

    mod.__getattr__ = __getattr__
    return mod


def make_fake_tk():
    """-> {module name: fake module} for sys.modules."""
    tk = _generic_module("tkinter", "")
    ttk = _generic_module("tkinter.ttk", "T")
    for name, obj in dict(Tk=Tk, Label=Label, Entry=Entry, Text=Text, Button=Button,
                          Checkbutton=Checkbutton, Radiobutton=Radiobutton, Canvas=Canvas,
                          StringVar=StringVar, BooleanVar=BooleanVar, IntVar=IntVar,
                          DoubleVar=DoubleVar, TclError=TclError, Toplevel=Tk).items():
        setattr(tk, name, obj)
    tk.Spinbox = Entry
    for name, base in (("Label", Label), ("Entry", Entry), ("Button", Button),
                       ("Checkbutton", Checkbutton), ("Radiobutton", Radiobutton),
                       ("Spinbox", Entry)):
        setattr(ttk, name, _ttk(base, "T" + name))
    ttk.Combobox = Combobox
    ttk.Treeview = Treeview
    ttk.Style = Style
    messagebox = mock.MagicMock(name="messagebox")
    filedialog = mock.MagicMock(name="filedialog")
    scrolledtext = types.ModuleType("tkinter.scrolledtext")
    scrolledtext.ScrolledText = Text
    tk.ttk, tk.messagebox, tk.filedialog, tk.scrolledtext = ttk, messagebox, filedialog, scrolledtext
    tk.font = mock.MagicMock(name="font")
    tkagg = types.ModuleType("matplotlib.backends.backend_tkagg")
    tkagg.FigureCanvasTkAgg = mock.MagicMock(name="FigureCanvasTkAgg")
    tkagg.NavigationToolbar2Tk = mock.MagicMock(name="NavigationToolbar2Tk")
    return {
        "tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": messagebox,
        "tkinter.filedialog": filedialog, "tkinter.scrolledtext": scrolledtext,
        "tkinter.font": tk.font, "matplotlib.backends.backend_tkagg": tkagg,
        "PIL.ImageTk": None,     # no logo: the modules fall back to PIL_AVAILABLE = False
    }


_loaded = {}


def load_with_fake_tk(rel):
    """Import a _CCR module with the fake tkinter in place (cached)."""
    if rel in _loaded:
        return _loaded[rel]
    name = "param_api_under_test_" + os.path.basename(rel)[:-3]
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, make_fake_tk()):
        spec.loader.exec_module(mod)
    _loaded[rel] = mod
    return mod


def build_gui(rel, cls_name, start_spy=None):
    """-> (module, app, root) with the GUI built on the fake Tk.

    start_spy: a list; when given, the class's Start handler (the command
    of its Start button) is replaced for this build by one that appends
    'START' to it, so a test sees whether Start was pressed without any
    instrument work.
    """
    mod = load_with_fake_tk(rel)
    cls = getattr(mod, cls_name)
    root = mod.tk.Tk()
    if start_spy is None:
        return mod, cls(root), root
    handler = start_handler_name(cls)

    def _spy_start(self):
        start_spy.append('START')
        self.is_running = True

    with mock.patch.object(cls, handler, _spy_start):
        app = cls(root)
    return mod, app, root


def start_handler_name(cls):
    for name in ("start_measurement", "start_ramp", "start_monitoring"):
        if hasattr(cls, name):
            return name
    raise AssertionError(f"{cls.__name__} has no Start handler")


def run_module_tests(namespace):
    """Plain-python runner: python tests/test_<name>.py"""
    failures = 0
    for name, fn in sorted(namespace.items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   ", name)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print("FAIL ", name, "->", type(exc).__name__, exc)
    sys.exit(1 if failures else 0)
