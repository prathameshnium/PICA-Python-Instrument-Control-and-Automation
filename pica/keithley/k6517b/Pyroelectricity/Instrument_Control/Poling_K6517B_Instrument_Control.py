"""
Module: Poling_K6517B_Instrument_Control.py
Purpose: Command-line script for Poling K6517B Instrument Control.
Legacy name: Poling_K6517B_Backend_v10.py (old file-series tag v10)
"""

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, source V / measure I):
#   Sample +   ->  V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
#   V SOURCE LO (V-)  ->  INPUT LO (I-), by an external wire. It is needed:
#     the 6517B's internal link (METER-CONNECT, reference manual p. 11-111)
#     is open after power-on and *RST, and this program does not close it.
# For the pyroelectric run Sample + must move from V+ to I-. First power off,
# discharge the sample outside the meter (rated resistor), then short it and
# keep it shorted until it is connected. INPUT limit: 250 V peak.
# ---------------------------------------------------------------------------

import math
import time
from pymeasure.instruments.keithley import Keithley6517B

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

K6517B_OVERFLOW = 9.9e37
K6517B_LOW_RANGE_V = 100.0
K6517B_MAX_VOLTAGE_V = 1000.0
HV_RAMP_STEP_V = 10.0
HV_RAMP_DWELL_S = 0.05


def validate_source_voltage(voltage):
    """Validate finite Keithley 6517B source voltage within +/-1000 V."""
    v = float(voltage)
    if not math.isfinite(v):
        raise ValueError(f"Source voltage must be finite, got {voltage!r}.")
    if abs(v) > K6517B_MAX_VOLTAGE_V:
        raise ValueError(
            f"Source voltage {v} V exceeds Keithley 6517B limit (±{K6517B_MAX_VOLTAGE_V:g} V).")
    return v


def source_range_for(voltage):
    """100 V range when |V| <= 100 V, else 1000 V range (*RST leaves 100 V)."""
    v = validate_source_voltage(voltage)
    return K6517B_LOW_RANGE_V if abs(v) <= K6517B_LOW_RANGE_V else K6517B_MAX_VOLTAGE_V


def compute_voltage_ramp(start_v, target_v, step_v=HV_RAMP_STEP_V):
    """Build a safe stepped voltage trajectory from start_v to target_v (<= step_v/step)."""
    start_v = validate_source_voltage(start_v)
    target_v = validate_source_voltage(target_v)
    step_v = float(step_v)
    if not math.isfinite(step_v) or step_v <= 0:
        raise ValueError(f"Ramp step must be positive and finite, got {step_v!r}.")
    delta = target_v - start_v
    if delta == 0.0:
        return [target_v]
    n_steps = max(1, int(math.ceil(abs(delta) / step_v)))
    steps = [start_v + delta * (k / n_steps) for k in range(1, n_steps)]
    steps.append(target_v)
    return steps


def ramp_keithley_voltage(keithley, start_v, target_v,
                          step_v=HV_RAMP_STEP_V, dwell_s=HV_RAMP_DWELL_S,
                          tracker=None):
    """Step the Keithley 6517B voltage source safely from start_v to target_v."""
    steps = compute_voltage_ramp(start_v, target_v, step_v=step_v)
    last_v = start_v
    for v in steps:
        keithley.source_voltage = v
        last_v = v
        if tracker is not None:
            tracker[0] = v
        if dwell_s > 0 and v != target_v:
            time.sleep(dwell_s)
    return last_v


def _read_current(keithley):
    """None for an overflow: +9.9E37 comes without a unit (6517B reference
    manual p. 11-59) and makes PyMeasure raise TypeError."""
    try:
        return keithley.current
    except TypeError:
        return None


def _readback_output_off(keithley):
    """Query :OUTP? if supported to confirm HV output is OFF."""
    query_fn = getattr(keithley, "ask", None) or getattr(keithley, "query", None)
    if not callable(query_fn):
        return True
    try:
        resp = str(query_fn(":OUTP?")).strip().upper()
    except Exception:
        return False
    # Nothing else is proof: a late ':SOUR:VOLT?' answer is 0.0000000E+00.
    return resp in ("0", "OFF")


def main(poling_voltage=100.0, duration_s=20, visa_address="GPIB1::27::INSTR"):
    """
    Connects to a Keithley 6517B, ramps to a fixed voltage in <= 10 V steps
    for a duration, and then safely ramps down and shuts down.
    """
    target_v = validate_source_voltage(poling_voltage)
    keithley = None
    k_verified = False
    applied_voltage = [0.0]
    try:
        # Initialize and verify the instrument (*IDN? before any writes / HV)
        # 10 s: the final reading may first range down from 20 mA.
        # The line feeds matter: without them the lab 6517B sent
        # characters twice, digits too (29 Dec 2026).
        keithley = Keithley6517B(
            visa_address, timeout=10000, read_termination='\n', write_termination='\n')
        time.sleep(0.5)
        k_idn = str(keithley.id or "").strip()
        if not k_idn.upper().startswith(tuple(
                "KEITHLEY INSTRUMENTS INC.,MODEL 6517" + end for end in ("B,", "A,", ","))):
            raise ConnectionError(
                f"Instrument at {visa_address} answered {k_idn!r}, not a Keithley 6517B.")
        k_verified = True
        print(f"Connected to: {k_idn}")

        # Output off first: an aborted run can have left it on.
        # Amps function, so that the meter input sits near 0 V: in volts it is nearly
        # an open circuit and a sample wired to INPUT would not be poled.
        keithley.write(":SOUR:VOLT:LEV 0")
        keithley.write(":OUTP OFF")
        keithley.write(":SYST:ZCH ON")
        keithley.measure_current(current=0.02, auto_range=False)    # 20 mA
        keithley.write(":SYST:ZCH OFF")

        # Configure range, enable output at 0 V, then step safely in <= 10 V increments
        rng = source_range_for(target_v)
        keithley.write(f":SOURce:VOLTage:RANGe {rng:g}")
        keithley.source_voltage = 0.0
        applied_voltage[0] = 0.0
        keithley.enable_source()
        if target_v != 0.0:
            ramp_keithley_voltage(keithley, 0.0, target_v, tracker=applied_voltage)
        print(f"Source enabled. Applying {target_v:g} V (range {rng:g} V) for poling.")
        time.sleep(1)

        # Wait for the poling duration (current is read once, at the end)
        print(f"Waiting for poling to complete ({duration_s}s)... Press Ctrl+C to stop early.")
        for _ in range(int(duration_s)):
            time.sleep(1)

        keithley.write(":SENS:CURR:RANG:AUTO 1")     # the leakage is far below 20 mA
        time.sleep(2)
        raw_curr = _read_current(keithley)
        curr = float(raw_curr) if raw_curr is not None else float("nan")
        if not math.isfinite(curr) or abs(curr) >= K6517B_OVERFLOW:
            curr = float("nan")
        print(f"\nPoling complete. Final current: {curr:.3e} A")

    except KeyboardInterrupt:
        print("\nPoling stopped by user (Ctrl+C).")
    except Exception as e:
        print(f"An error occurred with the Keithley 6517B: {e}")
    finally:
        # Guaranteed safe stepped ramp-down, BaseException-proof raw HV-OFF
        # fallback (even on a second Ctrl+C mid-ramp-down), ZCH ON, :OUTP?
        # readback, and adapter close.
        if keithley is not None:
            print("Ramping down voltage and shutting down source...")
            graceful_ok = False
            try:
                if k_verified:
                    if applied_voltage[0] != 0.0:
                        ramp_keithley_voltage(
                            keithley, applied_voltage[0], 0.0, tracker=applied_voltage)
                    keithley.shutdown()
                    keithley.write(":SYST:ZCH ON")
                    graceful_ok = True
            except BaseException as e:
                print(f"Warning: Graceful shutdown interrupted/failed ({e}); "
                      "sending raw HV-OFF fallback.")
            finally:
                try:
                    if k_verified:
                        if not graceful_ok:
                            for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"):
                                try:
                                    keithley.write(cmd)
                                except BaseException:
                                    pass
                        if _readback_output_off(keithley):
                            print("Source confirmed OFF and Zero Check ON.")
                        else:
                            print("CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED (:OUTP?) — "
                                  "TURN OFF KEITHLEY 6517B MANUALLY!")
                finally:
                    adapter = getattr(keithley, "adapter", None)
                    if adapter is not None:
                        try:
                            adapter.close()
                        except BaseException:
                            pass


if __name__ == "__main__":
    main()
