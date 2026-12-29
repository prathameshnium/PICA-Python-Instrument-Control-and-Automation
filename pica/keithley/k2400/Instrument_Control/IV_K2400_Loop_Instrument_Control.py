"""
This script interfaces with a Keithley 2400 SourceMeter to perform
Current-Voltage (I-V) characterization of a device.

The current is swept from 0 to --range in steps of --step (both in uA). The
output is always switched off at the end, also after an error or Ctrl+C, and
the points taken so far are saved.
"""

import argparse
import math
import os
import time
from time import sleep

import matplotlib.pyplot as plt
import pandas as pd
from pymeasure.instruments.keithley import Keithley2400

# --- PYMEASURE 0.10 BLOCK (same in every program that uses PyMeasure) ---
try:
    from pymeasure.adapters import Adapter as _PyMeasureAdapter
    if not hasattr(_PyMeasureAdapter, "close"):     # only 0.10; 0.15 has its own
        def _close_adapter(adapter):
            if adapter.connection is not None:
                adapter.connection.close()
        _PyMeasureAdapter.close = _close_adapter

        # As in 0.15. The 0.10 one reads twice after a short reply (a timeout)
        # and never ends on a reply that is no number.
        def _check_errors(instrument):
            errors = []
            while True:
                err = instrument.values("SYST:ERR?")
                if int(err[0]) == 0:
                    return errors
                errors.append(err)
        from pymeasure.instruments import keithley as _pymeasure_keithley
        _pymeasure_keithley.Keithley2400.check_errors = _check_errors
        _pymeasure_keithley.Keithley6517B.check_errors = _check_errors
except Exception:       # PyMeasure missing: the program says so itself
    pass
# --- END OF PYMEASURE 0.10 BLOCK ---

K2400_MAX_CURRENT_A = 1.05
K2400_MAX_COMPLIANCE_V = 210.0
K2400_OVERFLOW = 9.9e37
K2400_COMPLIANCE_NOTE = ""

# --- K2400 source limits and start checks ------------------------------------
# Same text in every PyMeasure K2400 module (compared by
# tests/test_k2400_safety_limits.py); edit all copies together.
K2400_MIN_COMPLIANCE_V = 200e-6      # 0.1 % of the 200 mV range (manual p. 18-68)
K2400_LOW_COMPLIANCE_V = 0.02        # 0.1 % of the 20 V range that *RST selects
K2400_POWER_LIMIT_W = 22.05          # 105 mA x 210 V = 1.05 A x 21 V
K2400_HIGH_V_MAX_CURRENT_A = 0.105   # above this the 2400 allows 21 V at most
K2400_HIGH_I_MAX_VOLTAGE_V = 21.0


def k2400_max_compliance_v(idn=""):
    """Highest compliance allowed: this module's cap, or 21 V on a 2400-LV / 2401."""
    up = str(idn or "").upper().replace(" ", "")
    if "MODEL2401" in up or "MODEL2400-LV" in up or "MODEL2400LV" in up:
        return min(K2400_MAX_COMPLIANCE_V, K2400_HIGH_I_MAX_VOLTAGE_V)
    return K2400_MAX_COMPLIANCE_V


def validate_k2400_source(current_a, compliance_v, idn=""):
    """Raise ValueError unless the current and compliance fit the 2400 (no bus traffic)."""
    current, limit = abs(float(current_a)), float(compliance_v)
    top = k2400_max_compliance_v(idn)
    if not current <= K2400_MAX_CURRENT_A:          # also catches NaN
        raise ValueError(f"Source Current must be within +/-{K2400_MAX_CURRENT_A:g} A.")
    if not K2400_MIN_COMPLIANCE_V <= limit <= top:
        raise ValueError(
            f"Compliance must be between {K2400_MIN_COMPLIANCE_V:g} and {top:g} V."
            + K2400_COMPLIANCE_NOTE)
    slack = 1.0 + 1e-9
    if (current > K2400_HIGH_V_MAX_CURRENT_A * slack
            and limit > K2400_HIGH_I_MAX_VOLTAGE_V * slack):
        raise ValueError(
            f"Above {K2400_HIGH_V_MAX_CURRENT_A * 1e3:g} mA the 2400 allows at most "
            f"{K2400_HIGH_I_MAX_VOLTAGE_V:g} V compliance (22 W limit).")
    if current * limit > K2400_POWER_LIMIT_W * slack:
        raise ValueError(
            f"{current:g} A x {limit:g} V = {current * limit:.3g} W is above the "
            "2400's 22 W limit. Lower the current or the compliance.")


def set_k2400_compliance(k2400, compliance_v):
    """Write the voltage compliance and read it back (:SENS:VOLT:PROT?)."""
    limit = float(compliance_v)
    if limit < K2400_LOW_COMPLIANCE_V:
        # The 2400 refuses a compliance below 0.1 % of the present range.
        k2400.voltage_range = 0.2
    k2400.compliance_voltage = limit
    back = float(k2400.compliance_voltage)
    if not abs(back - limit) <= max(1e-6, 0.01 * limit):
        raise RuntimeError(
            f"K2400 compliance did not stick: set {limit:g} V, :SENS:VOLT:PROT? "
            f"reads {back:g} V. Output left OFF.")


def check_k2400_errors(k2400, max_reads=10):
    """Empty :SYST:ERR? before the output goes on; returns the messages found.

    A -2xx execution error means that a setting was refused, so it raises.
    """
    found = []
    for _ in range(max_reads):
        reply = str(k2400.ask(":SYST:ERR?")).strip()
        try:
            code = int(float(reply.split(",")[0]))
        except ValueError:
            break
        if code == 0:
            break
        found.append(reply)
        if -299 <= code <= -200:
            raise RuntimeError(f"K2400 refused a setting ({reply}). Output left OFF.")
    return found
# --- end of K2400 source limits ----------------------------------------------


def _idn_model(idn):
    """Model field of an *IDN? reply, upper case without spaces ("MODEL2400")."""
    parts = str(idn or "").upper().replace(" ", "").split(",")
    return parts[1] if len(parts) > 1 else parts[0]


def validate_k2400_idn(idn):
    """Refuse to reset or source anything unless *IDN? is a Keithley 24xx."""
    if "KEITHLEY" not in str(idn or "").upper() or not _idn_model(idn).startswith("MODEL24"):
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2400-series SourceMeter. "
            "Check that the VISA addresses are not swapped.")


# --- K2400 OLD REPLY BLOCK (same in every K2400 program) ---
def drop_k2400_reply(dev):
    """Device clear: throw away a reply that still waits in the 2400.

    The lab 2400 (firmware C20) keeps an unread reply and gives it as the
    answer to the next question, and closing the link does not remove it
    (28 Dec 2026). A device clear does. With the output ON it left the output,
    the current and the compliance as they were (3 of 3). The short timeout
    keeps a dead link from holding up the program. Never raises. True if the
    clear went through: if not, an old reply may still wait."""
    session, old, cleared = None, None, False
    try:
        session = dev.adapter.connection if hasattr(dev, "adapter") else dev
        old = getattr(session, "timeout", None)
        if old is not None:
            session.timeout = 1000
        session.clear()
        cleared = True
        time.sleep(0.2)
    except Exception:
        pass
    if old is not None:
        try:
            session.timeout = old
        except Exception:
            pass
    return cleared


def is_old_k2400_reply(reply):
    """True if this answer to *IDN? is an older reply: a reading, '1' or
    '0,"No error"'. An *IDN? text never starts with a number."""
    return str(reply or "").strip().lstrip("+-")[:1].isdigit()
# --- END OF K2400 OLD REPLY BLOCK ---


def open_k2400_checked(address):
    """Open the 2400 and check *IDN? before any write. Returns (session, idn).

    A wrong instrument is closed untouched, so it never gets a reset or an
    OUTPUT OFF."""
    dev = Keithley2400(address)
    try:
        for _ in range(3):             # old replies come first. No device clear
            idn = str(dev.id).strip()  # yet: it could be another instrument
            if not is_old_k2400_reply(idn):
                break
        validate_k2400_idn(idn)
        drop_k2400_reply(dev)          # it is a 2400: nothing old may wait in it
    except Exception:
        try:
            dev.adapter.close()
        except Exception:
            pass
        raise
    return dev, idn


def sweep_points_ua(range_ua, step_ua):
    """0, step, 2*step ... up to and including range_ua (all in uA)."""
    range_ua, step_ua = float(range_ua), float(step_ua)
    if not (math.isfinite(range_ua) and range_ua > 0):
        raise ValueError("--range must be greater than 0 uA.")
    if not (math.isfinite(step_ua) and step_ua > 0):
        raise ValueError("--step must be greater than 0 uA.")
    points = [k * step_ua for k in range(int(range_ua / step_ua + 1e-9) + 1)]
    if range_ua - points[-1] > 1e-9 * range_ua:
        points.append(range_ua)
    else:
        points[-1] = range_ua
    return points


def configure_k2400(k2400, max_current_a, compliance_v, idn=""):
    """Source current, measure voltage; the output goes on last, at 0 A."""
    validate_k2400_source(max_current_a, compliance_v, idn)
    k2400.reset()
    k2400.apply_current()
    k2400.measure_voltage()
    k2400.source_current_range = max_current_a
    set_k2400_compliance(k2400, compliance_v)
    k2400.source_current = 0
    for msg in check_k2400_errors(k2400):
        print(f"WARN: K2400 :SYST:ERR? before output on: {msg}")
    k2400.enable_source()


def read_point(k2400):
    """-> (voltage, in_compliance). An overflow reading (9.9e37) is NaN."""
    reading = k2400.voltage
    if isinstance(reading, (list, tuple)):
        reading = reading[0]
    voltage = float(reading)
    if not abs(voltage) < K2400_OVERFLOW:
        voltage = float('nan')
    tripped = str(k2400.ask(":SENS:VOLT:PROT:TRIP?")).strip().startswith("1")
    return voltage, tripped


def shutdown_k2400(k2400):
    """Ramp to 0 A and output OFF; plain OUTPUT OFF if that fails. Never raises."""
    drop_k2400_reply(k2400)            # shutdown() asks for the present current
    try:
        k2400.shutdown()
        print("Keithley 2400 shutdown complete.")
    except Exception as exc:
        print(f"WARN: K2400 shutdown failed ({exc}); sending OUTPUT OFF.")
        try:
            k2400.write("OUTPUT OFF")
        except Exception as exc2:
            print(f"CRITICAL: OUTPUT OFF failed too ({exc2}). Check the K2400 front panel.")


def main():
    """
    Main function to run the I-V sweep measurement.
    """
    parser = argparse.ArgumentParser(description="Keithley 2400 I-V Sweep")
    parser.add_argument("--filename", default="IV_K2400_Loop_data", help="Name of the file to save the data.")
    parser.add_argument("--path", help="Path to save the data file. Defaults to a 'data' folder.")
    parser.add_argument("--range", type=float, default=1.0, help="Highest value of Current (in micro A).")
    parser.add_argument("--step", type=float, default=0.2, help="The step size (in micro A).")
    parser.add_argument("--compliance", type=float, default=20.0, help="Voltage compliance (in V).")
    parser.add_argument("--gpib-address", default="GPIB1::24::INSTR", help="GPIB address of the instrument.")
    args = parser.parse_args()

    # Everything is checked before the instrument is opened.
    try:
        points_ua = sweep_points_ua(args.range, args.step)
        validate_k2400_source(args.range * 1e-6, args.compliance)
    except ValueError as exc:
        parser.error(str(exc))

    save_dir = args.path if args.path else "data"
    os.makedirs(save_dir, exist_ok=True)
    save_path = os.path.join(save_dir, f"{args.filename}.txt")

    current_values, volts, compliance = [], [], []
    keithley_2400, idn = open_k2400_checked(args.gpib_address)
    try:
        configure_k2400(keithley_2400, args.range * 1e-6, args.compliance, idn)
        sleep(2)
        print("Current (A) || Voltage(V) ")
        for cur_ua in points_ua:
            keithley_2400.ramp_to_current(cur_ua * 1e-6)
            sleep(1.5)
            v_meas, tripped = read_point(keithley_2400)
            current_values.append(cur_ua * 1e-6)
            volts.append(v_meas)
            compliance.append(int(tripped))
            print(f"{cur_ua * 1e-6:.3e} A  {v_meas} V"
                  + ("  ** VOLTAGE COMPLIANCE REACHED **" if tripped else ""))
    finally:
        shutdown_k2400(keithley_2400)
        if current_values:
            df = pd.DataFrame({'I': current_values, 'V': volts, 'Compliance': compliance})
            df.to_csv(save_path, index=None, sep='\t', mode='w')
            print(f"{len(df)} of {len(points_ua)} points saved to {save_path}")

    print("\n--- Measurement Complete ---")
    print(df)

    plt.plot(current_values, volts, marker='o',
             linestyle='-', color='g', label='I-V Data')
    plt.xlabel('Current (A)')
    plt.ylabel('Voltage (V)')
    plt.title('I-V Curve')
    plt.legend()
    plt.grid(True)
    plt.show()


if __name__ == "__main__":
    main()
