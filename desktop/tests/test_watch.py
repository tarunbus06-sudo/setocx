"""The task that opens SETOCX again. The stop test ends only a process it started itself."""

import importlib.machinery, importlib.util, os, pathlib, subprocess, sys, time
import pytest


@pytest.fixture
def w(monkeypatch, tmp_path):
    monkeypatch.setenv("SETOCX_HOME", str(tmp_path))
    f = str(pathlib.Path(__file__).resolve().parent.parent / "watch.pyw")
    l = importlib.machinery.SourceFileLoader("sx_watch", f)
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("sx_watch", l))
    l.exec_module(m)
    m.started = []
    monkeypatch.setattr(m, "start", lambda: m.started.append(1))
    return m


def test_opens_when_closed_and_leaves_an_open_one_alone(w, monkeypatch):
    monkeypatch.setattr(w, "running", lambda: True)
    assert w.look() == "open" and not w.started
    monkeypatch.setattr(w, "running", lambda: False)
    assert w.look() == "started" and w.started == [1]


def test_closed_on_purpose_stays_closed_until_opened(w, monkeypatch):
    w.marker().write_text("x")
    monkeypatch.setattr(w, "running", lambda: False)
    assert w.look() == "closed on purpose" and not w.started
    monkeypatch.setattr(w, "running", lambda: True)
    w.look()
    assert not w.marker().exists()


def test_only_this_folders_processes_match(w):
    h = str(w.HERE)
    app = ["C:\\venv\\python.exe" if os.name == "nt" else "/v/python", "-m", "setocx_desktop.run"]
    assert w.ours(app, h) and not w.ours(app, os.path.dirname(h)) and not w.ours(app, None)
    assert w.ours([app[0], os.path.join(h, "background.pyw")], "/") and not w.ours(
        [app[0], os.path.join(os.path.dirname(h), "background.pyw")], "/"
    )
    assert (
        not w.ours([app[0], "-m", "pytest"], h)
        and not w.ours(["notepad.exe", "start-setocx.bat"], h)
        and not w.ours([], h)
    )


def test_stop_ends_the_app_and_marks_it(w, monkeypatch, tmp_path):
    monkeypatch.setattr(w, "HERE", tmp_path)
    (tmp_path / "setocx_desktop").mkdir()
    (tmp_path / "setocx_desktop" / "__init__.py").touch()
    (tmp_path / "setocx_desktop" / "run.py").write_text("import time; time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-m", "setocx_desktop.run"], cwd=tmp_path)
    time.sleep(1)
    n, left = w.stop()
    assert n >= 1 and left == 0 and p.wait(5) is not None and w.marker().exists()


def test_opening_setocx_forgets_the_stop(w, monkeypatch):
    from setocx_desktop import paths

    assert w.marker() == paths.data_dir() / "closed-on-purpose"
