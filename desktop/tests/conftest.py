import pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in (ROOT / "tradebot", ROOT / "desktop", ROOT / "tradebot" / "tests"):
    sys.path.insert(0, str(p))
