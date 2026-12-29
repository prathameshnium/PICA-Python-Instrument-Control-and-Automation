'''
===============================================================================
 PROGRAM:      Integrated R-T Measurement Control

 PURPOSE:      Automate and log a Resistance vs. Temperature (R-T) measurement
               using a command-line interface.

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre

 VERSION:      3.1
 LAST EDITED:  19/09/2025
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
import pyvisa
import time
import csv
import matplotlib.pyplot as plt
import tkinter as tk
from tkinter import filedialog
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


def compute_current_from_resistance(source_voltage, raw_resistance):
    """Parse raw 6517B resistance, filter None/overflow to NaN, and preserve signed I = V/R."""
    resistance = float(raw_resistance) if raw_resistance is not None else float('nan')
    if not math.isfinite(resistance) or abs(resistance) >= K6517B_OVERFLOW:
        return float('nan'), float('nan')
    if resistance == 0.0:
        return 0.0, float('nan')
    return resistance, float(source_voltage) / resistance

try:
    from pymeasure.instruments.keithley import Keithley6517B
except ImportError:
    print("Error: The 'pymeasure' package is required but not found.")
    print("Please install it by running: pip install pymeasure")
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

# --- Configuration Constants ---
LAKESHORE_VISA = "GPIB1::12::INSTR"
KEITHLEY_VISA = "GPIB1::27::INSTR"

# Lakeshore hardware configuration
SENSOR_INPUT = 'A'      # Sensor input to monitor (A, B, C, or D)
HEATER_OUTPUT = 1       # Control output loop for the heater (1 or 2)
HEATER_RESISTANCE_CODE = 1  # 1=25Ω, 2=50Ω
MAX_HEATER_CURRENT_CODE = 2  # 1=0.707A, 2=1A, 3=1.414A, 4=1.732A

# --- Instrument Control Classes & Functions ---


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


class Lakeshore350:
    """A class to control the Lakeshore Model 350 Temperature Controller."""

    def __init__(self, visa_address):
        self.instrument = None
        try:
            print("Connecting to Lakeshore 350...")
            rm = pyvisa.ResourceManager()
            self.instrument = rm.open_resource(visa_address)
            self.instrument.timeout = 10000  # 10 second timeout
            idn = self.instrument.query('*IDN?').strip()
            if "MODEL350" not in idn.upper().replace(" ", ""):
                try:
                    self.instrument.close()
                finally:
                    self.instrument = None
                raise ConnectionError(
                    f"Instrument at {visa_address} answered {idn!r}, not a Lake Shore Model 350.")
            print(f"Successfully connected to: {idn}")
        except pyvisa.errors.VisaIOError as e:
            print(
                f"Connection Error: Could not connect to Lakeshore at {visa_address}")
            print(f"VISA Error: {e}")
            raise ConnectionError("Failed to connect to Lakeshore 350.") from e

    def reset_and_clear(self):
        # No *RST on a live Model 350: clear status and explicitly disarm Output 1.
        print("Clearing Lakeshore 350 status and disarming Output 1 (no *RST)...")
        self.instrument.write('*CLS')
        self.instrument.write(f'RANGE {HEATER_OUTPUT},0')
        self.instrument.write(f'RAMP {HEATER_OUTPUT},0,0')
        self.instrument.write(f'MOUT {HEATER_OUTPUT},0')
        time.sleep(0.5)

    def setup_heater(self, output, resistance_code, max_current_code):
        command = f'HTRSET {output},{resistance_code},{max_current_code},0,1'
        print(f"Setting up Lakeshore heater: {command}")
        self.instrument.write(command)
        # Closed-loop PID on Input A (verified LS350 command).
        self.instrument.write(f'OUTMODE {output},1,1,0')
        time.sleep(0.5)

    def setup_ramp(self, output, rate_k_per_min, ramp_on=True):
        on_off_state = 1 if ramp_on else 0
        command = f'RAMP {output},{on_off_state},{rate_k_per_min}'
        print(f"Setting ramp parameters: {command}")
        self.instrument.write(command)
        time.sleep(0.5)

    def start_ramp(self, output, target_k, rate_k_per_min, heater_range='medium',
                   current_temperature=None):
        """Verified LS350 ramp order: RAMP off -> pin SETP to T now -> RAMP on -> SETP target -> RANGE."""
        rate = abs(float(rate_k_per_min))
        if not math.isfinite(rate) or not (0.001 <= rate <= 100):
            raise ValueError(
                f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate_k_per_min}")
        t_now = float(self.get_temperature(SENSOR_INPUT)
                      if current_temperature is None else current_temperature)
        if not math.isfinite(t_now) or not (0 < t_now < 1000):
            raise RuntimeError(f"Cannot start ramp from invalid temperature {t_now} K.")
        self.instrument.write(f'RAMP {output},0,0')
        self.instrument.write(f'SETP {output},{t_now:.3f}')
        time.sleep(0.15)
        self.instrument.write(f'RAMP {output},1,{rate:g}')
        self.instrument.write(f'SETP {output},{target_k}')
        self.set_heater_range(output, heater_range)

    def set_setpoint(self, output, temperature_k):
        command = f'SETP {output},{temperature_k}'
        print(f"Setting setpoint: {command}")
        self.instrument.write(command)

    def set_heater_range(self, output, heater_range):
        range_map = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}
        if heater_range.lower() not in range_map:
            raise ValueError(
                "Invalid heater range. Must be 'off', 'low', 'medium', or 'high'.")
        range_code = range_map[heater_range.lower()]
        command = f'RANGE {output},{range_code}'
        # To avoid spamming the console, we'll only print this when it's a meaningful change
        # print(f"Setting heater range: {command}")
        self.instrument.write(command)

    def get_temperature(self, sensor):
        try:
            temp_str = self.instrument.query(f'KRDG? {sensor}').strip()
            return float(temp_str)
        except (pyvisa.errors.VisaIOError, ValueError) as e:
            print(
                f"Warning: Could not read temperature from sensor {sensor}. Error: {e}")
            return float('nan')

    def get_reading_status(self, sensor=SENSOR_INPUT):
        """RDGST? <sensor> -> bit-weighted reading status (0 = good)."""
        if not self.instrument:
            return 0
        try:
            return int(float(self.instrument.query(f'RDGST? {sensor}').strip()))
        except (pyvisa.errors.VisaIOError, ValueError):
            return 1

    def get_heater_output(self, output):
        try:
            output_str = self.instrument.query(f'HTR? {output}').strip()
            return float(output_str)
        except (pyvisa.errors.VisaIOError, ValueError) as e:
            print(
                f"Warning: Could not read heater output {output}. Error: {e}")
            return float('nan')

    def get_heater_status(self, output=HEATER_OUTPUT):
        """HTRST? <output> -> integer heater error code (0 = no error)."""
        if not self.instrument:
            return 0
        try:
            return int(float(self.instrument.query(f'HTRST? {output}').strip()))
        except (pyvisa.errors.VisaIOError, ValueError):
            return -1

    def close(self):
        if self.instrument:
            print("\n--- Safely shutting down Lakeshore ---")
            try:
                print("Turning off heater...")
                try:
                    self.set_heater_range(HEATER_OUTPUT, 'off')
                except Exception as e:
                    print(f"Warning: Lakeshore RANGE {HEATER_OUTPUT},0 failed: {e}")
                try:
                    self.instrument.write(f'RAMP {HEATER_OUTPUT},0,0')
                except Exception as e:
                    print(f"Warning: Lakeshore RAMP {HEATER_OUTPUT},0,0 failed: {e}")
                try:
                    rng_back = int(float(self.instrument.query(f'RANGE? {HEATER_OUTPUT}').strip()))
                    if rng_back != 0:
                        self.set_heater_range(HEATER_OUTPUT, 'off')
                        rng_back = int(float(self.instrument.query(f'RANGE? {HEATER_OUTPUT}').strip()))
                        if rng_back != 0:
                            print(f"CRITICAL: Lakeshore heater off not confirmed: "
                                  f"RANGE? {HEATER_OUTPUT} still {rng_back}!")
                except Exception as e:
                    print(f"CRITICAL: Lakeshore heater off not confirmed "
                          f"(RANGE? {HEATER_OUTPUT} readback failed: {e})")
                time.sleep(0.5)
                self.instrument.close()
                print("Lakeshore VISA connection closed.")
            except Exception as e:
                print(f"Error during Lakeshore shutdown: {e}")
            finally:
                self.instrument = None


def get_user_parameters():
    """Prompts the user for all experiment parameters and validates them."""
    print("\n--- Experiment Configuration ---")
    while True:
        try:
            start_temp = float(input("Enter START temperature (K): "))
            end_temp = float(input("Enter END temperature (K): "))
            rate = float(input("Enter ramp rate (K/min): "))
            safety_cutoff = float(
                input("Enter SAFETY CUTOFF temperature (K): "))
            print("-" * 20)
            source_voltage = float(
                input("Enter Keithley SOURCE voltage for R measurement (V): "))
            delay = float(
                input("Enter Keithley settling delay between points (s): "))

            if not all(math.isfinite(x) for x in (
                    start_temp, end_temp, rate, safety_cutoff, source_voltage, delay)):
                print("\nError: All parameters must be finite numbers. Please try again.")
                continue
            if not (start_temp < end_temp < safety_cutoff):
                print(
                    "\nError: Temperatures must be in ascending order (start < end < cutoff). Please try again.")
                continue
            if not (0.001 <= rate <= 100):
                print("\nError: Ramp rate must be 0.001-100 K/min. Please try again.")
                continue
            if abs(source_voltage) > K6517B_MAX_VOLTAGE_V:
                print(f"\nError: Source voltage must be within ±{K6517B_MAX_VOLTAGE_V:g} V. Please try again.")
                continue
            if delay < 0:
                print("\nError: Settling delay cannot be negative. Please try again.")
                continue

            return start_temp, end_temp, rate, safety_cutoff, source_voltage, delay
        except ValueError:
            print("\nInvalid input. Please enter numeric values only.")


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


def perform_keithley_zero_check(keithley):
    """Performs the zero check and correction procedure on the Keithley 6517B."""
    print("\n--- Starting Keithley Zero Correction ---")
    keithley.reset()
    keithley.measure_resistance()
    print("Step 1: Enabling Zero Check mode (shorts the input)...")
    keithley.write(':SYSTem:ZCHeck ON')
    time.sleep(2)
    print("Step 2: Acquiring zero correction value...")
    missed = acquire_zero_correction(keithley)
    time.sleep(3)
    print("Step 3: Disabling Zero Check mode...")
    keithley.write(':SYSTem:ZCHeck OFF')
    time.sleep(1)
    print("Step 4: Enabling Zero Correction for all measurements...")
    keithley.write(':SYSTem:ZCORrect ON')
    time.sleep(1)
    problem = zero_correction_problem(keithley, missed)
    print(ZERO_CORRECTION_WARNING.format(problem) if problem else "Zero Correction Complete.")

# --- Main Program Execution ---


def stabilize_temperature(lakeshore, target_temp, safety_cutoff=None):
    """Actively controls the heater to reach and stabilize at the target temperature."""
    print(f"\nMoving to start temperature of {target_temp} K using active control...")
    consecutive_invalid = 0
    latched_htr_err = 0
    while True:
        current_temp = lakeshore.get_temperature(SENSOR_INPUT)
        rd_status = lakeshore.get_reading_status(SENSOR_INPUT)
        if hasattr(lakeshore, 'get_heater_status'):
            try:
                htr_code = lakeshore.get_heater_status(HEATER_OUTPUT)
                if isinstance(htr_code, int) and htr_code != 0 and htr_code != latched_htr_err:
                    latched_htr_err = htr_code
                    print(f"\nWARNING: Lakeshore HTRST? {HEATER_OUTPUT} = {htr_code}")
            except Exception:
                pass
        temp_finite = (current_temp is not None and math.isfinite(current_temp))

        if (safety_cutoff is not None and temp_finite
                and current_temp >= safety_cutoff):
            print(
                f"\nCRITICAL: Safety cutoff reached during stabilization at "
                f"{current_temp:.4f} K (RDGST={rd_status})! Turning heater OFF.")
            try:
                lakeshore.set_heater_range(HEATER_OUTPUT, 'off')
                if getattr(lakeshore, 'instrument', None) is not None:
                    lakeshore.instrument.write(f'RAMP {HEATER_OUTPUT},0,0')
            except Exception:
                pass
            raise RuntimeError(
                f"Safety cutoff reached during stabilization at {current_temp:.4f} K")

        if rd_status != 0 or not temp_finite:
            consecutive_invalid += 1
            print(
                f"Warning: Invalid temperature reading ({current_temp} K, "
                f"RDGST={rd_status}, {consecutive_invalid} in a row); "
                "holding heater OFF.", end='\r')
            lakeshore.set_heater_range(HEATER_OUTPUT, 'off')
            # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
            # it does not make sense for our setups. A sensor or controller can give bad
            # readings for a while and then recover, and a stop throws away a good run.
            # Bad readings are only logged and flagged. While they last the software
            # cutoff cannot see the temperature, so check the heater if this is logged.
            time.sleep(2)
            continue
        consecutive_invalid = 0

        if current_temp > target_temp + 0.2:  # System is too warm
            print(f"Cooling... Current: {current_temp:.4f} K > Target: {target_temp} K", end='\r')
            lakeshore.set_heater_range(HEATER_OUTPUT, 'off')
        else:  # System is too cold or within tolerance
            print(f"Heating... Current: {current_temp:.4f} K <= Target: {target_temp} K", end='\r')
            # Always update SETP BEFORE energizing RANGE
            lakeshore.set_setpoint(HEATER_OUTPUT, target_temp)
            lakeshore.set_heater_range(HEATER_OUTPUT, 'medium')

        if abs(current_temp - target_temp) < 0.1:  # Stabilization tolerance
            print(f"\nStabilized at {current_temp:.4f} K. Waiting 5 seconds before starting ramp.")
            time.sleep(5)
            break
        time.sleep(2)


def run_measurement_loop(lakeshore, keithley, filename, end_temp, safety_cutoff, source_voltage, delay):
    """Runs the main data acquisition loop, logging data and updating the plot."""
    plt.ion()
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 8))
    fig.suptitle('Live R-T Measurement', fontsize=16)
    line1, = ax1.plot([], [], 'b-o', markersize=3)
    ax1.set_xlabel('Elapsed Time (s)')
    ax1.set_ylabel('Temperature (K)')
    ax1.set_title('Temperature Ramp Profile')
    ax1.grid(True, linestyle=':')
    line2, = ax2.plot([], [], 'r-s', markersize=3)
    ax2.set_xlabel('Temperature (K)')
    ax2.set_ylabel('Resistance (Ω)')
    ax2.set_title('Resistance vs. Temperature')
    ax2.grid(True, linestyle=':')
    ax2.set_yscale('log')
    fig.tight_layout(rect=[0, 0.03, 1, 0.95])
    time_data, temp_data, res_data = [], [], []

    start_time = time.time()

    with open(filename, 'w', newline='') as file:
        writer = csv.writer(file)
        writer.writerow(["Timestamp", "Elapsed Time (s)", "Temperature (K)", "Heater Output (%)",
                         "Applied Voltage (V)", "Measured Current (A)", "Resistance (Ohm)",
                         "LS350 Reading Status"])
        file.flush()
        os.fsync(file.fileno())

    consecutive_invalid = 0
    latched_htr_err = 0
    while True:
        elapsed_time = time.time() - start_time
        current_temp = lakeshore.get_temperature(SENSOR_INPUT)
        rd_status = lakeshore.get_reading_status(SENSOR_INPUT)
        heater_output = lakeshore.get_heater_output(HEATER_OUTPUT)
        if hasattr(lakeshore, 'get_heater_status'):
            try:
                htr_code = lakeshore.get_heater_status(HEATER_OUTPUT)
                if isinstance(htr_code, int) and htr_code != 0 and htr_code != latched_htr_err:
                    latched_htr_err = htr_code
                    print(f"\nWARNING: Lakeshore HTRST? {HEATER_OUTPUT} = {htr_code}")
            except Exception:
                pass

        time.sleep(delay)
        resistance, current = compute_current_from_resistance(
            source_voltage, _read_resistance(keithley))

        status_str = (
            f"Time: {elapsed_time:7.2f}s | "
            f"Temp: {current_temp:8.4f}K | "
            f"Resistance: {resistance:9.3e} Ω"
        )
        print(status_str, end='\r')

        with open(filename, 'a', newline='') as file:
            writer = csv.writer(file)
            writer.writerow([
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                f"{elapsed_time:.2f}", f"{current_temp:.4f}", f"{heater_output:.2f}",
                f"{source_voltage:.4e}", f"{current:.4e}", f"{resistance:.4e}",
                rd_status
            ])
            file.flush()
            os.fsync(file.fileno())

        time_data.append(elapsed_time)
        temp_data.append(current_temp)
        res_data.append(resistance)

        line1.set_data(time_data, temp_data)
        ax1.relim()
        ax1.autoscale_view()
        line2.set_data(temp_data, res_data)
        ax2.relim()
        ax2.autoscale_view()
        fig.canvas.draw()
        fig.canvas.flush_events()

        temp_finite = (current_temp is not None and math.isfinite(current_temp))
        # Always enforce safety cutoff for ANY finite temperature reading,
        # even if RDGST? has an overrange bit set.
        if temp_finite and current_temp >= safety_cutoff:
            print(
                f"\n\n!!! CRITICAL: SAFETY CUTOFF REACHED at {current_temp:.4f} K "
                f"(RDGST={rd_status}, Limit: {safety_cutoff} K) !!!")
            try:
                lakeshore.set_heater_range(HEATER_OUTPUT, 'off')
                if getattr(lakeshore, 'instrument', None) is not None:
                    lakeshore.instrument.write(f'RAMP {HEATER_OUTPUT},0,0')
            except Exception:
                pass
            break

        if rd_status != 0 or not temp_finite:
            consecutive_invalid += 1
            # No stop on repeated bad readings here either: see the note above.
        else:
            consecutive_invalid = 0
            if current_temp >= end_temp:
                print(f"\n\nTarget temperature of {end_temp} K reached.")
                break

        time.sleep(2)


def main():
    """Main function to run the R-T experiment."""
    root = tk.Tk()
    root.withdraw()
    try:
        filename = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Select file to save Resistance-Temperature data"
        )
    finally:
        root.destroy()
    if not filename:
        print("No file selected. Exiting.")
        return

    params = get_user_parameters()
    start_temp, end_temp, rate, safety_cutoff, source_voltage, delay = params

    lakeshore = None
    keithley = None
    k_verified = False
    applied_voltage = [0.0]
    try:
        # --- Initialize Instruments ---
        lakeshore = Lakeshore350(LAKESHORE_VISA)
        lakeshore.reset_and_clear()
        lakeshore.setup_heater(
            HEATER_OUTPUT,
            HEATER_RESISTANCE_CODE,
            MAX_HEATER_CURRENT_CODE)

        print(f"\nAttempting to connect to Keithley at: {KEITHLEY_VISA}")
        # The line feeds matter: without them the lab 6517B sent
        # characters twice, digits too (29 Dec 2026).
        keithley = Keithley6517B(
            KEITHLEY_VISA, read_termination='\n', write_termination='\n')
        k_idn = str(keithley.id or "").strip()
        if not k_idn.upper().startswith(tuple(
                "KEITHLEY INSTRUMENTS INC.,MODEL 6517" + end for end in ("B,", "A,", ","))):
            raise ConnectionError(
                f"Instrument at {KEITHLEY_VISA} answered {k_idn!r}, not a Keithley 6517B.")
        k_verified = True
        print(f"Successfully connected to: {k_idn}")
        perform_keithley_zero_check(keithley)
        source_voltage = validate_source_voltage(source_voltage)
        rng = source_range_for(source_voltage)
        keithley.write(f':SOURce:VOLTage:RANGe {rng:g}')
        keithley.source_voltage = 0.0
        applied_voltage[0] = 0.0
        keithley.resistance_nplc = 1
        keithley.enable_source()
        if source_voltage != 0.0:
            ramp_keithley_voltage(
                keithley, 0.0, source_voltage, tracker=applied_voltage)
        print(f"\nKeithley source enabled and ramped to {source_voltage} V (range {rng:g} V).")

        # --- Setup Live Plot ---
        plt.ion()
        try:
            stabilize_temperature(lakeshore, start_temp, safety_cutoff=safety_cutoff)
        except TypeError as exc:
            if "safety_cutoff" in str(exc):
                stabilize_temperature(lakeshore, start_temp)
            else:
                raise

        # --- Start Ramp and Data Logging ---
        lakeshore.start_ramp(HEATER_OUTPUT, end_temp, rate, heater_range='medium')
        print(f"Ramp started towards {end_temp} K at {rate} K/min.")
        run_measurement_loop(lakeshore, keithley, filename, end_temp, safety_cutoff, source_voltage, delay)

    except ConnectionError as e:
        print(f"\nCould not start experiment due to a connection failure: {e}")
    except KeyboardInterrupt:
        print("\n\nExperiment stopped by user (Ctrl+C).")
    except Exception as e:
        print(f"\n\nAn unexpected error occurred: {e}")
    finally:
        # --- Guaranteed Safe Shutdown (nested finally + BaseException-proof) ---
        print("\n--- Initiating Safe Shutdown of All Instruments ---")
        try:
            if lakeshore:
                try:
                    lakeshore.close()
                except BaseException as e:
                    print(f"Warning: Lakeshore shutdown failed/interrupted: {e}")
        finally:
            if keithley:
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
                                print("Keithley voltage source is OFF and connection is closed.")
                            else:
                                print("CRITICAL: Keithley 6517B :OUTP? did not confirm OFF!")
                    finally:
                        adapter = getattr(keithley, "adapter", None)
                        if adapter is not None:
                            try:
                                adapter.close()
                            except BaseException:
                                pass

        plt.ioff()
        print(f"\nExperiment finished. Data saved to '{filename}'.")
        print("Plot window can now be closed.")
        plt.show()


if __name__ == "__main__":
    main()
