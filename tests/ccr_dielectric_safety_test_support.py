"""
Shared safety / data-quality checks for the six CCR dielectric modules
(22 Dec 2026 audit): window close, LS350 range-off, pause handover, LS350
read misses, invalid readings, Identify tint, and the real E4980A backend.

Builds on ccr_dielectric_test_support.py and step_freq_ccr_test_support.py.
No hardware, no window.
"""

import json
import math
import os
import sys
import tempfile
import threading
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as sup  # noqa: E402
import step_freq_ccr_test_support as st  # noqa: E402

HEATING, PASSIVE, STEP = "DielectricCCRHeatingGUI", "DielectricCCRSensingGUI", st.GUI_CLASS
FREQS = (1000.0, 10000.0)


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return str(e)
    raise AssertionError(f"{exc} not raised")


def text_of(msgs):
    return "\n".join(sup.logs(msgs))


def meta_of(mod, cfg):
    with open(mod.CCRRunMetadata.path_for(cfg['filepath']), encoding="utf-8") as f:
        return json.load(f)


def data_files(mod, cfg, f):
    """Rows of the per-frequency file of f (E4980A .txt / Alpha PICA .dat)."""
    tag = f"{cfg['base']}-{mod.freq_tag(f)}Hz"
    name = next(n for n in os.listdir(cfg['out_dir']) if n.startswith(tag) and "windeta" not in n)
    lines = sup.read_lines(os.path.join(cfg['out_dir'], name))
    return [ln.split("\t") for ln in lines[lines.index(mod.DATA_HEADER) + 1:]]


class ScriptedLS350(st.FollowLS350):
    """FollowLS350 (or a fixed ramp) with a hook that may replace a reply:
    hook(self, cmd) -> str, an Exception to raise, or None."""

    def __init__(self, t0, hook, step=0.25, goal=None):
        super().__init__(t0=t0, step=step)
        self.fixed_goal = goal
        if goal is not None:
            self.goal = goal
        self.hook = hook

    def write(self, cmd):
        super().write(cmd)
        if self.fixed_goal is not None:
            self.goal = self.fixed_goal

    def query(self, cmd):
        out = self.hook(self, cmd)
        if isinstance(out, Exception):
            raise out
        return super().query(cmd) if out is None else out


def heaters_on(ls350):
    return any(float(ls350.state[f"RANGE? {n}"]) > 0 for n in (1, 2))


def run(mod, cls_name, ls350, cfg, script=None, before=None):
    """Worker run -> (msgs, adapter class)."""
    fake = sup.fake_adapter_class(mod, script)
    g = sup.make_gui(mod, cls_name, ls350, sup.FakeLS340(), fake)
    try:
        if before is not None:
            before(g)
        return sup.run_worker(g, cfg, timeout=60.0), fake
    finally:
        g._restore()


def make_cfg(mod, cls_name, **over):
    if cls_name == STEP:
        return st.step_cfg(mod, FREQS, over.pop('setpoints', [5.0]), **over)
    if cls_name == PASSIVE:
        return sup.cooling_cfg(mod, FREQS, **over)
    return sup.heating_cfg(mod, FREQS, **over)


# --------------------------------------------------------------- window close

class FakeRoot:
    def __init__(self):
        self.destroyed = 0
        self.jobs = []

    def destroy(self):
        self.destroyed += 1

    def after(self, _ms, fn):
        self.jobs.append(fn)

    def tick(self):
        jobs, self.jobs = self.jobs, []
        for fn in jobs:
            fn()


def check_window_close(mod, cls_name):
    """The window outlives CLOSE_WAIT_S while the worker is alive; only a
    second close with its own warning (answer Yes) forces it."""
    g = object.__new__(getattr(mod, cls_name))
    g.root, g.lbl_status = FakeRoot(), sup.FakeLabel()
    g.logged = []
    g.log = g.logged.append
    g.is_running, g._closing_pending, g._close_deadline = True, False, 0.0
    g.worker_done = threading.Event()
    stops = []
    g.stop_measurement = lambda: stops.append(1)
    answers, asked = [], []

    def ask(title, text, **_kw):
        asked.append((title, text))
        return answers.pop(0)

    real = mod.messagebox
    mod.messagebox = types.SimpleNamespace(askyesno=ask)
    try:
        answers[:] = [False]
        g._on_closing()
        assert not stops and not g._closing_pending
        answers[:] = [True]
        g._on_closing()
        assert stops == [1] and g._closing_pending
        g._close_deadline = time.monotonic() - 1.0          # deadline long over
        for _ in range(5):
            g.root.tick()
        assert g.root.destroyed == 0, "window closed on a live worker"
        assert "WAITING" in g.lbl_status.text
        assert len([x for x in g.logged if "still shutting down" in x]) == 1
        answers[:] = [False]
        g._on_closing()                                     # second close: No
        assert g.root.destroyed == 0 and asked[-1][0] == "Force exit"
        if cls_name != PASSIVE:
            assert "HEATERS" in asked[-1][1]
        g.worker_done.set()
        g.root.tick()
        assert g.root.destroyed == 1 and not g.root.jobs
        g.worker_done.clear()
        answers[:] = [True]
        g._on_closing()                                     # second close: Yes
        assert g.root.destroyed == 2 and stops == [1]
    finally:
        mod.messagebox = real


# --------------------------------------------------------------- LS350 trouble

def check_range_off_ends_run(mod, cls_name):
    """RANGE? drops to 0 by itself on a running heater -> error, no re-arm."""
    seen = {'on': 0}

    def hook(ls, cmd):
        if cmd.startswith("KRDG?") and heaters_on(ls):
            seen['on'] += 1
            if seen['on'] == 6:
                for n in (1, 2):
                    ls.state[f"RANGE? {n}"] = "0"
                ls.writes.append("<range off>")
        return None

    ls350 = ScriptedLS350(4.0, hook, goal=12.0 if cls_name == HEATING else None)
    cfg = make_cfg(mod, cls_name, **({'setpoints': [30.0]} if cls_name == STEP else {'target': 30.0}))
    msgs, _ = run(mod, cls_name, ls350, cfg)
    errs = [p for k, p in msgs if k == "error"]
    assert errs and "went OFF by itself" in errs[0], text_of(msgs)
    after = ls350.writes[ls350.writes.index("<range off>"):]
    assert not [w for w in after if w.startswith("RANGE ") and not w.endswith(",0")], after
    assert not [w for w in after if w.startswith("RAMP ") and ",1," in w], after
    assert meta_of(mod, cfg)['end_status'].startswith("error: LS350 heater went OFF")
    diag = sup.read_csv(mod.CCRDiagnosticsFile.path_for(cfg['filepath']))
    assert any("heater_range_off" in c for r in diag for c in r)


def check_single_zero_range_reply_is_not_a_trip(mod, cls_name):
    """One wrong 0 from RANGE? (the second read says R5) must not end a run."""
    seen = {'n': 0}

    def hook(ls, cmd):
        if cmd.startswith("RANGE?") and ls.state[cmd] != "0" and any("RAMP" in w and ",1," in w for w in ls.writes):
            seen['n'] += 1
            if seen['n'] == 3:
                return "0"
        return None

    ls350 = ScriptedLS350(4.0, hook, goal=12.0 if cls_name == HEATING else None)
    msgs, _ = run(mod, cls_name, ls350, make_cfg(mod, cls_name))
    assert seen['n'] > 3 and not [p for k, p in msgs if k == "error"], text_of(msgs)


def check_partial_read_failure(mod, cls_name):
    """KRDG? good but HTR? dead: the run goes on until Stop, and the cutoff
    still works on the KRDG? value."""
    stop, asked = [], []

    def before(g):
        stop.append(g.stop_event)
        g.LINK_RETRY_S = (0.01,)

    def dead_htr(ls, cmd):
        if cmd.startswith("HTR?") and heaters_on(ls):
            asked.append(cmd)
            if len(asked) == 12:
                stop[-1].set()
            return RuntimeError("VI_ERROR_TMO")
        return None

    ls350 = ScriptedLS350(4.0, dead_htr, goal=12.0 if cls_name == HEATING else None)
    msgs, _ = run(mod, cls_name, ls350, make_cfg(mod, cls_name), before=before)
    assert not [p for k, p in msgs if k == "error"], text_of(msgs)
    assert "ITS HEATER MAY BE ON" in text_of(msgs) and len(asked) >= 12
    assert set(st.range_writes(ls350)[-2:]) == {"RANGE 1,0", "RANGE 2,0"}

    hot = {'n': 0}

    def dead_and_hot(ls, cmd):
        if cmd.startswith("KRDG?") and heaters_on(ls):
            hot['n'] += 1
            if hot['n'] > 2:
                return "400.0"
        return dead_htr(ls, cmd) if hot['n'] > 1 else None

    cfg = make_cfg(mod, cls_name)
    msgs, _ = run(mod, cls_name, ScriptedLS350(4.0, dead_and_hot), cfg, before=before)
    assert "SAFETY CUTOFF" in text_of(msgs), text_of(msgs)
    assert meta_of(mod, cfg)['end_status'].startswith("safety cutoff"), meta_of(mod, cfg)['end_status']


def check_cutoff_reason_in_metadata(mod):
    """Heating T-scan: metadata says 'safety cutoff', not 'finished'."""
    cfg = make_cfg(mod, HEATING, target=12.0, cutoff=13.0)
    n = {'k': 0}

    def hook(ls, cmd):
        if cmd.startswith("KRDG?") and heaters_on(ls):
            n['k'] += 1
            if n['k'] >= 5:
                return "14.0"
        return None

    msgs, _ = run(mod, HEATING, ScriptedLS350(4.0, hook, goal=12.0), cfg)
    assert meta_of(mod, cfg)['end_status'].startswith("safety cutoff"), text_of(msgs)


def check_invalid_reading_is_nan(mod, cls_name):
    """RDGST? != 0 with KRDG? = 0: the per-frequency file gets NaN, not 0."""
    n = {'k': 0}

    def hook(ls, cmd):
        if cmd.startswith("KRDG?"):
            n['k'] += 1
        bad = 8 <= n['k'] <= 11
        if bad and cmd.startswith("KRDG?"):
            return "0.000"
        return "16" if bad and cmd.startswith("RDGST?") else None

    if cls_name == PASSIVE:
        ls350, cfg = ScriptedLS350(300.0, hook, goal=290.0), make_cfg(mod, cls_name, stop_temp=295.0)
    else:
        ls350, cfg = ScriptedLS350(4.0, hook, goal=12.0), make_cfg(mod, cls_name)
    msgs, _ = run(mod, cls_name, ls350, cfg)
    assert not [p for k, p in msgs if k == "error"], text_of(msgs)
    temps = [float(r[0]) for f in FREQS for r in data_files(mod, cfg, f)]
    assert any(math.isnan(t) for t in temps)
    good = [t for t in temps if math.isfinite(t)]
    assert good and min(good) > 0.4 * (290.0 if cls_name == PASSIVE else 4.0), temps


def check_post_read_miss_keeps_point(mod, cls_name):
    """The LS350 read after a good analyzer point fails once: the point stays."""
    n = {'hit': 0, 'rd': 0}

    def hook(ls, cmd):
        if cmd.startswith("RDGST?"):
            n['rd'] += 1
            if n['rd'] == 4:
                n['hit'] += 1
                return RuntimeError("VI_ERROR_TMO")
            if n['hit'] == 1:              # _query retries once after a clear
                n['hit'] = 2
                return RuntimeError("VI_ERROR_TMO")
        return None

    if cls_name == PASSIVE:
        ls350, cfg = ScriptedLS350(300.0, hook, goal=290.0), make_cfg(mod, cls_name, stop_temp=295.0)
    else:
        ls350, cfg = ScriptedLS350(4.0, hook, goal=12.0), make_cfg(mod, cls_name)
    msgs, fake = run(mod, cls_name, ls350, cfg)
    assert "read miss 1/3" in text_of(msgs) and not [p for k, p in msgs if k == "error"], text_of(msgs)
    h, rows, data = sup.run_log_table(cfg)
    assert all(len(r) == len(rows[h]) for r in data)
    miss = [r for r in data if r[rows[h].index("RDGST_350")] == "READ MISS"]
    assert len(miss) == 1 and float(miss[0][rows[h].index("Cp_F")]) > 0
    assert float(miss[0][rows[h].index("T_Sample_LS350_K")]) > 0
    measured = len(fake.CALLS["measured"])
    assert len(data) == measured
    assert sum(len(data_files(mod, cfg, f)) for f in FREQS) == measured


# --------------------------------------------------------------- delays, gains

def check_delay_watches_stop_and_cutoff(mod, cls_name):
    g = object.__new__(getattr(mod, cls_name))
    import queue
    g.stop_event, g.data_queue = threading.Event(), queue.Queue()
    g.WAIT_CHECK_S = 0.02
    temps = [10.0, 10.0, 25.0]
    ls = types.SimpleNamespace(get_temperature=lambda _i: temps.pop(0),
                               get_reading_status=lambda _i: "")
    t0 = time.monotonic()
    assert "25.000 K" in raises(mod.SafetyCutoffReached, g._wait_watching_cutoff, 30.0, ls, "A", 20.0)
    assert time.monotonic() - t0 < 5 and not temps
    assert g._wait_watching_cutoff(0.0, ls, "A", 20.0) is False
    # invalid status: not a real 25 K; dead LS350: tried again until Stop
    ls.get_temperature, ls.get_reading_status = (lambda _i: 25.0), (lambda _i: "T under")
    assert g._wait_watching_cutoff(0.05, ls, "A", 20.0) is False

    def dead(_i):
        raise RuntimeError("TMO")
    ls.get_temperature, tries = dead, []

    def reopen():
        tries.append(1)
        if len(tries) == 4:
            g.stop_event.set()
        raise RuntimeError("TMO")
    ls._reopen, g.LINK_RETRY_S = reopen, (0.01,)
    assert g._wait_watching_cutoff(30.0, ls, "A", 20.0) is True and len(tries) == 4
    g.stop_event.set()
    assert g._wait_watching_cutoff(3600.0, ls, "A", 20.0) is True


def check_zone_gain_after_upshift(mod, cls_name):
    """R4 zone run at R5 (upshift kept): P / sqrt(10), fixed MOUT same watts."""
    g = object.__new__(getattr(mod, cls_name))
    assert g._zone_settings((6.3, 2.0, 0.0, mod.MOUT_AUTO, 4), 4, 75.0, False) == (6.3, 0.0)
    p, m = g._zone_settings((6.3, 2.0, 0.0, 30.0, 4), 5, 75.0, False)
    assert math.isclose(p, 6.3 / math.sqrt(10), abs_tol=0.01)
    w4 = mod.watts_from_output(30.0, mod.range_power(4, 75.0))
    assert math.isclose(mod.watts_from_output(m, mod.range_power(5, 75.0)), w4, rel_tol=1e-2)


# --------------------------------------------------------------- handover while held

DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


def check_step_handover_while_paused(mod):
    ls350 = st.FollowLS350(t0=6.5)
    ctl = mod.LS350Control(resource_manager=sup.FakeRM({sup.LS350_ADDR: ls350}), sleep_fn=lambda s: None)
    ctl.connect(sup.LS350_ADDR)
    zones = list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"])
    g = object.__new__(mod.StepFreqScanCCRGUI)
    import queue
    g.data_queue = queue.Queue()
    for paused, ramping, sp_new in ((True, True, "7.250"), (False, False, "7.250"), (False, True, "30.000")):
        hs = mod.HandoverState(active_zone=0, active_output=2, active_range={1: 0, 2: 5})
        rs = mod._StepRun(cfg={'tol': 0.5}, ls350=ctl, inp="A", hstate=hs, zones=zones, run_outputs=(1, 2),
                          out1_full_w=75.0, out2_full_w=1.0, disp1=False, disp2=False,
                          paused=paused, held_sp=7.25 if paused else None, ramping=ramping,
                          ramp_goal=30.0, ramp_rate=0.5, window_reset=False)
        ls350.writes.clear()
        g._heater_logic(rs, 6.5, 7.25, {1: 0.0, 2: 40.0}, {1: 0, 2: 5}, [])
        assert hs.active_output == 1
        sps = [w for w in ls350.writes if w.startswith("SETP 1,")]
        assert sps[-1] == f"SETP 1,{sp_new}", (paused, ramping, ls350.writes)
        assert ("RAMP 1,1,0.5" in ls350.writes) == (ramping and not paused)


def check_heating_handover_while_lag_paused(mod):
    """Lag watchdog holds the ramp: the handover keeps SP, no jump to target."""
    def hook(ls, cmd):
        return "12.5000" if cmd == "SETP? 2" and heaters_on(ls) else None

    ls350 = ScriptedLS350(4.0, hook, step=0.0)
    cfg = make_cfg(
        mod, HEATING, target=20.0, rate=0.1, lag_guard=True,
        zones=list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]),
        preset_name=DUAL_HEATER_PRESET,
    )
    timer = []

    def before(g):
        base, count = g.ADAPTER, []

        class Stopper(base):
            def measure(self, freq):
                count.append(1)
                if len(count) >= 3:
                    g.stop_event.set()
                return super().measure(freq)
        g.ADAPTER = Stopper
        timer.append(count)

    msgs, _ = run(mod, HEATING, ls350, cfg, before=before)
    text = text_of(msgs)
    assert "LagWatchdog paused ramp" in text and "HANDOVER handover_O2_to_O1" in text, text
    sps = [w for w in ls350.writes if w.startswith("SETP 1,")]
    assert "SETP 1,12.500" in sps and "SETP 1,20.000" not in sps, sps
    assert not [w for w in ls350.writes if w.startswith("RAMP 1,1,")]
    assert meta_of(mod, cfg)['end_status'] == "stopped by user"


# --------------------------------------------------------------- step scan only

def check_step_below_zero_guard(mod):
    base = st.step_cfg(mod, FREQS, [2.0], approach_side="below")
    assert "above 0 K" in raises(ValueError, mod.validate_step_config, dict(base, soak=10.0))
    mod.validate_step_config(dict(base, soak=10.0, setpoints=[2.1]))
    mod.validate_step_config(dict(base, soak=10.0, approach_side="two-stage"))
    # the worker never sends SETP <= 0 even if such a cfg gets through
    ls350 = st.FollowLS350(t0=2.2, step=0.05)
    msgs, _ = run(mod, STEP, ls350, base)
    text = text_of(msgs)
    assert "is not usable" in text and "STABLE at 2 K" in text, text
    assert not [w for w in ls350.writes if w.startswith("SETP") and float(w.split(",")[1]) <= 0]


def check_step_resume_banner(mod):
    """Pause + Resume inside a sweep: the banner goes back to MEASURING."""
    def before(g):
        base, count = g.ADAPTER, []

        class Pauser(base):
            def measure(self, freq):
                if not count:
                    count.append(1)
                    _after_pause(g, "resume")
                return super().measure(freq)
        g.ADAPTER = Pauser

    msgs, _ = run(mod, STEP, st.FollowLS350(t0=4.8), make_cfg(mod, STEP), before=before)
    banners = [p[0] for k, p in msgs if k == "status"]
    i = max(k for k, b in enumerate(banners) if b.startswith("PAUSED (sweep"))
    assert banners[i + 1] == "MEASURING AT 5 K", banners


def _after_pause(g, cmd):
    """Queue Pause now and `cmd` once the worker has reported the pause."""
    put = g._put

    def hooked(kind, payload=None):
        put(kind, payload)
        if (kind, payload) == ("pause_state", True):
            threading.Timer(0.2, g.cmd_queue.put, [(cmd, None)]).start()
    g._put = hooked
    g.cmd_queue.put(("pause", None))


def check_step_skip_while_paused(mod):
    """Pause, then Skip: the next setpoint runs, with no Resume needed; the
    banner returns after a pause during stabilisation too."""
    cfg = make_cfg(mod, STEP, setpoints=[5.0, 6.0])
    msgs, fake = run(mod, STEP, st.FollowLS350(t0=4.8), cfg,
                     before=lambda g: _after_pause(g, "skip"))
    text = text_of(msgs)
    assert "Setpoint 5 K skipped" in text and "Step scan complete" in text, text
    assert [p for k, p in msgs if k == "pause_state"] == [True, False]
    assert fake.CALLS["measured"] == list(FREQS)

    msgs, _ = run(mod, STEP, st.FollowLS350(t0=20.0), make_cfg(mod, STEP, setpoints=[24.0]),
                  before=lambda g: _after_pause(g, "resume"))
    banners = [p[0] for k, p in msgs if k == "status"]
    i = max(k for k, b in enumerate(banners) if b.startswith("PAUSED"))
    assert banners[i + 1].startswith("RAMPING TO 24 K"), banners


def check_step_invalid_reading_in_pre_ramp(mod):
    """Cooling pre-ramp with 0 K / RDGST 16 readings: not 'reached' early, and
    the main file shows NaN for them."""
    n = {'k': 0}

    def hook(ls, cmd):
        if cmd.startswith("KRDG?") and heaters_on(ls):
            n['k'] += 1
        bad = n['k'] in (1, 4, 5)
        if bad and cmd.startswith("KRDG?"):
            return "0.000"
        return "16" if bad and cmd.startswith("RDGST?") else None

    cfg = make_cfg(mod, STEP, setpoints=[14.0])
    msgs, _ = run(mod, STEP, ScriptedLS350(20.0, hook, step=0.5), cfg)
    text = text_of(msgs)
    line = next(p for p in sup.logs(msgs) if p.startswith("Pre-target reached"))
    assert 15.0 < float(line.split("(")[1].split()[0]) < 17.0, text
    assert "pre-target 16.000 K" in text
    header, data = st.data_rows(sup.read_csv(cfg['filepath']))
    temps = [r[header.index("T_Sample_LS350_K")] for r in data]
    assert temps.count("NaN") == 3 and "0.0000" not in temps, temps


# --------------------------------------------------------------- Identify

def check_identify_tint(mod, cls_name, analyzer_idn):
    bus = {"GPIB0::10::INSTR": analyzer_idn,
           "GPIB0::12::INSTR": "LSCI,MODEL350,LSA1,1.0",
           "GPIB0::19::INSTR": "LSCI,MODEL340,340A,1.0"}
    g = sup.visa_gui(mod, cls_name)
    g._confirmed_slots = set()
    tint = {}
    g._set_addr_slot_confirmed = lambda slot, on: tint.__setitem__(slot, on)
    sup.run_identify(mod, g, bus)
    assert tint == {mod.ANALYZER_NAME: True, 'LS350': True, 'LS340': True}
    assert "Identify CHECK OK" in "\n".join(g.logged)
    # the user picks the LS340's address for the LS350 by hand: no green there
    pick = next(v for v in g.ls350_cb['values'] if v.startswith("GPIB0::19::"))
    sup.user_picks(g, g.ls350_cb, pick)
    g.logged.clear()
    sup.run_identify(mod, g, bus)
    assert g._selected_addr(g.ls350_cb) == "GPIB0::19::INSTR"
    assert tint['LS350'] is False and tint['LS340'] is True
    assert g._confirmed_slots == {mod.ANALYZER_NAME, 'LS340'}
    assert "CHECK OK" not in "\n".join(g.logged) and "another address is selected" in "\n".join(g.logged)
    # nothing on the bus any more: lists and stale picks are cleared
    for empty_bus in (sup.run_identify, sup.run_scan):
        g.lcr_cb.set("GPIB0::10::INSTR  [old]")
        g._idn_live_items, g._idn_live_matches = [], {}      # as both buttons do
        empty_bus(mod, g, {})
        assert [cb.get() for cb in (g.lcr_cb, g.ls350_cb, g.ls340_cb)] == ["", "", ""]
        assert list(g.lcr_cb['values']) == []


# --------------------------------------------------------------- real E4980A backend

E4980A_IDN = "Keysight Technologies,E4980A,MY1,A.02"


class FakeE4980A:
    """SCPI-level E4980A. `fail` = substrings of commands that time out."""

    def __init__(self, options="001", replies=None, fail=()):
        self.log = []
        self.closed = False
        self.timeout = None
        self.fail = list(fail)
        self.fetch = [100.0, -1000.0, 0.0]
        self.replies = {"*IDN?": E4980A_IDN, "*OPT?": options, ":SYST:ERR?": '+0,"No error"',
                        ":BIAS:VOLT?": "+0", "*OPC?": "1", ":FUNC:IMP?": "RX", ":CORR:LENG?": "+1", ":CORR:METH?": "SING",
                        ":CORR:OPEN:STAT?": "1", ":CORR:SHOR:STAT?": "1", ":CORR:LOAD:STAT?": "0"}
        self.replies.update(replies or {})

    def _io(self, cmd):
        self.log.append(cmd)
        if any(f in cmd for f in self.fail):
            raise RuntimeError(f"VI_ERROR_TMO on {cmd}")

    def write(self, cmd):
        self._io(cmd)
        if cmd.startswith(":BIAS:VOLT "):
            self.replies[":BIAS:VOLT?"] = cmd.split()[1]

    def query(self, cmd):
        self._io(cmd)
        if cmd == ":BIAS:STAT?" and cmd not in self.replies:      # the last state that was sent
            sent = [c for c in self.log if c.startswith(":BIAS:STAT O")]
            return "0" if sent and sent[-1].endswith("OFF") else "1"
        return self.replies[cmd]

    def query_ascii_values(self, cmd):
        self._io(cmd)
        return list(self.fetch)

    def clear(self):
        self._io("<clear>")

    def close(self):
        self.closed = True


class _FastTime:
    """time module with sleep() skipped, for the backend's settle waits."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def sleep(_s):
        pass


def with_e4980a(mod, inst, fn, stop_event=None, **params):
    """Open the real adapter on `inst`, call fn(adapter, params)."""
    rm = types.SimpleNamespace(open_resource=lambda _a: inst)
    saved = mod.pyvisa, mod.time
    mod.pyvisa = types.SimpleNamespace(ResourceManager=lambda: rm)
    mod.time = _FastTime()
    try:
        a = mod.E4980ADielectric(stop_event=stop_event)
        p = dict(sup.analyzer_params(mod, FREQS), **params)
        a.open(p)
        return fn(a, p)
    finally:
        mod.pyvisa, mod.time = saved


def check_backend_init(mod):
    inst = FakeE4980A()
    a, p = with_e4980a(mod, inst, lambda a, p: (a, p))
    log = inst.log
    assert log.index(":DISP:PAGE MEAS") == log.index(":DISP:ENAB ON") + 1
    assert ":FUNC:SMON:VDC OFF" in log and ":FUNC:SMON:IDC OFF" in log
    assert log.index("*RST; *CLS") < log.index(":CORR:LENG?") < log.index(":CORR:LENG 1")
    assert inst.timeout == 60000
    assert p['corrections_found'] == {'cable_m': "+1", 'mode': "SING", 'open': "1", 'short': "1", 'load': "0"}
    assert a.open_warnings == ()
    assert "mode SING" in mod.AnalyzerPanel()._analyzer_summary(p)
    # no Option 001: the monitor writes would give error 18
    inst = FakeE4980A(options="0")
    with_e4980a(mod, inst, lambda a, p: None)
    assert not [c for c in inst.log if "SMON:VDC" in c or "SMON:IDC" in c]


def check_backend_correction_warnings(mod):
    inst = FakeE4980A(replies={":CORR:LENG?": "+2", ":CORR:METH?": "MULT", ":CORR:LOAD:STAT?": "1"})
    warns = " | ".join(with_e4980a(mod, inst, lambda a, p: a.open_warnings))
    assert "2 m cable" in warns and "MULTI" in warns and "LOAD correction is ON" in warns, warns
    # reports only: the user's MULTI / LOAD settings are not written
    assert not [c for c in inst.log if c.startswith((":CORR:METH ", ":CORR:LOAD:STAT "))]
    inst = FakeE4980A(fail=[":CORR:LENG?"])               # unreadable: warn, run goes on
    assert "could not be read" in with_e4980a(mod, inst, lambda a, p: a.open_warnings)[0]


def check_backend_close_isolated(mod):
    """Bias OFF is sent whatever fails before it, and problems are reported."""
    def opened(options="001", fail=()):
        inst = FakeE4980A(options=options)

        def go(a, _p):
            inst.log.clear()
            inst.fail = list(fail)
            return a.close()
        return inst, with_e4980a(mod, inst, go, dc_bias=1.5)

    inst, probs = opened()
    assert probs == [] and inst.closed
    assert inst.log[:2] == ["<clear>", ":ABOR"]
    assert inst.log.index(":BIAS:VOLT 0.000") < inst.log.index(":BIAS:STAT OFF") < inst.log.index(":DISP:PAGE MEAS")
    assert inst.log.index(":BIAS:STAT OFF") < inst.log.index(":BIAS:STAT?")      # read back (28 Dec 2026)
    inst, probs = opened(fail=[":BIAS:VOLT?", "<clear>", ":ABOR"])       # error 230 / timeout
    assert probs == [] and inst.closed
    assert inst.log.index(":BIAS:VOLT 0") < inst.log.index(":BIAS:STAT OFF")
    inst, probs = opened(fail=[":BIAS:VOLT"])                              # every level write fails
    assert ":BIAS:STAT OFF" in inst.log and inst.closed and "BIAS:VOLT 0" in probs[0]
    inst, probs = opened(options="0")
    assert probs == [] and ":BIAS:VOLT?" not in inst.log and ":BIAS:STAT OFF" in inst.log


def check_backend_stop_aware(mod):
    """Stop during a 1 h delay returns at once, without a trigger; no
    reconnect after Stop; abort_pending keeps the settings."""
    stop = threading.Event()
    inst = FakeE4980A()

    def go(a, _p):
        inst.log.clear()
        a.params['delay'] = 3600.0
        threading.Timer(0.1, stop.set).start()
        t0 = time.monotonic()
        raises(mod.StopRequested, a.measure, 1000.0)
        assert time.monotonic() - t0 < 5 and inst.log == [":FREQ 1000.0"]
        raises(mod.StopRequested, a.reconnect)
        assert inst.log == [":FREQ 1000.0"]
        a.abort_pending()
        assert inst.log[1:] == ["<clear>", ":ABOR"]
        # the worker's own delay (cutoff watch) replaces the plain one
        stop.clear()
        waits = []
        a.delay_wait = lambda s: waits.append(s)
        assert a.measure(1000.0) == (100.0, -1000.0, 0, 1000.0) and waits == [3600.0]
    with_e4980a(mod, inst, go, stop_event=stop)


def check_status_codes(mod, cls_name):
    a = mod.E4980ADielectric()
    for code, word in ((-1, "no data"), (1, "overload"), (2, "not defined"),
                       (3, "signal source overloaded"), (4, "ALC unable to regulate")):
        assert f"status {code} " in a.describe_status(code) and word in a.describe_status(code)
    g = object.__new__(getattr(mod, cls_name))
    with tempfile.TemporaryDirectory() as tmp:
        a.open_files(tmp, "st", [1000.0], {})
        for code in (0, 3, 4):
            assert a.write_point(1000.0, 50.0, 100.0, -1000.0, code, 1000.0) is None
        rows = [[float(v) for v in r.split("\t")] for r in sup.read_lines(a.paths[1000.0])[1:]]
        assert [math.isnan(r[5]) for r in rows] == [False, True, False]
        assert [r[0] for r in rows] == [50.0] * 3
        if hasattr(a, "open_sweep_files"):
            a.open_sweep_files(tmp, "sw", 50.0, sup.analyzer_params(mod, FREQS))
            a.write_sweep_point(100.0, -1000.0, 3, 1000.0, 50.0)
            assert math.isnan(float(sup.read_lines(a.sweep_paths["pica"])[-1].split("\t")[5]))
    # the main CSV has a status column: the status 3 value is kept there
    assert all(math.isfinite(v) for v in g._point_values(1000.0, 100.0, -1000.0, 1000.0, status=3))
    assert all(math.isnan(v) for v in g._point_values(1000.0, 100.0, -1000.0, 1000.0, status=1))
    # model field only: another instrument that mentions E4980 elsewhere
    assert a.is_mine(E4980A_IDN) and not a.is_mine("ACME,SCANNER,FOR-E4980A,1.0")


def check_heating_miss_recovery(mod):
    """E4980A heating: miss 1 clears the bus, miss 2 reconnects, run goes on."""
    aborted = []

    def before(g):
        base = g.ADAPTER

        class Rec(base):
            def abort_pending(self):
                aborted.append(1)
        g.ADAPTER = Rec

    msgs, fake = run(mod, HEATING, sup.FakeLS350(t0=4.0, goal=12.0, step=0.25), make_cfg(mod, HEATING),
                     script=[None, RuntimeError("TMO"), RuntimeError("TMO"), None], before=before)
    assert aborted == [1] and fake.CALLS["reconnect"] == 1
    assert not [p for k, p in msgs if k == "error"], text_of(msgs)


# --------------------------------------------------------------- heater-off alarm, TLIMIT?

def _shown_after_done(mod, cls_name, problems, closing=False):
    from unittest.mock import MagicMock
    import queue
    g = object.__new__(getattr(mod, cls_name))
    g.data_queue = queue.Queue()
    g.data_queue.put(("status", ("COMPLETE: 300 K REACHED (HEATERS OFF)", "green")))
    g.data_queue.put(("done", None))
    for name in ("root", "lbl_heater_pill", "lbl_status", "pause_button", "log", "_beep",
                 "_redraw_plots", "_refresh_states"):
        setattr(g, name, MagicMock())
    g.is_running, g._closing_pending, g.paused = True, closing, False
    g.worker_done = threading.Event()
    g.worker_done.set()
    g._heater_problems = problems
    g._process_data_queue()
    return g, g.lbl_heater_pill.config.call_args.kwargs, g.lbl_status.config.call_args.kwargs


def check_heater_unknown_banner(mod, cls_name):
    alarm = "HEATER STATE UNKNOWN: CHECK LS350"
    g, pill, status = _shown_after_done(mod, cls_name, [])
    assert pill["text"] == "IDLE / HEATERS OFF" and "HEATERS OFF" in status["text"]
    g, pill, status = _shown_after_done(mod, cls_name, ["RANGE? 1 read back 5 after RANGE 1,0"], closing=True)
    assert pill == {"text": alarm, "bg": g.CLR_ACCENT_RED} == status
    assert g._beep.called and not g.root.destroy.called and not g._closing_pending
    # the close poll may see worker_done first: same rule
    g._closing_pending = True
    g._poll_close_ready()
    assert not g.root.destroy.called and not g._closing_pending

    # end to end: RANGE n,0 stops working once the run is heating
    class Stuck(ScriptedLS350):
        def write(self, cmd):
            if cmd == "RANGE 1,0" and self.state["RANGE? 1"] != "0":
                self.writes.append(cmd)
                return
            super().write(cmd)

    seen = []
    ls350 = Stuck(20.0, lambda ls, c: None, goal=30.0 if cls_name == HEATING else None)
    cfg = make_cfg(mod, cls_name, **({'setpoints': [21.0]} if cls_name == STEP else {'target': 24.0}))
    msgs, _ = run(mod, cls_name, ls350, cfg, before=seen.append)
    assert [p.split(" after")[0] for p in seen[0]._heater_problems] == [
        f"RANGE? 1 read back {ls350.state['RANGE? 1']}"], text_of(msgs)
    assert "CRITICAL SHUTDOWN WARNINGS" in text_of(msgs) and "Shutdown clean" not in text_of(msgs)
    assert ls350.writes.count("RANGE 1,0") >= 3


def check_tlimit_read_only(mod, cls_name):
    """Box off: TLIMIT? is read and logged once (no duplicate warning), TLIMIT is never written."""
    top = 12.0 if cls_name == HEATING else 5.0
    for reply, warn, part in (("+0000", True, "is 0 (off)"), (f"+{int(top - 1):04d}", True, "switch the heaters off at"),
                              ("+0350", False, "350 K (hardware limit, not changed); it trips before the 355 K"),
                              ("+0400", False, "400 K (hardware limit, not changed)."),
                              (RuntimeError("TMO"), False, "could not be read")):
        ls350 = ScriptedLS350(4.8, lambda ls, c, r=reply: r if c.startswith("TLIMIT?") else None,
                              goal=12.0 if cls_name == HEATING else None, step=1.0)
        msgs, _ = run(mod, cls_name, ls350, make_cfg(mod, cls_name))
        assert not [p for k, p in msgs if k == "error"], text_of(msgs)
        lines = [p for p in sup.logs(msgs)
                 if ("TLIMIT" in p or "switch the heaters off at" in p)]
        assert len(lines) == 1 and part in lines[0], lines
        assert lines[0].startswith("WARN") is warn, lines
        assert not [w for w in ls350.writes if w.startswith("TLIMIT")]
    ls350 = ScriptedLS350(4.8, lambda ls, c: None, goal=12.0 if cls_name == HEATING else None, step=1.0)
    msgs, _ = run(mod, cls_name, ls350, make_cfg(mod, cls_name, tlimit=True))
    assert "TLIMIT A,355" in ls350.writes                   # ticked: whole K via apply_tlimit
