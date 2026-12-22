from setocx_desktop import single


def test_lock_is_exclusive_and_released():
    import subprocess, sys, os

    if os.name != "nt":
        return
    code = "from setocx_desktop import single; print(single.acquire('test-lock'))"
    run = lambda: subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    ).stdout.strip()
    assert single.acquire("test-lock") and run() == "False"
    single.release("test-lock")
    assert run() == "True"


def test_only_the_app_window_matches():
    ok = single.is_dashboard
    assert ok("SETOCX \u00b7 Overview", "msedge.exe") and ok("SETOCX", "msedge.exe")
    assert not ok("SETOCX \u00b7 Overview and 3 more pages - Personal - Microsoft\u200b Edge", "msedge.exe")
    assert not ok("SETOCX", "cmd.exe") and not ok("SETOCX notes", "msedge.exe")


def test_keep_one_closes_extras(monkeypatch):
    closed, focused = [], []
    monkeypatch.setattr(single, "windows", lambda: [1, 2, 3])
    monkeypatch.setattr(single, "close", closed.append)
    monkeypatch.setattr(single, "focus", focused.append)
    assert single.keep_one() and closed == [2, 3] and focused == [1]
