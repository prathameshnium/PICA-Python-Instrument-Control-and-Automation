"""
Module: Delta_K6221_K2182_L350_T_Sensing_Backend_v1.py
Purpose: GUI module for Delta K6221 K2182 L350 T Sensing Backend v1.
"""

# WARNING: despite "T_Sensing" in the file name, this script is NOT passive.
# It sends *RST to the Lakeshore 350, which resets the settings of all its
# outputs, and then ramps the Output 1 heater towards RAMP_TARGET_K (310 K).
# Do not run it while another program or the front panel is controlling the
# temperature. For passive sensing use Delta_RT_K6221_K2182_L350_Sensing_GUI.py.

import math
import os
import pyvisa
import time

# --- Configuration ---
# Centralized configuration for easy modification.
KEITHLEY_6221_ADDRESS = "GPIB1::13::INSTR"
LAKESHORE_350_ADDRESS = "GPIB1::12::INSTR"
DELTA_CURRENT = 0.002  # Delta current in Amps
OUTPUT_FILENAME = 'Delta_Lakeshore_Data.csv'
TEMPERATURE_LIMIT = 302.5  # Temperature in Kelvin to stop the measurement
RAMP_TARGET_K = 310        # LS350 Output 1 setpoint at the end of the ramp
RAMP_RATE_K_MIN = 2        # K/min
HEATER_RANGE = 4           # LS350 Output 1 range (0 = off, 5 = highest)


def check_model(instrument, model):
    """Return *IDN?; raise unless its model field is `model` (before any write)."""
    idn = str(instrument.query('*IDN?')).strip()
    field = idn.upper().replace(" ", "").split(",")
    if f"MODEL{model}" not in (field[1] if len(field) > 1 else field[0]):
        raise RuntimeError(f"'{idn}' is not a Model {model}. Check the GPIB addresses.")
    return idn


def start_heater_ramp(lakeshore, target_k, rate_k_min, heater_range):
    """Ramp Output 1 (closed loop on input A) from the present temperature.

    Every one of these Model 350 commands needs the output number. The
    setpoint is pinned to T now with the ramp off, so that the target written
    last is approached at the ramp rate and not at full power."""
    t_now = float(lakeshore.query('KRDG? A').strip())
    if int(float(lakeshore.query('RDGST? A').strip())) != 0 or not 0 < t_now < 1000:
        raise RuntimeError(f"Input A reading is not valid ({t_now} K); heater not started.")
    lakeshore.write('OUTMODE 1,1,1,0')
    lakeshore.write('RAMP 1,0,0')
    lakeshore.write(f'SETP 1,{t_now:.3f}')
    time.sleep(0.2)
    lakeshore.write(f'RAMP 1,1,{rate_k_min}')
    lakeshore.write(f'SETP 1,{target_k}')
    lakeshore.write(f'RANGE 1,{heater_range}')


def heater_off(lakeshore):
    """RANGE 1,0, read back, with one retry. Returns True once confirmed."""
    for attempt in range(2):
        try:
            if attempt:
                lakeshore.clear()
            lakeshore.write('RANGE 1,0')
            if int(float(lakeshore.query('RANGE? 1').strip())) == 0:
                return True
        except Exception as e:
            print(f"Warning: heater OFF attempt {attempt + 1} failed: {e}")
    return False


def run_combined_measurement():
    """
    Initializes, configures, and runs a synchronized measurement loop for
    a Keithley 6221 and a Lakeshore 350, ensuring a clean shutdown.
    """
    keithley_6221 = None
    lakeshore_350 = None

    try:
        # --- 1. Initialization ---
        print("--- Initializing Instruments ---")
        rm = pyvisa.ResourceManager()
        print(f"Available VISA resources: {rm.list_resources()}")

        # Connect to Keithley 6221
        print(f"Connecting to Keithley 6221 at {KEITHLEY_6221_ADDRESS}...")
        session = rm.open_resource(KEITHLEY_6221_ADDRESS)
        session.timeout = 10000  # 10-second timeout
        session.write_termination = '\n'
        session.read_termination = '\n'
        print(f"Connected to: {check_model(session, '6221')}")
        keithley_6221 = session   # kept only once identified

        # Connect to Lakeshore 350
        print(f"Connecting to Lakeshore 350 at {LAKESHORE_350_ADDRESS}...")
        session = rm.open_resource(LAKESHORE_350_ADDRESS)
        print(f"Connected to: {check_model(session, '350')}")
        lakeshore_350 = session
        print("-" * 30)

        # --- 2. Instrument Configuration ---
        print("\n--- Configuring Instruments ---")
        # Configure Keithley 6221 for Delta Mode
        print("Configuring Keithley 6221...")
        keithley_6221.write("*rst; status:preset; *cls")
        time.sleep(1)
        keithley_6221.write("UNIT V")
        keithley_6221.write(f"SOUR:DELT:HIGH {DELTA_CURRENT}")
        keithley_6221.write("SOUR:DELT:ARM")
        time.sleep(1)
        keithley_6221.write("INIT:IMM")

        # Configure Lakeshore 350 for Temperature Control
        print("Configuring Lakeshore 350...")
        lakeshore_350.write('*RST')
        time.sleep(0.5)
        lakeshore_350.write('*CLS')
        time.sleep(1)
        start_heater_ramp(lakeshore_350, RAMP_TARGET_K, RAMP_RATE_K_MIN, HEATER_RANGE)
        print("-" * 30)

        # --- 3. Data Logging Setup ---
        with open(OUTPUT_FILENAME, 'w', newline='', encoding='utf-8') as file:
            file.write(
                "Time (s),Current (A),Voltage (V),Resistance (Ohm),Temperature (K)\n")
            file.flush()
            os.fsync(file.fileno())

        # --- 4. Measurement Loop ---
        print("\n--- Measurement Started ---")
        print("Press Ctrl+C to stop the measurement.")
        print("-" * 70)
        header = (
            f"{'Time (s)':<12} | {'Current (A)':<12} | {'Voltage (V)':<15} | "
            f"{'Resistance (Ohm)':<18} | {'Temperature (K)'}"
        )
        print(header)
        print("-" * len(header))

        start_time = time.time()
        invalid_temp_count = 0
        while True:
            # Get elapsed time
            elapsed_time = time.time() - start_time

            # Query Keithley 6221
            raw_data = keithley_6221.query('SENSe:DATA:FRESh?')
            data_points = raw_data.strip().split(',')
            voltage = float(data_points[0])
            if not (math.isfinite(voltage) and abs(voltage) < 9.9e37):
                voltage = float('nan')
            resistance = voltage / DELTA_CURRENT

            # Query Lakeshore 350 temperature and reading status (RDGST? A)
            temperature_str = lakeshore_350.query('KRDG? A').strip()
            temperature = float(temperature_str)
            rdgst = int(float(lakeshore_350.query('RDGST? A').strip()))

            # Print to console
            log_msg = (
                f"{elapsed_time:<12.2f} | {DELTA_CURRENT:<12.3f} | "
                f"{voltage:<15.9f} | {resistance:<18.9f} | {temperature:.3f}"
            )
            if rdgst != 0 or not math.isfinite(temperature):
                invalid_temp_count += 1
                log_msg += f"  [INVALID RDGST? A={rdgst} ({invalid_temp_count} in a row)]"
            else:
                invalid_temp_count = 0
            print(log_msg)

            # Append to file
            with open(OUTPUT_FILENAME, 'a', newline='', encoding='utf-8') as file:
                file.write(
                    f"{elapsed_time:.2f},{DELTA_CURRENT},{voltage},{resistance},{temperature}\n")
                file.flush()
                os.fsync(file.fileno())

            # Over-temperature cutoff acts immediately even on flagged readings
            # (stopping is the safe direction).
            if math.isfinite(temperature) and temperature > TEMPERATURE_LIMIT:
                print(
                    f"\nTemperature limit of {TEMPERATURE_LIMIT} K reached. Stopping measurement.")
                break

            # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
            # it does not make sense for our setups. A sensor or controller can give bad
            # readings for a while and then recover, and a stop throws away a good run.
            # Bad readings are only logged and flagged. While they last the software
            # cutoff cannot see the temperature, so check the heater if this is logged.

            # Wait before next measurement
            time.sleep(1)

    except KeyboardInterrupt:
        print("\n--- User pressed Ctrl+C. Stopping measurement. ---")
    except pyvisa.errors.VisaIOError as e:
        print(f"\n--- VISA Communication Error: {e} ---")
        print("Please check instrument connections and power.")
    except Exception as e:
        print(f"\n--- An unexpected error occurred: {e} ---")

    finally:
        # --- 5. Graceful Shutdown ---
        print("\n--- Shutting down instruments ---")
        # Heater first: nothing else may delay or skip it.
        if lakeshore_350:
            print("Turning the Lakeshore 350 heater off...")
            if heater_off(lakeshore_350):
                print("Heater OFF confirmed (RANGE? 1 = 0).")
            else:
                print("*** HEATER STATE UNKNOWN - CHECK LS350 ***")
            try:
                lakeshore_350.write('RAMP 1,0,0')
            except Exception as e:
                print(f"Warning: RAMP off failed: {e}")
        if keithley_6221:
            try:
                print("Shutting down Keithley 6221...")
                keithley_6221.clear()
                time.sleep(0.1)
                # Abort measurement and turn source off
                keithley_6221.write("SOUR:CLE:IMM")
                keithley_6221.write("*rst")
                keithley_6221.close()
                print("Keithley 6221 connection closed.")
            except Exception as e:
                print(f"Warning during Keithley 6221 shutdown: {e}")
        if lakeshore_350:
            try:
                lakeshore_350.close()
                print("Lakeshore 350 connection closed.")
            except Exception as e:
                print(f"Warning during Lakeshore 350 shutdown: {e}")

        print("\n--- Measurement Complete ---")


# --- Main execution block ---
if __name__ == "__main__":
    run_combined_measurement()
