"""CCR-ROWS-1 (25 Dec 2026): no CCR program loses a row when its data drive goes
away, is full, or a file is locked; an error in the window's polling does not
freeze the window.

The real workers run on simulated instruments and a simulated drive: a file
handle of a lost drive stays dead, as on Windows, also when the drive is back.
No hardware, no Tk window, no virtual minute is waited for.
"""
import builtins
import csv
import datetime as _dt
import errno
import io
import os
import queue
import sys
import threading
import time
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as C  # noqa: E402
import k2400_ccr_test_support as S  # noqa: E402
import step_freq_ccr_test_support as F  # noqa: E402
import test_ccr_dead_bus_shutdown as D  # noqa: E402

LCR = D.E4980A + D.ALPHA
RUNS = D.KEITHLEY + LCR
T_SENSE, T_CTRL = D.LAKE


# ------------------------------------------------------- the simulated drive

class Raw(io.FileIO):
    """One open file on the drive."""

    def __init__(self, drive, path, mode):
        super().__init__(path, mode)
        self.drive, self.life = drive, drive.life
        drive.lives[self.fileno()] = drive.life  # for fsync, which gets only a number

    def close(self):
        if not self.closed:
            self.drive.lives.pop(self.fileno(), None)
        super().close()

    def _alive(self):
        self.drive.check(self.life)

    def write(self, data):
        self._alive()
        data, room = bytes(data), self.drive.room
        if room is not None and not self.drive.freed:
            if room <= 0:
                raise OSError(errno.ENOSPC, "No space left on device")
            data = data[:room]                   # what fits is written: half a row
            self.drive.room -= len(data)
        return super().write(data)

    def truncate(self, size=None):
        self._alive()
        if self.drive.room is not None:
            self.drive.room += max(0, os.fstat(self.fileno()).st_size - size)
        return super().truncate(size)

    def seek(self, *a):
        self._alive()
        return super().seek(*a)

    def readinto(self, buf):
        self._alive()
        return super().readinto(buf)

    def readall(self):
        self._alive()
        return super().readall()


class Drive:
    def __init__(self, root, monkeypatch):
        self.root, self.gone, self.life, self.lives = str(root), False, 0, {}
        self.room = self.freed = None  # bytes left, None: plenty; True: space was made
        self.locked = ()              # endings of file names another program holds
        self.hang = None              # an Event: open() waits for it, then fails
        self.waits = 0                # how often the program itself waited like that
        self.no_fsync = False         # some network and cloud drives
        real = os.replace
        monkeypatch.setattr(os, "fsync", self.fsync)
        monkeypatch.setattr(os, "replace", lambda a, b: (self.check(self.life), real(a, b)))

    def check(self, life):
        if self.gone or life != self.life:
            raise OSError(errno.EIO, "The device is not ready")

    def lost(self):
        self.gone, self.life = True, self.life + 1

    def back(self):
        self.gone = False

    def fsync(self, fd):
        if fd in self.lives:                     # else a file somewhere else
            if self.no_fsync:
                raise OSError(errno.EINVAL, "Invalid argument")
            self.check(self.lives[fd])

    def open(self, path, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        if not str(path).startswith(self.root):
            return builtins.open(path, mode, buffering, encoding, errors, newline)
        if self.gone and self.hang is not None:
            self.waits += threading.current_thread() is threading.main_thread()
            self.hang.wait(1)
        self.check(self.life)
        if str(path).endswith(tuple(self.locked)):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        raw = Raw(self, path, mode.replace("b", "").replace("t", ""))
        if buffering == 0:
            return raw
        kind = (io.BufferedRandom if "+" in mode else
                io.BufferedReader if "r" in mode else io.BufferedWriter)
        return kind(raw) if "b" in mode else io.TextIOWrapper(kind(raw), encoding, errors, newline)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The user's folder on the local disk."""
    path = tmp_path / "home"
    (path / "Documents").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(path))
    monkeypatch.setenv("HOME", str(path))
    return path


def wait_until(ready):
    """Generous: a CI machine can be very slow."""
    end = time.monotonic() + 60
    while not ready():
        assert time.monotonic() < end, "still waiting"
        time.sleep(0.002)


def settled():
    """No background thread is trying to write any more."""
    return not [t for t in threading.enumerate()
                if getattr(getattr(t, "_target", None), "__name__", "") == "_keep_trying"]


def use(mod, monkeypatch, drive):
    monkeypatch.setattr(mod, "open", drive.open, raising=False)
    if hasattr(mod, "CCRRowWriter"):
        monkeypatch.setattr(mod.CCRRowWriter, "RETRY_S", 0.005)


# ---------------------------------------------------------- whole worker runs

def fake_datetime(clock):
    class Now(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(1.8e9 + clock().now)
    return Now


class RunClock(D.Clock):
    strftime = staticmethod(time.strftime)


class StopOnClock(threading.Event):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    def wait(self, timeout=None):
        self.clock.sleep(timeout or 0)
        return self.is_set()


def run_keithley(rel, mod, monkeypatch, folder, at):
    monkeypatch.setattr(mod, "datetime", fake_datetime(lambda: mod.time))
    events = {15: at.get(1), 40: at.get(2)}

    def temps(n):                                # two readings per row, 72 in all
        action = events.pop(n, None)
        if action:
            action()
        return 5.0 + 0.1 * n
    r = D.run_worker(rel, monkeypatch, folder, (), after=60, temps=temps)
    assert not r.src.on and r.ls350.replies["RANGE? 1"] == r.ls350.replies["RANGE? 2"] == "0"
    return r.msgs


def run_lcr(rel, mod, monkeypatch, folder, at):
    clock = RunClock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "datetime", fake_datetime(lambda: clock))
    monkeypatch.setattr(mod, "set_keep_awake", lambda on: None)
    freqs = [1000.0 * k for k in range(1, 6)]
    step, passive = "Step_" in rel, "Passive" in rel
    fake = C.fake_adapter_class(mod)
    events, last = {4: at.get(1), 12: at.get(2)}, 20

    class Analyzer(fake):
        def measure(self, freq):
            clock.sleep(1.0)
            n = len(fake.CALLS["measured"]) + 1
            action = events.pop(n, None)
            if action:
                action()
            if n >= last and not step:
                g.stop_event.set()
            return super().measure(freq)

    if step:
        ls350 = F.FollowLS350(t0=4.5, step=0.25)
        cfg = F.step_cfg(mod, freqs, [5.0, 6.5, 8.0, 9.0], str(folder))
        name = F.GUI_CLASS
    elif passive:
        ls350 = C.FakeLS350(t0=290.0, goal=100.0, step=0.25)
        cfg = C.cooling_cfg(mod, freqs, stop_temp=None, folder=str(folder))
        name = "DielectricCCRSensingGUI"
    else:
        ls350 = C.FakeLS350(t0=4.0, goal=300.0, step=0.25)
        cfg = C.heating_cfg(mod, freqs, target=300.0, folder=str(folder))
        name = "DielectricCCRHeatingGUI"
    g = C.make_gui(mod, name, ls350, C.FakeLS340(), Analyzer)
    g.stop_event = StopOnClock(clock)
    try:
        g._run_worker(cfg)
    finally:
        g._restore()
    assert g.worker_done.is_set() and fake.CALLS["close"] == 1
    assert ls350.state["RANGE? 1"] == ls350.state["RANGE? 2"] == "0"
    msgs = []
    while not g.data_queue.empty():
        msgs.append(g.data_queue.get_nowait())
    return msgs


def run(rel, monkeypatch, folder, drive=None, at=()):
    """Run the program; at[1] is called after some rows, at[2] some rows later.
    -> (its data files by name, console lines)"""
    folder.mkdir()
    mod = S.load(rel) if rel in D.KEITHLEY else C.load(rel)
    use(mod, monkeypatch, drive or Drive(folder, monkeypatch))
    runner = run_keithley if rel in D.KEITHLEY else run_lcr
    msgs = runner(rel, mod, monkeypatch, folder, dict(at))
    lines = [str(p) for k, p in msgs if k == "log"]
    assert not [p for k, p in msgs if k == "error"], lines
    assert msgs[-1] == ("done", None)
    return data_files(folder), lines


def data_files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()
            if p.suffix != ".json" and "_RESCUED_" not in p.name}


def rescued(folder):
    """{name of the data file: bytes of its RESCUED file}"""
    out = {}
    for p in folder.rglob("*_RESCUED_*"):
        stem = p.name.split("_RESCUED_")[0]
        assert stem not in out, "two RESCUED files for one data file"
        out[stem + p.suffix] = p.read_bytes()
    return out


def rows_of(data):
    """The rows after the header lines."""
    lines = data.splitlines(keepends=True)
    return [x for x in lines if x.lstrip(b" -")[:1].isdigit()]    # -269 deg C is a row too


def check_nothing_lost(healthy, on_drive, saved):
    """Drive + RESCUED file = the healthy run: whole rows, in order, once."""
    for name, want in healthy.items():
        have = on_drive.get(name, b"")
        assert want.startswith(have) and have[-1:] in (b"\n", b""), name
        rest = rows_of(saved.get(name, b""))
        assert rows_of(have) + rest == rows_of(want), name


@pytest.fixture
def healthy(tmp_path, monkeypatch):
    def once(rel):
        with monkeypatch.context() as mp:
            files, lines = run(rel, mp, tmp_path / "healthy")
        assert all(len(rows_of(d)) >= 1 for d in files.values()) and len(files) >= 2
        assert not [x for x in lines if "written" in x], lines
        return files
    return once


@D.each(RUNS)
def test_drive_lost_and_back(rel, healthy, tmp_path, home, monkeypatch):
    want = healthy(rel)
    drive = Drive(tmp_path / "usb", monkeypatch)

    def back():
        drive.back()
        wait_until(settled)
    files, lines = run(rel, monkeypatch, tmp_path / "usb", drive, {1: drive.lost, 2: back})
    assert files == want                                  # not one byte differs
    assert not rescued(tmp_path), lines
    for name in ("run.csv", "run_diagnostics.csv") if rel in D.KEITHLEY else ("_diagnostics.csv",):
        about = [x for x in lines if name in x and "written" in x]
        assert len(about) == 2, about                     # one when it starts, one when it is over
        assert "cannot be written" in about[0] and "can be written again" in about[1]


@D.each(RUNS)
def test_drive_lost_for_good(rel, healthy, tmp_path, home, monkeypatch):
    want = healthy(rel)
    drive = Drive(tmp_path / "usb", monkeypatch)
    files, lines = run(rel, monkeypatch, tmp_path / "usb", drive, {1: drive.lost})
    saved = rescued(home)
    check_nothing_lost(want, files, saved)
    main = next(n for n in want if n[:-4] + "_diagnostics.csv" in want)
    assert len(rows_of(saved[main])) >= 5
    # It opens like the data file, and the console says where it is.
    for name, data in saved.items():
        if name not in want:                              # the metadata
            continue
        head = want[name][:want[name].index(rows_of(want[name])[0])]
        assert head and data.startswith(head), name
    place = str(home / "Documents" / main[:-4]) + "_RESCUED_"
    assert sum(place in x for x in lines) == 1, lines
    assert len(lines) < 60, lines                         # no line per row


@D.each(RUNS)
def test_disk_full_leaves_no_half_row(rel, healthy, tmp_path, home, monkeypatch):
    want = healthy(rel)
    for frees in (True, False):
        folder = tmp_path / f"full_{frees}"
        with monkeypatch.context() as mp:
            drive = Drive(folder, mp)

            def full():
                drive.room = 333

            def free():                               # a flag: the other thread counts .room
                drive.freed = True
                wait_until(settled)
            files, lines = run(rel, mp, folder, drive, {1: full, 2: free} if frees else {1: full})
        if frees:
            assert files == want
            assert not rescued(tmp_path), lines
        else:
            check_nothing_lost(want, files, rescued(home))
            assert not rescued(folder)                    # no piece left on the full disk


@D.each(LCR)
def test_file_open_in_another_program(rel, healthy, tmp_path, home, monkeypatch):
    """The per-frequency files are opened for every row, so Excel can lock one."""
    want = healthy(rel)
    name = sorted(n for n in want if "Hz" in n or "FreqScan" in n)[0]
    drive = Drive(tmp_path / "pc", monkeypatch)

    def lock():
        drive.locked = (name,)
    files, lines = run(rel, monkeypatch, tmp_path / "pc", drive, {1: lock})
    saved = rescued(tmp_path / "pc")                      # beside the locked file
    assert set(saved) <= {name} and not rescued(home)
    check_nothing_lost(want, files, saved)


@D.each(RUNS)
def test_normal_run_writes_what_a_plain_file_would(rel, healthy, tmp_path, monkeypatch):
    """Reference: the way it was before, one text file held open."""
    want = healthy(rel)
    mod = S.load(rel) if rel in D.KEITHLEY else C.load(rel)

    class Plain:
        RETRY_S = None

        def __init__(self, path=None):
            self.path = path
            self.fh = path and builtins.open(path, "w", newline="", encoding="utf-8")
            self.headers = {}

        def write(self, text, path=None):
            if path is None:
                return self.fh.write(text)
            with builtins.open(path, "ab") as fh:
                fh.write((b"" if fh.tell() else self.headers[path]) + text)

        def save(self):
            pass
        flush = save

        def close(self):
            if self.fh:
                self.fh.close()
    monkeypatch.setattr(mod, "CCRRowWriter", Plain)
    files, _lines = run(rel, monkeypatch, tmp_path / "plain")
    assert files == want


@D.each([D.DELTA[1], D.E4980A[1], D.ALPHA[2]])
def test_hanging_network_drive_holds_up_nothing(rel, tmp_path, home, monkeypatch):
    """open() on a dead network share takes a long time (here 1 s) to fail.
    The program waits for the first failure of the per-frequency files and at
    the end for the metadata, not at every one of its 16 rows and more."""
    drive = Drive(tmp_path / "net", monkeypatch)
    drive.hang = threading.Event()
    mod = S.load(rel) if rel in D.KEITHLEY else C.load(rel)
    monkeypatch.setattr(mod.CCRRowWriter, "LAST_TRY_S", 0.1)
    _files, lines = run(rel, monkeypatch, tmp_path / "net", drive, {1: drive.lost})
    drive.hang.set()
    wait_until(settled)
    assert rescued(home), lines
    assert drive.waits == (1 if rel in D.KEITHLEY else 2), lines


@D.each(RUNS)
def test_the_measured_rows_are_saved_before_the_side_files(rel, monkeypatch, tmp_path):
    """The metadata can wait long for a dead drive; the rows are only in memory."""
    order, mod = [], S.load(rel) if rel in D.KEITHLEY else C.load(rel)
    for cls, name, what in ((mod.CCRRowWriter, "close", lambda s: s.path or "Hz"),
                            (mod.CCRRunMetadata, "finish", lambda s: s.path)):
        def noted(self, *a, _real=getattr(cls, name), _what=what, **k):
            order.append(str(_what(self)))
            return _real(self, *a, **k)
        monkeypatch.setattr(cls, name, noted)
    run(rel, monkeypatch, tmp_path / "pc")
    kinds = ["meta" if "_metadata" in x else "diag" if "_diagnostics" in x else "side" if
             x == "Hz" or "_StabSummary" in x else "main" for x in order]
    kinds = [k for i, k in enumerate(kinds) if k not in kinds[:i]]
    if "Step_" in rel:
        assert kinds == ["side", "main", "diag", "meta"]
    else:
        assert [k for k in kinds if k != "side"] == ["main", "diag", "meta"]
        assert kinds.index("main") == 0 and ("side" in kinds) == (rel in LCR), order


@D.each(D.KEITHLEY)
def test_files_are_rescued_after_the_shutdown(rel, tmp_path, home, monkeypatch):
    drive = Drive(tmp_path / "usb", monkeypatch)
    _files, lines = run(rel, monkeypatch, tmp_path / "usb", drive, {1: drive.lost})
    off = next(i for i, x in enumerate(lines) if "hutdown clean" in x or "verified OFF" in x)
    assert off < next(i for i, x in enumerate(lines) if "_RESCUED_" in x)
    meta = rescued_json(home)
    assert '"end_status": "stopped by user"' in meta      # the run facts are not lost either


def rescued_json(home):
    return next(home.rglob("*_metadata_RESCUED_*.json")).read_text(encoding="utf-8")


# ------------------------------------------------------- the two Lake Shore programs

def lake_gui(rel, folder):
    mod = S.load(rel)
    g = object.__new__(next(c for c in vars(mod).values()
                            if isinstance(c, type) and hasattr(c, "_open_data_file")))
    g.save_dir, g.lines = str(folder), []
    g.log = g.lines.append
    g.ls350, g.ls340 = types.SimpleNamespace(idn="LSCI,MODEL350,1,1"), types.SimpleNamespace(
        is_requested=False, idn="", dropout=False)
    g.diag, g.meta = mod.CCRDiagnosticsFile(), mod.CCRRunMetadata()
    g.params = {"name": "Run", "input": "A", "guard": mod.GUARD_MODES[0] if rel == T_SENSE else "",
                "label_a": "a", "label_b": "b", "target": 300.0, "rate": 1.0, "max_temp": 355.0,
                "delay": 1.0, "stop_temp": None}
    g.heat_dev, g.start_time = "LS350", 0.0
    g.preset_var = types.SimpleNamespace(get=lambda: "p")
    g._heater_watts = lambda htr, rng: None
    g.handover_state = types.SimpleNamespace(active_zone=0, active_output=1)
    return mod, g


def lake_run(rel, monkeypatch, folder, drive, at=()):
    folder.mkdir()
    mod, g = lake_gui(rel, folder)
    clock = RunClock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "datetime", fake_datetime(lambda: clock))
    use(mod, monkeypatch, drive)
    if rel == T_SENSE:                                    # the row is written in the tick
        g.ls350.get_temperature = lambda i: 10.0
        g.ls350.get_reading_status = lambda i: ""
        g.ls340.read_ab, g.ls340.pop_events = lambda: (1.0, 2.0, "OK", "OK"), lambda: []
        g.poll_count, g.ls350_misses, g.rate_tracker = 0, 0, MagicMock()
        g.rate_tracker.update.return_value = 0.5
        g.lbl_elapsed = g._show_temp = g._update_tiles = g._update_plot = MagicMock()
        g._check_heater_guard = lambda at_start: ""
        g.data_storage = MagicMock()
        g._schedule_poll = lambda ms: None
    g._open_data_file()
    for n in range(20):
        clock.sleep(1.0)
        if n in dict(at):
            dict(at)[n]()
        if rel == T_SENSE:
            g._logging_tick()
        elif n % 5 == 4:
            g._csv_note("a note")
        else:
            g._csv_row(clock.now, 10.0, 10.1, 1.0, 2.0, "", "OK", "OK", {1: 5.0, 2: 0.0}, {1: 3, 2: 0})
    g._close_data_file(status="stopped")
    return data_files(folder), g.lines


@D.each(D.LAKE)
def test_lakeshore_programs_keep_their_rows(rel, tmp_path, home, monkeypatch):
    want, lines = lake_run(rel, monkeypatch, tmp_path / "ok", Drive(tmp_path / "ok", monkeypatch))
    assert len(want) == 2 and not [x for x in lines if "written" in x]
    assert [len(rows_of(d)) for _n, d in sorted(want.items())][0] == 20
    drive = Drive(tmp_path / "usb", monkeypatch)

    def back():
        drive.back()
        wait_until(settled)
    files, lines = lake_run(rel, monkeypatch, tmp_path / "usb", drive, {5: drive.lost, 12: back})
    assert files == want
    assert sum("cannot be written" in x for x in lines) == 2 == sum("written again" in x for x in lines), lines
    drive = Drive(tmp_path / "usb2", monkeypatch)
    files, lines = lake_run(rel, monkeypatch, tmp_path / "usb2", drive, {5: drive.lost})
    check_nothing_lost(want, files, rescued(home))
    places = [x for x in lines if str(home) in x]          # the rows first, the metadata last
    assert ["_diagnostics" in x for x in places] == [False, True, False], places
    assert "metadata" not in places[0] and "metadata" in places[2], places


# ------------------------------------------------------- the writer by itself

W = S.load(D.DELTA[0])


@pytest.fixture
def writer(tmp_path, home, monkeypatch):
    folder = tmp_path / "usb"
    folder.mkdir()
    drive = Drive(folder, monkeypatch)
    use(W, monkeypatch, drive)
    w = W.CCRRowWriter(str(folder / "a.csv"))
    w.drive, w.file, w.home = drive, folder / "a.csv", home
    csv.writer(w).writerow(["T", "R"])
    w.flush()
    return w


def add(w, *numbers):
    notes = []
    for n in numbers:
        csv.writer(w).writerow([n, "x" * 20])
        notes.append(w.save())
    return [x for x in notes if x]


def lines_of(data):
    return [int(x.split(b",")[0]) for x in data.splitlines()[1:]]


def test_a_start_without_a_drive_is_an_error(writer, tmp_path):
    writer.drive.lost()
    with pytest.raises(OSError):
        W.CCRRowWriter(str(writer.file))


def test_rows_arrive_by_themselves_when_the_drive_is_back(writer):
    assert add(writer, 1, 2) == []
    writer.drive.lost()
    notes = add(writer, 3, 4, 5)
    assert len(notes) == 1 and "a.csv cannot be written" in notes[0]
    writer.drive.back()
    wait_until(lambda: not writer._failing)               # no further row was needed
    assert lines_of(writer.file.read_bytes()) == [1, 2, 3, 4, 5]
    assert add(writer, 6) == ["a.csv can be written again; no rows were lost"]
    assert writer.close() is None
    assert lines_of(writer.file.read_bytes()) == [1, 2, 3, 4, 5, 6]


def test_a_drive_without_fsync_is_an_ordinary_drive(writer):
    """There fsync always fails; the rows are in the file all the same."""
    writer.drive.no_fsync = True
    assert add(writer, 1, 2, 3) == [] and writer.close() is None
    assert lines_of(writer.file.read_bytes()) == [1, 2, 3]


@pytest.mark.parametrize("left", [b"3,xxx", b"3," + b"x" * 20 + b"\r\n", b"3,xx" + b"\0" * 40, b"\0" * 30, b""],
                         ids=["half_row", "whole_row", "half_and_zeros", "zeros", "nothing"])
def test_what_a_failed_write_left_behind_is_replaced(writer, left):
    """An unplugged drive can hold any part of the last row."""
    add(writer, 1, 2)
    real = writer.drive.fsync

    def unplugged(fd):
        writer.drive.lost()
        real(fd)
    os.fsync = unplugged                                  # put back by monkeypatch
    good = writer.file.stat().st_size
    assert len(add(writer, 3, 4)) == 1
    with builtins.open(writer.file, "r+b") as fh:
        fh.truncate(good)
        fh.seek(good)
        fh.write(left)
    os.fsync = real
    writer.drive.back()
    add(writer, 5)
    writer.close()
    assert lines_of(writer.file.read_bytes()) == [1, 2, 3, 4, 5]


def test_rows_another_program_added_are_not_cut_off(writer):
    add(writer, 1)
    writer.drive.lost()
    add(writer, 2)
    with builtins.open(writer.file, "ab") as fh:
        fh.write(b"77,by hand\r\n")
    writer.drive.back()
    writer.close()
    assert lines_of(writer.file.read_bytes()) == [1, 77, 2]


def test_a_file_that_is_gone_gets_its_header_again(writer):
    add(writer, 1)
    writer.drive.lost()
    add(writer, 2)
    builtins.open(writer.file, "wb").close()
    writer.drive.back()
    writer.close()
    assert writer.file.read_bytes() == b"T,R\r\n2," + b"x" * 20 + b"\r\n"


def test_a_long_outage_stays_in_one_piece(writer, monkeypatch):
    """No rows are moved to another file while the run goes on."""
    monkeypatch.setattr(W.CCRRowWriter, "KEEP_BYTES", 10, raising=False)
    writer.drive.room = 9                                 # the disk is full ...
    notes = add(writer, *range(200))
    time.sleep(0.05)
    writer.drive.lost()                                   # ... then it is gone, then all is well
    add(writer, *range(200, 300))
    time.sleep(0.05)
    writer.drive.freed = True
    writer.drive.back()
    wait_until(settled)
    notes += [writer.close()]
    assert not rescued(writer.home) and not rescued(writer.file.parent)
    assert lines_of(writer.file.read_bytes()) == list(range(300))
    assert len(notes) == 2 and "written again" in notes[1], notes


def test_a_thread_that_wakes_up_after_the_end_does_nothing(writer, monkeypatch):
    monkeypatch.setattr(W.CCRRowWriter, "LAST_TRY_S", 0.05)
    add(writer, 1)
    writer.drive.hang = threading.Event()
    writer.drive.lost()
    add(writer, 2, 3)
    assert "its last 2 rows are in" in writer.close()
    writer.drive.back()                                   # the open() that hung gets its file
    writer.drive.hang.set()
    wait_until(settled)
    assert lines_of(writer.file.read_bytes()) == [1]      # 2 and 3 are in the RESCUED file
    assert not writer._rows and not writer._handles
    os.rename(writer.file, str(writer.file) + "x")        # Windows: no handle is left open


def test_rows_are_not_saved_twice_when_the_last_try_takes_too_long(writer, monkeypatch):
    """close() stops waiting while the thread is in the middle of its write."""
    monkeypatch.setattr(W.CCRRowWriter, "LAST_TRY_S", 0.05)
    side = str(writer.file.parent / "b.txt")
    add(writer, 1)
    writer.drive.lost()
    writer.write(b"b\r\n", side)                          # a file that is done, one that is not
    add(writer, 2)
    go, slow, real = threading.Event(), threading.Event(), writer.drive.fsync

    def fsync(fd):
        if threading.current_thread() is not threading.main_thread() and builtins.open(side, "rb").read():
            slow.set()
            go.wait(60)
        real(fd)
    builtins.open(side, "wb").close()
    os.fsync = fsync
    writer.drive.back()
    assert slow.wait(60)
    writer.close()
    go.set()
    wait_until(settled)
    saved = rescued(writer.home.parent)
    data = {"a.csv": writer.file.read_bytes(), "b.txt": builtins.open(side, "rb").read()}
    for name, row in (("a.csv", b"2,"), ("b.txt", b"b")):
        assert (row in data[name]) + (row in saved.get(name, b"")) == 1, (data, saved)


@pytest.mark.parametrize("code", ["ENOSPC", "EIO", "EDQUOT"])
def test_a_failed_fsync_is_not_hidden_by_the_cache(writer, code):
    """The system has the row in its cache, then drops it: it never got to the disk."""
    add(writer, 1)
    good, real = writer.file.stat().st_size, writer.drive.fsync

    def full(fd):
        os.fsync = real                                   # put back by monkeypatch
        raise OSError(getattr(errno, code), code)
    os.fsync = full
    notes = add(writer, 2)
    if not notes:                                         # believed to be written
        os.truncate(writer.file, good)
    add(writer, 3)
    writer.close()
    assert lines_of(writer.file.read_bytes()) == [1, 2, 3], notes


def test_windows_fsync_error_of_a_drive_that_is_gone(writer):
    """Windows says EBADF for every fsync error, so the drive is asked."""
    add(writer, 1)
    good, real = writer.file.stat().st_size, writer.drive.fsync

    def unplugged(fd):
        writer.drive.lost()
        raise OSError(errno.EBADF, "Bad file descriptor")
    os.fsync = unplugged
    assert len(add(writer, 2)) == 1
    os.fsync = real
    os.truncate(writer.file, good)
    writer.drive.back()
    writer.close()
    assert lines_of(writer.file.read_bytes()) == [1, 2]


def test_without_fsync_rows_of_another_program_stay(writer):
    writer.drive.no_fsync = True
    real = writer.drive.fsync

    def meanwhile(fd):
        with builtins.open(writer.file, "ab") as fh:
            fh.write(b"77,by hand\r\n")
        os.fsync = real
        real(fd)
    os.fsync = meanwhile
    assert add(writer, 1, 2) == []
    writer.close()
    assert lines_of(writer.file.read_bytes()) == [1, 77, 2]


def test_two_rescues_in_one_second_stay_in_one_folder(writer, monkeypatch):
    monkeypatch.setattr(W, "datetime", fake_datetime(D.Clock))
    skip = set()
    places = [W.ccr_rescue_file(str(writer.file), b"%d" % n, skip) for n in range(3)]
    assert {os.path.dirname(p) for p in places} == {str(writer.file.parent)} and not skip
    assert [builtins.open(p, "rb").read() for p in places] == [b"0", b"1", b"2"]


def test_the_good_news_is_not_lost_at_the_end(writer):
    """The drive comes back between two steps of close()."""
    writer.drive.lost()
    add(writer, 1)
    real = writer.save

    def save():
        note = real()
        writer.drive.back()
        wait_until(settled)
        return note
    writer.save = save
    assert "can be written again" in (writer.close() or "")


def test_metadata_waits_once_for_a_dead_drive(writer):
    meta = W.CCRRunMetadata()
    assert meta.start(str(writer.file), __file__, "1", {}, {}) is None
    writer.drive.hang = threading.Event()
    writer.drive.lost()
    note = meta.finish("stopped")
    assert writer.drive.waits == 1 and str(writer.home) in note
    assert '"end_status": "stopped"' in rescued_json(writer.home)


def test_columns_are_named_when_the_first_write_fails(writer):
    """The diagnostics file goes on after an error at its header."""
    diag, path = W.CCRDiagnosticsFile(), writer.file.parent / "b.csv"
    writer.drive.room = 0
    with pytest.raises(OSError):
        diag.open(str(path), ["# x"])
    diag.write({"stamp": "2026"})
    writer.drive.freed = True
    wait_until(settled)
    diag.close()
    lines = (writer.file.parent / "b_diagnostics.csv").read_text().splitlines()
    assert len(lines) == 4 and lines[2].startswith("Timestamp,") and lines[3].startswith("2026")


def test_when_nothing_can_be_written_it_says_so(writer, monkeypatch):
    writer.drive.lost()
    monkeypatch.setattr(W, "open", MagicMock(side_effect=PermissionError("no")), raising=False)
    add(writer, 1, 2)
    note = writer.close()
    assert "could not be written anywhere" in note and "2 rows" in note
    assert W.CCRRunMetadata().finish("x") is None


def test_all_copies_use_the_one_writer():
    for rel in RUNS + D.LAKE:
        text = S.read_text(rel)
        assert text.count("class CCRRowWriter:") == 1, rel
        assert "class RowKeeper:" not in text, rel        # that one opens the file for every row
        body = text[text.index("END OF CCR COMMON BLOCK"):]
        assert "maxlen=500)" not in body and "(buffering" not in body, rel


# --------------------------------------------- the window's polling goes on

def gui_of(rel):
    mod = S.load(rel) if rel in D.KEITHLEY else C.load(rel)
    g = object.__new__(next(c for c in vars(mod).values()
                            if isinstance(c, type) and hasattr(c, "_run_worker")))
    for name in ("root", "lbl_heater_pill", "lbl_status", "_beep", "_redraw_plots",
                 "_refresh_states", "_finish_close", "_close_after_run", "_destroy_window",
                 "pause_button"):
        setattr(g, name, MagicMock())
    g.lines, g.data_queue, g.worker_done = [], queue.Queue(), threading.Event()
    g.log = g.lines.append
    g.is_running, g._closing_pending, g._terminal_status = True, True, ("x", "red")
    g._heater_problems = g._k6221_problems = g._keithley_problems = []
    return g


@D.each(D.KEITHLEY)
def test_an_error_in_the_tick_does_not_end_the_polling(rel):
    g = gui_of(rel)
    g._handle_point = MagicMock(side_effect=ValueError("bad point"))
    g.data_queue.put(("point", {}))
    g.data_queue.put(("done", None))
    g._process_data_queue()
    assert g.root.after.call_args_list == [((100, g._process_data_queue),)]
    assert g.is_running and sum("bad point" in x for x in g.lines) == 1
    g._process_data_queue()                               # "done" was still in the queue
    assert g.is_running is False and g._finish_close.called and g._refresh_states.called
    assert g.root.after.call_count == 1


@D.each(RUNS)
def test_the_run_end_is_handled_when_the_plot_fails(rel):
    """Heaters not confirmed off: the alarm must come, plot or no plot."""
    g = gui_of(rel)
    g._heater_problems = ["RANGE? 1 read back 5"]
    g._redraw_plots.side_effect = RuntimeError("plot")
    g.data_queue.put(("done", None))
    g._process_data_queue()
    assert g.is_running is False and g._refresh_states.called
    assert (g._finish_close if rel in D.KEITHLEY else
            g._destroy_window if "Passive" in rel else g._close_after_run).called
    assert any("plot" in x for x in g.lines)
    if "T_Control" in rel or rel in LCR and "Passive" not in rel:
        assert any("HEATER" in str(c) for c in g.lbl_heater_pill.config.call_args_list)


@D.each(D.KEITHLEY)
def test_one_plot_error_does_not_end_the_live_plot(rel):
    g = gui_of(rel)
    g._redraw_plots.side_effect = RuntimeError("plot")
    g._plot_dirty = True
    g._refresh_plot()
    assert g.root.after.call_args_list == [((250, g._refresh_plot),)]
    assert any("plot" in x for x in g.lines)
