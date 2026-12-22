"""Repo-wide regression guards across PICA's source tree, launchers, and docs.

Covers three invariant groups without importing Tk windows or touching hardware:
  1. `identify_resources()` contract guards (AST scan over `pica/**/*.py`;
     scopes to `identify_resources()` methods rather than `_scan_visa` helpers):
     - never embeds a case-insensitive `"error:"` string literal in its body
     - every `open_resource()` handle is either managed by `with` or enclosed
       in a `try` block whose `finally` closes that exact handle variable
     - skips secondary GPIB addresses in CCR and Lake Shore `T_Control_*` GUIs
  2. Self-contained GUI guard (AST scan over `pica/**/*_GUI.py`):
     - zero `from pica...`, `import pica.<submod>`, relative (`from .`), or
       `importlib.import_module("pica...")` cross-imports across all GUI modules
       (bare `import pica` / `import pica as _pica_pkg` for version/path lookup
       and explicitly allow-listed zero-dependency leaf helpers in
       `ALLOWED_CROSS_IMPORT_TARGETS`, currently only `pica.logo`, remain allowed)
  3. Launcher, registry, and documentation drift guards:
     - `main_v2.CATALOG` / `QUICK_CATALOG` agree with `PICALauncherV2.SCRIPT_PATHS`,
       `module_info.MODULE_INFO`, and `cli.ALL_GUI_MODULES` (deliberately
       reinforces wiring/registry checks alongside QUICK ⊆ CATALOG & MODULE_INFO)
     - discovered `*_CCR*_GUI.py` files match `tests/test_ccr_modules.py`,
       `tests/parameter_api_test_support.py`, and `pica/utils/PICA_Console_GUI.py`
     - every `pica/.../*.py` path and `python -m pica....` module referenced in
       `README.md` and `docs/User_Manual.md` exists on disk
     - `docs/User_Manual.md` Quick Select section reflects current DC
       Resistance names from `main_v2.QUICK_CATALOG`
     - `CHANGELOG.md` `[Unreleased]` `"all N CCR modules"` claims match disk

Runs under pytest or plain Python: `python -B tests/test_repo_wide_guards.py`
"""
import ast
import functools
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PICA_DIR = ROOT / "pica"
STAGING_DIR = PICA_DIR / "staging"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _is_staged(path):
    """True when `path` lives inside untracked/gitignored `pica/staging/`."""
    return STAGING_DIR in path.parents

# Documented allow-list for *_GUI.py modules permitted to cross-import pica.*.
# Every PICA measurement module is self-contained. The Module Workbench is part
# of the launcher rather than a module: both have to read pica/staging/ by the
# same rules (pica/staging_manager.py).
ALLOWED_CROSS_IMPORT_GUIS = frozenset({"pica/utils/Module_Workbench_GUI.py"})

# Documented allow-list of zero-dependency leaf modules under `pica.*` that
# `*_GUI.py` modules are permitted to import.
#
# Why `pica.logo` is explicitly allowed while all other `pica.*` cross-imports
# remain strictly blocked:
#   1. Leaf module / zero dependencies: `pica/logo.py` imports only Python
#      stdlib `os` and `sys` at import time (no Tk, Pillow, VISA, or other
#      `pica.*` modules), so it adds zero startup overhead and cannot pull in
#      launcher or instrument code.
#   2. Standalone portability preserved: GUI modules import `pica.logo` inside
#      a `try/except` with a built-in walk-up fallback (`_pica_logo_path()`),
#      so copying any `*_GUI.py` file outside the repo still runs standalone.
#   3. Strict guard intact: every other `from pica.*` / `import pica.*` import
#      (e.g. `pica.main`, `pica.utils`, `pica.keithley`) is still rejected.
ALLOWED_CROSS_IMPORT_TARGETS = frozenset({"pica.logo"})


def _rel(path):
    return path.relative_to(ROOT).as_posix()


def _read(path):
    return path.read_text(encoding="utf-8-sig")


_CROSS_IMPORT_PREFILTER_RE = re.compile(
    r"\bfrom\s+(?:pica\b|\.)|\bimport\b[^\n#]*\bpica\.|\bimport_module\b"
)


@functools.lru_cache(maxsize=1)
def _scan_pica_ast():
    """Single-pass AST scan of relevant `.py` files under `pica/`.

    Skips full AST parsing for files that neither define `identify_resources`
    nor match the cross-import prefilter regex, while still verifying every
    candidate with `ast.parse`.
    """
    identify_defs = []   # (rel_path, FunctionDef | AsyncFunctionDef)
    gui_cross_imports = []  # (rel_path, lineno, description)
    gui_files = []       # rel_path

    for path in sorted(PICA_DIR.rglob("*.py")):
        if _is_staged(path):
            continue
        rel = _rel(path)
        is_gui = path.name.endswith("_GUI.py")
        if is_gui:
            gui_files.append(rel)

        src = _read(path)
        has_identify = "def identify_resources" in src
        maybe_cross_import = is_gui and bool(_CROSS_IMPORT_PREFILTER_RE.search(src))
        if not has_identify and not maybe_cross_import:
            continue

        tree = ast.parse(src, filename=rel)
        if has_identify:
            for node in ast.walk(tree):
                if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == "identify_resources"):
                    identify_defs.append((rel, node))

        if maybe_cross_import:
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if node.level > 0:
                        dots = "." * node.level
                        gui_cross_imports.append(
                            (rel, node.lineno, f"from {dots}{mod} import ...")
                        )
                    elif (mod == "pica" or mod.startswith("pica.")) and mod not in ALLOWED_CROSS_IMPORT_TARGETS:
                        gui_cross_imports.append(
                            (rel, node.lineno, f"from {mod} import ...")
                        )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("pica.") and alias.name not in ALLOWED_CROSS_IMPORT_TARGETS:
                            gui_cross_imports.append(
                                (rel, node.lineno, f"import {alias.name}")
                            )
                elif isinstance(node, ast.Call):
                    fn = node.func
                    is_import_module = (
                        (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
                        or (isinstance(fn, ast.Name) and fn.id == "import_module")
                    )
                    if is_import_module:
                        mod_arg = None
                        pkg_arg = None
                        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            mod_arg = node.args[0].value
                        if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                            pkg_arg = node.args[1].value
                        for kw in node.keywords:
                            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                if kw.arg == "name":
                                    mod_arg = kw.value.value
                                elif kw.arg == "package":
                                    pkg_arg = kw.value.value
                        bad_mod = mod_arg and (mod_arg == "pica" or mod_arg.startswith("pica."))
                        bad_pkg = pkg_arg and (pkg_arg == "pica" or pkg_arg.startswith("pica."))
                        if bad_mod or bad_pkg:
                            gui_cross_imports.append(
                                (rel, node.lineno, f"import_module({mod_arg!r}, package={pkg_arg!r})")
                            )

    return tuple(identify_defs), tuple(gui_files), tuple(gui_cross_imports)


def _discover_ccr_guis():
    # Explicit case-sensitive check so Windows and Linux match identically.
    return {
        _rel(path)
        for path in sorted(PICA_DIR.rglob("*.py"))
        if not _is_staged(path)
        and "_CCR" in path.name and path.name.endswith("_GUI.py")
    }


def _extract_module_assign(path, name):
    """Safely evaluate a top-level literal assignment from a Python file."""
    tree = ast.parse(_read(path), filename=_rel(path))
    for node in tree.body:
        value = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                value = node.value
        if value is not None:
            try:
                return ast.literal_eval(value)
            except (ValueError, SyntaxError) as exc:
                raise AssertionError(
                    f"{_rel(path)}:{node.lineno} {name!r} is not a static literal: {exc}"
                ) from exc
    raise AssertionError(f"{_rel(path)} does not define top-level {name!r}")


def _build_parent_map(root):
    parents = {}
    for node in ast.walk(root):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _in_try_body(node, try_node, parents):
    """Return True when `node` sits inside `try_node.body` (not handlers/finally)."""
    body_roots = set(try_node.body)
    cur = node
    while cur is not None and cur is not try_node:
        if cur in body_roots:
            return True
        cur = parents.get(cur)
    return False


def _finalbody_closes_var(try_node, var_name):
    if var_name is None:
        return False
    for stmt in try_node.finalbody:
        for inner in ast.walk(stmt):
            if (isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "close"
                    and isinstance(inner.func.value, ast.Name)
                    and inner.func.value.id == var_name):
                return True
    return False


# ---------------------------------------------------------------------------
# 1. Repo-wide identify_resources() contract guards
# ---------------------------------------------------------------------------

def test_identify_resources_never_returns_error_prefix():
    identify_defs, _, _ = _scan_pica_ast()
    assert len(identify_defs) >= 30, (
        f"Expected >= 30 identify_resources() defs under pica/, found {len(identify_defs)}"
    )

    offenders = []
    for rel, func in identify_defs:
        body = func.body
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            body = body[1:]
        for stmt in body:
            for sub in ast.walk(stmt):
                if (isinstance(sub, ast.Constant)
                        and isinstance(sub.value, str)
                        and "error:" in sub.value.lower()):
                    offenders.append(f"{rel}:{sub.lineno}: {sub.value!r}")

    assert not offenders, (
        "identify_resources() body must not embed case-insensitive 'error:' literals "
        "(silent/unrelated instruments should not look like errors):\n  "
        + "\n  ".join(offenders)
    )


def test_identify_resources_closes_visa_handles_in_finally():
    identify_defs, _, _ = _scan_pica_ast()
    assert len(identify_defs) >= 30, (
        f"Expected >= 30 identify_resources() defs under pica/, found {len(identify_defs)}"
    )

    checked = 0
    offenders = []
    for rel, func in identify_defs:
        open_calls = [
            sub for sub in ast.walk(func)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "open_resource"
        ]
        if not open_calls:
            continue
        checked += 1
        parents = _build_parent_map(func)

        for call in open_calls:
            parent = parents.get(call)
            # Context manager `with rm.open_resource(...) as inst:` closes automatically.
            if isinstance(parent, ast.withitem):
                continue

            var_name = None
            if (isinstance(parent, ast.Assign)
                    and len(parent.targets) == 1
                    and isinstance(parent.targets[0], ast.Name)):
                var_name = parent.targets[0].id
            elif (isinstance(parent, ast.AnnAssign)
                    and isinstance(parent.target, ast.Name)):
                var_name = parent.target.id

            closed_in_enclosing_finally = False
            cur = parent
            while cur is not None and cur is not func:
                if (isinstance(cur, ast.Try)
                        and cur.finalbody
                        and _in_try_body(call, cur, parents)
                        and _finalbody_closes_var(cur, var_name)):
                    closed_in_enclosing_finally = True
                    break
                cur = parents.get(cur)

            if not closed_in_enclosing_finally:
                offenders.append(
                    f"{rel}:{call.lineno} (handle={var_name or '<unassigned>'})"
                )

    assert checked >= 30, (
        f"Expected >= 30 identify_resources() defs calling open_resource, found {checked}"
    )
    assert not offenders, (
        "open_resource() in identify_resources() must be managed via `with` or "
        "inside a try-body whose finally closes that handle:\n  "
        + "\n  ".join(offenders)
    )


def test_ccr_and_lakeshore_tcontrol_identify_skips_secondary_gpib():
    identify_defs, _, _ = _scan_pica_ast()
    helpers = {"_is_secondary_gpib", "_order_probe_addresses"}

    checked = 0
    offenders = []
    for rel, func in identify_defs:
        path = pathlib.PurePosixPath(rel)
        is_target = (
            "_CCR" in path.name
            or (path.parent.as_posix() == "pica/lakeshore"
                and path.name.startswith("T_Control_"))
        )
        if not is_target:
            continue
        checked += 1

        uses_helper = False
        for sub in ast.walk(func):
            if isinstance(sub, ast.Name) and sub.id in helpers:
                uses_helper = True
                break
            if isinstance(sub, ast.Attribute) and sub.attr in helpers:
                uses_helper = True
                break
        if not uses_helper:
            offenders.append(f"{rel}:{func.lineno}")

    assert checked >= 20, (
        f"Expected >= 20 CCR / Lake Shore T_Control identify_resources() defs, found {checked}"
    )
    assert not offenders, (
        "CCR and Lake Shore T_Control identify_resources() must skip GPIB "
        "secondary addresses via _is_secondary_gpib or _order_probe_addresses:\n  "
        + "\n  ".join(offenders)
    )


# ---------------------------------------------------------------------------
# 2. Repo-wide self-contained GUI guard
# ---------------------------------------------------------------------------

def test_gui_modules_never_cross_import_pica():
    _, gui_files, gui_cross_imports = _scan_pica_ast()
    assert len(gui_files) >= 80, (
        f"Expected >= 80 *_GUI.py files under pica/, found {len(gui_files)}"
    )

    offenders = [
        f"{rel}:{lineno}: {desc}"
        for rel, lineno, desc in gui_cross_imports
        if rel not in ALLOWED_CROSS_IMPORT_GUIS
    ]
    assert not offenders, (
        "GUI modules must remain self-contained (no `from pica...`, `import pica.*`, "
        "relative imports, or `importlib.import_module('pica...')`, except "
        f"allow-listed leaf targets {sorted(ALLOWED_CROSS_IMPORT_TARGETS)}):\n  "
        + "\n  ".join(offenders)
    )


# ---------------------------------------------------------------------------
# 3. Launcher, registry, and documentation drift guards
# ---------------------------------------------------------------------------

def test_launcher_v2_catalogs_agree_with_scripts_and_module_info():
    from pica import cli, main_v2, module_info

    script_paths = main_v2.PICALauncherV2.SCRIPT_PATHS
    catalog_keys = {
        key
        for section in main_v2.CATALOG
        for (_label, key, _family) in section["modules"]
    }
    quick_keys = {
        proto["key"]
        for cat in main_v2.QUICK_CATALOG
        for mod in cat["modules"]
        for proto in mod["protocols"]
    }

    assert len(catalog_keys) >= 100
    assert len(quick_keys) >= 80
    assert len(cli.ALL_GUI_MODULES) >= 100

    missing_from_catalog = sorted(quick_keys - catalog_keys)
    assert not missing_from_catalog, (
        f"QUICK_CATALOG keys missing from CATALOG: {missing_from_catalog}"
    )

    missing_scripts = sorted(
        key for key in (catalog_keys | quick_keys)
        if key not in script_paths
    )
    assert not missing_scripts, (
        f"Launcher v2 catalog keys missing from SCRIPT_PATHS: {missing_scripts}"
    )

    broken_script_files = sorted(
        f"{key} -> {script_paths[key]}"
        for key in script_paths
        if not pathlib.Path(script_paths[key]).is_file()
    )
    assert not broken_script_files, (
        "Launcher v2 catalog script paths do not exist on disk:\n  "
        + "\n  ".join(broken_script_files)
    )

    missing_info = sorted(catalog_keys - set(module_info.MODULE_INFO))
    assert not missing_info, (
        f"CATALOG keys missing hover-card entries in module_info.MODULE_INFO: {missing_info}"
    )

    missing_cli_files = sorted(
        mod for mod in cli.ALL_GUI_MODULES
        if not ROOT.joinpath(*mod.split(".")).with_suffix(".py").is_file()
    )
    assert not missing_cli_files, (
        "cli.ALL_GUI_MODULES entries missing on disk:\n  "
        + "\n  ".join(missing_cli_files)
    )


def test_all_ccr_guis_on_disk_are_covered_by_ccr_and_parameter_api_tests():
    disk_ccr = _discover_ccr_guis()
    assert len(disk_ccr) >= 18, (
        f"Expected >= 18 *_CCR*_GUI.py files under pica/, found {len(disk_ccr)}"
    )

    ccr_test_path = ROOT / "tests" / "test_ccr_modules.py"
    ccr_test_set = set(_extract_module_assign(ccr_test_path, "CCR_FILES")) | set(
        _extract_module_assign(ccr_test_path, "STEP_SCAN_FILES")
    )
    assert ccr_test_set == disk_ccr, (
        f"tests/test_ccr_modules.py mismatch: "
        f"missing={sorted(disk_ccr - ccr_test_set)}, "
        f"extra={sorted(ccr_test_set - disk_ccr)}"
    )

    param_api_path = ROOT / "tests" / "parameter_api_test_support.py"
    param_api_set = {
        rel for rel, _cls in _extract_module_assign(param_api_path, "CCR_MODULES")
    }
    assert param_api_set == disk_ccr, (
        f"tests/parameter_api_test_support.py mismatch: "
        f"missing={sorted(disk_ccr - param_api_set)}, "
        f"extra={sorted(param_api_set - disk_ccr)}"
    )

    console_path = PICA_DIR / "utils" / "PICA_Console_GUI.py"
    console_set = {
        f"pica/{rel}"
        for rel, _title in _extract_module_assign(console_path, "CCR_MODULES").values()
    }
    assert console_set == disk_ccr, (
        f"pica/utils/PICA_Console_GUI.py mismatch: "
        f"missing={sorted(disk_ccr - console_set)}, "
        f"extra={sorted(console_set - disk_ccr)}"
    )


def test_docs_script_paths_exist_on_disk():
    file_pat = re.compile(r"pica/[A-Za-z0-9_./-]+\.py")
    mod_pat = re.compile(r"python3?\s+-m\s+(pica(?:\.[A-Za-z0-9_]+)+)")
    checked_files = set()
    checked_mods = set()
    missing = []

    for doc_rel in ("README.md", "docs/User_Manual.md"):
        text = _read(ROOT / doc_rel)
        for ref in sorted(set(file_pat.findall(text))):
            checked_files.add(ref)
            if not (ROOT / ref).is_file():
                missing.append(f"{doc_rel}: {ref}")
        for mod in sorted(set(mod_pat.findall(text))):
            checked_mods.add(mod)
            mod_path = ROOT.joinpath(*mod.split(".")).with_suffix(".py")
            pkg_init = ROOT.joinpath(*mod.split("."), "__init__.py")
            if not mod_path.is_file() and not pkg_init.is_file():
                missing.append(f"{doc_rel}: python -m {mod}")

    assert len(checked_files) > 10, (
        f"Expected > 10 pica/.../*.py references in docs, found {len(checked_files)}"
    )
    assert len(checked_mods) >= 3, (
        f"Expected >= 3 `python -m pica.*` references in docs, found {len(checked_mods)}"
    )
    assert not missing, (
        "Documentation references missing script/module paths:\n  " + "\n  ".join(missing)
    )


def test_user_manual_quick_select_matches_launcher_v2_dc_categories():
    from pica import main_v2

    manual = _read(ROOT / "docs/User_Manual.md")
    start_anchor = "**Quick Select (the main screen).**"
    end_anchor = "**Advanced Options (`Ctrl+Shift+A`"
    assert start_anchor in manual, (
        f"docs/User_Manual.md missing expected Quick Select anchor {start_anchor!r}"
    )
    start = manual.index(start_anchor)
    assert end_anchor in manual[start:], (
        f"docs/User_Manual.md missing expected Advanced Options anchor {end_anchor!r}"
    )
    end = manual.index(end_anchor, start)
    section = re.sub(r"\s+", " ", manual[start:end])

    dc_cat = next(
        (cat for cat in main_v2.QUICK_CATALOG if cat["category"] == "DC Resistance"),
        None,
    )
    assert dc_cat is not None, (
        "main_v2.QUICK_CATALOG no longer defines a 'DC Resistance' category"
    )
    dc_module_names = [mod["name"] for mod in dc_cat["modules"]]
    assert len(dc_module_names) >= 5, (
        f"Expected >= 5 DC Resistance modules in QUICK_CATALOG, got {dc_module_names}"
    )
    for raw_name in dc_module_names:
        # Strip range-only parentheticals like "(10 nΩ – 100 MΩ)" while keeping
        # identifying parentheticals like "(K6221 + K2182)".
        term = re.sub(r"\s*\([^)]*\u03a9[^)]*\)$", "", raw_name).strip()
        assert term in section, (
            f"docs/User_Manual.md Quick Select is missing current DC Resistance label "
            f"{term!r} (from QUICK_CATALOG {raw_name!r})"
        )


def test_changelog_unreleased_ccr_count_not_stale():
    actual = len(_discover_ccr_guis())
    changelog = _read(ROOT / "CHANGELOG.md")
    # Deliberately passes when a release has just emptied/removed [Unreleased].
    if "## [Unreleased]" not in changelog:
        return
    unreleased = changelog.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]

    matches = list(re.finditer(r"\ball\s+(\d+)\s+CCR\s+modules\b", unreleased, re.IGNORECASE))
    stale = [
        f"{m.group(0)!r} (expected {actual})"
        for m in matches
        if int(m.group(1)) != actual
    ]
    assert not stale, (
        "CHANGELOG.md [Unreleased] CCR module count is out of date: "
        + ", ".join(stale)
    )


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok  ", name)
