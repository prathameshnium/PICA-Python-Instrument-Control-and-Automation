"""
Module: IV_K2400_K2182_Backend_v1.py
Purpose: GUI module for IV K2400 K2182 Backend v1.
"""

# -------------------------------------------------------------------------------
# Name:        IV_K2400_K2182_Backend
# Purpose:     IV Measurement using Keithley 2400 (Source) & 2182 (Voltmeter)
# Author:      Prathamesh Deshmukh
# Created:     31/10/2022
# Updated:     21/11/2025 (JOSS Refactor)
# -------------------------------------------------------------------------------

import math
import matplotlib.pyplot as plt
import time
import pyvisa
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
# 100 V, not the 2400's 210 V: the 2182/2182A sits across the same sample.
K2400_MAX_COMPLIANCE_V = 100.0
K2400_COMPLIANCE_NOTE = (
    " The Keithley 2182/2182A across the sample measures 120 V at most on "
    "Channel 1 and its inputs are protected to 150 V peak only.")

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


def validate_k2182_idn(idn):
    """Refuse to reset anything that is not a Keithley 2182/2182A."""
    if "KEITHLEY" not in str(idn or "").upper() or not _idn_model(idn).startswith("MODEL2182"):
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2182/2182A nanovoltmeter. "
            "Check that the VISA addresses are not swapped.")


def open_visa_checked(rm, address, check, timeout_ms):
    """Open a VISA session and run check(idn) before any write. Returns
    (session, idn); a wrong instrument is closed untouched. A silent *IDN? is
    asked once more after a device clear."""
    dev = rm.open_resource(address)
    try:
        dev.timeout = min(timeout_ms, 5000)       # two tries must not take 2 x 15 s
        try:
            idn = str(dev.query('*IDN?')).strip()
        except Exception:
            if hasattr(dev, "clear"):
                try:
                    dev.clear()
                except Exception:
                    pass
            time.sleep(0.2)
            idn = str(dev.query('*IDN?')).strip()
        check(idn)
        dev.timeout = timeout_ms
    except Exception:
        try:
            dev.close()
        except Exception:
            pass
        raise
    return dev, idn


def sweep_points(start_i, stop_i, step_i):
    """start, start+step ... up to and including stop. The sign of step_i is
    ignored: the direction follows from start and stop."""
    start, stop, step = float(start_i), float(stop_i), abs(float(step_i))
    if not all(math.isfinite(v) for v in (start, stop, step)) or step == 0:
        raise ValueError("The sweep needs finite limits and a non-zero step.")
    span = stop - start
    if span == 0:
        return [start]
    n = int(abs(span) / step + 1e-9)
    points = [start + math.copysign(k * step, span) for k in range(n + 1)]
    if abs(stop - points[-1]) > 1e-9 * abs(span):
        points.append(stop)
    else:
        points[-1] = stop
    return points


class IV_Combined_Backend:
    """
    Backend logic for performing I-V sweeps using:
    - Keithley 2400 SourceMeter (Current Source)
    - Keithley 2182 Nanovoltmeter (Voltage Measure)
    """

    def __init__(self):
        self.rm = None
        self.k2182 = None
        self.k2400 = None
        self.k2400_idn = ""
        self.compliance_v = None
        self.last_compliance_tripped = False
        self.results = {'I': [], 'V': []}
        self._k2182_cfg = (2, 0.1)

    def configure_voltmeter(self, num_readings=2, interval=0.1):
        """Configures the K2182/2182A for polled :READ? measurements."""
        if not self.k2182:
            return
        n_pts = int(num_readings)
        delay_s = float(interval)
        self.k2182.timeout = max(15000, int((n_pts * (delay_s + 4.5) + 5.0) * 1000))
        self.k2182.write("*RST")
        try:
            self.k2182.query("*OPC?")  # Manual p. 12-12: wait for *RST completion
        except Exception:
            if hasattr(self.k2182, "clear"):
                try:
                    self.k2182.clear()
                except Exception:
                    pass
            time.sleep(1.0)
        self.k2182.write("*CLS")
        self.k2182.write(":INIT:CONT OFF; :ABOR")
        self.k2182.write(":SENS:FUNC 'VOLT:DC'")
        self.k2182.write(":SENS:CHAN 1")
        self.k2182.write(":SENS:VOLT:CHAN1:RANG:AUTO ON")
        self.k2182.write(":FORM:ELEM READ")
        self.k2182.write(":TRIG:SOUR IMM")
        self.k2182.write(":TRIG:COUN 1")
        self.k2182.write(f":TRIG:DEL {float(interval):g}")
        self.k2182.write(f":SAMP:COUN {int(num_readings)}")
        # 2182 digital filter: 10 NEW conversions per reading, window off.
        # Keithley 2182/2182A User's Manual, 2182A-900-01 Rev. B (May 2017):
        #   p. 3-9: moving filter (the default): "the oldest conversion is discarded,
        #       and the stack is re-averaged"; repeating filter: "the stack is then
        #       cleared". So the moving filter can mix the previous point into the next.
        #   p. 3-9: outside the window "the filter resets". Default window 0.01 % of
        #       range = 1 uV on 10 mV: a smaller step does not reset the moving filter
        #       (smeared), and noise above 1 uV could keep restarting a repeating one.
        #   p. 3-12, Table 3-4: window 0 to 10 %, default 0.01; 0 taken as "NONE".
        # Time: 5 PLC x 20 ms (50 Hz) x 2 (Front Autozero, p. 2-7) = 0.2 s, x 10 =
        # 2 s per reading; the reply timeout allows for more.
        self.k2182.write(":SENS:VOLT:CHAN1:DFIL:TCON REP")
        self.k2182.write(":SENS:VOLT:CHAN1:DFIL:WIND 0")
        self._k2182_cfg = (int(num_readings), float(interval))
        for _ in range(10):
            try:
                _err = str(self.k2182.query(":SYST:ERR?")).strip()
            except Exception:
                break
            if not _err or _err.startswith("0") or "no error" in _err.lower():
                break
            print(f"  WARN: K2182 :SYST:ERR? after setup: {_err}")

    def connect_instruments(self, k2400_addr="GPIB1::24::INSTR", k2182_addr="GPIB1::7::INSTR"):
        """Initializes connection to the instruments."""
        try:
            self.rm = pyvisa.ResourceManager()

            # Connect K2182
            # (*IDN? is checked before anything is written to either Keithley)
            self.k2182, idn = open_visa_checked(
                self.rm, k2182_addr, validate_k2182_idn, 15000)  # 15 s in ms
            print(f"K2182: {idn}")

            # Connect K2400
            self.k2400, self.k2400_idn = open_k2400_checked(k2400_addr)
            print(f"K2400: {self.k2400_idn}")
            self.configure_voltmeter()
            time.sleep(1)  # Allow settling
            print("Instruments Connected.")
        except Exception as e:
            print(f"Error connecting to instruments: {e}")
            raise

    def configure_source(self, compliance_voltage=10.0, current_range=1e-3):
        """Configures the K2400 source parameters (compliance 100 V at most,
        because the K2182 sits across the same sample)."""
        if not self.k2400:
            return
        validate_k2400_source(current_range, compliance_voltage, self.k2400_idn)
        self.k2400.reset()
        self.k2400.apply_current()
        # The 2400 also measures, at 0.1 PLC, only so that
        # :SENS:VOLT:PROT:TRIP? describes a fresh source-measure cycle.
        self.k2400.measure_voltage(nplc=0.1)
        self.k2400.source_current_range = abs(float(current_range))
        time.sleep(0.5)
        set_k2400_compliance(self.k2400, compliance_voltage)
        self.compliance_v = float(compliance_voltage)
        self.k2400.source_current = 0
        for msg in check_k2400_errors(self.k2400):
            print(f"  WARN: K2400 :SYST:ERR? before output on: {msg}")
        self.k2400.enable_source()
        time.sleep(1)

    def read_voltage(self):
        """Reads mean voltage from K2182/2182A via polled :TRAC:CLE + :READ?."""
        try:
            # Clear the buffer, then one :READ?. Keithley 2182/2182A User's Manual,
            # 2182A-900-01 Rev. B (May 2017), p. 13-3/13-4: :READ? = :ABORt, :INITiate,
            # :FETCh?, and with a sample count above 1 it fails (-225) while old readings
            # are still in the buffer. Example program: p. E-7.
            # The service-request wait used before gave up after 10 ms and ended the
            # run on the first point (lab log, 21 Dec 2026). Do not bring it back.
            self.k2182.write(":TRAC:CLE")
            voltages = self.k2182.query_ascii_values(":READ?")
        except Exception as exc:
            err_detail = ""
            prev_timeout = getattr(self.k2182, "timeout", None)
            try:
                try:
                    self.k2182.timeout = 2000
                except Exception:
                    pass
                if hasattr(self.k2182, "clear"):
                    try:
                        self.k2182.clear()
                    except Exception:
                        try:
                            self.k2182.timeout = 1000
                        except Exception:
                            pass
                abor_ok = False
                try:
                    self.k2182.write(":ABOR")
                    abor_ok = True
                except Exception:
                    pass
                if abor_ok:
                    try:
                        err_detail = (
                            f" (K2182 :SYST:ERR?: "
                            f"{str(self.k2182.query(':SYST:ERR?')).strip()})"
                        )
                    except Exception:
                        pass
            finally:
                if prev_timeout is not None:
                    try:
                        self.k2182.timeout = prev_timeout
                    except Exception:
                        pass
            raise RuntimeError(
                f"K2182/2182A :READ? failed: {exc}{err_detail}"
            ) from exc

        if (
            not voltages
            or len(voltages) == 0
            or any((not math.isfinite(v) or abs(v) >= 9.9e37) for v in voltages)
        ):
            return float("nan")
        return float(sum(voltages) / len(voltages))

    def compliance_tripped(self):
        """:SENS:VOLT:PROT:TRIP? after one 0.1 PLC :READ?, because an idle
        2400 never measures. False if the 2400 does not answer."""
        try:
            self.k2400.voltage
            return str(self.k2400.ask(":SENS:VOLT:PROT:TRIP?")).strip().startswith("1")
        except Exception as exc:
            print(f"  WARN: K2400 compliance state unknown: {exc}")
            drop_k2400_reply(self.k2400)
            return False

    def measure_point(self, current_val, num_readings=2, interval=0.1):
        """Performs a single point measurement."""
        if not self.k2400 or not self.k2182:
            return 0.0

        # Set Source
        self.k2400.ramp_to_current(current_val)
        time.sleep(0.5)

        # Update sample/delay settings only if they differ from configured values
        cfg = (int(num_readings), float(interval))
        if cfg != self._k2182_cfg:
            self.k2182.timeout = max(15000, int((cfg[0] * (cfg[1] + 4.5) + 5.0) * 1000))
            self.k2182.write(f":TRIG:DEL {cfg[1]:g}")
            self.k2182.write(f":SAMP:COUN {cfg[0]}")
            self._k2182_cfg = cfg

        v_avg = self.read_voltage()
        self.last_compliance_tripped = self.compliance_tripped()

        # Store results
        self.results['I'].append(current_val)
        self.results['V'].append(v_avg)
        print(f"I: {current_val:.3e} A | V: {v_avg:.4e} V"
              + ("  ** VOLTAGE COMPLIANCE REACHED **" if self.last_compliance_tripped else ""))

        return v_avg

    def run_sweep(self, start_i, stop_i, step_i, filename):
        """Executes the full sweep, both ends included, in either direction.

        Each point is written to the file as soon as it is measured, so an
        interrupted sweep keeps its data."""
        currents = sweep_points(start_i, stop_i, step_i)
        top = max(abs(i) for i in currents)
        if self.k2400 and top > 0:
            validate_k2400_source(top, self.compliance_v or K2400_MIN_COMPLIANCE_V, self.k2400_idn)
            self.k2400.source_current_range = top
        print(f"Starting sweep: {len(currents)} points.")

        save_path = f"{filename}.txt"
        with open(save_path, 'w', encoding='utf-8') as fh:
            fh.write("I\tV\tCompliance\n")
            for i_val in currents:
                v_avg = self.measure_point(i_val)
                fh.write(f"{i_val:.6e}\t{v_avg:.6e}\t{int(self.last_compliance_tripped)}\n")
                fh.flush()
        print(f"Data saved to {save_path}")

    def shutdown(self):
        """Safely turns off instruments."""
        if self.k2400:
            drop_k2400_reply(self.k2400)   # shutdown() asks for the present current
            try:
                self.k2400.shutdown()
            except Exception:
                try:
                    self.k2400.write("OUTPUT OFF")
                except Exception:
                    print("CRITICAL: K2400 output OFF failed. Check its front panel.")
        if self.k2182:
            try:
                self.k2182.timeout = 2000
            except Exception:
                pass
            try:
                self.k2182.write("*rst")
            except Exception:
                pass
            finally:
                try:
                    self.k2182.close()
                except Exception:
                    pass
        print("Shutdown complete.")


def main():
    """
    Main execution entry point.
    Protected by __name__ check to prevent execution during import/testing.
    """
    # Get User Input
    try:
        # In tests, these inputs are mocked.
        # We provide defaults or catch errors to ensure robustness.
        filename = input("Enter filename: ") or "test_data"
    except (EOFError, KeyboardInterrupt):
        filename = "test_abort"

    backend = IV_Combined_Backend()

    try:
        # Hardcoded GPIB addresses for standalone run
        backend.connect_instruments()
        backend.configure_source()

        # Example Loop (0 to 1mA)
        backend.run_sweep(0, 1e-3, 0.1e-3, filename)

        # Plotting
        if len(backend.results['V']) > 0:
            plt.plot(
                backend.results['V'],
                backend.results['I'],
                'o-g',
                label='Data')
            plt.xlabel('Voltage (V)')
            plt.ylabel('Current (A)')
            plt.title('IV Curve')
            plt.legend()
            plt.show()

    except Exception as e:
        print(f"Runtime Error: {e}")
    finally:
        backend.shutdown()


if __name__ == "__main__":
    main()
