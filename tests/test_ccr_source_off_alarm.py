"""CCR modules: a source or analyzer that is not confirmed off is said on the
banner, in the console and when the window closes (26 Dec 2026).

The real workers, shutdown and close methods on the simulated GPIB bus of
test_ccr_dead_bus_shutdown.py. No hardware, no window."""
import os
import queue
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ccr_dead_bus_shutdown as D  # noqa: E402

SOURCES = [r for r in D.KEITHLEY if "k2400" in r or "k6221_2182" in r]
OFF_COMMANDS = ("OUTP OFF", "OUTPUT OFF", "SOUR:CLE:IMM")


def lose_off(monkeypatch, times):
    """The source takes the off commands, but the first `times` do nothing."""
    real, left = D.Session.write, {c: times for c in OFF_COMMANDS}

    def write(self, cmd):
        if self.addr == D.SRC and left.get(cmd.upper(), 0) > 0:
            left[cmd.upper()] -= 1
            self._io(cmd)
        else:
            real(self, cmd)
    monkeypatch.setattr(D.Session, "write", write)


def end_of_run(r, monkeypatch):
    """The window part of the end of a run. -> (banner, console, close warnings)"""
    g = r.g
    for name in ("root", "lbl_heater_pill", "lbl_status", "_beep", "_redraw_plots", "_refresh_states",
                 "lbl_zone_status", "_handle_point", "_update_heater_indicator", "_passive_word"):
        setattr(g, name, MagicMock())
    console, warned = [], []
    g.log = console.append
    g.is_running, g._closing_pending, g._terminal_status = True, False, None
    for m in r.msgs:
        g.data_queue.put(m)
    g._process_data_queue()
    box = type(g)._finish_close.__globals__["messagebox"]
    monkeypatch.setattr(box, "showwarning", lambda t, m, **_k: warned.append(t + "\n" + m))
    g._on_closing()                        # the run is over; the window is closed later
    assert g.root.destroy.called
    return g.lbl_status.config.call_args.kwargs["text"], "\n".join(console), warned


@D.each(SOURCES)
@pytest.mark.parametrize("fault", ["dead", "ignores_off"])
def test_source_not_confirmed_off_is_shown_everywhere(rel, fault, monkeypatch, tmp_path):
    if fault == "ignores_off":
        lose_off(monkeypatch, 99)
    r = D.run_worker(rel, monkeypatch, tmp_path, (D.SRC,) if fault == "dead" else ())
    assert r.src.on and "Shutdown clean" not in r.log and r.took < 25.0, r.log
    assert r.ls350.replies["RANGE? 1"] == r.ls350.replies["RANGE? 2"] == "0"   # heaters unaffected
    banner, console, warned = end_of_run(r, monkeypatch)
    name = "K6221" if "k6221" in rel else "K2400"
    assert banner.startswith(name) and "HEATERS OFF" not in banner, banner
    assert f"CRITICAL: {name}" in console
    assert len(warned) == 1 and "not confirmed" in warned[0]


@D.each(SOURCES)
@pytest.mark.parametrize("lost", [0, 1], ids=["normal", "first_off_lost"])
def test_source_read_back_as_off_is_a_clean_end(rel, lost, monkeypatch, tmp_path):
    lose_off(monkeypatch, lost)
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    assert not r.src.on and "OUTP?" in r.src.log
    assert "output OFF (read back)" in r.log and "SHUTDOWN WARNINGS" not in r.log, r.log
    banner, console, warned = end_of_run(r, monkeypatch)
    assert not warned and "CRITICAL" not in console
    assert banner == "RUN FINISHED (HEATERS OFF)" or banner.endswith("R-T STOPPED")


@D.each(SOURCES)
def test_a_start_that_never_reaches_the_source_keeps_its_alarm(rel, monkeypatch, tmp_path):
    r = D.run_worker(rel, monkeypatch, tmp_path, (D.SRC,))
    name = "_k6221_problems" if "k6221" in rel else "_k2400_problems"
    before = list(getattr(r.g, name))
    assert before
    r.g.stop_event, r.g.data_queue = threading.Event(), queue.Queue()
    r.bus.dead = {D.LS350}                 # the next Start fails at the LS350
    r.g._run_worker({'ls350_visa': D.LS350, 'ls340_visa': '', 'k_visa': D.SRC, 'k2182_visa': D.NANO,
                     'input': "A", 'guard': "Enforce", 'window_s': 60.0})
    assert list(getattr(r.g, name)) == before


@D.each([r for r in SOURCES if "k6221" in r])
def test_a_late_zero_does_not_pass_for_off(rel):
    """A reply that was still waiting ("0" to a status query) is dropped first."""
    mod = D.S.load(rel)

    class K:
        timeout, on, late, log = 2000, True, ["0"], []

        def clear(self):
            self.late.clear()

        def write(self, cmd):
            self.log.append(cmd)

        def query(self, cmd):
            self.late.append("1" if self.on else "0")
            return self.late.pop(0)
    mod_time, mod.time = mod.time, types.SimpleNamespace(sleep=lambda _s: None)
    try:
        assert mod.k6221_output_off(K()) == ["K6221 OUTP? reads '1'"]
    finally:
        mod.time = mod_time


@D.each([r for r in SOURCES if "k2400" in r])
def test_start_does_not_clear_the_source_alarm(rel):
    gui = D.S.gui_part(rel)
    start = gui[gui.index("    def start_measurement("):gui.index("    def stop_measurement(")]
    assert "_k2400_problems = " not in start


@D.each([r for r in SOURCES if "k2400" in r])
def test_k2400_off_reply_without_a_device_clear_is_not_trusted(rel, monkeypatch):
    """shutdown() fails, the device clear too: a "0" may be an old reply."""
    mod = D.S.load(rel)
    monkeypatch.setattr(mod, "time", types.SimpleNamespace(sleep=lambda _s: None))
    conn = types.SimpleNamespace(timeout=2000, clear=MagicMock(side_effect=D.Timeout("clear")))
    k = types.SimpleNamespace(adapter=types.SimpleNamespace(connection=conn), write=MagicMock(),
                              shutdown=MagicMock(side_effect=KeyError("0")), ask=lambda _c: "0")
    dead = []
    assert "not confirmed" in mod.k2400_output_off(k, dead)[0] and not dead
    conn.clear.side_effect = None
    assert mod.k2400_output_off(k, dead) == []


@D.each([r for r in SOURCES if "k6221" in r])
def test_k6221_that_takes_only_a_device_clear_is_given_up_quickly(rel, monkeypatch):
    mod = D.S.load(rel)
    bus = D.Bus({D.SRC: D.Device({}, on=("out",))})
    monkeypatch.setattr(mod, "time", bus.clock)

    class OnlyClear(D.Session):
        def _io(self, what):
            if what != "<clear>":
                self.bus.clock.now += self.timeout / 1000.0
                raise D.Timeout(what)
    t0, dead = bus.clock.now, []
    assert mod.k6221_output_off(OnlyClear(bus, D.SRC, bus.devices[D.SRC]), 1e-3, dead)
    assert not dead and bus.clock.now - t0 < 15.0


# ------------------------------------------------------------------ Alpha-AN

def lost_alpha(rel, monkeypatch, dead):
    """An Alpha adapter whose reconnect dropped the session and got no new one."""
    mod = D.S.load(rel)
    meter = D.Device({"MBK": "OK", "ACV=0": "OK", "ZCONSPL=0": "OK"}, on=("out",))
    bus = D.Bus({D.SRC: meter, D.LS350: D.ls350_device()})
    monkeypatch.setattr(mod, "time", bus.clock)
    a = mod.AnalyzerPanel.ADAPTER(stop_event=threading.Event())
    a.params = {'lcr_visa': D.SRC}
    a.backend = object.__new__(mod.AlphaAN_Backend)
    a.backend.rm, a.backend.instrument = bus, bus.open_resource(D.SRC)
    a.backend._task_may_be_running = a.backend._alpha_rebooting = False
    bus.dead = {D.SRC}
    monkeypatch.setattr(mod.AlphaAN_Backend, "connect", MagicMock(side_effect=D.Timeout("open")))
    with pytest.raises(D.Timeout):
        a.reconnect()
    assert a.backend.instrument is None
    bus.dead = {D.SRC} if dead else set()
    meter.log.clear()
    return a, meter


@D.each(D.ALPHA)
def test_alpha_left_by_a_failed_reconnect_is_switched_off(rel, monkeypatch):
    a, meter = lost_alpha(rel, monkeypatch, dead=False)
    assert a.close() == [] and "ACV=0" in meter.log and a.bus_dead is False
    meter.log.clear()
    assert a.close() == [] and not meter.log               # nothing more to do


@D.each(D.ALPHA)
def test_alpha_left_by_a_failed_reconnect_and_still_dead_is_reported(rel, monkeypatch):
    a, _meter = lost_alpha(rel, monkeypatch, dead=True)
    problems = a.close()
    assert len(problems) == 1 and "ACV=0) not confirmed after a lost link" in problems[0]
    assert a.bus_dead is True and a.off_again().dead is True


@D.each(D.ALPHA)
def test_alpha_that_answers_is_not_called_dead(rel, monkeypatch):
    """Device clear refused, but the Alpha answers: no interface clear for it."""
    a, meter = lost_alpha(rel, monkeypatch, dead=False)
    meter.replies["ACV=0"] = "ERR"
    monkeypatch.setattr(D.Session, "clear", MagicMock(side_effect=D.Timeout("clear")))
    problems = a.close()
    assert problems and "ACV=0 reads 'ERR'" in problems[0] and a.bus_dead is False


@D.each(D.ALPHA)
@pytest.mark.parametrize("back", [True, False], ids=["answers_again", "stays_away"])
def test_alpha_silent_after_the_reset_of_a_reconnect(rel, back, monkeypatch):
    a, meter = lost_alpha(rel, monkeypatch, dead=False)
    bus = a.backend.rm

    def connect(*_a, **_k):
        a.backend.instrument, a.backend._alpha_rebooting = bus.open_resource(D.SRC), False

    def set_up(_p):
        a.backend._alpha_rebooting = True
        raise ConnectionError("no answer after *RST")
    monkeypatch.setattr(a.backend, "connect", connect, raising=False)
    monkeypatch.setattr(a.backend, "initialize_instrument", set_up, raising=False)
    with pytest.raises(ConnectionError):
        a.reconnect()
    bus.dead = set() if back else {D.SRC}
    problems = a.close()
    assert bool(problems) is (not back) and ("ACV=0" in meter.log) is back


@D.each(D.ALPHA)
def test_alpha_closed_cleanly_is_not_opened_again(rel, monkeypatch):
    a, _meter = lost_alpha(rel, monkeypatch, dead=False)
    a.backend.instrument = a.backend.rm.open_resource(D.SRC)    # set-up failed, link is there
    assert a.close() == []
    monkeypatch.setattr(a.backend.rm, "open_resource", MagicMock(side_effect=AssertionError("reopened")))
    assert a.close() == []


@D.each(D.ALPHA + D.E4980A)
@pytest.mark.parametrize("problems", [[], ["Alpha-AN generator OFF (ACV=0) not confirmed: timeout"]],
                         ids=["off", "not_confirmed"])
@pytest.mark.parametrize("closing", [False, True], ids=["stop", "window_close"])
def test_analyzer_alarm_on_the_banner_and_window_stays(rel, problems, closing, monkeypatch):
    mod = D.S.load(rel)
    cls = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_run_worker"))
    g = object.__new__(cls)
    for name in ("root", "lbl_heater_pill", "lbl_status", "_beep", "_redraw_plots", "_refresh_states",
                 "pause_button", "_passive_word"):
        setattr(g, name, MagicMock())
    console = []
    g.log, g.data_queue, g.worker_done = console.append, queue.Queue(), threading.Event()
    g.data_queue.put(("done", None))
    g.worker_done.set()
    g.is_running, g._closing_pending, g._close_deadline = True, closing, None
    g._heater_problems, g._analyzer_problems = [], problems
    if closing:
        g._poll_close_ready()              # may come before the end of the run is handled
    g._process_data_queue()
    if problems:
        assert "NOT CONFIRMED OFF" in g.lbl_status.config.call_args.kwargs["text"]
        assert "CRITICAL" in console[-1] and not g.root.destroy.called
    else:
        assert not any("CRITICAL" in c for c in console)
        assert g.root.destroy.called == closing


# ------------------------------------------------------------------ E4980A

def lost_lcr(rel, monkeypatch, dead):
    """An E4980A adapter whose reconnect dropped the session and got no new one."""
    mod = D.S.load(rel)
    meter = D.Device({}, on=("out",))
    bus = D.Bus({D.SRC: meter, D.LS350: D.ls350_device()})
    monkeypatch.setattr(mod, "time", bus.clock)
    monkeypatch.setattr(mod.LCR_Backend, "__init__", lambda self, stop_event=None: vars(self).update(
        rm=bus, instrument=None, bus_dead=False, has_opt001=False, stop_event=stop_event))
    a = mod.AnalyzerPanel.ADAPTER(stop_event=threading.Event())
    a.params, a.backend = {'lcr_visa': D.SRC, 'dc_bias': 1.5}, mod.LCR_Backend()
    a.backend.instrument = bus.open_resource(D.SRC)
    bus.dead = {D.SRC}
    monkeypatch.setattr(mod.LCR_Backend, "initialize_instrument", MagicMock(side_effect=D.Timeout("open")))
    for _ in range(2):                                      # the second try has no session
        with pytest.raises(D.Timeout):
            a.reconnect()
    assert a.backend.instrument is None
    bus.dead = {D.SRC} if dead else set()
    meter.log.clear()
    return a, meter


@D.each(D.E4980A)
def test_lcr_left_by_a_failed_reconnect_is_switched_off(rel, monkeypatch):
    a, meter = lost_lcr(rel, monkeypatch, dead=False)
    assert a.close() == [] and ":BIAS:STAT OFF" in meter.log and not meter.on
    meter.log.clear()
    assert a.close() == [] and not meter.log               # nothing more to do


@D.each(D.E4980A)
def test_lcr_left_by_a_failed_reconnect_and_still_dead_is_reported(rel, monkeypatch):
    a, _meter = lost_lcr(rel, monkeypatch, dead=True)
    t0 = a.backend.rm.clock.now
    problems = a.close()
    assert len(problems) == 1 and "DC bias OFF not confirmed after a lost link" in problems[0]
    assert a.off_again().dead is True and a.backend.rm.clock.now - t0 < 10.0


@D.each(D.E4980A)
def test_lcr_that_answers_is_not_called_dead(rel, monkeypatch):
    a, _meter = lost_lcr(rel, monkeypatch, dead=False)
    monkeypatch.setattr(D.Session, "clear", MagicMock(side_effect=D.Timeout("clear")))
    monkeypatch.setattr(D.Session, "query", lambda self, cmd: "1")
    assert a.close() and a.off_again().dead is False


@D.each(D.E4980A)
def test_lcr_alarm_only_for_a_run_with_dc_bias(rel):
    mod = D.S.load(rel)
    cls = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_run_worker"))
    g = object.__new__(cls)

    def end(dc, idn, problems):
        g._note_analyzer_off(types.SimpleNamespace(params={'dc_bias': dc}, idn=idn), problems)
        return list(g._analyzer_problems)
    assert end(0.0, "E4980A", ["not confirmed"]) == []
    assert end(1.5, "E4980A", ["not confirmed"]) == ["not confirmed"]
    assert end(0.0, "", ["never reached"]) == ["not confirmed"]
    assert end(1.5, "", []) == ["not confirmed"]
    assert end(1.5, "E4980A", []) == []


@D.each(D.E4980A)
def test_stop_while_a_reconnect_closes_the_old_link(rel, monkeypatch):
    """No new set-up (15 s on a dead meter) after Stop; the bias still goes off."""
    a, meter = lost_lcr(rel, monkeypatch, dead=False)
    a.open = MagicMock(side_effect=AssertionError("set up after Stop"))
    a.backend.instrument = a.backend.rm.open_resource(D.SRC)
    close = a.backend.close_instrument
    a.backend.close_instrument = lambda: (a.stop_event.set(), close())[1]
    with pytest.raises(Exception, match="Stop pressed"):
        a.reconnect()
    meter.log.clear()
    assert a.close() == [] and ":BIAS:STAT OFF" in meter.log


@D.each(D.E4980A)
def test_lcr_back_after_a_dead_try_is_no_longer_called_dead(rel, monkeypatch):
    a, _meter = lost_lcr(rel, monkeypatch, dead=True)
    assert a.close() and a.off_again().dead is True
    a.backend.rm.dead = set()
    assert a.close() == [] and a.off_again().dead is False


def open_lcr(rel, monkeypatch, dc_bias, ignored):
    """An E4980A adapter with a good link; the meter ignores the first `ignored` OFFs."""
    mod = D.S.load(rel)
    meter = D.Device({}, on=("out",))
    bus = D.Bus({D.SRC: meter})
    monkeypatch.setattr(mod, "time", bus.clock)
    monkeypatch.setattr(mod.LCR_Backend, "__init__", lambda self, stop_event=None: vars(self).update(
        rm=bus, instrument=None, bus_dead=False, has_opt001=False, stop_event=stop_event))
    a = mod.AnalyzerPanel.ADAPTER(stop_event=threading.Event())
    a.params, a.backend = {'lcr_visa': D.SRC, 'dc_bias': dc_bias}, mod.LCR_Backend()
    a.backend.instrument = bus.open_resource(D.SRC)
    real, left = D.Session.write, [ignored]

    def write(self, cmd):
        if cmd == ":BIAS:STAT OFF" and left[0] > 0:
            left[0] -= 1
            self._io(cmd)
        else:
            real(self, cmd)
    monkeypatch.setattr(D.Session, "write", write)
    return a, meter


@D.each(D.E4980A)
def test_lcr_bias_is_read_back_at_a_normal_stop(rel, monkeypatch):
    a, meter = open_lcr(rel, monkeypatch, 1.5, ignored=0)
    assert a.close() == [] and not meter.on and ":BIAS:STAT?" in meter.log
    a, meter = open_lcr(rel, monkeypatch, 1.5, ignored=1)          # sent once more
    assert a.close() == [] and not meter.on
    a, meter = open_lcr(rel, monkeypatch, 1.5, ignored=99)
    problems = a.close()
    assert meter.on and len(problems) == 1 and "BIAS:STAT? reads '1'" in problems[0]
    assert a.off_again().dead is False


@D.each(D.E4980A)
def test_lcr_run_without_a_bias_gets_no_extra_command(rel, monkeypatch):
    a, meter = open_lcr(rel, monkeypatch, 0.0, ignored=0)
    assert a.close() == [] and ":BIAS:STAT OFF" in meter.log and ":BIAS:STAT?" not in meter.log


@D.each(D.ALPHA)
def test_alpha_gives_no_point_until_it_is_set_up_again(rel):
    """A reconnect that failed after *RST: the session answers, but at 0 V (28 Dec 2026)."""
    mod = D.S.load(rel)
    a = object.__new__(mod.AlphaDielectric)
    a.backend = MagicMock()
    a._link_lost = True
    with pytest.raises(ConnectionError, match="not set up again"):
        a.measure(1000.0)
    assert not a.backend.measure_point.called
    a._link_lost = False
    a.backend.measure_point.return_value = (1.0, -1.0, 1000.0, 2, 1)
    assert a.measure(1000.0)[2] == 2
