"""Keeps SETOCX open. A Windows task runs this file every 10 minutes: if SETOCX is closed, it starts again without a
window.

watch.pyw             one look (what the task does)
watch.pyw --stop      close SETOCX on purpose: it stays closed until the person opens it again
watch.pyw --install   make the task and the "Stop SETOCX" shortcut on the desktop. --remove takes both away"""

import json, os, pathlib, runpy, subprocess, sys, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
TASK, URL = "SETOCX keep open", "http://127.0.0.1:8765/api/app"


def marker():
    """This file exists while the person wants SETOCX closed."""
    base = os.getenv("SETOCX_HOME") or os.path.join(
        os.getenv("APPDATA") or os.path.expanduser("~"), "SETOCX" if os.getenv("APPDATA") else ".setocx"
    )
    return pathlib.Path(base) / "closed-on-purpose"


def running():
    try:
        with urllib.request.urlopen(URL, timeout=10) as r:
            return json.load(r).get("paperOnly") is True
    except (OSError, ValueError, AttributeError):
        return False


def start():
    return runpy.run_path(str(HERE / "background.pyw"))[
        "main"
    ]()  # it stays running with SETOCX, and does nothing if another copy has the lock


def look():
    if running():
        marker().unlink(missing_ok=True)
        return "open"  # the person opened it again
    if marker().exists():
        return "closed on purpose"
    start()
    return "started"


def ours(cmd, cwd):
    """True for this folder's own SETOCX processes: the launcher window, the background starter and the app."""
    cmd = [str(c) for c in cmd or []]
    same = lambda p: os.path.normcase(os.path.normpath(p)) == os.path.normcase(str(HERE))
    exe = os.path.basename(cmd[0]).lower() if cmd else ""
    if exe.startswith("python"):
        if "setocx_desktop.run" in cmd:
            return bool(cwd) and same(cwd)
        return any(
            os.path.basename(c) in ("background.pyw", "watch.pyw") and same(os.path.dirname(c)) for c in cmd[1:2]
        )
    return exe == "cmd.exe" and any("start-setocx.bat" in c for c in cmd[1:]) and bool(cwd) and same(cwd)


def stop():
    """Marks SETOCX as closed on purpose, then ends the starters before the app, so nothing opens it again."""
    import psutil

    m = marker()
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text("Closed by the person. Opening SETOCX removes this file.", encoding="utf-8")
    me = psutil.Process()
    mine = {me.pid, *(p.pid for p in me.parents())}
    found = []
    for p in psutil.process_iter():
        try:
            if p.pid not in mine and ours(p.cmdline(), p.cwd()):
                found.append(p)
        except psutil.Error:
            pass
    found.sort(key=lambda p: "setocx_desktop.run" in p.cmdline() if p.is_running() else True)
    for p in found:
        try:
            p.terminate()
        except psutil.Error:
            pass
    left = psutil.wait_procs(found, timeout=15)[1]
    return len(found), len(left)


MAKE = (
    "$ErrorActionPreference='Stop';$a=New-ScheduledTaskAction -Execute $env:SX_EXE -Argument ('\"'+$env:SX_FILE+'\"')"
    " -WorkingDirectory $env:SX_DIR;$t=New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan"
    " -Minutes 10);$s=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)"
    " -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Priority 5;Register-ScheduledTask"
    " -TaskName $env:SX_TASK -Action $a -Trigger $t -Settings $s -Description 'Opens SETOCX again if it closes (paper"
    " only)' -Force | Out-Null;$l=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path"
    " ([Environment]::GetFolderPath('Desktop')) 'Stop"
    " SETOCX.lnk'));$l.TargetPath=$env:SX_EXE;$l.Arguments='\"'+$env:SX_FILE+'\""
    " --stop';$l.WorkingDirectory=$env:SX_DIR;$l.IconLocation=$env:SX_ICON+',0';$l.Description='Close SETOCX until you"
    " open it again';$l.Save()"
)
DROP = (
    "Unregister-ScheduledTask -TaskName $env:SX_TASK -Confirm:$false -ErrorAction SilentlyContinue;Remove-Item"
    " -LiteralPath (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Stop SETOCX.lnk') -ErrorAction"
    " SilentlyContinue"
)


def windows_task(script):
    env = {
        **os.environ,
        "SX_TASK": TASK,
        "SX_EXE": str(pathlib.Path(sys.executable).with_name("pythonw.exe")),
        "SX_FILE": str(HERE / "watch.pyw"),
        "SX_DIR": str(HERE),
        "SX_ICON": str(HERE.parent / "setocx.ico"),
    }
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        env=env,
        timeout=90,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:500])


def say(text):
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, "SETOCX", 0x40)


def main(args):
    if "--install" in args:
        windows_task(MAKE)
    elif "--remove" in args:
        windows_task(DROP)
    elif "--stop" in args:
        _, left = stop()
        if "--quiet" not in args:
            say(
                "SETOCX could not be closed completely. Restart the PC to close it."
                if left
                else "SETOCX is closed. It stays closed until you open it again."
            )
    else:
        look()


if __name__ == "__main__":
    main(sys.argv[1:])
