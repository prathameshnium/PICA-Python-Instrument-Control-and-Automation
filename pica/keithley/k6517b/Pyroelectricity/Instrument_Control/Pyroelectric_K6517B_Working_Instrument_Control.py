"""
Module: Pyroelectric_K6517B_Working_Instrument_Control.py
Purpose: Command-line script for Pyroelectric K6517B Working Instrument Control.
Legacy name: Pyroelectric_K6517B_Working_Backend_v10.py (old file-series tag v10)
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
import pyvisa
import time
from pymeasure.instruments.keithley import Keithley6517B
from datetime import datetime
import traceback
import tkinter as tk
from tkinter import filedialog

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


def _parse_current(raw_current):
    """Parse Keithley 6517B current reading, mapping None/non-finite/overflow to NaN."""
    if raw_current is None:
        return float("nan")
    val = float(raw_current)
    if not math.isfinite(val) or abs(val) >= K6517B_OVERFLOW:
        return float("nan")
    return val


def _safe_shutdown_ls350(temp_controller):
    """Turn off Lake Shore 350 Output 1 heater and ramp in isolated blocks with RANGE? 1 verify."""
    errors = []
    if temp_controller is None:
        return errors
    try:
        temp_controller.write("RANGE 1,0")
    except Exception as e:
        errors.append(f"RANGE 1,0 failed: {e}")
    try:
        temp_controller.write("RAMP 1,0,0")
    except Exception as e:
        errors.append(f"RAMP 1,0,0 failed: {e}")
    try:
        time.sleep(0.1)
        rng_back = int(float(temp_controller.query("RANGE? 1").strip()))
        if rng_back != 0:
            temp_controller.write("RANGE 1,0")
            time.sleep(0.1)
            rng_back = int(float(temp_controller.query("RANGE? 1").strip()))
            if rng_back != 0:
                errors.append(f"RANGE? 1 readback still {rng_back} after RANGE 1,0")
    except Exception as e:
        errors.append(f"RANGE? 1 verification failed: {e}")
    try:
        temp_controller.close()
    except Exception as e:
        errors.append(f"Lakeshore 350 close failed: {e}")
    return errors


def _safe_shutdown_keithley(keithley):
    """Zero HV source, disable output, enable Zero Check, verify :OUTP?, and close adapter."""
    errors = []
    if keithley is None:
        return errors
    try:
        try:
            keithley.write(":SOUR:VOLT:LEV 0")
        except Exception as e:
            errors.append(f":SOUR:VOLT:LEV 0 failed: {e}")
        try:
            keithley.write(":OUTP OFF")
        except Exception as e:
            errors.append(f":OUTP OFF failed: {e}")
        try:
            keithley.write(":SYST:ZCH ON")
        except Exception as e:
            errors.append(f":SYST:ZCH ON failed: {e}")
        try:
            keithley.shutdown()
        except Exception as e:
            errors.append(f"keithley.shutdown() failed: {e}")
            for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"):
                try:
                    keithley.write(cmd)
                except Exception:
                    pass
        if not _readback_output_off(keithley):
            errors.append("Keithley 6517B :OUTP? readback did not confirm OFF")
    finally:
        adapter = getattr(keithley, "adapter", None)
        if adapter is not None:
            try:
                adapter.close()
            except Exception as e:
                errors.append(f"Keithley adapter.close() failed: {e}")
    return errors


def main():
    """
    Main function to run the pyroelectric measurement experiment.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_name = f"Pyro_data_test_{timestamp}.csv"

    root = tk.Tk()
    root.withdraw()
    try:
        filename = filedialog.asksaveasfilename(
            defaultextension=".csv",
            initialfile=default_name,
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Select file to save Pyroelectric data"
        )
    finally:
        root.destroy()
    if not filename:
        print("No file selected. Exiting.")
        return

    print(f'Filename: {filename}')
    time.sleep(0.01)

    # --- Experiment Parameters ---
    Tset = 360.0        # Target setpoint temperature in Kelvin
    T_final = 355.0     # Stop temperature in Kelvin (must be <= Tset so target is reachable)
    safety_cutoff = 380.0
    ramp_rate = 5.0     # Ramp rate in K/min (0.001-100 K/min on LS350)
    heater_range_code = 4  # LS350 Output 1 range: 0=Off, 1-5=Range 1..5

    if not all(math.isfinite(x) for x in (Tset, T_final, safety_cutoff, ramp_rate)):
        raise ValueError("Temperature and ramp parameters must be finite numbers.")
    if T_final > Tset:
        raise ValueError(f"T_final ({T_final} K) must be <= Tset ({Tset} K).")
    if not (0.001 <= ramp_rate <= 100.0):
        raise ValueError(f"Ramp rate must be 0.001-100 K/min on a Model 350, got {ramp_rate}.")
    if not (0 <= int(heater_range_code) <= 5):
        raise ValueError(f"LS350 heater range must be 0-5, got {heater_range_code}.")

    temp_controller = None
    keithley = None
    ls_verified = False
    k_verified = False

    try:
        # --- Instrument Initialization ---
        rm = pyvisa.ResourceManager()
        print("Available VISA resources:", rm.list_resources())
        time.sleep(1)

        # Connect and verify Lake Shore 350 (*IDN? before any writes; no *RST / no CLIMIT)
        temp_controller = rm.open_resource("GPIB1::12::INSTR")
        temp_controller.timeout = 10000
        ls_idn = temp_controller.query('*IDN?').strip()
        print(f"\nConnected to {ls_idn}")
        if "MODEL350" not in ls_idn.upper().replace(" ", ""):
            raise ConnectionError(
                f"Instrument at GPIB1::12::INSTR answered {ls_idn!r}, not a Lake Shore Model 350.")
        ls_verified = True

        temp_controller.write('*CLS')
        temp_controller.write('RANGE 1,0')
        temp_controller.write('RAMP 1,0,0')
        temp_controller.write('MOUT 1,0')
        temp_controller.write('OUTMODE 1,1,1,0')
        time.sleep(0.5)

        t_now = float(temp_controller.query('KRDG? A').strip())
        if not math.isfinite(t_now) or not (0 < t_now < 1000):
            raise RuntimeError(f"Cannot start ramp from invalid temperature {t_now!r} K.")
        if t_now >= safety_cutoff:
            raise RuntimeError(f"Current temperature {t_now:.3f} K already >= safety cutoff {safety_cutoff} K.")

        # Verified LS350 ramp order: RAMP off -> pin SETP to T_now -> RAMP on -> SETP target -> RANGE 1,<0-5>
        temp_controller.write('RAMP 1,0,0')
        temp_controller.write(f'SETP 1,{t_now:.3f}')
        time.sleep(0.15)
        temp_controller.write(f'RAMP 1,1,{ramp_rate:g}')
        temp_controller.write(f'SETP 1,{Tset:g}')
        temp_controller.write(f'RANGE 1,{int(heater_range_code)}')
        time.sleep(0.5)
        print("Lakeshore 350 configured.")

        # Connect and verify Keithley 6517B
        # The line feeds matter: without them the lab 6517B sent
        # characters twice, digits too (29 Dec 2026).
        keithley = Keithley6517B(
            "GPIB1::27::INSTR", read_termination='\n', write_termination='\n')
        time.sleep(1)
        k_idn = str(keithley.id or "").strip()
        print(f"\nConnected to {k_idn}")
        if not k_idn.upper().startswith(tuple(
                "KEITHLEY INSTRUMENTS INC.,MODEL 6517" + end for end in ("B,", "A,", ","))):
            raise ConnectionError(
                f"Instrument at GPIB1::27::INSTR answered {k_idn!r}, not a Keithley 6517B.")
        k_verified = True
        print("\n-----------------------------------------------------\n")
        # Ensure HV source is zeroed and OFF before releasing Zero Check
        keithley.write(":SOUR:VOLT:LEV 0")
        keithley.write(":OUTP OFF")
        time.sleep(0.2)
        keithley.measure_current()
        keithley.write("CURR:RANG:AUTO ON")
        keithley.write("SYST:ZCOR OFF")
        keithley.write("SYST:ZCH ON")
        time.sleep(0.5)
        keithley.write(":INIT")
        time.sleep(0.5)
        keithley.write("SYST:ZCOR:ACQ")
        time.sleep(0.5)
        keithley.write("SYST:ZCH OFF")
        time.sleep(0.5)
        keithley.write("SYST:ZCOR ON")
        time.sleep(0.5)
        print("Keithley 6517B configured to measure current (HV OFF, Zero Check OFF).")

        # --- Data File Setup ---
        with open(filename, 'w', newline='') as file:
            file.write("Time (s),Temperature (K),Current (A)\n")
            file.flush()
            os.fsync(file.fileno())
        print(f"Data will be saved to {filename}")

        # --- Measurement Loop ---
        start_time = time.time()
        is_running = True
        consecutive_invalid = 0
        print("\nStarting measurement loop... Press Ctrl+C to stop.")
        while is_running:
            elapsed_time = time.time() - start_time
            temperature_str = temp_controller.query('KRDG? A').strip()
            temperature = float(temperature_str)
            try:
                rd_status = int(float(temp_controller.query('RDGST? A').strip()))
            except Exception:
                rd_status = 1
            current = _parse_current(_read_current(keithley))

            print(f"Time: {elapsed_time:7.2f}s | Temp: {temperature:7.3f}K | Current: {current:.4e}A")

            with open(filename, 'a', newline='') as file:
                file.write(f"{elapsed_time:.2f},{temperature:.4f},{current}\n")
                file.flush()
                os.fsync(file.fileno())

            temp_finite = math.isfinite(temperature)
            if temp_finite and temperature >= safety_cutoff:
                print(f"\nCRITICAL: Safety cutoff {safety_cutoff} K reached at {temperature:.3f} K. Stopping.")
                is_running = False
            elif not temp_finite or rd_status != 0:
                consecutive_invalid += 1
                # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                # it does not make sense for our setups. A sensor or controller can give bad
                # readings for a while and then recover, and a stop throws away a good run.
                # Bad readings are only logged and flagged. While they last the software
                # cutoff cannot see the temperature, so check the heater if this is logged.
            else:
                consecutive_invalid = 0
                if temperature >= T_final:
                    print(f"\nFinal temperature of {T_final}K reached. Stopping.")
                    is_running = False

            if is_running:
                time.sleep(1)

    except KeyboardInterrupt:
        print("\nMeasurement stopped by user (Ctrl+C).")
    except Exception as e:
        print(f"\nAn unexpected error occurred: {e}")
        traceback.print_exc()
    finally:
        # --- Safe Shutdown (heater FIRST, then Keithley; never write to IDN-rejected handles) ---
        print("\n--- Shutting down instruments ---")
        try:
            if temp_controller is not None:
                if ls_verified:
                    ls_errs = _safe_shutdown_ls350(temp_controller)
                    if ls_errs:
                        print(f"CRITICAL: Lakeshore 350 heater OFF NOT CONFIRMED: {'; '.join(ls_errs)}")
                    else:
                        print("Lakeshore 350 heater confirmed OFF (RANGE? 1 == 0) and connection closed.")
                else:
                    try:
                        temp_controller.close()
                    except BaseException:
                        pass
        finally:
            if keithley is not None:
                if k_verified:
                    k_errs = _safe_shutdown_keithley(keithley)
                    if k_errs:
                        print(f"CRITICAL: Keithley 6517B shutdown warnings: {'; '.join(k_errs)}")
                    else:
                        print("Keithley 6517B HV OFF, Zero Check ON, and connection closed.")
                else:
                    adapter = getattr(keithley, "adapter", None)
                    if adapter is not None:
                        try:
                            adapter.close()
                        except BaseException:
                            pass
        print("---------------------------------")


if __name__ == "__main__":
    main()
