'''
Local staging area for PICA modules (pica/staging/): the engine behind the
Module Workbench and the launcher's staged overrides.

pica/staging/ holds scripts that belong to one PC only: modules written from
scratch, and quick-fix copies ("clones") of stock PICA modules. Git and the
packages ignore everything in it except its README.md. manifest.json in the
same folder keeps what a .py file cannot say about itself: a display name,
which stock module it was cloned from, and whether the launcher should run it
in place of that stock module (an "override").

Two rules shape this file:

* Tk-free and light. The launcher imports it at start-up, so the top level
  uses only small standard-library modules; ast, difflib, hashlib, tokenize
  and the rest are imported by the functions that need them.
* A launch never depends on it. resolve_override() and resolve_for_launch()
  answer with the stock module whenever anything at all is wrong: no manifest,
  damaged JSON, a staged file that has gone. They never raise.

Every function takes an optional staging_dir, so the tests work in a
temporary folder.
'''
import json
import os
import sys
from collections import namedtuple

PICA_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(PICA_DIR)
STAGING_DIR = os.path.join(PICA_DIR, "staging")
HISTORY_DIR_NAME = "_history"
LOGS_DIR_NAME = "_logs"
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1

# Set to 1 to launch stock modules only, whatever the manifest says.
NO_OVERRIDES_ENV = "PICA_NO_STAGED_OVERRIDES"

# The tool that switches overrides off again always runs from its stock file:
# a staged copy that cannot start would lock the user out of it.
NEVER_OVERRIDDEN = ("Module Workbench",)

# What the manifest holds for each staged file, and the value it has when the
# manifest does not mention the file (a script dropped into the folder).
META_DEFAULTS = {
    "display_name": "",
    "based_on_key": None,       # stock SCRIPT_PATHS key, or None
    "base_sha256": None,        # SHA-256 of the stock file when it was cloned
    "override_active": False,
    "notes": "",
    "updated_at": "",
    "diff_target_path": None,   # saved comparison file, None = the stock file
}


class StagingError(Exception):
    """An operation that cannot be carried out; the text is for the user."""


# ------------------------------------------------------------------- paths
def _staging_dir(staging_dir=None):
    return os.path.abspath(str(staging_dir or STAGING_DIR))


def manifest_path(staging_dir=None):
    return os.path.join(_staging_dir(staging_dir), MANIFEST_NAME)


def staged_path(rel_path, staging_dir=None):
    """Absolute path of a staged file, or None if rel_path is not a .py file
    inside the staging folder (manifest.json can be edited by hand)."""
    if not isinstance(rel_path, str) or not rel_path.lower().endswith(".py"):
        return None
    if "\0" in rel_path or os.path.isabs(rel_path):
        return None
    base = _staging_dir(staging_dir)
    path = os.path.normpath(os.path.join(base, *rel_path.split("/")))
    real_base = os.path.realpath(base)
    real_path = os.path.realpath(path)
    try:
        inside = (os.path.commonpath([base, path]) == base
                  and os.path.commonpath([real_base, real_path]) == real_base)
    except ValueError:              # another drive
        return None
    return path if inside else None


def clean_rel_path(rel_path):
    """Check a name typed by the user -> 'folder/name.py' ('.py' optional)."""
    text = str(rel_path or "").strip().replace("\\", "/")
    if not text:
        raise StagingError("Enter a file name.")
    if not text.lower().endswith(".py"):
        text += ".py"
    parts = text.split("/")
    for part in parts:
        if (not part or part.startswith(".") or part != part.strip()
                or any(c in '<>:"|?*' or ord(c) < 32 for c in part)):
            raise StagingError(
                f"'{rel_path}' is not a usable file name. Use a plain name, "
                "optionally below a folder: my_module.py or k2400/my_module.py.")
    if parts[-1].lower() == ".py" or "__pycache__" in parts:
        raise StagingError(f"'{rel_path}' is not a usable file name.")
    return "/".join(parts)


def free_rel_path(rel_path, staging_dir=None):
    """rel_path, or name_2.py, name_3.py ... if that file already exists."""
    stem = rel_path[:-3]
    candidate, n = rel_path, 2
    while os.path.exists(staged_path(candidate, staging_dir)):
        candidate, n = f"{stem}_{n}.py", n + 1
    return candidate


def clone_rel_path(stock_path, filename=None, pica_dir=None):
    """Where a clone of stock_path goes, relative to the staging folder.

    Institute logos resolve depth-independently via ``pica.logo`` /
    ``_pica_logo_path()``, but stock modules still locate shared utilities
    (``PlotterUtil_GUI.py``, ``VISA_Instrument_Scanner_GUI.py``) through '..'
    from their own folder, so a clone must sit as deep under pica/ as its
    original. The first folder is swapped for 'staging' and the rest is kept:

        lakeshore/X.py                  -> X.py
        keithley/k2400/X.py             -> k2400/X.py
        keithley/k6517b/High_Res/X.py   -> k6517b/High_Res/X.py
    """
    rel = os.path.relpath(os.path.abspath(stock_path),
                          os.path.abspath(pica_dir or PICA_DIR))
    parts = rel.replace(os.sep, "/").split("/")
    if (len(parts) < 2 or parts[0] in ("..", "staging")
            or os.path.isabs(rel) or not parts[-1].lower().endswith(".py")):
        raise StagingError(f"Not a stock PICA module: {stock_path}")
    if filename:
        name = clean_rel_path(filename)
        if "/" in name:
            raise StagingError("Give a file name only: the folder is fixed so "
                               "that the clone keeps the depth of its original.")
        parts[-1] = name
    return "/".join(parts[1:])


def stock_modules(script_paths, pica_dir=None):
    """The launcher's SCRIPT_PATHS -> {key: absolute path}, modules only."""
    out = {}
    for key, path in script_paths.items():
        path = os.path.abspath(path)
        try:
            clone_rel_path(path, pica_dir=pica_dir)
        except (StagingError, ValueError):
            continue            # the README entry, or a file outside pica/
        if os.path.isfile(path):
            out[key] = path
    return out


# ---------------------------------------------------------------- manifest
def _clean_meta(raw):
    """One manifest entry with every field present and of the right type."""
    meta = dict(META_DEFAULTS)
    if isinstance(raw, dict):
        for field, default in META_DEFAULTS.items():
            value = raw.get(field, default)
            if field == "override_active":
                meta[field] = value is True
            elif isinstance(value, str):
                meta[field] = value
    if not meta["based_on_key"]:
        meta["based_on_key"] = None
        meta["override_active"] = False
    return meta


def read_manifest(staging_dir=None):
    """-> ({rel_path: metadata}, problem). Never raises.

    'problem' is None, or a short text when a manifest exists but cannot be
    used; the first item is then empty.
    """
    try:
        with open(manifest_path(staging_dir), encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError, RecursionError) as e:
        return {}, f"{MANIFEST_NAME} cannot be read: {e}"
    modules = data.get("modules") if isinstance(data, dict) else None
    if not isinstance(modules, dict):
        return {}, f"{MANIFEST_NAME} has no 'modules' table"
    return {rel: _clean_meta(raw) for rel, raw in modules.items()
            if staged_path(rel, staging_dir)}, None


def write_manifest(modules, staging_dir=None):
    """Replace manifest.json in one step. A manifest that could not be read
    is first preserved as manifest.json.damaged (rotating any prior backup to
    a timestamped copy) so a damaged manifest is never silently lost."""
    path = manifest_path(staging_dir)
    if read_manifest(staging_dir)[1]:
        damaged = path + ".damaged"
        try:
            if os.path.exists(damaged):
                from datetime import datetime
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                os.replace(damaged, f"{damaged}.{stamp}")
            os.replace(path, damaged)
        except OSError as e:
            raise StagingError(
                f"Refusing to overwrite damaged {MANIFEST_NAME} because a "
                f"backup could not be saved:\n{e}") from e
    data = {"version": MANIFEST_VERSION, "modules": modules}
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)
    _write_bytes(path, (text + "\n").encode("utf-8"))


def _write_bytes(path, data):
    """Write through a temporary file, so a crash never leaves half a file."""
    import tempfile
    folder = os.path.dirname(path)
    tmp = None
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=folder)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if os.name != "nt":         # mkstemp makes private files
            mode = (os.stat(path).st_mode & 0o777
                    if os.path.exists(path) else 0o644)
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as e:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise StagingError(f"Could not write {path}:\n{e}") from e


def _now():
    from datetime import datetime
    return datetime.now().isoformat(timespec="microseconds")


def update_metadata(rel_path, staging_dir=None, **changes):
    """Change fields of one staged file's entry; returns the new metadata."""
    unknown = set(changes) - set(META_DEFAULTS)
    if unknown:
        raise TypeError(f"unknown metadata: {sorted(unknown)}")
    modules, _problem = read_manifest(staging_dir)
    meta = _clean_meta(dict(modules.get(rel_path, {}), **changes))
    meta["updated_at"] = _now()
    modules[rel_path] = meta
    write_manifest(modules, staging_dir)
    return dict(meta)


# --------------------------------------------------------------- discovery
def discover_modules(staging_dir=None):
    """Every .py file below the staging folder, whether or not the manifest
    knows it -> [metadata + rel_path + path], sorted by rel_path."""
    base = _staging_dir(staging_dir)
    modules, _problem = read_manifest(staging_dir)
    found = []
    for folder, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs
                   if d not in ("__pycache__", HISTORY_DIR_NAME, LOGS_DIR_NAME)
                   and not d.startswith(".")]
        for name in files:
            if not name.lower().endswith(".py") or name.startswith("."):
                continue
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, base).replace(os.sep, "/")
            meta = dict(modules.get(rel) or META_DEFAULTS)
            meta["display_name"] = meta["display_name"] or name[:-3]
            meta["rel_path"], meta["path"] = rel, path
            found.append(meta)
    return sorted(found, key=lambda m: m["rel_path"].lower())


def get_module(rel_path, staging_dir=None):
    """One entry of discover_modules(), or None if the file is gone."""
    for meta in discover_modules(staging_dir):
        if meta["rel_path"] == rel_path:
            return meta
    return None


# --------------------------------------------------------------- overrides
def overrides_enabled():
    return os.environ.get(NO_OVERRIDES_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def active_overrides(staging_dir=None):
    """{stock key: metadata + rel_path + path} of the overrides in force.

    Never raises. If a hand-edited manifest activates two files for one key,
    the most recently updated one counts.
    """
    out = {}
    try:
        if not overrides_enabled():
            return out
        modules, _problem = read_manifest(staging_dir)
        for rel, meta in sorted(modules.items(),
                                key=lambda item: (item[1]["updated_at"], item[0])):
            if (not meta["override_active"]
                    or meta["based_on_key"] in NEVER_OVERRIDDEN):
                continue
            path = staged_path(rel, staging_dir)
            if path and os.path.isfile(path):
                out[meta["based_on_key"]] = dict(meta, rel_path=rel, path=path)
    except Exception:
        return {}
    return out


def resolve_override(script_key, stock_path, staging_dir=None):
    """-> (effective_path, is_overridden, metadata). Never raises; anything
    unusable gives (stock_path, False, None)."""
    try:
        meta = active_overrides(staging_dir).get(script_key)
        if meta is not None:
            return meta["path"], True, meta
    except Exception:
        pass
    return stock_path, False, None


def resolve_for_launch(script_key, stock_path, staging_dir=None):
    """resolve_override() plus a syntax check of the staged file.

    -> (effective_path, is_overridden, warning). A staged file Python cannot
    even parse would open no window and say nothing, so the stock module is
    used and 'warning' says why. Costs a stock launch one failed file open.
    """
    path, overridden, meta = resolve_override(script_key, stock_path,
                                              staging_dir)
    if not overridden:
        return stock_path, False, None
    try:
        text, _fmt = read_source(path)
        result = check_syntax(text, path)
        problem = None if result.ok else result.describe()
    except Exception as e:
        problem = str(e)
    if problem:
        return stock_path, False, (
            f"staged override '{meta['rel_path']}' is not usable ({problem}); "
            "the stock module was launched instead")
    return path, True, None


def set_override(rel_path, active, staging_dir=None):
    """Switch the override of one staged file; returns its new metadata.

    Switching one on switches off any other staged file for the same key.
    """
    modules, _problem = read_manifest(staging_dir)
    meta = _clean_meta(modules.get(rel_path))
    if active:
        path = staged_path(rel_path, staging_dir)
        if not path or not os.path.isfile(path):
            raise StagingError(f"The staged file is missing: {rel_path}")
        if not meta["based_on_key"]:
            raise StagingError("Choose the stock module to override first.")
        if meta["based_on_key"] in NEVER_OVERRIDDEN:
            raise StagingError(
                f"'{meta['based_on_key']}' always runs from its stock file, so "
                "that overrides can still be switched off. Run the copy from "
                "the Run Output tab instead.")
        text, _fmt = read_source(path)
        result = check_syntax(text, path)
        if not result.ok:
            raise StagingError("The saved file has a syntax error "
                               f"({result.describe()}). Fix and save it first.")
        for rel, other in modules.items():
            if (rel != rel_path and other["override_active"]
                    and other["based_on_key"] == meta["based_on_key"]):
                other["override_active"] = False
                other["updated_at"] = _now()
    meta["override_active"] = bool(active)
    meta["updated_at"] = _now()
    modules[rel_path] = meta
    write_manifest(modules, staging_dir)
    return dict(meta)


def set_target(rel_path, script_key, stock_path=None, staging_dir=None):
    """Link a staged file to a stock module (None unlinks it).

    The stock file as it is now becomes the base for the drift check. The
    override is always switched off: a new target needs a new decision.
    """
    return update_metadata(
        rel_path, staging_dir, based_on_key=script_key or None,
        base_sha256=file_sha256(stock_path) if script_key else None,
        override_active=False)


# ------------------------------------------------- creating, resetting, deleting
def _create_file(rel_path, data, staging_dir=None):
    """Write a new staged file; an existing one is never overwritten."""
    path = staged_path(rel_path, staging_dir)
    if path is None:
        raise StagingError(f"'{rel_path}' is outside the staging folder.")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "xb") as f:
            f.write(data)
    except FileExistsError:
        raise StagingError(f"'{rel_path}' already exists.") from None
    except OSError as e:
        raise StagingError(f"Could not create {path}:\n{e}") from e
    return path


def _read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except (OSError, TypeError, ValueError) as e:
        raise StagingError(f"Could not read {path}:\n{e}") from e


def clone_module(script_key, stock_path, filename=None, display_name=None,
                 staging_dir=None, pica_dir=None):
    """Copy a stock module into staging at the same depth -> rel_path.

    A taken file name gets a numeric suffix. The override starts OFF.
    """
    data = _read_bytes(stock_path)
    rel = free_rel_path(clone_rel_path(stock_path, filename, pica_dir),
                        staging_dir)
    _create_file(rel, data, staging_dir)
    update_metadata(rel, staging_dir, based_on_key=script_key,
                    base_sha256=_sha256(data),
                    display_name=display_name or f"{script_key} (staged)")
    return rel


NEW_MODULE_TEMPLATE = '''"""Local PICA module: say here what it does."""
import os
import sys
import tkinter as tk
from tkinter import ttk


def _pica_logo_path(filename="UGC_DAE_CSR_NBG_64.png"):
    """Resolve a PICA logo via pica.logo with standalone walk-up fallback."""
    try:
        from pica.logo import resolve_logo_path
        path = resolve_logo_path(filename, start_file=globals().get("__file__"))
        if path:
            return path
    except Exception:
        pass
    base = getattr(sys, "_MEIPASS", None)
    if base:
        for parts in (("pica", "assets", "LOGO", filename), ("assets", "LOGO", filename)):
            cand = os.path.join(base, *parts)
            if os.path.isfile(cand):
                return cand
    here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
    for _ in range(6):
        for parts in (("assets", "LOGO", filename), ("pica", "assets", "LOGO", filename)):
            cand = os.path.join(here, *parts)
            if os.path.isfile(cand):
                return cand
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return ""


def main():
    root = tk.Tk()
    root.title("My module")
    logo_path = _pica_logo_path("UGC_DAE_CSR_NBG_64.png")
    if logo_path:
        try:
            root._logo_image = tk.PhotoImage(file=logo_path, master=root)
            ttk.Label(root, image=root._logo_image).pack(pady=(20, 6))
        except tk.TclError:
            pass
    ttk.Label(root, text="Hello from pica/staging").pack(padx=40, pady=(6, 24))
    root.mainloop()


if __name__ == "__main__":
    main()
'''


def create_module(rel_path, text=NEW_MODULE_TEMPLATE, staging_dir=None):
    """A new staged file from text -> rel_path."""
    rel = clean_rel_path(rel_path)
    _create_file(rel, text.encode("utf-8"), staging_dir)
    update_metadata(rel, staging_dir)
    return rel


def import_module(source_path, rel_path=None, staging_dir=None):
    """Copy any .py file into staging -> rel_path (suffixed if taken)."""
    rel = free_rel_path(
        clean_rel_path(rel_path or os.path.basename(source_path)), staging_dir)
    _create_file(rel, _read_bytes(source_path), staging_dir)
    update_metadata(rel, staging_dir)
    return rel


def reset_to_stock(rel_path, stock_path, staging_dir=None):
    """Overwrite a staged file with the current stock module."""
    path = staged_path(rel_path, staging_dir)
    if path is None:
        raise StagingError(f"'{rel_path}' is outside the staging folder.")
    data = _read_bytes(stock_path)
    _write_bytes(path, data)
    return update_metadata(rel_path, staging_dir, base_sha256=_sha256(data))


def delete_module(rel_path, staging_dir=None):
    """Delete a staged file, its manifest entry and folders left empty."""
    path = staged_path(rel_path, staging_dir)
    if path is None:
        raise StagingError(f"'{rel_path}' is outside the staging folder.")
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as e:
        raise StagingError(f"Could not delete {path}:\n{e}") from e
    modules, _problem = read_manifest(staging_dir)
    if modules.pop(rel_path, None) is not None:
        write_manifest(modules, staging_dir)
    base, folder = _staging_dir(staging_dir), os.path.dirname(path)
    while folder != base:
        try:
            os.rmdir(folder)        # refuses a folder that still holds files
        except OSError:
            break
        folder = os.path.dirname(folder)


# ------------------------------------------------------------- source text
# How a source file is stored, so that saving it changes only what was edited.
SourceFormat = namedtuple("SourceFormat", "encoding newline")
DEFAULT_FORMAT = SourceFormat("utf-8", "\n")


def read_source(path):
    """-> (text with '\\n' line ends, SourceFormat)."""
    import io
    import tokenize
    data = _read_bytes(path)
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
        text = data.decode(encoding)
    except (SyntaxError, UnicodeDecodeError, LookupError) as e:
        raise StagingError(f"{path} is not readable text:\n{e}") from e
    newline = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
    return _unify_newlines(text), SourceFormat(encoding, newline)


def _unify_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _encoding_for(text, encoding):
    """The encoding Python will read text back with. Normally the file's own;
    pasted text may bring, or lack, a '# coding:' line."""
    import io
    import tokenize
    try:
        declared = tokenize.detect_encoding(
            io.BytesIO(text.encode("utf-8", "replace")).readline)[0]
    except SyntaxError:             # unknown name: Python refuses it anyway
        return encoding
    if declared == "utf-8" and encoding == "utf-8-sig":
        return encoding             # keep the byte-order mark
    return declared


def write_source(path, text, fmt=DEFAULT_FORMAT):
    """Save text with the encoding and line ends the file had."""
    text = _unify_newlines(text)
    try:
        data = text.replace("\n", fmt.newline).encode(
            _encoding_for(text, fmt.encoding))
    except UnicodeEncodeError as e:
        raise StagingError(
            f"The text cannot be saved in this file's encoding:\n{e}") from e
    _write_bytes(path, data)


class SyntaxResult(namedtuple("SyntaxResult", "ok line col message")):
    __slots__ = ()

    def describe(self):
        if self.ok:
            return "Syntax OK"
        where = f"line {self.line}" if self.line else "file"
        if self.line and self.col:
            where += f", column {self.col}"
        return f"{where}: {self.message}"


def check_syntax(source_text, filename="<staged>"):
    """Compile without running anything -> SyntaxResult(ok, line, col, message).

    Uses Python's built-in compile(..., 'exec'), which never executes code and
    catches both grammar errors (SyntaxError, IndentationError, TabError) and
    compile-time errors ast.parse() misses (return/yield outside a function,
    break/continue outside a loop, duplicate parameter names).
    Line and column count from 1; both are None when Python gives none.
    """
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # e.g. "\d" in a normal string
            compile(source_text, str(filename), "exec")
    except SyntaxError as e:
        return SyntaxResult(False, e.lineno, e.offset, e.msg or "invalid syntax")
    except (ValueError, RecursionError, MemoryError) as e:
        return SyntaxResult(False, None, None, str(e) or type(e).__name__)
    return SyntaxResult(True, None, None, "")


def syntax_stats(source_text, filename="<staged>"):
    """Summary counts (lines, functions, classes) for valid Python source."""
    import ast
    import warnings
    lines = len(source_text.splitlines())
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source_text, filename=str(filename))
    except Exception:
        return {"lines": lines, "functions": 0, "classes": 0}
    funcs = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                for n in ast.walk(tree))
    classes = sum(isinstance(n, ast.ClassDef) for n in ast.walk(tree))
    return {"lines": lines, "functions": funcs, "classes": classes}


# ------------------------------------------------------------------- drift
def _sha256(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def file_sha256(path):
    return _sha256(_read_bytes(path))


STANDALONE, UNCHANGED, UPDATED, UNKNOWN = (
    "standalone", "unchanged", "updated", "unknown")


def drift_status(meta, stock_path):
    """Has the stock file changed since it was cloned?

    STANDALONE: not linked to a stock module. UNKNOWN: linked, but the stock
    file or its recorded hash is missing.
    """
    if not meta.get("based_on_key"):
        return STANDALONE
    if not stock_path or not meta.get("base_sha256"):
        return UNKNOWN
    try:
        now = file_sha256(stock_path)
    except StagingError:
        return UNKNOWN
    return UNCHANGED if now == meta["base_sha256"].lower() else UPDATED


# -------------------------------------------------------------------- diff
def resolve_compare_path(text):
    """What was typed or pasted -> absolute path. Accepts surrounding quotes
    (Explorer's "Copy as path"), ~ and variables; a relative path counts from
    the folder that holds pica/."""
    path = str(text or "").strip().strip('"').strip("'").strip()
    if not path:
        raise StagingError("Choose a file to compare with.")
    path = os.path.expandvars(os.path.expanduser(path))
    return os.path.abspath(os.path.join(REPO_ROOT, path))


def patch_label(path, side):
    """'a/pica/...' for a file of this PICA tree, else the full path."""
    path = os.path.abspath(path)
    try:
        inside = os.path.commonpath([REPO_ROOT, path]) == REPO_ROOT
    except ValueError:
        inside = False
    if not inside:
        return path.replace(os.sep, "/")
    return f"{side}/" + os.path.relpath(path, REPO_ROOT).replace(os.sep, "/")


def _diff_lines(text):
    """Lines with their '\\n'; only '\\n' splits, unlike str.splitlines()."""
    lines = [line + "\n" for line in text.split("\n")]
    last = lines.pop()[:-1]
    return lines + [last] if last else lines


def compute_unified_diff(staged_text, staged_label, compare_path):
    """Unified diff from compare_path (any file) to the staged text.

    '+' lines are in the staged text only, '-' lines in the other file only.
    Line-end style is ignored. Identical content gives ''.
    """
    import difflib
    path = resolve_compare_path(compare_path)
    if not os.path.isfile(path):
        raise StagingError(f"File not found: {path}")
    reference, _fmt = read_source(path)
    out = []
    for line in difflib.unified_diff(
            _diff_lines(reference), _diff_lines(_unify_newlines(staged_text)),
            fromfile=patch_label(path, "a"), tofile=staged_label):
        out.append(line if line.endswith("\n")
                   else line + "\n\\ No newline at end of file\n")
    return "".join(out)


# ------------------------------------------------------------- running it
def is_ccr_module(rel_path, stock_path=None):
    """True for _CCR modules, the ones with a --check dry run: by the staged
    file's own name, or by the stock module it is linked to."""
    return any("_CCR" in os.path.basename(p) for p in (rel_path, stock_path) if p)


def _python_exe():
    """The console interpreter: pythonw.exe has no usable output streams."""
    folder, name = os.path.split(sys.executable)
    if name.lower() == "pythonw.exe":
        console = os.path.join(folder, "python.exe")
        if os.path.exists(console):
            return console
    return sys.executable


# Runs the script exactly as a launcher does (icon, focus, Tk tuning). The
# working-directory entry '' is dropped from sys.path because the runner
# changes into the script's folder, and pica/ must be found next to this file.
_RUNNER = ("import sys; root, script = sys.argv[1:3]; "
           "sys.path[:] = [root] + [p for p in sys.path if p]; "
           "from pica.spawn_target import run_script_process; "
           "run_script_process(script, sys.argv[3:])")


def run_command(path, argv=()):
    """argv that runs a staged script through pica.spawn_target."""
    return [_python_exe(), "-u", "-c", _RUNNER, REPO_ROOT, path] + list(argv)


def check_command(path):
    """argv of a _CCR module's own dry run: hidden window, nothing started."""
    return [_python_exe(), "-u", path, "--check", "--json"]


def run_environment(badge=True, source=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8:backslashreplace")
    env.pop("PICA_STAGED_BADGE", None)
    env.pop("PICA_LAUNCH_SOURCE", None)
    if badge:
        env["PICA_STAGED_BADGE"] = "1"      # pica.spawn_target.STAGED_BADGE_ENV
    env["PICA_LAUNCH_SOURCE"] = source or ("workbench-staged" if badge else "workbench")
    return env


def error_report(meta, output, exit_code=None, stock_path=None, action="Run"):
    """The text behind Copy Error: what ran, where it stands, what it said."""
    import platform
    try:
        from pica import __version__ as version
    except ImportError:
        version = "unknown"
    key = meta.get("based_on_key")
    lines = [
        f"Module:    {meta.get('display_name') or meta.get('rel_path')}",
        f"File:      pica/staging/{meta.get('rel_path')}",
        f"Based on:  {key or '(standalone)'}",
        f"Stock:     {drift_status(meta, stock_path)}",
        f"Override:  {'ON' if meta.get('override_active') else 'OFF'}",
        f"Action:    {action}",
        f"Exit code: {'(still running)' if exit_code is None else exit_code}",
        f"PICA {version}, Python {platform.python_version()}, "
        f"{platform.platform()}",
    ]
    if meta.get("notes"):
        lines.append(f"Notes:     {meta['notes']}")
    return "\n".join(lines) + "\n\n--- Output ---\n" + (
        output.strip() or "(no output)") + "\n"


# ----------------------------------------------------------- apply unified diff
def parse_unified_diff(diff_text):
    """Parse standard unified diff text into a list of hunks.

    Each hunk is a dict:
      {'old_start': int, 'old_count': int, 'new_start': int, 'new_count': int,
       'lines': [(prefix, content_without_nl), ...], 'no_eof_old': bool,
       'no_eof_new': bool}
    Raises StagingError if no valid hunks are found.
    """
    import re
    text = _unify_newlines(str(diff_text or ""))
    if not text.strip():
        raise StagingError("No diff text provided.")
    hunk_hdr = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    hunks = []
    cur = None
    last_kind = None
    for raw in text.split("\n"):
        m = hunk_hdr.match(raw)
        if m:
            if cur is not None:
                hunks.append(cur)
            cur = {
                "old_start": int(m.group(1)),
                "old_count": 1 if m.group(2) is None else int(m.group(2)),
                "new_start": int(m.group(3)),
                "new_count": 1 if m.group(4) is None else int(m.group(4)),
                "lines": [],
                "no_eof_old": False,
                "no_eof_new": False,
            }
            last_kind = None
            continue
        if cur is None:
            continue
        if raw.startswith("\\ No newline at end of file"):
            if last_kind in ("-", " "):
                cur["no_eof_old"] = True
            if last_kind in ("+", " "):
                cur["no_eof_new"] = True
            continue
        old_seen = sum(1 for k, _ in cur["lines"] if k in (" ", "-"))
        new_seen = sum(1 for k, _ in cur["lines"] if k in (" ", "+"))
        hunk_complete = (old_seen >= cur["old_count"]
                         and new_seen >= cur["new_count"])
        if raw.startswith("diff --git ") or (
                hunk_complete and raw.startswith(("--- ", "+++ "))):
            # Start of next file header or trailing header.
            if cur["lines"]:
                hunks.append(cur)
                cur = None
            continue
        if raw == "":
            # Trailing blank line after the last hunk or empty context line.
            if hunk_complete:
                continue
            cur["lines"].append((" ", ""))
            last_kind = " "
            continue
        prefix = raw[0]
        if prefix in (" ", "+", "-"):
            cur["lines"].append((prefix, raw[1:]))
            last_kind = prefix
        else:
            raise StagingError(f"Unrecognized line inside diff hunk: {raw[:80]!r}")
    if cur is not None and cur["lines"]:
        hunks.append(cur)
    if not hunks:
        raise StagingError(
            "No unified diff hunks ('@@ -a,b +c,d @@') found. "
            "Paste a standard unified diff or load a .patch file."
        )
    return hunks


def apply_unified_diff(source_text, diff_text, fuzz=40):
    """Apply a unified diff to source_text -> (patched_text, stats_dict).

    Validates every hunk before applying. If a hunk shifted slightly from its
    recorded line number, searches up to +/-fuzz lines for a unique context
    match. Raises StagingError on any mismatch or ambiguity.
    """
    hunks = parse_unified_diff(diff_text)
    unified = _unify_newlines(source_text)
    had_trailing_nl = unified.endswith("\n")
    src_lines = unified[:-1].split("\n") if had_trailing_nl else (
        unified.split("\n") if unified else []
    )

    out_lines = list(src_lines)
    delta = 0
    total_added = 0
    total_removed = 0
    offsets_used = []
    trailing_nl = had_trailing_nl

    for idx, hunk in enumerate(hunks, start=1):
        old_seq = [txt for k, txt in hunk["lines"] if k in (" ", "-")]
        new_seq = [txt for k, txt in hunk["lines"] if k in (" ", "+")]
        added = sum(1 for k, _ in hunk["lines"] if k == "+")
        removed = sum(1 for k, _ in hunk["lines"] if k == "-")

        if hunk["old_start"] == 0 and not old_seq:
            pos = 0
            offset = 0
        else:
            expected = max(0, hunk["old_start"] - 1 + delta)
            n = len(old_seq)

            def matches_at(at):
                return 0 <= at and at + n <= len(out_lines) and out_lines[at:at + n] == old_seq

            if matches_at(expected):
                pos, offset = expected, 0
            else:
                hits = []
                for dist in range(1, fuzz + 1):
                    for cand in (expected - dist, expected + dist):
                        if matches_at(cand):
                            hits.append((cand, cand - expected))
                    if hits:
                        break
                if len(hits) == 1:
                    pos, offset = hits[0]
                elif len(hits) > 1:
                    raise StagingError(
                        f"Hunk #{idx} (around line {hunk['old_start']}) matches "
                        "multiple places and cannot be applied safely."
                    )
                else:
                    raise StagingError(
                        f"Hunk #{idx} (expected at line {hunk['old_start']}) "
                        "did not match the current code."
                    )

        out_lines[pos:pos + len(old_seq)] = new_seq
        delta += len(new_seq) - len(old_seq)
        total_added += added
        total_removed += removed
        offsets_used.append(offset)
        if hunk["no_eof_new"]:
            trailing_nl = False
        elif hunk["no_eof_old"] and not hunk["no_eof_new"]:
            trailing_nl = True

    if not out_lines:
        patched = ""
    else:
        any_no_eof_new = any(h["no_eof_new"] for h in hunks)
        if source_text == "":
            want_nl = not any_no_eof_new
        else:
            want_nl = trailing_nl
            if not had_trailing_nl and not any(h["no_eof_old"] for h in hunks):
                want_nl = False
        patched = "\n".join(out_lines) + ("\n" if want_nl else "")
    return patched, {
        "hunks": len(hunks),
        "added": total_added,
        "removed": total_removed,
        "offsets": offsets_used,
    }


# ---------------------------------------------- versioned snapshots & zip bundle
def _history_slug(rel_path):
    """Filesystem-safe folder name under pica/staging/_history/ for a module
    or for the unnamed scratchpad (rel_path=None)."""
    if not rel_path:
        return "_scratchpad"
    clean = str(rel_path).replace("\\", "/").strip("/")
    if clean.lower().endswith(".py"):
        clean = clean[:-3]
    safe = "".join(c if (c.isalnum() or c in "-_.") else "__" for c in clean)
    return safe or "_scratchpad"


def history_root(staging_dir=None):
    return os.path.join(_staging_dir(staging_dir), HISTORY_DIR_NAME)


def history_dir_for(rel_path, staging_dir=None):
    return os.path.join(history_root(staging_dir), _history_slug(rel_path))


def logs_root(staging_dir=None):
    return os.path.join(_staging_dir(staging_dir), LOGS_DIR_NAME)


def logs_dir_for(rel_path, staging_dir=None):
    return os.path.join(logs_root(staging_dir), _history_slug(rel_path))


def write_run_log(rel_path, log_text, exit_code=None, action="Run", staging_dir=None):
    """Persist a timestamped forensic run log under pica/staging/_logs/<slug>/.
    Returns the absolute log file path."""
    from datetime import datetime
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "check" if action != "Run" else "run"
    ex = "running" if exit_code is None else f"exit{exit_code}"
    folder = logs_dir_for(rel_path, staging_dir)
    os.makedirs(folder, exist_ok=True)
    name = f"{stamp}_{tag}_{ex}.log"
    path = os.path.join(folder, name)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stamp}_{tag}_{ex}_{n}.log")
        n += 1
    _write_bytes(path, _unify_newlines(log_text or "").encode("utf-8"))
    return path


def list_run_logs(rel_path, staging_dir=None):
    """Sorted list of absolute forensic .log file paths for rel_path."""
    folder = logs_dir_for(rel_path, staging_dir)
    if not os.path.isdir(folder):
        return []
    return [
        os.path.join(folder, name)
        for name in sorted(os.listdir(folder))
        if name.lower().endswith(".log") and os.path.isfile(os.path.join(folder, name))
    ]


def append_audit_log(event, details="", staging_dir=None):
    """Append one forensic audit line to pica/staging/_logs/workbench_audit.log.
    Never raises so logging never blocks Workbench actions."""
    try:
        folder = logs_root(staging_dir)
        os.makedirs(folder, exist_ok=True)
        line = f"[{_now()[:23]}] {event}"
        if details:
            line += f"  |  {details}"
        with open(os.path.join(folder, "workbench_audit.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def list_snapshots(rel_path, staging_dir=None):
    """Ordered list of saved snapshot metadata dicts [v1, v2, ...] for rel_path
    (or None for the scratchpad)."""
    folder = history_dir_for(rel_path, staging_dir)
    if not os.path.isdir(folder):
        return []
    items = []
    for name in sorted(os.listdir(folder)):
        snap_dir = os.path.join(folder, name)
        meta_file = os.path.join(snap_dir, "snapshot.json")
        if not os.path.isdir(snap_dir) or not os.path.isfile(meta_file):
            continue
        try:
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
            if not isinstance(meta, dict):
                continue
        except (OSError, ValueError):
            continue
        meta["dir_name"] = name
        meta["dir_path"] = snap_dir
        items.append(meta)
    items.sort(key=lambda m: (int(m.get("version") or 0), m.get("dir_name", "")))
    return items


def read_snapshot(rel_path, dir_name, staging_dir=None):
    """Load one snapshot's metadata, code, note, diffs, and run log."""
    base = os.path.abspath(history_dir_for(rel_path, staging_dir))
    snap_dir = os.path.normpath(os.path.join(base, str(dir_name)))
    try:
        inside = os.path.commonpath([base, snap_dir]) == base and snap_dir != base
    except ValueError:
        inside = False
    if not inside or not os.path.isdir(snap_dir):
        raise StagingError(f"Snapshot not found: {dir_name}")

    def _read_opt(fname):
        p = os.path.join(snap_dir, fname)
        if not os.path.isfile(p):
            return ""
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    meta_raw = _read_opt("snapshot.json")
    try:
        meta = json.loads(meta_raw) if meta_raw else {}
    except ValueError:
        meta = {}
    meta["dir_name"] = os.path.basename(snap_dir)
    meta["dir_path"] = snap_dir
    return {
        "meta": meta,
        "code": _read_opt("code.py"),
        "note": _read_opt("note.txt"),
        "diff_vs_prev": _read_opt("diff_vs_prev.patch"),
        "diff_vs_ref": _read_opt("diff_vs_ref.patch"),
        "run_output": _read_opt("run_output.log"),
    }


def save_snapshot(rel_path, code_text, note="", compare_path=None,
                  run_output="", exit_code=None, based_on_key=None,
                  staging_dir=None):
    """Save a numbered iteration snapshot (v001, v002, ...) under
    pica/staging/_history/<module_slug>/ containing code, note, incremental
    diff vs previous snapshot, diff vs reference file, and captured run log."""
    import difflib
    from datetime import datetime

    code_text = _unify_newlines(code_text or "")
    note_text = _unify_newlines(note or "").strip()
    log_text = _unify_newlines(run_output or "")

    existing = list_snapshots(rel_path, staging_dir)
    next_ver = (max((int(m.get("version") or 0) for m in existing), default=0) + 1)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dir_name = f"v{next_ver:03d}_{stamp}"
    folder = history_dir_for(rel_path, staging_dir)
    snap_dir = os.path.join(folder, dir_name)
    while os.path.exists(snap_dir):
        dir_name = dir_name + "_1"
        snap_dir = os.path.join(folder, dir_name)

    # Incremental diff against the immediately preceding snapshot.
    diff_prev = ""
    if existing:
        prev = read_snapshot(rel_path, existing[-1]["dir_name"], staging_dir)
        prev_label = f"a/v{existing[-1].get('version', next_ver - 1)}"
        cur_label = f"b/v{next_ver}"
        out = []
        for line in difflib.unified_diff(
                _diff_lines(prev["code"]), _diff_lines(code_text),
                fromfile=prev_label, tofile=cur_label):
            out.append(line if line.endswith("\n")
                       else line + "\n\\ No newline at end of file\n")
        diff_prev = "".join(out)

    # Diff against stock / chosen reference file if available.
    diff_ref = ""
    resolved_compare = None
    if compare_path:
        try:
            resolved_compare = resolve_compare_path(compare_path)
            if os.path.isfile(resolved_compare):
                label = f"b/pica/staging/{rel_path}" if rel_path else "b/scratchpad"
                diff_ref = compute_unified_diff(code_text, label, resolved_compare)
        except StagingError:
            diff_ref = ""

    syn = check_syntax(code_text, rel_path or "<scratchpad>")
    meta = {
        "version": next_ver,
        "label": f"v{next_ver}",
        "timestamp": _now(),
        "rel_path": rel_path,
        "based_on_key": based_on_key,
        "compare_path": resolved_compare,
        "syntax_ok": bool(syn.ok),
        "syntax_detail": syn.describe(),
        "exit_code": exit_code,
        "note": note_text,
        "code_sha256": _sha256(code_text.encode("utf-8")),
        "has_log": bool(log_text.strip()),
        "has_diff_prev": bool(diff_prev),
        "has_diff_ref": bool(diff_ref),
    }

    try:
        os.makedirs(snap_dir, exist_ok=True)
        _write_bytes(os.path.join(snap_dir, "code.py"), code_text.encode("utf-8"))
        _write_bytes(os.path.join(snap_dir, "note.txt"),
                     (note_text + ("\n" if note_text else "")).encode("utf-8"))
        if diff_prev:
            _write_bytes(os.path.join(snap_dir, "diff_vs_prev.patch"),
                         diff_prev.encode("utf-8"))
        if diff_ref:
            _write_bytes(os.path.join(snap_dir, "diff_vs_ref.patch"),
                         diff_ref.encode("utf-8"))
        if log_text.strip():
            _write_bytes(os.path.join(snap_dir, "run_output.log"),
                         log_text.encode("utf-8"))
        _write_bytes(
            os.path.join(snap_dir, "snapshot.json"),
            (json.dumps(meta, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"),
        )
    except OSError as e:
        raise StagingError(f"Could not save snapshot:\n{e}") from e

    meta["dir_name"] = dir_name
    meta["dir_path"] = snap_dir
    return meta


def export_context_zip(zip_path, rel_path=None, current_code=None,
                       current_note="", compare_path=None, run_output="",
                       exit_code=None, staging_dir=None, include_all=False):
    """Export a reproducible .zip bundle containing current code, notes, diffs,
    run logs, and all numbered iteration snapshots (v1..vN) plus SUMMARY.md."""
    import platform
    import zipfile

    try:
        from pica import __version__ as pica_version
    except ImportError:
        pica_version = "unknown"

    zip_path = os.path.abspath(str(zip_path))
    if not zip_path.lower().endswith(".zip"):
        zip_path += ".zip"
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)

    summary_data = {
        "exported_at": _now(),
        "pica_version": pica_version,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "include_all": bool(include_all),
        "modules": [],
    }
    md_lines = [
        "# PICA Module Workbench — Reproducible Context Bundle",
        "",
        f"- **Exported:** {summary_data['exported_at']}",
        f"- **PICA:** {pica_version}  |  **Python:** {summary_data['python_version']} ({summary_data['platform']})",
        "",
    ]

    def _add_module_section(zf, mod_rel, code_txt, note_txt, cmp_path, log_txt,
                            ex_code, prefix):
        meta = get_module(mod_rel, staging_dir) if mod_rel else None
        snaps = list_snapshots(mod_rel, staging_dir)
        if code_txt is None and mod_rel:
            p = staged_path(mod_rel, staging_dir)
            if p and os.path.isfile(p):
                code_txt = read_source(p)[0]
        code_txt = _unify_newlines(code_txt or "")
        note_txt = _unify_newlines(note_txt if note_txt is not None else (
            (meta or {}).get("notes") or "")).strip()
        log_txt = _unify_newlines(log_txt or "")
        syn = check_syntax(code_txt, mod_rel or "<scratchpad>")

        diff_ref = ""
        resolved_cmp = None
        if cmp_path:
            try:
                resolved_cmp = resolve_compare_path(cmp_path)
                if os.path.isfile(resolved_cmp):
                    lbl = f"b/pica/staging/{mod_rel}" if mod_rel else "b/scratchpad"
                    diff_ref = compute_unified_diff(code_txt, lbl, resolved_cmp)
            except StagingError:
                diff_ref = ""

        # Current state files.
        zf.writestr(f"{prefix}current/code.py", code_txt.encode("utf-8"))
        zf.writestr(f"{prefix}current/note.txt",
                    (note_txt + ("\n" if note_txt else "")).encode("utf-8"))
        if diff_ref:
            zf.writestr(f"{prefix}current/diff_vs_ref.patch", diff_ref.encode("utf-8"))
        if log_txt.strip():
            zf.writestr(f"{prefix}current/run_output.log", log_txt.encode("utf-8"))

        # History snapshots.
        snap_summaries = []
        for s in snaps:
            dname = s["dir_name"]
            data = read_snapshot(mod_rel, dname, staging_dir)
            h_prefix = f"{prefix}history/{dname}/"
            zf.writestr(h_prefix + "code.py", data["code"].encode("utf-8"))
            zf.writestr(h_prefix + "note.txt", data["note"].encode("utf-8"))
            if data["diff_vs_prev"]:
                zf.writestr(h_prefix + "diff_vs_prev.patch",
                            data["diff_vs_prev"].encode("utf-8"))
            if data["diff_vs_ref"]:
                zf.writestr(h_prefix + "diff_vs_ref.patch",
                            data["diff_vs_ref"].encode("utf-8"))
            if data["run_output"].strip():
                zf.writestr(h_prefix + "run_output.log",
                            data["run_output"].encode("utf-8"))
            clean_s = {k: v for k, v in s.items() if k != "dir_path"}
            zf.writestr(h_prefix + "snapshot.json",
                        (json.dumps(clean_s, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            snap_summaries.append(clean_s)

        # Persistent forensic run logs for this module.
        saved_logs = list_run_logs(mod_rel, staging_dir)
        for lp in saved_logs:
            try:
                zf.write(lp, f"{prefix}logs/{os.path.basename(lp)}")
            except OSError:
                pass

        entry = {
            "rel_path": mod_rel or "(scratchpad)",
            "display_name": (meta or {}).get("display_name") or (mod_rel or "Scratchpad"),
            "based_on_key": (meta or {}).get("based_on_key"),
            "override_active": bool((meta or {}).get("override_active")),
            "compare_path": resolved_cmp,
            "syntax_ok": bool(syn.ok),
            "syntax_detail": syn.describe(),
            "exit_code": ex_code,
            "note": note_txt,
            "snapshots": snap_summaries,
        }
        summary_data["modules"].append(entry)

        md_lines.append(f"## {entry['display_name']} (`{entry['rel_path']}`)")
        if entry["based_on_key"]:
            md_lines.append(f"- **Based on stock module:** {entry['based_on_key']} (override {'ON' if entry['override_active'] else 'OFF'})")
        if resolved_cmp:
            md_lines.append(f"- **Reference diff file:** `{resolved_cmp}`")
        md_lines.append(f"- **Current syntax:** {entry['syntax_detail']}")
        if ex_code is not None:
            md_lines.append(f"- **Last exit code:** {ex_code}")
        if note_txt:
            md_lines.append(f"- **Current notes:** {note_txt}")
        if snap_summaries:
            md_lines.append("")
            md_lines.append("| Version | Timestamp | Syntax | Exit | Note |")
            md_lines.append("| --- | --- | --- | --- | --- |")
            for s in snap_summaries:
                st = "OK" if s.get("syntax_ok") else s.get("syntax_detail", "ERR")
                ex = "-" if s.get("exit_code") is None else str(s.get("exit_code"))
                nt = (s.get("note") or "").replace("\n", " ").replace("|", "/")
                md_lines.append(f"| {s.get('label', s['dir_name'])} | {s.get('timestamp', '')[:19]} | {st} | {ex} | {nt} |")
        md_lines.append("")

    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if include_all:
                mods = discover_modules(staging_dir)
                for m in mods:
                    r = m["rel_path"]
                    is_cur = (r == rel_path)
                    _add_module_section(
                        zf, r,
                        current_code if is_cur else None,
                        current_note if is_cur else m.get("notes", ""),
                        compare_path if is_cur else m.get("diff_target_path"),
                        run_output if is_cur else "",
                        exit_code if is_cur else None,
                        f"modules/{_history_slug(r)}/",
                    )
                if list_snapshots(None, staging_dir) or (rel_path is None and (current_code or "").strip()):
                    _add_module_section(
                        zf, None,
                        current_code if rel_path is None else "",
                        current_note if rel_path is None else "",
                        compare_path if rel_path is None else None,
                        run_output if rel_path is None else "",
                        exit_code if rel_path is None else None,
                        "modules/_scratchpad/",
                    )
                mp = manifest_path(staging_dir)
                if os.path.isfile(mp):
                    zf.write(mp, "manifest.json")
            else:
                _add_module_section(
                    zf, rel_path, current_code, current_note,
                    compare_path, run_output, exit_code, "",
                )
            audit_path = os.path.join(logs_root(staging_dir), "workbench_audit.log")
            if os.path.isfile(audit_path):
                try:
                    zf.write(audit_path, "logs/workbench_audit.log")
                except OSError:
                    pass
            zf.writestr("bundle_summary.json",
                        (json.dumps(summary_data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
            zf.writestr("SUMMARY.md", ("\n".join(md_lines) + "\n").encode("utf-8"))
    except OSError as e:
        raise StagingError(f"Could not create zip bundle:\n{e}") from e

    return zip_path, summary_data
