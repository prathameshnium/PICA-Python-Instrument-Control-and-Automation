"""Tests for the raw NI-488.2 transport in the 32-bit Alpha-AN Fscan edition.

No hardware, no driver DLL and no 32-bit interpreter are needed: the session
is exercised against a fake driver that records every ib* call, so the
framing, the timeout rounding and the SRQ handshake are all checked on an
ordinary machine.

Runnable as plain Python as well as under pytest.
"""

import importlib.util
import os
import sys
import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_PATH = os.path.join(REPO_ROOT, "pica", "novocontrol",
                           "Frequency_Scan_AlphaAN_32bit_GUI.py")
VISA_EDITION_PATH = os.path.join(REPO_ROOT, "pica", "novocontrol",
                                 "Frequency_Scan_AlphaAN_GUI.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


alpha = _load("alphaan_32bit", MODULE_PATH)


class FakeDriver:
    """Stand-in for RawGpib. Records calls; replies with canned data."""

    def __init__(self, reply=b"OK\x00\x10", wait_sta=None):
        self.calls = []
        self.reply = reply
        self.wait_sta = (alpha.RQS | alpha.CMPL if wait_sta is None
                         else wait_sta)
        self.status_byte = 0x41
        self._last_count = 0

    def open_device(self, board, pad, timeout_code):
        self.calls.append(("ibdev", board, pad, timeout_code))
        return 7

    def ibonl(self, handle, online):
        self.calls.append(("ibonl", handle, online))
        return alpha.CMPL

    def ibwrt(self, handle, payload, length):
        self.calls.append(("ibwrt", payload.decode("ascii")))
        return alpha.CMPL

    def ibrd(self, handle, buffer, max_len):
        buffer.raw = self.reply + b"\x00" * (max_len - len(self.reply))
        self._last_count = len(self.reply)
        self.calls.append(("ibrd",))
        return alpha.CMPL | alpha.END

    def ibtmo(self, handle, code):
        self.calls.append(("ibtmo", code))
        return alpha.CMPL

    def ibwait(self, handle, mask):
        self.calls.append(("ibwait", mask))
        return self.wait_sta

    def ibrsp(self, handle, status_ref):
        self.calls.append(("ibrsp",))
        status_ref._obj.value = bytes([self.status_byte])
        return alpha.CMPL

    def count(self):
        return self._last_count

    def error_code(self):
        return 0


def _session(**kwargs):
    driver = FakeDriver(**kwargs)
    return driver, alpha.AlphaGpibSession(driver, 0, 5)


# --------------------------------------------------------------- addresses

def test_parse_gpib_address_accepts_the_visa_spelling():
    assert alpha.parse_gpib_address("GPIB0::5::INSTR") == (0, 5)
    assert alpha.parse_gpib_address("GPIB1::24::INSTR") == (1, 24)
    assert alpha.parse_gpib_address("gpib0::5") == (0, 5)
    assert alpha.parse_gpib_address("5") == (0, 5)


def test_parse_gpib_address_rejects_nonsense():
    for bad in ("", "GPIB0::INSTR", "GPIB0::0::INSTR", "GPIB0::31::INSTR"):
        try:
            alpha.parse_gpib_address(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


# ----------------------------------------------------------------- timeout

def test_timeout_code_always_rounds_up():
    # 60 s has no code; rounding down onto T30s would abort slow low-frequency
    # points, so it must land on T100s (code 15).
    assert alpha._timeout_code(60) == 15
    assert alpha._timeout_code(30) == 14
    assert alpha._timeout_code(0.05) == 10
    assert alpha._timeout_code(5000) == 17


def test_session_opens_with_the_rounded_up_timeout():
    driver, session = _session()
    assert ("ibdev", 0, 5, 15) in driver.calls    # 60 s default -> T100s
    assert session.resource_name == "GPIB0::5::INSTR"


def test_setting_timeout_installs_a_code():
    driver, session = _session()
    session.timeout = 3000
    assert ("ibtmo", 12) in driver.calls          # 3 s
    assert session.timeout == 3000


# --------------------------------------------------------------- transfers

def test_query_writes_then_reads_and_strips_alpha_padding():
    driver, session = _session(reply=b"  NOVOCONTROL,ALPHA\r\n\x00\x10")
    assert session.query("*IDN?") == "NOVOCONTROL,ALPHA"
    assert [c[0] for c in driver.calls if c[0] in ("ibwrt", "ibrd")] == \
        ["ibwrt", "ibrd"]
    assert ("ibwrt", "*IDN?") in driver.calls


def test_replies_of_the_lab_alpha():
    """Bytes of 28 Dec 2026: each reply ends in NUL and CR, and a read with
    nothing waiting gives a lone CR at once, not a timeout."""
    def ask(raw):
        return _session(reply=raw)[1].query("?")
    idn = "ALPHA Analyzer, Novocontrol Technologies, 6.25_200_40_284_ANB_16012009_G2"
    assert ask(idn.encode() + b"\x00\r") == idn
    assert ask(b"OK\x00\r") == "OK" and ask(b"\r") == ""
    assert alpha.parse_inttyp(ask(b"INTTYP=5 12345\x00\r")) == 5
    assert alpha.parse_zre(ask(b"ZRE=1.470481e+06 -1.222462e+06 9.999983e+02 2 0\x00\r")) == (
        1470481.0, -1222462.0, 999.9983, 2, 0)


def test_write_sends_ascii_without_a_terminator():
    driver, session = _session()
    session.write("ACV=1.0")
    sent = [c[1] for c in driver.calls if c[0] == "ibwrt"]
    assert sent == ["ACV=1.0"]
    assert not sent[0].endswith("\n")


def test_termination_attributes_exist_for_source_parity():
    _driver, session = _session()
    assert session.read_termination == ""
    assert session.write_termination == ""
    assert session.send_end is True


def test_read_stb_returns_the_status_byte():
    driver, session = _session()
    driver.status_byte = 0x41
    assert session.read_stb() == 0x41


def test_close_takes_the_device_offline_once():
    driver, session = _session()
    session.close()
    session.close()
    assert [c for c in driver.calls if c[0] == "ibonl"] == [("ibonl", 7, 0)]


# --------------------------------------------------------------------- SRQ

def test_wait_for_srq_returns_when_rqs_is_set():
    driver, session = _session()
    session.wait_for_srq(120000)
    assert ("ibwait", alpha.RQS | alpha.TIMO) in driver.calls


def test_wait_for_srq_raises_timeout_error_when_it_times_out():
    driver, session = _session(wait_sta=alpha.TIMO | alpha.ERR)
    try:
        session.wait_for_srq(1000)
    except TimeoutError:
        pass
    else:
        raise AssertionError("a timed-out SRQ wait must raise TimeoutError")


def test_wait_for_srq_restores_the_working_timeout():
    driver, session = _session()
    session.timeout = 60000
    driver.calls.clear()
    session.wait_for_srq(120000)
    codes = [c[1] for c in driver.calls if c[0] == "ibtmo"]
    # Install the SRQ window (120 s -> T300s), then put 60 s (T100s) back.
    assert codes == [16, 15]


class _FakeClock:
    """Replaces time.monotonic; each ibwait timeout advances it fully."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _wait_with_fake_clock(wait_ms, wait_sta):
    driver, session = _session(wait_sta=wait_sta)
    clock = _FakeClock()
    seconds_of = {code: limit for limit, code in alpha.TIMEOUT_CODES}
    real_ibwait = driver.ibwait
    installed = []

    def ibtmo(handle, code):
        installed.append(code)
        driver.calls.append(("ibtmo", code))
        return alpha.CMPL

    def ibwait(handle, mask):
        clock.now += seconds_of[installed[-1]]
        return real_ibwait(handle, mask)

    driver.ibtmo, driver.ibwait = ibtmo, ibwait
    real_monotonic = alpha.time.monotonic
    alpha.time.monotonic = clock
    try:
        session.wait_for_srq(wait_ms)
        raised = False
    except TimeoutError:
        raised = True
    finally:
        alpha.time.monotonic = real_monotonic
    waits = sum(1 for c in driver.calls if c[0] == "ibwait")
    return raised, waits, clock.now


def test_a_wait_longer_than_t1000s_is_split_and_not_cut_short():
    # T1000s is the longest NI-488.2 code; a 1e-4 Hz point needs far more.
    raised, waits, elapsed = _wait_with_fake_clock(
        2500 * 1000, alpha.TIMO | alpha.ERR)
    assert raised
    assert waits == 3
    assert elapsed >= 2500


def test_a_split_wait_returns_on_the_first_srq():
    raised, waits, _ = _wait_with_fake_clock(
        2500 * 1000, alpha.RQS | alpha.CMPL)
    assert not raised
    assert waits == 1


# ------------------------------------------------------- waiting after *RST

class _ResettingAlpha:
    """Fails *IDN? with ENOL `misses` times, as the Alpha does after *RST."""

    def __init__(self, misses, iberr=2):
        self.misses = misses
        self.iberr = iberr
        self.commands = []
        self.timeout, self.timeouts_seen, self.clears = 60000, [], 0

    def clear(self):
        self.clears += 1

    def write(self, command):
        self.commands.append(command)

    def query(self, command):
        self.commands.append(command)
        if command == "*IDN?":
            self.timeouts_seen.append(self.timeout)
        if command == "*IDN?" and self.misses:
            self.misses -= 1
            raise alpha.GpibError("ENOL", iberr=self.iberr)
        return "OK" if command != "*IDN?" else "ALPHA Analyzer"


def _backend_with(inst):
    backend = alpha.AlphaAN_Backend.__new__(alpha.AlphaAN_Backend)
    backend.instrument = inst
    return backend


def test_reset_settles_then_waits_through_no_listener():
    inst = _ResettingAlpha(misses=3)
    sleeps = []
    old_sleep = alpha.time.sleep
    alpha.time.sleep = sleeps.append
    try:
        _backend_with(inst)._reset_and_set_impedance_mode()
    finally:
        alpha.time.sleep = old_sleep
    assert inst.commands == ["*RST"] + ["*IDN?"] * 4 + ["MODE=IMP"]
    assert sleeps[0] == alpha.RESET_SETTLE_S >= 2.0
    assert alpha.RESET_READY_TIMEOUT_S >= 60.0


def test_connect_idn_waits_for_an_alpha_still_resetting():
    inst = _ResettingAlpha(misses=2)
    old_sleep = alpha.time.sleep
    alpha.time.sleep = lambda s: None
    try:
        idn = _backend_with(inst)._query_idn_until_answered(
            alpha.CONNECT_READY_TIMEOUT_S, "while connecting")
    finally:
        alpha.time.sleep = old_sleep
    assert idn == "ALPHA Analyzer"
    assert inst.commands == ["*IDN?"] * 3


def test_reset_waits_through_a_timeout_too():
    """EABO: addressed but silent. Short tries, device clear after each."""
    inst = _ResettingAlpha(misses=3, iberr=alpha.EABO_CODE)
    old_sleep = alpha.time.sleep
    alpha.time.sleep = lambda s: None
    try:
        _backend_with(inst)._reset_and_set_impedance_mode()
    finally:
        alpha.time.sleep = old_sleep
    assert inst.commands == ["*RST"] + ["*IDN?"] * 4 + ["MODE=IMP"]
    assert inst.clears == 3 and inst.timeout == 60000
    assert inst.timeouts_seen == [alpha.RESET_POLL_TIMEOUT_MS] * 4


def test_a_timed_out_read_says_eabo_and_clear_reaches_the_driver():
    driver, session = _session()
    driver.ibrd = lambda *a: alpha.ERR | alpha.TIMO
    driver.error_code = lambda: 6
    driver.ibclr = lambda handle: driver.calls.append(("ibclr", handle)) or 0
    try:
        session.read()
    except alpha.GpibError as exc:
        assert exc.iberr == alpha.EABO_CODE
    else:
        raise AssertionError("a failed read returned")
    session.clear()
    assert ("ibclr", 7) in driver.calls


def test_connecting_sends_no_device_clear_before_the_identity_is_known():
    old_sleep = alpha.time.sleep
    alpha.time.sleep = lambda s: None
    try:
        for idn, clears in (("ALPHA Analyzer", 1), ("Keysight,E4991B", 0)):
            inst = _ResettingAlpha(misses=2, iberr=alpha.EABO_CODE)
            real, order = inst.query, []

            def query(command, real=real, idn=idn, order=order):
                real(command)
                order.append(idn)
                return idn
            inst.query = query
            inst.clear = lambda inst=inst, order=order: (
                order.append("clear"), setattr(inst, "clears", inst.clears + 1))
            assert _backend_with(inst)._query_idn_until_answered(
                15.0, "while connecting") == idn
            assert inst.clears == clears and order[0] == idn, order
            assert inst.timeout == 60000
    finally:
        alpha.time.sleep = old_sleep


def test_calibration_is_parked_and_closed_before_the_user_is_told():
    for path in (MODULE_PATH, VISA_EDITION_PATH):
        mod = _load("cal_order", path)
        for parked in (True, False):
            order = []
            gui = object.__new__(mod.AlphaAN_FreqScan_GUI)
            gui.backend = types.SimpleNamespace(
                connect=lambda a: order.append("connect"),
                run_reference_calibration=lambda: order.append("ref") or "",
                safe_state=lambda: order.append("park") or parked,
                close_instrument=lambda: order.append("close"))
            gui.cal_queue = types.SimpleNamespace(put=order.append)
            gui._cal_loop("GPIB0::10::INSTR")
            assert order[:4] == ["connect", "ref", "park", "close"]
            kind, warning = order[4]
            assert kind == "CAL_DONE"
            assert ("could not be confirmed off" in warning) is not parked


def test_idn_wait_raises_any_other_error_at_once():
    inst = _ResettingAlpha(misses=5, iberr=1)    # ECIC: not a reset wait
    try:
        _backend_with(inst)._query_idn_until_answered(15.0, "while connecting")
    except alpha.GpibError as exc:
        assert exc.iberr == 1
    else:
        raise AssertionError("another error was retried")
    assert inst.commands == ["*IDN?"]


# ------------------------------------------------------------- the editions

def test_the_32bit_edition_never_imports_pyvisa():
    with open(MODULE_PATH, encoding="utf-8") as handle:
        source = handle.read()
    assert "import pyvisa" not in source
    # The name may appear in the header prose explaining why VISA is absent,
    # but never as code the module would run.
    assert not hasattr(alpha, "pyvisa")
    assert not hasattr(alpha, "PYVISA_AVAILABLE")
    assert hasattr(alpha, "GPIB_AVAILABLE")


def test_the_visa_edition_is_left_alone():
    """The two editions are separate files precisely so this stays true."""
    with open(VISA_EDITION_PATH, encoding="utf-8") as handle:
        source = handle.read()
    assert "import pyvisa" in source
    assert "ctypes" not in source


def test_both_editions_share_the_safety_ceilings():
    with open(MODULE_PATH, encoding="utf-8") as handle:
        raw_source = handle.read()
    with open(VISA_EDITION_PATH, encoding="utf-8") as handle:
        visa_source = handle.read()
    for marker in ("FREQ_HW_MIN, FREQ_HW_MAX = 3e-6, 20e6",
                   "ZG4_INTERFACE_CODE"):
        assert marker in raw_source and marker in visa_source


if __name__ == "__main__":
    failures = 0
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
            else:
                print(f"ok   {name}")
    sys.exit(1 if failures else 0)
