"""Helpers to prevent mocked-tkinter imports from leaking onto pica packages.

When a test imports a submodule like ``pica.utils.Module_Workbench_GUI`` inside
``unittest.mock.patch.dict("sys.modules", ...)``, Python binds the imported
module object as an attribute on the already-loaded parent package
(``pica.utils``). Restoring ``sys.modules`` on exit removes the entry from
``sys.modules``, but leaves the stale attribute attached to ``pica.utils``, so a
subsequent ``from pica.utils import Module_Workbench_GUI`` returns the mocked
module instead of importing a fresh one with real ``tkinter``.
"""
import contextlib
import importlib.machinery
import sys
import types
from unittest.mock import MagicMock


def make_pil_stub():
    """A MagicMock stand-in for Pillow that ``importlib.util.find_spec`` accepts.

    Modules probe Pillow with ``find_spec("PIL")``, which raises ValueError for
    a ``sys.modules`` entry without a ``__spec__``. Real Pillow always has one.
    """
    stub = MagicMock()
    stub.__spec__ = importlib.machinery.ModuleSpec("PIL", loader=None)
    return stub


def snapshot_pica_pkg_submodules():
    """Record ModuleType attributes on every currently loaded pica package."""
    snap = {}
    for name, mod in list(sys.modules.items()):
        if (name == "pica" or name.startswith("pica.")) and hasattr(mod, "__path__"):
            snap[name] = {
                k: v for k, v in mod.__dict__.items()
                if isinstance(v, types.ModuleType)
            }
    return snap


def restore_pica_pkg_submodules(snap):
    """Undo submodule attributes bound onto pica packages while tkinter was mocked."""
    for name, orig_submods in snap.items():
        pkg = sys.modules.get(name)
        if pkg is None:
            continue
        for k, v in list(pkg.__dict__.items()):
            if isinstance(v, types.ModuleType) and k not in orig_submods:
                delattr(pkg, k)
        for k, v in orig_submods.items():
            if pkg.__dict__.get(k) is not v:
                setattr(pkg, k, v)


@contextlib.contextmanager
def preserve_pica_pkg_submodules():
    """Context manager wrapping ``patch.dict('sys.modules', ...)`` in GUI mock fixtures.

    Exit runs after ``patch.dict`` restores ``sys.modules`` so parent package
    attributes are reconciled against the restored module table.
    """
    snap = snapshot_pica_pkg_submodules()
    try:
        yield
    finally:
        restore_pica_pkg_submodules(snap)
