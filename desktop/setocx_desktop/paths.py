"""Where things live. User data (database, reports) goes in the user profile, never next to the app."""
import os, sys, pathlib

def data_dir() -> pathlib.Path:
    base = os.getenv("SETOCX_HOME")
    if not base:
        base = os.path.join(os.getenv("APPDATA") or os.path.expanduser("~"), "SETOCX" if os.getenv("APPDATA") else ".setocx")
    p = pathlib.Path(base); p.mkdir(parents=True, exist_ok=True)
    return p

def web_dir() -> pathlib.Path:
    """UI files: bundled by PyInstaller in a frozen build, else ../setocx in the repo."""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys._MEIPASS) / "web"
    return pathlib.Path(__file__).resolve().parents[2] / "setocx"
