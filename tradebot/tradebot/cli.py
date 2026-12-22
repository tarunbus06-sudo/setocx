import argparse, json, time
from . import config, db, ingest, ranker, paper, learn


def cycle(conn):
    c, n = ingest.run_ingest(conn)
    r = learn.run_cycle(
        conn
    )  # settle, weekly learning job (Sunday 00:00 UTC + catch-up), champion/shadow/all-candidates ideas
    for e in r["weekly"]:
        print(f"weekly job: cutoff {learn._iso(e['cutoff'])} status {e['status']} promoted {e['promoted']}")
    print(f"ingested {c} candles, {n} new headlines; settled {r['settled']}; new ideas {r['saved']}")
    for r in conn.execute("SELECT * FROM ideas WHERE status='open' AND strategy='champion' ORDER BY score DESC"):
        print(
            f"  {r['symbol']:9} {r['direction']:5} score {r['score']:5.1f} entry {r['entry']:.4f} stop {r['stop']:.4f}"
            f" tgt {r['target']:.4f}"
        )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["run", "loop", "stats", "learn", "learn-ml", "parity"])
    p.add_argument("args", nargs="*")
    p.add_argument("--every", type=int, default=config.POLL_SECONDS)
    a = p.parse_args()
    if a.cmd == "parity":  # live-vs-backtest data parity for one symbol/window (needs network + data keys; no DB)
        from . import parity

        raise SystemExit(parity.main(a.args))
    conn = db.connect()
    if a.cmd == "run":
        cycle(conn)
    elif a.cmd == "learn":
        print(json.dumps(learn.weekly_job(conn), indent=2, default=str))
    elif (
        a.cmd
        == "learn-ml"
        # one ML retrain at the latest Sunday cutoff, report written to reports/ml_<date>.md (no promotion, nothing saved)
    ):
        from . import learn_ml

        c = learn.last_sunday(time.time())
        res = learn_ml.retrain(conn, c)
        res.pop("_final", None)
        path = f"reports/ml_{time.strftime('%Y%m%d', time.gmtime(c))}.md"
        learn_ml.write_report(res, path)
        print("wrote", path, "status", res["status"])
    elif a.cmd == "stats":
        print(json.dumps(paper.track_record(conn), indent=2, default=str))
    else:
        while True:
            cycle(conn)
            time.sleep(a.every)


if __name__ == "__main__":
    main()
