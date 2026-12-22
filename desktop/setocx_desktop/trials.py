"""How many tests were tried, read from tradebot/docs/TESTS_TRIED.md plus the weekly trainings in the engine's database.
That document is the only list."""

import pathlib

FILE = pathlib.Path(__file__).resolve().parents[2] / "tradebot" / "docs" / "TESTS_TRIED.md"
WEEKLY = {"param": 18, "ml": 3}  # settings compared in one weekly training
LUCK = 0.05


def tables(text):
    """[[row, ...], ...]: the cells of every table in the document, without the heading rows."""
    out, on = [], False
    for line in text.splitlines():
        if line.startswith("|---"):
            on = True
            out.append([])
        elif not line.startswith("|"):
            on = False
        elif on:
            out[-1].append([x.strip() for x in line.strip().strip("|").split("|")])
    return out


def summary(e):
    try:
        done, live = tables(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    weekly = {r["kind"]: r["n"] for r in e.execute("SELECT kind, COUNT(*) n FROM challenger_runs GROUP BY kind")}
    w = sum(WEEKLY.get(k, 1) * n for k, n in weekly.items())
    won = e.execute("SELECT COUNT(*) FROM promotions WHERE promoted=1").fetchone()[0]
    tries = sum(int(r[2]) for r in done) + w
    return {
        "done": [{"date": r[0], "name": r[1], "tries": int(r[2]), "passed": int(r[3]), "text": r[4]} for r in done],
        "running": [{"date": r[0], "name": r[1], "tries": int(r[2])} for r in live],
        "weekly": {"runs": sum(weekly.values()), "tries": w, "passed": won},
        "tries": tries,
        "passed": sum(int(r[3]) for r in done) + won,
        "byLuck": round(tries * LUCK),
    }
