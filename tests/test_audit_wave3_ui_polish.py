"""Regression tests for Wave 3 UI Design, Palette Consistency & Polish.

Verifies:
  1. Zero dark-theme (#1E1E1E / #DCDCDC) mismatch in Cryocon 34 self-test dialog.
  2. Zero neon-green (#8AB845) or harsh-red (#D63C2A) hover overrides across all
     10 polished modules.
  3. Memristor common block remains 100% byte-identical and ASCII-only across
     Sweep, Endurance, and Retention, with warm parchment right panel, styled
     label chips (no white/system-grey boxes), and tactile #D6C8BC buttons.
  4. K2400 Direct Control uses Card.TFrame for nested card sub-frames, tactile
     #D6C8BC buttons, and warm #F4EFEA console inset with #C8B8A8 border.
  5. IV_K2400 and IV_K2400_K2182 remove stark bg='white' containers, use warm
     #F4EFEA parchment inputs/consoles, tactile #D6C8BC buttons, and unbind
     TCombobox/TSpinbox mousewheel events.
  6. CC34 / L340 / L350 Direct Control modules use tactile #D6C8BC buttons,
     #F4EFEA console insets, wrapped Notes & Guides with bounded width,
     Card.TFrame for nested frames, and L350 preserves its INPUT_NUMBERS marker.
  7. SCPI_Console_GUI behavioral & UI guarantees:
     - Never forces device.send_end = False on non-EOI terminations.
     - Closes opened VISA handle when *IDN? or setup raises (zero handle leak).
     - Tracks _poll_job / _scan_job, cancels them on _on_closing(), and never
       reschedules process_queue() after closing (fixes bgerror on close).
     - Geometry >= 1160x700, tactile #D6C8BC buttons, #F4EFEA console inset,
       and TCombobox mousewheel unbind.
"""

from pathlib import Path
import queue
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PICA_DIR = REPO_ROOT / "pica"

MEMRISTOR_FILES = [
    PICA_DIR / "keithley/k2400/Memristor_Sweep_K2400_GUI.py",
    PICA_DIR / "keithley/k2400/Memristor_Endurance_K2400_GUI.py",
    PICA_DIR / "keithley/k2400/Memristor_Retention_K2400_GUI.py",
]

DIRECT_TEMP_FILES = [
    PICA_DIR / "cryocon/T_Control_CC34_DirectControl_GUI.py",
    PICA_DIR / "lakeshore/T_Control_L340_DirectControl_GUI.py",
    PICA_DIR / "lakeshore/T_Control_L350_DirectControl_GUI.py",
]

ALL_POLISHED_FILES = (
    MEMRISTOR_FILES
    + [
        PICA_DIR / "keithley/k2400/K2400_DirectControl_GUI.py",
        PICA_DIR / "keithley/k2400/IV_K2400_GUI.py",
        PICA_DIR / "keithley/k2400_2182/IV_K2400_K2182_GUI.py",
    ]
    + DIRECT_TEMP_FILES
    + [PICA_DIR / "utils/SCPI_Console_GUI.py"]
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Cross-module palette & wheel-safety invariants
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", ALL_POLISHED_FILES, ids=lambda p: p.name)
def test_no_neon_green_or_harsh_red_hover_and_tactile_buttons(path: Path):
    src = _read(path)
    assert "#8AB845" not in src, f"{path.name} still contains neon hover #8AB845"
    assert "#D63C2A" not in src, f"{path.name} still contains harsh hover #D63C2A"
    assert "#D6C8BC" in src, f"{path.name} missing tactile warm sand #D6C8BC"
    assert "#C8B6A6" in src, f"{path.name} missing warm sand hover #C8B6A6"
    assert "#F4EFEA" in src, f"{path.name} missing warm parchment #F4EFEA"


@pytest.mark.parametrize("path", ALL_POLISHED_FILES, ids=lambda p: p.name)
def test_combobox_mousewheel_unbound(path: Path):
    src = _read(path)
    assert "unbind_class" in src, f"{path.name} missing unbind_class call"
    assert "TCombobox" in src
    assert "<MouseWheel>" in src
    assert "<Button-4>" in src
    assert "<Button-5>" in src


# ---------------------------------------------------------------------------
# 2. Memristor 3-module consistency & polish
# ---------------------------------------------------------------------------

def test_memristor_common_block_identical_ascii_and_polished():
    blocks = []
    for path in MEMRISTOR_FILES:
        src = _read(path)
        src.encode("ascii")
        start = src.index("# COMMON BLOCK")
        end = src.index("# END OF COMMON BLOCK")
        block = src[start:end]
        blocks.append(block)
        assert "bg='white'" not in block
        assert 'bg="white"' not in block
        assert "chip = Label(holder, text=text, bg=self.CLR_BG_DARK" in block
        assert "style.configure('TRadiobutton'" in block
        assert "style.configure('TLabelframe'" in block
        assert "style.configure('TEntry'" in block
        assert "highlightbackground=self.CLR_BORDER" in block
    assert blocks[0] == blocks[1] == blocks[2]


# ---------------------------------------------------------------------------
# 3. K2400 Direct Control polish
# ---------------------------------------------------------------------------

def test_k2400_direct_control_card_frames_and_console_polish():
    src = _read(PICA_DIR / "keithley/k2400/K2400_DirectControl_GUI.py")
    assert "style.configure('Card.TFrame', background=self.CLR_FRAME_BG)" in src
    assert "btn_frame = ttk.Frame(frame, style='Card.TFrame')" in src
    assert "func_frame = ttk.Frame(frame, style='Card.TFrame')" in src
    assert "CLR_CONSOLE_BG = '#F4EFEA'" in src
    assert "highlightbackground=self.CLR_BORDER" in src
    assert "#A93226" in src


# ---------------------------------------------------------------------------
# 4. IV_K2400 & IV_K2400_K2182 polish
# ---------------------------------------------------------------------------

def test_iv_k2400_and_2182_no_white_containers():
    src_2400 = _read(PICA_DIR / "keithley/k2400/IV_K2400_GUI.py")
    assert "bg='white'" not in src_2400
    assert 'bg="white"' not in src_2400
    assert "CLR_GRAPH_BG = '#F4EFEA'" in src_2400
    assert "CLR_CONSOLE_BG = '#F4EFEA'" in src_2400

    src_2182 = _read(PICA_DIR / "keithley/k2400_2182/IV_K2400_K2182_GUI.py")
    assert "bg='white'" not in src_2182
    assert 'bg="white"' not in src_2182
    assert "CLR_CONSOLE_BG = '#F4EFEA'" in src_2182
    assert "button_frame = ttk.Frame(frame, style='Card.TFrame')" in src_2182
    assert "#7C899E" not in src_2182


# ---------------------------------------------------------------------------
# 5. Cryocon 34, Lakeshore 340 & Lakeshore 350 Direct Control polish
# ---------------------------------------------------------------------------

def test_cc34_has_zero_dark_vscode_theme():
    src = _read(PICA_DIR / "cryocon/T_Control_CC34_DirectControl_GUI.py")
    assert "#1E1E1E" not in src.upper()
    assert "#DCDCDC" not in src.upper()
    assert "bg='#F4EFEA', fg='#2C2825', insertbackground='#2C2825'" in src


@pytest.mark.parametrize("path", DIRECT_TEMP_FILES, ids=lambda p: p.name)
def test_direct_temp_controllers_polish_and_notes_wrap(path: Path):
    src = _read(path)
    assert "CLR_CONSOLE_BG = '#F4EFEA'" in src
    assert "style.configure('Card.TFrame', background=self.CLR_FRAME_BG)" in src
    assert "scroll_frame = ttk.Frame(canvas, style='Card.TFrame')" in src
    assert "highlightbackground=self.CLR_BORDER" in src
    assert "wrap='word'" in src
    assert "width=34" in src


def test_l350_direct_control_preserves_input_numbers_marker():
    src = _read(PICA_DIR / "lakeshore/T_Control_L350_DirectControl_GUI.py")
    assert "INPUT_NUMBERS" in src


# ---------------------------------------------------------------------------
# 6. SCPI_Console_GUI behavioral & UI regression tests
# ---------------------------------------------------------------------------

class _FakeVisaDevice:
    def __init__(self, idn="KEITHLEY,MODEL 2400,123,1.0", fail_query=False):
        self.idn = idn
        self.fail_query = fail_query
        self.timeout = None
        self.read_termination = None
        self.write_termination = None
        self.send_end = True
        self.send_end_assignments = []
        self.closed = False

    def __setattr__(self, name, value):
        if name == "send_end" and "send_end_assignments" in self.__dict__:
            self.send_end_assignments.append(value)
        super().__setattr__(name, value)

    def query(self, cmd):
        if self.fail_query:
            raise RuntimeError("VISA timeout on *IDN?")
        return self.idn

    def close(self):
        self.closed = True


def _make_scpi_app_shell():
    from pica.utils import SCPI_Console_GUI as scpi_gui

    app = scpi_gui.PICASCPIConsoleApp.__new__(scpi_gui.PICASCPIConsoleApp)
    app.rm = None
    app.instrument = None
    app.busy = False
    app._closing = False
    app._poll_job = None
    app._scan_job = None
    app.msg_queue = queue.Queue()
    app.root = MagicMock()
    app.root.winfo_exists.return_value = True
    return app


def test_scpi_connect_preserves_send_end_on_non_eoi():
    app = _make_scpi_app_shell()
    fake_dev = _FakeVisaDevice()
    fake_rm = MagicMock()
    fake_rm.open_resource.return_value = fake_dev
    app.rm = fake_rm

    app._connect_thread("ASRL3::INSTR", 2000, "\n")

    assert app.instrument is fake_dev
    assert fake_dev.send_end is True
    assert False not in fake_dev.send_end_assignments
    assert fake_dev.read_termination == "\n"
    assert fake_dev.write_termination == "\n"
    assert not fake_dev.closed


def test_scpi_connect_sets_eoi_cleanly():
    app = _make_scpi_app_shell()
    fake_dev = _FakeVisaDevice()
    fake_rm = MagicMock()
    fake_rm.open_resource.return_value = fake_dev
    app.rm = fake_rm

    app._connect_thread("GPIB0::5::INSTR", 2000, "EOI")

    assert app.instrument is fake_dev
    assert fake_dev.send_end is True
    assert fake_dev.read_termination == ""
    assert fake_dev.write_termination == ""


def test_scpi_connect_closes_visa_handle_on_idn_failure():
    app = _make_scpi_app_shell()
    fake_dev = _FakeVisaDevice(fail_query=True)
    fake_rm = MagicMock()
    fake_rm.open_resource.return_value = fake_dev
    app.rm = fake_rm

    app._connect_thread("GPIB0::24::INSTR", 2000, "\n")

    assert fake_dev.closed is True, "Leaked VISA handle after *IDN? failure"
    assert app.instrument is None
    msgs = []
    while not app.msg_queue.empty():
        msgs.append(app.msg_queue.get_nowait())
    assert any(kind == "error" and "Could not connect" in str(p) for kind, p in msgs)
    assert msgs[-1] == ("done", None)


def test_scpi_on_closing_cancels_after_jobs_and_stops_rescheduling():
    app = _make_scpi_app_shell()
    app._poll_job = "after#11"
    app._scan_job = "after#12"
    fake_dev = _FakeVisaDevice()
    app.instrument = fake_dev

    app._on_closing()

    assert app._closing is True
    assert app._poll_job is None
    assert app._scan_job is None
    assert fake_dev.closed is True
    assert app.instrument is None
    cancelled = [call.args[0] for call in app.root.after_cancel.call_args_list]
    assert "after#11" in cancelled
    assert "after#12" in cancelled
    app.root.destroy.assert_called_once()

    # Any late process_queue or refresh_instruments invocation must not reschedule
    app.root.after.reset_mock()
    app.process_queue()
    app.refresh_instruments()
    app.root.after.assert_not_called()


def test_scpi_console_layout_and_theme():
    src = _read(PICA_DIR / "utils/SCPI_Console_GUI.py")
    assert "device.send_end = False" not in src
    assert 'geometry("1160x700")' in src
    assert "minsize(980, 560)" in src
    assert "CLR_CONSOLE_BG = '#F4EFEA'" in src
    assert "highlightbackground=self.CLR_BORDER" in src
    assert "width=340" in src
    assert "xscrollcommand=hscroll.set" in src
