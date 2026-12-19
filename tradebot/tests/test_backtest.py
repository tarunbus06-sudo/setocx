import numpy as np, pandas as pd
from tradebot import backtest as bt, features, config

def test_frame_is_causal_and_matches_live_features():
    conn = bt.synthetic(seed=1, months=2, stocks=("SPY",), crypto=("BTC-USD",))
    bars, _ = bt.load_db(conn)
    df = bars["BTC-USD"].iloc[:1200].reset_index(drop=True)
    full = features.compute_frame(df)
    for i in (400, 900, 1199):
        trunc = features.compute_frame(df.iloc[:i + 1]).iloc[-1]
        assert np.allclose(trunc.values.astype(float), full.iloc[i].values.astype(float), equal_nan=True)   # no lookahead
        live = features.compute(df.iloc[:i + 1].to_dict("records"))                   # same history: must match exactly
        for k in ("price", "ret_5", "ret_24", "sma_ratio", "vol_ratio", "daily_atr", "stop_atr", "rsi", "atr"):
            assert abs(live[k] - full.iloc[i][k]) < 1e-9, k
        short = features.compute(df.iloc[i - 99:i + 1].to_dict("records"))            # 100-bar window: indicators converge
        assert abs(short["rsi"] - full.iloc[i]["rsi"]) < 1.0

def test_decisions_use_only_past_news():
    conn = bt.synthetic(seed=2, months=2, stocks=("SPY",), crypto=("BTC-USD",))
    bars, news = bt.load_db(conn)
    t_first = bt.decision_table(bars, news)
    # shift all news 3 days into the future: every decision must then see no news
    shifted = {s: [(p + 3 * 86400, a, b) for p, a, b in v] for s, v in news.items()}
    tbl = bt.decision_table(bars, shifted)
    early = [r for r in tbl if r[0] < min(p for v in shifted.values() for p, _, _ in v)]
    assert early and all(r[3][1] == 0 for r in early)
    assert any(r[3][1] > 0 for r in t_first)

def run_small(informative, setups=(config.SETUP_1H,)):
    conn = bt.synthetic(seed=3, months=9, informative=informative)
    res = bt.evaluate_all(conn, tune_m=3, holdout_m=1, setups=setups)
    return res["setups"][setups[0].name], res

def test_walk_forward_runs_and_reports(tmp_path):
    res, full = run_small(True)
    m = res["modes"]["news+price"]["classes"]["all"]
    assert m["oos"]["trades"] > 30 and m["holdout"]["trades"] > 0
    assert len(res["modes"]["news+price"]["log"]) == 5          # months 3..7 tested, month 8 held out
    bt.write_report(str(tmp_path / "r.md"), full, "test")
    assert "Calibration" in (tmp_path / "r.md").read_text()

def test_null_world_has_no_edge_and_news_helps_when_informative():
    null = run_small(False)[0]["modes"]["news+price"]["classes"]["all"]["oos"]
    assert null["avg_R"] < 0.1                                   # random walk + random news: no edge
    inf = run_small(True)[0]["modes"]
    assert inf["news+price"]["classes"]["all"]["oos"]["avg_R"] > inf["price-only"]["classes"]["all"]["oos"]["avg_R"]


def test_setup_comparison_row_present(tmp_path):
    _, full = run_small(True, (config.SETUP_1H, config.SETUP_15M))
    assert set(full["setups"]) == {config.SETUP_1H.name, config.SETUP_15M.name}
    bt.write_report(str(tmp_path / "r.md"), full, "t")
    assert "Setup comparison" in (tmp_path / "r.md").read_text()
