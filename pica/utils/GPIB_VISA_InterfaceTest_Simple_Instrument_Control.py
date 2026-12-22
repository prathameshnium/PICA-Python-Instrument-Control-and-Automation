'''
===============================================================================
 PROGRAM:      Simple GPIB/VISA Connection Check

 PURPOSE:      Finds all connected instruments and prints their ID strings.

 DESCRIPTION:  This is a simple, general-purpose script to verify connections with any
               instrument recognized by VISA (e.g., via GPIB, USB, Ethernet). It
               automatically scans for all connected devices and attempts to query
               each one for its identification string (*IDN?). The script will print
               the ID for each responsive instrument and report an error for any
               that are unreachable, making it a quick diagnostic tool for
               debugging instrument control setups.

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre

 VERSION:      1.0
 LAST EDITED:  04/10/2025
===============================================================================
'''

import re
import pyvisa

# Protected primary GPIB addresses skipped by default (e.g. Novocontrol Alpha-AN at 10)
PROTECTED_GPIB_ADDRESSES = frozenset({10})


def _gpib_primary_address(resource):
    m = re.match(r"^GPIB\d*::(\d+)(?:::|$)", str(resource).strip(), re.IGNORECASE)
    return int(m.group(1)) if m else None


def _is_secondary_gpib(resource):
    return bool(re.match(r"^GPIB\d*::\d+::\d+(?:::|$)", str(resource).strip(), re.IGNORECASE))


def should_skip_resource(address, protected_addresses=PROTECTED_GPIB_ADDRESSES):
    """Return a skip reason string if this VISA resource must not be probed, else None."""
    text = str(address).strip()
    if text.upper().startswith("ASRL"):
        return "serial port (ASRL) skipped"
    if _is_secondary_gpib(text):
        return "secondary GPIB address skipped"
    pad = _gpib_primary_address(text)
    if pad is not None and pad in (protected_addresses or ()):
        return f"protected GPIB address {pad} skipped"
    return None


def main():
    # Initialize the tool to find connected instruments (do NOT close shared RM singleton)
    rm = pyvisa.ResourceManager()
    instrument_addresses = rm.list_resources()

    # Check if any instruments were found
    if not instrument_addresses:
        print("No instruments found. Check connections and VISA installation.")
    else:
        print(
            f"Found {len(instrument_addresses)} instrument(s). Checking them now...\n")

        # Loop through each instrument and try to get its ID
        for address in instrument_addresses:
            reason = should_skip_resource(address)
            if reason is not None:
                print(f"Address: {address}\n  Skipped: {reason}\n")
                continue
            try:
                # Connect to the instrument (connection closes automatically)
                with rm.open_resource(address) as instrument:
                    instrument.timeout = 2000  # Set a 2-second timeout
                    idn = instrument.query('*IDN?')
                    print(f"Address: {address}\n  ID: {idn.strip()}\n")
            except Exception as e:
                # If something goes wrong, print an error and continue
                print(f"Address: {address}\n  Error: Could not get ID. {e}\n")

    print("Scan complete.")

if __name__ == "__main__":
    main()
