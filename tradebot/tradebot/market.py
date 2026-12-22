"""US market status computed locally with exchange_calendars (no broker/clock API)."""

from datetime import datetime, timezone
import pandas as pd

_cal = None


def _calendar():
    global _cal
    if _cal is None:
        import exchange_calendars as xc

        _cal = xc.get_calendar("XNYS")
    return _cal


def session_open(now_ts):
    """Opening time (epoch seconds) of the regular US session that is open at now_ts, or None."""
    cal = _calendar()
    now = pd.Timestamp(now_ts, unit="s", tz="UTC")
    return (
        int(cal.previous_open(now + pd.Timedelta(minutes=1)).timestamp())
        if cal.is_open_on_minute(now, ignore_breaks=True)
        else None
    )


def us_status(now_ts=None):
    """-> {"status": open|closed|pre|post, "nextChangeAt": ISO}"""
    cal = _calendar()
    now = pd.Timestamp(now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp(), unit="s", tz="UTC")
    if cal.is_open_on_minute(now, ignore_breaks=True):
        status = "open"
        nxt = cal.next_close(now)
    else:
        nxt = cal.next_open(now)
        status = "closed"
        et = now.tz_convert("America/New_York")
        if cal.is_session(et.date()):
            minutes = et.hour * 60 + et.minute
            if 4 * 60 <= minutes < 9 * 60 + 30:
                status = "pre"
            elif 16 * 60 <= minutes < 20 * 60:
                status = "post"
    return {"status": status, "nextChangeAt": pd.Timestamp(nxt).tz_convert("UTC").isoformat().replace("+00:00", "Z")}
