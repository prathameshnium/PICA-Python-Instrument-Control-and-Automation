'''
===============================================================================
 PROGRAM:      Keithley 6517B I-V Sweep Measurement

 PURPOSE:      Perform a voltage sweep and measure current to generate an I-V
               curve using a Keithley 6517B.

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre

 VERSION:      5.1
 LAST EDITED:  04/10/2025
===============================================================================
'''

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, source V / measure I):
#   Sample +   ->  V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
#   V SOURCE LO (V-)  ->  INPUT LO (I-), by an external wire. It is needed:
#     *RST opens the 6517B's internal link (METER-CONNECT, reference manual
#     p. 11-111) and this program does not close it again.
# Never move wires with the output on or in standby. Power off, discharge the
# sample outside the meter and short it first (INPUT limit: 250 V peak).
# ---------------------------------------------------------------------------

import math
import os
import time
import csv
import numpy as np
import matplotlib.pyplot as plt
from datetime import datetime

K6517B_OVERFLOW = 9.9e37
K6517B_LOW_RANGE_V = 100.0
K6517B_MAX_VOLTAGE_V = 1000.0
HV_RAMP_STEP_V = 10.0
HV_RAMP_DWELL_S = 0.05


# --- K6517B ZERO CORRECTION BLOCK (same in the 8 programs that use it) ---
ZERO_CORRECTION_TIMEOUT_MS = 3000     # both answers normally come within 0.2 s


def _ask_6517b_briefly(keithley, question):
    """One question with a short timeout. After a miss a late reply is dropped,
    so that it cannot disturb the next question."""
    session = getattr(getattr(keithley, "adapter", None), "connection", None)
    old = getattr(session, "timeout", None)
    try:
        if isinstance(old, (int, float)) and old > ZERO_CORRECTION_TIMEOUT_MS:
            session.timeout = ZERO_CORRECTION_TIMEOUT_MS
        return str(keithley.ask(question)).strip()
    except Exception:
        try:
            session.clear()
            time.sleep(0.2)
        except Exception:
            pass
        raise
    finally:
        try:
            if session.timeout != old:
                session.timeout = old
        except Exception:
            pass


def acquire_zero_correction(keithley):
    """Take one reading, then acquire it as the zero value. Zero check must be on.
    Returns '' or why there was no reading.

    *RST leaves the 6517B idle. Without a reading there is nothing to acquire
    and it answers error -200 (lab 6517B, 28 Dec 2026). The value read here is
    not used. If it does not come, the start goes on as before."""
    missed = ""
    try:
        _ask_6517b_briefly(keithley, ':READ?')
    except Exception as e:
        missed = f"no reading with zero check on: {e}"
    keithley.write(':SYSTem:ZCORrect:ACQuire')
    return missed


def zero_correction_problem(keithley, missed=""):
    """'' if the 6517B accepted the zero correction, else what is wrong. After
    a missed reading it is not asked: a silent meter must not hold up Stop."""
    errors = [missed] if missed else []
    try:
        while not missed and len(errors) < 10:
            reply = _ask_6517b_briefly(keithley, ':SYSTem:ERRor?')
            code, _, text = reply.partition(',')
            if '"' not in text:                # a reading, not an error message
                raise ValueError(f"odd reply {reply!r}")
            if int(code) == 0:
                break
            errors.append(reply)
    except Exception as e:
        errors.append(f"error queue not read: {e}")
    return "; ".join(errors)


ZERO_CORRECTION_WARNING = (
    "WARNING: zero correction was NOT confirmed ({}). The run goes on; very small "
    "currents may include the meter's own offset.")
# --- END OF K6517B ZERO CORRECTION BLOCK ---


def validate_source_voltage(voltage):
    """Validate finite Keithley 6517B source voltage within +/-1000 V."""
    v = float(voltage)
    if not math.isfinite(v):
        raise ValueError(f"Voltage must be finite, got {voltage!r}.")
    if abs(v) > K6517B_MAX_VOLTAGE_V:
        raise ValueError(
            f"Voltage {v} V exceeds Keithley 6517B limit (±{K6517B_MAX_VOLTAGE_V:g} V).")
    return v


def source_range_for(max_abs_voltage):
    """100 V range when |V| <= 100 V, else 1000 V range (*RST leaves 100 V)."""
    v = validate_source_voltage(max_abs_voltage)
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


def compute_current_from_resistance(voltage, raw_resistance):
    """Parse raw 6517B resistance, filter None/overflow to NaN, and compute signed I = V/R."""
    resistance = float(raw_resistance) if raw_resistance is not None else float('nan')
    if not math.isfinite(resistance) or abs(resistance) >= K6517B_OVERFLOW:
        return float('nan'), float('nan')
    if resistance == 0.0:
        return 0.0, float('nan')
    return resistance, float(voltage) / resistance

try:
    from pymeasure.instruments.keithley import Keithley6517B
    from pyvisa.errors import VisaIOError
except ImportError:
    print("Error: Required packages not found.")
    print("Please install them by running: pip install numpy matplotlib pymeasure")
    exit()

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

# --- 1. USER CONFIGURATION ---
# The VISA address is fixed as it was in V5.
VISA_ADDRESS = "GPIB1::27::INSTR"


def get_sweep_parameters():
    """Gets I-V sweep parameters from the user."""
    print("--- I-V Sweep Configuration ---")
    start_v = validate_source_voltage(float(input("Enter Start Voltage (V): ")))
    stop_v = validate_source_voltage(float(input("Enter Stop Voltage (V): ")))
    steps = int(input("Enter Number of Steps: "))
    delay = float(input("Enter Settling Delay between points (s): "))
    if steps < 1:
        raise ValueError("Number of steps must be at least 1.")
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("Settling delay must be a non-negative finite number.")
    filename = input(
        "Enter the filename to save data (e.g., SampleA_IV.csv): ")

    if not filename.lower().endswith('.csv'):
        filename += '.csv'
    return start_v, stop_v, steps, delay, filename


def plot_results(data):
    """Plots the I-V curve from the collected data."""
    if not data:
        print("\nNo data to plot.")
        return

    voltages = [float(row[1]) for row in data]
    currents = [float(row[2]) for row in data]

    plt.figure(figsize=(8, 6))
    plt.plot(voltages, currents, 'o-', label='I-V Data', color='#003f5c')
    plt.title('I-V Measurement Curve', fontsize=16)
    plt.xlabel('Applied Voltage (V)', fontsize=12)
    plt.ylabel('Measured Current (A)', fontsize=12)
    plt.grid(True, which="both", ls="--", alpha=0.6)
    plt.ticklabel_format(style='sci', axis='y', scilimits=(0, 0))
    plt.legend()
    plt.tight_layout()
    print("\nDisplaying I-V plot...")
    plt.show()


def _read_resistance(keithley):
    """None for an overflow: +9.9E37 comes without a unit (6517B reference
    manual p. 11-59) and makes PyMeasure raise TypeError."""
    try:
        return keithley.resistance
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


def main():
    """Main function to run the I-V experiment."""
    keithley = None
    k_verified = False
    results = []
    applied_voltage = [0.0]

    try:
        try:
            start_v, stop_v, steps, delay, filename = get_sweep_parameters()
        except ValueError as input_err:
            print(f"\n[Input Error] {input_err}")
            return

        voltage_sweep = np.linspace(start_v, stop_v, steps)

        # --- 2. CONNECT TO INSTRUMENT (V5 Logic + *IDN? verification) ---
        print(f"\nAttempting to connect to instrument at: {VISA_ADDRESS}")
        # The line feeds matter: without them the lab 6517B sent
        # characters twice, digits too (29 Dec 2026).
        keithley = Keithley6517B(
            VISA_ADDRESS, read_termination='\n', write_termination='\n')
        k_idn = str(keithley.id or "").strip()
        if not k_idn.upper().startswith(tuple(
                "KEITHLEY INSTRUMENTS INC.,MODEL 6517" + end for end in ("B,", "A,", ","))):
            raise ConnectionError(
                f"Instrument at {VISA_ADDRESS} answered {k_idn!r}, not a Keithley 6517B.")
        k_verified = True
        print(f"Successfully connected to: {k_idn}")

        # --- 3. CONFIGURE MEASUREMENT (V5 Logic) ---
        print("\nConfiguring instrument for measurement...")
        keithley.reset()
        # Set the function to resistance to ensure the ammeter is configured for
        # zero correction.
        keithley.measure_resistance()

        # --- 4. PERFORM ZERO CHECK & CORRECTION (Exact V5 Logic) ---
        print("\nStarting zero correction procedure...")
        time.sleep(5)
        print("Step 1: Enabling Zero Check mode...")
        keithley.write(':SYSTem:ZCHeck ON')  # type: ignore
        time.sleep(5)
        print("Step 2: Acquiring zero correction value...")
        missed = acquire_zero_correction(keithley)
        time.sleep(5)
        print("Step 3: Disabling Zero Check mode...")
        keithley.write(':SYSTem:ZCHeck OFF')
        time.sleep(5)
        print("Step 4: Enabling Zero Correction...")
        keithley.write(':SYSTem:ZCORrect ON')
        time.sleep(5)
        problem = zero_correction_problem(keithley, missed)
        print(ZERO_CORRECTION_WARNING.format(problem) if problem else "Zero Correction Complete.")

        # --- 5. SETUP AND PERFORM I-V SWEEP ---
        print(f"\nStarting I-V sweep from {start_v}V to {stop_v}V...")
        keithley.resistance_nplc = 1  # Set resistance integration rate for noise reduction
        rng = source_range_for(max(abs(start_v), abs(stop_v)))
        keithley.write(f':SOURce:VOLTage:RANGe {rng:g}')
        keithley.source_voltage = 0.0
        applied_voltage[0] = 0.0

        keithley.enable_source()

        with open(filename, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(
                [f"# Measurement Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"])
            writer.writerow(
                [f"# Sweep Parameters: Start={start_v}V, Stop={stop_v}V, Steps={steps}, Delay={delay}s, Range={rng:g}V"])
            writer.writerow(["Timestamp (s)", "Applied Voltage (V)",
                            "Measured Current (A)", "Resistance (Ohm)"])

            start_time = time.time()
            for i, voltage in enumerate(voltage_sweep):
                target_v = float(voltage)
                # Ramp safely in <= 10 V steps from current voltage to target_v
                # (including 0 V -> start_v and any large step interval).
                ramp_keithley_voltage(
                    keithley, applied_voltage[0], target_v,
                    tracker=applied_voltage)
                time.sleep(delay)
                resistance, current = compute_current_from_resistance(
                    target_v, _read_resistance(keithley))
                timestamp = time.time() - start_time

                print(
                    f"Step {i+1}/{steps}: V={target_v:.3f} V, I={current:.4e} A, R={resistance:.4e} Ω")

                data_point = [
                    f"{timestamp:.3f}",
                    f"{target_v:.4e}",
                    f"{current:.4e}",
                    f"{resistance:.4e}"]
                results.append(data_point)
                writer.writerow(data_point)
                f.flush()
                os.fsync(f.fileno())

        print("\n--- I-V Sweep Complete ---")
        print(f"Data saved successfully to '{filename}'")

    except KeyboardInterrupt:
        print("\nI-V sweep stopped by user (Ctrl+C).")
    except VisaIOError:
        print("\n[VISA Connection Error]")
        print(f"Could not connect to the instrument at '{VISA_ADDRESS}'.")
        print("Please check the address, cable connections, and if the instrument is on.")
    except Exception as e:
        print(f"\n[An Unexpected Error Occurred] Details: {e}")

    finally:
        # --- 7. SAFELY SHUT DOWN (BaseException-proof raw HV-OFF fallback) ---
        if keithley:
            print("\nShutting down instrument...")
            graceful_ok = False
            try:
                if k_verified:
                    if applied_voltage[0] != 0.0:
                        ramp_keithley_voltage(
                            keithley, applied_voltage[0], 0.0,
                            tracker=applied_voltage)
                    keithley.shutdown()
                    keithley.write(":SYST:ZCH ON")
                    graceful_ok = True
            except BaseException as e:
                print(f"Warning: Keithley shutdown failed/interrupted: {e}")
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
                            print("Voltage source OFF and instrument is safe.")
                        else:
                            print("CRITICAL: Keithley 6517B :OUTP? did not confirm OFF!")
                finally:
                    adapter = getattr(keithley, "adapter", None)
                    if adapter is not None:
                        try:
                            adapter.close()
                        except BaseException:
                            pass

    # --- 8. PLOT RESULTS ---
    plot_results(results)


if __name__ == "__main__":
    main()
