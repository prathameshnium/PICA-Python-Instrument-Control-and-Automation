'''
===============================================================================
 PROGRAM:      Module Workbench
 PURPOSE:      Keep local modules and quick-fix copies of PICA modules in
               pica/staging/: paste code directly without selecting a module,
               jot notes on any scratchpad or staged module, clone a stock
               module at matching depth, apply unified diffs, check syntax with
               a clear visual status badge, compare against any stock module or
               any file path on disk, run with live output and clickable
               tracebacks, record versioned iteration snapshots (code, note,
               incremental diff, reference diff, and run log), export a
               reproducible .zip context bundle, and toggle non-destructive
               overrides so the launcher runs a staged copy in place of the
               stock module.

               Supports PICA's Parameter API (--set, --cmd, --check --json,
               --start, --help) and is listed in PICA Console.

               Stock modules are only ever read. Saving never runs anything.
               The Workbench has no instrument code; a module started from it
               runs in its own process, like one started from the launcher.

               The rules (depth-matched clones, manifest.json, overrides,
               snapshots, and bundles) live in pica/staging_manager.py, which
               the launcher shares, and are explained in pica/staging/README.md.
 AUTHOR:       Prathamesh Deshmukh
 VERSION:      V: 1.2 (22 Dec 2026). Experimental: not yet used in the lab.
===============================================================================
'''

import builtins
from collections import deque
import io
import json
import keyword
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import tokenize
from tkinter import filedialog, messagebox, simpledialog, ttk

# Started directly, sys.path[0] is pica/utils: put this PICA tree first so
# "pica" is the one this file belongs to, not an installed copy.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# The one PICA window that shares code with the launcher: both must read
# manifest.json by exactly the same rules.
from pica import staging_manager as sm

PROGRAM_VERSION = "1.2"
NO_TARGET = "(standalone: no stock module)"
MAX_OUTPUT_LINES = 20000        # oldest lines are dropped beyond this
MAX_DIFF_DISPLAY_LINES = 25000  # prevents Tk stalls on unrelated giant files
POLL_MS = 100
DRAIN_S = 0.6

# Sets used by Python's built-in tokenize syntax highlighter.
_KEYWORDS = frozenset(keyword.kwlist) | frozenset(getattr(keyword, 'softkwlist', ()))
_BUILTINS = frozenset(name for name in dir(builtins) if not name.startswith("_"))
_SELF_NAMES = frozenset(("self", "cls"))

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_TB_FILE_RE = re.compile(r'File "([^"]+)", line (\d+)')


# ==============================================================================
# WORKBENCH PARAMETER API  (same --set / --cmd / --check --json / --start
# grammar used by PICA Console)
# ==============================================================================
API_HELP_FLAGS = ('-h', '--help')
VALID_TABS = ("Code", "Diff", "Run Output", "History")

WORKBENCH_API_FIELDS = (
    {"name": "Module", "aliases": ["File", "Staged Module"], "value": "(scratchpad)",
     "desc": "Staged path under pica/staging/ (e.g. k2400/IV_K2400_GUI.py) or 'scratchpad'"},
    {"name": "Name", "aliases": ["Display Name"], "value": "",
     "desc": "Display name for the open module or scratchpad"},
    {"name": "Notes", "aliases": ["Note"], "value": "",
     "desc": "Notes about what broke, what changed, or what is being tested"},
    {"name": "Compare Path", "aliases": ["Compare", "Diff Target"], "value": "",
     "desc": "Stock module key or file path on disk to diff against"},
    {"name": "Apply Diff File", "aliases": ["Patch File", "Diff File"], "value": "",
     "desc": "Path to a unified .patch / .diff file to apply to the editor"},
    {"name": "Snapshot Note", "aliases": ["Snapshot"], "value": "",
     "desc": "Record a numbered iteration snapshot (v1, v2, ...) with this note"},
    {"name": "Export Zip", "aliases": ["Bundle Zip", "Zip Path"], "value": "",
     "desc": "Export a reproducible context .zip bundle to this path"},
    {"name": "Tab", "aliases": ["View"], "value": "Code",
     "desc": "Initial tab: Code, Diff, Run Output, or History"},
)


class ApiError(ValueError):
    """A command-line request the Workbench parameter API cannot carry out."""


def api_clean(text):
    return " ".join(str(text).split()).rstrip(':').strip()


def api_key(name):
    return api_clean(name).lower()


def api_split_pair(text):
    if '=' not in text:
        raise ApiError(f"'{text}' is not 'Field=value'.")
    name, value = text.split('=', 1)
    if not api_clean(name):
        raise ApiError(f"'{text}' has no field name before '='.")
    return api_clean(name), value.strip()


def api_split_command(text):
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


def api_parse_argv(argv):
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
                raise ApiError(f"{flag} needs a value, e.g. {flag} \"Notes=testing retry\".")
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
        req['start'] = False
    return req


def _field_lookup():
    lookup = {}
    for f in WORKBENCH_API_FIELDS:
        for alias in [f["name"]] + list(f["aliases"]):
            lookup[api_key(alias)] = f
    return lookup


def api_validate_request(req, staging_dir=None, stock_map=None):
    """Validate parsed API arguments without modifying any files or opening Tk.
    Returns the JSON-serializable report dict expected by PICA Console."""
    lookup = _field_lookup()
    fields = [{"name": f["name"], "aliases": list(f["aliases"]), "value": f["value"]}
              for f in WORKBENCH_API_FIELDS]
    sets_out = []
    errors = []
    resolved = {}

    for raw_name, val in req.get('sets', []):
        field = lookup.get(api_key(raw_name))
        if field is None:
            valid = ", ".join(f["name"] for f in WORKBENCH_API_FIELDS)
            errors.append(f"Unknown field '{raw_name}'. Valid fields: {valid}.")
            continue
        canonical = field["name"]
        if canonical == "Module":
            if val.lower() not in ("", "scratchpad", "(scratchpad)"):
                p = sm.staged_path(val.replace("\\", "/"), staging_dir)
                if not p or not os.path.isfile(p):
                    errors.append(f"Module '{val}' was not found under pica/staging/.")
                    continue
        elif canonical == "Compare Path":
            stock = stock_map if stock_map is not None else {}
            if val not in stock:
                try:
                    cp = sm.resolve_compare_path(val)
                    if not os.path.isfile(cp):
                        errors.append(f"Compare Path not found: {cp}")
                        continue
                except sm.StagingError as e:
                    errors.append(str(e))
                    continue
        elif canonical == "Apply Diff File":
            try:
                dp = sm.resolve_compare_path(val)
                if not os.path.isfile(dp):
                    errors.append(f"Apply Diff File not found: {dp}")
                    continue
                diff_txt, _fmt = sm.read_source(dp)
                sm.parse_unified_diff(diff_txt)
            except sm.StagingError as e:
                errors.append(f"Apply Diff File error: {e}")
                continue
        elif canonical == "Tab":
            match = [t for t in VALID_TABS if t.lower() == val.lower()]
            if not match:
                errors.append(f"Tab '{val}' must be one of: {', '.join(VALID_TABS)}.")
                continue
            val = match[0]
        elif canonical == "Export Zip":
            if not val.strip():
                errors.append("Export Zip requires a target .zip file path.")
                continue

        resolved[canonical] = val
        sets_out.append({"name": canonical, "old": field["value"], "new": val})

    return {
        "module": "Module_Workbench_GUI",
        "fields": fields,
        "sets": sets_out,
        "errors": errors,
        "start": bool(req.get("start")),
        "resolved": resolved,
    }


def api_help_text():
    lines = [
        f"Module Workbench v{PROGRAM_VERSION} — Parameter API",
        "",
        "Usage:",
        '  python Module_Workbench_GUI.py --set "Module=k2400/IV_K2400_GUI.py" --set "Notes=testing fix"',
        '  python Module_Workbench_GUI.py --cmd "Module=k2400/IV_K2400_GUI.py; Snapshot Note=v1 baseline; start"',
        '  python Module_Workbench_GUI.py --check --json --set "Tab=History"',
        "",
        "Fields:",
    ]
    for f in WORKBENCH_API_FIELDS:
        lines.append(f"  {f['name']:18s} {f['desc']}")
    lines.append("")
    lines.append("With --start, requested Apply Diff File / Snapshot Note / Export Zip actions run automatically.")
    return "\n".join(lines)


def load_stock_modules():
    """{launcher key: path} of every stock module, from the launcher's table."""
    from pica.main import PICALauncherApp
    return sm.stock_modules(PICALauncherApp.SCRIPT_PATHS)


def check_summary(output):
    """One line about a --check --json report, or None if there is none."""
    for line in reversed(output.splitlines()):
        if not line.startswith('{'):
            continue
        try:
            report = json.loads(line)
        except ValueError:
            continue
        errors = report.get('errors') or []
        text = f"Dry run: {len(report.get('fields') or [])} fields found, {len(errors)} error(s)."
        return "\n".join([text] + [f"  ERROR: {e}" for e in errors])
    return None


def parse_traceback_location(line):
    """Extract (filepath, line_number) from a Python traceback 'File ...' line, or None."""
    match = _TB_FILE_RE.search(line or "")
    if not match:
        return None
    try:
        return match.group(1), int(match.group(2))
    except ValueError:
        return None


def diff_line_to_staged_lineno(diff_text, target_display_line):
    """Map a 1-based line index inside a unified diff back to a 1-based line
    number in the staged (new / '+') file, or None if not on a code line."""
    lines = diff_text.split("\n")
    if target_display_line < 1 or target_display_line > len(lines):
        return None
    staged_no = None
    for idx, line in enumerate(lines, start=1):
        m = _HUNK_RE.match(line)
        if m:
            staged_no = int(m.group(1))
            if idx == target_display_line:
                return staged_no
            continue
        if staged_no is None:
            continue
        if idx == target_display_line:
            if line.startswith("-") and not line.startswith("---"):
                return max(1, staged_no)
            if line.startswith("\\"):
                return max(1, staged_no - 1)
            return staged_no
        if line.startswith("+") or line.startswith(" "):
            staged_no += 1
    return None


class StockPicker(ttk.Combobox):
    """Drop-down of stock modules; typing narrows the list."""

    def __init__(self, parent, keys, on_pick, extra=(), **kw):
        super().__init__(parent, **kw)
        self._all = list(extra) + sorted(keys, key=str.lower)
        self._on_pick = on_pick
        self._shown = ""
        self['values'] = self._all
        self.bind('<KeyRelease>', self._narrow)
        self.bind('<<ComboboxSelected>>', self._picked)
        self.bind('<Return>', self._picked)
        self.bind('<FocusOut>', lambda _e: self.set(self._shown))
        self.bind('<FocusIn>', lambda _e: self.configure(values=self._all))
        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.bind(event, lambda _e: 'break')

    def show(self, value):
        self._shown = value
        self.set(value)
        self['values'] = self._all

    def _narrow(self, event):
        if event.keysym in ('Return', 'Up', 'Down', 'Escape', 'Tab'):
            return
        words = self.get().lower().split()
        self['values'] = [v for v in self._all if all(w in v.lower() for w in words)]

    def _picked(self, _event=None):
        value = self.get()
        if value not in self._all:
            matches = self['values']
            if len(matches) != 1:
                return
            value = matches[0]
        self.show(value)
        self._on_pick(value)


class _LineNumberGutter(tk.Canvas):
    """Viewport-only line number gutter for a tk.Text widget."""

    def __init__(self, parent, text_widget, bg, fg, active_fg, active_bg, border_fg, font):
        super().__init__(parent, width=48, bg=bg, highlightthickness=0, bd=0)
        self._text = text_widget
        self._fg = fg
        self._active_fg = active_fg
        self._active_bg = active_bg
        self._border_fg = border_fg
        self._font = font
        self._after_id = None
        self.bind('<Button-1>', self._on_click)

    def schedule_redraw(self):
        if self._after_id is not None:
            return
        try:
            self._after_id = self.after_idle(self.redraw)
        except tk.TclError:
            self._after_id = None

    def redraw(self):
        self._after_id = None
        try:
            if not self.winfo_exists() or not self._text.winfo_exists():
                return
            self.delete('all')
            total_lines = int(self._text.index('end-1c').split('.')[0])
            digits = max(3, len(str(total_lines)))
            want_w = max(44, digits * 9 + 16)
            if int(self.cget('width')) != want_w:
                self.configure(width=want_w)
            active_line = int(self._text.index('insert').split('.')[0])
            height = self.winfo_height()
            i = self._text.index('@0,0')
            while True:
                dline = self._text.dlineinfo(i)
                if dline is None:
                    break
                y = dline[1]
                if y > height:
                    break
                lineno = int(i.split('.')[0])
                if lineno == active_line:
                    self.create_rectangle(0, y, want_w - 1, y + dline[3],
                                          fill=self._active_bg, outline='')
                    self.create_text(want_w - 8, y, anchor='ne', text=str(lineno),
                                     fill=self._active_fg, font=self._font + ('bold',))
                else:
                    self.create_text(want_w - 8, y, anchor='ne', text=str(lineno),
                                     fill=self._fg, font=self._font)
                next_i = self._text.index(f'{i}+1line')
                if next_i == i:
                    break
                i = next_i
            self.create_line(want_w - 1, 0, want_w - 1, max(height, 1), fill=self._border_fg)
        except tk.TclError:
            pass

    def _on_click(self, event):
        try:
            idx = self._text.index(f'@0,{event.y}')
            lineno = idx.split('.')[0]
            self._text.mark_set('insert', f'{lineno}.0')
            self._text.focus_set()
            self.schedule_redraw()
        except tk.TclError:
            pass


class _ViewportSyntaxHighlighter:
    """Debounced viewport-only Python syntax highlighter powered by Python's
    built-in `tokenize` lexer (~10 ms per viewport, handles multi-line
    docstrings, decorators, def/class names, calls, self/cls, builtins,
    keywords, strings, comments, and numbers accurately)."""

    TAGS = ('syn_comment', 'syn_string', 'syn_decorator', 'syn_defname',
            'syn_keyword', 'syn_self', 'syn_builtin', 'syn_call', 'syn_number')

    def __init__(self, text_widget, colors):
        self._text = text_widget
        self._after_id = None
        for tag, cfg in colors.items():
            text_widget.tag_configure(tag, **cfg)
        text_widget.tag_raise('sel')

    def schedule(self, delay_ms=45):
        if self._after_id is not None:
            try:
                self._text.after_cancel(self._after_id)
            except tk.TclError:
                pass
        try:
            self._after_id = self._text.after(delay_ms, self.highlight_visible)
        except tk.TclError:
            self._after_id = None

    @staticmethod
    def _open_triple_quote(prefix_text):
        """Return '\"\"\"' or \"'''\" if prefix_text ends inside an unclosed
        triple-quoted string, else None. Fast single-pass scan."""
        state = None
        i, n = 0, len(prefix_text)
        while i < n:
            ch = prefix_text[i]
            if state is None:
                if ch == '#':
                    nl = prefix_text.find('\n', i + 1)
                    i = n if nl == -1 else nl + 1
                    continue
                if ch in ('"', "'"):
                    tri = ch * 3
                    if prefix_text[i:i + 3] == tri:
                        state = tri
                        i += 3
                        continue
                    # Skip single-line string literal so quotes inside it don't fool us.
                    i += 1
                    while i < n and prefix_text[i] != '\n':
                        if prefix_text[i] == '\\':
                            i += 2
                            continue
                        if prefix_text[i] == ch:
                            i += 1
                            break
                        i += 1
                    continue
                i += 1
            else:
                if ch == '\\':
                    i += 2
                    continue
                if prefix_text[i:i + 3] == state:
                    state = None
                    i += 3
                    continue
                i += 1
        return state

    def highlight_visible(self):
        self._after_id = None
        try:
            if not self._text.winfo_exists():
                return
            top = int(self._text.index('@0,0').split('.')[0])
            bottom = int(self._text.index(f'@0,{max(self._text.winfo_height(), 400)}').split('.')[0])
            total = int(self._text.index('end-1c').split('.')[0])
            start_ln = max(1, top - 15)
            end_ln = min(total, bottom + 20)
            self.highlight_range(start_ln, end_ln)
        except tk.TclError:
            pass

    def highlight_range(self, start_ln, end_ln):
        start_idx = f'{start_ln}.0'
        end_idx = f'{end_ln}.end'
        for tag in self.TAGS:
            self._text.tag_remove(tag, start_idx, end_idx)
        chunk = self._text.get(start_idx, end_idx)
        if not chunk:
            return

        # If start_ln starts mid-docstring, highlight through its closing triple quote.
        lex_text = chunk
        line_offset = start_ln - 1
        col_offset_first_line = 0
        if start_ln > 1:
            prefix = self._text.get('1.0', start_idx)
            open_q = self._open_triple_quote(prefix)
            if open_q:
                close_pos = chunk.find(open_q)
                if close_pos == -1:
                    self._text.tag_add('syn_string', start_idx, end_idx)
                    return
                end_pos = close_pos + 3
                before_end = chunk[:end_pos]
                nl_count = before_end.count('\n')
                end_col = len(before_end) - (before_end.rfind('\n') + 1)
                self._text.tag_add('syn_string', start_idx, f'{start_ln + nl_count}.{end_col}')
                lex_text = chunk[end_pos:]
                line_offset = start_ln - 1 + nl_count
                col_offset_first_line = end_col

        def _tk_pos(r, c):
            abs_r = r + line_offset
            abs_c = c + (col_offset_first_line if r == 1 else 0)
            return f'{abs_r}.{abs_c}'

        tokens = []
        try:
            for tok in tokenize.generate_tokens(io.StringIO(lex_text).readline):
                tokens.append(tok)
        except (tokenize.TokenError, IndentationError):
            pass

        prev_meaningful = None
        n_tok = len(tokens)
        for idx, tok in enumerate(tokens):
            ttype, tstr, (sr, sc), (er, ec), _ = tok
            if ttype in (tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                         tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER):
                continue
            tag = None
            if ttype == tokenize.COMMENT:
                tag = 'syn_comment'
            elif ttype == tokenize.STRING:
                tag = 'syn_string'
            elif ttype == tokenize.NUMBER:
                tag = 'syn_number'
            elif ttype == tokenize.OP and tstr == '@':
                # Highlight '@decorator' together with the following dotted name.
                end_r, end_c = er, ec
                j = idx + 1
                while j < n_tok and tokens[j].type == tokenize.NAME:
                    end_r, end_c = tokens[j].end
                    if j + 1 < n_tok and tokens[j + 1].string == '.':
                        j += 2
                    else:
                        break
                self._text.tag_add('syn_decorator', _tk_pos(sr, sc), _tk_pos(end_r, end_c))
                prev_meaningful = tok
                continue
            elif ttype == tokenize.NAME:
                if prev_meaningful is not None and prev_meaningful.string in ('def', 'class'):
                    tag = 'syn_defname'
                elif prev_meaningful is not None and prev_meaningful.string == '@':
                    tag = None   # already highlighted with '@'
                elif tstr in _KEYWORDS:
                    tag = 'syn_keyword'
                elif tstr in _SELF_NAMES:
                    tag = 'syn_self'
                elif tstr in _BUILTINS and (
                        prev_meaningful is None or prev_meaningful.string != '.'):
                    tag = 'syn_builtin'
                elif idx + 1 < n_tok and tokens[idx + 1].string == '(':
                    tag = 'syn_call'
            if tag:
                self._text.tag_add(tag, _tk_pos(sr, sc), _tk_pos(er, ec))
            prev_meaningful = tok


class ModuleWorkbenchApp:
    """Staged modules on the left; code, diff, output and history on the right."""

    # PICA launcher v2 warm sand & terracotta palette (pica/main_v2.py).
    CLR_APP = '#B8A392'
    CLR_PANEL = '#E5DCD3'
    CLR_PANEL2 = '#F6F1EC'
    CLR_GUTTER = '#DDD2C6'
    CLR_CURRENT_LINE = '#EDE4DA'
    CLR_ACCENT = '#BA6B5E'
    CLR_HOVER = '#8B3A2F'
    CLR_TEXT = '#2C2825'
    CLR_TEXT_DIM = '#6B5F54'
    CLR_TEXT_LIGHT = '#FFFFFF'
    CLR_BORDER = '#C4B2A0'
    CLR_OK = '#1E5A18'
    CLR_OK_BG = '#D6EAD0'
    CLR_OK_BTN = '#35682A'
    CLR_WARN_BG = '#F7E7C8'
    CLR_WARN_FG = '#7D4E00'
    CLR_ERROR = '#A03A2E'
    CLR_ERR_BG = '#F5CFC9'
    CLR_ERR_FG = '#8E1C12'
    CLR_DIFF_HUNK = '#2E5266'
    CLR_DIFF_HUNK_BG = '#DFEAEF'
    CLR_DIFF_ADD_BG = '#DDE8D2'
    CLR_DIFF_DEL_BG = '#F2D6D0'
    CLR_FIND_BG = '#F2DA99'
    CLR_FIND_ACTIVE = '#E4A84B'

    FONT_BASE = ('Segoe UI', 10)
    FONT_SMALL = ('Segoe UI', 9)
    FONT_BOLD = ('Segoe UI', 9, 'bold')
    FONT_TITLE = ('Segoe UI', 14, 'bold')
    FONT_MONO = ('Consolas', 10)

    PY_TYPES = [("Python files", "*.py"), ("All files", "*.*")]
    PATCH_TYPES = [("Patch / Diff files", "*.patch *.diff *.txt"), ("All files", "*.*")]

    def __init__(self, root, api_req=None):
        self.root = root
        self.root.title(f"Module Workbench v{PROGRAM_VERSION}")
        self.root.configure(bg=self.CLR_APP)
        self.root.geometry("1240x780")
        self.root.minsize(980, 600)

        self.stock = {}
        self.modules = {}
        self.current = None             # rel_path open in the editor (None = quick scratchpad)
        self._format = sm.DEFAULT_FORMAT
        self._disk_hash = None
        self._run = None
        self._last_run = None
        self._output = []               # full forensic transcript (header + lines + footer)
        self._raw_output = deque(maxlen=MAX_OUTPUT_LINES)  # raw child stdout/stderr lines (for --check JSON)
        self._diff_text = ""
        self._diff_hunks = []
        self._diff_hunk_pos = -1
        self._diff_job = 0
        self._diff_results = queue.Queue()
        self._find_matches = []
        self._find_pos = -1
        self._status_after = None
        self._filter_after = None
        self._ext_banner_dismissed = None
        self._last_syntax_line = None
        self._checked_text = None
        self._snapshots = []            # list_snapshots() for current module / scratchpad
        self._selected_snap = None      # read_snapshot() dict currently shown in History tab
        self._api_req = api_req

        self.setup_styles()
        self.create_widgets()
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self.root.bind('<FocusIn>', self._on_focus_in, add='+')
        self.root.after(40, self._startup_load)

    def _startup_load(self):
        self.refresh_list()
        if self._api_req:
            self.apply_api_request(self._api_req)

    # ---------------------------------------------------------------- styling
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_APP)
        style.configure('Panel.TFrame', background=self.CLR_PANEL)
        style.configure('Card.TFrame', background=self.CLR_PANEL2)
        style.configure('TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_SMALL)
        style.configure('Dim.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT_DIM,
                        font=self.FONT_SMALL)
        style.configure('TCheckbutton', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_SMALL)
        style.map('TCheckbutton', background=[('active', self.CLR_PANEL)])
        style.configure('TCombobox', fieldbackground=self.CLR_PANEL2, foreground=self.CLR_TEXT)
        style.configure('TEntry', fieldbackground=self.CLR_PANEL2, foreground=self.CLR_TEXT)

        for name, fg, bg, active_bg in (
            ('App.TButton', self.CLR_TEXT, self.CLR_PANEL2, self.CLR_HOVER),
            ('Go.TButton', self.CLR_TEXT_LIGHT, self.CLR_ACCENT, self.CLR_HOVER),
            ('Run.TButton', self.CLR_TEXT_LIGHT, self.CLR_OK_BTN, '#28521F'),
            ('Warn.TButton', self.CLR_TEXT_LIGHT, self.CLR_ERROR, '#7C2820'),
        ):
            style.configure(name, font=self.FONT_SMALL, padding=(7, 4), foreground=fg,
                            background=bg, bordercolor=self.CLR_BORDER, focuscolor=bg)
            style.map(name, background=[('disabled', '#D5C8BB'), ('active', active_bg)],
                      foreground=[('disabled', '#9A8C7E'), ('active', self.CLR_TEXT_LIGHT)])

        style.configure('TNotebook', background=self.CLR_APP, borderwidth=0)
        style.configure('TNotebook.Tab', font=self.FONT_BASE, padding=(12, 5),
                        background=self.CLR_APP, foreground=self.CLR_TEXT)
        style.map('TNotebook.Tab', background=[('selected', self.CLR_PANEL)],
                  foreground=[('selected', self.CLR_HOVER)])
        style.configure('Modules.Treeview', background=self.CLR_PANEL2, foreground=self.CLR_TEXT,
                        fieldbackground=self.CLR_PANEL2, font=self.FONT_SMALL, rowheight=26,
                        borderwidth=0)
        style.map('Modules.Treeview', background=[('selected', self.CLR_ACCENT)],
                  foreground=[('selected', self.CLR_TEXT_LIGHT)])
        style.configure('Modules.Treeview.Heading', background=self.CLR_PANEL,
                        foreground=self.CLR_ACCENT, font=self.FONT_BOLD)

    def _button(self, parent, text, command, style='App.TButton', side='left', padx=(0, 4)):
        button = ttk.Button(parent, text=text, command=command, style=style)
        button.pack(side=side, padx=padx, pady=2)
        return button

    def _text_area(self, parent, with_gutter=False, **kw):
        box = tk.Frame(parent, bg=self.CLR_BORDER, padx=1, pady=1)
        box.pack(fill='both', expand=True, padx=8, pady=(0, 4))
        box.rowconfigure(0, weight=1)
        col_text = 1 if with_gutter else 0
        box.columnconfigure(col_text, weight=1)

        text = tk.Text(box, wrap='none', font=self.FONT_MONO, bg=self.CLR_PANEL2,
                       fg=self.CLR_TEXT, insertbackground=self.CLR_TEXT, relief='flat', bd=0,
                       padx=6, pady=4, width=20, height=5, **kw)
        gutter = None
        if with_gutter:
            gutter = _LineNumberGutter(
                box, text, bg=self.CLR_GUTTER, fg=self.CLR_TEXT_DIM,
                active_fg=self.CLR_HOVER, active_bg=self.CLR_CURRENT_LINE,
                border_fg=self.CLR_BORDER, font=self.FONT_MONO)
            gutter.grid(row=0, column=0, sticky='ns')

        ybar = ttk.Scrollbar(box, orient='vertical', command=text.yview)
        xbar = ttk.Scrollbar(box, orient='horizontal', command=text.xview)

        def on_yscroll(first, last):
            ybar.set(first, last)
            if gutter is not None:
                gutter.schedule_redraw()
            if getattr(text, '_on_viewport_change', None):
                text._on_viewport_change()

        text.configure(yscrollcommand=on_yscroll, xscrollcommand=xbar.set)
        text.grid(row=0, column=col_text, sticky='nsew')
        ybar.grid(row=0, column=col_text + 1, sticky='ns')
        xbar.grid(row=1, column=col_text, sticky='ew')
        if with_gutter:
            return text, gutter
        return text

    # ---------------------------------------------------------------- widgets
    def create_widgets(self):
        self.stock = load_stock_modules()

        # Top header bar with institute badge, live override count pill and quick Run / Zip actions.
        header = tk.Frame(self.root, bg=self.CLR_PANEL, bd=0)
        header.pack(side='top', fill='x')
        self._header_logo_image = None
        try:
            from pica.logo import load_logo_photo
            self._header_logo_image = load_logo_photo(header, 32)
        except Exception:
            self._header_logo_image = None
        if self._header_logo_image is not None:
            tk.Label(header, image=self._header_logo_image, bg=self.CLR_PANEL,
                     bd=0).pack(side='left', padx=(10, 0), pady=4)
        tk.Label(header, text="Module Workbench", bg=self.CLR_PANEL, fg=self.CLR_ACCENT,
                 font=self.FONT_TITLE).pack(side='left', padx=(10, 6), pady=6)
        tk.Label(header, text="pica/staging  ·  Paste directly, diff, snapshot, or bundle",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL).pack(side='left', padx=4)

        hdr_right = tk.Frame(header, bg=self.CLR_PANEL)
        hdr_right.pack(side='right', padx=10, pady=4)
        self.header_override_pill = tk.Label(
            hdr_right, text="0 overrides", bg=self.CLR_GUTTER, fg=self.CLR_TEXT_DIM,
            font=self.FONT_BOLD, padx=8, pady=3)
        self.header_override_pill.pack(side='left', padx=(0, 6))
        self.header_zip_btn = ttk.Button(
            hdr_right, text="Export .zip...", command=self.export_zip_dialog, style='App.TButton')
        self.header_zip_btn.pack(side='left', padx=(0, 4))
        self.header_reload_btn = ttk.Button(
            hdr_right, text="↻ Reload", command=self.relaunch_workbench, style='App.TButton')
        self.header_reload_btn.pack(side='left', padx=(0, 4))
        self.header_run_btn = ttk.Button(
            hdr_right, text="▶ Run", command=self.run_staged, style='Run.TButton')
        self.header_run_btn.pack(side='left', padx=(0, 4))
        self.header_stop_btn = ttk.Button(
            hdr_right, text="■ Stop", command=self.stop, style='Warn.TButton')
        self.header_stop_btn.pack(side='left')
        tk.Frame(self.root, bg=self.CLR_BORDER, height=1).pack(side='top', fill='x')

        # Bottom status bar.
        tk.Frame(self.root, bg=self.CLR_BORDER, height=1).pack(side='bottom', fill='x')
        self.status = tk.Label(self.root, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                               font=self.FONT_SMALL, anchor='w', padx=12, pady=4)
        self.status.pack(side='bottom', fill='x')

        # Main split panes.
        panes = tk.PanedWindow(self.root, orient='horizontal', bg=self.CLR_APP, sashwidth=6, bd=0)
        panes.pack(fill='both', expand=True, padx=8, pady=8)
        left = ttk.Frame(panes, style='Panel.TFrame', padding=8)
        right = ttk.Frame(panes)
        panes.add(left, width=290, minsize=230, stretch='never')
        panes.add(right, minsize=640, stretch='always')

        self._build_list(left)
        self._build_metadata(right)

        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill='both', expand=True, pady=(6, 0))
        self.code_tab, self.diff_tab, self.run_tab, self.history_tab = (
            ttk.Frame(self.tabs, style='Panel.TFrame') for _ in range(4))
        self.tabs.add(self.code_tab, text="  Code  ")
        self.tabs.add(self.diff_tab, text="  Diff  ")
        self.tabs.add(self.run_tab, text="  Run Output  ")
        self.tabs.add(self.history_tab, text="  History (0)  ")
        self._build_code_tab(self.code_tab)
        self._build_diff_tab(self.diff_tab)
        self._build_run_tab(self.run_tab)
        self._build_history_tab(self.history_tab)
        self.tabs.bind('<<NotebookTabChanged>>', self._tab_changed)
        self._show_module(None)

    def _build_list(self, parent):
        top = ttk.Frame(parent, style='Panel.TFrame')
        top.pack(fill='x')
        self.list_count_lbl = ttk.Label(top, text="Staged modules", font=self.FONT_BOLD)
        self.list_count_lbl.pack(side='left')
        ttk.Button(top, text="Scratch", style='App.TButton',
                   command=self.open_scratchpad).pack(side='right')

        search_row = ttk.Frame(parent, style='Panel.TFrame')
        search_row.pack(fill='x', pady=(4, 6))
        self.filter_var = tk.StringVar(master=self.root)
        f_entry = ttk.Entry(search_row, textvariable=self.filter_var, font=self.FONT_BASE)
        f_entry.pack(side='left', fill='x', expand=True)
        ttk.Button(search_row, text="×", width=2, style='App.TButton',
                   command=lambda: self.filter_var.set("")).pack(side='left', padx=(4, 0))
        self.filter_var.trace_add('write', self._schedule_fill_list)

        buttons = ttk.Frame(parent, style='Panel.TFrame')
        buttons.pack(side='bottom', fill='x', pady=(8, 0))
        buttons.columnconfigure((0, 1), weight=1, uniform='b')
        self.list_buttons = {}
        for i, (text, command) in enumerate((
                ("Clone Stock Module...", self.clone_dialog),
                ("New / Import .py...", self.new_dialog),
                ("Delete", self.delete_current),
                ("Refresh", self.refresh_list),
                ("Open Folder", self.open_folder))):
            button = ttk.Button(buttons, text=text, command=command,
                                style='Go.TButton' if i == 0 else 'App.TButton')
            row, column, span = (0, 0, 2) if i == 0 else (1 + (i - 1) // 2, (i - 1) % 2, 1)
            button.grid(row=row, column=column, columnspan=span, sticky='ew', padx=2, pady=2)
            self.list_buttons[text] = button

        box = tk.Frame(parent, bg=self.CLR_BORDER, padx=1, pady=1)
        box.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(box, columns=('name', 'file'), show='headings',
                                 selectmode='browse', style='Modules.Treeview')
        self.tree.heading('name', text="Module", anchor='w')
        self.tree.heading('file', text="File", anchor='w')
        self.tree.column('name', width=155, anchor='w')
        self.tree.column('file', width=105, anchor='w')
        self.tree.tag_configure('override', foreground=self.CLR_HOVER, font=self.FONT_BOLD)
        bar = ttk.Scrollbar(box, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self._list_selected)
        self.tree.bind('<Button-3>', self._tree_context_menu)

        self._ctx_menu = tk.Menu(self.root, tearoff=0, font=self.FONT_SMALL)
        self._ctx_menu.add_command(label="Run Staged", command=self.run_staged)
        self._ctx_menu.add_command(label="Toggle Override", command=self.toggle_override)
        self._ctx_menu.add_command(label="Copy All Code", command=self.copy_all_code)
        self._ctx_menu.add_command(label="Save Snapshot", command=self.snapshot_dialog)
        self._ctx_menu.add_command(label="Export Context .zip...", command=self.export_zip_dialog)
        self._ctx_menu.add_separator()
        self._ctx_menu.add_command(label="Open in External Editor", command=self.open_external)
        self._ctx_menu.add_command(label="Open Staged Folder", command=self.open_folder)
        self._ctx_menu.add_command(label="Open Stock Folder", command=self.open_stock_folder)
        self._ctx_menu.add_separator()
        self._ctx_menu.add_command(label="Delete", command=self.delete_current)

    def _build_metadata(self, parent):
        bar = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 6))
        bar.pack(fill='x')
        bar.columnconfigure(1, weight=2)
        bar.columnconfigure(3, weight=3)
        self.name_var = tk.StringVar(master=self.root)
        self.notes_var = tk.StringVar(master=self.root)
        ttk.Label(bar, text="Name:").grid(row=0, column=0, sticky='w')
        self.name_entry = ttk.Entry(bar, textvariable=self.name_var, font=self.FONT_SMALL)
        self.name_entry.grid(row=0, column=1, sticky='ew', padx=(6, 10), pady=2)
        ttk.Label(bar, text="Notes:").grid(row=0, column=2, sticky='w')
        self.notes_entry = ttk.Entry(bar, textvariable=self.notes_var, font=self.FONT_SMALL)
        self.notes_entry.grid(row=0, column=3, columnspan=2, sticky='ew', padx=(6, 0), pady=2)
        for entry in (self.name_entry, self.notes_entry):
            entry.bind('<FocusOut>', self._save_names)
            entry.bind('<Return>', self._save_names)

        ttk.Label(bar, text="Stands in for:").grid(row=1, column=0, sticky='w')
        self.target_box = StockPicker(bar, self.stock, self._target_picked, extra=(NO_TARGET,),
                                      font=self.FONT_SMALL, height=18)
        self.target_box.grid(row=1, column=1, sticky='ew', padx=(6, 10), pady=2)
        self.override_btn = ttk.Button(bar, command=self.toggle_override, width=13)
        self.override_btn.grid(row=1, column=2, sticky='w')
        self.drift_label = ttk.Label(bar, font=self.FONT_BOLD)
        self.drift_label.grid(row=1, column=3, sticky='w', padx=(10, 6))
        self.stock_folder_btn = ttk.Button(
            bar, text="Open Stock Folder", style='App.TButton',
            command=self.open_stock_folder)
        self.stock_folder_btn.grid(row=1, column=4, sticky='e')

    def _build_code_tab(self, parent):
        bar = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 5, 8, 3))
        bar.pack(fill='x')
        self.save_btn = self._button(bar, "Save", self.save, 'Go.TButton')
        self.copy_all_btn = self._button(bar, "Copy All", self.copy_all_code)
        self.paste_btn = self._button(bar, "Paste & Replace", self.paste_replace)
        self.apply_diff_btn = self._button(bar, "Apply Diff...", self.apply_diff_dialog)
        self.syntax_btn = self._button(bar, "Check Syntax", self.check_syntax)
        self.snap_btn = self._button(bar, "Snapshot", self.snapshot_dialog)
        self.find_btn = self._button(bar, "Find", self.toggle_find_bar)
        self.reload_btn = self._button(bar, "Reload", self.reload)
        self.external_btn = self._button(bar, "Editor ↗", self.open_external)

        # Prominent, high-contrast visual syntax indicator pill (clickable on error).
        self.syntax_pill = tk.Label(
            bar, text="Syntax: unchecked", bg=self.CLR_GUTTER, fg=self.CLR_TEXT_DIM,
            font=self.FONT_BOLD, padx=9, pady=3, relief='solid', bd=1, cursor='hand2')
        self.syntax_pill.pack(side='right', padx=(6, 0), pady=2)
        self.syntax_pill.bind('<Button-1>', self._on_syntax_pill_click)

        # Quick-paste scratchpad banner (shown only when no staged file is open yet).
        self.scratch_banner = tk.Frame(parent, bg=self.CLR_WARN_BG, padx=10, pady=5)
        tk.Label(
            self.scratch_banner,
            text="Quick Scratchpad: paste or type code below, add Notes above, apply diffs, "
                 "save versioned Snapshots, compare in Diff, or export a .zip bundle.",
            bg=self.CLR_WARN_BG, fg=self.CLR_WARN_FG, font=self.FONT_SMALL, anchor='w'
        ).pack(side='left', fill='x', expand=True)
        ttk.Button(self.scratch_banner, text="Save to Staging...", style='Go.TButton',
                   command=self.save).pack(side='right', padx=(6, 0))

        # External modification banner.
        self.ext_banner = tk.Frame(parent, bg=self.CLR_DIFF_HUNK_BG, padx=10, pady=4)
        tk.Label(
            self.ext_banner,
            text="This file was changed on disk by another editor.",
            bg=self.CLR_DIFF_HUNK_BG, fg=self.CLR_DIFF_HUNK, font=self.FONT_BOLD
        ).pack(side='left')
        ttk.Button(self.ext_banner, text="Dismiss", style='App.TButton',
                   command=self._dismiss_ext_banner).pack(side='right', padx=(4, 0))
        ttk.Button(self.ext_banner, text="Reload from Disk", style='Go.TButton',
                   command=self.reload).pack(side='right')

        # Collapsible inline Find / Replace / Go-to-Line bar.
        self.find_bar = tk.Frame(parent, bg=self.CLR_GUTTER, padx=8, pady=4)
        self.find_var = tk.StringVar(master=self.root)
        self.replace_var = tk.StringVar(master=self.root)
        self.goto_var = tk.StringVar(master=self.root)
        self.case_var = tk.BooleanVar(master=self.root, value=False)
        tk.Label(self.find_bar, text="Find:", bg=self.CLR_GUTTER, fg=self.CLR_TEXT,
                 font=self.FONT_SMALL).pack(side='left')
        self.find_entry = ttk.Entry(self.find_bar, textvariable=self.find_var, width=20,
                                    font=self.FONT_SMALL)
        self.find_entry.pack(side='left', padx=(4, 4))
        self.find_count_lbl = tk.Label(self.find_bar, text="", bg=self.CLR_GUTTER,
                                       fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL, width=9)
        self.find_count_lbl.pack(side='left')
        ttk.Button(self.find_bar, text="▲", width=2, style='App.TButton',
                   command=lambda: self.find_step(-1)).pack(side='left', padx=1)
        ttk.Button(self.find_bar, text="▼", width=2, style='App.TButton',
                   command=lambda: self.find_step(1)).pack(side='left', padx=(1, 4))
        ttk.Checkbutton(self.find_bar, text="Aa", variable=self.case_var,
                        command=self._run_find).pack(side='left', padx=(0, 6))
        tk.Label(self.find_bar, text="Replace:", bg=self.CLR_GUTTER, fg=self.CLR_TEXT,
                 font=self.FONT_SMALL).pack(side='left')
        self.replace_entry = ttk.Entry(self.find_bar, textvariable=self.replace_var, width=16,
                                       font=self.FONT_SMALL)
        self.replace_entry.pack(side='left', padx=(4, 3))
        ttk.Button(self.find_bar, text="One", style='App.TButton',
                   command=self.replace_one).pack(side='left', padx=1)
        ttk.Button(self.find_bar, text="All", style='App.TButton',
                   command=self.replace_all).pack(side='left', padx=(1, 8))
        tk.Label(self.find_bar, text="Line:", bg=self.CLR_GUTTER, fg=self.CLR_TEXT,
                 font=self.FONT_SMALL).pack(side='left')
        self.goto_entry = ttk.Entry(self.find_bar, textvariable=self.goto_var, width=6,
                                    font=self.FONT_SMALL)
        self.goto_entry.pack(side='left', padx=(3, 4))
        ttk.Button(self.find_bar, text="×", width=2, style='App.TButton',
                   command=self.hide_find_bar).pack(side='right')
        self.find_var.trace_add('write', lambda *_: self._run_find())
        self.find_entry.bind('<Return>', lambda _e: self.find_step(1))
        self.find_entry.bind('<Shift-Return>', lambda _e: self.find_step(-1))
        self.find_entry.bind('<Escape>', lambda _e: self.hide_find_bar())
        self.replace_entry.bind('<Escape>', lambda _e: self.hide_find_bar())
        self.goto_entry.bind('<Return>', self._goto_line_event)
        self.goto_entry.bind('<Escape>', lambda _e: self.hide_find_bar())

        # Footer strip.
        footer = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 2, 8, 4))
        footer.pack(side='bottom', fill='x')
        self.code_hint = ttk.Label(
            footer, style='Dim.TLabel',
            text="Ctrl+S Save  ·  Ctrl+F Find  ·  Ctrl+G Line  ·  Copy All / Paste & Replace need no selection")
        self.code_hint.pack(side='left')
        self.code_status = ttk.Label(footer, style='Dim.TLabel', anchor='e')
        self.code_status.pack(side='right')

        # Code text widget with viewport-only line gutter & syntax highlighter.
        self.code, self.gutter = self._text_area(
            parent, with_gutter=True, undo=True, maxundo=-1, autoseparators=True)
        self.code.tag_configure('current_line', background=self.CLR_CURRENT_LINE)
        self.code.tag_configure('error', background=self.CLR_DIFF_DEL_BG)
        self.code.tag_configure('find_match', background=self.CLR_FIND_BG)
        self.code.tag_configure('find_active', background=self.CLR_FIND_ACTIVE)

        self._syntax_colors = {
            'syn_comment': {'foreground': '#6A737D', 'font': self.FONT_MONO + ('italic',)},
            'syn_string': {'foreground': '#067D17'},
            'syn_decorator': {'foreground': '#9A6000', 'font': self.FONT_MONO + ('bold',)},
            'syn_defname': {'foreground': '#0033B3', 'font': self.FONT_MONO + ('bold',)},
            'syn_keyword': {'foreground': '#AF00DB', 'font': self.FONT_MONO + ('bold',)},
            'syn_self': {'foreground': '#7B3FA0', 'font': self.FONT_MONO + ('italic',)},
            'syn_builtin': {'foreground': '#007090'},
            'syn_call': {'foreground': '#1D569E'},
            'syn_number': {'foreground': '#098658'},
        }
        self.highlighter = _ViewportSyntaxHighlighter(self.code, self._syntax_colors)
        self.code._on_viewport_change = lambda: self.highlighter.schedule(35)
        self.code.bind('<<Modified>>', self._on_code_modified)
        for event in ('<KeyRelease>', '<ButtonRelease-1>', '<Configure>'):
            self.code.bind(event, self._schedule_code_visuals, add='+')
        self.code.bind('<Tab>', self._insert_spaces)
        self.code.bind('<Control-s>', self._save_key)
        self.code.bind('<Control-S>', self._save_key)

    def _build_diff_tab(self, parent):
        self.compare_var = tk.StringVar(master=self.root)
        self.buffer_var = tk.BooleanVar(master=self.root, value=True)
        grid = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 6, 8, 2))
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        ttk.Label(grid, text="Compare with stock module:").grid(row=0, column=0, sticky='w')
        self.compare_box = StockPicker(grid, self.stock, self._compare_stock_picked,
                                       font=self.FONT_SMALL, height=18)
        self.compare_box.grid(row=0, column=1, sticky='ew', padx=6, pady=2)
        self.own_stock_btn = ttk.Button(grid, text="Cloned Original", style='App.TButton',
                                        command=self._compare_own_stock)
        self.own_stock_btn.grid(row=0, column=2, sticky='ew', pady=2)

        ttk.Label(grid, text="or any file path:").grid(row=1, column=0, sticky='w')
        entry = ttk.Entry(grid, textvariable=self.compare_var, font=self.FONT_SMALL)
        entry.grid(row=1, column=1, sticky='ew', padx=6, pady=2)
        entry.bind('<Return>', lambda _e: self.compare())
        ttk.Button(grid, text="Browse...", style='App.TButton',
                   command=self._browse_compare).grid(row=1, column=2, sticky='ew', pady=2)

        bar = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 3))
        bar.pack(fill='x')
        self.compare_btn = self._button(bar, "Compare", self.compare, 'Go.TButton')
        self.prev_hunk_btn = self._button(bar, "▲ Prev", lambda: self.step_hunk(-1))
        self.next_hunk_btn = self._button(bar, "▼ Next", lambda: self.step_hunk(1))
        self._button(bar, "Apply Diff...", self.apply_diff_dialog)
        self.copy_diff_btn = self._button(bar, "Copy Diff", self.copy_diff)
        self.export_btn = self._button(bar, "Export .patch...", self.export_patch)
        self.reset_btn = self._button(bar, "Reset to Stock", self.reset_to_stock)

        footer = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 2, 8, 4))
        footer.pack(side='bottom', fill='x')
        ttk.Checkbutton(footer, text="Compare editor buffer (off: saved file)",
                        variable=self.buffer_var, command=self.compare).pack(side='left')
        ttk.Label(footer, style='Dim.TLabel',
                  text="  ·  Double-click any diff line to jump to Code").pack(side='left')
        self.diff_status = ttk.Label(footer, style='Dim.TLabel', anchor='e')
        self.diff_status.pack(side='right')

        self.diff_view = self._text_area(parent, state='disabled')
        self.diff_view.tag_configure('add', foreground=self.CLR_OK, background=self.CLR_DIFF_ADD_BG)
        self.diff_view.tag_configure('del', foreground=self.CLR_ERROR,
                                     background=self.CLR_DIFF_DEL_BG)
        self.diff_view.tag_configure('hunk', foreground=self.CLR_DIFF_HUNK,
                                     background=self.CLR_DIFF_HUNK_BG,
                                     font=self.FONT_MONO + ('bold',))
        self.diff_view.tag_configure('head', font=self.FONT_MONO + ('bold',),
                                     foreground=self.CLR_TEXT_DIM)
        self.diff_view.bind('<Double-1>', self._diff_double_click)

    def _build_run_tab(self, parent):
        bar = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 5))
        bar.pack(fill='x')
        self.run_btn = self._button(bar, "▶ Run Staged", self.run_staged, 'Run.TButton')
        self.check_btn = self._button(bar, "Dry-Run (--check)", self.dry_run)
        self.stop_btn = self._button(bar, "■ Stop", self.stop, 'Warn.TButton')
        self._button(bar, "Clear", self.clear_output)
        self._button(bar, "Copy Error", self.copy_error)
        self._button(bar, "Snapshot w/ Log", self.snapshot_dialog)
        self._button(bar, "Save Log...", self.save_log_dialog)
        self._button(bar, "Logs Folder", self.open_logs_folder)
        self.exit_label = tk.Label(bar, text="Not run yet", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                                   font=self.FONT_BOLD, padx=10, pady=3)
        self.exit_label.pack(side='right')

        self.run_label = ttk.Label(parent, style='Dim.TLabel', padding=(10, 0, 8, 3))
        self.run_label.pack(fill='x')

        footer = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 2, 8, 4))
        footer.pack(side='bottom', fill='x')
        self.timestamps_var = tk.BooleanVar(master=self.root, value=True)
        ttk.Checkbutton(footer, text="Line timestamps [HH:MM:SS.mmm]",
                        variable=self.timestamps_var).pack(side='left', padx=(0, 10))
        ttk.Label(footer, style='Dim.TLabel',
                  text="Every run is logged to pica/staging/_logs/  ·  Click highlighted tracebacks to jump to Code."
                  ).pack(side='left')

        self.output = self._text_area(parent, state='disabled')
        self.output.tag_configure('note', foreground=self.CLR_DIFF_HUNK, font=self.FONT_MONO + ('bold',))
        self.output.tag_configure('meta', foreground=self.CLR_TEXT_DIM)
        self.output.tag_configure('err', foreground=self.CLR_ERROR)
        self.output.tag_configure('tb_link', foreground=self.CLR_DIFF_HUNK, underline=True)
        self.output.tag_bind('tb_link', '<Button-1>', self._output_link_click)
        self.output.tag_bind('tb_link', '<Enter>', lambda _e: self.output.config(cursor='hand2'))
        self.output.tag_bind('tb_link', '<Leave>', lambda _e: self.output.config(cursor=''))

    def _build_history_tab(self, parent):
        bar = ttk.Frame(parent, style='Panel.TFrame', padding=(8, 5))
        bar.pack(fill='x')
        self._button(bar, "+ Save Snapshot", self.snapshot_dialog, 'Go.TButton')
        self.restore_snap_btn = self._button(bar, "Restore to Editor", self.restore_selected_snapshot)
        self._button(bar, "Export Context .zip...", self.export_zip_dialog)
        self._button(bar, "Export All Staging .zip...", lambda: self.export_zip_dialog(include_all=True))
        self.hist_view_var = tk.StringVar(master=self.root, value="Note & Diff vs Prev")
        view_cb = ttk.Combobox(
            bar, textvariable=self.hist_view_var, state='readonly', width=20, font=self.FONT_SMALL,
            values=("Note & Diff vs Prev", "Diff vs Reference", "Run Log", "Snapshot Code"))
        view_cb.pack(side='right', padx=(6, 0))
        view_cb.bind('<<ComboboxSelected>>', lambda _e: self._render_selected_snapshot())
        ttk.Label(bar, text="Show:").pack(side='right')

        split = tk.PanedWindow(parent, orient='vertical', bg=self.CLR_PANEL, sashwidth=6, bd=0)
        split.pack(fill='both', expand=True, padx=8, pady=(0, 6))

        top_box = tk.Frame(split, bg=self.CLR_BORDER, padx=1, pady=1)
        self.hist_tree = ttk.Treeview(
            top_box, columns=('ver', 'when', 'syn', 'exit', 'note'), show='headings',
            selectmode='browse', style='Modules.Treeview')
        self.hist_tree.heading('ver', text="Ver", anchor='w')
        self.hist_tree.heading('when', text="Timestamp", anchor='w')
        self.hist_tree.heading('syn', text="Syntax", anchor='w')
        self.hist_tree.heading('exit', text="Exit", anchor='w')
        self.hist_tree.heading('note', text="Iteration Note", anchor='w')
        self.hist_tree.column('ver', width=55, stretch=False)
        self.hist_tree.column('when', width=145, stretch=False)
        self.hist_tree.column('syn', width=70, stretch=False)
        self.hist_tree.column('exit', width=55, stretch=False)
        self.hist_tree.column('note', width=360, stretch=True)
        hbar = ttk.Scrollbar(top_box, orient='vertical', command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=hbar.set)
        hbar.pack(side='right', fill='y')
        self.hist_tree.pack(side='left', fill='both', expand=True)
        self.hist_tree.bind('<<TreeviewSelect>>', self._on_snapshot_selected)
        split.add(top_box, height=175, minsize=100)

        bot_frame = ttk.Frame(split, style='Panel.TFrame')
        self.hist_detail = self._text_area(bot_frame, state='disabled')
        self.hist_detail.tag_configure('add', foreground=self.CLR_OK, background=self.CLR_DIFF_ADD_BG)
        self.hist_detail.tag_configure('del', foreground=self.CLR_ERROR, background=self.CLR_DIFF_DEL_BG)
        self.hist_detail.tag_configure('hunk', foreground=self.CLR_DIFF_HUNK, background=self.CLR_DIFF_HUNK_BG,
                                       font=self.FONT_MONO + ('bold',))
        self.hist_detail.tag_configure('head', foreground=self.CLR_DIFF_HUNK, font=self.FONT_MONO + ('bold',))
        self.hist_highlighter = _ViewportSyntaxHighlighter(self.hist_detail, self._syntax_colors)
        split.add(bot_frame, minsize=140)

    def _bind_shortcuts(self):
        self.root.bind('<Control-f>', lambda _e: (self.toggle_find_bar(show=True), 'break')[1])
        self.root.bind('<Control-F>', lambda _e: (self.toggle_find_bar(show=True), 'break')[1])
        self.root.bind('<Control-g>', lambda _e: (self.focus_goto_line(), 'break')[1])
        self.root.bind('<Control-G>', lambda _e: (self.focus_goto_line(), 'break')[1])

    # ---------------------------------------------------------------- helpers
    def say(self, message, error=False):
        self.status.config(text=message, fg=self.CLR_ERROR if error else self.CLR_TEXT_DIM)

    def _fail(self, title, error):
        self.say(str(error).replace("\n", " "), error=True)
        messagebox.showerror(title, str(error), parent=self.root)

    def _meta(self):
        return self.modules.get(self.current)

    def _stock_path(self, meta=None):
        meta = meta or self._meta() or {}
        return self.stock.get(meta.get('based_on_key'))

    def _is_running(self, rel_path=None):
        run = self._run
        return bool(run and run['proc'].poll() is None
                    and (rel_path is None or run['rel_path'] == rel_path))

    def _blocked(self, action):
        if not self._is_running(self.current):
            return False
        messagebox.showwarning(
            "Module is running", f"Cannot {action} while this module is running.\n\n"
            "Close its window (or press Stop on the Run Output tab) first.", parent=self.root)
        return True

    def _copy(self, text, what):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.say(f"{what} copied to the clipboard.")

    def _jump_to_code_line(self, lineno):
        if lineno is None or lineno < 1:
            return
        self.tabs.select(self.code_tab)
        self.code.mark_set('insert', f'{lineno}.0')
        self.code.see(f'{lineno}.0')
        self.code.focus_set()
        self._highlight_current_line()
        self.gutter.schedule_redraw()
        self.highlighter.schedule(10)
        self._update_code_status()

    def _set_syntax_badge(self, state, detail="", line=None):
        """Update the visual syntax indicator pill in the Code tab toolbar.
        state: 'ok' | 'error' | 'unchecked' | 'modified'
        """
        self._last_syntax_line = line if state == 'error' else None
        if state == 'ok':
            self.syntax_pill.config(
                text="✓ Syntax OK", bg=self.CLR_OK_BG, fg=self.CLR_OK,
                highlightbackground=self.CLR_OK)
        elif state == 'error':
            where = f" (Ln {line})" if line else ""
            self.syntax_pill.config(
                text=f"✕ Syntax Error{where}", bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG,
                highlightbackground=self.CLR_ERROR)
        elif state == 'modified':
            self.syntax_pill.config(
                text="Syntax: modified", bg=self.CLR_WARN_BG, fg=self.CLR_WARN_FG)
        else:
            self.syntax_pill.config(
                text="Syntax: unchecked", bg=self.CLR_GUTTER, fg=self.CLR_TEXT_DIM)

    def _on_syntax_pill_click(self, _event=None):
        if self._last_syntax_line:
            self._jump_to_code_line(self._last_syntax_line)
        else:
            self.check_syntax()

    # ------------------------------------------------------- the staged list
    def refresh_list(self):
        """Read the staging folder again; the open file stays open."""
        self.modules = {m['rel_path']: m for m in sm.discover_modules()}
        self._fill_list()
        on = sum(m['override_active'] for m in self.modules.values())
        self._update_header_override_pill(on)
        self.list_count_lbl.config(text=f"Staged ({len(self.modules)})")
        problem = sm.read_manifest()[1]
        if problem:
            self.say(f"{problem}. No override is active; the next change writes a new manifest "
                     "and keeps the old one as manifest.json.damaged.", error=True)
        elif not self.modules:
            self.say("Ready: paste code straight into the editor, add notes, snapshot, or clone a stock module.")
        else:
            self.say(f"{len(self.modules)} staged module(s), {on} override(s) ON.")
        if self.current and self.current not in self.modules:
            if self._is_dirty():
                self.say(f"{self.current} is gone from the disk; Save writes it again.", error=True)
            else:
                self._show_module(None)
        else:
            self._show_metadata()
        self.refresh_history()

    def _update_header_override_pill(self, count):
        if count > 0:
            self.header_override_pill.config(
                text=f"{count} Override{'s' if count != 1 else ''} ON",
                bg=self.CLR_ACCENT, fg=self.CLR_TEXT_LIGHT)
        else:
            self.header_override_pill.config(
                text="0 overrides", bg=self.CLR_GUTTER, fg=self.CLR_TEXT_DIM)

    def _schedule_fill_list(self, *_):
        if self._filter_after is not None:
            try:
                self.root.after_cancel(self._filter_after)
            except tk.TclError:
                pass
        self._filter_after = self.root.after(60, self._fill_list)

    def _fill_list(self):
        self._filter_after = None
        words = self.filter_var.get().lower().split()
        self.tree.delete(*self.tree.get_children())
        for rel, meta in self.modules.items():
            text = " ".join((meta['display_name'], rel, meta['notes'],
                             meta['based_on_key'] or "")).lower()
            if not all(w in text for w in words):
                continue
            on = meta['override_active']
            self.tree.insert('', 'end', iid=rel, tags=('override',) if on else (),
                             values=self._row(rel, meta))
        if self.current and self.tree.exists(self.current):
            self.tree.selection_set(self.current)
            self.tree.see(self.current)

    @staticmethod
    def _row(rel, meta):
        badge = "[OVERRIDE] " if meta['override_active'] else ""
        return badge + meta['display_name'], rel

    def _tree_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row != self.current:
            self.tree.selection_set(row)
            self._list_selected()
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    def _list_selected(self, _event=None):
        chosen = self.tree.selection()
        if not chosen or chosen[0] == self.current:
            return
        if self._leave_current():
            self.open_module(chosen[0])
        elif self.current and self.tree.exists(self.current):
            self.tree.selection_set(self.current)

    def open_scratchpad(self):
        """Return to an empty, ready-to-paste scratchpad without selecting any module."""
        if not self._leave_current():
            return
        if self.tree.selection():
            self.tree.selection_remove(self.tree.selection())
        self._show_module(None, "")
        self.tabs.select(self.code_tab)
        self.code.focus_set()
        self.say("Quick Scratchpad ready: paste code directly, add notes, snapshot, or Save.")

    def _leave_current(self):
        self._save_names()
        if self.current:
            if not self._is_dirty():
                return True
            answer = messagebox.askyesnocancel(
                "Unsaved changes", f"Save the changes to {self.current}?", parent=self.root)
            if answer is None:
                return False
            return self.save() if answer else True
        if self.code_text().strip():
            answer = messagebox.askyesnocancel(
                "Unsaved scratchpad", "Save the code in the scratchpad to pica/staging before switching?",
                parent=self.root)
            if answer is None:
                return False
            return self.save() if answer else True
        return True

    def open_module(self, rel_path):
        """Load a staged file into the editor."""
        path = sm.staged_path(rel_path)
        try:
            text, self._format = sm.read_source(path)
            self._disk_hash = sm.file_sha256(path)
        except sm.StagingError as e:
            self._show_module(None)
            self._fail("Cannot open the file", e)
            return
        self._ext_banner_dismissed = None
        self._hide_ext_banner()
        self._show_module(rel_path, text)

    def _show_module(self, rel_path, text=""):
        self.current = rel_path
        if rel_path is None:
            self._format = sm.DEFAULT_FORMAT
            self._disk_hash = None
            self._hide_ext_banner()
        self.code.config(state='normal')
        self._set_code(text)
        self.code.edit_reset()
        self.code.edit_modified(False)
        if rel_path is not None and self.tree.exists(rel_path):
            self.tree.selection_set(rel_path)
            self.tree.see(rel_path)
        self._update_scratch_banner()
        self._show_metadata()
        self._update_code_status()
        self._highlight_current_line()
        self.gutter.schedule_redraw()
        self.highlighter.schedule(10)
        if text.strip():
            self._checked_text = text
            res = sm.check_syntax(text, rel_path or "<scratchpad>")
            self._set_syntax_badge('ok' if res.ok else 'error', res.describe(), res.line)
        else:
            self._checked_text = None
            self._set_syntax_badge('unchecked')
        self._default_compare()
        self.refresh_history()

    def _update_scratch_banner(self):
        if self.current is None:
            if not self.scratch_banner.winfo_ismapped():
                self.scratch_banner.pack(fill='x', padx=8, pady=(0, 4), before=self.code.master)
        else:
            if self.scratch_banner.winfo_ismapped():
                self.scratch_banner.pack_forget()

    def _show_metadata(self):
        meta = self._meta()
        if meta is not None:
            self.name_var.set(meta['display_name'])
            self.notes_var.set(meta['notes'])
        elif self.current is None:
            # Keep whatever scratchpad name/notes the user typed!
            pass
        else:
            self.name_var.set("")
            self.notes_var.set("")
        key = meta['based_on_key'] if meta else None
        self.target_box.show(key or (NO_TARGET if meta else ""))
        on = bool(meta and meta['override_active'])
        self.override_btn.config(text=f"Override: {'ON' if on else 'OFF'}",
                                 style='Go.TButton' if on else 'App.TButton',
                                 state='normal' if key else 'disabled')
        text, colour = {
            sm.STANDALONE: ("Standalone", self.CLR_TEXT_DIM),
            sm.UNCHANGED: ("Stock unchanged", self.CLR_OK),
            sm.UPDATED: ("Stock updated since the clone", self.CLR_ERROR),
            sm.UNKNOWN: ("Stock module not found", self.CLR_ERROR),
        }[sm.drift_status(meta, self._stock_path())] if meta else ("Quick Scratchpad", self.CLR_TEXT_DIM)
        self.drift_label.config(text=text, foreground=colour)

        has_file = self.current is not None
        has_text = bool(self.code_text())
        # Name & Notes stay ALWAYS enabled (even on Quick Scratchpad!) so users
        # can note what broke or what is being tested before saving.
        self.name_entry.config(state='normal')
        self.notes_entry.config(state='normal')
        for widget in (self.target_box, self.reload_btn, self.external_btn,
                       self.list_buttons["Delete"]):
            widget.config(state='normal' if has_file else 'disabled')
        self.paste_btn.config(state='normal')
        self.apply_diff_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        self.copy_all_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        self.syntax_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        self.save_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        self.snap_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        self.compare_btn.config(state='normal' if (has_file or has_text) else 'disabled')
        for widget in (self.own_stock_btn, self.reset_btn, self.stock_folder_btn):
            widget.config(state='normal' if self._stock_path() else 'disabled')
        self._update_run_buttons()

    # --------------------------------------------------------------- metadata
    def _save_names(self, _event=None):
        meta = self._meta()
        if meta is None:
            return
        name = self.name_var.get().strip() or os.path.basename(self.current)[:-3]
        notes = self.notes_var.get().strip()
        if (name, notes) == (meta['display_name'], meta['notes']):
            return
        try:
            sm.update_metadata(self.current, display_name=name, notes=notes)
        except sm.StagingError as e:
            self._fail("Not saved", e)
            return
        meta.update(display_name=name, notes=notes)
        if self.tree.exists(self.current):
            self.tree.item(self.current, values=self._row(self.current, meta))
        self.say("Name and notes saved.")

    def _target_picked(self, value):
        meta = self._meta()
        key = None if value == NO_TARGET else value
        if meta is None:
            return
        if key == meta['based_on_key']:
            if (sm.drift_status(meta, self._stock_path()) != sm.UPDATED
                    or not messagebox.askyesno(
                        "Stock module has changed",
                        f"'{key}' has changed since this copy was made.\n\nTake the current "
                        "stock file as the new base? Your staged code is not touched, but the "
                        "'Stock updated' notice goes away.", parent=self.root)):
                return
        if self._blocked("change the target"):
            self._show_metadata()
            return
        try:
            sm.set_target(self.current, key, self.stock.get(key))
        except sm.StagingError as e:
            self._fail("Target not changed", e)
        was_on = meta['override_active']
        self.refresh_list()
        self._default_compare()
        self.say("Target saved." + (" The override was switched OFF." if was_on else ""))

    def toggle_override(self):
        meta = self._meta()
        if meta is None or self._blocked("switch the override"):
            return
        turn_on = not meta['override_active']
        key = meta['based_on_key']
        if turn_on and self._is_dirty() and not messagebox.askokcancel(
                "Unsaved changes", "The launcher runs the saved file, without your unsaved "
                "changes.\n\nSwitch the override on anyway?", parent=self.root):
            return
        try:
            sm.set_override(self.current, turn_on)
        except sm.StagingError as e:
            self._fail("Override not changed", e)
            return
        self.refresh_list()
        self.say(f"Override ON: the launcher now runs {self.current} for '{key}'." if turn_on
                 else f"Override OFF: the launcher runs the stock '{key}' again.")

    # ------------------------------------------------------------ add, delete
    def _dialog(self, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=self.CLR_PANEL)
        win.transient(self.root)
        win.bind('<Escape>', lambda _e: win.destroy())
        body = ttk.Frame(win, style='Panel.TFrame', padding=14)
        body.pack(fill='both', expand=True)
        return win, body

    def clone_dialog(self):
        if not self._leave_current():
            return
        win, body = self._dialog("Clone a stock module")
        win.geometry("760x520")
        find, name = tk.StringVar(master=win), tk.StringVar(master=win)
        ttk.Label(body, text="Find:").pack(anchor='w')
        entry = ttk.Entry(body, textvariable=find, font=self.FONT_BASE)
        entry.pack(fill='x', pady=(2, 6))
        bottom = ttk.Frame(body, style='Panel.TFrame')
        bottom.pack(side='bottom', fill='x', pady=(8, 0))
        box = tk.Frame(body, bg=self.CLR_BORDER, padx=1, pady=1)
        box.pack(fill='both', expand=True)
        tree = ttk.Treeview(box, columns=('key', 'file'), show='headings', selectmode='browse',
                            style='Modules.Treeview')
        tree.heading('key', text="Stock module", anchor='w')
        tree.heading('file', text="File under pica/", anchor='w')
        tree.column('key', width=300)
        tree.column('file', width=400)
        bar = ttk.Scrollbar(box, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        tree.pack(side='left', fill='both', expand=True)
        ttk.Label(bottom, text="Save as pica/staging/").pack(side='left')
        ttk.Entry(bottom, textvariable=name, font=self.FONT_SMALL).pack(
            side='left', fill='x', expand=True, padx=(4, 10))
        folder = []

        def fill(*_):
            words = find.get().lower().split()
            tree.delete(*tree.get_children())
            for key in sorted(self.stock, key=str.lower):
                rel = os.path.relpath(self.stock[key], sm.PICA_DIR).replace(os.sep, '/')
                if all(w in f"{key} {rel}".lower() for w in words):
                    tree.insert('', 'end', iid=key, values=(key, rel))

        def chosen(_event=None):
            if tree.selection():
                rel = sm.free_rel_path(sm.clone_rel_path(self.stock[tree.selection()[0]]))
                folder[:] = rel.split('/')[:-1]
                name.set(rel)

        def clone(_event=None):
            if not tree.selection():
                messagebox.showinfo("Clone", "Choose a stock module first.", parent=win)
                return
            key = tree.selection()[0]
            parts = name.get().strip().replace('\\', '/').split('/')
            try:
                if parts[:-1] != folder:
                    raise sm.StagingError(
                        "Change the file name only. The folder keeps the clone at the depth of "
                        "its original, which its relative paths need.")
                rel = sm.clone_module(key, self.stock[key], filename=parts[-1])
            except sm.StagingError as e:
                messagebox.showerror("Not cloned", str(e), parent=win)
                return
            win.destroy()
            self._added(rel, f"Cloned '{key}' to {rel}. The override is OFF.")

        find.trace_add('write', fill)
        tree.bind('<<TreeviewSelect>>', chosen)
        tree.bind('<Double-1>', clone)
        self._button(bottom, "Clone", clone, 'Go.TButton', side='right', padx=0)
        fill()
        entry.focus_set()

    def new_dialog(self):
        if not self._leave_current():
            return
        win, body = self._dialog("New or imported module")
        name = tk.StringVar(master=win)
        ttk.Label(body, justify='left', text=(
            "File name in pica/staging. Logos resolve at any depth via pica.logo /\n"
            "_pica_logo_path(); add subfolders only if your script locates shared\n"
            "utilities (plotter, scanner) through '..', e.g. k2400/my_module.py.")).pack(anchor='w')
        entry = ttk.Entry(body, textvariable=name, font=self.FONT_BASE, width=56)
        entry.pack(fill='x', pady=8)
        bar = ttk.Frame(body, style='Panel.TFrame')
        bar.pack(fill='x')

        def finish(make, message):
            try:
                rel = make()
            except sm.StagingError as e:
                messagebox.showerror("Not added", str(e), parent=win)
                return
            win.destroy()
            self._added(rel, f"{message} {rel}.")

        def import_file():
            source = filedialog.askopenfilename(parent=win, title="Import a Python file",
                                                filetypes=self.PY_TYPES)
            if source:
                finish(lambda: sm.import_module(source, name.get().strip() or None), "Imported")

        self._button(bar, "Create New", lambda: finish(lambda: sm.create_module(name.get()),
                                                       "Created"), 'Go.TButton')
        self._button(bar, "Import a .py File...", import_file)
        self._button(bar, "Cancel", win.destroy, side='right', padx=0)
        entry.focus_set()

    def _added(self, rel_path, message):
        self.filter_var.set("")
        self.refresh_list()
        self.open_module(rel_path)
        self.tabs.select(self.code_tab)
        self.say(message)

    def delete_current(self):
        rel = self.current
        if not rel or self._blocked("delete the file"):
            return
        meta = self._meta() or {}
        extra = ("\n\nIts override is ON: the launcher goes back to the stock module."
                 if meta.get('override_active') else "")
        if not messagebox.askyesno(
                "Delete staged module", f"Delete pica/staging/{rel} from the disk?\n\nIt is not in "
                f"git, so it cannot be recovered.{extra}", icon='warning', default='no',
                parent=self.root):
            return
        try:
            sm.delete_module(rel)
        except sm.StagingError as e:
            self._fail("Not deleted", e)
            return
        self.name_var.set("")
        self.notes_var.set("")
        self._show_module(None)
        self.refresh_list()
        self.say(f"Deleted {rel}.")

    def open_folder(self):
        path = sm.staged_path(self.current) if self.current else None
        self._open_path(os.path.dirname(path) if path else sm.STAGING_DIR)

    def open_stock_folder(self):
        stock = self._stock_path()
        if not stock:
            self.say("No stock module linked — choose one in 'Stands in for' first.", error=True)
            return
        self._open_path(os.path.dirname(stock))

    def _open_path(self, path):
        try:
            os.makedirs(path, exist_ok=True)
            if platform.system() == "Windows":
                os.startfile(path)
            else:
                subprocess.Popen(["open" if platform.system() == "Darwin" else "xdg-open", path])
        except OSError as e:
            self._fail("Cannot open the folder", e)

    # ------------------------------------------------------------ the Code tab
    def code_text(self):
        return self.code.get('1.0', 'end-1c')

    def _set_code(self, text):
        self.code.delete('1.0', 'end')
        self.code.insert('1.0', text)
        self.code.mark_set('insert', '1.0')
        self.code.see('1.0')

    def _is_dirty(self):
        return bool(self.code.edit_modified() and (self.current is not None or self.code_text()))

    def _on_code_modified(self, _event=None):
        self._update_code_status()
        if self.code.edit_modified() and self.code_text() != self._checked_text:
            self._set_syntax_badge('modified')
        if self.current is None:
            self._show_metadata()
        self._schedule_code_visuals()

    def _schedule_code_visuals(self, _event=None):
        self._highlight_current_line()
        self.gutter.schedule_redraw()
        self.highlighter.schedule(45)
        if self._status_after is not None:
            try:
                self.root.after_cancel(self._status_after)
            except tk.TclError:
                pass
        self._status_after = self.root.after(40, self._update_code_status)

    def _highlight_current_line(self):
        try:
            self.code.tag_remove('current_line', '1.0', 'end')
            self.code.tag_add('current_line', 'insert linestart', 'insert lineend+1c')
        except tk.TclError:
            pass

    def _update_code_status(self, _event=None):
        self._status_after = None
        line, column = self.code.index('insert').split('.')
        total = self.code.index('end-1c').split('.')[0]
        if self.current is None:
            state_txt = "Scratchpad (unsaved)" if self.code_text() else "Scratchpad (empty)"
            self.code_status.config(
                text=f"Ln {line}/{total}, Col {int(column) + 1}  ·  {state_txt}",
                foreground=self.CLR_WARN_FG if self.code_text() else self.CLR_TEXT_DIM)
            return
        self.code_status.config(
            text=f"Ln {line}/{total}, Col {int(column) + 1}  ·  "
                 + ("Unsaved changes" if self._is_dirty() else "Saved"),
            foreground=self.CLR_ERROR if self._is_dirty() else self.CLR_TEXT_DIM)

    def _insert_spaces(self, _event):
        if self.code.tag_ranges('sel'):
            return None
        self.code.insert('insert', ' ' * 4)
        return 'break'

    def copy_all_code(self):
        """Copy the entire editor buffer to the clipboard with zero selection required."""
        text = self.code_text()
        if not text:
            self.say("Editor is empty — nothing to copy.", error=True)
            return
        self._copy(text, f"All code ({len(text.splitlines())} lines)")

    def _replace_editor_buffer(self, new_text):
        """Replace the editor text as one undoable Ctrl+Z step."""
        self.code.config(state='normal', autoseparators=False)
        self.code.edit_separator()
        self._set_code(new_text.replace('\r\n', '\n').replace('\r', '\n'))
        self.code.edit_separator()
        self.code.config(autoseparators=True)
        self.code.edit_modified(True)
        self._update_code_status()
        if self.current is None:
            self._show_metadata()
        self.gutter.schedule_redraw()
        self.highlighter.schedule(10)

    def paste_replace(self):
        """Replace the whole editor buffer from the clipboard (no text or module
        selection required; Ctrl+Z undoes it in one step)."""
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        if not text.strip():
            self.say("The clipboard holds no text.", error=True)
            return
        self.tabs.select(self.code_tab)
        self._replace_editor_buffer(text)
        self.check_syntax()

    def apply_diff_text(self, diff_text):
        """Apply unified diff text directly onto the current editor buffer (1 undo step)."""
        try:
            patched, stats = sm.apply_unified_diff(self.code_text(), diff_text)
        except sm.StagingError as e:
            self._fail("Could not apply diff", e)
            return False
        self.tabs.select(self.code_tab)
        self._replace_editor_buffer(patched)
        ok = self.check_syntax()
        summary = f"Applied {stats['hunks']} hunk(s) (+{stats['added']} / -{stats['removed']} lines)."
        if not ok:
            summary += f" Syntax error: {self.status.cget('text')}"
        self.say(summary, error=not ok)
        return True

    def apply_diff_dialog(self):
        """Paste a unified diff or load a .patch file and apply it to the editor."""
        win, body = self._dialog("Apply Unified Diff to Editor")
        win.geometry("760x500")
        ttk.Label(
            body,
            text="Paste a unified diff (@@ -a,b +c,d @@) or load a .patch file. "
                 "Applied in one undoable step (Ctrl+Z reverts it)."
        ).pack(anchor='w', pady=(0, 6))

        top_bar = ttk.Frame(body, style='Panel.TFrame')
        top_bar.pack(fill='x', pady=(0, 4))
        preview_lbl = ttk.Label(top_bar, text="Paste or load a diff to preview", style='Dim.TLabel')
        preview_lbl.pack(side='right')

        txt = self._text_area(body)

        def update_preview(_e=None):
            raw = txt.get('1.0', 'end-1c')
            if not raw.strip():
                preview_lbl.config(text="Paste or load a diff to preview", foreground=self.CLR_TEXT_DIM)
                return
            try:
                hunks = sm.parse_unified_diff(raw)
                adds = sum(1 for h in hunks for k, _ in h['lines'] if k == '+')
                dels = sum(1 for h in hunks for k, _ in h['lines'] if k == '-')
                preview_lbl.config(
                    text=f"✓ {len(hunks)} hunk(s)  +{adds} / -{dels} lines",
                    foreground=self.CLR_OK)
            except sm.StagingError as e:
                preview_lbl.config(text=str(e)[:70], foreground=self.CLR_ERROR)

        def paste_clip():
            try:
                clip = self.root.clipboard_get()
            except tk.TclError:
                clip = ""
            if clip:
                txt.delete('1.0', 'end')
                txt.insert('1.0', clip)
                update_preview()

        def load_file():
            path = filedialog.askopenfilename(parent=win, title="Load .patch / .diff file",
                                              filetypes=self.PATCH_TYPES)
            if path:
                try:
                    content, _fmt = sm.read_source(path)
                except sm.StagingError as e:
                    messagebox.showerror("Cannot read patch", str(e), parent=win)
                    return
                txt.delete('1.0', 'end')
                txt.insert('1.0', content)
                update_preview()

        def do_apply():
            raw = txt.get('1.0', 'end-1c')
            if self.apply_diff_text(raw):
                win.destroy()

        self._button(top_bar, "Paste from Clipboard", paste_clip)
        self._button(top_bar, "Load .patch File...", load_file)
        txt.bind('<KeyRelease>', update_preview)

        bot = ttk.Frame(body, style='Panel.TFrame')
        bot.pack(fill='x', pady=(6, 0))
        self._button(bot, "Apply to Editor", do_apply, 'Go.TButton', side='right', padx=0)
        self._button(bot, "Cancel", win.destroy, side='right', padx=(0, 6))
        txt.focus_set()

    def check_syntax(self):
        """Compile the editor text with Python's built-in compiler (never executes)
        and update the visual Syntax pill; nothing is run or saved."""
        text = self.code_text()
        if self.current is None and not text:
            self._set_syntax_badge('unchecked')
            self.say("Paste or type code first to check syntax.", error=True)
            return False
        self.code.tag_remove('error', '1.0', 'end')
        self._checked_text = text
        result = sm.check_syntax(text, self.current or "<scratchpad>")
        if result.ok:
            stats = sm.syntax_stats(text, self.current or "<scratchpad>")
            self._set_syntax_badge('ok', result.describe())
            self.say(
                f"Python syntax OK — compiled {stats['lines']} line(s) "
                f"({stats['functions']} def, {stats['classes']} class, 0 errors)."
            )
        else:
            self._set_syntax_badge('error', result.describe(), result.line)
            self.say(f"Python syntax error at {result.describe()}", error=True)
            if result.line:
                self.code.tag_add('error', f'{result.line}.0', f'{result.line}.0 lineend +1c')
                self.code.mark_set('insert', f'{result.line}.{max((result.col or 1) - 1, 0)}')
                self.code.see('insert')
                self._highlight_current_line()
                self.gutter.schedule_redraw()
                self._update_code_status()
        return result.ok

    def _save_key(self, _event):
        self.save()
        return 'break'

    def _prompt_scratch_filename(self):
        suggested = sm.free_rel_path("scratch_module.py")
        chosen = simpledialog.askstring(
            "Save staged module",
            "File name under pica/staging/\n"
            "(use subfolder depth if needed, e.g. k2400/my_fix.py):",
            initialvalue=suggested,
            parent=self.root,
        )
        if not chosen or not chosen.strip():
            return None
        try:
            return sm.clean_rel_path(chosen)
        except sm.StagingError as e:
            self._fail("Not saved", e)
            return None

    def save(self):
        """Write the editor text to the staged file. Never runs it."""
        if self.current is None:
            text = self.code_text()
            if not text.strip():
                self.say("Nothing to save yet: paste or type code first.", error=True)
                return False
            rel = self._prompt_scratch_filename()
            if not rel:
                return False
            scratch_name = self.name_var.get().strip()
            scratch_notes = self.notes_var.get().strip()
            try:
                rel = sm.create_module(rel, text)
                if scratch_name or scratch_notes:
                    sm.update_metadata(
                        rel,
                        display_name=scratch_name or os.path.basename(rel)[:-3],
                        notes=scratch_notes,
                    )
            except sm.StagingError as e:
                self._fail("Not saved", e)
                return False
            self.filter_var.set("")
            self.refresh_list()
            self.open_module(rel)
            problem = None if self.check_syntax() else self.status.cget('text')
            self.say(f"Saved new staged module {rel}, with a syntax error at {problem}" if problem
                     else f"Saved new staged module {rel}. Syntax OK.", error=bool(problem))
            return True

        if self._blocked("save"):
            return False
        path = sm.staged_path(self.current)
        try:
            if (os.path.exists(path) and sm.file_sha256(path) != self._disk_hash
                    and not messagebox.askyesno(
                        "File changed on disk", f"{self.current} was changed by another program "
                        "since it was opened here.\n\nOverwrite it with the text in this editor?",
                        icon='warning', default='no', parent=self.root)):
                return False
            sm.write_source(path, self.code_text(), self._format)
            self._disk_hash = sm.file_sha256(path)
        except sm.StagingError as e:
            self._fail("Not saved", e)
            return False
        self._hide_ext_banner()
        self.code.edit_modified(False)
        self._update_code_status()
        override = (self._meta() or {}).get('override_active')
        problem = None if self.check_syntax() else self.status.cget('text')
        try:
            if problem and override:
                sm.set_override(self.current, False)
            else:
                sm.update_metadata(self.current)
        except sm.StagingError as e:
            self._fail("Settings not saved", e)
            return True
        self.refresh_list()
        if problem and override:
            messagebox.showwarning(
                "Override switched off", f"The file was saved, but it has a syntax error:\n\n"
                f"{problem}\n\nIts override is now OFF, so the launcher runs the stock module.",
                parent=self.root)
        self.say(f"Saved {self.current}, with a syntax error at {problem}" if problem
                 else f"Saved {self.current}. Syntax OK.", error=bool(problem))
        return True

    def reload(self):
        if not self.current:
            return
        if self._is_dirty() and not messagebox.askyesno(
                "Reload from Disk", "Discard the unsaved changes and load the saved file?",
                icon='warning', default='no', parent=self.root):
            return
        rel = self.current
        self._hide_ext_banner()
        self.refresh_list()
        self.open_module(rel)
        if self.current == rel:
            self.say(f"Reloaded {rel}.")

    def _on_focus_in(self, event):
        if event.widget is not self.root or not self.current or not self._disk_hash:
            return
        path = sm.staged_path(self.current)
        if not path or not os.path.isfile(path):
            return
        try:
            current_hash = sm.file_sha256(path)
        except sm.StagingError:
            return
        if current_hash != self._disk_hash and current_hash != self._ext_banner_dismissed:
            if not self.ext_banner.winfo_ismapped():
                self.ext_banner.pack(fill='x', padx=8, pady=(0, 4), before=self.code.master)
        elif current_hash == self._disk_hash:
            self._hide_ext_banner()

    def _dismiss_ext_banner(self):
        path = sm.staged_path(self.current) if self.current else None
        if path and os.path.isfile(path):
            try:
                self._ext_banner_dismissed = sm.file_sha256(path)
            except sm.StagingError:
                pass
        self._hide_ext_banner()

    def _hide_ext_banner(self):
        if self.ext_banner.winfo_ismapped():
            self.ext_banner.pack_forget()

    def open_external(self):
        if not self.current:
            return
        path = sm.staged_path(self.current)
        code = shutil.which('code')
        try:
            if code:
                subprocess.Popen([code, path],
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            elif platform.system() == "Windows":
                try:
                    os.startfile(path, 'edit')
                except OSError:
                    subprocess.Popen(['notepad.exe', path])
            elif platform.system() == "Darwin":
                subprocess.Popen(['open', '-t', path])
            else:
                subprocess.Popen(['xdg-open', path])
        except OSError as e:
            self._fail("Cannot open an editor", e)
            return
        self.say("Opened in an external editor. Changes are detected automatically when you return.")

    # ------------------------------------------------------ Find / Replace / Go
    def toggle_find_bar(self, show=None):
        visible = self.find_bar.winfo_ismapped()
        want = (not visible) if show is None else bool(show)
        if want:
            self.tabs.select(self.code_tab)
            if not visible:
                self.find_bar.pack(fill='x', padx=8, pady=(0, 4), before=self.code.master)
            try:
                selected = self.code.get('sel.first', 'sel.last')
                if selected and '\n' not in selected and len(selected) <= 80:
                    self.find_var.set(selected)
            except tk.TclError:
                pass
            self.find_entry.focus_set()
            self.find_entry.select_range(0, 'end')
            self._run_find()
        else:
            self.hide_find_bar()

    def hide_find_bar(self):
        if self.find_bar.winfo_ismapped():
            self.find_bar.pack_forget()
        self.code.tag_remove('find_match', '1.0', 'end')
        self.code.tag_remove('find_active', '1.0', 'end')
        self._find_matches = []
        self._find_pos = -1
        self.code.focus_set()

    def focus_goto_line(self):
        self.toggle_find_bar(show=True)
        self.goto_entry.focus_set()
        self.goto_entry.select_range(0, 'end')

    def _goto_line_event(self, _event=None):
        raw = self.goto_var.get().strip()
        try:
            lineno = int(raw)
        except ValueError:
            self.say(f"'{raw}' is not a line number.", error=True)
            return 'break'
        total = int(self.code.index('end-1c').split('.')[0])
        lineno = max(1, min(lineno, total))
        self._jump_to_code_line(lineno)
        self.say(f"Jumped to line {lineno}.")
        return 'break'

    def _run_find(self):
        self.code.tag_remove('find_match', '1.0', 'end')
        self.code.tag_remove('find_active', '1.0', 'end')
        self._find_matches = []
        self._find_pos = -1
        needle = self.find_var.get()
        if not needle:
            self.find_count_lbl.config(text="")
            return
        nocase = not self.case_var.get()
        idx = '1.0'
        count_var = tk.IntVar(master=self.root)
        while len(self._find_matches) < 5000:
            pos = self.code.search(needle, idx, stopindex='end', nocase=nocase, count=count_var)
            if not pos or count_var.get() <= 0:
                break
            end = f'{pos}+{count_var.get()}c'
            self._find_matches.append((pos, end))
            self.code.tag_add('find_match', pos, end)
            idx = end
        if not self._find_matches:
            self.find_count_lbl.config(text="0 found")
            return
        self._find_pos = 0
        self._show_active_match()

    def _show_active_match(self):
        self.code.tag_remove('find_active', '1.0', 'end')
        if not self._find_matches or self._find_pos < 0:
            return
        start, end = self._find_matches[self._find_pos]
        self.code.tag_add('find_active', start, end)
        self.code.mark_set('insert', start)
        self.code.see(start)
        self._highlight_current_line()
        self.gutter.schedule_redraw()
        self.highlighter.schedule(25)
        self.find_count_lbl.config(text=f"{self._find_pos + 1}/{len(self._find_matches)}")

    def find_step(self, delta):
        if not self._find_matches:
            self._run_find()
            return
        self._find_pos = (self._find_pos + delta) % len(self._find_matches)
        self._show_active_match()

    def replace_one(self):
        if not self._find_matches or self._find_pos < 0:
            return
        start, end = self._find_matches[self._find_pos]
        replacement = self.replace_var.get()
        self.code.delete(start, end)
        self.code.insert(start, replacement)
        self._run_find()

    def replace_all(self):
        needle = self.find_var.get()
        if not needle or not self._find_matches:
            return
        replacement = self.replace_var.get()
        count = len(self._find_matches)
        self.code.config(autoseparators=False)
        self.code.edit_separator()
        for start, end in reversed(self._find_matches):
            self.code.delete(start, end)
            self.code.insert(start, replacement)
        self.code.edit_separator()
        self.code.config(autoseparators=True)
        self._run_find()
        self.say(f"Replaced {count} occurrence(s).")

    # ------------------------------------------------------------ the Diff tab
    def _tab_changed(self, _event=None):
        sel = self.tabs.select()
        if sel == str(self.diff_tab):
            if self.current or (self.code_text() and self.compare_var.get().strip()):
                self.compare()
        elif sel == str(self.history_tab):
            self.refresh_history()

    def _default_compare(self):
        self._diff_job += 1
        meta = self._meta() or {}
        if self.current is not None:
            self._set_compare(meta.get('diff_target_path') or self._stock_path() or "")
        self._show_diff("", "")
        self._tab_changed()

    def _set_compare(self, path):
        self.compare_var.set(path)
        same = [k for k, p in self.stock.items()
                if path and os.path.normcase(p) == os.path.normcase(path)]
        self.compare_box.show(same[0] if same else "")

    def _compare_stock_picked(self, key):
        self._set_compare(self.stock[key])
        self.compare()

    def _compare_own_stock(self):
        self._set_compare(self._stock_path() or "")
        self.compare()

    def _browse_compare(self):
        now = self.compare_var.get().strip()
        path = filedialog.askopenfilename(
            parent=self.root, title="Compare with", filetypes=self.PY_TYPES,
            initialdir=os.path.dirname(now) if os.path.isabs(now) else sm.PICA_DIR)
        if path:
            self._set_compare(os.path.normpath(path))
            self.compare()

    def compare(self):
        if not self.current and not self.code_text():
            return
        self._diff_job += 1
        try:
            path = sm.resolve_compare_path(self.compare_var.get())
            use_buffer = self.buffer_var.get() or self.current is None
            text = (self.code_text() if use_buffer
                    else sm.read_source(sm.staged_path(self.current))[0])
        except sm.StagingError as e:
            self._show_diff("", str(e).replace("\n", " "))
            return
        self._set_compare(path)
        label = ("b/pica/staging/" + self.current) if self.current else "b/scratchpad"
        self.diff_status.config(text="Comparing...")
        threading.Thread(target=self._diff_worker, args=(self._diff_job, text, label, path),
                         daemon=True).start()
        self.root.after(30, self._poll_diff, self._diff_job)

    def _diff_worker(self, job, text, label, path):
        try:
            result = (job, sm.compute_unified_diff(text, label, path), None)
        except Exception as e:
            result = (job, "", str(e))
        self._diff_results.put(result + (path,))

    def _poll_diff(self, job):
        if job != self._diff_job:
            return
        try:
            done, diff, error, path = self._diff_results.get_nowait()
        except queue.Empty:
            self.root.after(50, self._poll_diff, job)
            return
        if done != job:
            self._poll_diff(job)
            return
        if error:
            self._show_diff("", error.replace("\n", " "))
            return
        lines = diff.split("\n")[2:]
        added = sum(x.startswith('+') for x in lines)
        removed = sum(x.startswith('-') for x in lines)
        hunks = sum(x.startswith('@@') for x in lines)
        if diff:
            status = f"+{added}  -{removed} lines  ({hunks} hunk{'s' if hunks != 1 else ''})"
        else:
            status = f"Identical to {os.path.basename(path)}"
        self._show_diff(diff, status)
        if self.current:
            self._remember_compare(path)

    def _remember_compare(self, path):
        meta = self._meta()
        own = self._stock_path()
        if meta is None:
            return
        keep = None if own and os.path.normcase(own) == os.path.normcase(path) else path
        if keep != meta['diff_target_path']:
            try:
                sm.update_metadata(self.current, diff_target_path=keep)
                meta['diff_target_path'] = keep
            except sm.StagingError as e:
                self.say(str(e).replace("\n", " "), error=True)

    def _show_diff(self, diff, status):
        self._diff_text = diff
        self._diff_hunks = []
        self._diff_hunk_pos = -1
        raw_lines = diff.split('\n')[:-1] if diff else []
        truncated = len(raw_lines) > MAX_DIFF_DISPLAY_LINES
        show_lines = raw_lines[:MAX_DIFF_DISPLAY_LINES]
        pieces = []
        for i, line in enumerate(show_lines):
            if line.startswith('@@'):
                self._diff_hunks.append(i + 1)
                tag = 'hunk'
            elif i < 2:
                tag = 'head'
            elif line.startswith('+'):
                tag = 'add'
            elif line.startswith('-'):
                tag = 'del'
            else:
                tag = ''
            pieces += [line + '\n', tag]
        if truncated:
            omitted = len(raw_lines) - MAX_DIFF_DISPLAY_LINES
            pieces += [
                f"\n... {omitted} more diff line(s) omitted from display. "
                "Copy Diff and Export .patch still use the full diff.\n",
                'head',
            ]
        self.diff_view.config(state='normal')
        self.diff_view.delete('1.0', 'end')
        if pieces:
            self.diff_view.insert('1.0', *pieces)
        self.diff_view.config(state='disabled')
        self.diff_status.config(text=status)
        has_diff = bool(diff)
        has_hunks = bool(self._diff_hunks)
        for button in (self.copy_diff_btn, self.export_btn):
            button.config(state='normal' if has_diff else 'disabled')
        for button in (self.prev_hunk_btn, self.next_hunk_btn):
            button.config(state='normal' if has_hunks else 'disabled')

    def step_hunk(self, delta):
        if not self._diff_hunks:
            return
        if self._diff_hunk_pos < 0:
            self._diff_hunk_pos = 0 if delta >= 0 else len(self._diff_hunks) - 1
        else:
            self._diff_hunk_pos = (self._diff_hunk_pos + delta) % len(self._diff_hunks)
        ln = self._diff_hunks[self._diff_hunk_pos]
        self.diff_view.see(f'{ln}.0')
        self.say(f"Diff change {self._diff_hunk_pos + 1} of {len(self._diff_hunks)} (diff line {ln}).")

    def _diff_double_click(self, _event=None):
        if not self._diff_text:
            return
        try:
            display_ln = int(self.diff_view.index('current').split('.')[0])
        except (tk.TclError, ValueError):
            return
        staged_ln = diff_line_to_staged_lineno(self._diff_text, display_ln)
        if staged_ln:
            self._jump_to_code_line(staged_ln)
            self.say(f"Jumped to line {staged_ln} in Code.")

    def copy_diff(self):
        if self._diff_text:
            self._copy(self._diff_text, "Diff")

    def export_patch(self):
        if not self._diff_text:
            return
        default_name = (os.path.basename(self.current)[:-3] if self.current else "scratch") + ".patch"
        target = filedialog.asksaveasfilename(
            parent=self.root, title="Export as .patch", defaultextension=".patch",
            initialfile=default_name,
            filetypes=[("Patch files", "*.patch *.diff"), ("All files", "*.*")])
        if not target:
            return
        path = sm.resolve_compare_path(self.compare_var.get())
        old, _new, rest = self._diff_text.split("\n", 2)
        text = f"{old}\n+++ {sm.patch_label(path, 'b')}\n{rest}"
        try:
            with open(target, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)
        except OSError as e:
            self._fail("Not exported", e)
            return
        self.say(f"Patch written to {target}")

    def reset_to_stock(self):
        stock = self._stock_path()
        if not stock or self._blocked("reset the file"):
            return
        if not messagebox.askyesno(
                "Reset to Stock", f"Replace pica/staging/{self.current} with the current stock "
                "module?\n\nAll your changes to this file are lost. Export a .patch first if you "
                "may want them again.", icon='warning', default='no', parent=self.root):
            return
        rel = self.current
        try:
            sm.reset_to_stock(rel, stock)
        except sm.StagingError as e:
            self._fail("Not reset", e)
            return
        self.refresh_list()
        self.open_module(rel)
        self.say(f"{rel} is identical to the stock module again.")

    # ------------------------------------------------------ History & Zip bundle
    def refresh_history(self):
        self._snapshots = sm.list_snapshots(self.current)
        self.tabs.tab(self.history_tab, text=f"  History ({len(self._snapshots)})  ")
        self.hist_tree.delete(*self.hist_tree.get_children())
        for s in self._snapshots:
            syn_lbl = "OK" if s.get("syntax_ok") else "ERR"
            ex_lbl = "-" if s.get("exit_code") is None else str(s["exit_code"])
            note_one = (s.get("note") or "").replace("\n", " ")
            self.hist_tree.insert(
                '', 'end', iid=s["dir_name"],
                values=(s.get("label", s["dir_name"]), (s.get("timestamp") or "")[:19].replace("T", " "),
                        syn_lbl, ex_lbl, note_one))
        self._selected_snap = None
        if self._snapshots:
            latest = self._snapshots[-1]["dir_name"]
            self.hist_tree.selection_set(latest)
            self._load_snapshot_detail(latest)
        else:
            self._set_hist_detail(
                "No snapshots saved yet for this module.\n\n"
                "Click '+ Save Snapshot' to record this iteration's code, note, incremental diff, "
                "reference diff, and latest run output under pica/staging/_history/.\n"
                "Use 'Export Context .zip...' to package all iterations into one portable archive.")
            self.restore_snap_btn.config(state='disabled')

    def save_snapshot_now(self, note=None):
        """Record a numbered snapshot (v1, v2, ...) of the current buffer + note + log."""
        text = self.code_text()
        if not text.strip():
            self.say("Editor is empty — paste or open code before saving a snapshot.", error=True)
            return None
        note_text = self.notes_var.get().strip() if note is None else str(note).strip()
        cmp_path = self.compare_var.get().strip() or self._stock_path()
        run = self._last_run
        same_run = bool(run and run.get('rel_path') == self.current)
        log_txt = "".join(self._output) if same_run else ""
        ex_code = run['exit_code'] if same_run else None
        meta = self._meta() or {}
        try:
            snap = sm.save_snapshot(
                self.current, text, note=note_text, compare_path=cmp_path,
                run_output=log_txt, exit_code=ex_code,
                based_on_key=meta.get('based_on_key'))
        except sm.StagingError as e:
            self._fail("Snapshot not saved", e)
            return None
        self.refresh_history()
        self.say(f"Saved snapshot {snap['label']} ({snap['dir_name']}) under pica/staging/_history/.")
        return snap

    def snapshot_dialog(self):
        """Ask for an iteration note (pre-filled from Notes) and save a snapshot."""
        if not self.code_text().strip():
            self.say("Editor is empty — paste or open code before saving a snapshot.", error=True)
            return
        next_ver = (max((int(s.get("version") or 0) for s in self._snapshots), default=0) + 1)
        note = simpledialog.askstring(
            f"Save Iteration Snapshot (v{next_ver})",
            "Note for this iteration (what changed, what broke, observations):",
            initialvalue=self.notes_var.get().strip(),
            parent=self.root,
        )
        if note is None:
            return
        if note.strip():
            self.notes_var.set(note.strip())
            self._save_names()
        self.save_snapshot_now(note=note)

    def _on_snapshot_selected(self, _event=None):
        sel = self.hist_tree.selection()
        if sel:
            self._load_snapshot_detail(sel[0])

    def _load_snapshot_detail(self, dir_name):
        try:
            self._selected_snap = sm.read_snapshot(self.current, dir_name)
        except sm.StagingError as e:
            self._selected_snap = None
            self._set_hist_detail(str(e))
            self.restore_snap_btn.config(state='disabled')
            return
        self.restore_snap_btn.config(state='normal')
        self._render_selected_snapshot()

    def _render_selected_snapshot(self):
        snap = self._selected_snap
        if not snap:
            return
        mode = self.hist_view_var.get()
        meta = snap["meta"]
        if mode == "Note & Diff vs Prev":
            hdr = (
                f"Version: {meta.get('label', meta.get('dir_name'))}  |  "
                f"Saved: {(meta.get('timestamp') or '')[:19]}  |  "
                f"Syntax: {meta.get('syntax_detail')}  |  "
                f"Exit: {'-' if meta.get('exit_code') is None else meta.get('exit_code')}\n"
                f"Note: {snap['note'].strip() or '(no note)'}\n"
                + "-" * 72 + "\n"
            )
            body = snap["diff_vs_prev"] or "(First snapshot, or code identical to previous version.)\n"
            self._set_hist_detail(hdr + body, color_diff=bool(snap["diff_vs_prev"]))
        elif mode == "Diff vs Reference":
            body = snap["diff_vs_ref"] or "(No reference diff recorded for this snapshot.)\n"
            self._set_hist_detail(body, color_diff=bool(snap["diff_vs_ref"]))
        elif mode == "Run Log":
            body = snap["run_output"] or "(No run output / error log was captured with this snapshot.)\n"
            self._set_hist_detail(body, color_diff=False)
        else:
            self._set_hist_detail(snap["code"], color_diff=False, highlight_py=True)

    def _set_hist_detail(self, text, color_diff=False, highlight_py=False):
        self.hist_detail.config(state='normal')
        self.hist_detail.delete('1.0', 'end')
        if color_diff:
            pieces = []
            for line in text.splitlines(keepends=True):
                if line.startswith('@@'):
                    tag = 'hunk'
                elif line.startswith(('+++', '---', 'Version:', 'Note:')):
                    tag = 'head'
                elif line.startswith('+'):
                    tag = 'add'
                elif line.startswith('-'):
                    tag = 'del'
                else:
                    tag = ''
                pieces += [line, tag]
            if pieces:
                self.hist_detail.insert('1.0', *pieces)
        else:
            self.hist_detail.insert('1.0', text)
            if highlight_py:
                total = min(int(self.hist_detail.index('end-1c').split('.')[0]), 250)
                self.hist_highlighter.highlight_range(1, total)
        self.hist_detail.config(state='disabled')

    def restore_selected_snapshot(self):
        snap = self._selected_snap
        if not snap:
            return
        lbl = snap["meta"].get("label", snap["meta"].get("dir_name"))
        self.tabs.select(self.code_tab)
        self._replace_editor_buffer(snap["code"])
        if snap["note"].strip():
            self.notes_var.set(snap["note"].strip())
        self.check_syntax()
        self.say(f"Restored {lbl} into editor (Ctrl+Z undoes; Save to write to disk).")

    def export_zip_dialog(self, include_all=False):
        stem = "pica_staging_all" if include_all else (
            os.path.basename(self.current)[:-3] if self.current else "scratchpad"
        )
        default_name = f"{stem}_context.zip"
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="Export Reproducible Context Bundle (.zip)",
            defaultextension=".zip",
            initialfile=default_name,
            filetypes=[("Zip archives", "*.zip"), ("All files", "*.*")],
        )
        if not target:
            return
        self.export_context_zip_to(target, include_all=include_all)

    def export_context_zip_to(self, target_path, include_all=False):
        cmp_path = self.compare_var.get().strip() or self._stock_path()
        run = self._last_run
        same_run = bool(run and run.get('rel_path') == self.current)
        log_txt = "".join(self._output) if same_run else ""
        ex_code = run['exit_code'] if same_run else None
        try:
            out_zip, summary = sm.export_context_zip(
                target_path, rel_path=self.current, current_code=self.code_text(),
                current_note=self.notes_var.get().strip(), compare_path=cmp_path,
                run_output=log_txt, exit_code=ex_code, include_all=include_all)
        except sm.StagingError as e:
            self._fail("Zip export failed", e)
            return None
        n_mods = len(summary["modules"])
        n_snaps = sum(len(m["snapshots"]) for m in summary["modules"])
        self.say(f"Exported context bundle ({n_mods} module(s), {n_snaps} snapshot(s)) to {out_zip}")
        return out_zip

    # ------------------------------------------------------ the Run Output tab
    def _update_run_buttons(self):
        busy = self._run is not None
        ready = bool(self._meta()) and not busy
        scratch_ready = (self.current is None and bool(self.code_text().strip()) and not busy)
        ccr = ready and sm.is_ccr_module(self.current, self._stock_path())
        for btn in (self.run_btn, self.header_run_btn):
            btn.config(state='normal' if (ready or scratch_ready) else 'disabled')
        self.check_btn.config(state='normal' if ccr else 'disabled')
        for btn in (self.stop_btn, self.header_stop_btn):
            btn.config(state='normal' if busy else 'disabled')

    def run_staged(self):
        if self.current is None and self.code_text().strip():
            if not self.save():
                return
        self._start("Run")

    def dry_run(self):
        self._start("Dry-Run (--check)")

    def _start(self, action):
        meta = self._meta()
        if meta is None or self._run is not None:
            return
        if getattr(sys, 'frozen', False):
            self._fail("Cannot run", "Running a module needs a Python install of PICA.")
            return
        if self._is_dirty() and not messagebox.askokcancel(
                "Unsaved changes", "The saved file is run, without your unsaved changes.\n\n"
                "Run it anyway?", parent=self.root):
            return
        path = sm.staged_path(self.current)
        check = action != "Run"
        cmd = sm.check_command(path) if check else sm.run_command(path)
        cwd = os.path.dirname(path)
        env = sm.run_environment(badge=not check)
        self.clear_output()
        self.tabs.select(self.run_tab)
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as e:
            self._fail("Cannot run", e)
            return
        if not check:
            from pica.spawn_target import allow_foreground
            allow_foreground(proc.pid)
        lines = queue.Queue()
        reader = threading.Thread(target=self._read_output, args=(proc.stdout, lines), daemon=True)
        reader.start()
        self._run = self._last_run = {
            'rel_path': self.current, 'meta': dict(meta), 'action': action, 'proc': proc,
            'lines': lines, 'reader': reader, 'started': time.monotonic(),
            'started_wall': time.strftime('%Y-%m-%d %H:%M:%S'),
            'ended': None, 'exit_code': None, 'stopped': False,
            'out_lines': 0, 'err_lines': 0, 'log_path': None}
        self._append(self._forensic_start_header(self._run, path, cwd, cmd, env), 'meta')
        sm.append_audit_log("RUN_START", f"{action} {self.current} pid={proc.pid}")
        self.run_label.config(text=f"{action}: pica/staging/{self.current}  (PID {proc.pid})")
        self._badge("Running", self.CLR_DIFF_HUNK)
        self._update_run_buttons()
        self.root.after(POLL_MS, self._poll_run)

    def _forensic_start_header(self, run, path, cwd, cmd, env):
        try:
            from pica import __version__ as pica_ver
        except ImportError:
            pica_ver = "unknown"
        try:
            sha = sm.file_sha256(path)[:16]
            n_lines = len(sm.read_source(path)[0].splitlines())
        except sm.StagingError:
            sha, n_lines = "unavailable", 0
        meta = run['meta']
        stock = self._stock_path(meta)
        drift = sm.drift_status(meta, stock)
        env_flags = [f"{k}={env[k]}" for k in ("PICA_STAGED_BADGE", "PYTHONIOENCODING") if k in env]
        hdr = [
            "==================== RUN START ====================",
            f"Timestamp:   {run['started_wall']}",
            f"Action:      {run['action']}  (PID {run['proc'].pid})",
            f"Module:      pica/staging/{run['rel_path']}  ({n_lines} lines, sha256={sha})",
            f"Based on:    {meta.get('based_on_key') or '(standalone)'}  [stock: {drift}, override: {'ON' if meta.get('override_active') else 'OFF'}]",
            f"CWD:         {cwd}",
            f"Command:     {' '.join(cmd[:4])}{' ...' if len(cmd) > 4 else ''}",
            f"Env flags:   {', '.join(env_flags) or '(default)'}",
            f"Runtime:     PICA {pica_ver}  |  Python {platform.python_version()}  |  {platform.platform()}",
        ]
        if meta.get('notes'):
            hdr.append(f"Notes:       {meta['notes']}")
        hdr.append("===================================================\n")
        return "\n".join(hdr)

    @staticmethod
    def _read_output(pipe, lines):
        try:
            for raw in iter(pipe.readline, b''):
                lines.put((time.strftime('%H:%M:%S') + f".{int((time.time() % 1) * 1000):03d}",
                           raw.decode('utf-8', 'replace').replace('\r\n', '\n')))
        except (OSError, ValueError):
            pass

    def _poll_run(self):
        run = self._run
        if run is None:
            return
        code, reading = run['proc'].poll(), run['reader'].is_alive()
        items = []
        try:
            while len(items) < 2000:
                items.append(run['lines'].get_nowait())
        except queue.Empty:
            pass
        if items:
            self._append_stream(items, run)
        if code is not None and run['ended'] is None:
            run['ended'] = time.monotonic()
        if (code is None or len(items) == 2000
                or (reading and time.monotonic() - run['ended'] < DRAIN_S)):
            elapsed = time.monotonic() - run['started']
            self._badge(f"Running · {elapsed:.1f}s", self.CLR_DIFF_HUNK)
            self.root.after(POLL_MS, self._poll_run)
            return
        self._finished(run, code)

    def _finished(self, run, code):
        run['exit_code'] = code
        self._run = None
        elapsed = time.monotonic() - run['started']
        if run['action'] != "Run":
            summary = check_summary("".join(self._raw_output))
            if summary:
                self._append("\n" + summary + "\n", 'note')
        footer_lines = [
            "\n==================== RUN END ======================",
            f"Timestamp:   {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Duration:    {elapsed:.3f} s",
            f"Exit code:   {code}  (stopped: {bool(run['stopped'])})",
            f"Captured:    {run['out_lines']} line(s), {run['err_lines']} error/traceback line(s)",
        ]
        # Auto-persist complete forensic log under pica/staging/_logs/<slug>/.
        try:
            preview_log = "".join(self._output) + "\n".join(footer_lines) + "\n===================================================\n"
            saved_path = sm.write_run_log(
                run['rel_path'], preview_log, exit_code=code, action=run['action'])
            run['log_path'] = saved_path
            try:
                rel_log = os.path.relpath(saved_path, sm.REPO_ROOT).replace(os.sep, '/')
            except ValueError:
                rel_log = saved_path
            footer_lines.append(f"Log saved:   {rel_log}")
        except sm.StagingError:
            pass
        footer_lines.append("===================================================\n")
        self._append("\n".join(footer_lines), 'meta')
        sm.append_audit_log(
            "RUN_END",
            f"{run['action']} {run['rel_path']} exit={code} dur={elapsed:.2f}s errs={run['err_lines']}",
        )
        if run['stopped']:
            self._badge(f"Stopped (exit code {code})", self.CLR_TEXT_DIM)
        else:
            self._badge(f"Exit code {code}", self.CLR_OK_BTN if code == 0 else self.CLR_ERROR)
        self._update_run_buttons()

    def _badge(self, text, colour):
        self.exit_label.config(text=text, bg=colour, fg=self.CLR_TEXT_LIGHT)

    def _append_stream(self, items, run):
        show_ts = bool(self.timestamps_var.get())
        follow = self.output.yview()[1] >= 0.999
        pieces = []
        for ts, line in items:
            self._raw_output.append(line)
            run['out_lines'] += 1
            shown = f"[{ts}] {line}" if show_ts else line
            self._output.append(shown)
            loc = parse_traceback_location(line)
            if loc and self._matches_staged_file(loc[0]):
                run['err_lines'] += 1
                pieces += [shown, 'tb_link']
            elif (line.startswith('Traceback ')
                  or re.match(r'^[A-Za-z_]*(Error|Exception|Warning):', line)):
                run['err_lines'] += 1
                pieces += [shown, 'err']
            else:
                pieces += [shown, '']
        self.output.config(state='normal')
        if pieces:
            self.output.insert('end', *pieces)
        extra = int(self.output.index('end-1c').split('.')[0]) - MAX_OUTPUT_LINES
        if extra > 0:
            self.output.delete('1.0', f'{extra + 1}.0')
            self._output = [self.output.get('1.0', 'end-1c')]
        if follow:
            self.output.see('end')
        self.output.config(state='disabled')

    def _append(self, text, tag=''):
        self._output.append(text)
        follow = self.output.yview()[1] >= 0.999
        self.output.config(state='normal')
        self.output.insert('end', text, tag)
        extra = int(self.output.index('end-1c').split('.')[0]) - MAX_OUTPUT_LINES
        if extra > 0:
            self.output.delete('1.0', f'{extra + 1}.0')
            self._output = [self.output.get('1.0', 'end-1c')]
        if follow:
            self.output.see('end')
        self.output.config(state='disabled')

    def _matches_staged_file(self, filepath):
        try:
            abs_p = os.path.normcase(os.path.abspath(filepath))
            staging_root = os.path.normcase(os.path.abspath(sm.STAGING_DIR))
            return os.path.commonpath([staging_root, abs_p]) == staging_root
        except ValueError:
            return False

    def _output_link_click(self, _event=None):
        try:
            line_text = self.output.get('current linestart', 'current lineend')
        except tk.TclError:
            return
        loc = parse_traceback_location(line_text)
        if not loc:
            return
        filepath, lineno = loc
        if self.current:
            cur_abs = os.path.normcase(os.path.abspath(sm.staged_path(self.current)))
            if os.path.normcase(os.path.abspath(filepath)) == cur_abs:
                self._jump_to_code_line(lineno)
                self.say(f"Jumped to traceback line {lineno}.")
                return
        abs_p = os.path.normcase(os.path.abspath(filepath))
        for rel, meta in self.modules.items():
            if os.path.normcase(os.path.abspath(meta['path'])) == abs_p:
                if self._leave_current():
                    self.open_module(rel)
                    self._jump_to_code_line(lineno)
                    self.say(f"Opened {rel} at traceback line {lineno}.")
                return

    def stop(self):
        run = self._run
        if run is None or run['proc'].poll() is not None:
            return
        if run['action'] == "Run" and not messagebox.askyesno(
                "Stop the program", "End the program at once?\n\nThis does NOT switch off heaters "
                "or source outputs and may lose data. If a measurement is running, use the Stop "
                "button in the module's own window instead.", icon='warning', default='no',
                parent=self.root):
            return
        run['stopped'] = True
        try:
            run['proc'].terminate()
        except OSError as e:
            self._fail("Cannot stop the program", e)

    def clear_output(self):
        self._output = []
        self._raw_output = deque(maxlen=MAX_OUTPUT_LINES)
        self.output.config(state='normal')
        self.output.delete('1.0', 'end')
        self.output.config(state='disabled')

    def open_logs_folder(self):
        folder = sm.logs_dir_for(self.current) if self.current else sm.logs_root()
        self._open_path(folder)

    def save_log_dialog(self):
        text = "".join(self._output)
        if not text.strip():
            self.say("No console output to save yet.", error=True)
            return
        stem = os.path.basename(self.current)[:-3] if self.current else "workbench"
        target = filedialog.asksaveasfilename(
            parent=self.root, title="Save Forensic Run Log", defaultextension=".log",
            initialfile=f"{stem}_forensic.log",
            filetypes=[("Log files", "*.log *.txt"), ("All files", "*.*")])
        if not target:
            return
        try:
            with open(target, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)
        except OSError as e:
            self._fail("Could not save log", e)
            return
        self.say(f"Saved forensic log to {target}")

    def copy_error(self):
        run = self._last_run
        meta = run['meta'] if run else self._meta()
        if not meta:
            self.say("Nothing to copy yet: run a module first.", error=True)
            return
        self._copy(sm.error_report(
            meta, "".join(self._output), run['exit_code'] if run else None,
            self._stock_path(meta), run['action'] if run else "not run"), "Output and module details")

    # -------------------------------------------------------- Parameter API apply
    def apply_api_request(self, req):
        """Apply parsed --set / --cmd / --start arguments to this Workbench window."""
        report = api_validate_request(req, stock_map=self.stock)
        if report["errors"]:
            self.say("; ".join(report["errors"]), error=True)
            return report
        vals = report["resolved"]
        mod = vals.get("Module")
        if mod and mod.lower() not in ("scratchpad", "(scratchpad)"):
            self.open_module(mod.replace("\\", "/"))
        if "Name" in vals:
            self.name_var.set(vals["Name"])
        if "Notes" in vals:
            self.notes_var.set(vals["Notes"])
            self._save_names()
        if "Compare Path" in vals:
            cp = vals["Compare Path"]
            self._set_compare(self.stock.get(cp, cp))
        if "Apply Diff File" in vals and req.get("start"):
            try:
                dp = sm.resolve_compare_path(vals["Apply Diff File"])
                diff_txt, _fmt = sm.read_source(dp)
                self.apply_diff_text(diff_txt)
            except sm.StagingError as e:
                self._fail("Apply Diff failed", e)
        if "Snapshot Note" in vals and req.get("start"):
            self.save_snapshot_now(note=vals["Snapshot Note"])
        if "Export Zip" in vals and req.get("start"):
            self.export_context_zip_to(vals["Export Zip"])
        tab_name = vals.get("Tab")
        if tab_name:
            tab_map = {
                "Code": self.code_tab, "Diff": self.diff_tab,
                "Run Output": self.run_tab, "History": self.history_tab,
            }
            if tab_name in tab_map:
                self.tabs.select(tab_map[tab_name])
        return report

    # ---------------------------------------------------------------- closing
    def relaunch_workbench(self):
        """Start a fresh Module Workbench process (reopening the current module)
        and close this window. Blocked while a staged module is running."""
        if self._is_running():
            messagebox.showwarning(
                "Module is running",
                f"{self._run['rel_path']} is still running, and its output comes here.\n\n"
                "Close its window first, or press Stop on the Run Output tab before reloading.",
                parent=self.root,
            )
            return False
        if not self._leave_current():
            return False
        script = os.path.abspath(__file__)
        argv = []
        if self.current:
            argv = ["--set", f"Module={self.current}"]
        cmd = sm.run_command(script, argv)
        popen_kw = {
            'cwd': os.path.dirname(script),
            'env': sm.run_environment(badge=False, source="workbench"),
            'close_fds': True,
        }
        if sys.platform == 'win32':
            flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                     | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
            if flags:
                popen_kw['creationflags'] = flags
        else:
            popen_kw['start_new_session'] = True
        try:
            proc = subprocess.Popen(cmd, **popen_kw)
        except OSError as e:
            self._fail("Could not reload Module Workbench", e)
            return False
        try:
            from pica.spawn_target import allow_foreground
            allow_foreground(proc.pid)
        except Exception:
            pass
        sm.append_audit_log("WORKBENCH_RELOAD", f"reopened={self.current or '(scratchpad)'}")
        self.root.destroy()
        return True

    def _on_closing(self):
        if self._is_running():
            messagebox.showwarning(
                "Module is running", f"{self._run['rel_path']} is still running, and its output "
                "comes here.\n\nClose its window first, or press Stop on the Run Output tab.",
                parent=self.root)
            return
        if self._leave_current():
            self.root.destroy()


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    req = None
    if args:
        try:
            req = api_parse_argv(args)
        except ApiError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            raise SystemExit(2)
        if req['help']:
            print(api_help_text())
            return
        if req['check']:
            stock = load_stock_modules()
            report = api_validate_request(req, stock_map=stock)
            if req['json']:
                print(json.dumps(report))
            else:
                print(f"Module Workbench API check: {len(report['fields'])} fields, "
                      f"{len(report['errors'])} error(s).")
                for err in report['errors']:
                    print(f"  ERROR: {err}")
            if report['errors']:
                raise SystemExit(1)
            return

    root = tk.Tk()
    ModuleWorkbenchApp(root, api_req=req)
    root.mainloop()


if __name__ == '__main__':
    main()
