"""Keithley 6221 Delta Mode: recovery at Start, verified OFF at Stop.

A bus error in the middle of a Delta run used to leave the 6221 armed with its
current on: the shutdown wrote to a session that was no longer listening, did
not check, and the window said "Stopped". The next Start then failed on its
first *IDN? (an armed 6221 ignores it, or a stale reading answers), before the
reset, so only a power cycle helped.

One simulated 6221 (Sim6221: its state outlives the VISA sessions) is used for
the shared recovery block of all 8 Delta GUIs, the five non-CCR backends and
windows, and full worker runs of the two CCR modules and Delta vs Time. No
hardware, no Tk window, and a virtual clock in place of time.
"""

import os
import queue
import re
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

D = "pica/keithley/delta_mode/"
CCR_SENS = D + "Delta_RT_K6221_K2182_CCR_Sensing_GUI.py"
CCR_CTRL = D + "Delta_RT_K6221_K2182_CCR_T_Control_GUI.py"
VS_TIME = D + "Delta_vs_Time_K6221_K2182_GUI.py"
CC34 = D + "Delta_RT_K6221_K2182_CC34_Sensing_GUI.py"
L340_S = D + "Delta_RT_K6221_K2182_L340_Sensing_GUI.py"
L340_C = D + "Delta_RT_K6221_K2182_L340_T_Control_GUI.py"
L350_S = D + "Delta_RT_K6221_K2182_L350_Sensing_GUI.py"
L350_C = D + "Delta_RT_K6221_K2182_L350_T_Control_GUI.py"
WORKER_GUIS = (CCR_SENS, CCR_CTRL, VS_TIME)
LEGACY = (CC34, L340_S, L340_C, L350_S, L350_C)
ALL = WORKER_GUIS + LEGACY

K_ADDR = "GPIB0::13::INSTR"
T_ADDR = "GPIB0::12::INSTR"
K_IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 6221,4101234,D04"
RESET = "*rst; status:preset; *cls"
OFF = ["SOUR:SWE:ABOR", "SOUR:CLE:IMM"]


def _ids(rel):
    return os.path.basename(rel)[:-7].replace("Delta_RT_K6221_K2182_", "")


each_gui = pytest.mark.parametrize("rel", ALL, ids=_ids)
each_worker_gui = pytest.mark.parametrize("rel", WORKER_GUIS, ids=_ids)
each_legacy = pytest.mark.parametrize("rel", LEGACY, ids=_ids)


# ------------------------------------------------------------------- fakes

class Timeout(Exception):
    def __init__(self, what=""):
        super().__init__(f"VI_ERROR_TMO (-1073807339) {what}")


class Clock:
    """In place of a module's `time`."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds


class Sim6221:
    """The instrument. Its state outlives the VISA sessions opened on it."""

    def __init__(self, idn=K_IDN, armed=False, busy=False, stale=(), stuck=False,
                 nvpr=("1",), errors=(), arm_errors=(), refuse_arm=False, on_read=None):
        self.idn = idn
        self.armed = self.output = armed
        self.busy = busy                    # ignores everything until a device clear
        self.stale = list(stale)            # left in the output queue
        self.stuck = stuck                  # abort and clear do not take
        self.nvpr = list(nvpr)
        self.errors = list(errors)
        self.arm_errors = list(arm_errors)
        self.refuse_arm = refuse_arm
        self.on_read = on_read or (lambda sim, n: None)
        self.reads = 0
        self.log = []                       # ("open"|"clear"|"w"|"q"|"close", text)
        self.sessions = []

    def open(self):
        self.log.append(("open", ""))
        self.sessions.append(Session(self))
        return self.sessions[-1]

    @property
    def writes(self):
        return [t for kind, t in self.log if kind == "w"]


class Session:
    def __init__(self, sim):
        self.sim, self.dead, self.closed, self.timeout = sim, False, False, 2000

    def _io(self, kind, text):
        if self.dead or self.closed:
            raise Timeout(f"dead session: {text}")
        self.sim.log.append((kind, text))

    def clear(self):
        self._io("clear", "")
        self.sim.busy, self.sim.stale = False, []

    def write(self, cmd):
        self._io("w", cmd)
        sim = self.sim
        if sim.busy:
            raise Timeout(cmd)
        if cmd == "SOUR:DELT:ARM":
            sim.errors += sim.arm_errors
            sim.armed = sim.output = not sim.refuse_arm
        elif cmd == "SOUR:SWE:ABOR" and not sim.stuck:
            sim.armed = False
        elif cmd == "SOUR:CLE:IMM" and not sim.stuck:
            sim.output = False

    def query(self, cmd):
        self._io("q", cmd)
        sim = self.sim
        if sim.stale:
            return sim.stale.pop(0)
        if sim.busy:
            raise Timeout(cmd)
        if cmd == "*IDN?":
            return sim.idn + "\n"
        if cmd == "SOUR:DELT:NVPR?":
            reply = sim.nvpr.pop(0) if len(sim.nvpr) > 1 else sim.nvpr[0]
            if isinstance(reply, Exception):
                raise reply
            return reply
        if cmd == "SOUR:DELT:ARM?":
            return "1" if sim.armed else "0"
        if cmd == "OUTP?":
            return "1" if sim.output else "0"
        if cmd == "SYST:ERR?":
            return sim.errors.pop(0) if sim.errors else '0,"No error"'
        if cmd == "SENSe:DATA:FRESh?":
            sim.reads += 1
            sim.on_read(sim, sim.reads)
            if self.dead:
                raise Timeout(cmd)
            return "+1.000000E-03,+1.0E+00"
        return "0"

    def close(self):
        self.sim.log.append(("close", ""))
        self.closed = True


class RM:
    """Resource manager: Sim6221 opens a new session, anything else is shared."""

    def __init__(self, k6221, other=None):
        self.devices = {K_ADDR: k6221, T_ADDR: other}

    def open_resource(self, addr, **_kw):
        dev = self.devices[addr]
        return dev.open() if isinstance(dev, Sim6221) else dev

    def close(self):
        raise AssertionError("rm.close() must never be called: shared bus")


def no_sleep(_seconds):
    pass


def lose_session(sim):
    """The bus error: this session never answers again and Delta stays on."""
    sim.sessions[-1].dead = True
    sim.busy = True


@pytest.fixture
def mod(rel, monkeypatch):
    m = S.load(rel)
    monkeypatch.setattr(m, "time", Clock())
    return m


# --------------------------------------------------------- the shared blocks

def _block(rel, start, end):
    text = S.read_text(rel)
    assert text.count(start) == text.count(end) == 1, rel
    return text[text.index(start):text.index(end)]


def test_recovery_blocks_are_identical_and_outside_the_ccr_block():
    a = ("# K6221 DELTA RECOVERY BLOCK", "# END OF K6221 DELTA RECOVERY BLOCK")
    b = ("# K6221 GUI STATE BLOCK", "# END OF K6221 GUI STATE BLOCK")
    assert len({_block(rel, *a) for rel in ALL}) == 1
    assert len({_block(rel, *b) for rel in LEGACY}) == 1
    assert _block(ALL[0], *a).isascii()
    for rel in (CCR_SENS, CCR_CTRL):
        text = S.read_text(rel)
        assert text.index(S.END) < text.index(a[0]), rel


@each_gui
def test_no_bus_wide_action_and_no_old_shutdown(rel):
    def code_of(text):
        return "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
    raw = S.read_text(rel)
    code = code_of(raw)
    block = code_of(_block(rel, "# K6221 DELTA RECOVERY BLOCK", "# END OF K6221 DELTA RECOVERY BLOCK"))
    assert "send_ifc" not in block and "rm.close" not in block
    if rel in (CCR_SENS, CCR_CTRL):
        # Last-resort shutdown IFC lives exclusively in CCR COMMON BLOCK's last_resort_ifc().
        ccr_end = raw.index(S.END)
        assert "send_ifc" not in code_of(raw[ccr_end:])
        assert code_of(raw[:ccr_end]).count("send_ifc(") == 1
    else:
        assert "send_ifc" not in code
    assert '"SOUR:CLE"' not in code
    assert not re.search(r"""keithley\.write\(["']\*RST""", code)
    # Every 6221 goes through the verified connect.
    assert "connect_verified_k6221(" in code and "setup_keithley_delta(" in code


@each_gui
def test_idn_check_is_not_fooled_by_a_reading_or_a_serial_number(rel, mod):
    assert mod.is_k6221_idn(K_IDN)
    assert mod.is_k6221_idn("KEITHLEY,6221,1,1")
    for bad in ("+1.662210E-03,+1.622100E+02", "LSCI,MODEL350,6221001,1.0", "", None,
                "KEITHLEY INSTRUMENTS INC.,MODEL 2400,6221001,C32"):
        assert not mod.is_k6221_idn(bad), bad


# ----------------------------------------------------------------- recover

@each_gui
def test_recover_order_check_and_timeout(rel, mod):
    sim = Sim6221(armed=True)
    k = sim.open()
    k.timeout = 25000
    naps = []
    assert mod.recover_k6221_delta(k, sleep_fn=naps.append) == (True, [])
    assert sim.log[1:] == [("clear", ""), ("w", OFF[0]), ("w", OFF[1]),
                           ("q", "SOUR:DELT:ARM?"), ("q", "OUTP?")]
    assert not sim.armed and not sim.output
    assert k.timeout == 25000 and naps == [0.2, 0.2, 0.2]


@each_gui
def test_recover_needs_both_replies_off(rel, mod):
    for armed, output, ok in (("0", "0", True), ("OFF", "OFF", True), ("0.0", "0", True),
                              ("1", "0", False), ("0", "1", False), ("0", "ON", False),
                              ("+1.0E-03", "0", False), ("", "", False)):
        k = types.SimpleNamespace(                    # no clear(), no timeout
            write=lambda c: None,
            query=lambda c: armed if "ARM?" in c else output)
        got, problems = mod.recover_k6221_delta(k, sleep_fn=no_sleep)
        assert got is ok, (armed, output)
        assert len(problems) == (0 if ok else 2)
        if not ok:
            assert f"still armed={armed}, output={output}" in problems[-1]


@each_gui
def test_recover_goes_on_after_a_failed_clear_and_a_failed_abort(rel, mod):
    sim = Sim6221(armed=True)
    k = sim.open()
    real, fails = k.write, [True]

    def write(cmd):
        if cmd == OFF[0] and fails:
            fails.pop()
            raise Timeout(cmd)
        real(cmd)
    k.write = write
    k.clear = MagicMock(side_effect=Timeout("clear"))
    ok, problems = mod.recover_k6221_delta(k, sleep_fn=no_sleep)
    assert ok and not sim.armed and not sim.output      # second attempt
    assert sum("device clear failed" in p for p in problems) == 2
    assert any("SOUR:SWE:ABOR failed" in p for p in problems)


# ---------------------------------------------------------------- shutdown

@each_gui
def test_shutdown_states(rel, mod):
    assert mod.shutdown_k6221_delta(None) == ("never_connected", [])

    sim = Sim6221(armed=True)
    assert mod.shutdown_k6221_delta(sim.open(), RM(sim), K_ADDR) == ("verified_off", [])
    assert len(sim.sessions) == 1 and sim.sessions[0].closed

    sim = Sim6221(armed=True, stuck=True)
    status, problems = mod.shutdown_k6221_delta(sim.open(), RM(sim), K_ADDR)
    assert status == "not_confirmed" and any("still armed=1, output=1" in p for p in problems)
    assert len(sim.sessions) == 2 and all(s.closed for s in sim.sessions)


@each_gui
def test_shutdown_reopens_a_dead_session(rel, mod):
    sim = Sim6221(armed=True)
    k = sim.open()
    lose_session(sim)
    status, problems = mod.shutdown_k6221_delta(k, RM(sim), K_ADDR)
    assert status == "verified_off" and problems
    assert not sim.armed and not sim.output
    assert sim.log[1:] == [("close", ""), ("open", ""), ("clear", ""), ("w", OFF[0]), ("w", OFF[1]),
                           ("q", "SOUR:DELT:ARM?"), ("q", "OUTP?"), ("close", "")]


@each_gui
def test_shutdown_never_raises(rel, mod):
    k = MagicMock()
    for name in ("write", "query", "clear", "close"):
        getattr(k, name).side_effect = Timeout(name)
    rm = types.SimpleNamespace(open_resource=MagicMock(side_effect=Timeout("open")))
    for args in ((), (rm, K_ADDR)):
        status, problems = mod.shutdown_k6221_delta(k, *args)
        assert status == "not_confirmed" and any("close failed" in p for p in problems)
    assert any("reopen failed" in p for p in problems)


@each_gui
def test_report_says_clean_only_when_it_is(rel, mod):
    report = mod.k6221_shutdown_report
    assert report("verified_off", []) == ["Shutdown clean: K6221 verified OFF, sessions closed."]
    assert report("never_connected", []) == [
        "Shutdown clean: sessions closed (K6221 was not connected)."]
    for args in (("not_confirmed", ["x"]), ("not_confirmed", ["x"], ["RANGE 1,0 failed"]),
                 ("verified_off", ["retry"]), ("verified_off", [], ["RANGE 1,0 failed"]),
                 ("never_connected", [], [], ["earlier"])):
        text = "\n".join(report(*args))
        assert "clean" not in text.lower(), args
        assert ("CRITICAL" in text) is (args[0] != "verified_off"), args
        if "CRITICAL" in text:
            assert "LOCAL" in text and "EXIT" in text and "OUTPUT OFF" in text
            assert "click Start to auto-recover" in text


# ----------------------------------------------------------------- connect

@each_gui
def test_connect_recovers_a_busy_6221(rel, mod):
    sim = Sim6221(armed=True, busy=True)
    k, idn = mod.connect_verified_k6221(RM(sim), K_ADDR, work_timeout_ms=30000, log_fn=no_sleep)
    assert idn == K_IDN and k.timeout == 30000 and not k.closed
    assert sim.log == [("open", ""), ("q", "*IDN?"), ("clear", ""), ("q", "*IDN?"),
                       ("clear", ""), ("w", OFF[0]), ("w", OFF[1]),
                       ("q", "SOUR:DELT:ARM?"), ("q", "OUTP?")]
    assert not sim.armed and not sim.output


@each_gui
def test_connect_recovers_from_a_stale_reading(rel, mod):
    # The second one contains "6221", so a plain substring test would take it.
    for stale in ("+1.234560E-03,+1.0E+00", "+1.662210E-03,+1.0E+00"):
        sim = Sim6221(armed=True, stale=[stale])
        _k, idn = mod.connect_verified_k6221(RM(sim), K_ADDR, log_fn=no_sleep)
        assert idn == K_IDN and not sim.armed
        assert [t for kind, t in sim.log if kind == "q"][:2] == ["*IDN?", "*IDN?"]


@each_gui
def test_connect_writes_nothing_to_a_wrong_or_silent_instrument(rel, mod):
    for sim, text in ((Sim6221(idn=S.LS350_IDN), "not a Keithley Model 6221"),
                      (Sim6221(idn="LSCI,MODEL350,6221001,1.0"), "not a Keithley Model 6221"),
                      (Sim6221(), "LOCAL")):
        if text == "LOCAL":
            Session.clear, real = (lambda self: self._io("clear", "")), Session.clear
            sim.busy = True                             # and stays silent
        try:
            with pytest.raises(RuntimeError, match=text):
                mod.connect_verified_k6221(RM(sim), K_ADDR, log_fn=no_sleep)
        finally:
            if text == "LOCAL":
                Session.clear = real
        assert sim.log == [("open", ""), ("q", "*IDN?"), ("clear", ""), ("q", "*IDN?"), ("close", "")]


@each_gui
def test_connect_refuses_a_6221_that_stays_armed(rel, mod):
    sim = Sim6221(armed=True, stuck=True)
    logs = []
    with pytest.raises(mod.K6221StillOnError, match="LOCAL"):
        mod.connect_verified_k6221(RM(sim), K_ADDR, log_fn=logs.append)
    assert sim.sessions[0].closed and RESET not in sim.writes
    assert any("still armed=1" in m for m in logs)


# ------------------------------------------------------------------- setup

def _setup(mod, **kw):
    sim, logs = Sim6221(**kw), []
    k = sim.open()
    k.timeout = 25000
    return sim, logs, k, lambda: mod.setup_keithley_delta(k, 1e-6, 10.0, log_fn=logs.append)


@each_gui
def test_setup_normal_sequence(rel, mod):
    sim, logs, k, run = _setup(mod)
    run()
    assert sim.writes == [RESET, "SOUR:DELT:HIGH 1e-06", "SOUR:CURR:COMP 10.0",
                          "SOUR:DELT:ARM", "INIT:IMM"]
    assert logs == [] and k.timeout == 25000


@each_gui
def test_setup_refuses_a_leftover_armed_state(rel, mod):
    sim, _logs, _k, run = _setup(mod, armed=True)
    with pytest.raises(RuntimeError, match="not disarmed"):
        run()
    assert "SOUR:DELT:ARM" not in sim.writes and "INIT:IMM" not in sim.writes


@each_gui
def test_setup_polls_nvpr(rel, mod):
    sim, logs, _k, run = _setup(mod, nvpr=["0", Timeout("NVPR"), "1"])
    run()
    queries = [t for kind, t in sim.log if kind == "q"]
    assert queries.count("SOUR:DELT:NVPR?") == 3
    assert "INIT:IMM" in sim.writes and not any("after 4 tries" in m for m in logs)

    sim, logs, _k, run = _setup(mod, nvpr=["0"])
    run()
    assert [t for kind, t in sim.log if kind == "q"].count("SOUR:DELT:NVPR?") == 4
    assert any("NVPR? = 0 after 4 tries" in m for m in logs)


@each_gui
def test_setup_drains_old_errors_before_arming(rel, mod):
    # -221 is fatal after ARM, but this one was there before it.
    sim, logs, _k, run = _setup(mod, errors=['-113,"Undefined header"', '-221,"Settings conflict"'])
    run()
    assert "INIT:IMM" in sim.writes
    assert sum("before arming" in m for m in logs) == 2
    cmds = [t for _kind, t in sim.log]
    assert cmds.index("SYST:ERR?") < cmds.index("SOUR:DELT:ARM")

    sim, logs, _k, run = _setup(mod, errors=['-350,"Queue overflow"'] * 50)
    run()                                               # the drain is bounded
    assert sum("before arming" in m for m in logs) == 8


@each_gui
def test_negative_current_is_refused_with_the_reason(rel, mod):
    # A 6221 that refuses the value keeps its 1 mA default (6221 manual, Table 5-3).
    for bad in (-1e-6, -0.105):
        sim, _logs, k, _run = _setup(mod)
        with pytest.raises(ValueError, match="negative.*Why:.*1 mA"):
            mod.setup_keithley_delta(k, bad, 10.0, log_fn=lambda m: None)
        assert sim.writes == []                         # nothing reached the 6221
    for bad in (0.0, 0.106, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="above 0"):
            mod.check_delta_current(bad)
    for good in (1e-12, 1e-6, 0.105):
        mod.check_delta_current(good)
    text = S.read_text(rel)
    assert text.count("check_delta_current(") == 3      # def, setup, and at Start


@each_gui
def test_setup_does_not_arm_after_a_refused_setting(rel, mod):
    sim, _logs, _k, run = _setup(mod, errors=['-222,"Parameter data out of range"'])
    with pytest.raises(RuntimeError, match="not started"):
        run()
    assert "SOUR:DELT:ARM" not in sim.writes and "INIT:IMM" not in sim.writes


@each_gui
def test_setup_stops_on_a_fatal_arm_error(rel, mod):
    for error in ('-221,"Settings conflict"', '-241,"Hardware missing"', '+419,"Not permitted"'):
        sim, _logs, _k, run = _setup(mod, arm_errors=[error])
        with pytest.raises(RuntimeError, match=re.escape(error.split(",")[0])):
            run()
        assert "INIT:IMM" not in sim.writes
        assert not sim.armed and not sim.output         # recovered at once

    sim, logs, _k, run = _setup(mod, arm_errors=['-222,"Parameter data out of range"'])
    run()                                               # logged, not fatal
    assert "INIT:IMM" in sim.writes and any("-222" in m for m in logs)


@each_gui
def test_setup_needs_arm_to_read_1(rel, mod):
    sim, _logs, _k, run = _setup(mod, refuse_arm=True)
    with pytest.raises(RuntimeError, match="failed to arm"):
        run()
    assert "INIT:IMM" not in sim.writes


# --------------------------------------------- the three GUIs with a worker

def _worker_gui(rel, m, monkeypatch, sim, ls350, use_ls350=True, points=3):
    """GUI object without Tk, its fakes and a run(); returns (gui, run)."""
    cls = getattr(m, {CCR_SENS: "DeltaCCRSensingGUI", CCR_CTRL: "DeltaCCRTControlGUI",
                      VS_TIME: "DeltaVsTimeGUI"}[rel])
    rm = RM(sim, ls350)
    g = object.__new__(cls)
    g.stop_event, g.worker_done = threading.Event(), threading.Event()
    g.cmd_queue, g.data_queue = queue.Queue(), queue.Queue()
    g._heater_problems = []
    put = g.data_queue.put           # a dead link ends only at Stop

    def stop_when_reported(msg):
        put(msg)
        if any(x in str(msg[1]) for x in ("T is still logged", "LS350 not answering", "NOT ANSWERING:")):
            g.stop_event.set()
    g.data_queue.put = stop_when_reported
    if rel == VS_TIME:
        g._open_rm = lambda: rm
    else:
        monkeypatch.setattr(m, "_pyvisa", types.SimpleNamespace(ResourceManager=lambda: rm))
    fault = sim.on_read

    def on_read(s, n):
        fault(s, n)
        if n >= points:
            g.stop_event.set()
    sim.on_read = on_read

    def run(folder, name="run.csv"):
        base = types.SimpleNamespace(base_cfg=lambda n, **kw: dict({
            'sample': "S", 'current': 1e-6, 'compliance': 10.0, 'delay': 0.2, 'input': "A",
            'k_visa': K_ADDR, 'ls350_visa': T_ADDR if use_ls350 else "", 'ls340_visa': "",
            'label_a': "a", 'label_b': "b", 'filepath': str(folder / n)}, **kw))
        g.stop_event.clear()
        g.worker_done.clear()
        if rel == VS_TIME:
            g._run_worker(base.base_cfg(name, duration_s=None, window=5), g.data_queue, g.stop_event)
        elif rel == CCR_CTRL:
            g._run_worker(S.ctrl_cfg(base, m, name))
        else:
            g._run_worker(S.sens_cfg(base, m, name, guard=next(
                x for x in m.GUARD_MODES if x.startswith("Enforce"))))
        assert g.worker_done.is_set()
        return _pump(g, m)
    return g, run


def _pump(g, m):
    """Let the GUI side handle the worker's messages: (log text, status texts)."""
    logs = []
    for name in ("root", "lbl_status", "lbl_heater_pill", "lbl_zone_status", "lbl_power_legend",
                 "lbl_out1_limit", "start_button",
                 "stop_button", "_redraw_plots", "_refresh_states", "_handle_point",
                 "_update_heater_indicator", "_beep"):
        setattr(g, name, MagicMock())
    g.passive_mode_var = types.SimpleNamespace(get=lambda: "Cooling")
    g.log = logs.append
    g.is_running, g._closing_pending, g._terminal_status, g._plot_id = True, False, None, None
    g._process_data_queue()
    assert g.is_running is False
    return "\n".join(logs), [c.kwargs["text"] for c in g.lbl_status.config.call_args_list]


@each_worker_gui
def test_run_ends_verified_off(rel, mod, monkeypatch, tmp_path):
    sim = Sim6221()
    g, run = _worker_gui(rel, mod, monkeypatch, sim, S.ls350_fake())
    logs, status = run(tmp_path)
    assert "RUNTIME ERROR" not in logs, logs
    assert sim.reads == 3 and not sim.armed and not sim.output
    assert re.search(r"Shutdown clean: .*K6221 verified OFF, sessions closed\.", logs), logs
    assert "CRITICAL" not in logs + "".join(status)
    assert not g._k6221_problems and all(s.closed for s in sim.sessions)


@each_worker_gui
def test_bus_error_mid_run_reopens_and_turns_off(rel, mod, monkeypatch, tmp_path):
    sim = Sim6221(on_read=lambda s, n: lose_session(s) if n == 2 else None)
    g, run = _worker_gui(rel, mod, monkeypatch, sim, S.ls350_fake(), points=99)
    logs, status = run(tmp_path)
    assert "RUNTIME ERROR" not in logs
    assert ("NOT ANSWERING" if rel == VS_TIME else "T is still logged") in logs
    assert not sim.armed and not sim.output and len(sim.sessions) == 2
    assert "K6221 verified OFF." in logs and "Shutdown clean" not in logs
    assert "MAY STILL BE ON" not in status[-1] and not g._k6221_problems


@each_worker_gui
def test_unconfirmed_off_is_shown_until_a_later_run_clears_it(rel, mod, monkeypatch, tmp_path):
    def fault(s, n):
        if n == 2:
            s.stuck = True
    sim = Sim6221(on_read=fault)
    g, run = _worker_gui(rel, mod, monkeypatch, sim, S.ls350_fake())
    logs, status = run(tmp_path)
    assert sim.armed and sim.output
    assert "Shutdown clean" not in logs and "cleared" not in logs.split("CRITICAL")[0]
    assert "LOCAL" in logs and "OUTPUT OFF" in logs and "click Start to auto-recover" in logs
    assert "K6221 MAY STILL BE ON" in status[-1] and status[-1].startswith("CRITICAL")
    assert g._k6221_problems

    # Closing the idle window warns.
    box = MagicMock()
    monkeypatch.setattr(mod, "messagebox", box)
    g._on_closing()
    box.showwarning.assert_called_once()
    assert "K6221 MAY STILL BE ON" in box.showwarning.call_args.args[0]
    g.root.destroy.assert_called_once()

    # Next Start while the 6221 stays stuck: refused, still not "clean".
    logs, status = run(tmp_path, "run2.csv")
    assert "Shutdown clean" not in logs and "K6221 MAY STILL BE ON" in status[-1]
    assert sim.writes.count(RESET) == 1                 # not started again

    # A Start that never reaches the 6221 does not hide the old state.
    sim.idn = S.LS340_IDN
    logs, status = run(tmp_path, "run3.csv")
    assert "Shutdown clean" not in logs and "K6221 MAY STILL BE ON" in status[-1]

    # The 6221 listens again: this Start recovers it without a power cycle.
    sim.idn, sim.stuck, sim.busy, sim.reads, sim.on_read = K_IDN, False, True, 0, (
        lambda s, n: g.stop_event.set() if n >= 2 else None)
    logs, status = run(tmp_path, "run4.csv")
    assert "RUNTIME ERROR" not in logs, logs
    assert "Shutdown clean" in logs and not sim.armed and not g._k6221_problems
    assert "MAY STILL BE ON" not in status[-1]


@each_worker_gui
def test_wrong_instrument_is_never_written_to(rel, mod, monkeypatch, tmp_path):
    sim = Sim6221(idn=S.LS340_IDN)
    _g, run = _worker_gui(rel, mod, monkeypatch, sim, S.ls350_fake())
    logs, status = run(tmp_path)
    assert sim.writes == [] and sim.sessions[0].closed
    assert "not a Keithley Model 6221" in logs
    assert "sessions closed (K6221 was not connected)" in logs
    assert "K6221 cleared" not in logs and "K6221 verified OFF" not in logs
    assert status[-1].startswith("ERROR")


@each_worker_gui
def test_ls350_failure_does_not_skip_the_6221(rel, mod, monkeypatch, tmp_path):
    """The LS350 dies in the run: the 6221 is still taken out of Delta Mode."""
    ls = S.ls350_fake()
    order = []

    def fault(s, n):
        if n == 2:
            def dead(cmd):
                order.append((cmd, s.armed))
                raise Timeout(cmd)
            ls.write = ls.query = dead
    sim = Sim6221(on_read=fault)
    g, run = _worker_gui(rel, mod, monkeypatch, sim, ls, points=6)
    logs, _status = run(tmp_path)
    assert not sim.armed and not sim.output and not g._k6221_problems
    if rel != VS_TIME:                                  # there it is read only
        assert "Shutdown clean" not in logs and g._heater_problems
        heater_off = [armed for cmd, armed in order if cmd.startswith("RANGE 1,0")]
        # Passive: current off first. T-control: heaters off first.
        assert heater_off and all(a is (rel == CCR_CTRL) for a in heater_off)


@pytest.mark.parametrize("rel", (CCR_SENS, CCR_CTRL), ids=_ids)
def test_even_a_raising_lake_shore_shutdown_keeps_the_6221_safe(rel, mod, monkeypatch, tmp_path):
    sim = Sim6221()
    g, run = _worker_gui(rel, mod, monkeypatch, sim, S.ls350_fake())
    monkeypatch.setattr(mod, "safe_shutdown", MagicMock(side_effect=RuntimeError("bug")))
    logs, _status = run(tmp_path)
    assert not sim.armed and not sim.output
    assert "LS350 shutdown failed: bug" in logs and g._heater_problems


@each_worker_gui
def test_window_close_waits_for_the_worker(rel, mod, monkeypatch):
    g, _run = _worker_gui(rel, mod, monkeypatch, Sim6221(), None)
    box = MagicMock()
    monkeypatch.setattr(mod, "messagebox", box)
    g.root, g._beep, g.log = MagicMock(), MagicMock(), MagicMock()
    g.is_running = True
    g._on_closing()
    assert g._close_deadline - mod.time.monotonic() == g.CLOSE_WAIT_S >= 60
    g.root.destroy.assert_not_called()
    mod.time.now += 61
    box.askyesno.return_value = False                   # keep waiting
    g._poll_close_ready()
    assert "K6221" in box.askyesno.call_args.args[0]
    g.root.destroy.assert_not_called()
    g._k6221_problems = ["still armed=1, output=1"]
    g.worker_done.set()
    g._poll_close_ready()
    box.showwarning.assert_called_once()
    g.root.destroy.assert_called_once()


def test_t_control_banner_names_both_dangers(monkeypatch):
    m = S.load(CCR_CTRL)
    g = object.__new__(m.DeltaCCRTControlGUI)
    g.data_queue, g.worker_done = queue.Queue(), threading.Event()
    g.data_queue.put(("status", ("COMPLETE: 300 K REACHED (HEATERS OFF)", "green")))
    g.data_queue.put(("done", None))
    g._heater_problems, g._k6221_problems = ["RANGE 1,0 failed"], ["still armed=1"]
    _logs, status = _pump(g, m)
    assert "HEATER STATE UNKNOWN" in status[-1] and "K6221 MAY STILL BE ON" in status[-1]


# ------------------------------------------------- the five non-CCR modules

class FakeTController:
    """Lake Shore 340/350 or Cryo-con; dead = every exchange times out."""

    def __init__(self, idn):
        self.idn, self.dead, self.closed, self.writes, self.state = idn, False, False, [], {}
        self.on_write = lambda cmd: None

    def write(self, cmd):
        if self.dead:
            raise Timeout(cmd)
        self.on_write(cmd)
        self.writes.append(cmd)

    def query(self, cmd):
        if self.dead:
            raise Timeout(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd.startswith("CSET?"):
            return "A,1,1,1"
        if cmd.startswith("CLIMIT?"):
            return "400,0,0,4,5"
        if cmd.startswith("CMODE?"):
            return "1"
        if "UNITS" in cmd:
            return "K"
        return "0" if cmd.startswith(("RDGST", "RANGE", "HTRST")) else "100.0"

    def close(self):
        self.closed = True


def _legacy(rel, m, monkeypatch, sim):
    """(backend, temperature controller, start()) on the simulated bus."""
    idn = {CC34: "Cryocon Model 34, Rev 3.03A", L340_S: S.LS340_IDN, L340_C: S.LS340_IDN,
           L350_S: S.LS350_IDN, L350_C: S.LS350_IDN}[rel]
    t = FakeTController(idn)
    rm = RM(sim, t)
    monkeypatch.setattr(m, "pyvisa", types.SimpleNamespace(
        ResourceManager=lambda: rm, errors=types.SimpleNamespace(VisaIOError=Timeout)))
    be = (m.Active_Delta_Backend if "T_Control" in rel else m.Combined_Backend)()

    def start():
        if "T_Control" in rel:
            be.initialize_instruments(K_ADDR, T_ADDR)
            be.setup_keithley_delta(1e-6, 10.0)
        else:
            be.initialize_instruments({
                'apply_current': 1e-6, 'compliance_v': 10.0, 'keithley_visa': K_ADDR,
                'lakeshore_visa': T_ADDR, 'cryocon_visa': T_ADDR, 'heater_off': False})
    return be, t, start


@each_legacy
def test_legacy_start_recovers_and_stop_verifies(rel, mod, monkeypatch, capsys):
    sim = Sim6221(armed=True, busy=True)
    be, t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    assert sim.writes[:3] == OFF + [RESET] and sim.writes[-1] == "INIT:IMM"
    assert be.k6221_status == "connected" and sim.sessions[0].timeout == (
        10000 if "T_Control" in rel else 25000)      # the cutoff must not wait 25 s
    be.close_instruments()
    assert be.k6221_status == "verified_off" and not sim.armed and not sim.output
    assert sim.writes[-2:] == OFF and sim.sessions[0].closed and t.closed
    assert "Shutdown clean: K6221 verified OFF" in capsys.readouterr().out
    be.close_instruments()                              # nothing open: no change
    assert be.k6221_status == "verified_off" and len(sim.sessions) == 1


@each_legacy
def test_legacy_dead_sessions_still_end_with_the_6221_off(rel, mod, monkeypatch):
    sim = Sim6221()
    be, t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    lose_session(sim)
    t.dead = True                                       # and the controller too
    be.close_instruments()
    assert be.k6221_status == "verified_off" and not sim.armed and not sim.output
    assert be.keithley is None and t.closed
    if "T_Control" in rel:
        assert "VI_ERROR_TMO" in be.heater_problem


@pytest.mark.parametrize("rel", (L340_C, L350_C), ids=_ids)
def test_legacy_t_control_turns_the_heater_off_first(rel, mod, monkeypatch):
    sim = Sim6221()
    be, t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    seen = []
    t.on_write = lambda cmd: seen.append((cmd, sim.armed))
    be.close_instruments()
    off = "RANGE 0" if rel == L340_C else "RANGE 1,0"
    assert (off, True) in seen and be.heater_problem == ""
    assert not sim.armed


def test_l340_range_0_is_sent_when_ramp_off_fails(monkeypatch):
    m = S.load(L340_C)
    be = m.Active_Delta_Backend.__new__(m.Active_Delta_Backend)
    sent = []

    def write(cmd):
        sent.append(cmd)
        if cmd.startswith("RAMP"):
            raise Timeout(cmd)
    be.lakeshore = types.SimpleNamespace(write=write)
    with pytest.raises(Timeout):
        be.stop_ramp()
    assert sent == ["RAMP 1,0,0", "RANGE 0"]


@each_legacy
def test_legacy_wrong_instrument_gets_no_write(rel, mod, monkeypatch):
    sim = Sim6221(idn=S.LS350_IDN)
    be, _t, start = _legacy(rel, mod, monkeypatch, sim)
    with pytest.raises(RuntimeError, match="not a Keithley Model 6221"):
        start()
    be.close_instruments()
    assert sim.writes == [] and sim.sessions[0].closed
    assert be.k6221_status == "never_connected"


def test_cc34_reconnect_recovers_the_6221(monkeypatch):
    m = S.load(CC34)
    monkeypatch.setattr(m, "time", Clock())
    sim = Sim6221()
    be, _t, start = _legacy(CC34, m, monkeypatch, sim)
    start()
    lose_session(sim)
    be.reconnect()
    assert be.k6221_status == "connected" and sim.armed
    assert be.get_measurement()[1] == 1e-3
    assert sim.writes.count(RESET) == 2


def _legacy_gui(rel, m, monkeypatch, be):
    cls = m.Advanced_Delta_GUI if "T_Control" in rel else m.MeasurementAppGUI
    g = cls.__new__(cls)
    for name in ("root", "canvas", "start_button", "stop_button", "sensor_cb", "heater_off_cb",
                 "_refresh_plot", "_beep", "_set_ls_banner", "_show_banner", "_set_keep_awake"):
        setattr(g, name, MagicMock())
    g.logs, g.backend = [], be
    g.log = g.logs.append
    g.is_running, g.is_stabilizing, g.data_file_handle = True, False, None
    g.stop_event, g.data_queue, g.measurement_thread = threading.Event(), queue.Queue(), None
    g._stopping, g._close_after_stop, g._pending_rows = False, False, []
    g._write_error_logged = False
    label, box = MagicMock(), MagicMock()
    monkeypatch.setattr(m.tk, "Label", label)
    monkeypatch.setattr(m, "messagebox", box)
    return g, label, box


@each_legacy
def test_legacy_window_shows_an_unconfirmed_off(rel, mod, monkeypatch):
    sim = Sim6221()
    be, _t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    sim.stuck = True
    g, label, box = _legacy_gui(rel, mod, monkeypatch, be)
    g.stop_measurement()
    text = "\n".join(g.logs)
    assert "CRITICAL" in text and "LOCAL" in text and "click Start to auto-recover" in text
    assert "onnections closed" not in text
    assert "MAY STILL BE ON" in label.call_args.kwargs["text"]
    label.return_value.place.assert_called_once()
    box.showinfo.assert_not_called()
    assert g.is_running is False

    box.reset_mock()
    g._on_closing()
    box.showwarning.assert_called_once()
    g.root.destroy.assert_called_once()

    # A failed Start is refused by the stuck 6221; a good one removes the strip.
    with pytest.raises(mod.K6221StillOnError):
        start()
    be.close_instruments()
    assert g.show_k6221_state() is True
    sim.stuck = False
    start()
    assert g.show_k6221_state() is False
    label.return_value.place_forget.assert_called_once()
    be.close_instruments()
    box.reset_mock()
    g._on_closing()
    box.showwarning.assert_not_called()


@each_legacy
def test_legacy_clean_stop_shows_no_warning(rel, mod, monkeypatch):
    sim = Sim6221()
    be, _t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    g, label, box = _legacy_gui(rel, mod, monkeypatch, be)
    g.stop_measurement()
    assert not sim.armed and "CRITICAL" not in "\n".join(g.logs)
    label.assert_not_called()
    box.showwarning.assert_not_called()


def test_cc34_busy_worker_at_stop_is_not_called_clean(monkeypatch):
    m = S.load(CC34)
    monkeypatch.setattr(m, "time", Clock())
    be, _t, start = _legacy(CC34, m, monkeypatch, Sim6221())
    start()
    g, _label, _box = _legacy_gui(CC34, m, monkeypatch, be)
    g.measurement_thread = types.SimpleNamespace(is_alive=lambda: True)
    g.stop_measurement()
    g.root.after.assert_called_once()                   # polls, no freeze
    m.time.now += g.STOP_WAIT_S + 1
    g._poll_worker_stopped(True)
    text = "\n".join(g.logs)
    assert "CRITICAL" in text and "Instrument connections closed." not in text


def test_cc34_backend_log_from_the_worker_goes_through_the_queue():
    m = S.load(CC34)
    g = m.MeasurementAppGUI.__new__(m.MeasurementAppGUI)
    g.log, g.data_queue = MagicMock(), queue.Queue()
    t = threading.Thread(target=g._log_from_any_thread, args=("from worker",))
    t.start()
    t.join()
    g.log.assert_not_called()
    assert g.data_queue.get_nowait() == "LOG:from worker"
    g._log_from_any_thread("from GUI")
    g.log.assert_called_once_with("from GUI")


@pytest.mark.parametrize("rel", (L340_C, L350_C), ids=_ids)
def test_stop_works_in_the_wait_before_the_ramp(rel, mod, monkeypatch):
    be = MagicMock()
    g, _label, _box = _legacy_gui(rel, mod, monkeypatch, be)
    g.params = dict(start_temp=300.0, end_temp=310.0, rate=2.0)
    g.is_running, g.is_stabilizing = False, True
    g.current_heater_range, g.last_htr_error = None, 0
    be.get_temperature.return_value, be.get_reading_status.return_value = 300.0, 0
    be.get_heater_status.return_value = (0, "")
    g.root.after.return_value = "after#7"
    g._stabilization_loop()
    g.root.after.assert_called_once_with(5000, g._start_hardware_ramp)
    g.stop_measurement()
    g.root.after_cancel.assert_called_once_with("after#7")
    be.close_instruments.assert_called_once()
    g._start_hardware_ramp()                            # a timer that fired anyway
    be.start_ramp.assert_not_called()
    assert g.is_running is False

    # Without a Stop the ramp starts and the run is flagged as running.
    g.is_stabilizing = True
    g._start_hardware_ramp()
    be.start_ramp.assert_called_once()
    assert g.is_running and not g.is_stabilizing


@pytest.mark.parametrize("rel", (L340_S, L350_S), ids=_ids)
def test_sensing_busy_worker_at_stop_polls_and_marks_unconfirmed(rel, mod, monkeypatch):
    monkeypatch.setattr(mod, "time", Clock())
    be, _t, start = _legacy(rel, mod, monkeypatch, Sim6221())
    start()
    g, _label, box = _legacy_gui(rel, mod, monkeypatch, be)
    g.measurement_thread = types.SimpleNamespace(is_alive=lambda: True)
    g.stop_measurement()
    g.root.after.assert_called_once()                   # polls, no concurrent close
    assert be.keithley is not None                      # session untouched while worker busy

    # A new Start while stopping / worker alive is refused.
    g.start_measurement()
    assert any("still shutting down" in line for line in g.logs)

    mod.time.now += g.STOP_WAIT_S + 1
    g._poll_worker_stopped()
    text = "\n".join(g.logs)
    assert be.k6221_status == "not_confirmed"
    assert "CRITICAL" in text and "Instrument connections closed." not in text
    box.showwarning.assert_called_once()
    box.showinfo.assert_not_called()


@pytest.mark.parametrize("rel", (L340_S, L350_S), ids=_ids)
def test_sensing_runtime_error_defers_dialog_until_k6221_disarms(rel, mod, monkeypatch):
    monkeypatch.setattr(mod, "time", Clock())
    sim = Sim6221()
    be, _t, start = _legacy(rel, mod, monkeypatch, sim)
    start()
    g, _label, box = _legacy_gui(rel, mod, monkeypatch, be)
    alive = [True]
    g.measurement_thread = types.SimpleNamespace(is_alive=lambda: alive[0])
    g.data_queue.put(RuntimeError("bus glitch"))
    g._process_data_queue()
    # Modal dialog MUST NOT block root.after() while worker is still exiting.
    box.showerror.assert_not_called()
    box.showinfo.assert_not_called()
    g.root.after.assert_called_once()
    # Worker exits -> _poll_worker_stopped disarms 6221 first, then shows error.
    alive[0] = False
    g._poll_worker_stopped()
    assert not sim.armed and not sim.output
    assert be.k6221_status == "verified_off"
    box.showerror.assert_called_once()
    box.showinfo.assert_not_called()


def test_l340_t_control_wrong_instrument_never_receives_writes(monkeypatch):
    m = S.load(L340_C)
    monkeypatch.setattr(m, "time", Clock())
    sim = Sim6221()
    wrong_writes = []
    wrong_closed = []
    wrong_t = types.SimpleNamespace(
        timeout=10000,
        read_termination="\n",
        write_termination="\n",
        query=lambda cmd: "LSCI,MODEL350,9999,1.0" if cmd == "*IDN?" else "0",
        write=lambda cmd: wrong_writes.append(cmd),
        close=lambda: wrong_closed.append(True),
    )
    be = m.Active_Delta_Backend()
    be.rm = RM(sim, wrong_t)
    with pytest.raises(RuntimeError, match="not a Lake Shore Model 340"):
        be.initialize_instruments(K_ADDR, T_ADDR)
    assert be.lakeshore is None
    assert wrong_closed == [True]
    assert wrong_writes == []
    be.close_instruments()
    assert wrong_writes == []
    assert not sim.armed


def test_l340_t_control_close_warns_on_failed_heater_off(monkeypatch):
    m = S.load(L340_C)
    be = MagicMock()
    be.k6221_status = "verified_off"
    be.heater_problem = "VI_ERROR_TMO"
    g, _label, box = _legacy_gui(L340_C, m, monkeypatch, be)
    g.is_running, g.is_stabilizing = False, False
    g._on_closing()
    box.showwarning.assert_called_once()
    title, body = box.showwarning.call_args.args
    assert "HEATER STATE UNKNOWN" in title and "VI_ERROR_TMO" in body
    g.root.destroy.assert_called_once()


def test_delta_vs_time_validation_error_preserves_k6221_banner(monkeypatch):
    m = S.load(VS_TIME)
    g = m.DeltaVsTimeGUI.__new__(m.DeltaVsTimeGUI)
    g.is_running = False
    g.worker_done = threading.Event()
    g.worker_done.set()
    g._k6221_problems = ["K6221 recovery 2/2: still armed=1, output=1"]
    g.logs = []
    g.log = g.logs.append
    g._set_status = MagicMock()
    g._read_config = MagicMock(side_effect=ValueError("blank VISA address"))
    g.start_measurement()
    g._set_status.assert_called_once()
    banner_text = g._set_status.call_args.args[0]
    assert m.K6221_ON_TITLE in banner_text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
