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

import math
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


def main():
    """Main function to run the I-V experiment."""
    keithley = None
    results = []
    applied_voltage = [0.0]

    try:
        print("DEBUG: Calling get_sweep_parameters()")
        # Get sweep parameters from the user
        start_v, stop_v, steps, delay, filename = get_sweep_parameters()
        print(f"DEBUG: Parameters: start_v={start_v}, stop_v={stop_v}, steps={steps}, delay={delay}, filename={filename}")

        print("DEBUG: Calling np.linspace()")
        voltage_sweep = np.linspace(start_v, stop_v, steps)
        print("DEBUG: np.linspace successful.")

        # --- 2. CONNECT TO INSTRUMENT (V5 Logic) ---
        print(f"\nAttempting to connect to instrument at: {VISA_ADDRESS}")
        keithley = Keithley6517B(VISA_ADDRESS)
        print(f"DEBUG: Connected to instrument: {keithley.id}")
        print(f"Successfully connected to: {keithley.id}")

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
        keithley.write(':SYSTem:ZCORrect:ACQuire')
        time.sleep(5)
        print("Step 3: Disabling Zero Check mode...")
        keithley.write(':SYSTem:ZCHeck OFF')
        time.sleep(5)
        print("Step 4: Enabling Zero Correction...")
        keithley.write(':SYSTem:ZCORrect ON')
        time.sleep(5)
        print("Zero Correction Complete.")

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
                    target_v, keithley.resistance)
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

        print("\n--- I-V Sweep Complete ---")
        print(f"Data saved successfully to '{filename}'")

    except VisaIOError:
        print("\n[VISA Connection Error]")
        print(f"Could not connect to the instrument at '{VISA_ADDRESS}'.")
        print("Please check the address, cable connections, and if the instrument is on.")
    except ValueError:
        print("\n[Input Error] Please enter valid numbers for the sweep parameters.")
    except Exception as e:
        print(f"\n[An Unexpected Error Occurred] Details: {e}")

    finally:
        # --- 7. SAFELY SHUT DOWN (V5 Logic + Stepped HV Ramp-Down) ---
        if keithley:
            print("\nShutting down instrument...")
            try:
                if applied_voltage[0] != 0.0:
                    ramp_keithley_voltage(
                        keithley, applied_voltage[0], 0.0,
                        tracker=applied_voltage)
                keithley.shutdown()
                print("Voltage source OFF and instrument is safe.")
            except Exception as e:
                print(f"Warning: Keithley shutdown failed: {e}")
                try:
                    keithley.write(":SOUR:VOLT:LEV 0")
                except Exception:
                    pass
                try:
                    keithley.write(":OUTP OFF")
                except Exception:
                    pass
            finally:
                try:
                    keithley.adapter.close()
                except Exception:
                    pass

    # --- 8. PLOT RESULTS ---
    plot_results(results)


if __name__ == "__main__":
    main()
