"""Tests for the Pfeiffer TPG 361 pressure logger module.

No Tk window and no serial port: only the protocol-facing helpers (which are
module-level functions for exactly this reason) and the launcher wiring are
exercised. The reply strings used here are the forms the TPG 26x/36x manual
documents for AYT / UNI / PR1.

Runnable as plain Python as well as under pytest.
"""

import importlib.util
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

TPG_PATH = os.path.join(REPO_ROOT, "pica", "pfeiffer",
                        "Pressure_Log_TPG361_GUI.py")
V1_PATH = os.path.join(REPO_ROOT, "pica", "main.py")
V2_PATH = os.path.join(REPO_ROOT, "pica", "main_v2.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tpg = _load("pica_tpg361_module", TPG_PATH)
TPG_SOURCE = open(TPG_PATH, encoding="utf-8").read()


# ------------------------------------------------------------ PR1 parsing

def test_a_good_pr1_reply_gives_status_zero_and_the_pressure():
    status, value = tpg.parse_pressure_reply("0,+1.0000E-03")
    assert status == 0
    assert abs(value - 1.0e-3) < 1e-12


def test_a_negative_exponent_at_atmosphere_parses():
    status, value = tpg.parse_pressure_reply("0,+1.0133E+03")
    assert status == 0
    assert abs(value - 1013.3) < 1e-9


def test_an_underrange_reply_keeps_its_status_code():
    status, _value = tpg.parse_pressure_reply("1,+7.3000E-11")
    assert status == 1
    assert tpg.status_text(status) == "Underrange"


def test_whitespace_around_the_fields_is_tolerated():
    status, value = tpg.parse_pressure_reply(" 0 , +2.5000E-02 ")
    assert status == 0
    assert abs(value - 2.5e-2) < 1e-12


def test_a_truncated_reply_is_an_error_not_a_silent_zero():
    for bad in ("", "0", "no,data", "x,+1.0E-03"):
        try:
            tpg.parse_pressure_reply(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should not parse")


def test_every_documented_status_code_has_words():
    for code in range(7):
        assert tpg.status_text(code) != f"Unknown status {code}"


def test_an_undocumented_status_code_still_reads_as_something():
    assert "9" in tpg.status_text(9)


# ------------------------------------------------------------ UNI parsing

def test_the_unit_codes_map_to_their_names():
    assert tpg.parse_unit_reply("0") == "mbar"
    assert tpg.parse_unit_reply("1") == "Torr"
    assert tpg.parse_unit_reply("2") == "Pa"


def test_an_unknown_unit_code_does_not_stop_a_run():
    # The pressure is still valid, only its label is in doubt.
    assert tpg.parse_unit_reply("9") == "unit-9"
    assert tpg.parse_unit_reply("junk") == "unknown"


def test_pressure_is_always_formatted_in_exponent_form():
    assert tpg.format_pressure(1.0e-6, "mbar") == "1.000E-06 mbar"


# ------------------------------------------------------- protocol details

def test_the_enq_is_sent_raw_so_no_terminator_is_appended():
    # write() appends CRLF; the controller would then wait forever instead of
    # answering. This is the single easiest way to break the module.
    assert tpg.ENQ == b"\x05"
    assert "write_raw(ENQ)" in TPG_SOURCE


def test_nothing_in_the_backend_writes_a_setting_to_the_gauge():
    # Only AYT, UNI and PR1 -- all queries. A pressure logger that could
    # change a gauge setting has no business near somebody else's pump-down.
    for mnemonic in ("'AYT'", "'UNI'", "'PR1'"):
        assert f"query_mnemonic({mnemonic})" in TPG_SOURCE
    for forbidden in ("'UNI,", "'RES", "'SEN", "'SP1", "'CAL"):
        assert forbidden not in TPG_SOURCE


def test_the_worker_recovers_from_comm_errors_instead_of_giving_up():
    # Unattended pump-down logs: a knocked cable must not end the run.
    assert "_reconnect_with_backoff" in TPG_SOURCE
    assert "RECONNECT_BACKOFFS" in TPG_SOURCE


def test_every_data_row_is_fsynced():
    assert "os.fsync" in TPG_SOURCE


def test_no_modal_dialog_can_appear_once_logging_has_started():
    # messagebox is allowed at startup and on close (somebody is there); a
    # dialog raised mid-run would block the queue drain and stop the log.
    runtime = TPG_SOURCE.split("def _measurement_worker", 1)[1]
    runtime = runtime.split("def _scan_for_serial_ports", 1)[0]
    assert "messagebox" not in runtime


# ------------------------------------------------ USB / Ethernet addressing

WINDOWS_ARP = """
Interface: 192.168.1.2 --- 0xa
  Internet Address      Physical Address      Type
  192.168.1.1           6c-4f-89-21-47-43     dynamic
  192.168.1.77          00-a0-41-1b-2c-3d     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.251           01-00-5e-00-00-fb     static
"""

UNIX_ARP = """
? (10.0.0.5) at 00:A0:41:aa:bb:cc [ether] on eth0
? (10.0.0.1) at 00:11:22:33:44:55 [ether] on eth0
"""


def test_a_com_port_in_any_spelling_becomes_an_asrl_resource():
    for given in ("COM5", "com5", "5", "ASRL5", "asrl5::INSTR", " COM5 "):
        assert tpg.normalise_resource(given) == "ASRL5::INSTR", given


def test_an_ip_address_becomes_a_socket_resource_on_port_8000():
    # The TPG 36x Ethernet port is fixed at TCP 8000; nobody should have to
    # know the VISA SOCKET syntax to use it.
    assert tpg.TPG_TCP_PORT == 8000
    assert tpg.normalise_resource("192.168.1.50") ==         "TCPIP0::192.168.1.50::8000::SOCKET"
    assert tpg.normalise_resource("192.168.1.50:8000") ==         "TCPIP0::192.168.1.50::8000::SOCKET"
    assert tpg.normalise_resource("tpg361.lab") ==         "TCPIP0::tpg361.lab::8000::SOCKET"


def test_a_full_visa_string_passes_through_untouched():
    for given in ("TCPIP0::192.168.1.50::8000::SOCKET", "USB0::0x1234::0x5678::INSTR"):
        assert tpg.normalise_resource(given) == given
    assert tpg.normalise_resource("") == ""
    assert tpg.normalise_resource(None) == ""


def test_the_baud_is_only_applied_on_a_serial_link():
    assert tpg.is_network_resource("TCPIP0::192.168.1.50::8000::SOCKET")
    assert not tpg.is_network_resource("ASRL5::INSTR")
    # connect() must guard the serial attribute block on this predicate.
    connect = TPG_SOURCE.split("def connect", 1)[1].split("def _drain", 1)[0]
    assert "is_network_resource(self.visa_address)" in connect


def test_the_file_header_says_which_link_was_used():
    assert "Ethernet" in tpg.describe_link("TCPIP0::10.0.0.5::8000::SOCKET", 9600)
    assert "9600 baud" in tpg.describe_link("ASRL5::INSTR", 9600)


def test_pfeiffer_hosts_are_picked_out_of_the_arp_table_by_oui():
    assert tpg.PFEIFFER_OUI == "00-A0-41"
    assert tpg.pfeiffer_hosts_from_arp(WINDOWS_ARP) == ["192.168.1.77"]
    assert tpg.pfeiffer_hosts_from_arp(UNIX_ARP) == ["10.0.0.5"]
    assert tpg.pfeiffer_hosts_from_arp("") == []


def test_the_lan_search_only_ever_speaks_to_pfeiffer_macs():
    # AYT (read-only) goes to hosts from pfeiffer_hosts_from_arp and nowhere
    # else; the sweep itself is plain ping.
    worker = TPG_SOURCE.split("def _find_on_lan_worker", 1)[1]
    worker = worker.split("def _offer_lan_choices", 1)[0]
    assert "pfeiffer_hosts_from_arp" in worker
    assert "for ip in hosts" in worker
    assert "_ayt_at(ip)" in worker
    ayt = TPG_SOURCE.split("def _ayt_at", 1)[1].split("def _find_on_lan_worker", 1)[0]
    assert "write('AYT')" in ayt and "write_raw(ENQ)" in ayt


def test_the_ping_sweep_is_opt_in():
    assert "lan_sweep_var = tk.BooleanVar(value=False)" in TPG_SOURCE


def test_a_dropdown_choice_gives_back_the_bare_resource():
    assert tpg.resource_from_choice(
        "ASRL5::INSTR -- USB Serial Port (COM5)  [FTDI: likely the TPG]") == "ASRL5::INSTR"
    assert tpg.resource_from_choice("ASRL5::INSTR") == "ASRL5::INSTR"


def test_port_labelling_never_drops_a_port():
    given = ["ASRL1::INSTR", "ASRL99::INSTR"]
    got = tpg.serial_port_choices(given)
    assert sorted(tpg.resource_from_choice(c) for c in got) == sorted(given)


def test_the_launcher_normalises_addresses_the_same_way():
    v2 = _v2()
    assert v2.GAUGE_TCP_PORT == 8000
    assert v2.normalise_gauge_resource("COM7") == "ASRL7::INSTR"
    assert v2.normalise_gauge_resource("192.168.1.50") ==         "TCPIP0::192.168.1.50::8000::SOCKET"
    assert v2.is_network_gauge("TCPIP0::192.168.1.50::8000::SOCKET")
    assert v2.pfeiffer_hosts_from_arp(WINDOWS_ARP) == ["192.168.1.77"]


def test_a_saved_ip_address_comes_back_as_a_socket_resource(tmp_path=None):
    v2 = _v2()
    path = (os.path.join(str(tmp_path), "gauge.json") if tmp_path
            else os.path.join(REPO_ROOT, "tests", "_gauge_ip_test.json"))
    try:
        assert v2.save_pressure_gauge("192.168.1.50", 9600, path)
        assert v2.load_pressure_gauge(path) == {
            "resource": "TCPIP0::192.168.1.50::8000::SOCKET", "baud": 9600}
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_the_launcher_never_sends_idn_to_the_configured_gauge():
    # Even if VISA lists the gauge's resource (a TCPIP one would be
    # "probeable"), the scan loop must skip it: it speaks mnemonics, not
    # SCPI, and a *IDN? is not something it should ever see.
    v2_source = open(V2_PATH, encoding="utf-8").read()
    loop = v2_source.split("for res in resources:", 1)[1].split("idn = None", 1)[0]
    assert "gauge['resource'].upper()" in loop
    assert "read by its own protocol" in loop


# --------------------------------------------------------- launcher wiring

def _v2():
    return _load("pica_main_v2_tpg", V2_PATH)


def test_the_launcher_reads_no_serial_port_until_one_is_configured():
    # The whole point of the opt-in file: with no gauge set, the launcher's
    # scan must not open any ASRL resource at all.
    v2 = _v2()
    missing = os.path.join(REPO_ROOT, "tests", "no_such_gauge_file.json")
    assert v2.load_pressure_gauge(missing) is None


def test_a_saved_gauge_round_trips(tmp_path=None):
    import tempfile
    v2 = _v2()
    path = os.path.join(tempfile.mkdtemp(), "gauge.json")
    assert v2.save_pressure_gauge("ASRL3::INSTR", 19200, path)
    cfg = v2.load_pressure_gauge(path)
    assert cfg == {"resource": "ASRL3::INSTR", "baud": 19200}
    # Clearing removes the file, which is what switches the tile back off.
    assert v2.save_pressure_gauge(None, path=path)
    assert v2.load_pressure_gauge(path) is None


def test_a_corrupt_gauge_file_reads_as_no_gauge():
    import tempfile
    v2 = _v2()
    path = os.path.join(tempfile.mkdtemp(), "gauge.json")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{ this is not json")
    assert v2.load_pressure_gauge(path) is None


def test_the_launcher_speaks_the_same_three_step_protocol():
    v2 = _v2()
    assert v2.GAUGE_ENQ == b""
    v2_source = open(V2_PATH, encoding="utf-8").read()
    assert "write_raw(GAUGE_ENQ)" in v2_source
    # UNI and PR1 only -- both queries.
    assert "_gauge_query(inst, 'UNI')" in v2_source
    assert "_gauge_query(inst, 'PR1')" in v2_source


def test_a_port_choice_survives_its_friendly_label():
    v2 = _v2()
    assert v2.gauge_resource_from_choice(
        "ASRL3::INSTR — USB Serial Port (COM3)") == "ASRL3::INSTR"
    assert v2.gauge_resource_from_choice("ASRL3::INSTR") == "ASRL3::INSTR"
    assert v2.gauge_resource_from_choice("") == ""


def test_port_labelling_never_drops_a_resource():
    # Without pyserial, or for a port it does not know, the resource must
    # still reach the dropdown -- unlabelled is fine, missing is not.
    v2 = _v2()
    given = ["ASRL1::INSTR", "ASRL99::INSTR"]
    got = v2.gauge_port_choices(given)
    assert len(got) == len(given)
    for res, choice in zip(given, got):
        assert v2.gauge_resource_from_choice(choice) == res


def test_the_scan_result_always_carries_the_pressure_keys():
    _v2()
    v2_source = open(V2_PATH, encoding="utf-8").read()
    for key in ("'pressure'", "'pressure_units'", "'pressure_source'",
                "'pressure_error'"):
        assert key in v2_source


def test_the_module_is_registered_in_both_launchers():
    v1 = _load("pica_main_v1_tpg", V1_PATH)
    key = "TPG361 Pressure Log"
    paths = v1.PICALauncherApp.SCRIPT_PATHS
    assert key in paths
    assert os.path.exists(os.path.abspath(paths[key]))

    v2 = _load("pica_main_v2_tpg", V2_PATH)
    keys = {k for cat in v2.CATALOG for _label, k, _family in cat["modules"]}
    assert key in keys


# ------------------------------------------------- run lifecycle (no Tk)
# A bare PressureMonitorGUI with no window: the worker and the queue drain
# are driven directly, with fakes standing in for the backend and widgets.

import queue as _queue
import tempfile
import threading
import time as _time


class _FakeBackend:
    def __init__(self, replies):
        self.replies = list(replies)    # (status, value, unit) or an Exception
        self.closed = 0
        self.reconnects = 0

    def read_pressure(self):
        r = self.replies.pop(0) if self.replies else (0, 1e-3, "mbar")
        if isinstance(r, Exception):
            raise r
        return r

    def reconnect(self):
        self.reconnects += 1

    def close(self):
        self.closed += 1


class _Var:
    def __init__(self):
        self.value = None

    def set(self, v):
        self.value = v


class _Root:
    def __init__(self):
        self.scheduled = []
        self.cancelled = []

    def after(self, ms, fn):
        self.scheduled.append(fn)
        return f"after#{len(self.scheduled)}"

    def after_cancel(self, after_id):
        self.cancelled.append(after_id)


class _Anything:
    """Swallows any matplotlib / widget call."""
    def __getattr__(self, _name):
        return lambda *a, **k: None


def _bare_gui(tmpdir):
    gui = tpg.PressureMonitorGUI.__new__(tpg.PressureMonitorGUI)
    gui.root = _Root()
    gui.is_running = True
    gui.stop_event = threading.Event()
    gui.data_queue = _queue.Queue()
    gui._poll_id = None
    gui.start_time = _time.time()
    gui.unit = "mbar"
    gui.data_storage = {'time': [], 'pressure': []}
    gui.data_filepath = os.path.join(tmpdir, "log.dat")
    open(gui.data_filepath, "w").close()
    gui.pressure_label_var = _Var()
    gui.gauge_status_var = _Var()
    gui.line_main = gui.ax_main = gui.figure = gui.canvas = _Anything()
    gui.logged, gui.banners, gui.beeps = [], [], []
    gui.log = gui.logged.append
    gui._show_banner = gui.banners.append
    gui._clear_banner = lambda: None
    gui._beep = gui.beeps.append
    gui.RECONNECT_BACKOFFS = (0,)
    return gui


def test_the_worker_closes_its_own_backend_when_stopped():
    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        backend = _FakeBackend([])
        ev, q = threading.Event(), _queue.Queue()
        t = threading.Thread(target=gui._measurement_worker,
                             args=(0.01, backend, ev, q), daemon=True)
        t.start()
        _time.sleep(0.05)
        ev.set()
        t.join(2)
        assert not t.is_alive()
        assert backend.closed == 1
        assert not q.empty()


def test_a_stale_worker_cannot_write_into_the_next_runs_queue():
    # The worker only ever sees the event and queue it was started with, so
    # a new run (fresh event, fresh queue) hears nothing from the old one.
    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        old_ev, old_q = threading.Event(), _queue.Queue()
        old_ev.set()
        gui._measurement_worker(0.01, _FakeBackend([IOError("x")]), old_ev, old_q)
        assert gui.data_queue.empty()


def test_the_drain_survives_a_bad_item_and_keeps_rescheduling():
    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        gui.data_queue.put(("not", "a", "reading"))     # wrong shape
        gui.data_queue.put((1.0, 0, 2e-3, "mbar"))
        gui._process_data_queue()
        assert gui._poll_id is not None                  # chain alive
        assert any("ERROR handling" in m for m in gui.logged)
        rows = open(gui.data_filepath, encoding="utf-8").read().splitlines()
        assert len(rows) == 1 and "2.0000E-03" in rows[0]


def test_stops_final_drain_keeps_rows_and_drops_messages():
    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        gui.is_running = False
        gui.data_queue.put("LOG:Comm error (late). Recovering...")
        gui.data_queue.put((3.0, 0, 5e-4, "mbar"))
        gui._process_data_queue(final=True)
        assert gui.banners == [] and gui.beeps == []
        assert gui._poll_id is None
        assert "5.0000E-04" in open(gui.data_filepath, encoding="utf-8").read()


def test_a_unit_change_after_reconnect_is_written_into_the_file():
    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        gui.data_storage['time'].append(0.0)
        gui.data_storage['pressure'].append(1e-3)
        gui.data_queue.put((9.0, 0, 7.5e-4, "Torr"))
        gui._process_data_queue()
        text = open(gui.data_filepath, encoding="utf-8").read()
        assert "# Pressure unit changed from mbar to Torr" in text
        assert gui.unit == "Torr"
        assert gui.data_storage['pressure'] == [7.5e-4]   # plot restarted


def test_the_scans_never_close_the_shared_resource_manager():
    assert "rm.close()" not in TPG_SOURCE
    assert "self._rm.close()" not in TPG_SOURCE


def test_data_files_are_written_as_utf8():
    assert "open(self.data_filepath, 'w', newline='', encoding='utf-8')" in TPG_SOURCE
    assert "open(self.data_filepath, 'a', newline='')" not in TPG_SOURCE


# ------------------------------------- a fake TPG 361 on a real TCP socket
# The Ethernet link end to end through the installed pyvisa: a localhost
# server that speaks the mnemonic / ACK / ENQ protocol the way the manual
# describes it, and NAKs anything it does not know. Skipped when pyvisa
# has no backend that can open a TCPIP SOCKET resource.

import socket as _socket


class _FakeTPG:
    def __init__(self, replies=None):
        self.replies = replies or {
            "AYT": "TPG361,PTG28040,00000000,010100,010100",
            "UNI": "0", "PR1": "0,+1.2340E-03"}
        self.wire = []
        self.closed_by_client = threading.Event()
        self.srv = _socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.resource = f"TCPIP0::127.0.0.1::{self.srv.getsockname()[1]}::SOCKET"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        pending, buf = None, b""
        while True:
            try:
                data = conn.recv(256)
            except OSError:
                data = b""
            if not data:
                self.closed_by_client.set()
                return
            buf += data
            while buf:
                if buf[:1] == b"\x03":
                    self.wire.append("ETX")
                    buf, pending = buf[1:], None
                elif buf[:1] == b"\x05":
                    self.wire.append("ENQ")
                    buf = buf[1:]
                    conn.sendall((self.replies.get(pending, "") + "\r\n").encode())
                elif b"\r\n" in buf:
                    line, buf = buf.split(b"\r\n", 1)
                    mnemonic = line.decode().strip()
                    self.wire.append(mnemonic)
                    if mnemonic in self.replies:
                        pending = mnemonic
                        conn.sendall(b"\x06\r\n")
                    else:
                        conn.sendall(b"\x15\r\n")
                else:
                    break

    def stop(self):
        self.srv.close()


def _socket_visa_or_skip():
    try:
        import pyvisa
        rm = pyvisa.ResourceManager()
        fake = _FakeTPG()
        rm.open_resource(fake.resource).close()
        fake.stop()
        return True
    except Exception:
        try:
            import pytest
            pytest.skip("no pyvisa backend that opens TCPIP SOCKET resources")
        except ImportError:
            return False


def test_the_logger_talks_to_a_fake_gauge_over_a_real_socket():
    if _socket_visa_or_skip() is False:
        return
    fake = _FakeTPG()
    try:
        b = tpg.TPG361_Backend(fake.resource)
        assert b.identity.startswith("TPG361")
        assert b.unit == "mbar"
        assert b.read_pressure() == (0, 1.234e-3, "mbar")
        b.reconnect()
        assert b.read_pressure() == (0, 1.234e-3, "mbar")
        b.close()
        # ETX first, then every mnemonic followed by its own ENQ.
        assert fake.wire[:7] == ["ETX", "AYT", "ENQ", "UNI", "ENQ", "PR1", "ENQ"]
        assert set(fake.wire) <= {"ETX", "ENQ", "AYT", "UNI", "PR1"}
    finally:
        fake.stop()


def test_a_failed_start_lets_go_of_the_port():
    # A gauge that NAKs AYT stands in for a wrong port / wrong baud. The
    # backend must close the link itself, or the next Start finds the COM
    # port busy.
    if _socket_visa_or_skip() is False:
        return
    fake = _FakeTPG(replies={"UNI": "0", "PR1": "0,+1.0E-03"})
    kept = []
    try:
        try:
            tpg.TPG361_Backend(fake.resource)
            raise AssertionError("a NAK on AYT should fail the connect")
        except IOError as e:
            # Holding the error holds its traceback, and with it the half-
            # built backend -- so garbage collection cannot close the port
            # for us and only an explicit close() passes.
            kept.append(e)
        assert fake.closed_by_client.wait(3), "the session was left open"
    finally:
        fake.stop()


def test_the_launcher_reads_a_fake_gauge_over_a_real_socket():
    if _socket_visa_or_skip() is False:
        return
    import pyvisa
    v2 = _v2()
    fake = _FakeTPG(replies={"UNI": "1", "PR1": "0,+7.5000E-04"})
    try:
        r = v2.read_pressure_gauge(pyvisa.ResourceManager(),
                                   {"resource": fake.resource, "baud": 9600})
        assert r["error"] is None
        assert r["pressure"] == 7.5e-4 and r["units"] == "Torr"
        assert fake.wire == ["UNI", "ENQ", "PR1", "ENQ"]   # queries only
    finally:
        fake.stop()


def test_the_launcher_reports_an_underrange_in_words():
    if _socket_visa_or_skip() is False:
        return
    import pyvisa
    v2 = _v2()
    fake = _FakeTPG(replies={"UNI": "0", "PR1": "1,+1.0000E-04"})
    try:
        r = v2.read_pressure_gauge(pyvisa.ResourceManager(),
                                   {"resource": fake.resource, "baud": 9600})
        assert r["pressure"] is None and r["error"] == "Underrange"
        assert r["not_connected"] is False
    finally:
        fake.stop()


def test_lab_defaults_match_usb_com3_9600_baud():
    assert tpg.PressureMonitorGUI.DEFAULT_COMM_TYPE == "usb"
    assert tpg.PressureMonitorGUI.DEFAULT_PORT == "COM3"
    assert tpg.PressureMonitorGUI.DEFAULT_BAUD == "9600"
    assert "USB (FTDI COM port)" in TPG_SOURCE
    assert "Ethernet (LAN, TCP 8000)" in TPG_SOURCE
    assert "def _on_comm_type_change" in TPG_SOURCE
    assert "2.12.36.20" in TPG_SOURCE


def test_gauge_resource_from_choice_handles_both_dashes():
    v2 = _v2()
    assert v2.gauge_resource_from_choice(
        "ASRL3::INSTR — USB Serial Port (COM3)  [FTDI: likely the TPG]") == "ASRL3::INSTR"
    assert v2.gauge_resource_from_choice(
        "ASRL3::INSTR -- USB Serial Port (COM3)  [FTDI: likely the TPG]") == "ASRL3::INSTR"


def test_unreachable_pressure_gauge_sets_not_connected_flag():
    v2 = _v2()

    class _MissingRM:
        def open_resource(self, _res):
            raise OSError("VI_ERROR_RSRC_NFOUND (-1073807343): resource not found")

    r = v2.read_pressure_gauge(_MissingRM(), {"resource": "ASRL3::INSTR", "baud": 9600})
    assert r["pressure"] is None
    assert r["not_connected"] is True
    assert r["busy"] is False
    assert "VI_ERROR_RSRC_NFOUND" in r["error"]


def test_busy_pressure_gauge_port_is_classified_as_busy_not_disconnected():
    v2 = _v2()

    class _BusyRM:
        def open_resource(self, _res):
            raise OSError("VI_ERROR_RSRC_BUSY (-1073807246): resource is locked")

    r = v2.read_pressure_gauge(_BusyRM(), {"resource": "ASRL3::INSTR", "baud": 9600})
    assert r["pressure"] is None
    assert r["busy"] is True
    assert r["not_connected"] is False


def test_gauge_resource_rejects_gpib_addresses():
    v2 = _v2()
    assert v2.is_valid_gauge_resource("ASRL3::INSTR") is True
    assert v2.is_valid_gauge_resource("TCPIP0::192.168.1.50::8000::SOCKET") is True
    assert v2.is_valid_gauge_resource("GPIB0::12::INSTR") is False
    assert v2.is_valid_gauge_resource("USB0::0x1234::0x5678::INSTR") is False
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "gauge.json")
        assert v2.save_pressure_gauge("GPIB0::12::INSTR", 9600, path) is False
        assert not os.path.exists(path)


def test_typed_ip_survives_start_and_stop_without_resetting_to_com3():
    """B1 regression: typing an IP while radio is on USB, then Start + Stop,
    must sync comm_type_var to 'lan' and NEVER overwrite the IP with COM3."""
    class _Combo:
        def __init__(self, val):
            self.val = val
            self.state = "normal"

        def get(self):
            return self.val

        def set(self, v):
            self.val = v

        def config(self, **kw):
            if "state" in kw:
                self.state = kw["state"]

    class _Entry:
        def __init__(self, val):
            self.val = val

        def get(self):
            return self.val

    class _Btn:
        def __init__(self):
            self.state = "normal"

        def config(self, **kw):
            if "state" in kw:
                self.state = kw["state"]

    class _StrVar:
        def __init__(self, v):
            self.val = v

        def get(self):
            return self.val

        def set(self, v):
            self.val = v

    class _StubBackend:
        def __init__(self, port, baud):
            self.port = port
            self.baud = baud
            self.identity = "TPG361,PTG28040,44877780"
            self.unit = "mbar"

        def read_pressure(self):
            _time.sleep(0.02)
            return (0, 1.0e-3, "mbar")

        def close(self):
            pass

    with tempfile.TemporaryDirectory() as d:
        gui = _bare_gui(d)
        gui.is_running = False
        gui.measurement_thread = None
        gui.backend = None
        gui.file_location_path = d
        gui.entries = {"Sample Name": _Entry("pump"), "Delay": _Entry("0.05")}
        gui.comm_type_var = _StrVar("usb")
        gui.port_cb = _Combo("192.168.1.50")
        gui.baud_cb = _Combo("9600")
        gui.address_hint_lbl = _Btn()
        gui.start_button = _Btn()
        gui.stop_button = _Btn()
        gui.scan_button = _Btn()
        gui.lan_button = _Btn()
        gui.lan_sweep_chk = _Btn()
        gui.usb_radio = _Btn()
        gui.lan_radio = _Btn()
        gui._set_keep_awake = lambda _on: None

        old_cls = tpg.TPG361_Backend
        tpg.TPG361_Backend = _StubBackend
        try:
            gui.start_measurement()
            assert gui.is_running is True
            assert gui.comm_type_var.get() == "lan"
            assert gui.port_cb.get() == "192.168.1.50"
            assert gui.baud_cb.state == "disabled"
            gui.stop_measurement()
            if gui.measurement_thread is not None:
                gui.measurement_thread.join(2)
            assert gui.port_cb.get() == "192.168.1.50"
            assert gui.comm_type_var.get() == "lan"
            assert gui.baud_cb.state == "disabled"
        finally:
            tpg.TPG361_Backend = old_cls


def test_serial_port_scans_request_asrl_only():
    """B5 regression: serial port scans must query ASRL?*::INSTR so NI-VISA
    never runs a GPIB find-listeners pass during an active measurement."""
    assert 'list_resources("ASRL?*::INSTR")' in TPG_SOURCE
    v2_source = open(V2_PATH, encoding="utf-8").read()
    dialog = v2_source.split("def open_pressure_gauge_dialog", 1)[1].split("\n    def ", 1)[0]
    assert 'list_resources("ASRL?*::INSTR")' in dialog
    assert "list_resources()" not in dialog


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL  {name}: {exc}")
    print("all passed" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)
