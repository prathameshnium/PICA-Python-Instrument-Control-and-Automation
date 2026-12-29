"""Headless unit tests for pica/utils/VISA_Instrument_Scanner_GUI.py.

Runs completely without hardware, PyVISA backend, or Tk windows.
"""

import ast
import csv
import importlib.util
import json
import os
import queue
import sys
import tempfile

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

SCANNER_PATH = os.path.join(REPO_ROOT, "pica", "utils", "VISA_Instrument_Scanner_GUI.py")


def _load_scanner():
    spec = importlib.util.spec_from_file_location("visa_scanner_under_test", SCANNER_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["visa_scanner_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


scanner = _load_scanner()


# ------------------------------------------------------------------ fake VISA

class FakeInstrument:
    def __init__(self, idn, extra=None, raise_on_idn=False, gauge_mode="ok"):
        self.idn = idn
        self.extra = dict(extra or {})
        self.raise_on_idn = raise_on_idn
        self.gauge_mode = gauge_mode
        self.queries = []
        self.writes = []
        self.raw_writes = []
        self.closed = False
        self._timeout = None
        self.timeouts = []
        self.write_termination = None
        self.read_termination = None
        self.baud_rate = None
        self.data_bits = None
        self.parity = None
        self.stop_bits = None
        self._pending_replies = []

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value
        self.timeouts.append(value)

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            if self.raise_on_idn or self.idn is None:
                raise IOError("VI_ERROR_TMO: timeout")
            return self.idn
        if cmd in self.extra:
            return self.extra[cmd]
        raise IOError(f"unsupported query {cmd!r}")

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd == "UNI":
            self._pending_replies = ["\x06", "0"]
        elif cmd == "PR1":
            if self.gauge_mode == "ok":
                self._pending_replies = ["\x06", "0, 1.25E-05"]
            elif self.gauge_mode == "underrange":
                self._pending_replies = ["\x06", "1, 0.0"]
            elif self.gauge_mode == "no_sensor":
                self._pending_replies = ["\x06", "5, 0.0"]
            elif self.gauge_mode == "nak":
                self._pending_replies = ["\x15"]
            else:
                raise IOError("serial read error")
        else:
            self._pending_replies = ["\x15"]

    def write_raw(self, data):
        self.raw_writes.append(data)

    def read(self):
        if not self._pending_replies:
            raise IOError("no reply")
        return self._pending_replies.pop(0)

    def close(self):
        self.closed = True


class FakeResourceManager:
    def __init__(self, instruments, open_failures=()):
        self.instruments = instruments
        self.open_failures = set(open_failures)
        self.opened = []
        self.closed = False

    def list_resources(self):
        return tuple(self.instruments.keys())

    def open_resource(self, resource):
        self.opened.append(resource)
        if resource in self.open_failures:
            raise IOError(f"cannot open {resource}")
        return self.instruments[resource]

    def close(self):
        self.closed = True


# ----------------------------------------------------------- standalone check

def test_standalone_no_main_v2_or_main_imports():
    """Scanner must have zero imports from pica.main_v2, pica.main, or old scanner."""
    with open(SCANNER_PATH, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=SCANNER_PATH)

    forbidden = ("main_v2", "pica.main", "GPIB_Instrument_Scanner_GUI")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for bad in forbidden:
                    assert bad not in alias.name, f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for bad in forbidden:
                assert bad not in mod, f"Forbidden import from: {mod}"


# --------------------------------------------------------- address utilities

def test_is_secondary_gpib_filtering():
    assert scanner.is_secondary_gpib("GPIB1::12::0::INSTR") is True
    assert scanner.is_secondary_gpib("GPIB1::12::5::INSTR") is True
    assert scanner.is_secondary_gpib("gpib0::19::30::instr") is True
    assert scanner.is_secondary_gpib("GPIB1::12::12") is True

    assert scanner.is_secondary_gpib("GPIB1::12::INSTR") is False
    assert scanner.is_secondary_gpib("GPIB0::24") is False
    assert scanner.is_secondary_gpib("GPIB1::17::INSTR") is False
    assert scanner.is_secondary_gpib("USB0::0x0957::0x0909::MY123::INSTR") is False
    assert scanner.is_secondary_gpib("TCPIP0::192.168.1.5::inst0::INSTR") is False
    assert scanner.is_secondary_gpib("ASRL3::INSTR") is False


def test_gpib_address_of_parsing():
    assert scanner.gpib_address_of("GPIB0::12::INSTR") == 12
    assert scanner.gpib_address_of("GPIB1::24") == 24
    assert scanner.gpib_address_of("gpib1::19::7::instr") == 19
    assert scanner.gpib_address_of("ASRL3::INSTR") is None
    assert scanner.gpib_address_of("USB0::0x0957::0x0909::MY123::INSTR") is None
    assert scanner.gpib_address_of("TCPIP0::192.168.1.5::inst0::INSTR") is None


# ---------------------------------------------------- KNOWN_INSTRUMENTS / IDN

@pytest.mark.parametrize(
    "idn, expected_name, expected_known",
    [
        ("LSCI,MODEL350,LSA1234,1.5", "Lakeshore 350", True),
        ("LSCI,MODEL 340,340ABC,010101", "Lakeshore 340", True),
        ("Cryocon,34,204683,3.18A", "Cryocon 34", True),
        ("Cryocon Model 34 Rev 3.18A", "Cryocon 34", True),
        ("Cryo-con,Model 34,111,2.0", "Cryocon 34", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234,C32", "Keithley 2400", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,9876,D04", "Keithley 6221", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 2182,4321,C02", "Keithley 2182", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 6517B,5555,A13", "Keithley 6517B", True),
        ("Keysight Technologies,E4980A,MY123,A.02.10", "Keysight E4980A", True),
        ("Keysight Technologies,E4991B,MY54100159,A.01.03", "Keysight E4991B", True),
        ("ALPHA Analyzer, Novocontrol Technologies, 4.0", "Novocontrol Alpha-AN", True),
        ("Stanford_Research_Systems,SR830,s/n12345,ver1.07", "SR830 Lock-in", True),
        ("TEKTRONIX,AFG3022B,C012345,SCPI:99.0 FV:3.2.1", "Tektronix AFG3022B", True),
        # Replies of the lab, 28 Dec 2026 (serial numbers changed).
        ("LSCI,MODEL350,LSA0000/#######,1.7\r\n", "Lakeshore 350", True),
        ("LSCI,MODEL340,123456,111196\r\n", "Lakeshore 340", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234567,C20   Jun 30 2000 17:54:44/A02  /H/H\n",
         "Keithley 2400", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D04  /700x \n", "Keithley 6221", True),
        ("KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1234567,A14/700x \n", "Keithley 6517B", True),
        ("Agilent Technologies,E4980A,MY12345678,A.06.15\n", "Keysight E4980A", True),
        ("ALPHA Analyzer, Novocontrol Technologies, 6.25_200_40_284_ANB_16012009_G2\x00\r",
         "Novocontrol Alpha-AN", True),
        ("OOHM+9.99999E+9", "Keithley 197A", True),
        ("DCV+0.00123", "Keithley 197A", True),
        ("Agilent Technologies,34401A,MY9999,11-5-2", "Agilent Technologies 34401A", False),
    ],
)
def test_identify_instrument_and_idn_head(idn, expected_name, expected_known):
    name, is_known = scanner.identify_instrument(idn)
    assert name == expected_name
    assert is_known is expected_known


def test_idn_head_ignores_serial_number_fields():
    # Serial contains "34" and "2400" -- must NOT match Cryocon 34 or Keithley 2400
    tricky = "VendorX,Model999,SN342400350,FW1.0"
    head = scanner._idn_head(tricky)
    assert "342400350" not in head
    name, is_known = scanner.identify_instrument(tricky)
    assert is_known is False
    assert name == "VendorX Model999"


def test_known_instruments_matches_main_v2():
    """Verify KNOWN_INSTRUMENTS catalog stays aligned with pica/main_v2.py."""
    main_v2_path = os.path.join(REPO_ROOT, "pica", "main_v2.py")
    with open(main_v2_path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=main_v2_path)
    v2_known = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "KNOWN_INSTRUMENTS":
                    v2_known = ast.literal_eval(node.value)
                    break
    assert v2_known is not None
    assert scanner.KNOWN_INSTRUMENTS == v2_known


# ---------------------------------------------- protected address persistence

def test_protected_addresses_load_save_schema(tmp_path):
    cfg = tmp_path / "launcher_protected_gpib.json"
    assert scanner.load_protected_addresses(str(cfg)) == set()

    ok = scanner.save_protected_addresses({20, 5, 5, 99, -1}, path=str(cfg))
    assert ok is True

    with open(cfg, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    assert "_comment" in data
    assert data["skip_addresses"] == [5, 20]
    assert scanner.load_protected_addresses(str(cfg)) == {5, 20}

    # Corrupt file returns empty set and never raises
    cfg.write_text("{not valid json", encoding="utf-8")
    assert scanner.load_protected_addresses(str(cfg)) == set()


def test_protected_addresses_union_local_and_legacy(tmp_path, monkeypatch):
    local_cfg = tmp_path / "local_data" / "launcher_protected_gpib.json"
    legacy_cfg = tmp_path / "launcher_protected_gpib.json"
    local_cfg.parent.mkdir(parents=True)
    local_cfg.write_text(json.dumps({"skip_addresses": [10]}), encoding="utf-8")
    legacy_cfg.write_text(json.dumps({"skip_addresses": [20]}), encoding="utf-8")

    monkeypatch.setattr(scanner, "PROTECTED_ADDRESS_FILE", str(local_cfg))
    monkeypatch.setattr(scanner, "LEGACY_PROTECTED_ADDRESS_FILE", str(legacy_cfg))

    assert scanner.load_protected_addresses() == {10, 20}

    # Saving without explicit path updates both files even if legacy did not exist yet
    legacy_cfg.unlink()
    assert scanner.save_protected_addresses({10, 15, "bad", None, 42}) is True
    assert json.loads(local_cfg.read_text(encoding="utf-8"))["skip_addresses"] == [10, 15]
    assert json.loads(legacy_cfg.read_text(encoding="utf-8"))["skip_addresses"] == [10, 15]
    # Non-iterable input never raises
    assert scanner.save_protected_addresses(12345) is False
    # No leftover temp files
    assert not list(local_cfg.parent.glob(".tmp_protected_*"))
    assert not list(legacy_cfg.parent.glob(".tmp_protected_*"))


def test_protected_file_path_matches_main_v2():
    """Verify LEGACY_PROTECTED_ADDRESS_FILE matches main_v2.py's location."""
    assert os.path.basename(scanner.LEGACY_PROTECTED_ADDRESS_FILE) == "launcher_protected_gpib.json"
    assert os.path.dirname(scanner.LEGACY_PROTECTED_ADDRESS_FILE) == os.path.join(REPO_ROOT, "pica")
    assert os.path.dirname(scanner.PROTECTED_ADDRESS_FILE) == os.path.join(REPO_ROOT, "pica", "local_data")


# ----------------------------------------- scan engine, skipping & streaming

def test_scan_skips_protected_asrl_and_secondary_and_streams_queue(tmp_path):
    prot_file = tmp_path / "launcher_protected_gpib.json"
    scanner.save_protected_addresses({10}, path=str(prot_file))

    ls350 = FakeInstrument(
        "LSCI,MODEL350,LSA1234,1.5",
        extra={"KRDG? A": "295.42"},
    )
    ls350_sec = FakeInstrument("LSCI,MODEL350,LSA1234,1.5")
    alpha = FakeInstrument("NOVOCONTROL,ALPHA-A,123,4.0")
    k2400 = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    silent = FakeInstrument(None, raise_on_idn=True)
    serial_dev = FakeInstrument("UPS,BAD,0,0")
    unknown_dev = FakeInstrument("Acme Labs,FluxMeter 9000,SN007,1.2")

    rm = FakeResourceManager({
        "GPIB1::12::INSTR": ls350,
        "GPIB1::12::5::INSTR": ls350_sec,
        "GPIB0::10::INSTR": alpha,
        "GPIB1::24::INSTR": k2400,
        "GPIB1::7::INSTR": silent,
        "ASRL3::INSTR": serial_dev,
        "USB0::0x1234::0x5678::SN007::INSTR": unknown_dev,
    })

    event_q = queue.Queue()
    result = scanner.scan_instruments(
        gauge=False,
        progress=event_q.put,
        skip_secondary=True,
        skip_asrl=True,
        timeout_ms=900,
        needed=["l350", "k2182"],
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )

    # Protected, ASRL, and secondary GPIB must NEVER be opened
    assert "GPIB0::10::INSTR" not in rm.opened
    assert "ASRL3::INSTR" not in rm.opened
    assert "GPIB1::12::5::INSTR" not in rm.opened
    assert rm.closed is True

    # Open instruments are closed cleanly; verify recorded timeout values directly.
    for inst in (k2400, silent, unknown_dev):
        assert inst.closed is True
        assert inst.timeouts == [900]
    assert ls350.closed is True
    assert ls350.timeouts == [900, scanner.TEMP_TIMEOUT_MS]
    assert ls350.queries == ["*IDN?", "KRDG? A", "RDGST? A"]

    # Counts & results
    assert result["error"] is None
    assert result["secondary_skipped"] == 1
    assert result["asrl_skipped"] == 1
    assert result["protected_skipped"] == 1
    assert result["detected"]["Lakeshore 350"] == "GPIB1::12::INSTR"
    assert result["detected"]["Keithley 2400"] == "GPIB1::24::INSTR"
    assert result["unknown"] == {"Acme Labs FluxMeter 9000": "USB0::0x1234::0x5678::SN007::INSTR"}
    assert result["idns"]["GPIB1::7::INSTR"] is None
    assert result["elapsed_s"] is not None and result["elapsed_s"] >= 0
    assert result["probe_s"]["GPIB1::7::INSTR"] >= 0
    assert result["temperature"] == pytest.approx(295.42)
    assert result["temp_units"] == "K"
    assert "Lakeshore 350" in result["temp_source"]

    # Check queue event ordering and clean [no reply] reporting
    events = []
    while not event_q.empty():
        events.append(event_q.get_nowait())

    assert events[0]["type"] == "start"
    assert events[0]["total"] == 6
    assert events[0]["secondary_skipped"] == 1

    row_events = [e for e in events if e["type"] == "row"]
    assert len(row_events) == 6
    assert [e["index"] for e in row_events] == [1, 2, 3, 4, 5, 6]

    by_res = {e["resource"]: e for e in row_events}
    assert by_res["GPIB1::7::INSTR"]["status"] == "no_reply"
    assert by_res["GPIB1::7::INSTR"]["reply"] == "[no reply]"
    assert by_res["GPIB1::7::INSTR"]["elapsed_ms"] is not None
    assert by_res["GPIB1::12::INSTR"]["is_needed"] is True
    assert by_res["GPIB1::24::INSTR"]["is_needed"] is False
    assert by_res["GPIB0::10::INSTR"]["status"] == "skipped"
    assert "protected" in by_res["GPIB0::10::INSTR"]["reply"].lower()
    assert by_res["ASRL3::INSTR"]["status"] == "skipped"
    assert "serial" in by_res["ASRL3::INSTR"]["reply"].lower()

    assert events[-2]["type"] == "tp_pending"
    assert events[-1]["type"] == "done"
    assert events[-1]["result"] is result


def test_scan_pressure_gauge_and_cryocon_fallback(tmp_path):
    prot_file = tmp_path / "empty.json"
    cryocon = FakeInstrument(
        "Cryocon,34,204683,3.18A",
        extra={"INPUT? A": "77.3", "INPUT A:UNITS?": "K"},
    )
    tpg = FakeInstrument(None, raise_on_idn=True)
    rm = FakeResourceManager({
        "GPIB1::23::INSTR": cryocon,
        "ASRL3::INSTR": tpg,
    })

    result = scanner.scan_instruments(
        gauge={"resource": "ASRL3::INSTR", "baud": 9600},
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )

    # Pressure gauge must never be sent *IDN?
    assert "*IDN?" not in tpg.queries
    assert tpg.writes == ["UNI", "PR1"]
    assert result["pressure"] == pytest.approx(1.25e-5)
    assert result["pressure_units"] == "mbar"
    assert result["temperature"] == pytest.approx(77.3)
    assert result["temp_units"] == "K"
    assert cryocon.closed is True
    assert tpg.closed is True


def test_scan_include_secondary_when_disabled(tmp_path):
    prot_file = tmp_path / "empty.json"
    ls350 = FakeInstrument("LSCI,MODEL350,LSA1234,1.5")
    ls350_sec = FakeInstrument("LSCI,MODEL350,LSA1234,1.5")
    rm = FakeResourceManager({
        "GPIB1::12::INSTR": ls350,
        "GPIB1::12::2::INSTR": ls350_sec,
    })

    result = scanner.scan_instruments(
        skip_secondary=False,
        gauge=False,
        read_tp=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert result["secondary_skipped"] == 0
    assert len(result["resources"]) == 2
    assert "GPIB1::12::2::INSTR" in rm.opened


def test_scan_survives_progress_callback_errors_and_rm_errors(tmp_path):
    prot_file = tmp_path / "empty.json"
    k2400 = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    rm = FakeResourceManager({"GPIB1::24::INSTR": k2400})

    def bad_cb(_event):
        raise RuntimeError("boom in UI callback")

    res = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        progress=bad_cb,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert res["detected"]["Keithley 2400"] == "GPIB1::24::INSTR"
    assert k2400.closed is True

    def broken_rm():
        raise OSError("NI-VISA not installed")

    events = []
    res_err = scanner.scan_instruments(
        gauge=False,
        progress=events.append,
        protected_path=str(prot_file),
        rm_factory=broken_rm,
    )
    assert "VISA backend error" in res_err["error"]
    assert events[-1]["type"] == "done"


# --------------------------------------------------------------- CLI & export

def test_cli_args_and_needed_aliases():
    args = scanner.parse_cli_args([
        "--needed", "l340, Keithley 6517B",
        "--needed", "cryocon 34, l340",
        "--title", "CCR Rack Check",
        "--no-autostart",
        "--include-secondary",
        "--timeout", "1200",
    ])
    assert args.needed == ["Lakeshore 340", "Keithley 6517B", "Cryocon 34"]
    assert args.title == "CCR Rack Check"
    assert args.no_autostart is True
    assert args.include_secondary is True
    assert args.include_asrl is False
    assert args.timeout == 1200

    default_args = scanner.parse_cli_args([])
    assert default_args.needed == []
    assert default_args.no_autostart is False
    assert default_args.include_secondary is False
    assert default_args.timeout == scanner.IDN_TIMEOUT_MS


def test_export_and_format_helpers(tmp_path):
    prot_file = tmp_path / "empty.json"
    k2400 = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    rm = FakeResourceManager({"GPIB1::24::INSTR": k2400})
    result = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        needed=["k2400"],
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )

    table = scanner.format_scan_table(result)
    assert "GPIB1::24::INSTR" in table
    assert "Keithley 2400" in table
    assert table.isascii()

    json_path = tmp_path / "scan.json"
    csv_path = tmp_path / "scan.csv"
    scanner.export_scan_json(result, str(json_path))
    scanner.export_scan_csv(result, str(csv_path))

    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["detected"]["Keithley 2400"] == "GPIB1::24::INSTR"
    assert json_path.read_text(encoding="utf-8").isascii()

    rows = list(csv.reader(open(csv_path, "r", encoding="utf-8", newline="")))
    assert rows[0] == ["Resource", "Instrument", "Status", "Reply", "Elapsed_ms", "Needed"]
    assert rows[1][0] == "GPIB1::24::INSTR"
    assert rows[1][1] == "Keithley 2400"
    assert rows[1][5] == "yes"


def test_skip_asrl_false_still_protects_direct_unnormalized_gauge(tmp_path):
    prot_file = tmp_path / "empty.json"
    tpg = FakeInstrument(None, raise_on_idn=True)
    rm = FakeResourceManager({"ASRL3::INSTR": tpg})

    # Pass unnormalized "COM3" directly while skip_asrl=False
    result = scanner.scan_instruments(
        gauge={"resource": "COM3", "baud": 9600},
        skip_asrl=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert "*IDN?" not in tpg.queries
    assert tpg.writes == ["UNI", "PR1"]
    assert result["pressure"] == pytest.approx(1.25e-5)
    assert tpg.closed is True


def test_intfc_backplane_and_pxi_skipped(tmp_path):
    prot_file = tmp_path / "empty.json"
    rm = FakeResourceManager({
        "GPIB0::INTFC": FakeInstrument("NO"),
        "PXI0::CHASSIS1::BACKPLANE": FakeInstrument("NO"),
        "PXI0::1::INSTR": FakeInstrument("NO"),
    })
    result = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert rm.opened == []
    assert len(result["skipped"]) == 3


def test_gauge_helpers_tcpip_status_codes_and_nak():
    assert scanner.normalise_gauge_resource("192.168.1.50") == "TCPIP0::192.168.1.50::8000::SOCKET"
    assert scanner.normalise_gauge_resource("192.168.1.50:9000") == "TCPIP0::192.168.1.50::9000::SOCKET"
    assert scanner.normalise_gauge_resource("com3") == "ASRL3::INSTR"
    assert scanner.normalise_gauge_resource("") == ""

    for mode, expected_err in (
        ("underrange", "Underrange"),
        ("no_sensor", "No sensor"),
        ("nak", "rejected 'PR1'"),
    ):
        inst = FakeInstrument(None, gauge_mode=mode)
        rm = FakeResourceManager({"ASRL3::INSTR": inst})
        reading = scanner.read_pressure_gauge(rm, {"resource": "ASRL3::INSTR", "baud": 9600})
        assert reading["pressure"] is None
        assert expected_err in reading["error"]
        assert inst.closed is True


def test_non_ascii_reply_sanitized_in_exports(tmp_path):
    prot_file = tmp_path / "empty.json"
    inst = FakeInstrument("LabCo,Meter\u2014X,SN\u00b71,v1\u03a9")
    rm = FakeResourceManager({"USB0::1::INSTR": inst})
    res = scanner.scan_instruments(
        gauge=False, read_tp=False, protected_path=str(prot_file), rm_factory=lambda: rm
    )
    assert scanner.format_scan_table(res).isascii()
    jp = tmp_path / "u.json"
    cp = tmp_path / "u.csv"
    scanner.export_scan_json(res, str(jp))
    scanner.export_scan_csv(res, str(cp))
    assert jp.read_text(encoding="utf-8").isascii()
    assert cp.read_text(encoding="utf-8").isascii()


def test_cancel_event_stops_scan_cleanly(tmp_path):
    import threading

    prot_file = tmp_path / "empty.json"
    cancel = threading.Event()
    first = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    second = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2182,222,C02")
    rm = FakeResourceManager({
        "GPIB1::24::INSTR": first,
        "GPIB1::7::INSTR": second,
    })

    def cb(ev):
        if ev.get("type") == "row":
            cancel.set()

    events = []
    res = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        progress=lambda ev: (events.append(ev), cb(ev)),
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
        cancel_event=cancel,
    )
    assert res["cancelled"] is True
    assert "GPIB1::24::INSTR" in rm.opened
    assert "GPIB1::7::INSTR" not in rm.opened
    assert rm.closed is True
    assert events[-1]["type"] == "done"


def test_pyvisa_unavailable_emits_done(monkeypatch):
    monkeypatch.setattr(scanner, "PYVISA_AVAILABLE", False)
    events = []
    res = scanner.scan_instruments(gauge=False, progress=events.append)
    assert res["available"] is False
    assert "PyVISA" in res["error"]
    assert events[-1]["type"] == "done"


def test_temperature_priority_fallback_and_cryocon_units(tmp_path):
    prot_file = tmp_path / "empty.json"
    # Failed 350 falls back to 340
    ls350_bad = FakeInstrument("LSCI,MODEL350,LSA1,1.5")  # no KRDG? A reply -> raises
    ls340_ok = FakeInstrument("LSCI,MODEL 340,340A,1.0", extra={"KRDG? A": "123.4"})
    cryo_ok = FakeInstrument(
        "Cryocon,34,111,3.18A",
        extra={"INPUT? A": "22.5", "INPUT A:UNITS?": "C"},
    )
    rm1 = FakeResourceManager({
        "GPIB1::12::INSTR": ls350_bad,
        "GPIB1::19::INSTR": ls340_ok,
        "GPIB1::23::INSTR": cryo_ok,
    })
    res1 = scanner.scan_instruments(
        gauge=False, protected_path=str(prot_file), rm_factory=lambda: rm1
    )
    assert res1["temperature"] == pytest.approx(123.4)
    assert "Lakeshore 340" in res1["temp_source"]

    # Cryocon with Celsius units when no Lakeshore succeeds
    rm2 = FakeResourceManager({"GPIB1::23::INSTR": cryo_ok})
    res2 = scanner.scan_instruments(
        gauge=False, protected_path=str(prot_file), rm_factory=lambda: rm2
    )
    assert res2["temperature"] == pytest.approx(22.5)
    assert res2["temp_units"] == "C"


def test_primary_gpib_beats_secondary_when_skip_secondary_false(tmp_path):
    prot_file = tmp_path / "empty.json"
    sec = FakeInstrument("LSCI,MODEL350,LSA1,1.5")
    pri = FakeInstrument("LSCI,MODEL350,LSA1,1.5", extra={"KRDG? A": "300.0"})
    rm = FakeResourceManager({
        "GPIB1::12::5::INSTR": sec,
        "GPIB1::12::INSTR": pri,
    })
    res = scanner.scan_instruments(
        skip_secondary=False,
        gauge=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert res["detected"]["Lakeshore 350"] == "GPIB1::12::INSTR"
    assert res["temperature"] == pytest.approx(300.0)


def test_cli_timeout_clamping():
    assert scanner.parse_cli_args(["--timeout", "5"]).timeout == 100
    assert scanner.parse_cli_args(["--timeout", "99999"]).timeout == 30000
    # Unknown launcher flags are ignored gracefully
    args = scanner.parse_cli_args(["--unknown-flag", "xyz", "--no-autostart"])
    assert args.no_autostart is True


def test_resolve_main_argv_preserves_needed_in_run_script_process(monkeypatch):
    class FakeProc:
        name = "Process-1"

    monkeypatch.setattr(scanner.multiprocessing, "current_process", lambda: FakeProc())
    # Spawned via run_script_process: sys.argv[0] is this script -> keep sys.argv
    monkeypatch.setattr(
        scanner.sys,
        "argv",
        [scanner.__file__, "--needed", "ls350,k6221"],
    )
    assert scanner._resolve_main_argv(None) is None
    parsed = scanner.parse_cli_args(scanner._resolve_main_argv(None))
    assert parsed.needed == ["Lakeshore 350", "Keithley 6221"]

    # Legacy Process(target=main) where sys.argv[0] is parent script -> clear argv
    monkeypatch.setattr(scanner.sys, "argv", ["run_pica.py", "--advanced"])
    assert scanner._resolve_main_argv(None) == []


# ------------------------------------------- H2/H3/H4/M1-M5/Low regression tests

def test_alpha_an_gpib10_uses_eoi_framing_and_strips_nul(tmp_path):
    """H3: GPIB 10 (Alpha-AN) gets EOI-only framing and trailing NUL bytes stripped."""
    prot_file = tmp_path / "empty.json"
    alpha = FakeInstrument(
        "ALPHA Analyzer, Novocontrol Technologies, 6.25_200_40\x00"
    )
    alpha.send_end = False
    rm = FakeResourceManager({"GPIB0::10::INSTR": alpha})
    res = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert alpha.read_termination == ""
    assert alpha.write_termination == ""
    assert alpha.send_end is True
    assert res["detected"]["Novocontrol Alpha-AN"] == "GPIB0::10::INSTR"
    assert "\x00" not in res["idns"]["GPIB0::10::INSTR"]


def test_mid_scan_protect_blocks_unopened_address(tmp_path):
    """H4: Protecting an address mid-scan stops it from being opened."""
    prot_file = tmp_path / "empty.json"
    live_prot = set()
    first = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    second = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2182,222,C02")
    rm = FakeResourceManager({
        "GPIB1::24::INSTR": first,
        "GPIB1::7::INSTR": second,
    })

    def on_progress(ev):
        if ev.get("type") == "row" and ev.get("resource") == "GPIB1::24::INSTR":
            live_prot.add(7)

    res = scanner.scan_instruments(
        gauge=False,
        read_tp=False,
        progress=on_progress,
        protected_path=str(prot_file),
        protected_provider=lambda: set(live_prot),
        rm_factory=lambda: rm,
    )
    assert "GPIB1::24::INSTR" in rm.opened
    assert "GPIB1::7::INSTR" not in rm.opened
    assert "GPIB1::7::INSTR" in res["skipped"]
    assert res["protected_skipped"] == 1


def test_session_only_unprotect_overrides_disk_protected(tmp_path):
    """Low: session-only unprotect actually probes the address."""
    prot_file = tmp_path / "protected.json"
    scanner.save_protected_addresses({24}, path=str(prot_file))
    k2400 = FakeInstrument("KEITHLEY INSTRUMENTS INC.,MODEL 2400,111,C32")
    rm = FakeResourceManager({"GPIB1::24::INSTR": k2400})
    res = scanner.scan_instruments(
        unprotected_addresses={24},
        gauge=False,
        read_tp=False,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert "GPIB1::24::INSTR" in rm.opened
    assert res["detected"]["Keithley 2400"] == "GPIB1::24::INSTR"


def test_lakeshore_zero_or_faulted_rdgst_rejected(tmp_path):
    """M3: 0.00 K or non-zero RDGST? A must not report a valid temperature."""
    prot_file = tmp_path / "empty.json"
    ls_zero = FakeInstrument(
        "LSCI,MODEL350,LSA1,1.5",
        extra={"KRDG? A": "+0.00000E+0", "RDGST? A": "0"},
    )
    rm1 = FakeResourceManager({"GPIB1::12::INSTR": ls_zero})
    r1 = scanner.scan_instruments(
        gauge=False, protected_path=str(prot_file), rm_factory=lambda: rm1
    )
    assert r1["temperature"] is None

    ls_fault = FakeInstrument(
        "LSCI,MODEL350,LSA1,1.5",
        extra={"KRDG? A": "295.0", "RDGST? A": "16"},
    )
    rm2 = FakeResourceManager({"GPIB1::12::INSTR": ls_fault})
    r2 = scanner.scan_instruments(
        gauge=False, protected_path=str(prot_file), rm_factory=lambda: rm2
    )
    assert r2["temperature"] is None


def test_non_timeout_errors_surface_brief_reason_and_non_ascii_raw_fallback(tmp_path):
    """M4: Non-timeout VISA errors show concise code; UnicodeDecodeError falls back to read_raw."""
    prot_file = tmp_path / "empty.json"

    class NonAsciiInstrument(FakeInstrument):
        def query(self, cmd):
            self.queries.append(cmd)
            raise UnicodeDecodeError("ascii", b"Lab\xff,Meter\xb0", 3, 4, "ordinal not in range")

        def write(self, cmd):
            self.writes.append(cmd)

        def read_raw(self):
            return b"LabCo,Meter\xb0X,SN1,v1\r\n"

    class NcicInstrument(FakeInstrument):
        def query(self, cmd):
            raise IOError("VI_ERROR_NCIC (-1073807264): Not controller in charge")

    rm = FakeResourceManager({
        "GPIB1::14::INSTR": NonAsciiInstrument(None),
        "GPIB1::15::INSTR": NcicInstrument(None),
    })
    res = scanner.scan_instruments(
        gauge=False, read_tp=False, protected_path=str(prot_file), rm_factory=lambda: rm
    )
    by_res = {r["resource"]: r for r in res["rows"]}
    assert by_res["GPIB1::14::INSTR"]["status"] == "new"
    assert "LabCo" in by_res["GPIB1::14::INSTR"]["reply"]
    assert by_res["GPIB1::15::INSTR"]["status"] == "no_reply"
    assert "VI_ERROR_NCIC" in by_res["GPIB1::15::INSTR"]["reply"]


def test_autoloaded_asrl_gauge_skipped_when_skip_asrl_true(tmp_path, monkeypatch):
    """M5: Auto-loaded serial TPG 361 is NOT opened when skip_asrl=True."""
    prot_file = tmp_path / "empty.json"
    gauge_cfg = tmp_path / "launcher_pressure_gauge.json"
    gauge_cfg.write_text(json.dumps({"resource": "ASRL3::INSTR", "baud": 9600}), encoding="utf-8")
    monkeypatch.setattr(scanner, "PRESSURE_GAUGE_FILE", str(gauge_cfg))
    monkeypatch.setattr(scanner, "LEGACY_PRESSURE_GAUGE_FILE", str(gauge_cfg))

    tpg = FakeInstrument(None, raise_on_idn=True)
    rm = FakeResourceManager({"ASRL3::INSTR": tpg})
    res = scanner.scan_instruments(
        skip_asrl=True,
        protected_path=str(prot_file),
        rm_factory=lambda: rm,
    )
    assert "ASRL3::INSTR" not in rm.opened
    assert res["pressure"] is None
    assert "Skip ASRL" in (res["pressure_error"] or "")


def test_duplicate_unknown_instruments_do_not_collapse(tmp_path):
    """Low: Two unknown instruments with identical short names both stay in result['unknown']."""
    prot_file = tmp_path / "empty.json"
    rm = FakeResourceManager({
        "USB0::1::INSTR": FakeInstrument("Acme,Flux,SN1,1.0"),
        "USB0::2::INSTR": FakeInstrument("Acme,Flux,SN2,1.0"),
    })
    res = scanner.scan_instruments(
        gauge=False, read_tp=False, protected_path=str(prot_file), rm_factory=lambda: rm
    )
    assert len(res["unknown"]) == 2


def test_find_window_icon_resolves_real_pica_icon():
    """Low: Window icon resolves to pica/assets/LOGO/PICA_LOGO_ICON.ico."""
    icon = scanner._find_window_icon()
    assert icon is not None
    assert os.path.isfile(icon)
    assert os.path.basename(icon).startswith("PICA_LOGO")


def test_cli_measurement_active_flag():
    """H2: --measurement-active flag parses cleanly."""
    args = scanner.parse_cli_args(["--measurement-active"])
    assert args.measurement_active is True
    assert scanner.parse_cli_args([]).measurement_active is False


def test_gui_toggle_protected_merges_concurrent_edits_and_process_queue_survives_error(
    tmp_path, monkeypatch
):
    """M1 & M2: Concurrent protected file edits merge cleanly; _process_queue reschedules on error."""
    import threading
    from unittest.mock import MagicMock

    local_cfg = tmp_path / "local_data" / "launcher_protected_gpib.json"
    legacy_cfg = tmp_path / "launcher_protected_gpib.json"
    monkeypatch.setattr(scanner, "PROTECTED_ADDRESS_FILE", str(local_cfg))
    monkeypatch.setattr(scanner, "LEGACY_PROTECTED_ADDRESS_FILE", str(legacy_cfg))

    app = scanner.VISAInstrumentScannerGUI.__new__(scanner.VISAInstrumentScannerGUI)
    app._protected_lock = threading.Lock()
    app._session_protected_add = set()
    app._session_protected_remove = set()
    app._protected = set()
    app._protected_refill = None
    app._refresh_protected_badge = MagicMock()
    app._set_progress = MagicMock()

    # Another window writes {10} to disk after this window started with empty set
    assert scanner.save_protected_addresses({10}) is True
    # This window protects 20 -> disk must contain BOTH {10, 20}
    assert app._toggle_protected(20, True) is True
    assert scanner.load_protected_addresses() == {10, 20}
    assert app._protected == {10, 20}

    # M2: _process_queue must still reschedule via root.after even if _handle_scan_event raises
    app._closing = False
    app.root = MagicMock()
    app.root.winfo_exists.return_value = True
    app.event_queue = queue.Queue()
    app.event_queue.put({"type": "row"})
    app._handle_scan_event = MagicMock(side_effect=ValueError("bad row"))
    app._process_queue()
    app.root.after.assert_called_once_with(50, app._process_queue)


def test_ccr_identify_workers_never_close_shared_resource_manager():
    """H1: No CCR module calls probe.rm.close() on the shared PyVISA singleton."""
    import glob

    ccr_files = glob.glob(os.path.join(REPO_ROOT, "pica", "**", "*CCR*.py"), recursive=True)
    assert len(ccr_files) == 18
    for path in ccr_files:
        tree = ast.parse(open(path, "r", encoding="utf-8").read(), filename=path)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "close"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "rm"
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id == "probe"
            ):
                raise AssertionError(f"H1 regression: probe.rm.close() in {path}:{node.lineno}")


def test_all_pyvisa_measurement_modules_have_visa_scanner_button():
    """Every PyVISA measurement GUI with a GPIB scanner button also has the VISA scanner button
    and flags all active run/stabilizing/polling/live-output/busy/experiment_state states."""
    import glob
    from types import SimpleNamespace

    pica_dir = os.path.join(REPO_ROOT, "pica")
    files = sorted(
        glob.glob(os.path.join(pica_dir, "**", "*_GUI.py"), recursive=True)
        + glob.glob(os.path.join(pica_dir, "lakeshore", "*_advanced.py"))
    )
    checked = 0
    non_ccr_checked = 0
    for path in files:
        rel = os.path.relpath(path, REPO_ROOT).replace("\\", "/")
        if rel.startswith(("pica/utils/", "pica/PPMS/", "pica/staging/")):
            continue
        txt = open(path, "r", encoding="utf-8").read()
        if "GPIB_Instrument_Scanner_GUI" not in txt:
            continue
        checked += 1
        assert "def launch_visa_scanner(" in txt, f"Missing launch_visa_scanner in {rel}"
        assert "btn_visa_scanner" in txt, f"Missing btn_visa_scanner in {rel}"
        assert "VISA_Instrument_Scanner_GUI.py" in txt, f"Missing scanner target in {rel}"
        if "CCR" not in os.path.basename(path):
            non_ccr_checked += 1
            tree = ast.parse(txt, filename=path)
            helper_node = next(
                (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_is_visa_measurement_active"),
                None,
            )
            if helper_node is not None:
                ns = {}
                exec(compile(ast.Module(body=[helper_node], type_ignores=[]), path, "exec"), ns)
                fn = ns["_is_visa_measurement_active"]
                assert fn(SimpleNamespace()) is False, rel
                assert fn(SimpleNamespace(experiment_state="idle")) is False, rel
                for flag in (
                    "is_running", "running", "is_stabilizing", "_stopping",
                    "polling_active", "output_live", "busy",
                    "is_calibrating", "is_monitoring",
                ):
                    assert fn(SimpleNamespace(**{flag: True})) is True, (rel, flag)
                for st in ("stabilizing", "ramping_setup", "ramping"):
                    assert fn(SimpleNamespace(experiment_state=st)) is True, (rel, st)
            else:
                # Memristor class-method variant checks all active flags inline
                for token in ("is_stabilizing", "polling_active", "output_live", "experiment_state"):
                    assert token in txt, (rel, token)
    assert checked >= 119 and non_ccr_checked >= 101


def test_mid_scan_protect_blocks_tp_reopen_of_lakeshore_and_cryocon(tmp_path):
    """M-A: Protecting a Lakeshore or Cryocon after its *IDN? row prevents T/P reopen."""
    prot_file = tmp_path / "empty.json"
    live_prot = set()
    ls350 = FakeInstrument(
        "LSCI,MODEL350,LSA1234,1.5",
        extra={"KRDG? A": "295.0", "RDGST? A": "0"},
    )
    cryo = FakeInstrument(
        "Cryocon,34,204683,3.18A",
        extra={"INPUT? A": "77.3", "INPUT A:UNITS?": "K"},
    )
    rm = FakeResourceManager({
        "GPIB1::12::INSTR": ls350,
        "GPIB1::23::INSTR": cryo,
    })

    def on_progress(ev):
        if ev.get("type") == "row" and ev.get("resource") == "GPIB1::12::INSTR":
            live_prot.add(12)
        if ev.get("type") == "row" and ev.get("resource") == "GPIB1::23::INSTR":
            live_prot.add(23)

    res = scanner.scan_instruments(
        gauge=False,
        read_tp=True,
        progress=on_progress,
        protected_path=str(prot_file),
        protected_provider=lambda: set(live_prot),
        rm_factory=lambda: rm,
    )
    assert rm.opened == ["GPIB1::12::INSTR", "GPIB1::23::INSTR"]
    assert res["temperature"] is None


def test_process_queue_survives_tclerror_when_window_still_exists():
    """M2: A display TclError on a live window must NOT stop the queue pump."""
    import tkinter as tk
    from unittest.mock import MagicMock

    app = scanner.VISAInstrumentScannerGUI.__new__(scanner.VISAInstrumentScannerGUI)
    app._closing = False
    app.root = MagicMock()
    app.root.winfo_exists.return_value = True
    app.event_queue = queue.Queue()
    app.event_queue.put({"type": "row"})
    app._handle_scan_event = MagicMock(side_effect=tk.TclError("bad item"))
    app._set_progress = MagicMock()
    app._process_queue()
    assert app._closing is False
    app.root.after.assert_called_once_with(50, app._process_queue)


def test_afg3022b_scan_does_not_close_shared_resource_manager():
    """Low (H1): Function_Gen_AFG3022B_GUI._scan_for_instruments must not call rm.close()."""
    path = os.path.join(REPO_ROOT, "pica", "tektronix", "Function_Gen_AFG3022B_GUI.py")
    tree = ast.parse(open(path, "r", encoding="utf-8").read(), filename=path)
    scan_fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_scan_for_instruments"
    )
    for node in ast.walk(scan_fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "close"
        ):
            raise AssertionError(f"AFG3022B scan still calls close() at line {node.lineno}")


def test_main_v2_launch_script_routes_visa_scanner_through_h2_guard():
    """H-B: launch_script('VISA Instrument Scanner') must guard active measurements."""
    from unittest import mock
    import pica.main_v2 as v2

    class _FakeProc:
        def __init__(self, alive=True, is_utility=False):
            self._alive = alive
            self.pica_is_utility = is_utility

        def is_alive(self):
            return self._alive

    app = object.__new__(v2.PICALauncherV2)
    app.launched_processes = [_FakeProc(alive=True, is_utility=False)]
    app._remember_launch = mock.MagicMock()
    fake_scanner = _FakeProc(alive=True, is_utility=True)

    # User declines -> scanner not launched
    with mock.patch.object(v2, "PYVISA_AVAILABLE", True), \
            mock.patch.object(v2.messagebox, "askyesno", return_value=False) as ask, \
            mock.patch.object(v2, "launch_visa_scanner", return_value=fake_scanner) as lvs:
        app.launch_script("VISA Instrument Scanner")
    ask.assert_called_once()
    lvs.assert_not_called()

    # User confirms -> launched with --measurement-active
    with mock.patch.object(v2, "PYVISA_AVAILABLE", True), \
            mock.patch.object(v2.messagebox, "askyesno", return_value=True) as ask, \
            mock.patch.object(v2, "launch_visa_scanner", return_value=fake_scanner) as lvs:
        app.launch_script("VISA Instrument Scanner")
    assert ask.call_count == 1
    lvs.assert_called_once_with(argv=["--measurement-active"])
    app._remember_launch.assert_called_once_with("VISA Instrument Scanner")


def test_real_modules_calibrating_monitoring_and_afg_output_live():
    """Verify real Frequency_Scan_AlphaAN_GUI (is_calibrating), Comms_SR830_GUI
    (is_monitoring), and Function_Gen_AFG3022B_GUI (output_live property)."""
    import pica.novocontrol.Frequency_Scan_AlphaAN_GUI as alpha_mod
    import pica.lockin.sr830.Comms_SR830_GUI as sr830_mod
    import pica.tektronix.Function_Gen_AFG3022B_GUI as afg_mod

    # Frequency_Scan_AlphaAN_GUI: is_calibrating=True -> busy
    alpha_stub = object.__new__(alpha_mod.AlphaAN_FreqScan_GUI)
    alpha_stub.is_running = False
    alpha_stub.is_calibrating = False
    assert alpha_mod._is_visa_measurement_active(alpha_stub) is False
    alpha_stub.is_calibrating = True
    assert alpha_mod._is_visa_measurement_active(alpha_stub) is True

    # Comms_SR830_GUI: is_monitoring=True -> busy
    sr_stub = object.__new__(sr830_mod.SR830CommsGUI)
    sr_stub.is_monitoring = False
    assert sr830_mod._is_visa_measurement_active(sr_stub) is False
    sr_stub.is_monitoring = True
    assert sr830_mod._is_visa_measurement_active(sr_stub) is True

    # Function_Gen_AFG3022B_GUI: connected + channel output ON -> output_live -> busy
    afg_stub = object.__new__(afg_mod.AFG3022BControlGUI)
    afg_stub.connected = False
    afg_stub.channel_state = {1: {"output": True}, 2: {"output": False}}
    assert afg_stub.output_live is False
    assert afg_mod._is_visa_measurement_active(afg_stub) is False
    afg_stub.connected = True
    assert afg_stub.output_live is True
    assert afg_mod._is_visa_measurement_active(afg_stub) is True
    afg_stub.channel_state = {1: {"output": False}, 2: {"output": False}}
    assert afg_stub.output_live is False
    assert afg_mod._is_visa_measurement_active(afg_stub) is False


def test_main_v1_launch_script_guards_visa_scanner_during_active_measurement():
    """Medium: legacy pica/main.py launch_script passes --measurement-active when busy."""
    from unittest import mock
    import pica.main as v1

    class _FakeProc:
        def __init__(self, alive=True, path=""):
            self._alive = alive
            self.pica_script_path = path

        def is_alive(self):
            return self._alive

    app = object.__new__(v1.PICALauncherApp)
    app.root = mock.MagicMock()
    app.log = mock.MagicMock()
    app._confirm_second_copy = lambda _p: True
    app.launched_processes = [
        _FakeProc(alive=True, path="F:/repo/pica/keithley/k2400/IV_K2400_GUI.py")
    ]

    # Decline -> Process never started
    with mock.patch.object(v1.messagebox, "askyesno", return_value=False) as ask, \
            mock.patch.object(v1, "Process") as proc_cls:
        app.launch_script(v1.VISA_SCANNER_PATH)
    ask.assert_called_once()
    proc_cls.assert_not_called()

    # Confirm -> Process started with --measurement-active
    fake_proc = _FakeProc(alive=True, path=v1.VISA_SCANNER_PATH)
    with mock.patch.object(v1.messagebox, "askyesno", return_value=True) as ask, \
            mock.patch.object(v1, "Process", return_value=fake_proc) as proc_cls, \
            mock.patch.object(v1, "_start_in_front", side_effect=lambda p: p):
        app.launch_script(v1.VISA_SCANNER_PATH)
    ask.assert_called_once()
    call_args = proc_cls.call_args.kwargs["args"]
    assert call_args[0] == os.path.abspath(v1.VISA_SCANNER_PATH)
    assert call_args[1] == ["--measurement-active"]


def test_header_buttons_never_clip_rescan_or_scanning():
    """Header buttons (especially Rescan / Scanning...) must keep full requested width
    at default (1120px) and minimum (900px) window widths."""
    if not scanner.TK_AVAILABLE:
        pytest.skip("tkinter unavailable")
    import tkinter as tk

    for width in (1120, 900):
        try:
            root = tk.Tk()
        except tk.TclError:
            pytest.skip("no Tk display available")
        try:
            app = scanner.VISAInstrumentScannerGUI(root, autostart=False)
            root.geometry(f"{width}x580+-3000+-3000")
            root.update()
            for rtxt, stxt in (("Rescan", "Stop"), ("Scanning...", "Stopping...")):
                app.rescan_btn.config(text=rtxt)
                app.stop_btn.config(text=stxt)
                root.update()
                btn_bar = app.rescan_btn.master
                for btn in btn_bar.winfo_children():
                    assert btn.winfo_width() >= btn.winfo_reqwidth(), (
                        f"width={width}: button {btn.cget('text')!r} clipped "
                        f"({btn.winfo_width()} < {btn.winfo_reqwidth()})"
                    )
        finally:
            try:
                app._on_close()
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass
