"""
Runtime protocol, reconnect-backoff, and worker/CSV-integrity tests for
pica/pfeiffer/Pressure_Log_TPG361_GUI.py.

Guards the Pfeiffer TPG 26x/36x mnemonic protocol and unattended overnight
pump-down logging invariants:
  - 3-step handshake: write(mnemonic) -> read <ACK> (tolerating stale lines,
    rejecting <NAK>) -> write_raw(ENQ) with NO CRLF -> read data.
  - Read-only: only ETX (clear half-finished exchange), AYT, UNI, PR1.
  - Serial 8-N-1 UART attributes applied on ASRL, skipped on TCP SOCKET.
  - Failed connect() closes the open COM port immediately (never leaves COM
    locked busy) and never closes PyVISA's shared ResourceManager.
  - Worker retries comm errors with escalating backoff (5->10->30->60 s cap),
    stays instantly responsive to Stop, and closes backend in finally.
  - Non-zero PR1 statuses (e.g. Underrange, Sensor error) are written to CSV
    with status explanation but NOT plotted; mid-run unit changes are logged.
"""

import csv
import queue
import threading
from unittest.mock import MagicMock, patch

import pytest

from pica.pfeiffer import Pressure_Log_TPG361_GUI as tpg


def _mock_rm_with(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    return rm


# ---------------------------------------------------------------------------
# TPG361_Backend: 3-step mnemonic handshake, serial vs Ethernet, reconnect
# ---------------------------------------------------------------------------
def test_tpg361_serial_connect_handshake_and_read_pressure():
    instr = MagicMock()
    # _drain() stops on first timeout; then AYT (ACK + data), UNI (ACK + 0=mbar),
    # then PR1 (stale line + ACK + data)
    instr.read.side_effect = [
        TimeoutError("drain empty"),
        tpg.ACK,
        "TPG361,PTG28040,44877780,010100",
        tpg.ACK,
        "0",
        "stale leftover bytes",
        tpg.ACK,
        "0,+1.2300E-04",
    ]
    rm = _mock_rm_with(instr)

    with patch.object(tpg.pyvisa, "ResourceManager", return_value=rm), \
         patch.object(tpg.time, "sleep"):
        be = tpg.TPG361_Backend("COM3", baud_rate=9600)
        status, value, unit = be.read_pressure()
        be.close()

    # Serial link applies 8-N-1 and CRLF terminators
    assert instr.baud_rate == 9600
    assert instr.data_bits == 8
    assert instr.write_termination == "\r\n"
    assert instr.read_termination == "\r\n"

    # ETX sent raw first, then ENQ sent raw (with NO terminator) for AYT, UNI, PR1
    raw_writes = [c.args[0] for c in instr.write_raw.call_args_list]
    assert raw_writes[0] == tpg.ETX.encode("ascii")
    assert raw_writes[1:] == [tpg.ENQ, tpg.ENQ, tpg.ENQ]

    # Only read-only mnemonics written
    assert [c.args[0] for c in instr.write.call_args_list] == ["AYT", "UNI", "PR1"]

    assert be.identity == "TPG361,PTG28040,44877780,010100"
    assert (status, unit) == (0, "mbar")
    assert value == pytest.approx(1.23e-4)

    # Closes session, NEVER the shared ResourceManager
    instr.close.assert_called_once()
    rm.close.assert_not_called()


def test_tpg361_ethernet_skips_uart_attributes_and_reconnect_updates_unit():
    instr1 = MagicMock(spec=["timeout", "write_termination", "read_termination",
                             "write_raw", "write", "read", "close"])
    instr1.read.side_effect = [
        TimeoutError("empty"),
        tpg.ACK, "TPG361,PTG28040,44877780",
        tpg.ACK, "0",   # mbar initially
    ]
    instr2 = MagicMock(spec=["timeout", "write_termination", "read_termination",
                             "write_raw", "write", "read", "close"])
    instr2.read.side_effect = [
        TimeoutError("empty"),
        tpg.ACK, "TPG361,PTG28040,44877780",
        tpg.ACK, "1",   # power-cycled controller came back in Torr!
    ]
    rm = MagicMock()
    rm.open_resource.side_effect = [instr1, instr2]

    with patch.object(tpg.pyvisa, "ResourceManager", return_value=rm), \
         patch.object(tpg.time, "sleep"):
        be = tpg.TPG361_Backend("192.168.1.50", baud_rate=9600)
        assert be.visa_address == "TCPIP0::192.168.1.50::8000::SOCKET"
        assert be.unit == "mbar"
        # No UART attributes touched on TCP socket (spec would raise AttributeError)
        assert not hasattr(instr1, "baud_rate")

        be.reconnect()
        assert be.unit == "Torr"
        instr1.close.assert_called_once()
        be.close()
        instr2.close.assert_called_once()


def test_tpg361_nak_or_missing_ack_raises_and_releases_com_port():
    # NAK during connect() must close the COM port before re-raising
    nak_instr = MagicMock()
    nak_instr.read.side_effect = [TimeoutError("empty"), tpg.NAK]
    with patch.object(tpg.pyvisa, "ResourceManager", return_value=_mock_rm_with(nak_instr)), \
         patch.object(tpg.time, "sleep"):
        with pytest.raises(IOError, match="NAK"):
            tpg.TPG361_Backend("COM4")
    nak_instr.close.assert_called_once()

    # 3 garbage lines without ACK -> raises IOError and closes port
    no_ack = MagicMock()
    no_ack.read.side_effect = [TimeoutError("empty"), "junk1", "junk2", "junk3"]
    with patch.object(tpg.pyvisa, "ResourceManager", return_value=_mock_rm_with(no_ack)), \
         patch.object(tpg.time, "sleep"):
        with pytest.raises(IOError, match="No ACK"):
            tpg.TPG361_Backend("COM4")
    no_ack.close.assert_called_once()


# ---------------------------------------------------------------------------
# Unattended worker & reconnect backoff ladder
# ---------------------------------------------------------------------------
def test_reconnect_backoff_escalates_and_respects_stop_event():
    gui = tpg.PressureMonitorGUI.__new__(tpg.PressureMonitorGUI)
    out_q = queue.Queue()
    stop_event = MagicMock()
    waits = []
    # Return False for first 5 waits, then True on the 6th (Stop pressed)
    stop_event.is_set.return_value = False

    def fake_wait(delay):
        waits.append(delay)
        return len(waits) >= 6

    stop_event.wait.side_effect = fake_wait
    backend = MagicMock()
    backend.reconnect.side_effect = OSError("cable unplugged")

    ok = gui._reconnect_with_backoff(1, backend, stop_event, out_q)
    assert ok is False
    # Escalates 5 -> 10 -> 30 -> 60 -> 60 -> 60 (capped at 60 s)
    assert waits == [5, 10, 30, 60, 60, 60]


def test_measurement_worker_recovers_from_comm_drop_and_closes_backend():
    gui = tpg.PressureMonitorGUI.__new__(tpg.PressureMonitorGUI)
    gui.start_time = 100.0
    out_q = queue.Queue()
    stop_event = threading.Event()

    backend = MagicMock()
    calls = {"n": 0}

    def fake_read():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("USB serial dropped")
        stop_event.set()
        return (0, 2.5e-5, "mbar")

    backend.read_pressure.side_effect = fake_read

    with patch.object(stop_event, "wait", return_value=False):
        gui._measurement_worker(0.1, backend, stop_event, out_q)

    backend.reconnect.assert_called_once()
    backend.close.assert_called_once()

    items = []
    while not out_q.empty():
        items.append(out_q.get_nowait())
    assert any(isinstance(i, str) and "Comm error" in i for i in items)
    assert "BANNER_CLEAR" in items
    data_rows = [i for i in items if isinstance(i, tuple)]
    assert len(data_rows) == 1
    assert data_rows[0][1:] == (0, 2.5e-5, "mbar")


# ---------------------------------------------------------------------------
# Queue drain: CSV fsync, non-zero status logged (not plotted), unit change
# ---------------------------------------------------------------------------
def test_queue_handling_writes_all_statuses_plots_only_ok_and_records_unit_change(tmp_path):
    gui = tpg.PressureMonitorGUI.__new__(tpg.PressureMonitorGUI)
    gui.data_filepath = str(tmp_path / "pumpdown.dat")
    with open(gui.data_filepath, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow(["Timestamp", "Elapsed Time (s)", "Pressure (mbar)", "Status Code", "Status"])

    gui.unit = "mbar"
    gui.is_running = False
    gui._poll_id = None
    gui._last_plot_draw = 0.0
    gui._plot_dirty = False
    gui._redraw_interval = 0.0
    gui.data_storage = {"time": [], "pressure": []}
    gui.data_queue = queue.Queue()
    gui.logs = []
    gui.log = gui.logs.append
    gui.pressure_label_var = MagicMock()
    gui.gauge_status_var = MagicMock()
    gui.line_main = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui._show_banner = MagicMock()
    gui._clear_banner = MagicMock()
    gui._beep = MagicMock()

    # 1. Good reading -> written to CSV AND plotted
    gui._handle_queue_item((1.0, 0, 1.5e-3, "mbar"))
    # 2. Underrange (status 1) -> written to CSV, NOT plotted
    gui._handle_queue_item((2.0, 1, 5.0e-11, "mbar"))
    assert gui.data_storage["time"] == [1.0]
    assert gui.data_storage["pressure"] == [1.5e-3]

    # 3. Comm error banner + beep, then BANNER_CLEAR
    gui._handle_queue_item("LOG:Comm error (timeout). Recovering...")
    gui._show_banner.assert_called_once()
    gui._beep.assert_called_once_with(2)
    gui._handle_queue_item("BANNER_CLEAR")
    gui._clear_banner.assert_called_once()

    # 4. Unit changed after reconnect (mbar -> Torr): comment written to CSV,
    #    Y-axis relabelled, and plot restarted so two units are never mixed.
    gui._handle_queue_item((3.0, 0, 1.1e-3, "Torr"))
    assert gui.unit == "Torr"
    assert gui.data_storage["time"] == [3.0]
    assert gui.data_storage["pressure"] == [1.1e-3]
    gui.ax_main.set_ylabel.assert_called_with("Pressure (Torr)")

    # final=True drain keeps numeric tuples and skips trailing LOG strings
    gui.data_queue.put("LOG:trailing chatter")
    gui.data_queue.put((4.0, 3, 0.0, "Torr"))
    gui._process_data_queue(final=True)
    assert not any("trailing chatter" in m for m in gui.logs)

    text = (tmp_path / "pumpdown.dat").read_text(encoding="utf-8")
    assert "Underrange" in text
    assert "Sensor error" in text
    assert "Pressure unit changed from mbar to Torr" in text
