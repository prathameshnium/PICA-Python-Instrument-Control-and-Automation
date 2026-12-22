'''
===============================================================================
 PROGRAM:      PICA Parameter API Console
 PURPOSE:      Paste one Parameter API command for any supported CCR, non-CCR,
               or utility module, see exactly what it will do, inspect its
               available API fields, and launch the module with it (Issue #53 X).

               A command looks like what you would type at a prompt:
                 python RT_K2400_CCR_T_Control_GUI.py --set "Sample Name=Sample_A"
                        --set "Ramp Rate (K/min)=2" --start
                 RT_K2400_CCR_T_Control_GUI --cmd "Sample Name=Sample_A; start"
               (the grammar is the PARAMETER API BLOCK's, copied below; the
               module can also be picked from the list and left out).

               Preview parses the command and shows the target module, each
               field with its value at launch and the new value, and what
               will happen (fill only / fill and press Start). The module
               itself checks the command in a hidden window (--check --json:
               no Start, nothing sent to any instrument) to fill in the old
               values and catch a wrong field name or value. Launch runs the
               module in its own process with the command line.

               The console never talks to an instrument: it has no VISA code
               at all. Supports the _CCR modules, mapped non-CCR modules (via
               pica/utils/parameter_api_runner.py), and API utilities.
 AUTHOR:       Prathamesh Deshmukh
 VERSION:      V: 1.0 (20 Dec 2026). Experimental: not yet used in the lab.
===============================================================================
'''

import json        # reads the module's --check --json report
import os
import queue       # check results come back from a worker thread
import shlex       # splits a pasted command line the way a shell would
import subprocess  # --check run and the launch, both in a separate process
import sys
import threading
import tkinter as tk
from tkinter import ttk

PROGRAM_VERSION = "1.0"
PICA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK_TIMEOUT_S = 120


def _allow_foreground(pid=None):
    """Grant a launched child process permission to raise its window on Windows."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        target = int(pid) if pid else -1
        ctypes.windll.user32.AllowSetForegroundWindow(target)
    except Exception:
        pass


def _default_logs_folder():
    """Return the console logs folder without cross-importing pica.*."""
    override = os.environ.get("PICA_LOG_DIR", "").strip()
    if override:
        return os.path.abspath(override)
    repo_root = os.path.dirname(PICA_DIR)
    parts = [p.lower() for p in os.path.normpath(PICA_DIR).split(os.sep)]
    is_checkout = (
        not getattr(sys, "frozen", False)
        and "site-packages" not in parts
        and "dist-packages" not in parts
        and (
            os.path.exists(os.path.join(repo_root, "pyproject.toml"))
            or os.path.exists(os.path.join(repo_root, ".git"))
        )
    )
    if is_checkout:
        return os.path.abspath(os.path.join(PICA_DIR, "logs"))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.abspath(os.path.join(base, "PICA", "logs"))
    base = (os.environ.get("XDG_DATA_HOME")
            or os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.abspath(os.path.join(base, "pica", "logs"))


# Module stem -> (path under pica/, short title). Only these modules carry
# the PARAMETER API BLOCK.
CCR_MODULES = {
    "T_Control_L350_L340_CCR_GUI": ("lakeshore/T_Control_L350_L340_CCR_GUI.py",
                                    "CCR T control (LS350 + LS340, or either alone)"),
    "T_Sensing_CCR_GUI": ("lakeshore/T_Sensing_CCR_GUI.py", "CCR passive T log"),
    "Delta_RT_K6221_K2182_CCR_T_Control_GUI": (
        "keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py", "Delta R-T, CCR heating"),
    "Delta_RT_K6221_K2182_CCR_Sensing_GUI": (
        "keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py", "Delta R-T, CCR passive"),
    "RT_K6517B_CCR_T_Control_GUI": (
        "keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py", "K6517B high-R R-T, CCR heating"),
    "RT_K6517B_CCR_T_Sensing_GUI": (
        "keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py", "K6517B high-R R-T, CCR passive"),
    "Temprature_Scan_CCR_E4980A_GUI": (
        "keysight/Temprature_Scan_CCR_E4980A_GUI.py", "E4980A dielectric, CCR heating"),
    "Temprature_Scan_Passive_CCR_E4980A_GUI": (
        "keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py", "E4980A dielectric, CCR passive"),
    "Temprature_Scan_CCR_AlphaAN_GUI": (
        "novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py", "Alpha-AN dielectric, CCR heating"),
    "Temprature_Scan_Passive_CCR_AlphaAN_GUI": (
        "novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py", "Alpha-AN dielectric, CCR passive"),
    "RT_K2400_CCR_T_Control_GUI": ("keithley/k2400/RT_K2400_CCR_T_Control_GUI.py", "K2400 R-T, CCR heating"),
    "RT_K2400_CCR_T_Sensing_GUI": ("keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py", "K2400 R-T, CCR passive"),
    "RT_K2400_K2182_CCR_T_Control_GUI": (
        "keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py", "K2400 + K2182 R-T, CCR heating"),
    "RT_K2400_K2182_CCR_T_Sensing_GUI": (
        "keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py", "K2400 + K2182 R-T, CCR passive"),
    "RT_K6221_K2182_CCR_T_Control_GUI": (
        "keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py", "K6221 + K2182 R-T, CCR heating"),
    "RT_K6221_K2182_CCR_T_Sensing_GUI": (
        "keithley/k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py", "K6221 + K2182 R-T, CCR passive"),
    "Step_Frequency_Scan_CCR_E4980A_GUI": (
        "keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py", "E4980A step f-scan, CCR set temperatures"),
    "Step_Frequency_Scan_CCR_AlphaAN_GUI": (
        "novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py", "Alpha-AN step f-scan, CCR set temperatures"),
}
RUNNER_PATH = os.path.join(PICA_DIR, "utils", "parameter_api_runner.py")
CATALOG_PATH = os.path.join(PICA_DIR, "utils", "parameter_api_catalog.json")


_CATALOG_FALLBACK_USED = False


def _load_mapped_api_modules():
    """Load reviewed non-CCR mapped modules from pure JSON (no pica.* import)."""
    global _CATALOG_FALLBACK_USED
    if os.path.isfile(CATALOG_PATH):
        try:
            with open(CATALOG_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw:
                _CATALOG_FALLBACK_USED = False
                return {str(k): (str(v[0]), str(v[1])) for k, v in raw.items()}
        except (OSError, ValueError, TypeError, IndexError):
            pass
    _CATALOG_FALLBACK_USED = True
    return {
        "IV_K2400_GUI": ("keithley/k2400/IV_K2400_GUI.py", "K2400 I-V sweep"),
        "RT_K2400_L350_T_Control_GUI": (
            "keithley/k2400/RT_K2400_L350_T_Control_GUI.py",
            "K2400 + LS350 R-T active",
        ),
        "Step_Frequency_Scan_E4980A_GUI": (
            "keysight/Step_Frequency_Scan_E4980A_GUI.py",
            "E4980A + LS350 step f-scan",
        ),
    }


MAPPED_API_MODULES = _load_mapped_api_modules()
UTILITY_API_MODULES = {
    "Module_Workbench_GUI": (
        "utils/Module_Workbench_GUI.py",
        "Module Workbench (staging, diff, snapshots, zip)",
    ),
}
API_MODULES = {**CCR_MODULES, **MAPPED_API_MODULES, **UTILITY_API_MODULES}
EXAMPLE = ('python RT_K2400_CCR_T_Control_GUI.py --set "Sample Name=Sample_A" '
           '--set "Ramp Rate (K/min)=2" --set "Target Temp (K)=300"')


# ------------------------------------------------------------------------------
# PARSER COPY: verbatim from the PARAMETER API BLOCK of the _CCR modules, so the
# console reads a command exactly as the module will (tests/test_pica_console.py
# checks the copies match). Edit them together.
# ------------------------------------------------------------------------------
API_HELP_FLAGS = ('-h', '--help')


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
# END OF PARSER COPY


# ------------------------------------------------------------------ logic (no Tk)

def module_path(stem):
    """Module stem -> absolute path of the module file."""
    return os.path.join(PICA_DIR, *API_MODULES[stem][0].split('/'))


def split_command_line(text):
    """Pasted text -> words, as a shell would split it.

    Backslashes are doubled first so a Windows path keeps them; quotes
    group words as usual. Raises ApiError on an unclosed quote.
    """
    text = str(text).replace('\r', ' ').replace('\n', ' ').replace('\\', '\\\\')
    try:
        return shlex.split(text)
    except ValueError as e:
        raise ApiError(f"Could not split the command: {e}.")


def _is_python_word(word):
    base = word.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return base.startswith('python') or base in ('py', 'py.exe') or word in ('-u', '-I')


def find_module(word):
    """A word naming a module (path, file or stem, any case) -> its stem."""
    base = os.path.basename(word.replace('\\', '/'))
    stem = base[:-3] if base.lower().endswith('.py') else base
    for known in API_MODULES:
        if known.lower() == stem.lower():
            return known
    return None


def parse_console_command(text, default_stem=None):
    """Pasted command -> {'stem', 'args', 'req', 'error'}.

    'args' are the words for the module (after the script); 'req' is what
    the module's own parser makes of them; 'error' is a message or None.
    A command with no module word uses default_stem.
    """
    out = {'stem': None, 'args': [], 'req': None, 'error': None}
    try:
        words = split_command_line(text)
        while words and _is_python_word(words[0]):
            words.pop(0)
        if words and not words[0].startswith('-'):
            stem = find_module(words[0])
            if stem is None:
                raise ApiError(
                    f"'{words[0]}' is not one of the CCR modules, mapped modules, "
                    "or API utilities that take commands."
                )
            out['stem'] = stem
            words = words[1:]
        else:
            out['stem'] = default_stem
        if not out['stem']:
            raise ApiError("No module: name one in the command or pick one from the list.")
        if not words:
            raise ApiError("Nothing to do: add --set \"Field=value\", --cmd \"...\" or --start.")
        out['args'] = words
        out['req'] = api_parse_argv(words)
        if out['req']['help'] or out['req']['check']:
            raise ApiError("--help and --check are for the command prompt; the console runs the check itself.")
    except ApiError as e:
        out['error'] = str(e)
    return out


def action_text(req):
    if req is None:
        return "Nothing (the command has an error)."
    n = len(req['sets'])
    fill = f"Fill {n} field{'s' if n != 1 else ''}"
    if req['start']:
        return f"{fill}, then press Start (the module's own Start button)."
    return f"{fill} only. Start is NOT pressed; you press it in the module."


def check_argv(stem, args):
    """argv for the module's dry run: same fields, --check --json, no Start."""
    keep, words, i = [], list(args), 0
    while i < len(words):
        if words[i] in ('--set', '--cmd') and i + 1 < len(words):
            keep += [words[i], words[i + 1]]
            i += 2
            continue
        if words[i].startswith(('--set=', '--cmd=')):
            keep.append(words[i])
        i += 1
    if stem in MAPPED_API_MODULES:
        return [sys.executable, RUNNER_PATH, stem, '--check', '--json'] + keep
    return [sys.executable, module_path(stem), '--check', '--json'] + keep


_LAUNCH_RUNNER = (
    "import sys; root, script = sys.argv[1:3]; "
    "sys.path[:] = [root] + [p for p in sys.path if p]; "
    "from pica.spawn_target import run_script_process; "
    "run_script_process(script, sys.argv[3:], source='console')"
)


def launch_argv(stem, args):
    if stem in MAPPED_API_MODULES:
        return [sys.executable, RUNNER_PATH, stem, '--source', 'console'] + list(args)
    pkg_parent = os.path.dirname(PICA_DIR)
    return [sys.executable, "-c", _LAUNCH_RUNNER, pkg_parent,
            module_path(stem)] + list(args)


def read_check_output(stdout):
    """The module's JSON report: the last line that is a JSON object."""
    for line in reversed(str(stdout).splitlines()):
        line = line.strip()
        if line.startswith('{'):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def run_check(stem, args, timeout=CHECK_TIMEOUT_S):
    """Run the module's --check in its own hidden process -> (report, error)."""
    argv = check_argv(stem, args)
    try:
        done = subprocess.run(argv, cwd=os.path.dirname(module_path(stem)), capture_output=True,
                              text=True, timeout=timeout,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"The check could not run: {e}"
    report = read_check_output(done.stdout)
    if report is None:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or ["no output"]
        return None, f"The check gave no report ({tail[0][:200]})."
    return report, None


def preview_rows(req, report=None):
    """-> [(field, value at launch, new value, note)] in the order given."""
    rows = []
    done = {api_key(s['name']): s for s in (report or {}).get('sets', [])}
    fields = {}
    for f in (report or {}).get('fields', []):
        for name in [f['name']] + list(f.get('aliases', [])):
            fields.setdefault(api_key(name), f)
    for name, value in req['sets']:
        field = fields.get(api_key(name))
        hit = done.get(api_key(field['name'] if field else name))
        if report is None:
            rows.append((name, "(checking...)", value, ""))
        elif hit:
            rows.append((hit['name'], hit['old'], hit['new'], "ok"))
        elif field:
            rows.append((field['name'], field['value'], value, "not filled (see errors)"))
        else:
            rows.append((name, "?", value, "not found now (see errors)"))
    return rows


def field_list_rows(report):
    """-> [(field, current value, choices / unit, state)] for List Fields view."""
    rows = []
    for f in (report or {}).get('fields', []):
        meta = []
        if f.get('unit'):
            meta.append(f"unit: {f['unit']}")
        choices = f.get('choices') or []
        if choices:
            shown = ", ".join(str(c) for c in choices[:6]) + (" ..." if len(choices) > 6 else "")
            meta.append(f"choices: {shown}")
        state = "greyed out" if f.get('disabled') else "ready"
        rows.append((f.get('name', ''), f.get('value', ''), "; ".join(meta), state))
    return rows


# ------------------------------------------------------------------ the window

class PICAConsoleApp:
    """Paste an API command, inspect fields, preview changes, and launch."""

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_ERROR = '#A03A2E'
    CLR_OK = '#3F6E2A'

    FONT_BASE = ('Segoe UI', 11)
    FONT_SMALL = ('Segoe UI', 10)
    FONT_TITLE = ('Segoe UI', 15, 'bold')
    FONT_MONO = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title(f"PICA Parameter API Console v{PROGRAM_VERSION}")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.geometry("1000x640")
        self.root.minsize(820, 520)
        self.results = queue.Queue()
        self._poll_id = None
        self._check_job = 0
        self._check_pending = False
        self._launch_check_ids = []
        self._parsed = None          # last preview: parse_console_command() result
        self._report = None          # its --check report (None until it is back)
        self._check_error = None
        self._preview_text = None    # the command text the preview was made from
        self._check_mode = "preview"  # "preview" or "fields"
        self.setup_styles()
        self.create_widgets()
        if _CATALOG_FALLBACK_USED:
            self.say(
                "WARNING: parameter_api_catalog.json was not found; showing fallback pilot modules only.",
                'err',
            )
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    # ---------------------------------------------------------------- styling
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT,
                        font=self.FONT_BASE)
        style.configure('Muted.TLabel', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT,
                        font=self.FONT_SMALL)
        style.configure('App.TButton', font=self.FONT_BASE, padding=(10, 6),
                        foreground=self.CLR_ACCENT_GOLD, background=self.CLR_HEADER,
                        borderwidth=0, focusthickness=0, focuscolor='none')
        style.map('App.TButton', background=[('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)],
                  foreground=[('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)])
        style.configure('Go.TButton', font=self.FONT_BASE, padding=(10, 6),
                        foreground=self.CLR_TEXT_DARK, background=self.CLR_ACCENT_GREEN,
                        borderwidth=0, focusthickness=0, focuscolor='none')
        style.map('Go.TButton', background=[('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD),
                                            ('disabled', '#C7B8AA')])
        style.configure('Preview.Treeview', background=self.CLR_CONSOLE_BG,
                        fieldbackground=self.CLR_CONSOLE_BG, foreground=self.CLR_TEXT_DARK,
                        font=self.FONT_MONO, rowheight=22, borderwidth=0)
        style.configure('Preview.Treeview.Heading', background=self.CLR_HEADER,
                        foreground=self.CLR_ACCENT_GOLD, font=self.FONT_BASE)

    # ---------------------------------------------------------------- widgets
    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        tk.Label(header, text="PICA Parameter API Console", bg=self.CLR_HEADER, fg=self.CLR_ACCENT_GOLD,
                 font=self.FONT_TITLE).pack(side='left', padx=12, pady=8)
        tk.Label(header, text="Run Parameter API commands across CCR and non-CCR modules. Nothing is sent "
                              "to an instrument from this window.",
                 bg=self.CLR_HEADER, fg=self.CLR_FG_LIGHT, font=self.FONT_SMALL).pack(side='left', padx=6)
        tk.Label(header, text=f"Version: {PROGRAM_VERSION}", bg=self.CLR_HEADER, fg=self.CLR_FG_LIGHT,
                 font=self.FONT_BASE).pack(side='right', padx=12, pady=8)

        main = ttk.Frame(self.root, padding=12)
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)

        top = ttk.Frame(main)
        top.grid(row=0, column=0, sticky='ew')
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="API Module (CCR / non-CCR / utility):").grid(row=0, column=0, padx=(0, 6))
        self.module_titles = {f"{title}  [{stem}]": stem for stem, (_p, title) in API_MODULES.items()}
        self.module_cb = ttk.Combobox(top, state='readonly', font=self.FONT_BASE,
                                      values=list(self.module_titles))
        self.module_cb.grid(row=0, column=1, sticky='ew')
        self.module_cb.bind('<<ComboboxSelected>>', lambda e: self._invalidate())

        ttk.Label(main, text="Parameter API command (paste or edit here):").grid(row=1, column=0, sticky='w', pady=(10, 2))
        self.cmd_text = tk.Text(main, height=4, wrap='word', font=self.FONT_MONO,
                                bg=self.CLR_INPUT_BG, fg=self.CLR_TEXT_DARK, relief='solid', borderwidth=1)
        self.cmd_text.grid(row=2, column=0, sticky='ew')
        self.cmd_text.bind('<KeyRelease>', lambda e: self._invalidate())

        bar = ttk.Frame(main)
        bar.grid(row=3, column=0, sticky='ew', pady=8)
        self.preview_btn = ttk.Button(bar, text="Preview", style='App.TButton', command=self.preview)
        self.preview_btn.pack(side='left')
        self.list_fields_btn = ttk.Button(bar, text="List Fields", style='App.TButton', command=self.list_fields)
        self.list_fields_btn.pack(side='left', padx=(8, 0))
        self.launch_btn = ttk.Button(bar, text="Launch module", style='Go.TButton', command=self.launch)
        self.launch_btn.pack(side='left', padx=8)
        ttk.Button(bar, text="Example", style='App.TButton', command=self._insert_example).pack(side='left')
        ttk.Button(bar, text="Clear", style='App.TButton', command=self._clear).pack(side='left', padx=8)

        out = ttk.Frame(main)
        out.grid(row=4, column=0, sticky='nsew')
        out.columnconfigure(0, weight=1)
        out.rowconfigure(2, weight=1)
        self.lbl_module = ttk.Label(out, text="Module: --")
        self.lbl_module.grid(row=0, column=0, sticky='w')
        self.lbl_action = ttk.Label(out, text="What will happen: --")
        self.lbl_action.grid(row=1, column=0, sticky='w', pady=(0, 4))
        self.tree = ttk.Treeview(out, columns=('field', 'old', 'new', 'note'), show='headings',
                                 style='Preview.Treeview', height=8)
        for col, text, width in (('field', 'Field', 260), ('old', 'Now (at launch)', 220),
                                 ('new', 'Will be', 220), ('note', 'Check', 200)):
            self.tree.heading(col, text=text, anchor='w')
            self.tree.column(col, width=width, anchor='w')
        self.tree.grid(row=2, column=0, sticky='nsew')
        self.status = tk.Text(out, height=5, wrap='word', font=self.FONT_SMALL, bg=self.CLR_CONSOLE_BG,
                              fg=self.CLR_TEXT_DARK, relief='flat', state='disabled')
        self.status.tag_configure('err', foreground=self.CLR_ERROR)
        self.status.tag_configure('ok', foreground=self.CLR_OK)
        self.status.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        self._refresh_buttons()

    # ---------------------------------------------------------------- actions
    def command_text(self):
        return self.cmd_text.get('1.0', 'end').strip()

    def default_stem(self):
        return self.module_titles.get(self.module_cb.get())

    def say(self, message, tag=None):
        self.status.config(state='normal')
        self.status.insert('end', message + "\n", tag or ())
        self.status.see('end')
        self.status.config(state='disabled')

    def _clear_status(self):
        self.status.config(state='normal')
        self.status.delete('1.0', 'end')
        self.status.config(state='disabled')

    def preview(self):
        """Parse, show the preview, and start the module's hidden check."""
        self._clear_status()
        self._check_mode = "preview"
        self._check_job += 1
        job_id = self._check_job
        self._check_pending = False
        text = self.command_text()
        parsed = parse_console_command(text, self.default_stem())
        self._parsed, self._report, self._check_error = parsed, None, None
        self._preview_text = (text, self.default_stem())
        self.lbl_module.config(text=f"Module: {parsed['stem'] or '--'}"
                               + (f"  ({API_MODULES[parsed['stem']][1]})" if parsed['stem'] else ""))
        self.lbl_action.config(text=f"What will happen: {action_text(parsed['req'])}")
        self._fill_tree()
        if parsed['error']:
            self.say(f"ERROR: {parsed['error']} Nothing will be launched.", 'err')
            self._refresh_buttons()
            return
        self.say("Checking the fields in the module (hidden window, no Start, nothing sent "
                 "to any instrument)...")
        self._check_pending = True
        threading.Thread(
            target=lambda s, a, j=job_id: self._check_worker(s, a, j),
            args=(parsed['stem'], parsed['args']),
            daemon=True,
        ).start()
        self._schedule_poll()
        self._refresh_buttons()

    def list_fields(self):
        """Inspect all Parameter API fields for the selected CCR or non-CCR module."""
        self._clear_status()
        self._check_mode = "fields"
        self._check_job += 1
        job_id = self._check_job
        self._check_pending = False
        stem = self.default_stem()
        if not stem:
            parsed = parse_console_command(self.command_text(), None)
            stem = parsed.get('stem')
        self._parsed, self._report, self._check_error = None, None, None
        self._preview_text = None
        if not stem:
            self.lbl_module.config(text="Module: --")
            self.lbl_action.config(text="What will happen: Pick a module or name one in the command first.")
            self.tree.delete(*self.tree.get_children())
            self.say("ERROR: Pick an API module from the list or name one in the command.", 'err')
            self._refresh_buttons()
            return
        self.lbl_module.config(text=f"Module: {stem}  ({API_MODULES[stem][1]})")
        self.lbl_action.config(text="What will happen: Listing all Parameter API fields (dry run only).")
        self.tree.delete(*self.tree.get_children())
        self.say(f"Listing Parameter API fields for {stem} (hidden window, no Start, nothing sent "
                 "to any instrument)...")
        self._check_pending = True
        threading.Thread(
            target=lambda s, a, j=job_id: self._check_worker(s, a, j),
            args=(stem, []),
            daemon=True,
        ).start()
        self._schedule_poll()
        self._refresh_buttons()

    def _check_worker(self, stem, args, job_id=None):
        if job_id is None:
            job_id = self._check_job
        report, error = run_check(stem, args)
        self.results.put((job_id, report, error))

    def _schedule_poll(self):
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
        self._poll_id = self.root.after(200, self._poll_results)

    def _poll_results(self):
        self._poll_id = None
        matched = None
        while True:
            try:
                item = self.results.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, tuple) and len(item) == 3:
                job_id, report, error = item
                if job_id != self._check_job:
                    continue
                matched = (report, error)
            else:
                matched = item
        if matched is None:
            if self._check_pending:
                self._schedule_poll()
            return
        self._check_pending = False
        self.show_check(*matched)

    def show_check(self, report, error):
        """Put the module's check report into the preview or field-list view."""
        if self._check_mode == "fields":
            self._report, self._check_error = report, error
            self.tree.delete(*self.tree.get_children())
            if error:
                self.say(f"ERROR: {error}", 'err')
            elif report is not None:
                for row in field_list_rows(report):
                    self.tree.insert('', 'end', values=row)
                n_fields = len(report.get('fields', []))
                start_note = ""
                if report.get('start_allowed') is False:
                    start_note = " (--start not yet enabled; pre-fill mode only)"
                self.say(f"Found {n_fields} Parameter API field(s){start_note}.", 'ok')
            self._refresh_buttons()
            return

        mapped_start_req = bool(
            self._parsed
            and self._parsed.get('stem') in MAPPED_API_MODULES
            and self._parsed.get('req')
            and self._parsed['req'].get('start')
        )
        if mapped_start_req and (error or report is None or report.get('start_allowed') is not True):
            if report is not None and report.get('start_allowed') is False:
                block_msg = (
                    f"--start is not yet enabled for '{self._parsed['stem']}' "
                    "(bench validation required). Remove --start to launch with fields pre-filled."
                )
            else:
                block_msg = (
                    f"--start blocked for '{self._parsed['stem']}': "
                    "the safety check did not confirm start_allowed=True."
                )
            if report is not None:
                errs = list(report.get('errors', []))
                errs.append(block_msg)
                report = dict(report, errors=errs)
            self._report, self._check_error = report, error
            if error:
                self.say(f"ERROR: {error}", 'err')
            self.say(f"ERROR: {block_msg}", 'err')
            self.say("Fix the command and press Preview again. Nothing will be launched.", 'err')
            self._fill_tree()
            self._refresh_buttons()
            return

        self._report, self._check_error = report, error
        if error:
            self.say(f"WARNING: {error} The preview above is from the console's own parser only.", 'err')
        else:
            for w in report.get('warnings', []):
                self.say(f"WARNING: {w}", 'err')
            for e in report.get('errors', []):
                self.say(f"ERROR: {e}", 'err')
            if not report.get('errors'):
                self.say(f"Check OK: {len(report.get('sets', []))} field(s) will be filled.", 'ok')
            else:
                self.say("Fix the command and press Preview again. Nothing will be launched.", 'err')
        self._fill_tree()
        self._refresh_buttons()

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        if not self._parsed or not self._parsed['req']:
            return
        for row in preview_rows(self._parsed['req'], self._report):
            self.tree.insert('', 'end', values=row)

    def can_launch(self):
        """Launch only what the preview showed: parsed, checked, unchanged."""
        p = self._parsed
        if not p or p['error'] or self._preview_text != (self.command_text(), self.default_stem()):
            return False
        if p['stem'] in MAPPED_API_MODULES and p['req']['start']:
            # Fail-closed for mapped modules requesting --start.
            if self._report is None or self._report.get('start_allowed') is not True:
                return False
            return not self._report.get('errors')
        if self._report is None:
            if p['req']['start']:
                return False                         # fail-closed on --start if check failed
            return self._check_error is not None     # fill-only: parser preview with warning
        return not self._report.get('errors')

    def _refresh_buttons(self):
        self.launch_btn.config(state='normal' if self.can_launch() else 'disabled')

    def _invalidate(self):
        if self._preview_text != (self.command_text(), self.default_stem()):
            self._check_job += 1
            self._check_pending = False
        self._refresh_buttons()

    def launch(self):
        if not self.can_launch():
            self.say("Press Preview first (the command changed or has an error).", 'err')
            return
        if getattr(sys, 'frozen', False):
            self.say("ERROR: launching needs a Python install of PICA.", 'err')
            return
        target_script = module_path(self._parsed['stem'])
        argv = launch_argv(self._parsed['stem'], self._parsed['args'])
        popen_kw = {'cwd': os.path.dirname(target_script)}
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if flags:
            popen_kw['creationflags'] = flags
        try:
            proc = subprocess.Popen(argv, **popen_kw)
        except OSError as e:
            self.say(f"ERROR: could not launch: {e}", 'err')
            return
        _allow_foreground(proc.pid)
        stem = self._parsed['stem']
        self.say(f"Launched {stem} ({action_text(self._parsed['req'])})", 'ok')
        self._schedule_launch_check(proc, stem)

    def _schedule_launch_check(self, proc, stem, delay_ms=3000):
        """Flag a module that exits immediately after launch (hidden console)."""
        if not hasattr(self.root, 'after'):
            return
        holder = [None]

        def _check():
            aid = holder[0]
            if aid in self._launch_check_ids:
                self._launch_check_ids.remove(aid)
            try:
                code = proc.poll()
            except Exception:
                return
            if code is not None:
                log_loc = "pica/logs/"
                try:
                    folder = _default_logs_folder()
                    if folder:
                        log_loc = folder
                except Exception:
                    pass
                self.say(
                    f"WARNING: {stem} exited immediately (exit code {code}). "
                    f"Check {log_loc} or run from a terminal for details.",
                    'err')

        try:
            aid = self.root.after(delay_ms, _check)
            if aid is not None:
                holder[0] = aid
                self._launch_check_ids.append(aid)
        except Exception:
            pass

    def _insert_example(self):
        self.cmd_text.delete('1.0', 'end')
        self.cmd_text.insert('1.0', EXAMPLE)
        self._invalidate()

    def _clear(self):
        self._check_job += 1
        self._check_pending = False
        self.cmd_text.delete('1.0', 'end')
        self._parsed = self._report = self._check_error = self._preview_text = None
        self.tree.delete(*self.tree.get_children())
        self.lbl_module.config(text="Module: --")
        self.lbl_action.config(text="What will happen: --")
        self._clear_status()
        self._refresh_buttons()

    def _on_closing(self):
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
            self._poll_id = None
        for aid in list(self._launch_check_ids):
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        self._launch_check_ids.clear()
        self.root.destroy()


def main():
    root = tk.Tk()
    PICAConsoleApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
