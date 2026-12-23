"""Every E4980A program names the :FETC? status and says what to do (log text)."""

import ast
import glob
import os

import pytest

KEYSIGHT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                        "pica", "keysight")
PATHS = sorted(glob.glob(os.path.join(KEYSIGHT, "**", "*E4980A*.py"), recursive=True))
OWN_TEXT = ("_CCR_", "CV_KE4980A")          # these keep their own STATUS_TEXT table
NO_POINT_WARNING = ("Correction_OpenShort",)


def _source(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _helper(path):
    """The module's own status table and function, without importing its GUI."""
    keep = [n for n in ast.parse(_source(path)).body
            if (isinstance(n, ast.FunctionDef) and n.name == "e4980a_status_note")
            or (isinstance(n, ast.Assign) and
                getattr(n.targets[0], "id", "") == "E4980A_STATUS_NOTES")]
    assert len(keep) == 2, os.path.basename(path)
    space = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), path, "exec"), space)
    return space["e4980a_status_note"]


@pytest.mark.parametrize("path", PATHS, ids=os.path.basename)
def test_status_is_explained_with_advice(path):
    name, src = os.path.basename(path), _source(path)
    assert "overload/ALC issue" not in src and "check manual\")" not in src
    if name.startswith(NO_POINT_WARNING):
        return
    assert "p. 265" in src and "lower the AC voltage" in src
    if any(k in name for k in OWN_TEXT):
        return
    note = _helper(path)
    assert "signal source overloaded" in note(3) and "lower the AC voltage" in note(3)
    assert "ALC unable to regulate" in note(4) and "turn ALC off" in note(4)
    assert "overload" in note(1) and "check cables" in note(1)
    assert note(0, overload=True) == note(1)
    assert "not in the manual" in note(2)
    assert src.count("e4980a_status_note(") >= 2      # defined and used


def test_the_copied_helper_is_the_same_everywhere():
    texts = {ast.dump(n) for p in PATHS for n in ast.parse(_source(p)).body
             if isinstance(n, ast.FunctionDef) and n.name == "e4980a_status_note"}
    assert len(texts) == 1
