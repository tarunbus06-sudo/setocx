import argparse, json, time
from . import config, db, ingest, ranker, paper

def cycle(conn):
    c, n = ingest.run_ingest(conn)
    settled = paper.settle(conn)
    ideas, watch = ranker.rank_all(conn)
    saved = ranker.save(conn, ideas) + ranker.save(conn, ranker.rank_spike(conn)); ranker.save_watch(conn, watch)
    print(f"ingested {c} candles, {n} new headlines; settled {settled}; {len(saved)} new ideas")
    for r in conn.execute("SELECT * FROM ideas WHERE status='open' ORDER BY score DESC"):
        print(f"  {r['symbol']:9} {r['direction']:5} score {r['score']:5.1f} entry {r['entry']:.4f} stop {r['stop']:.4f} tgt {r['target']:.4f}")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["run", "loop", "stats"])
    p.add_argument("--every", type=int, default=config.POLL_SECONDS)
    a = p.parse_args(); conn = db.connect()
    if a.cmd == "run": cycle(conn)
    elif a.cmd == "stats": print(json.dumps(paper.track_record(conn), indent=2, default=str))
    else:
        while True:
            cycle(conn); time.sleep(a.every)

if __name__ == "__main__":
    main()
