"""The launcher's warm spare (pica/spawn_target.py WarmSpare): a module is
handed to a pre-started process, runs exactly as run_script_process runs it,
and launching falls back to a plain process whenever the spare is unusable."""
import multiprocessing
import os
import sys
import textwrap

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from pica import spawn_target                     # noqa: E402
from pica.spawn_target import WarmSpare           # noqa: E402


def _quick_spare(conn):
    """warm_spare_main without the multi-second preload."""
    job = conn.recv()
    conn.close()
    spawn_target.run_script_process(*job)


@pytest.fixture(autouse=True)
def _spawn():
    multiprocessing.set_start_method("spawn", force=True)


def test_take_runs_the_script_with_argv_in_its_own_folder(tmp_path):
    out = tmp_path / "out.txt"
    script = tmp_path / "mod.py"
    script.write_text(textwrap.dedent(f"""
        import os, sys
        open({str(out)!r}, 'w').write(os.getcwd() + '|' + '|'.join(sys.argv[1:]))
    """))
    spare = WarmSpare(target=_quick_spare)
    spare.start()
    assert spare.ready
    proc = spare.take(str(script), ["a.txt", "b.txt"])
    assert proc is not None
    proc.join(30)
    assert proc.exitcode == 0
    cwd, *args = out.read_text().split("|")
    assert os.path.samefile(cwd, tmp_path)
    assert args == ["a.txt", "b.txt"]
    assert not spare.ready          # used up: the next launch needs a new one
    assert spare.take(str(script)) is None
    spare.shutdown()


def test_dead_spare_gives_none_so_the_caller_starts_a_plain_process(tmp_path):
    spare = WarmSpare(target=_quick_spare)
    spare.start()
    spare._proc.terminate()
    spare._proc.join(10)
    assert spare.take(str(tmp_path / "x.py")) is None


def test_shutdown_stops_the_idle_spare_and_blocks_new_ones():
    spare = WarmSpare(target=_quick_spare)
    spare.start()
    proc = spare._proc
    spare.shutdown()
    proc.join(10)
    assert not proc.is_alive()
    spare.start()
    assert not spare.ready


def test_start_is_idempotent():
    spare = WarmSpare(target=_quick_spare)
    spare.start()
    first = spare._proc
    spare.start()
    assert spare._proc is first
    spare.shutdown()


def test_env_opt_out(monkeypatch):
    monkeypatch.setenv(spawn_target.WARM_SPARE_ENV, "1")
    assert not spawn_target.warm_spare_enabled()
    monkeypatch.delenv(spawn_target.WARM_SPARE_ENV)
    assert spawn_target.warm_spare_enabled()


def test_preload_list_leaves_pyplot_out():
    # pyplot would settle matplotlib's backend before a module picks one.
    assert "matplotlib.pyplot" not in spawn_target.PREWARM_MODULES


def test_launcher_routes_every_launch_through_spawn_module():
    src = open(os.path.join(REPO, "pica", "main_v2.py"), encoding="utf-8").read()
    assert "proc = _spawn_by_key(script_key, abs_path, argv)" in src
    by_key = src.split("def _spawn_by_key", 1)[1].split("\ndef ", 1)[0]
    assert "_spawn_module(stock_path, argv)" in by_key
    assert "_spawn_module(path, argv, staged=True)" in by_key
    assert src.count("Process(target=run_script_process") == 1   # the fallback
