"""Self-check: says in plain words when prices, virtual trades or backups have stopped. Reads only, except for one
Windows message when a problem starts.

It runs in its own thread, so it still works when the update loop hangs. It cannot warn about SETOCX itself being closed
or the PC being off.
"""

import os, subprocess, threading, time

LATE, FIRST = (
    12 * 60,
    30 * 60,
)  # seconds without an update before it counts as stopped; the very first update may download a year of prices
BACKUP_LATE = 2 * 86400
GROUPS = (("coin prices", ("coinbase", "kraken")), ("stock prices", ("alpaca-bars", "yahoo-bars")))
_beat = {}  # job -> when it last finished
_state = {"since": time.time(), "problems": [], "checkedAt": None}
_told = set()


def beat(job, now=None):
    _beat[job] = now or time.time()


def _late(job, now):
    """A job that has never finished gets longer, counted from the start (or from when the PC woke up)."""
    done = _beat.get(job)
    since = _state["since"]
    return now - max(done or 0, since) > (LATE if done else FIRST)


def problems(now=None):
    from tradebot import config
    from . import paperbook, recheck, storage, store

    now = now or time.time()
    out = []
    c = store.conn()
    try:
        if _late("update", now):
            out.append(("update", "SETOCX has stopped updating. Close it and open it again."))
        else:
            ok = {r["name"]: r["last_ok_at"] or 0 for r in c.execute("SELECT name, last_ok_at FROM source_health")}
            for what, names in GROUPS:
                if (
                    "update" in _beat
                    and (config.CRYPTO if what == "coin prices" else config.STOCKS)
                    and now - max(_state["since"], *(ok.get(n, 0) for n in names)) > LATE
                ):
                    out.append(
                        (
                            what,
                            (
                                f"No new {what} are arriving. Check the internet connection. Open trades can't reach their"
                                " stop or target until prices return."
                            ),
                        )
                    )
        if _late("trades", now):
            out.append(("trades", "Virtual trades have stopped updating. Close SETOCX and open it again."))
        elif paperbook.last_error["text"]:
            out.append(("trades", "Part of the virtual account can't update: " + paperbook.last_error["text"]))
        if t := recheck.problem():
            out.append(("recheck", t))
        b = storage.backup_state(c, now)
        if (
            b["last"] is None
            and now - _state["since"] > FIRST
            or b["last"]
            and now - b["last"] > BACKUP_LATE
            and now - _state["since"] > FIRST
        ):
            out.append(("backup", "Your daily backup has not been made. Check that this drive has free space."))
        if b["copyError"]:
            out.append(("copy", "The second backup copy failed: " + b["copyError"]))
        if b["restoreError"]:
            out.append(("restore", "A backup could not be read back: " + b["restoreError"]))
    finally:
        c.close()
    return [{"key": k, "text": t} for k, t in out]


def status():
    return {"ok": not _state["problems"], **{k: _state[k] for k in ("problems", "checkedAt")}}


TOAST = (
    "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]>$null;"
    "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
    "$t=$x.GetElementsByTagName('text');$t.Item(0).AppendChild($x.CreateTextNode('SETOCX needs a"
    " look'))>$null;$t.Item(1).AppendChild($x.CreateTextNode($env:SX_TEXT))>$null;"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)


def tell(text):
    """One Windows message, for when SETOCX runs in the background. The text goes through the environment, never into
    the command."""
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", TOAST],
            env={**os.environ, "SX_TEXT": text[:200]},
            timeout=30,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def check(now=None):
    """One look. Each problem is announced once, and again only after it was solved and came back."""
    now = now or time.time()
    if _state["checkedAt"] and now - _state["checkedAt"] > 300:
        _state["since"] = now  # the PC slept: give everything time to catch up
    _state["checkedAt"] = now
    try:
        p = problems(now)
    except Exception as e:
        p = [
            {
                "key": "database",
                "text": f"SETOCX can't read its own data ({type(e).__name__}). Close it and open it again.",
            }
        ]
    new = [x for x in p if x["key"] not in _told]
    _told.intersection_update(x["key"] for x in p)
    _told.update(x["key"] for x in new)
    _state["problems"] = p
    for x in new:
        tell(x["text"])
    return p


def loop():
    _state["since"] = time.time()
    while True:
        check()
        time.sleep(60)
