# tests/conftest.py
import os
import re
import pytest
from unittest.mock import MagicMock, patch
import sys
import time
import matplotlib
from tests.gui_mock_test_support import make_pil_stub, preserve_pica_pkg_submodules
from tests.shard_test_support import TESTS_DIR, files_of_other_parts

# Force Agg backend immediately when tests start
matplotlib.use('Agg')
# Import pyplot explicitly: safe_matplotlib's teardown touches matplotlib.pyplot,
# which only resolves if pyplot has already been imported by something else.
import matplotlib.pyplot as plt
import gc

try:
    import tkinter as _real_tkinter
except ImportError:          # Python built without Tk: nothing to clean up
    _real_tkinter = None

# The launcher tests are about the stock modules: ignore overrides this PC may
# have switched on in pica/staging/ (tests/test_module_workbench.py turns the
# switch off again where overrides are the subject).
os.environ["PICA_NO_STAGED_OVERRIDES"] = "1"
# Keep pytest runs from writing automatic console logs into pica/logs/
# (tests/test_console_log.py clears this and redirects PICA_LOG_DIR to tmp_path).
os.environ["PICA_NO_CONSOLE_LOG"] = "1"

# ---- No windows on anybody's desktop by default -------------------------
# Tests that put a real Tk window on screen (in this process or in a child
# interpreter) flash dozens of PICA windows open and shut on the machine
# running the suite. They only run when asked for:
#
#     PICA_REAL_WINDOWS=1 python -m pytest tests
#
# In this process: creating a real Tk root skips the test that asked for it
# (tkinter.Tcl(), which has no window, is still allowed). Tests that open
# windows in a child interpreter carry @pytest.mark.real_windows.
REAL_WINDOWS = os.environ.get("PICA_REAL_WINDOWS") == "1"
_NO_WINDOWS_REASON = ("opens a real window; set PICA_REAL_WINDOWS=1 to run "
                      "the window tests")


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_windows: opens real windows on screen; runs only "
                   "with PICA_REAL_WINDOWS=1")


# Files that open real Tk windows. When the suite is split over several
# processes (CI: pytest-xdist, "-n auto --dist loadgroup") they all go to one
# worker, so two windows never compete for keyboard focus or the clipboard.
_OPENS_WINDOWS = re.compile(
    r"\bTk\(|real_windows|tk_scenarios|PICA_REAL_WINDOWS")


def _keep_window_tests_on_one_worker(items):
    opens = {}
    for item in items:
        path = str(item.path)
        if path not in opens:
            with open(path, encoding="utf-8") as handle:
                opens[path] = bool(_OPENS_WINDOWS.search(handle.read()))
        if opens[path]:
            item.add_marker(pytest.mark.xdist_group("windows"))


# CI only: PICA_TEST_SHARD="1/3" runs the first of three parts of the suite
# (tests/shard_test_support.py). Unset, as on any PC, every file is collected.
_SHARD = os.environ.get("PICA_TEST_SHARD")
_OTHER_PARTS = files_of_other_parts(_SHARD) if _SHARD else set()


def pytest_ignore_collect(collection_path):
    if _OTHER_PARTS:
        path = collection_path.resolve()        # TESTS_DIR is resolved too
        if (path.is_relative_to(TESTS_DIR)
                and path.relative_to(TESTS_DIR).as_posix() in _OTHER_PARTS):
            return True
    return None


def pytest_collection_modifyitems(config, items):
    if config.pluginmanager.hasplugin("xdist"):
        _keep_window_tests_on_one_worker(items)
    if REAL_WINDOWS:
        return
    skip = pytest.mark.skip(reason=_NO_WINDOWS_REASON)
    for item in items:
        if "real_windows" in item.keywords:
            item.add_marker(skip)


# Count every real Tk interpreter a test creates (subclasses and tkinter.Tcl()
# both go through Tk.__init__).
_tk_created = [0]
if _real_tkinter is not None:
    _orig_tk_init = _real_tkinter.Tk.__init__

    def _counting_tk_init(self, screenName=None, baseName=None,
                          className='Tk', useTk=True, *args, **kwargs):
        if useTk and not REAL_WINDOWS:
            # Skipped is a BaseException, so a test's "except Exception /
            # TclError -> no usable Tk" fallback cannot swallow it.
            pytest.skip(_NO_WINDOWS_REASON, allow_module_level=True)
        _tk_created[0] += 1
        for attempt in range(3):
            try:
                _orig_tk_init(self, screenName, baseName, className, useTk,
                              *args, **kwargs)
                return
            except _real_tkinter.TclError as exc:
                # A Windows CI runner now and then cannot read one of Tk's own
                # .tcl files for a moment. Only that error is tried again.
                if attempt == 2 or "couldn't read file" not in str(exc):
                    raise
                time.sleep(1.0)

    _real_tkinter.Tk.__init__ = _counting_tk_init


@pytest.fixture(autouse=True)
def _free_tk_objects_on_the_main_thread():
    """Collect a test's leftover Tk objects on the main thread.

    Tcl aborts the whole process ("Fatal Python error: Illegal instruction")
    if a Tk object is freed from any other thread. A leftover window or
    variable from one test could otherwise be garbage-collected later inside
    another test's worker thread, so the run crashed or not depending on test
    order. Only tests that created a real Tk pay for the collection.
    """
    before = _tk_created[0]
    yield
    if _tk_created[0] != before:
        gc.collect()


@pytest.fixture
def safe_matplotlib():
    """
    Ensures plots are closed after test to free memory.
    """
    yield
    plt.close('all')

@pytest.fixture
def mock_tkinter():
    """
    A comprehensive pytest fixture that mocks essential libraries (tkinter,
    pyvisa, etc.) to prevent any actual GUI rendering or hardware
    communication during tests. This is crucial for CI/CD environments.
    """
    # Create a mock for pymeasure that acts like a package
    mock_pymeasure = MagicMock()
    mock_pymeasure.instruments.keithley.Keithley2400 = MagicMock()
    mock_pymeasure.instruments.keithley.Keithley6517B = MagicMock()
    mock_pymeasure.instruments.agilent.AgilentE4980 = MagicMock()
    
    # A more robust tkinter mock to fix the KeyError during canvas creation
    mock_tk_app = MagicMock()
    canvas_instance_mock = MagicMock()
    # This is the key fix: make the result of internal tk.call() a string,
    # so that winfo_toplevel() and nametowidget() don't fail on a mock object.
    canvas_instance_mock.tk.call.return_value = ".dummy.widget.path"
    mock_tk_app.Canvas.return_value = canvas_instance_mock

    # A bare MagicMock is not a package, so 'from pyvisa.errors import
    # VisaIOError' would fail unless an earlier test had already imported the
    # real submodule. Supply the real errors module so the result does not
    # depend on test order, and so 'except VisaIOError' gets a real exception.
    import pyvisa.errors as real_pyvisa_errors
    mock_pyvisa = MagicMock()
    mock_pyvisa.errors = real_pyvisa_errors
    mock_pyvisa.VisaIOError = real_pyvisa_errors.VisaIOError

    # Mock libraries that would otherwise create windows or require hardware
    mocked_modules = {
        # '_tkinter' and the matplotlib Tk backends are stubbed so the suite runs
        # on machines with an incomplete Tcl install, where importing a GUI module
        # otherwise dies with "Failed to load Tcl_SetVar". CI has a working Tcl,
        # but developer machines frequently do not.
        '_tkinter': MagicMock(),
        'matplotlib.backends.backend_tkagg': MagicMock(),
        'matplotlib.backends._backend_tk': MagicMock(),
        'tkinter': mock_tk_app,
        'tkinter.ttk': MagicMock(),
        'tkinter.messagebox': MagicMock(),
        'tkinter.filedialog': MagicMock(),
        'tkinter.simpledialog': MagicMock(),
        'tkinter.font': MagicMock(),
        'pyvisa': mock_pyvisa,
        'pyvisa.errors': real_pyvisa_errors,
        'pymeasure': mock_pymeasure,
        'pymeasure.instruments': mock_pymeasure.instruments,
        'pymeasure.instruments.keithley': mock_pymeasure.instruments.keithley,
        'pymeasure.instruments.agilent': mock_pymeasure.instruments.agilent,
        'PIL': make_pil_stub(),
        'PIL.Image': MagicMock(),
        'PIL.ImageTk': MagicMock(),
    }
    with preserve_pica_pkg_submodules():
        with patch.dict('sys.modules', {
            **mocked_modules,
            # Keep real sys and warnings
            'sys': sys.modules['sys'],
            'warnings': sys.modules['warnings'],
        }):
            yield
    # A program that chose TkAgg left the stub above in pyplot; matplotlib 3.5
    # (lab PC) keeps it, and the next test that plots fails.
    plt.switch_backend('Agg')
