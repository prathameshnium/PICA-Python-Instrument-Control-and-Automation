"""Focused unit tests for Diagnostics_K6221_Compliance_GUI.py.

Verifies safety gating, probe sequence, error-queue draining, baseline
restore, JSON serialization (including front-panel error annotations),
output-ON safety abort, and that no output-enabling commands are ever sent.
Uses a mock VISA resource; no hardware or Tk window required.
"""

import importlib.util
import json
import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MODULE_PATH = os.path.join(
    PROJECT_ROOT,
    "pica",
    "keithley",
    "delta_mode",
    "Diagnostics_K6221_Compliance_GUI.py",
)

spec = importlib.util.spec_from_file_location("k6221_compliance_diag", MODULE_PATH)
diag = importlib.util.module_from_spec(spec)
sys.modules["k6221_compliance_diag"] = diag
spec.loader.exec_module(diag)


class MockK6221:
    """Simulated Keithley 6221 matching the Rev. C reference manual."""

    def __init__(
        self,
        *,
        initial_comp=12.5,
        initial_errors=None,
        accept_delt_prot=False,
        output_on=False,
        stuck_error_queue=False,
        nvpr=1,
        lpas=False,
        dfil=True,
        aver=False,
        reject_lpas=False,
        reject_dfil=False,
        reject_aver=False,
    ):
        self.idn = "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D03  /700x"
        self.comp_v = float(initial_comp)
        self.accept_delt_prot = accept_delt_prot
        self.output_on = output_on
        self.stuck_error_queue = stuck_error_queue
        self.nvpr = nvpr
        self.lpas = bool(lpas)
        self.dfil = bool(dfil)
        self.aver = bool(aver)
        self.reject_lpas = reject_lpas
        self.reject_dfil = reject_dfil
        self.reject_aver = reject_aver
        self._last_ser_reply = ""
        self.error_queue = list(initial_errors or [])
        self.commands = []
        self.closed = False

    def write(self, cmd):
        self.commands.append(("write", cmd))
        up = cmd.strip().upper()
        if up.startswith("SOUR:CURR:COMP "):
            self.comp_v = float(cmd.split()[1])
        elif up.startswith("SOUR:DELT:PROT "):
            if self.accept_delt_prot:
                self.comp_v = float(cmd.split()[1])
            else:
                self.error_queue.append('-113,"Undefined header"')
        elif up in ("OUTP OFF", "OUTP:STAT OFF"):
            self.output_on = False
        elif up == "SENS1:AVER:STAT ON":
            if self.reject_aver:
                self.error_queue.append('-113,"Undefined header"')
            else:
                self.aver = True
        elif up == "SENS1:AVER:STAT OFF":
            if self.reject_aver:
                self.error_queue.append('-113,"Undefined header"')
            else:
                self.aver = False
        elif up.startswith('SYST:COMM:SER:SEND "') and up.endswith('"'):
            payload = up[len('SYST:COMM:SER:SEND "'):-1].strip()
            if payload == ":SENS:VOLT:CHAN1:LPAS?":
                if self.reject_lpas:
                    self.error_queue.append('-113,"Undefined header"')
                    self._last_ser_reply = ""
                else:
                    self._last_ser_reply = "1" if self.lpas else "0"
            elif payload == ":SENS:VOLT:CHAN1:LPAS ON":
                if self.reject_lpas:
                    self.error_queue.append('-113,"Undefined header"')
                else:
                    self.lpas = True
            elif payload == ":SENS:VOLT:CHAN1:LPAS OFF":
                if self.reject_lpas:
                    self.error_queue.append('-113,"Undefined header"')
                else:
                    self.lpas = False
            elif payload == ":SENS:VOLT:CHAN1:DFIL?":
                if self.reject_dfil:
                    self.error_queue.append('-113,"Undefined header"')
                    self._last_ser_reply = ""
                else:
                    self._last_ser_reply = "1" if self.dfil else "0"
            elif payload == ":SENS:VOLT:CHAN1:DFIL ON":
                if self.reject_dfil:
                    self.error_queue.append('-113,"Undefined header"')
                else:
                    self.dfil = True
            elif payload == ":SENS:VOLT:CHAN1:DFIL OFF":
                if self.reject_dfil:
                    self.error_queue.append('-113,"Undefined header"')
                else:
                    self.dfil = False
            else:
                raise AssertionError(f"Unexpected serial passthrough payload: {payload!r}")
        else:
            raise AssertionError(f"Unexpected write command: {cmd!r}")

    def query(self, cmd):
        self.commands.append(("query", cmd))
        up = cmd.strip().upper()
        if up == "*IDN?":
            return self.idn
        if up in ("OUTP?", "OUTP:STAT?"):
            return "1" if self.output_on else "0"
        if up == "SOUR:CURR:COMP?":
            return f"{self.comp_v:.6E}"
        if up == "SOUR:DELT:ARM?":
            return "0"
        if up == "SOUR:DELT:CAB?":
            return "0"
        if up == "SOUR:DELT:NVPR?":
            return str(self.nvpr)
        if up == "SYST:COMM:SER:ENT?":
            reply = self._last_ser_reply
            self._last_ser_reply = ""
            return reply + "\n\n" if reply else "\n"     # as in the lab, 28 Dec 2026
        if up == "SENS1:AVER:STAT?":
            if self.reject_aver:
                self.error_queue.append('-113,"Undefined header"')
                return ""
            return "1" if self.aver else "0"
        if up == "SENS1:AVER:TCON?":
            return "MOV"
        if up == "SENS1:AVER:COUN?":
            return "10"
        if up == "SENS1:AVER:WIND?":
            return "1"
        if up == "SOUR:DELT:PROT?":
            if self.accept_delt_prot:
                return f"{self.comp_v:.6E}"
            self.error_queue.append('-113,"Undefined header"')
            return ""
        if up in (":SYST:ERR?", "SYST:ERR?"):
            if self.stuck_error_queue:
                return '-999,"Stuck error"'
            if self.error_queue:
                return self.error_queue.pop(0)
            return '0,"No error"'
        raise AssertionError(f"Unexpected query command: {cmd!r}")

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "cmd,is_query",
    [
        ("OUTP ON", False),
        ("OUTP 1", False),
        ("OUTPUT:STATE ON", False),
        ("INIT", False),
        ("INIT:IMM", False),
        ("SOUR:DELT:ARM", False),
        ("SOUR:SWE:ARM", False),
        ("SOUR:PDEL:ARM", False),
        ("SOUR:DCON:ARM", False),
        ("*RST", False),
        ("SOUR:CURR 1e-3", False),
        ("SOUR:DELT:HIGH 1e-3", False),
        ("SOUR:CURR:COMP 10; OUTP ON", False),
        ("SOUR:CURR:COMP 200", False),
        ("SOUR:CURR:COMP 0.01", False),
        ("SOUR:DELT:PROT -5", False),
        ("SOUR:DELT:PROT nan", False),
        ("CAL:PROT:SENS 1", False),
        ("INIT?", True),
        ("SOUR:CURR:COMP 10", True),
        # Filter / serial passthrough denylist checks
        ('SYST:COMM:SER:SEND "*RST"', False),
        ('SYST:COMM:SER:SEND ":SYST:PRES"', False),
        ('SYST:COMM:SER:SEND ":OUTP ON"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS ON; *RST"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN2:LPAS ON"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS 1"', False),
        ("SYST:COMM:SER:SEND :SENS:VOLT:CHAN1:LPAS?", False),
        ("SYST:COMM:SER:SEND", False),
        ("SENS1:AVER:COUN 100", False),
        ("SENS1:AVER:STAT 1", False),
    ],
)
def test_assert_safe_command_blocks_unsafe_commands(cmd, is_query):
    with pytest.raises(diag.UnsafeCommandError):
        diag.assert_safe_command(cmd, is_query=is_query)


@pytest.mark.parametrize(
    "cmd,is_query",
    [
        ("*IDN?", True),
        ("OUTP?", True),
        ("SOUR:CURR:COMP?", True),
        ("SOUR:DELT:PROT?", True),
        ("SOUR:DELT:ARM?", True),
        ("SOUR:DELT:CAB?", True),
        ("SOUR:DELT:NVPR?", True),
        ("SYST:COMM:SER:ENT?", True),
        ("SENS1:AVER:STAT?", True),
        ("SENS1:AVER:TCON?", True),
        ("SENS1:AVER:COUN?", True),
        ("SENS1:AVER:WIND?", True),
        (":SYST:ERR?", True),
        ("OUTP OFF", False),
        ("SOUR:CURR:COMP 10", False),
        ("SOUR:CURR:COMP 5.5", False),
        ("SOUR:DELT:PROT 7", False),
        ("SOUR:DELT:PROT 105", False),
        ("SENS1:AVER:STAT ON", False),
        ("SENS1:AVER:STAT OFF", False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS?"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS ON"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS OFF"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL?"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL ON"', False),
        ('SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL OFF"', False),
    ],
)
def test_assert_safe_command_allows_expected_commands(cmd, is_query):
    assert diag.assert_safe_command(cmd, is_query=is_query)


def test_validate_keithley_6221_idn():
    diag.validate_keithley_6221_idn("KEITHLEY INSTRUMENTS INC.,MODEL 6221,123,D03")
    with pytest.raises(RuntimeError):
        diag.validate_keithley_6221_idn("Lake Shore,Model 350,12345")


def test_full_probe_sequence_rejects_delt_prot_and_restores_comp():
    mock = MockK6221(
        initial_comp=12.5,
        initial_errors=['-102,"Syntax error"', '-110,"Command header error"'],
        accept_delt_prot=False,
    )
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(
        session,
        visa_address="GPIB0::12::INSTR",
        idn=mock.idn,
        mode="run_all",
    )

    report = runner.run_all()

    # Pre-existing errors were drained before step 1.
    assert report["pre_existing_errors_drained"] == [
        '-102,"Syntax error"',
        '-110,"Command header error"',
    ]
    assert report["aborted"] is False
    assert report["baseline_compliance_v"] == pytest.approx(12.5)
    assert report["restored_compliance_v"] == pytest.approx(12.5)
    assert mock.comp_v == pytest.approx(12.5)
    assert report["safety"]["output_kept_off"] is True

    # Summary reflects SOUR:DELT:PROT rejected and SOUR:CURR:COMP accepted.
    summary = report["summary"]
    assert summary["delt_prot_accepted"] is False
    assert summary["delt_prot_query_accepted"] is False
    assert summary["delt_prot_changed_comp"] is False
    assert summary["curr_comp_accepted"] is True
    assert summary["curr_comp_changed_comp"] is True
    assert summary["front_panel_errors_reported"] == 0

    # Verify exact step error attribution.
    by_id = {s["id"]: s for s in report["steps"]}
    assert by_id["write_delt_prot_10"]["syst_errors"] == ['-113,"Undefined header"']
    assert by_id["query_delt_prot"]["syst_errors"] == ['-113,"Undefined header"']
    assert by_id["write_curr_comp_5"]["comp_readback_v"] == pytest.approx(5.0)
    assert by_id["write_delt_prot_7"]["comp_readback_v"] == pytest.approx(5.0)
    assert by_id["write_delt_prot_7"]["syst_errors"] == ['-113,"Undefined header"']
    assert by_id["restore_comp"]["command"] == "SOUR:CURR:COMP 12.5"
    assert by_id["restore_comp"]["syst_errors"] == []

    # Verify NO output-enabling / arm / init / reset commands were ever sent.
    for kind, cmd in mock.commands:
        up = cmd.upper()
        assert "OUTP ON" not in up
        assert "INIT" not in up
        assert "*RST" not in up
        if kind == "write":
            assert "ARM" not in up


def test_probe_sequence_when_delt_prot_is_accepted():
    mock = MockK6221(initial_comp=10.0, accept_delt_prot=True)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    assert report["summary"]["delt_prot_accepted"] is True
    assert report["summary"]["delt_prot_query_accepted"] is True
    assert report["summary"]["delt_prot_changed_comp"] is True
    assert report["summary"]["curr_comp_accepted"] is True
    assert report["summary"]["curr_comp_changed_comp"] is True
    assert mock.comp_v == pytest.approx(10.0)


def test_json_serialization_with_front_panel_annotations():
    mock = MockK6221(initial_comp=10.0, accept_delt_prot=False)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(
        session,
        visa_address="GPIB0::12::INSTR",
        idn=mock.idn,
        mode="step_by_step",
    )
    report = runner.run_all()

    # Simulate user marking front-panel errors on two steps.
    for step in report["steps"]:
        if step["id"] == "write_delt_prot_10":
            step["front_panel_error"] = True
            step["front_panel_error_text"] = "Error -113: Undefined header"
        elif step["id"] == "write_curr_comp_5":
            step["front_panel_error"] = False
            step["front_panel_error_text"] = "No error shown"
        elif step["id"] == "write_delt_prot_7":
            step["front_panel_error"] = True
            step["front_panel_error_text"] = "Error -113 beep"

    report["summary"] = diag.compute_summary(report["steps"])
    payload = json.dumps(report, indent=2)
    parsed = json.loads(payload)

    assert parsed["summary"]["front_panel_errors_reported"] == 2
    by_id = {s["id"]: s for s in parsed["steps"]}
    assert by_id["write_delt_prot_10"]["front_panel_error"] is True
    assert by_id["write_delt_prot_10"]["front_panel_error_text"] == "Error -113: Undefined header"
    assert by_id["write_curr_comp_5"]["front_panel_error"] is False


def test_aborts_immediately_if_output_is_on():
    mock = MockK6221(initial_comp=10.0, output_on=True)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    assert report["aborted"] is True
    assert "ON" in report["abort_reason"]
    assert report["safety"]["output_kept_off"] is False
    # Zero writes should have been sent.
    writes = [cmd for kind, cmd in mock.commands if kind == "write"]
    assert writes == []


def test_drain_error_queue_is_bounded():
    mock = MockK6221(stuck_error_queue=True)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    errors = session.drain_error_queue(max_reads=5)
    assert len(errors) == 5


def test_step_by_step_pause_and_stop():
    mock = MockK6221(initial_comp=10.0)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)
    pauses = []

    def wait_next(record, idx, total):
        pauses.append((idx, record["id"]))
        return idx < 2  # stop after step 2 pause

    report = runner.run_all(wait_next=wait_next)
    assert report["aborted"] is True
    assert pauses == [(1, "output_check"), (2, "baseline_comp")]
    assert len(report["steps"]) == 2


def test_filter_probes_succeed_and_restore_non_default_baselines():
    mock = MockK6221(
        initial_comp=10.0,
        nvpr=1,
        lpas=True,
        dfil=False,
        aver=True,
    )
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    summary = report["summary"]
    assert summary["k2182_present"] is True
    assert summary["k2182_lpas_supported"] is True
    assert summary["k2182_lpas_restored"] is True
    assert summary["k2182_dfil_supported"] is True
    assert summary["k2182_dfil_restored"] is True
    assert summary["k6221_aver_supported"] is True
    assert summary["k6221_aver_restored"] is True

    # Baselines restored on simulated hardware.
    assert mock.lpas is True
    assert mock.dfil is False
    assert mock.aver is True
    assert report["filters"]["k2182_lpas_baseline"] is True
    assert report["filters"]["k2182_lpas_restored"] is True
    assert report["filters"]["k2182_dfil_baseline"] is False
    assert report["filters"]["k2182_dfil_restored"] is False
    assert report["filters"]["k6221_aver_baseline"] is True
    assert report["filters"]["k6221_aver_restored"] is True
    assert report["filters"]["k6221_aver_config"] == {
        "tcon": "MOV",
        "coun": "10",
        "wind": "1",
    }


def test_filter_probes_skip_2182_when_nvpr_is_zero():
    mock = MockK6221(initial_comp=10.0, nvpr=0, aver=False)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    summary = report["summary"]
    assert summary["k2182_present"] is False
    assert summary["k2182_lpas_supported"] is None
    assert summary["k2182_dfil_supported"] is None
    assert summary["k6221_aver_supported"] is True
    assert summary["k6221_aver_restored"] is True

    by_id = {s["id"]: s for s in report["steps"]}
    for sid in (
        "k2182_lpas_baseline",
        "k2182_lpas_on",
        "k2182_lpas_off",
        "k2182_lpas_restore",
        "k2182_dfil_baseline",
        "k2182_dfil_on",
        "k2182_dfil_off",
        "k2182_dfil_restore",
    ):
        assert by_id[sid]["status"] == "SKIPPED"
        assert "2182 not present" in by_id[sid]["reply"]

    # Confirm zero serial passthrough commands were emitted on the bus.
    assert not any("SYST:COMM:SER" in cmd.upper() for _k, cmd in mock.commands)


def test_filter_probes_report_unsupported_on_scpi_error():
    mock = MockK6221(
        initial_comp=10.0,
        nvpr=1,
        reject_lpas=True,
        reject_dfil=False,
        reject_aver=True,
    )
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    summary = report["summary"]
    assert summary["k2182_lpas_supported"] is False
    assert summary["k2182_dfil_supported"] is True
    assert summary["k6221_aver_supported"] is False


def test_filter_probes_reject_dfil_keeps_lpas_and_aver_supported():
    mock = MockK6221(
        initial_comp=10.0,
        nvpr=1,
        reject_lpas=False,
        reject_dfil=True,
        reject_aver=False,
    )
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    report = runner.run_all()
    summary = report["summary"]
    assert summary["k2182_lpas_supported"] is True
    assert summary["k2182_dfil_supported"] is False
    assert summary["k6221_aver_supported"] is True


def test_assert_safe_command_canonicalizes_ser_send():
    out = diag.assert_safe_command(
        'syst:comm:ser:send   ":sens:volt:chan1:lpas   on"', is_query=False
    )
    assert out == 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS ON"'


def test_filter_probes_skip_on_off_when_baseline_unknown():
    mock = MockK6221(initial_comp=10.0, nvpr=1, lpas=False, dfil=True, aver=False)
    orig_query = mock.query

    def empty_lpas_query(cmd):
        if cmd.upper() == "SYST:COMM:SER:ENT?" and mock._last_ser_reply in ("0", "1"):
            mock._last_ser_reply = ""
            return "\n"
        return orig_query(cmd)

    mock.query = empty_lpas_query
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)
    report = runner.run_all()

    by_id = {s["id"]: s for s in report["steps"]}
    for sid in ("k2182_lpas_on", "k2182_lpas_off", "k2182_dfil_on", "k2182_dfil_off"):
        assert by_id[sid]["status"] == "SKIPPED"
        assert by_id[sid]["command"] is None
        assert "Baseline state unknown" in by_id[sid]["reply"]
    # Confirm no LPAS/DFIL write payload was ever sent.
    assert not any(
        "LPAS ON" in cmd.upper() or "LPAS OFF" in cmd.upper()
        or "DFIL ON" in cmd.upper() or "DFIL OFF" in cmd.upper()
        for _k, cmd in mock.commands
    )


def test_run_all_restores_modified_filter_baseline_on_mid_run_abort():
    mock = MockK6221(initial_comp=10.0, nvpr=1, lpas=False, dfil=True, aver=False)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)

    def stop_after_lpas_on(record, _idx, _total):
        return record["id"] != "k2182_lpas_on"

    report = runner.run_all(wait_next=stop_after_lpas_on)
    assert report["aborted"] is True
    assert mock.lpas is False  # auto-restored from ON back to baseline OFF
    by_id = {s["id"]: s for s in report["steps"]}
    assert "k2182_lpas_restore" in by_id
    assert by_id["k2182_lpas_restore"]["status"] == "OK"


def test_skipped_steps_do_not_prompt_wait_next():
    mock = MockK6221(initial_comp=10.0, nvpr=0, aver=False)
    session = diag.SafeKeithley6221Session(mock, command_delay_s=0.0)
    runner = diag.ComplianceDiagnosticRunner(session, visa_address="MOCK", idn=mock.idn)
    prompted = []

    def wait_next(record, _idx, _total):
        prompted.append(record["id"])
        return True

    report = runner.run_all(wait_next=wait_next)
    assert report["aborted"] is False
    for sid in (
        "k2182_lpas_baseline", "k2182_lpas_on", "k2182_lpas_off", "k2182_lpas_restore",
        "k2182_dfil_baseline", "k2182_dfil_on", "k2182_dfil_off", "k2182_dfil_restore",
    ):
        assert sid not in prompted
        step = next(s for s in report["steps"] if s["id"] == sid)
        assert step["status"] == "SKIPPED"
        assert step["command"] is None


