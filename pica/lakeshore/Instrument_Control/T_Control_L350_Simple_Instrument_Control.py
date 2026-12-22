'''
# Name:         Interfacing Lakeshore 350 Temperature Controller
# Purpose:      Automate and log a linear temperature ramp with live plotting.
'''
import pyvisa
import math
import os
import time
import csv
import matplotlib.pyplot as plt
import tkinter as tk
from tkinter import filedialog
from datetime import datetime

# --- Configuration Constants ---
VISA_ADDRESS = "GPIB1::12::INSTR"
SENSOR_INPUT = 'A'        # Sensor input to monitor (A, B, C, or D)
HEATER_OUTPUT = 1         # Control output loop for the heater (1 or 2)
MAX_INVALID_READINGS = 10
DEFAULT_STABILIZE_TIMEOUT_S = 3600.0


class Lakeshore350:
    """A class to control the Lakeshore Model 350 Temperature Controller."""

    MODEL_TOKENS = ("MODEL350", "MODEL 350")

    def __init__(self, visa_address, resource_manager=None):
        """
        Initializes the connection to the instrument and verifies *IDN?.
        Args:
            visa_address (str): The VISA resource string for the instrument.
        """
        self.instrument = None
        self.idn = ""
        self.heater_off_confirmed = False
        try:
            print("Connecting to instrument...")
            rm = resource_manager or pyvisa.ResourceManager()
            inst = rm.open_resource(visa_address)
            try:
                inst.timeout = 10000  # 10 second timeout
                idn = inst.query('*IDN?').strip()
            except Exception:
                try:
                    inst.close()
                except Exception:
                    pass
                raise
            norm_idn = idn.upper().replace(' ', '')
            if not any(tok.replace(' ', '') in norm_idn for tok in self.MODEL_TOKENS):
                try:
                    inst.close()
                except Exception:
                    pass
                raise ConnectionError(
                    f"Instrument at {visa_address} is not a Lake Shore Model 350: {idn!r}"
                )
            self.instrument = inst
            self.idn = idn
            print(f"Successfully connected to: {idn}")
        except pyvisa.errors.VisaIOError as e:
            print(
                f"Connection Error: Could not connect to instrument at {visa_address}")
            print(f"VISA Error: {e}")
            print("Please check the address, connections, and VISA installation.")
            raise ConnectionError("Failed to connect to Lakeshore 350.") from e

    def reset_and_clear(self):
        """Clears the status registers without sending *RST (preserves live config)."""
        print("Clearing instrument status registers (*CLS; no *RST)...")
        self.instrument.write('*CLS')
        time.sleep(0.5)

    def setup_heater(self, output, resistance_code, max_current_code):
        """
        Configures the heater parameters using the HTRSET command.

        Args:
            output (int): The heater output to configure (e.g., 1 or 2).
            resistance_code (int): Code for heater resistance (1=25Ω, 2=50Ω).
            max_current_code (int): Code for max current limit.
        """
        # Command format for 350: HTRSET <output>,<resistance>,<max current>,<max user current>,<display>
        # We'll use 0 for max user current and 1 for current display.
        command = f'HTRSET {output},{resistance_code},{max_current_code},0,1'
        print(f"Setting up heater: {command}")
        self.instrument.write(command)
        time.sleep(0.5)

    def setup_ramp(self, output, rate_k_per_min, ramp_on=True):
        """
        Configures the setpoint ramp feature for linear temperature changes.

        Args:
            output (int): The control loop output (e.g., 1 or 2).
            rate_k_per_min (float): The desired ramp rate in Kelvin per minute.
            ramp_on (bool): True to enable ramping, False to disable.
        """
        on_off_state = 1 if ramp_on else 0
        command = f'RAMP {output},{on_off_state},{rate_k_per_min}'
        print(f"Setting ramp parameters: {command}")
        self.instrument.write(command)
        time.sleep(0.5)

    def set_setpoint(self, output, temperature_k):
        """
        Sets the target temperature setpoint.

        Args:
            output (int): The control loop output.
            temperature_k (float): The target temperature in Kelvin.
        """
        command = f'SETP {output},{temperature_k}'
        print(f"Setting setpoint: {command}")
        self.instrument.write(command)

    def set_heater_range(self, output, heater_range):
        """
        Sets the heater range, which enables or disables the heater output.

        Args:
            output (int): The heater output (1 or 2).
            heater_range (str): 'off', 'low', 'medium', 'high'.
        """
        range_map = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}
        if heater_range.lower() not in range_map:
            raise ValueError(
                "Invalid heater range. Must be 'off', 'low', 'medium', or 'high'.")

        range_code = range_map[heater_range.lower()]
        command = f'RANGE {output},{range_code}'
        print(f"Setting heater range: {command}")
        self.instrument.write(command)

    def get_temperature(self, sensor):
        """
        Queries the temperature from a specified sensor.

        Args:
            sensor (str): The sensor input ('A', 'B', 'C', or 'D').

        Returns:
            float: The temperature in Kelvin, or float('nan') on error/invalid reading.
        """
        try:
            temp_str = self.instrument.query(f'KRDG? {sensor}').strip()
            val = float(temp_str)
            if not math.isfinite(val) or val <= 0.0:
                print(
                    f"Warning: Non-finite or non-positive temperature from sensor {sensor}: {temp_str!r}")
                return float('nan')
            return val
        except (pyvisa.errors.VisaIOError, ValueError, Exception) as e:
            print(
                f"Warning: Could not read temperature from sensor {sensor}. Error: {e}")
            return float('nan')  # Return Not-a-Number on error

    def get_heater_output(self, output):
        """
        Queries the current heater output percentage.

        Args:
            output (int): The heater output to query.

        Returns:
            float: Heater output in percent, or float('nan') on error.
        """
        try:
            output_str = self.instrument.query(f'HTR? {output}').strip()
            return float(output_str)
        except (pyvisa.errors.VisaIOError, ValueError, Exception) as e:
            print(
                f"Warning: Could not read heater output {output}. Error: {e}")
            return float('nan')

    def stop_ramp(self, output=HEATER_OUTPUT):
        """Turn heater OFF first (with retry + RANGE? verify), then disable RAMP.

        Returns True iff RANGE? readback confirmed 0.
        """
        if not self.instrument:
            self.heater_off_confirmed = False
            return False
        confirmed = False
        for attempt in range(2):
            try:
                self.instrument.write(f'RANGE {output},0')
                time.sleep(0.2)
                rb = int(float(self.instrument.query(f'RANGE? {output}').strip()))
                if rb == 0:
                    confirmed = True
                    break
                print(f"Warning: RANGE? {output} read back {rb} (expected 0).")
            except Exception as e:
                print(f"Warning: RANGE {output},0 attempt {attempt + 1} failed: {e}")
            if attempt == 0:
                try:
                    if hasattr(self.instrument, 'clear'):
                        self.instrument.clear()
                except Exception:
                    pass
                time.sleep(0.2)
        try:
            self.instrument.write(f'RAMP {output},0,0')
        except Exception as e:
            print(f"Warning: RAMP {output},0,0 failed: {e}")
        self.heater_off_confirmed = confirmed
        if not confirmed:
            print(f"CRITICAL WARNING: Could NOT confirm heater output {output} is OFF! Check front panel.")
        return confirmed

    def close(self):
        """Safely shuts down the heater (RANGE 1,0 verified, then RAMP 1,0,0) and closes VISA."""
        confirmed = False
        if self.instrument:
            print("\n--- Safely shutting down instrument ---")
            try:
                print("Turning off heater...")
                confirmed = self.stop_ramp(HEATER_OUTPUT)
                time.sleep(0.2)
                self.instrument.close()
                print("VISA connection closed.")
            except Exception as e:
                print(f"Error during shutdown: {e}")
            finally:
                self.instrument = None
        return confirmed


def get_user_parameters():
    """Prompts the user for experiment parameters and validates them."""
    while True:
        try:
            start_temp = float(input("Enter START temperature (K): "))
            end_temp = float(input("Enter END temperature (K): "))
            rate = float(input("Enter ramp rate (K/min): "))
            safety_cutoff = float(
                input("Enter SAFETY CUTOFF temperature (K): "))

            if not all(math.isfinite(v) for v in (start_temp, end_temp, rate, safety_cutoff)):
                print("Error: All parameters must be finite numbers. Please try again.")
                continue
            if not (0.0 < start_temp < end_temp < safety_cutoff):
                print(
                    "Error: Temperatures must be positive and in ascending order (0 < start < end < cutoff). Please try again.")
                continue
            if not (0.001 <= rate <= 100.0):
                print("Error: Ramp rate must be between 0.001 and 100 K/min. Please try again.")
                continue
            return start_temp, end_temp, rate, safety_cutoff
        except ValueError:
            print("Invalid input. Please enter numeric values.")


def _get_filename_from_user():
    root = tk.Tk()
    try:
        root.withdraw()
        filename = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Select file to save temperature data"
        )
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    if not filename:
        print("No file selected. Exiting.")
        return None
    return filename


def _initialize_instrument_and_plot(start_temp):
    controller = Lakeshore350(VISA_ADDRESS)
    controller.reset_and_clear()
    # Do NOT overwrite the cryostat's HTRSET configuration unconditionally.

    plt.ion()
    fig, ax = plt.subplots()
    line, = ax.plot([], [], 'r-o')
    ax.set_xlabel('Elapsed Time (s)')
    ax.set_ylabel('Temperature (K)')
    ax.set_title('Live Temperature Ramp')
    ax.grid(True)
    time_data, temp_data = [], []
    return controller, fig, ax, line, time_data, temp_data


def _stabilize_temperature(
        controller, start_temp, safety_cutoff=None,
        timeout_s=DEFAULT_STABILIZE_TIMEOUT_S, max_invalid=MAX_INVALID_READINGS):
    if not (math.isfinite(start_temp) and start_temp > 0.0):
        raise ValueError(f"Invalid start temperature: {start_temp}")
    if safety_cutoff is not None and not math.isfinite(safety_cutoff):
        raise ValueError(f"Invalid safety cutoff: {safety_cutoff}")

    print(f"\nMoving to start temperature of {start_temp} K...")
    controller.setup_ramp(HEATER_OUTPUT, 0, ramp_on=False)
    controller.set_setpoint(HEATER_OUTPUT, start_temp)
    controller.set_heater_range(HEATER_OUTPUT, 'medium')

    invalid_count = 0
    t_start = time.monotonic()
    while True:
        current_temp = controller.get_temperature(SENSOR_INPUT)
        if not math.isfinite(current_temp) or current_temp <= 0.0:
            invalid_count += 1
            print(
                f"\nWarning: Invalid temperature reading ({invalid_count}/{max_invalid}) during stabilization."
            )
            if invalid_count >= max_invalid:
                controller.stop_ramp(HEATER_OUTPUT)
                raise RuntimeError(
                    f"Aborted stabilization after {invalid_count} consecutive invalid/non-finite readings."
                )
            time.sleep(2)
            continue

        invalid_count = 0
        print(f"Stabilizing... Current Temp: {current_temp:.4f} K", end='\r')

        if safety_cutoff is not None and current_temp >= safety_cutoff:
            controller.stop_ramp(HEATER_OUTPUT)
            raise RuntimeError(
                f"SAFETY CUTOFF REACHED during stabilization: {current_temp:.4f} K >= {safety_cutoff} K"
            )

        if abs(current_temp - start_temp) < 0.1:
            print(f"\nStabilized at {start_temp} K.")
            break

        if timeout_s is not None and (time.monotonic() - t_start) > timeout_s:
            controller.stop_ramp(HEATER_OUTPUT)
            raise TimeoutError(
                f"Stabilization timed out after {timeout_s:.0f} s (last T={current_temp:.4f} K)."
            )
        time.sleep(2)


def _start_ramp_and_log_header(controller, end_temp, rate, filename):
    heating_on = 1
    if heating_on:
        controller.setup_ramp(HEATER_OUTPUT, rate)
        controller.set_setpoint(HEATER_OUTPUT, end_temp)
        print(f"Ramp started towards {end_temp} K at {rate} K/min.")
    else:
        print("Heating is disabled by variable. Exiting.")
        return False

    with open(filename, 'w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(["Timestamp", "Elapsed Time (s)", "Temperature (K)", "Heater Output (%)"])
        file.flush()
        try:
            os.fsync(file.fileno())
        except (OSError, TypeError, ValueError, AttributeError):
            pass
    return True


def _run_experiment_loop(
        controller, start_time, filename, safety_cutoff, end_temp,
        fig, ax, line, time_data, temp_data, last_temp, last_time,
        max_invalid=MAX_INVALID_READINGS):
    if not (math.isfinite(safety_cutoff) and math.isfinite(end_temp)):
        controller.stop_ramp(HEATER_OUTPUT)
        raise ValueError("safety_cutoff and end_temp must be finite numbers.")

    invalid_count = 0
    while True:
        now_t = time.time()
        elapsed_time = now_t - start_time
        current_temp = controller.get_temperature(SENSOR_INPUT)
        heater_output = controller.get_heater_output(HEATER_OUTPUT)

        if not math.isfinite(current_temp) or current_temp <= 0.0:
            invalid_count += 1
            print(
                f"\nWarning: Invalid/non-finite temperature reading ({invalid_count}/{max_invalid})."
            )
            if invalid_count >= max_invalid:
                controller.stop_ramp(HEATER_OUTPUT)
                raise RuntimeError(
                    f"Aborted ramp after {invalid_count} consecutive invalid/non-finite readings."
                )
            time.sleep(2)
            continue

        invalid_count = 0
        inst_rate = 0.0
        dt = now_t - last_time
        if elapsed_time > 0 and dt > 0.1 and math.isfinite(last_temp):
            rate_k_per_s = (current_temp - last_temp) / dt
            inst_rate = rate_k_per_s * 60
        last_temp, last_time = current_temp, now_t

        status_str = (
            f"Time: {elapsed_time:8.2f}s | "
            f"Temp: {current_temp:8.4f}K | "
            f"Rate: {inst_rate:6.3f}K/min | "
            f"Heater: {heater_output:5.1f}%"
        )
        print(status_str, end='\r')

        try:
            with open(filename, 'a', newline='', encoding='utf-8') as file:
                writer = csv.writer(file)
                writer.writerow([datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                                 f"{elapsed_time:.2f}",
                                 f"{current_temp:.4f}",
                                 f"{heater_output:.2f}"])
                file.flush()
                try:
                    os.fsync(file.fileno())
                except (OSError, TypeError, ValueError, AttributeError):
                    pass
        except OSError as e:
            print(f"\nWarning: CSV write failed: {e}")

        time_data.append(elapsed_time)
        temp_data.append(current_temp)
        line.set_data(time_data, temp_data)
        ax.relim()
        ax.autoscale_view()
        fig.canvas.draw()
        fig.canvas.flush_events()

        if current_temp >= safety_cutoff:
            print(f"\n!!! SAFETY CUTOFF REACHED at {current_temp:.4f} K (Limit: {safety_cutoff} K) !!!")
            break

        if current_temp >= end_temp:
            print(f"\nTarget temperature of {end_temp} K reached.")
            break

        time.sleep(2)


def _safe_shutdown(controller):
    if controller:
        controller.close()
    plt.ioff()
    print("\nExperiment finished. Plot window can be closed.")
    plt.show()


def main():
    start_temp, end_temp, rate, safety_cutoff = get_user_parameters()
    if start_temp is None:
        return

    filename = _get_filename_from_user()
    if filename is None:
        return

    controller, fig, ax, line, time_data, temp_data = _initialize_instrument_and_plot(
        start_temp)

    try:
        _stabilize_temperature(controller, start_temp, safety_cutoff=safety_cutoff)

        if not _start_ramp_and_log_header(controller, end_temp, rate, filename):
            return

        start_time = time.time()
        last_temp = start_temp
        last_time = start_time

        _run_experiment_loop(controller, start_time, filename, safety_cutoff, end_temp,
                             fig, ax, line, time_data, temp_data, last_temp, last_time)

    except KeyboardInterrupt:
        print("\nExperiment stopped by user.")
    except Exception as e:
        print(f"\nAn error occurred: {e}")
        import traceback
        traceback.print_exc()
    finally:
        _safe_shutdown(controller)


if __name__ == "__main__":
    main()