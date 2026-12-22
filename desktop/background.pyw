"""Starts SETOCX without a window (used by "Start with Windows") and starts it again if it stops because of an error."""

import os, pathlib, subprocess, sys, time

HERE = pathlib.Path(__file__).resolve().parent


def main(run=subprocess.call, sleep=time.sleep, clock=time.time):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE), str(HERE.parent / "tradebot")])}
    cmd = [str(pathlib.Path(sys.executable).with_name("python.exe")), "-m", "setocx_desktop.run", "--background"]
    fails = []
    while run(
        cmd,
        cwd=str(HERE),
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ):
        fails = [t for t in fails if clock() - t < 3600] + [clock()]
        if len(fails) >= 5:
            return 1  # something is really broken: stop trying, the normal shortcut shows the error
        sleep(60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
