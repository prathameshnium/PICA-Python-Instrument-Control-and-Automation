"""
Purpose: Entry-point testing.

Task Tests the legacy (v1, outdated) PICALauncherApp in pica/main.py, still reachable from View > Legacy Launcher, mocking heavy dependencies like Pillow (images) and fonts to ensure it launches correctly.
"""
import pytest
import os
import sys
from unittest.mock import MagicMock, patch

# Ensure the project root is in sys.path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Try importing the Launcher. If it fails due to imports, we skip.
try:
    from pica.main import PICALauncherApp
except ImportError:
    PICALauncherApp = None

@pytest.fixture
def mock_app_dependencies():
    """
    Mocks the heavy dependencies: PIL, Subprocess, AND Fonts.
    """
    with patch('PIL.Image.open', MagicMock()), \
         patch('PIL.ImageTk.PhotoImage', MagicMock()), \
         patch('subprocess.Popen', MagicMock()), \
         patch('tkinter.font.Font', MagicMock()):  # Mocking Font to prevent segfaults in headless environments.
        yield

def test_pica_launcher_initialization(mock_app_dependencies):
    """
    Tests if the PICALauncherApp initializes without errors.
    """
    if PICALauncherApp is None:
        pytest.skip("PICALauncherApp could not be imported.")

    # Patch tk.Tk to prevent 'no display name' error on headless servers
    with patch('tkinter.Tk') as MockTk:
        mock_root = MockTk.return_value
        
        # Initialize the app with the mocked root
        # This will now succeed because font.Font() is also mocked
        app = PICALauncherApp(mock_root)
        
        # ASSERTIONS
        assert app.root == mock_root
        assert app is not None
        
        print("\n[SUCCESS] PICALauncherApp initialized safely with Mock Tk and Mock Font.")


def test_resource_path_resolution_and_meipass(monkeypatch):
    import pica.main as pica_main

    # Package script skips repo-root stat when top-level dir isn't in repo root.
    iv_path = pica_main.resource_path("keithley/k2400/IV_K2400_GUI.py")
    assert os.path.samefile(
        iv_path,
        os.path.join(project_root, "pica", "keithley", "k2400", "IV_K2400_GUI.py"),
    )

    # Repo-root docs prefer the repo checkout over any stale copy in pica/.
    readme_path = pica_main.resource_path("README.md")
    assert os.path.samefile(readme_path, os.path.join(project_root, "README.md"))
    dot_readme = pica_main.resource_path("./README.md")
    assert os.path.samefile(dot_readme, os.path.join(project_root, "README.md"))
    if os.name == "nt":
        backslash_docs = pica_main.resource_path(r"docs\User_Manual.md")
        assert os.path.samefile(
            backslash_docs, os.path.join(project_root, "docs", "User_Manual.md"))
    parent_traversal = pica_main.resource_path("keithley/../README.md")
    assert os.path.samefile(
        parent_traversal, os.path.join(project_root, "README.md"))
    assert "keithley" not in parent_traversal.replace("\\", "/").split("/")

    # Fallback when _RESOURCE_PARENT_TOP is unavailable matches fast path.
    monkeypatch.setattr(pica_main, "_RESOURCE_PARENT_TOP", None)
    assert pica_main.resource_path("keithley/k2400/IV_K2400_GUI.py") == iv_path

    # PyInstaller _MEIPASS is checked dynamically on every call.
    monkeypatch.setattr(sys, "_MEIPASS", "/fake_meipass", raising=False)
    assert pica_main.resource_path("README.md") == os.path.join(
        "/fake_meipass", "README.md")
