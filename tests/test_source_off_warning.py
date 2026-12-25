"""SOURCE-OFF-1 (25 Dec 2026): after Stop the source is read back, and a source
that is not known to be off is reported. 15 K2400 / K6221 R-T programs, their
real stop, start and close methods on simulated instruments; no window."""
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_link_retry as L  # noqa: E402

K = "pica/keithley/"
K2400 = [K + "k2400/RT_K2400_L340_T_Control_GUI.py", K + "k2400/RT_K2400_L340_T_Sensing_GUI.py",
         K + "k2400/RT_K2400_L350_T_Control_GUI.py", K + "k2400/RT_K2400_L350_T_Sensing_GUI.py",
         K + "k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py",
         K + "k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py",
         K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py",
         K + "k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py",
         K + "k2400/RT_K2400_CC34_T_Sensing_GUI.py",
         K + "k2400_2182/RT_K2400_K2182_CC34_T_Sensing_GUI.py"]
K6221 = [K + "k6221_2182/RT_K6221_K2182_L340_T_Sensing_GUI.py",
         K + "k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py",
         K + "k6221_2182/RT_K6221_K2182_L340_T_Control_GUI.py",
         K + "k6221_2182/RT_K6221_K2182_L350_T_Sensing_GUI.py",
         K + "k6221_2182/RT_K6221_K2182_CC34_T_Sensing_GUI.py"]
CC34 = [r for r in K2400 + K6221 if "CC34" in r]
every_program = pytest.mark.parametrize("rel", K2400 + K6221, ids=L.ids)


class Source:
    """A 2400 (PyMeasure handle) or a 6221 (PyVISA session), output on.

    dead: nothing gets through. stuck: the off command has no effect.
    lose: the first n off commands have no effect. late: replies still waiting
    to be read. clear_fails: the device clear does not get through."""

    def __init__(self, trace, dead=False, stuck=False, lose=0, late=(), clear_fails=False):
        self.trace, self.dead, self.stuck, self.lose = trace, dead, stuck, lose
        self.late, self.clear_fails, self.on, self.closed = list(late), clear_fails, True, False
        self.timeout = 5000
        self.adapter = types.SimpleNamespace(connection=types.SimpleNamespace(clear=self.clear))

    def write(self, cmd):
        assert not self.closed, cmd
        self.trace.append(cmd)
        if self.dead:
            raise L.VisaIOError(f"VI_ERROR_TMO {cmd}")
        if cmd in ("OUTPUT OFF", "OUTP OFF"):
            self.lose -= 1
            if not self.stuck and self.lose < 0:
                self.on = False

    def query(self, cmd):
        self.write(cmd)
        self.late.append({"OUTP?": "1" if self.on else "0", ":SOUR:FUNC?": "CURR"}[cmd])
        return self.late.pop(0)

    ask = query

    def clear(self):
        self.trace.append("<clear>")
        if self.dead or self.clear_fails:
            raise L.VisaIOError("VI_ERROR_TMO <clear>")
        self.late.clear()

    def shutdown(self):                    # PyMeasure's Keithley2400.shutdown()
        {"CURR": 0, "VOLT": 0}[self.ask(":SOUR:FUNC?")]
        self.write(":ABOR")
        self.write("OUTPUT OFF")

    def close(self):
        self.closed = True


def make(rel, monkeypatch, **source):
    """The window (without Tk) in the middle of a run."""
    mod, clock = L.load(rel), L.Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    r = types.SimpleNamespace(mod=mod, monkeypatch=monkeypatch, trace=[], logs=[], titles=[],
                              heating="T_Control" in rel)
    r.name = "K6221" if rel in K6221 else "K2400"
    back = next(v for k, v in vars(mod).items() if k.startswith(("RT_Backend", "VT_Backend")))
    gui = next(v for k, v in vars(mod).items() if k.startswith(("RT_GUI", "VT_GUI")))
    r.b, r.g, r.src = object.__new__(back), object.__new__(gui), Source(r.trace, **source)
    r.lake = L.Lake(clock, "340" if "L340" in rel else "350")
    r.lake.sent = r.trace                  # one list: shows the order
    setattr(r.b, "cryocon" if "CC34" in rel else "lakeshore", r.lake)
    r.b.control_input, r.b.k2182 = "A", MagicMock()
    r.b.last_compliance_tripped, r.b.last_current_a = False, 1e-3
    setattr(r.b, r.name.lower(), r.src)
    g = r.g
    for name in ("root", "canvas", "ax_main", "line_main", "stop_button", "start_button"):
        setattr(g, name, MagicMock())
    g.ax_main.set_title = r.titles.append
    g.backend, g.log, g._loop_after_id = r.b, r.logs.append, None
    for name in ("set_ui_state", "_refresh_plot", "_rescue_pending_rows", "_beep", "_cancel_timers"):
        setattr(g, name, lambda *a, **k: None)
    for name in ("_cancel_pending", "_flush_pending_rows", "_set_keep_awake"):      # CC34
        setattr(g, name, lambda *a, **k: None)
    g._pending_rows, g._base_title, g.params = [], "R-T", {'name': "test"}
    if r.heating:
        g.experiment_state = 'ramping'
    else:
        g.is_running = True
    return r


def warned(r):
    """Log, plot title and the question at closing must all agree."""
    text = f"{r.name} OUTPUT NOT CONFIRMED OFF"
    in_log = [t for t in r.logs if "CRITICAL" in t and text in t]
    assert not r.mod.messagebox.showwarning.called                  # none at Stop
    r.mod.messagebox.askyesno.reset_mock()
    r.g._on_closing()
    assert not r.mod.messagebox.askyesno.called and r.g.root.destroy.call_count == 1
    boxes = [c for c in r.mod.messagebox.showwarning.call_args_list if text in c.args[0]]
    assert bool(in_log) == (text in r.titles[-1]) == bool(boxes), (r.logs, r.titles, boxes)
    assert len(in_log) <= 1 and len(boxes) <= 1
    if in_log:
        assert not any("K6221 are OFF" in t for t in r.logs)
    return bool(in_log)


def heater_first(r):
    off = "RANGE 0" if "RANGE 0" in r.trace else "RANGE 1,0"
    return not r.heating or (off in r.trace and r.trace.index(off) < r.trace.index(
        "<clear>" if r.name == "K6221" else ":SOUR:FUNC?"))


@every_program
def test_normal_stop_reads_back_off_and_says_nothing(rel, monkeypatch):
    r = make(rel, monkeypatch)
    r.g.stop_experiment("End temperature reached.")
    assert not r.src.on and r.trace.count("OUTP?") == 1 and r.lake.closed
    if r.name == "K2400":                  # one question more than before, nothing else
        assert [c for c in r.trace if c in (
            ":SOUR:FUNC?", ":ABOR", "OUTPUT OFF", "OUTP?", "<clear>")] == [
            ":SOUR:FUNC?", ":ABOR", "OUTPUT OFF", "OUTP?"]
    if rel == K6221[1]:
        assert any("Heater and K6221 are OFF." in t for t in r.logs)
    assert heater_first(r) and not warned(r)


@every_program
@pytest.mark.parametrize("reason", ["End temperature reached.", ""])
def test_a_source_that_does_not_answer_is_reported(reason, rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    r.g.stop_experiment(reason)
    assert r.lake.closed and heater_first(r)
    if r.name == "K6221":
        assert r.src.closed and r.src.timeout == 2000 and r.b.k6221 is None
    if r.heating:
        assert r.lake.ranges.get("1") == "0"
    assert warned(r)


@every_program
def test_a_source_that_stays_on_is_reported(rel, monkeypatch):
    r = make(rel, monkeypatch, stuck=True)
    r.g.stop_experiment("End temperature reached.")
    assert warned(r) and any("OUTP? = 1" in t for t in r.logs)


@every_program
def test_a_lost_off_command_is_sent_again(rel, monkeypatch):
    r = make(rel, monkeypatch, lose=1)
    r.g.stop_experiment("End temperature reached.")
    assert not r.src.on and not warned(r)


@every_program
def test_a_late_reply_does_not_pass_for_off(rel, monkeypatch):
    """The 0 of an earlier compliance question answers OUTP?."""
    r = make(rel, monkeypatch, late=["0"], stuck=True)
    r.g.stop_experiment("End temperature reached.")
    assert warned(r)


@every_program
def test_a_late_reply_with_a_failed_clear_does_not_pass_for_off(rel, monkeypatch):
    r = make(rel, monkeypatch, late=["0", "0", "0"], stuck=True, clear_fails=True)
    r.g.stop_experiment("End temperature reached.")
    assert warned(r)


@every_program
def test_a_late_reply_does_not_cause_a_false_warning(rel, monkeypatch):
    r = make(rel, monkeypatch, late=["1"])
    r.g.stop_experiment("End temperature reached.")
    assert not r.src.on and not warned(r)


@pytest.mark.parametrize("rel", K2400, ids=L.ids)
def test_the_last_off_command_is_sent_even_if_the_clear_fails(rel, monkeypatch):
    r = make(rel, monkeypatch, late=["0"], clear_fails=True)
    r.g.stop_experiment("End temperature reached.")
    assert not r.src.on and warned(r)      # off, but nobody can say so


@every_program
def test_a_start_that_fails_reports_it_before_the_dialog(rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    if r.heating:
        r.g.experiment_state = 'idle'
    else:
        r.g.is_running = False
    r.g._validate_and_get_params = MagicMock(side_effect=RuntimeError("no link"))
    seen = []
    r.mod.messagebox.showerror.side_effect = lambda *a: seen.extend(r.logs)
    r.g.start_experiment()
    assert any("OUTPUT NOT CONFIRMED OFF" in t for t in seen), r.logs


@every_program
def test_the_warning_goes_away_after_a_clean_stop(rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    r.b.shutdown()
    assert r.b.source_problem
    setattr(r.b, r.name.lower(), Source(r.trace))
    r.b.shutdown()
    assert r.b.source_problem == ""


@every_program
def test_a_second_start_that_fails_keeps_the_warning(rel, monkeypatch):
    """Now there is no handle left to ask; the output may still be on."""
    r = make(rel, monkeypatch, dead=True)
    r.g.stop_experiment("End temperature reached.")
    setattr(r.b, r.name.lower(), None)
    r.g._validate_and_get_params = MagicMock(side_effect=RuntimeError("no link"))
    del r.logs[:]
    r.g.start_experiment()
    r.mod.messagebox.showwarning.reset_mock()
    assert r.b.source_problem and warned(r)


@pytest.mark.parametrize("rel", K2400, ids=L.ids)
def test_the_off_command_goes_out_before_the_second_try(rel, monkeypatch):
    r = make(rel, monkeypatch, late=["1"])
    r.g.stop_experiment("End temperature reached.")
    assert r.trace.index("OUTPUT OFF") < r.trace.index("<clear>")


@pytest.mark.parametrize("rel", K6221, ids=L.ids)
def test_the_6221_is_never_cleared_after_its_last_off_command(rel, monkeypatch):
    """A clear can drop a command that is still waiting in the 6221."""
    r = make(rel, monkeypatch)
    r.g.stop_experiment("End temperature reached.")
    last_off = len(r.trace) - 1 - r.trace[::-1].index("OUTP OFF")
    assert "<clear>" not in r.trace[last_off:] and r.trace.count("<clear>") == 1


@every_program
def test_ctrl_c_while_switching_off_still_switches_off(rel, monkeypatch):
    r = make(rel, monkeypatch)
    real, calls = r.src.write, []

    def write(cmd):
        calls.append(cmd)
        if len(calls) == 1:
            raise KeyboardInterrupt
        real(cmd)
    r.src.write = write
    r.b.shutdown()
    assert not r.src.on and r.lake.closed and r.b.source_problem == ""


@pytest.mark.parametrize("rel", [r for r in K2400 + K6221 if "T_Control" in r], ids=L.ids)
def test_ctrl_c_before_the_source_is_switched_off_is_not_silent(rel, monkeypatch):
    r = make(rel, monkeypatch)
    r.lake.write = MagicMock(side_effect=KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        r.b.shutdown()
    assert r.src.on and r.b.source_problem


@pytest.mark.parametrize("rel", [r for r in K6221 if "T_Control" in r], ids=L.ids)
def test_heater_and_source_both_unknown_are_both_named_at_closing(rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    r.lake.outages.append((0, 1e9))
    r.g.stop_experiment("End temperature reached.")
    assert not any(" OFF." in t for t in r.logs), r.logs
    r.g._on_closing()
    assert [c.args[0] for c in r.mod.messagebox.showwarning.call_args_list] == [
        "HEATER STATE UNKNOWN", "K6221 OUTPUT NOT CONFIRMED OFF"]


@pytest.mark.parametrize("rel", K6221, ids=L.ids)
def test_a_6221_that_stays_on_when_the_2182_is_missing_is_reported(rel, monkeypatch):
    r = make(rel, monkeypatch, stuck=True)
    r.src.query = lambda cmd, ask=r.src.query: (
        "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,A01" if cmd == "*IDN?" else ask(cmd))
    meter = MagicMock(query=MagicMock(side_effect=L.VisaIOError("VI_ERROR_TMO")))
    r.b.k6221 = r.b.lakeshore = r.b.cryocon = None
    r.b.rm = MagicMock(open_resource=lambda addr: r.src if addr == "source" else meter)
    with pytest.raises(L.VisaIOError):
        r.b.connect("source", "meter", "lake")
    assert "OUTP? = 1" in r.b.source_problem and r.src.closed and meter.close.called


@pytest.mark.parametrize("stuck", [True, False])
@pytest.mark.parametrize("rel", K6221, ids=L.ids)
def test_a_6221_is_read_back_when_the_thermometer_is_missing(rel, stuck, monkeypatch):
    r = make(rel, monkeypatch, stuck=stuck)
    r.src.query = lambda cmd, ask=r.src.query: (
        "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,A01" if cmd == "*IDN?" else ask(cmd))
    meter = MagicMock(query=lambda cmd: "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1234567,C02")
    gone = MagicMock(side_effect=L.VisaIOError("VI_ERROR_TMO"))
    r.b.k6221 = r.b.lakeshore = r.b.cryocon = None
    r.b.rm = MagicMock(open_resource=lambda addr: {
        "source": r.src, "meter": meter}.get(addr) or MagicMock(query=gone))
    monkeypatch.setattr(r.mod, "open_cryocon_session", gone, raising=False)
    with pytest.raises(L.VisaIOError):
        r.b.connect("source", "meter", "lake")
    assert r.b.source_problem == ("OUTP? = 1" if stuck else "") and r.src.on is stuck
    assert r.src.closed and meter.close.called


@pytest.mark.parametrize("rel", CC34, ids=L.ids)
@pytest.mark.parametrize("dead", [True, False])
def test_the_banner_after_a_failed_start_is_true(dead, rel, monkeypatch):
    """Also when an earlier warning is still in the title."""
    r = make(rel, monkeypatch, dead=dead)
    r.g.is_running, r.b.source_problem = False, "from the last run"
    r.g._validate_and_get_params = MagicMock(side_effect=RuntimeError("empty field"))
    r.g.start_experiment()
    assert ("NOT CONFIRMED OFF" in r.titles[-1]) == dead == bool(r.b.source_problem)


def _link_lost(r):
    """A reconnect try in which nothing answers: every handle is dropped."""
    n = r.b.connect.__code__.co_argcount - 1
    r.b._connect_args, r.b._configure_args = ("source", "meter", "cryocon")[:n], ()
    gone = MagicMock(side_effect=L.VisaIOError("VI_ERROR_RSRC_NFOUND"))
    r.b.rm = MagicMock(open_resource=gone)
    for name in ("open_k2400_checked", "open_cryocon_session"):
        r.monkeypatch.setattr(r.mod, name, gone, raising=False)
    with pytest.raises(L.VisaIOError):
        r.b.reconnect()
    assert getattr(r.b, r.name.lower()) is None


@pytest.mark.parametrize("rel", CC34, ids=L.ids)
def test_stop_while_the_link_is_lost_is_reported(rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    _link_lost(r)
    r.g.stop_experiment("")
    assert r.src.on and warned(r)


@pytest.mark.parametrize("rel", CC34, ids=L.ids)
def test_a_run_that_came_back_stops_without_a_warning(rel, monkeypatch):
    r = make(rel, monkeypatch, dead=True)
    _link_lost(r)
    r.src = Source(r.trace)
    setattr(r.b, r.name.lower(), r.src)        # what a good reconnect() does
    r.g.stop_experiment("")
    assert not r.src.on and not warned(r)


@every_program
def test_answering_no_at_closing_keeps_the_run_going(rel, monkeypatch):
    r = make(rel, monkeypatch)
    r.mod.messagebox.askyesno.return_value = False
    r.g._on_closing()
    assert r.src.on and not r.trace and not r.g.root.destroy.called
