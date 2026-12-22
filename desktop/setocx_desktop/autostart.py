"""Start SETOCX with Windows: one shortcut in the person's own Startup folder. Off until the person turns it on, and
turning it off deletes only that shortcut."""

import os, pathlib, subprocess, sys


class AutostartError(Exception):
    pass


def folder():
    return pathlib.Path(
        os.getenv("SETOCX_STARTUP_DIR")
        or os.path.join(os.getenv("APPDATA") or "", "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    )


def link():
    return folder() / "SETOCX.lnk"


def status():
    return {"supported": os.name == "nt" and folder().is_dir(), "on": link().is_file()}


MAKE = (
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:SX_LINK); $s.TargetPath=$env:SX_EXE;"
    " $s.Arguments='\"'+$env:SX_FILE+'\"'; $s.WorkingDirectory=$env:SX_DIR; $s.IconLocation=$env:SX_ICON+',0';"
    " $s.Description='SETOCX in the background (paper only)'; $s.Save()"
)


def turn(on):
    if not status()["supported"]:
        raise AutostartError("Starting with Windows does not work on this PC")
    if not on:
        link().unlink(missing_ok=True)
        return status()
    d = pathlib.Path(__file__).resolve().parent.parent
    exe = pathlib.Path(sys.prefix) / "Scripts" / "pythonw.exe"
    if not exe.is_file() or not (d / "background.pyw").is_file():
        raise AutostartError("Some SETOCX files are missing. Run setup.bat again.")
    env = {
        **os.environ,
        "SX_LINK": str(link()),
        "SX_EXE": str(exe),
        "SX_FILE": str(d / "background.pyw"),
        "SX_DIR": str(d),
        "SX_ICON": str(d.parent / "setocx.ico"),
    }
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", MAKE],
            env=env,
            timeout=60,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if not status()["on"]:
        raise AutostartError("Windows did not allow the shortcut")
    return status()
