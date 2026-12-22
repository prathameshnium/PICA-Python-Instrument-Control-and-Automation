"""Registry of all reviewed Option 1B non-CCR Parameter API module maps."""

from pica.utils.api_maps.cryocon import CRYOCON_MODULES
from pica.utils.api_maps.keithley import KEITHLEY_MODULES
from pica.utils.api_maps.keysight import KEYSIGHT_MODULES
from pica.utils.api_maps.lakeshore import LAKESHORE_MODULES
from pica.utils.api_maps.lockin import LOCKIN_MODULES
from pica.utils.api_maps.novocontrol import NOVOCONTROL_MODULES
from pica.utils.api_maps.other import OTHER_MODULES
from pica.utils.api_maps.pilots import IV_K2400_LOOP_CANONICAL, PILOT_MODULES

ALL_MAPPED_MODULES = {
    **PILOT_MODULES,
    **CRYOCON_MODULES,
    **KEITHLEY_MODULES,
    **KEYSIGHT_MODULES,
    **LAKESHORE_MODULES,
    **LOCKIN_MODULES,
    **NOVOCONTROL_MODULES,
    **OTHER_MODULES,
}

# Non-CCR measurement GUIs intentionally excluded from the in-process runner,
# with the explicit architectural reason for each.
EXCLUDED_NON_CCR_MODULES = {
    "Frequency_Scan_AlphaAN_32bit_GUI": (
        "novocontrol/Frequency_Scan_AlphaAN_32bit_GUI.py",
        "Relaunches under 32-bit Python for legacy Novocontrol DLL; use "
        "Frequency_Scan_AlphaAN_GUI for 64-bit / Parameter API control.",
    ),
}

__all__ = [
    "ALL_MAPPED_MODULES",
    "EXCLUDED_NON_CCR_MODULES",
    "IV_K2400_LOOP_CANONICAL",
]
