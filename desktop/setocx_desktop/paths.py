"""Where things live. User data (database, reports) goes in the user profile, never next to the app."""

import os, sys, pathlib


def data_dir() -> pathlib.Path:
    base = os.getenv("SETOCX_HOME")
    if not base:
        base = os.path.join(
            os.getenv("APPDATA") or os.path.expanduser("~"), "SETOCX" if os.getenv("APPDATA") else ".setocx"
        )
    p = pathlib.Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def web_dir() -> pathlib.Path:
    """UI files: bundled by PyInstaller in a frozen build, else ../setocx in the repo."""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys._MEIPASS) / "web"
    return pathlib.Path(__file__).resolve().parents[2] / "setocx"


def memory_dir() -> pathlib.Path:
    """The Obsidian folder for the trade memory: SETOCX_MEMORY, else the path written in memory_path.txt next to the app
    (never in git), else inside the data folder."""
    p = os.getenv("SETOCX_MEMORY")
    f = pathlib.Path(__file__).resolve().parents[2] / "memory_path.txt"
    if not p and not os.getenv("SETOCX_HOME") and not getattr(sys, "frozen", False) and f.is_file():
        p = f.read_text(encoding="utf-8-sig").strip()
    return pathlib.Path(p) if p else data_dir() / "Trade-Memory"
