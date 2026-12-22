"""Disk use, automatic clean-up and the storage limit. Anything removed goes to the Windows Recycle Bin, never straight
to deletion.
Never touched: setocx.db (ideas, paper results, settings) and the API keys. The history file backtest_v2.db is only
moved when the limit is exceeded.
"""

import ctypes, json, os, pathlib, shutil, sqlite3, subprocess, sys, tempfile, time
from . import paths, store

DEFAULTS = {"storage_auto": True, "storage_cap_mb": 2000}
MAIN, HISTORY, TEMP = "setocx.db", "backtest_v2.db", "backtest.db"
KEEP_REPORT_DAYS, KEEP_BACKUP_DAYS = 30, 2
OWN = {"paper.db": 7, "vault.db": 7, "setocx.db": 3}  # one copy a day, and how many are kept


def settings(c):
    return {"auto": store.get_setting(c, "storage_auto", True), "capMB": store.get_setting(c, "storage_cap_mb", 2000)}


def set_settings(c, auto=None, cap_mb=None):
    if auto is not None:
        store.set_setting(c, "storage_auto", bool(auto))
    if cap_mb is not None:
        store.set_setting(c, "storage_cap_mb", max(200, min(100000, int(cap_mb))))


def backup_dir():
    return None if getattr(sys, "frozen", False) else paths.web_dir().parent / "backup"


def on_disk(p):
    """Space really used on disk (smaller than the file size when Windows compresses the file)."""
    if os.name == "nt":
        f = ctypes.windll.kernel32.GetCompressedFileSizeW
        f.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
        f.restype = ctypes.c_ulong
        hi = ctypes.c_ulong(0)
        lo = f(str(p), ctypes.byref(hi))
        if lo != 0xFFFFFFFF or ctypes.GetLastError() == 0:
            return (hi.value << 32) + lo
    return p.stat().st_size


def size(p):
    if p is None:
        return 0
    try:
        return sum(on_disk(f) for f in p.rglob("*") if f.is_file()) if p.is_dir() else (on_disk(p) if p.exists() else 0)
    except OSError:
        return 0


def _alive(pid):
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
            return int(pid) > 0
        except PermissionError:
            return True
        except (OSError, ValueError, TypeError):
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    code = ctypes.c_ulong(0)
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259


def busy():
    """True while a history download or backtest is using the files."""
    from . import routes

    if routes.BT["state"] == "running":
        return True
    try:
        s = json.loads((paths.data_dir() / "reports" / "m5_status.json").read_text(encoding="utf-8"))
        return s.get("state") == "running" and _alive(s.get("pid", 0))
    except (OSError, ValueError):
        return False


def recycle(p):
    """Move one file or folder to the Recycle Bin. Returns True only if it is really gone from its place."""
    if os.name != "nt":
        return False

    class OP(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("aborted", ctypes.c_int),
            ("maps", ctypes.c_void_p),
            ("title", ctypes.c_wchar_p),
        ]

    # allow undo (= Recycle Bin), silent, no confirmation, no error window, but warn before any permanent delete
    op = OP(None, 3, str(p.resolve()) + "\0", None, 0x40 | 0x4 | 0x10 | 0x400 | 0x4000, 0, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not p.exists()


def _old(p, days, now):
    st = p.stat()
    return now - max(st.st_mtime, st.st_ctime) > days * 86400


def finished_files(now=None):
    """Files that are no longer needed: the temporary backtest download, old reports and logs, old engine backups."""
    now = now or time.time()
    d = paths.data_dir()
    out = []
    if (d / TEMP).exists():
        out.append(d / TEMP)
    rep, b = d / "reports", backup_dir()
    if rep.is_dir():
        out += [f for f in rep.iterdir() if f.is_file() and _old(f, KEEP_REPORT_DAYS, now)]
    if b and b.is_dir():
        out += [f for f in b.iterdir() if _old(f, KEEP_BACKUP_DAYS, now)]
    return out


def usage(c):
    d = paths.data_dir()
    b = backup_dir()
    mb = lambda n: round(n / 1048576, 1)
    parts = {
        "app": size(d / MAIN),
        "history": size(d / HISTORY),
        "temporary": size(d / TEMP),
        "reports": size(d / "reports"),
        "backups": size(b) + size(d / "snapshots"),
    }
    return {
        "parts": {k: mb(v) for k, v in parts.items()},
        "totalMB": mb(sum(parts.values())),
        "freeGB": round(shutil.disk_usage(d).free / 1073741824, 1),
        "busy": busy(),
        "settings": settings(c),
        "backup": backup_state(c),
        "lastClean": store.get_setting(c, "storage_last_clean", None),
    }


def compress_history(c):
    """Windows file compression: the history stays readable by the backtest but takes less space."""
    p = paths.data_dir() / HISTORY
    if os.name != "nt" or not p.exists():
        return
    mark = f"{p.stat().st_size}:{int(p.stat().st_mtime)}"
    if store.get_setting(c, "storage_compressed", "") == mark:
        return
    subprocess.run(
        ["compact", "/c", "/i", "/exe:XPRESS8K", str(p)], capture_output=True, timeout=900, creationflags=0x08000000
    )
    store.set_setting(c, "storage_compressed", mark)


def clean(c, now=None):
    """Move finished files to the Recycle Bin; if SETOCX is still above the limit, move the downloaded history too."""
    if busy():
        return {"state": "busy", "movedMB": 0, "files": []}
    now = now or time.time()
    moved, total = [], 0

    def move(p):
        nonlocal total
        n = size(p)
        if recycle(p):
            moved.append(p.name)
            total += n

    for p in finished_files(now):
        move(p)
    h = paths.data_dir() / HISTORY
    if h.exists() and usage(c)["totalMB"] > settings(c)["capMB"]:
        move(h)
    out = {"state": "ok", "movedMB": round(total / 1048576, 1), "files": moved, "at": int(now)}
    if moved:
        store.set_setting(c, "storage_last_clean", out)
    return out


def _copy(src, out):
    """A whole copy or none: made under another name, then renamed."""
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    a, b = sqlite3.connect(src, timeout=30), sqlite3.connect(tmp)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    tmp.replace(out)


def back_up(now=None):
    """Daily copies of every database that can't be downloaded again, in the snapshots folder. Returns the copies
    made."""
    d = paths.data_dir()
    s = d / "snapshots"
    day = time.strftime("%Y%m%d", time.gmtime(now or time.time()))
    made = []
    for name, keep in OWN.items():
        src, stem = d / name, name[:-3]
        out = s / f"{stem}-{day}.db"
        if not src.exists() or out.exists():
            continue
        s.mkdir(exist_ok=True)
        _copy(src, out)
        made.append(out.name)
        for old in sorted(s.glob(f"{stem}-????????.db"))[:-keep]:
            old.unlink()
    return made


def newest(folder):
    """{database: its newest daily copy in this folder}"""
    return {n: l[-1] for n in OWN if (l := sorted(folder.glob(f"{n[:-3]}-????????.db")))}


def set_copy_folder(c, text):
    """Where the second copy goes: a folder on another drive, a USB stick or a synced folder. Empty = no second copy."""
    text = (text or "").strip().strip('"')
    if text:
        p = pathlib.Path(text)
        if not p.is_absolute() or not p.is_dir():
            raise ValueError("That folder does not exist. Paste its full path, for example E:\\Backup.")
        if p.resolve().is_relative_to(paths.data_dir().resolve()):
            raise ValueError("Choose a folder outside SETOCX's own data folder.")
    store.set_setting(c, "backup_folder", text)
    store.set_setting(c, "backup_copy_error", "")


def second_copy(c):
    """Copies the newest backup of each database to the chosen folder, in SETOCX-backup, and keeps as many there."""
    folder = store.get_setting(c, "backup_folder", "")
    if not folder:
        return []
    made = []
    try:
        if not pathlib.Path(folder).is_dir():
            raise OSError("the folder is not there (is the drive connected?)")
        t = pathlib.Path(folder) / "SETOCX-backup"
        t.mkdir(exist_ok=True)
        for name, src in newest(paths.data_dir() / "snapshots").items():
            out = t / src.name
            if not out.exists():
                shutil.copyfile(src, out.with_suffix(".tmp"))
                out.with_suffix(".tmp").replace(out)
                made.append(out.name)
            for old in sorted(t.glob(f"{name[:-3]}-????????.db"))[: -OWN[name]]:
                old.unlink()
        err = ""
    except OSError as e:
        err = str(e.strerror or e)[:150]
    if err != store.get_setting(c, "backup_copy_error", ""):
        store.set_setting(c, "backup_copy_error", err)
    return made


def restore_test(c, now=None, force=False):
    """Once a week: puts the newest copies back into a temporary folder, as a real restore would, and reads every table.
    Nothing live is touched."""
    now = int(now or time.time())
    last = store.get_setting(c, "restore_test", None)
    if last and not force and now - last["at"] < 7 * 86400:
        return last
    folder = store.get_setting(c, "backup_folder", "")
    t = pathlib.Path(folder) / "SETOCX-backup" if folder else None
    use = newest(t) if t and t.is_dir() else {}
    use = use or newest(paths.data_dir() / "snapshots")
    if not use:
        return None
    err, rows = "", 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, src in use.items():
            try:
                f = pathlib.Path(tmp) / name
                shutil.copyfile(src, f)
                x = sqlite3.connect(f)
                try:
                    if (r := x.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                        raise sqlite3.DatabaseError(r)
                    tables = [
                        q[0]
                        for q in x.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        )
                    ]
                    if not tables:
                        raise sqlite3.DatabaseError("it is empty")
                    rows += sum(x.execute(f'SELECT COUNT(*) FROM "{q}"').fetchone()[0] for q in tables)
                finally:
                    x.close()
            except (OSError, sqlite3.Error) as e:
                err = err or f"{src.name}: {e}"[:150]
    out = {"at": now, "ok": not err, "error": err, "rows": rows, "files": sorted(p.name for p in use.values())}
    store.set_setting(c, "restore_test", out)
    return out


def backup_state(c, now=None):
    l = newest(paths.data_dir() / "snapshots")
    r = store.get_setting(c, "restore_test", None)
    return {
        "last": min((p.stat().st_mtime for p in l.values()), default=None),
        "folder": store.get_setting(c, "backup_folder", ""),
        "copyError": store.get_setting(c, "backup_copy_error", ""),
        "restoreTest": r,
        "restoreError": (r or {}).get("error", ""),
    }


def tick():
    """Called from the refresh loop."""
    try:
        back_up()
    except (OSError, sqlite3.Error):
        pass  # a full disk must not stop the clean-up that frees it. health.py says when copies are missing
    c = store.conn()
    second_copy(c)
    restore_test(c)
    if busy():
        return "busy"
    compress_history(c)
    if not settings(c)["auto"]:
        return "off"
    return clean(c)["state"]
