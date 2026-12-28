"""
Tests for pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py (Issue #53 E & F):
Alpha-AN dielectric T-scan on a CCR warming ramp, LS350 dual heater, LS340
A/B side log. The worker runs against fake instruments; no Tk window.

Runs under pytest or as plain python:
    python tests/test_temprature_scan_ccr_alphaan.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_safety_test_support as safety  # noqa: E402
import ccr_dielectric_test_support as S  # noqa: E402

REL = "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py"
M = S.load(REL)
FREQS = (0.5, 1000.0, 100000.0)


def _run(script=None):
    ls350 = S.FakeLS350(t0=4.0, goal=12.0, step=0.25)
    ls340 = S.FakeLS340()
    fake = S.fake_adapter_class(M, script)
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, ls340, fake)
    try:
        cfg = S.heating_cfg(M, FREQS, target=12.0)
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    return msgs, cfg, ls350, ls340, fake


def test_full_heating_run_and_both_file_formats():
    msgs, cfg, ls350, ls340, fake = _run()
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert any("Run complete" in p for p in S.logs(msgs))
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    for f in FREQS:
        tag = M.freq_tag(f)
        dat = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-{tag}Hz_pica_format.dat"))
        meta = [ln for ln in dat if ln.startswith("#")]
        assert meta and all(ln.isascii() for ln in meta)
        assert dat[len(meta)] == M.DATA_HEADER
        assert all(len(r.split("\t")) == 19 for r in dat[len(meta) + 1:])
        win_path = os.path.join(cfg['out_dir'], f"{cfg['base']}-{tag}Hz_windeta_format.txt")
        with open(win_path, "rb") as fh:
            raw = fh.read()
        assert b"\r\n" in raw and b"\xb0" in raw               # CRLF, cp1252 deg sign
        rows = raw.decode("cp1252").split("\r\n")
        assert rows[3] == M.WINDETA_TSCAN_HEADER
        data = [r for r in rows[4:] if r]
        assert data and float(data[0].split("\t")[0]) < -260   # deg C at ~4 K


def test_freq_tag_keeps_sub_hz_files_apart():
    assert M.freq_tag(0.5) == "0.5" and M.freq_tag(1000.0) == "1000"


def test_invalid_status_point_is_logged_not_written():
    msgs, cfg, *_ = _run(script=[3])
    assert any("status 3" in p for p in S.logs(msgs))
    dat = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-0.5Hz_pica_format.dat"))
    rows = [r for r in dat if not r.startswith("#")][1:]
    run_rows = [r.split(",") for r in S.read_lines(cfg['filepath'])[4:]]
    n_sweeps_at_05 = sum(1 for r in run_rows if r[3] == "0.5")
    assert len(rows) == n_sweeps_at_05 - 1


def test_status_6_ends_the_run_with_heaters_off():
    msgs, cfg, ls350, _, fake = _run(script=[None, 6])
    errors = [p for k, p in msgs if k == "error"]
    assert errors and "status 6" in errors[0]
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    assert fake.CALLS["close"] == 1


def test_identify_uses_eoi_only_framing():
    seen = []

    class Dev:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def query(self, cmd):
            seen.append((self.write_termination, self.read_termination, self.send_end))
            return "ALPHA Analyzer, Novocontrol Technologies,FAKE\x10"

    class RM:
        def open_resource(self, addr):
            return Dev()

    out = M.AlphaDielectric.identify(RM(), ["GPIB0::10::INSTR", "ASRL3::INSTR"])
    assert list(out) == ["GPIB0::10::INSTR"]
    assert seen == [("", "", True)]
    assert M.AlphaDielectric.is_mine(out["GPIB0::10::INSTR"])


def test_alpha_settings_checked_before_any_bus_traffic():
    try:
        M.validate_alpha_parameters([1000.0], 5.0, 0.5, "2")       # 5 Vrms > ZG4 ceiling
    except ValueError:
        pass
    else:
        raise AssertionError("ACV above the ZG4 ceiling accepted")


# Issue #53 K: address auto-selection, hand-picked addresses kept
ALPHA = f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR"
BUS = {
    "GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
    "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0",
    ALPHA: "NOVOCONTROL ALPHA-AN 1.0",
    "GPIB0::12::INSTR": "LSCI,MODEL350,LSB2,1.0",
    "GPIB0::19::INSTR": "LSCI,MODEL340,340B,1.0",
}


def test_scan_visa_picks_alpha_and_lakeshores_by_lab_address():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_scan(M, g, BUS)          # list only (Alpha has a fixed address): no *IDN?
    assert g.lcr_cb.get() == ALPHA
    assert g.ls350_cb.get() == "GPIB0::12::INSTR"
    assert g.ls340_cb.get() == "GPIB0::19::INSTR"


def test_identify_picks_by_idn_and_keeps_user_choice():
    g = S.visa_gui(M, "DielectricCCRHeatingGUI")
    S.run_identify(M, g, BUS)
    assert g._selected_addr(g.lcr_cb) == ALPHA
    assert g._selected_addr(g.ls350_cb) == "GPIB0::12::INSTR"   # priority hint probed first
    assert g._selected_addr(g.ls340_cb) == "GPIB0::19::INSTR"   # MODEL340 at the lab hint
    # Priority hints + early-stop skip unhinted duplicate LS350/LS340,
    # keeping them visible as [not probed] so they remain selectable.
    assert any(v.startswith("GPIB0::5::") and "[not probed]" in v for v in g.ls350_cb['values'])
    lbl = next(v for v in g.ls350_cb['values'] if v.startswith("GPIB0::19::"))
    S.user_picks(g, g.ls350_cb, lbl)
    S.run_identify(M, g, BUS)
    S.run_scan(M, g, BUS)
    assert g._selected_addr(g.ls350_cb) == "GPIB0::19::INSTR"


def test_scan_clears_a_stale_address_and_keeps_a_present_hand_pick():
    S.check_stale_address_cleared(M, "DielectricCCRHeatingGUI",
                                  f"GPIB0::{M.DEFAULT_ALPHA_PAD}::INSTR", "NOVOCONTROL ALPHA-AN 1.0")



def test_run_log_diagnostics_and_metadata():
    msgs, cfg, *_ = _run()
    S.check_ccr_files(M, REL, "DielectricCCRHeatingGUI", cfg, "Alpha-AN")


def test_ls340_dropout_writes_nan_rows_and_recovers():
    cfg = S.heating_cfg(M, FREQS, target=12.0)
    msgs, ls340 = S.run_dropout(M, "DielectricCCRHeatingGUI",
                                S.FakeLS350(t0=4.0, goal=12.0, step=0.25), cfg)
    S.check_dropout(M, cfg, msgs, ls340)


def _ncic_fixture(mod):
    class _VisaErr(Exception):
        def __init__(self, code):
            super().__init__(f"VISA error {code}")
            self.error_code = code

    ifc_calls = []

    class _Dev:
        def __init__(self, addr):
            self.addr = addr
            self.timeout = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def query(self, cmd):
            raise _VisaErr(mod.VI_ERROR_NCIC)

        def send_ifc(self):
            ifc_calls.append(self.addr)

        def close(self):
            pass

    class _RM:
        def __init__(self):
            self.opened = []

        def open_resource(self, addr):
            self.opened.append(addr)
            if "INTFC" in addr:
                ifc_calls.append(f"OPEN:{addr}")
            return _Dev(addr)

    return _RM(), ifc_calls


def test_reconnect_and_connect_on_ncic_never_assert_ifc():
    import contextlib
    import io

    rm, ifc_calls = _ncic_fixture(M)
    adapter = M.AlphaDielectric()
    adapter.params = {'lcr_visa': "GPIB0::10::INSTR"}
    adapter.backend.rm = rm
    adapter.backend.instrument = None

    sic_calls = []
    orig_sic = adapter.backend.send_interface_clear

    def _spy_sic(*args, **kwargs):
        sic_calls.append((args, kwargs))
        return orig_sic(*args, **kwargs)

    adapter.backend.send_interface_clear = _spy_sic

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            adapter.reconnect()
        except ConnectionError as exc:
            assert "suppressed" in str(exc).lower()
            assert "LS350/LS340" in str(exc)
        else:
            raise AssertionError("Expected ConnectionError on VI_ERROR_NCIC during reconnect()")
    assert sic_calls == []
    assert ifc_calls == []
    assert "suppressed" in buf.getvalue().lower()
    assert "LS350/LS340" in buf.getvalue()

    # Default connect() and send_interface_clear() must also suppress IFC.
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        try:
            adapter.backend.connect("GPIB0::10::INSTR")
        except ConnectionError:
            pass
        else:
            raise AssertionError("Expected ConnectionError on default connect() with VI_ERROR_NCIC")
    assert sic_calls == []
    assert ifc_calls == []

    try:
        orig_sic(0)
    except ConnectionError as exc:
        assert "suppressed" in str(exc).lower()
    else:
        raise AssertionError("Expected ConnectionError on send_interface_clear() without allow_ifc=True")
    assert ifc_calls == []

    # Default identify() must also suppress IFC on VI_ERROR_NCIC.
    out = M.AlphaDielectric.identify(rm, ["GPIB0::10::INSTR"])
    assert "IFC suppressed" in out["GPIB0::10::INSTR"]
    assert ifc_calls == []


# ---- safety and data-quality audit, 22 Dec 2026

def test_window_close_waits_for_the_worker():
    safety.check_window_close(M, safety.HEATING)


def test_ls350_range_off_ends_the_run():
    safety.check_range_off_ends_run(M, safety.HEATING)


def test_single_zero_range_reply_is_not_a_trip():
    safety.check_single_zero_range_reply_is_not_a_trip(M, safety.HEATING)


def test_partial_ls350_failure_and_cutoff():
    safety.check_partial_read_failure(M, safety.HEATING)


def test_cutoff_reason_in_metadata():
    safety.check_cutoff_reason_in_metadata(M)


def test_invalid_ls350_reading_is_nan_in_data_files():
    safety.check_invalid_reading_is_nan(M, safety.HEATING)


def test_point_kept_when_ls350_read_after_it_fails():
    safety.check_post_read_miss_keeps_point(M, safety.HEATING)


def test_long_delay_watches_stop_and_cutoff():
    safety.check_delay_watches_stop_and_cutoff(M, safety.HEATING)


def test_zone_gain_after_auto_upshift():
    safety.check_zone_gain_after_upshift(M, safety.HEATING)


def test_handover_while_lag_paused_keeps_setpoint():
    safety.check_heating_handover_while_lag_paused(M)


def test_identify_tints_only_the_matching_selection():
    safety.check_identify_tint(M, safety.HEATING, "NOVOCONTROL,ALPHA-AN,1,1")


def test_heater_state_unknown_is_shown_in_red():
    safety.check_heater_unknown_banner(M, safety.HEATING)


def test_hardware_tlimit_is_only_read_when_the_box_is_off():
    safety.check_tlimit_read_only(M, safety.HEATING)


# ---- Alpha-AN mid-run reconnect & heater-safety tests

class _SimVisaErr(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"VISA error {code}: {msg}")
        self.error_code = code


class _SimClock:
    """Virtual clock for deterministic, zero-real-sleep reconnect timing tests."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, float(seconds))


class _ClockStopEvent:
    """threading.Event stand-in whose wait() advances _SimClock without sleeping."""

    def __init__(self, clock, on_wait=None):
        self._clock = clock
        self._set = False
        self._on_wait = on_wait
        self.waits = []

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def clear(self):
        self._set = False

    def wait(self, timeout=None):
        if self._set:
            return True
        dt = max(0.0, float(timeout or 0.0))
        self.waits.append(dt)
        self._clock.now += dt
        if self._on_wait is not None:
            self._on_wait(dt)
        return self._set


class _SimAlphaDevice:
    """Physical Alpha-AN + ZG4 state that outlives individual VISA sessions."""

    def __init__(self, clock, rst_delay_s=0.0):
        self.clock = clock
        self.rst_delay_s = float(rst_delay_s)
        self.mode = "NONE"
        self.settings = {}
        self.freq = 1000.0
        self.dead = False
        self.rebooting_until = 0.0
        self.opens = 0
        self.rst_count = 0
        self.ifc_calls = []
        self.log = []
        self.sessions = []
        self.on_command = None      # optional hook(session, cmd) -> override / raise
        self.points = []            # (frequency, settings) of every point it gave
        self.mbk_delay_s = 0.0
        self.unread = []            # answers that came after a timeout, oldest first

    def power_cycle(self, mode="IMP"):
        """Restart: a running point is lost, and the settings of a reset hold
        (Alpha-A manual: MODE=IMP and ACV=0; "NONE" is the worse guess)."""
        self.mode = mode
        self.settings = {"ACV": "0"}
        for s in self.sessions:
            s._srq_ready = False


class _SimAlphaSession:
    def __init__(self, dev, sid):
        self.dev = dev
        self.sid = sid
        self.timeout = 60000
        self.read_termination = ""
        self.write_termination = ""
        self.send_end = True
        self.closed = False
        self.broken = False
        self._srq_ready = False
        self.timeouts_seen = []

    def _check_alive(self, cmd):
        if self.closed or self.broken:
            raise OSError(f"VI_ERROR_CONN_LOST on session {self.sid}: {cmd}")
        if self.dev.dead or (cmd == "*IDN?" and self.dev.clock.now < self.dev.rebooting_until):
            self.timeouts_seen.append((cmd, self.timeout))
            self.dev.clock.now += (self.timeout or 0) / 1000.0
            raise _SimVisaErr(M.VI_ERROR_TMO, cmd)

    def write(self, cmd):
        self._check_alive(cmd)
        self.dev.log.append((self.sid, cmd))
        if self.dev.on_command is not None:
            self.dev.on_command(self, cmd)
        if cmd == "*RST":
            self.dev.rst_count += 1
            self.dev.power_cycle()
            if self.dev.rst_delay_s > 0:
                self.dev.rebooting_until = self.dev.clock.now + self.dev.rst_delay_s
        elif cmd == "MST":
            self.point_timeout = self.timeout
            self._srq_ready = not getattr(self, "_lost_point", False)

    def query(self, cmd):
        """An answer that was not read in time is what the next query gets."""
        self._check_alive(cmd)
        reply = self._reply(cmd)
        if cmd == "MBK" and self.dev.mbk_delay_s * 1000 > self.timeout:
            self.dev.clock.now += self.timeout / 1000.0
            self.dev.unread.append(reply)
            raise _SimVisaErr(M.VI_ERROR_TMO, cmd)
        if self.dev.unread:
            self.dev.unread.append(reply)
            return self.dev.unread.pop(0)
        return reply

    def _reply(self, cmd):
        self.dev.log.append((self.sid, cmd))
        if self.dev.on_command is not None:
            override = self.dev.on_command(self, cmd)
            if override is not None:
                return override
        if cmd == "*IDN?":
            return "ALPHA Analyzer, Novocontrol Technologies,FAKE"
        if cmd == "INTTYP?":
            return f"INTTYP={M.ZG4_INTERFACE_CODE} 12345"
        if cmd == "MODE=IMP":
            self.dev.mode = "IMP"
            return "OK"
        if cmd == "MBK":
            self._srq_ready = False
            return "OK"
        if cmd == "ZTSTAT?":
            return "0"
        if "=" in cmd:
            if self.dev.mode != "IMP":
                return "IM"
            key, val = cmd.split("=", 1)
            if key == "GFR":
                self.dev.freq = float(val)
            else:
                self.dev.settings[key] = val
            return "OK"
        if cmd == "ZRE?":
            if self.dev.mode != "IMP":
                return "IM"
            self._srq_ready = False
            import math
            omega = 2.0 * math.pi * self.dev.freq
            R, X = 1e6, -1.0 / (omega * 1e-11)
            self.dev.points.append((self.dev.freq, dict(self.dev.settings)))
            return f"ZRE={R:.6e} {X:.6e} {self.dev.freq:.6e} {M.STATUS_RESULT_VALID} 1"
        return "UC"

    def read_stb(self):
        self._check_alive("read_stb")
        return 0x01 if self._srq_ready else 0x00

    def wait_for_srq(self, ms):
        if self.closed or self.broken:
            raise OSError(f"VI_ERROR_CONN_LOST wait_for_srq on session {self.sid}")
        if self.dev.dead or not self._srq_ready:
            self.dev.clock.now += ms / 1000.0
            raise _SimVisaErr(M.VI_ERROR_TMO, "wait_for_srq")

    def clear(self):
        self._check_alive("<clear>")
        self.dev.unread.clear()
        self.dev.log.append((self.sid, "<clear>"))

    def close(self):
        self.closed = True


class _SimAlphaRM:
    def __init__(self, dev):
        self.dev = dev

    def open_resource(self, addr):
        if "INTFC" in addr:
            self.dev.ifc_calls.append(addr)
            raise AssertionError(f"Unexpected GPIB IFC opened: {addr}")
        self.dev.opens += 1
        s = _SimAlphaSession(self.dev, self.dev.opens)
        self.dev.sessions.append(s)
        return s


def _run_real_alpha(freqs=(1000.0, 10000.0), ls350=None, target=10.0, cutoff=355.0,
                    rst_delay_s=0.0, on_command=None, on_wait=None, before=None):
    """Run DielectricCCRHeatingGUI._run_worker with the real AlphaDielectric +
    AlphaAN_Backend wired to _SimAlphaDevice and a virtual clock."""
    clock = _SimClock()
    dev = _SimAlphaDevice(clock, rst_delay_s=rst_delay_s)
    dev.on_command = on_command
    rm = _SimAlphaRM(dev)
    ls350 = ls350 or S.FakeLS350(t0=4.0, goal=target, step=0.25)
    ls340 = S.FakeLS340()
    orig_time = M.time
    orig_init = M.AlphaAN_Backend.__init__

    def _patched_init(self):
        orig_init(self)
        self.rm = rm

    M.time = clock
    M.AlphaAN_Backend.__init__ = _patched_init
    g = S.make_gui(M, "DielectricCCRHeatingGUI", ls350, ls340, M.AlphaDielectric)
    g.stop_event = _ClockStopEvent(clock, on_wait=on_wait)
    if before is not None:
        before(g, dev, ls350, clock)
    try:
        cfg = S.heating_cfg(M, freqs, target=target, cutoff=cutoff)
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
        M.AlphaAN_Backend.__init__ = orig_init
        M.time = orig_time
    return msgs, cfg, ls350, dev, clock, g


START_SETTINGS = {"ZREFMODE": "-3", "ZLLCOR": "1", "ZSLCAL": "1", "FRS": "2", "DRS": "0 0", "ACV": "1", "MTM": "0.5"}


def _nth(word, n, action):
    """on_command hook: action(session) at the n-th command starting with word."""
    seen = [0]

    def hook(sess, cmd):
        if cmd.startswith(word):
            seen[0] += 1
            if seen[0] == n:
                action(sess)
    return hook


def _check_points(cfg, dev, nans):
    """Every point was taken with the Start settings, its row has the right
    frequency, and exactly `nans` rows are NaN."""
    assert dev.points and all(st == START_SETTINGS for _f, st in dev.points), dev.points
    assert dev.sessions[-1].point_timeout == 60000       # a slow point must not be cut off
    h, rows, data = S.run_log_table(cfg)
    cp, fr = rows[h].index("Cp_F"), rows[h].index("Freq_Hz")
    good = [float(r[fr]) for r in data if r[cp] != "NaN"]
    assert good == [f for f, _st in dev.points], (good, dev.points)
    assert len(data) - len(good) == nans, data
    assert data[-1][cp] != "NaN"
    return data


def test_lost_session_recovers():
    zre_seen = [0]

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.broken = True

    msgs, cfg, ls350, dev, _clock, _g = _run_real_alpha(on_command=on_cmd)
    logs = S.logs(msgs)
    assert not [p for k, p in msgs if k == "error"], logs
    assert any("Alpha-AN reconnected" in p for p in logs), logs
    assert dev.opens >= 2 and dev.ifc_calls == []
    _check_points(cfg, dev, nans=1)
    # Start settings were restored after reconnect (before shutdown cleared them).
    rec_cmds = [c for sid, c in dev.log if sid == 2]
    for expected in ("MODE=IMP", "ZREFMODE=-3", "ZLLCOR=1", "ZSLCAL=1", "FRS=2", "DRS=0 0", "ACV=1", "MTM=0.5"):
        assert expected in rec_cmds, rec_cmds
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def test_restart_during_a_point_recovers():
    """The restarted Alpha answers OK again before the point times out, but it
    would measure at 0 V: one missed point is enough for a reconnect."""
    for mode in ("IMP", "NONE"):
        msgs, cfg, ls350, dev, _clock, _g = _run_real_alpha(
            on_command=_nth("MST", 2, lambda sess: sess.dev.power_cycle(mode)),
            before=lambda g, dev, _ls, _c: _restart_loses_the_point(dev))
        logs = S.logs(msgs)
        assert not [p for k, p in msgs if k == "error"], logs
        assert any("Alpha-AN reconnected" in p for p in logs), logs
        assert dev.opens == 2 and dev.ifc_calls == []
        _check_points(cfg, dev, nans=1)
        dat = S.read_lines(os.path.join(cfg['out_dir'], f"{cfg['base']}-1000Hz_pica_format.dat"))
        assert len([r for r in dat if not r.startswith("#")][1:]) >= 3, dat
        assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def _restart_loses_the_point(dev):
    """MST sets the SRQ after the hook has run: a restart in that MST clears it."""
    hook = dev.on_command

    def wrapped(sess, cmd):
        before = dev.settings
        out = hook(sess, cmd)
        sess._lost_point = cmd == "MST" and dev.settings is not before
        return out
    dev.on_command = wrapped


def test_one_glitch_is_one_nan_row_and_a_reconnect():
    def glitch(_sess):
        raise OSError("transient single glitch")

    msgs, cfg, _ls350, dev, _clock, _g = _run_real_alpha(on_command=_nth("GFR=", 3, glitch))
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert dev.opens == 2 and dev.rst_count == 3, (dev.opens, dev.rst_count)      # Start, reconnect, end
    _check_points(cfg, dev, nans=1)


def test_a_reconnect_that_fails_part_way_gives_no_point_with_reset_settings():
    for word in ("MODE=IMP", "INTTYP?", "ZREFMODE", "ZLLCOR", "ZSLCAL", "FRS", "DRS", "ACV=1", "MTM"):
        def glitch(_sess):
            raise OSError("one glitch in the set-up")
        lost = _nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True))
        setup = _nth(word, 4 if word == "INTTYP?" else 2, glitch)

        def on_cmd(sess, cmd):
            lost(sess, cmd)
            setup(sess, cmd)
        msgs, cfg, _ls350, dev, _clock, g = _run_real_alpha(on_command=on_cmd)
        assert dev.opens == 3, (word, dev.opens, S.logs(msgs))
        _check_points(cfg, dev, nans=2)
        assert not g._analyzer_problems, (word, g._analyzer_problems)


def _track_cutoff_gaps(ls350, clock_ref, times):
    query = ls350.query

    def tracked(cmd):
        out = query(cmd)
        if cmd.startswith("KRDG?") and clock_ref:
            times.append(clock_ref[0].now)
        return out
    ls350.query = tracked


def test_alpha_that_dies_during_the_set_up_leaves_no_long_time_without_a_cutoff_check():
    for word, n in (("INTTYP?", 3), ("*RST", 2), ("MODE=IMP", 2), ("ACV=1", 2), ("MTM", 2)):
        times, clock_ref, died = [], [], []
        ls350 = S.FakeLS350(t0=4.0, goal=100.0, step=0.25)
        _track_cutoff_gaps(ls350, clock_ref, times)
        lost = _nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True))

        def die(sess):
            sess.dev.dead = True
            died.append(sess.dev.clock.now)
            sess._check_alive(word)                     # waits for the whole session timeout
        dead = _nth(word, n, die)

        def on_cmd(sess, cmd):
            lost(sess, cmd)
            dead(sess, cmd)

        def on_wait(_dt):
            if died and clock_ref[0].now - died[0] > 90.0:
                gui[0].stop_event.set()
        gui = []
        msgs, _cfg, ls350, _dev, _clock, _g = _run_real_alpha(
            ls350=ls350, target=100.0, on_command=on_cmd, on_wait=on_wait,
            before=lambda g, _d, _l, c: (gui.append(g), clock_ref.append(c)))
        assert died, word
        after = [t for t in times if t >= died[0] - 1.0]
        gap = max(y - x for x, y in zip(after, after[1:]))
        assert gap <= 20.0, (word, gap)
        assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
        assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def test_a_late_answer_to_the_abort_is_not_taken_for_a_later_one():
    """MBK needs 2.5 s, longer than the clean-up timeout: after a lost point,
    and when Stop is pressed during one."""
    def slow(_g, dev, _ls, _c):
        dev.mbk_delay_s = 2.5
        _restart_loses_the_point(dev)
    _msgs, cfg, _ls350, dev, _clock, g = _run_real_alpha(
        on_command=_nth("MST", 2, lambda sess: sess.dev.power_cycle()), before=slow)
    _check_points(cfg, dev, nans=1)
    assert not dev.unread and not g._analyzer_problems

    for only_the_first in (False, True):
        gui, dev_ref, aborts = [], [], []

        def on_cmd(sess, cmd):
            if cmd == "MST" and len(dev_ref[0].points) == 3:
                gui[0].stop_event.set()
            if cmd == "MBK":
                aborts.append(1)
                if only_the_first and len(aborts) > 1:
                    dev_ref[0].mbk_delay_s = 0.0
            if cmd == "ACV=0":
                return "MR"                             # refused: the generator stays on
        _msgs, cfg, _ls350, dev, _clock, g = _run_real_alpha(
            on_command=on_cmd, before=lambda g, d, _l, _c: (gui.append(g), dev_ref.append(d),
                                                            setattr(d, "mbk_delay_s", 2.5)))
        assert aborts and g._analyzer_problems, "a refused ACV=0 was called off"


def test_a_late_ok_of_the_set_up_does_not_hide_a_refused_generator_off():
    """ACV=1 is set, but its OK comes after the 5 s limit; then Stop, and the
    Alpha refuses ACV=0. Before, that OK was taken for the answer to ACV=0."""
    for word in ("ACV=1", "MTM"):
        gui = []
        lost = _nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True))

        def late(sess):
            sess.dev.clock.now += sess.timeout / 1000.0
            sess.dev.unread.append("OK")
            gui[0].stop_event.set()
            raise _SimVisaErr(M.VI_ERROR_TMO, word)
        slow = _nth(word, 2, late)

        def on_cmd(sess, cmd):
            lost(sess, cmd)
            slow(sess, cmd)
            return "MR" if cmd == "ACV=0" else None
        _msgs, _cfg, ls350, dev, _clock, g = _run_real_alpha(
            on_command=on_cmd, before=lambda g, _d, _l, _c: gui.append(g))
        assert g._analyzer_problems, word
        assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def test_no_question_to_the_ls350_after_stop_and_a_silent_one_is_asked_again():
    g = object.__new__(M.DielectricCCRHeatingGUI)
    clock = _SimClock()
    g.stop_event, g._put = _ClockStopEvent(clock), lambda *a: None
    asked = []

    class Ls:
        def get_temperature(self, _inp):
            asked.append(clock.now)
            clock.now += 15.0
            raise OSError("silent")

    class Alpha:
        cutoff_check = None

        def reconnect(self):
            for _ in range(8):
                clock.now += 5.0
                self.cutoff_check()
            clock.now += 25.0                   # it would be asked again by now
            g.stop_event.set()
            self.cutoff_check()
            raise M.StopRequested("Stop")
    orig, M.time = M.time, clock
    try:
        assert g._recover_after_miss(Alpha(), Ls(), "A", 300.0) is True
    finally:
        M.time = orig
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    assert len(asked) == 3 and all(d == 35.0 for d in gaps), asked      # 15 s each, 20 s apart


def _open_adapter(clock):
    """AlphaDielectric with an open session on a simulated Alpha that has been set up."""
    dev = _SimAlphaDevice(clock)
    a = M.AlphaDielectric(stop_event=_ClockStopEvent(clock))
    a.backend.rm = _SimAlphaRM(dev)
    a.params = {'lcr_visa': "GPIB0::10::INSTR", 'wire_mode': "2", 'acv': 1.0, 'mtm': 0.5}
    a.backend.connect(a.params['lcr_visa'])
    a.backend.initialize_instrument(a.params)
    dev.log.clear()
    return a, dev, a.backend.stop_event


def _with_clock(test):
    clock, orig = _SimClock(), M.time
    M.time = clock
    try:
        test(clock)
    finally:
        M.time = orig


def _expect_stop(a):
    try:
        a.reconnect()
    except M.StopRequested:
        return
    raise AssertionError("no StopRequested")


def test_stop_at_each_step_of_a_reconnect():
    def before(clock):
        a, dev, stop = _open_adapter(clock)
        stop.set()
        _expect_stop(a)
        assert dev.log == [] and a.backend.instrument is not None      # session left to close()

    def during_the_release(clock):
        a, dev, stop = _open_adapter(clock)
        asked = []
        a.cutoff_check = lambda: asked.append(1)
        dev.on_command = lambda _s, cmd: stop.set() if cmd == "ACV=0" else None
        _expect_stop(a)
        assert not asked and dev.opens == 1

    def during_the_cutoff_question(clock):
        a, dev, stop = _open_adapter(clock)
        a.cutoff_check = stop.set
        _expect_stop(a)
        assert dev.opens == 1

    def during_the_question_in_a_wait(clock):
        a, dev, stop = _open_adapter(clock)
        asked = []

        def ask():
            asked.append(1)
            if len(asked) == 2:                 # 1: after the release, 2: in a wait after *RST
                clock.now += 15.0
                stop.set()
        a.cutoff_check = ask
        _expect_stop(a)
        sent = [cmd for sid, cmd in dev.log if sid == 2]
        assert "*RST" in sent and "ACV=1" not in sent, sent
    for test in (before, during_the_release, during_the_cutoff_question, during_the_question_in_a_wait):
        _with_clock(test)


def test_nothing_is_left_behind_by_a_failed_reconnect():
    def silent_after_reset(clock):
        a, dev, _stop = _open_adapter(clock)
        dev.rst_delay_s = 1000.0
        try:
            a.reconnect()
        except ConnectionError:
            pass
        else:
            raise AssertionError("reconnected to a silent Alpha")
        assert a.backend.instrument is None and a.backend._alpha_rebooting is False
        assert a.backend.in_reconnect is False and a.backend.cutoff_check is None and a._link_lost

    def failed_abort(clock):
        a, dev, _stop = _open_adapter(clock)
        a.backend._task_may_be_running, dev.dead = True, True
        a.backend.release_for_reconnect()
        assert a.backend.instrument is None and a.backend._task_may_be_running is False
    for test in (silent_after_reset, failed_abort):
        _with_clock(test)


def test_ls350_that_goes_silent_during_a_reconnect():
    """It is asked once per attempt (15 s when dead), and not again after Stop."""
    asked, span, clock_ref, silent = [], [], [], []
    ls350 = S.FakeLS350(t0=4.0, goal=100.0, step=0.25)
    query = ls350.query

    def ask(cmd):
        if silent:
            clock_ref[0].now += 5.0
            if cmd.startswith("KRDG?"):
                asked.append(clock_ref[0].now)
            raise OSError("LS350 silent")
        return query(cmd)
    ls350.query = ask
    rec = M.AlphaDielectric.reconnect

    def timed(self):
        silent.append(1)
        t0 = clock_ref[0].now
        try:
            return rec(self)
        finally:
            span.extend((t0, clock_ref[0].now))
            gui[0].stop_event.set()
    gui = []
    M.AlphaDielectric.reconnect = timed
    try:
        _msgs, _cfg, _ls, _dev, clock, _g = _run_real_alpha(
            ls350=ls350, target=100.0, before=lambda g, _d, _l, c: (gui.append(g), clock_ref.append(c)),
            on_command=_nth("ZRE?", 2, lambda sess: (setattr(sess.dev, "dead", True), sess._check_alive("ZRE?"))))
    finally:
        M.AlphaDielectric.reconnect = rec
    assert span[1] - span[0] <= 45.0, span
    assert 1 <= len([t for t in asked if t <= span[1]]) <= 2, (asked, span)      # one read, tried twice
    assert clock.now - span[1] <= 60.0


def test_cutoff_during_the_reset_wait_gives_no_generator_alarm():
    ls350 = S.FakeLS350(t0=4.0, goal=10.0, step=0.25)
    query, hot = ls350.query, []
    ls350.query = lambda cmd: "200.0" if hot and cmd.startswith("KRDG?") else query(cmd)
    lost = _nth("ZRE?", 2, lambda sess: setattr(sess, "broken", True))
    reset = _nth("*RST", 2, lambda _sess: hot.append(1))

    def on_cmd(sess, cmd):
        lost(sess, cmd)
        reset(sess, cmd)
    msgs, cfg, ls350, _dev, _clock, g = _run_real_alpha(
        ls350=ls350, cutoff=50.0, rst_delay_s=20.0, on_command=on_cmd)
    assert hot and any("SAFETY CUTOFF" in p for p in S.logs(msgs)), S.logs(msgs)
    assert safety.meta_of(M, cfg)["end_status"].startswith("safety cutoff")
    assert not g._analyzer_problems, g._analyzer_problems
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


def test_healthy_rst_wait_4_1s_succeeds_during_reconnect():
    zre_seen = [0]

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.broken = True

    # 4.1 s *RST reboot as seen on 64-bit Keysight VISA.
    msgs, cfg, _ls350, dev, _clock, _g = _run_real_alpha(rst_delay_s=4.1, on_command=on_cmd)
    logs = S.logs(msgs)
    assert not [p for k, p in msgs if k == "error"], logs
    assert any("Alpha-AN reconnected" in p for p in logs), logs
    _h, rows, data = S.run_log_table(cfg)
    cp_col = rows[_h].index("Cp_F")
    assert data[-1][cp_col] != "NaN"


def test_dead_alpha_ramp_goes_on_stop_works_and_attempts_stay_short():
    zre_seen = [0]
    krdg_times = []
    reconnect_durations = []
    gui_ref = []
    clock_ref = []

    ls350 = S.FakeLS350(t0=4.0, goal=100.0, step=0.25)
    orig_ls_query = ls350.query

    def timed_ls_query(cmd):
        if cmd.startswith("KRDG?") and clock_ref:
            krdg_times.append(clock_ref[0].now)
        return orig_ls_query(cmd)

    ls350.query = timed_ls_query

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.dev.dead = True

    def before(g, dev, _ls, clock):
        gui_ref.append(g)
        clock_ref.append(clock)
        orig_rec = M.AlphaDielectric.reconnect

        def timed_rec(self):
            t0 = clock.now
            try:
                return orig_rec(self)
            finally:
                reconnect_durations.append(clock.now - t0)
                if len(reconnect_durations) >= 5:
                    g.stop_event.set()

        g._orig_rec = orig_rec
        M.AlphaDielectric.reconnect = timed_rec

    try:
        msgs, cfg, ls350, dev, clock, g = _run_real_alpha(
            ls350=ls350, target=100.0, on_command=on_cmd, before=before)
    finally:
        if gui_ref:
            M.AlphaDielectric.reconnect = gui_ref[0]._orig_rec

    logs = S.logs(msgs)
    assert not [p for k, p in msgs if k == "error"], logs
    assert not any("heaters were never turned on" in p for p in logs), logs
    assert any("Alpha-AN not answering: the ramp and T go on" in p for p in logs), logs
    assert dev.ifc_calls == []
    # Ramp and NaN rows continued while Alpha was dead.
    _h, rows, data = S.run_log_table(cfg)
    cp_col = rows[_h].index("Cp_F")
    t_col = rows[_h].index("T_Sample_LS350_K")
    assert sum(r[cp_col] == "NaN" for r in data) >= 3, data
    assert float(data[-1][t_col]) > float(data[0][t_col])
    # Every reconnect attempt on the dead Alpha stayed well under 30 s.
    assert len(reconnect_durations) >= 4, reconnect_durations
    assert all(d < 30.0 for d in reconnect_durations), reconnect_durations
    # LINK_RETRY_S pauses (1 s, 2 s, 5 s) ran between misses 3, 4, 5.
    for pause in (1.0, 2.0, 5.0):
        assert pause in g.stop_event.waits, g.stop_event.waits
    # Clean-up commands on the dying session were capped to <= 2000 ms (never 60 s).
    s1_cleanup = [(cmd, tmo) for cmd, tmo in dev.sessions[0].timeouts_seen
                  if cmd in ("MBK", "ACV=0", "ZCONSPL=0")]
    assert s1_cleanup and all(tmo <= 2000 for _, tmo in s1_cleanup), s1_cleanup
    # Heaters OFF at Stop, and close() alarmed because generator OFF could not be confirmed (_link_lost).
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    assert g._analyzer_problems and "lost link" in g._analyzer_problems[0].lower(), g._analyzer_problems
    assert any("CRITICAL SHUTDOWN WARNINGS" in p for p in logs), logs


def test_dead_alpha_close_switches_generator_off_if_alpha_returns_at_stop():
    zre_seen = [0]
    gui_ref = []
    dev_ref = []
    rec_tries = [0]

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.dev.dead = True

    def before(g, dev, _ls, _clock):
        gui_ref.append(g)
        dev_ref.append(dev)
        orig_rec = M.AlphaDielectric.reconnect

        def stop_then_revive(self):
            try:
                return orig_rec(self)
            finally:
                rec_tries[0] += 1
                if rec_tries[0] >= 2:
                    # Alpha comes back just as Stop is pressed: close() must confirm ACV=0 on a fresh session.
                    dev.dead = False
                    dev.mode = "IMP"
                    g.stop_event.set()

        g._orig_rec = orig_rec
        M.AlphaDielectric.reconnect = stop_then_revive

    try:
        msgs, _cfg, ls350, dev, _clock, g = _run_real_alpha(
            target=100.0, on_command=on_cmd, before=before)
    finally:
        if gui_ref:
            M.AlphaDielectric.reconnect = gui_ref[0]._orig_rec

    assert rec_tries[0] >= 2
    assert g._analyzer_problems == [], g._analyzer_problems
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    assert any(cmd == "ACV=0" for sid, cmd in dev.log if sid == dev.opens)


def test_dead_alpha_cutoff_still_stops_run():
    zre_seen = [0]
    cutoff_k = 12.0
    ls350 = S.FakeLS350(t0=4.0, goal=50.0, step=0.5)
    krdg_times = []
    rec_spans = []
    gui_ref = []
    clock_ref = []

    orig_ls_query = ls350.query

    def track_ls(cmd):
        val = orig_ls_query(cmd)
        if cmd.startswith("KRDG?") and clock_ref:
            krdg_times.append(clock_ref[0].now)
        return val

    ls350.query = track_ls

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.dev.dead = True

    def before(g, _dev, _ls, clock):
        gui_ref.append(g)
        clock_ref.append(clock)
        orig_rec = M.AlphaDielectric.reconnect

        def timed_rec(self):
            t0 = clock.now
            try:
                return orig_rec(self)
            finally:
                rec_spans.append((t0, clock.now))

        g._orig_rec = orig_rec
        M.AlphaDielectric.reconnect = timed_rec

    try:
        msgs, cfg, ls350, dev, _clock, _g = _run_real_alpha(
            ls350=ls350, target=11.5, cutoff=cutoff_k, on_command=on_cmd, before=before)
    finally:
        if gui_ref:
            M.AlphaDielectric.reconnect = gui_ref[0]._orig_rec
    logs = S.logs(msgs)
    assert any("SAFETY CUTOFF" in p for p in logs), logs
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    meta = safety.meta_of(M, cfg)
    assert meta["end_status"].startswith("safety cutoff"), meta["end_status"]
    assert dev.ifc_calls == []
    assert rec_spans, "expected at least one reconnect attempt before cutoff"
    # Verify cutoff checks occurred during reconnect (no long blind gap).
    t0, t1 = rec_spans[0]
    in_rec = [t for t in krdg_times if t0 <= t <= t1]
    pts = [t0] + in_rec + [t1]
    max_gap = max(b - a for a, b in zip(pts, pts[1:]))
    assert max_gap <= 8.0, (max_gap, rec_spans[0], in_rec)


def test_stop_during_dead_alpha_reconnect_exits_cleanly():
    zre_seen = [0]
    gui_ref = []
    waits_during_rec = [0]

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.dev.dead = True

    def on_wait(dt):
        if zre_seen[0] >= 2 and dt == M.RESET_RETRY_INTERVAL_S:
            waits_during_rec[0] += 1
            if waits_during_rec[0] == 2:
                gui_ref[0].stop_event.set()

    def before(g, _dev, _ls, _clock):
        gui_ref.append(g)

    msgs, cfg, ls350, dev, _clock, g = _run_real_alpha(
        target=100.0, on_command=on_cmd, on_wait=on_wait, before=before)
    logs = S.logs(msgs)
    assert waits_during_rec[0] >= 2
    assert not [p for k, p in msgs if k == "error"], logs
    assert not any("heaters were never turned on" in p for p in logs), logs
    assert not any("reconnect failed" in p for p in logs), logs
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]
    meta = safety.meta_of(M, cfg)
    assert meta["end_status"] == "stopped by user", meta["end_status"]
    assert g._analyzer_problems and "lost link" in g._analyzer_problems[0].lower()


def test_cutoff_checked_right_before_and_right_after_reconnect():
    zre_seen = [0]
    events = []
    ls350 = S.FakeLS350(t0=4.0, goal=100.0, step=0.25)
    orig_ls_query = ls350.query

    def track_ls(cmd):
        if cmd.startswith("KRDG?"):
            events.append("KRDG")
        return orig_ls_query(cmd)

    ls350.query = track_ls

    def on_cmd(sess, cmd):
        if cmd == "ZRE?":
            zre_seen[0] += 1
            if zre_seen[0] == 2:
                sess.broken = True

    gui_ref = []

    def before(g, _dev, _ls, _clock):
        gui_ref.append(g)
        orig_rec = M.AlphaDielectric.reconnect

        def wrapped_rec(self):
            events.append("RECONNECT_START")
            try:
                return orig_rec(self)
            finally:
                events.append("RECONNECT_END")

        g._orig_rec = orig_rec
        M.AlphaDielectric.reconnect = wrapped_rec

    try:
        msgs, _cfg, _ls350, _dev, _clock, _g = _run_real_alpha(
            ls350=ls350, target=10.0, on_command=on_cmd, before=before)
    finally:
        if gui_ref:
            M.AlphaDielectric.reconnect = gui_ref[0]._orig_rec

    assert "RECONNECT_START" in events and "RECONNECT_END" in events, events
    i_start = events.index("RECONNECT_START")
    i_end = events.index("RECONNECT_END")
    assert i_start > 0 and events[i_start - 1] == "KRDG", events
    assert i_end + 1 < len(events) and events[i_end + 1] == "KRDG", events


def test_abort_and_diagnose_caps_timeout_on_dead_alpha():
    clock = _SimClock()
    dev = _SimAlphaDevice(clock)
    orig_time = M.time
    M.time = clock
    try:
        adapter = M.AlphaDielectric()
        sess = _SimAlphaSession(dev, 1)
        sess.timeout = 60000
        adapter.backend.instrument = sess
        adapter.backend._task_may_be_running = True
        dev.dead = True
        t0 = clock.now
        state = adapter.backend.abort_and_diagnose()
        elapsed = clock.now - t0
        assert "MBK failed" in state
        assert elapsed <= 4.5, elapsed            # MBK and the device clear, 2 s each
        assert sess.timeout == 60000
    finally:
        M.time = orig_time


def test_normal_run_sends_exact_same_commands_and_rows():
    msgs, cfg, ls350, dev, _clock, _g = _run_real_alpha(freqs=(1000.0, 10000.0), target=10.0)
    assert not [p for k, p in msgs if k == "error"], S.logs(msgs)
    assert any("Run complete" in p for p in S.logs(msgs))
    expected_cmds = (
        ['*IDN?', 'INTTYP?', '*RST', '*IDN?', 'MODE=IMP', 'INTTYP?',
         'ZREFMODE=-3', 'ZLLCOR=1', 'ZSLCAL=1', 'FRS=2', 'DRS=0 0', 'ACV=1', 'MTM=0.5']
        + ['GFR=1.000000e+03', 'MST', 'ZRE?', 'GFR=1.000000e+04', 'MST', 'ZRE?'] * 5
        + ['ACV=0', 'ACV=0', 'ZCONSPL=0', '*RST']
    )
    assert [c for _, c in dev.log] == expected_cmds
    assert dev.opens == 1 and dev.ifc_calls == []
    _h, rows, data = S.run_log_table(cfg)
    cp_col = rows[_h].index("Cp_F")
    assert len(data) == 10 and all(r[cp_col] != "NaN" for r in data)
    assert "RANGE 1,0" in ls350.writes[-6:] and "RANGE 2,0" in ls350.writes[-6:]


if __name__ == "__main__":
    sys.exit(S.run_tests(dict(globals())))
