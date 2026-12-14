"""Launcher v2 "Recently used" list: pica/local_data/recent_modules.json.

The launcher must never depend on the file: missing, corrupt, hand-edited or
unwritable, it reads as an empty list and launching still works.
Runs under pytest, or directly: python tests/test_launcher_v2_recent.py
"""
import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load_launcher():
    spec = importlib.util.spec_from_file_location(
        "pica_main_v2_recent", os.path.join(REPO_ROOT, "pica", "main_v2.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()
NOW = datetime(2026, 12, 15, 12, 0, 0)


def _path():
    return os.path.join(tempfile.mkdtemp(), "local_data", "recent_modules.json")


def test_the_file_lives_in_the_local_data_folder():
    assert launcher.RECENT_FILE == os.path.join(
        launcher.LOCAL_DATA_DIR, "recent_modules.json")
    assert os.path.basename(launcher.LOCAL_DATA_DIR) == "local_data"
    ignore = open(os.path.join(REPO_ROOT, ".gitignore"), encoding="utf-8").read()
    assert "pica/local_data/" in ignore.splitlines()


def test_a_missing_file_and_folder_read_as_empty():
    assert launcher.load_recent(_path()) == []


def test_corrupt_or_odd_files_read_as_empty():
    for text in ("{not json", "[]", '{"recent": 5}', '"x"', ""):
        path = _path()
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        assert launcher.load_recent(path) == [], text


def test_bad_entries_are_skipped_good_ones_kept():
    path = _path()
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"recent": [
            {"key": "K2400 I-V", "time": "2026-12-15T10:00:00"},
            {"key": "K2400 I-V", "time": "2026-12-14T10:00:00"},   # duplicate
            {"key": 7, "time": "2026-12-15T10:00:00"},
            {"key": "K2400 R-T", "time": "yesterday"},
            "junk",
            {"key": "Gone Module", "time": "2026-12-15T09:00:00"},
            {"key": "K6517B I-V", "time": "2026-12-13T08:00:00"},
        ]}, fh)
    got = launcher.load_recent(path, valid_keys={"K2400 I-V", "K6517B I-V"})
    assert [e["key"] for e in got] == ["K2400 I-V", "K6517B I-V"]


def test_record_puts_newest_first_without_duplicates_and_caps():
    path = _path()
    for i in range(launcher.RECENT_KEEP + 3):
        launcher.record_recent(f"key{i}", path, now=NOW + timedelta(minutes=i))
    launcher.record_recent("key5", path, now=NOW + timedelta(hours=1))
    keys = [e["key"] for e in launcher.load_recent(path)]
    assert keys[0] == "key5"
    assert len(keys) == launcher.RECENT_KEEP == len(set(keys))
    assert not os.path.exists(path + ".tmp")


def test_an_unwritable_path_never_raises():
    folder = tempfile.mkdtemp()
    # The "file" is a directory: the write fails, the call still returns.
    entries = launcher.record_recent("K2400 I-V", path=folder, now=NOW)
    assert [e["key"] for e in entries] == ["K2400 I-V"]
    assert launcher.save_recent(entries, path=folder) is False


def test_when_reads_in_plain_words():
    w = launcher.recent_when
    assert w(NOW - timedelta(seconds=20), NOW) == "just now"
    assert w(NOW - timedelta(minutes=12), NOW) == "12 min ago"
    assert w(NOW - timedelta(hours=3), NOW) == "3 h ago"
    assert w(NOW - timedelta(days=1), NOW) == "yesterday"
    assert w(NOW - timedelta(days=4), NOW) == "4 days ago"
    assert w(datetime(2026, 11, 2, 9, 0), NOW) == "2 Nov"


def test_every_catalogue_program_can_be_a_recent_entry():
    editions = launcher.catalog_editions()
    keys = {k for c in launcher.CATALOG for _l, k, _f in c["modules"]}
    assert set(editions) == keys
    # A settings row opens a dialog, not a program: never "recent".
    assert "Pressure Gauge Setup" not in editions


def test_a_launch_is_remembered_and_a_utility_is_not():
    import inspect
    V2 = launcher.PICALauncherV2
    assert "self._remember_launch(script_key)" in inspect.getsource(V2.launch_script)
    source = inspect.getsource(V2._remember_launch)
    assert "if key not in known" in source


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
