"""
Module: Current_K6517B_Simple_Instrument_Control.py
Purpose: Command-line script for Current K6517B Simple Instrument Control.
Legacy name: Current_K6517B_Simple_Backend_v10.py (old file-series tag v10)
"""

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, sample directly across the ammeter):
#   Sample +   ->  INPUT LO (I-), NOT V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
# The voltage source is not used here. In standby a relay disconnects V+
# (reference manual p. 3-12), so a sample left on V+ has an open circuit.
# After poling with Sample + on V+, the current released on heating has the
# opposite sign to the poling current.
# Before moving Sample + after poling: power off, discharge the sample outside
# the meter (rated resistor), then short it and keep it shorted until it is
# connected. INPUT limit: 250 V peak.
# ---------------------------------------------------------------------------

import math
import os
import time
import pandas as pd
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


def _parse_current(raw_current):
    """Parse Keithley 6517B current reading, mapping None/non-finite/overflow to NaN."""
    if raw_current is None:
        return float("nan")
    val = float(raw_current)
    if not math.isfinite(val) or abs(val) >= K6517B_OVERFLOW:
        return float("nan")
    return val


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


def main(visa_address="GPIB1::27::INSTR", output_path="demo_data.dat"):
    time_data = []
    current_data = []
    keithley = None
    k_verified = False

    try:
        # The line feeds matter: without them the lab 6517B sent
        # characters twice, digits too (29 Dec 2026).
        keithley = Keithley6517B(
            visa_address, read_termination='\n', write_termination='\n')
        time.sleep(0.5)
        k_idn = str(keithley.id or "").strip()
        if not k_idn.upper().startswith(tuple(
                "KEITHLEY INSTRUMENTS INC.,MODEL 6517" + end for end in ("B,", "A,", ","))):
            raise ConnectionError(
                f"Instrument at {visa_address} answered {k_idn!r}, not a Keithley 6517B.")
        k_verified = True
        print(f"Connected to: {k_idn}")

        # Ensure HV source is at 0 V and OFF before releasing Zero Check
        keithley.write(":SOUR:VOLT:LEV 0")
        keithley.write(":OUTP OFF")
        time.sleep(0.2)
        keithley.measure_current()
        keithley.write("CURR:RANG:AUTO ON")
        keithley.write("SYST:ZCH OFF")
        time.sleep(0.5)

        print("Starting measurement... Press Ctrl+C to stop.")
        start_time = time.time()

        while True:
            elapsed_time = time.time() - start_time
            current = _parse_current(_read_current(keithley))
            time_data.append(elapsed_time)
            current_data.append(current)
            print(f"Time: {elapsed_time:.2f} | Current: {current} A")
            time.sleep(2)

    except KeyboardInterrupt:
        print("\nMeasurement stopped by User.")
    except Exception as e:
        print(f"Error: {e}")
    finally:
        if time_data and current_data:
            try:
                data_df = pd.DataFrame({"Timestamp": time_data, "Current (A)": current_data})
                with open(output_path, "w", newline="", encoding="utf-8") as fh:
                    data_df.to_csv(fh, index=False)
                    fh.flush()
                    os.fsync(fh.fileno())
                print(f"Data saved to file: {output_path}")
            except Exception as save_err:
                print(f"Warning: Failed to save data: {save_err}")

        if keithley is not None and not k_verified:
            # Not known to be a 6517B: close it without sending it anything.
            try:
                keithley.adapter.close()
            except Exception:
                pass
        elif keithley is not None:
            try:
                time.sleep(0.2)
                keithley.write(":SOUR:VOLT:LEV 0")
                keithley.write(":OUTP OFF")
                keithley.write(":SYST:ZCH ON")
                keithley.shutdown()
                if not _readback_output_off(keithley):
                    print("CRITICAL: Keithley 6517B :OUTP? did not confirm OFF!")
                else:
                    print("Keithley closed (HV OFF, Zero Check ON).")
            except Exception as shut_err:
                print(f"Warning: Keithley shutdown failed: {shut_err}")
                for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"):
                    try:
                        keithley.write(cmd)
                    except Exception:
                        pass
            finally:
                adapter = getattr(keithley, "adapter", None)
                if adapter is not None:
                    try:
                        adapter.close()
                    except Exception:
                        pass


if __name__ == "__main__":
    main()
