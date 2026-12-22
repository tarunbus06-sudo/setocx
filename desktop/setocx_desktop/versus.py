"""Opus vs NVIDIA, in shadow. For every idea Opus reviews, NVIDIA gives its own verdict from the same data, prompt and
schema, without seeing Opus's answer.
It is stored in its own table (ai_shadow) and NEVER reaches the live list, the stop rule or the learning loop: Opus
stays the decision-maker.
Runs in a background thread, one idea at a time through the shared NVIDIA queue (nim._wait), with a daily cap."""

import json, random, threading, time
from . import analysis, keystore, nim, store

DDL = """CREATE TABLE IF NOT EXISTS ai_shadow(idea_id TEXT PRIMARY KEY, model TEXT, prompt TEXT, created_at INTEGER, verdict TEXT, result TEXT,
  tries INTEGER DEFAULT 0, next_try INTEGER DEFAULT 0, error TEXT)"""
DAILY_MAX, MAX_TRIES, RETRY_S = 20, 3, 3600
TARGET = 50  # resolved ideas judged by both before a leader is named
_lock = threading.Lock()


def _conn():
    c = store.conn()
    c.execute(DDL)
    return c


def pending(c, now):
    """Open ideas Opus has reviewed and NVIDIA has not (newest Opus review first)."""
    return c.execute(
        """SELECT i.*, MAX(a.created_at) opus_at FROM ideas i JOIN ai_analysis a ON a.idea_id=i.id AND a.model LIKE 'claude:%' LEFT JOIN ai_shadow s ON s.idea_id=i.id
                        WHERE i.strategy='champion' AND i.status='open' AND i.signal IN ('buy','sell') AND i.expires_at>?
                          AND (s.idea_id IS NULL OR (s.verdict IS NULL AND s.tries<? AND s.next_try<=?)) GROUP BY i.id ORDER BY opus_at DESC""",
        (now, MAX_TRIES, now),
    ).fetchall()


def ask(model, payload):
    msgs = [
        {
            "role": "system",
            "content": (
                analysis.SYSTEM + "\nThe JSON object must match this JSON schema:\n" + json.dumps(analysis.schema())
            ),
        },
        {"role": "user", "content": analysis.user_prompt(payload)},
    ]
    return analysis.clip(
        analysis.Analysis.model_validate(
            analysis.extract_json(nim.stream_chat(model, msgs), analysis.Analysis.model_validate)
        )
    )


def run_once(now=None):
    """Judge what is waiting. Returns how many verdicts were stored. Only one copy runs at a time."""
    if not _lock.acquire(blocking=False):
        return 0
    try:
        c = _conn()
        model = nim.get_model(c)
        done = 0
        if not model or not keystore.is_set("nvidia"):
            return 0
        for r in pending(c, now or time.time()):
            t = int(now or time.time())
            if (
                c.execute("SELECT COUNT(*) n FROM ai_shadow WHERE created_at>=?", (t // 86400 * 86400,)).fetchone()["n"]
                >= DAILY_MAX
            ):
                break
            try:
                a = ask(model, analysis.idea_payload(c, r))
                t = int(now or time.time())
                c.execute(
                    "INSERT OR REPLACE INTO ai_shadow(idea_id,model,prompt,created_at,verdict,result,tries)"
                    " VALUES(?,?,?,?,?,?,1)",
                    (r["id"], model, analysis.PROMPT_VERSION, t, a.verdict, a.model_dump_json()),
                )
                done += 1
            except Exception as e:
                err = keystore.redact(getattr(e, "friendly", None) or f"{type(e).__name__}: {e}")[:150]
                c.execute(
                    "INSERT INTO ai_shadow(idea_id,model,created_at,tries,next_try,error) VALUES(?,?,?,1,?,?) ON"
                    " CONFLICT(idea_id) DO UPDATE SET tries=tries+1, created_at=excluded.created_at,"
                    " next_try=excluded.next_try, error=excluded.error",
                    (r["id"], model, t, t + RETRY_S, err),
                )
                c.commit()
                if isinstance(e, analysis.AuthError):
                    break
            c.commit()
        return done
    finally:
        _lock.release()


def tick():
    """Called from the refresh loop: never waits for NVIDIA."""
    if not _lock.locked():
        threading.Thread(target=run_once, daemon=True, name="opus-vs-nvidia").start()


# ---------- scorecard ----------
def _takes(result, direction):
    """Would this reviewer have put the idea on the top list? Same rule as the live feed: 'confirm', and not pointing
    the opposite way."""
    return result["verdict"] == "confirm" and result.get("direction_view") in (None, "none", direction)


def _side(rows, key):
    out = {}
    for name, want in (("confirmed", True), ("notConfirmed", False)):
        v = [x["r"] for x in rows if x[key] is want]
        out[name] = {
            "trades": len(v),
            "hitRate": round(sum(1 for q in v if q > 0) / len(v), 3) if v else None,
            "avgR": round(sum(v) / len(v), 3) if v else None,
        }
    out["totalR"] = round(sum(x["r"] for x in rows if x[key]), 2)
    return out


def _luck(diffs, boot=4000):
    """One-sided bootstrap: how often the leader would not be ahead if these ideas were drawn again."""
    rng = random.Random(7)
    n = len(diffs)
    return round(sum(1 for _ in range(boot) if sum(rng.choices(diffs, k=n)) <= 0) / boot, 3)


def scorecard(c=None):
    """Fixed before any result was known: each reviewer 'takes' the ideas it confirmed and skips the rest (0R). Both are
    scored on the SAME finished
    ideas, using verdicts given before the idea filled. The leader is the one with the higher total R."""
    c = c or _conn()
    c.execute(DDL)
    agree = both = 0
    rows = []
    late = 0
    for s in c.execute(
        "SELECT s.*, i.direction, i.status, i.filled_at, i.closed_at, i.r_multiple, i.pre_parity, i.data_fault FROM"
        " ai_shadow s JOIN ideas i ON i.id=s.idea_id WHERE s.verdict IS NOT NULL"
    ).fetchall():
        q = (
            "SELECT result FROM ai_analysis WHERE idea_id=? AND model LIKE 'claude:%' AND created_at<=? ORDER BY"
            " created_at DESC LIMIT 1"
        )
        o = c.execute(q, (s["idea_id"], s["created_at"])).fetchone()
        if o:
            both += 1
            agree += json.loads(o["result"])["verdict"] == s["verdict"]
        if s["status"] == "open" or s["r_multiple"] is None or not s["filled_at"] or s["pre_parity"] or s["data_fault"]:
            continue
        o = c.execute(q, (s["idea_id"], s["filled_at"])).fetchone()
        if not o or s["created_at"] > s["filled_at"]:
            late += 1
            continue
        rows.append(
            {
                "r": s["r_multiple"],
                "opus": _takes(json.loads(o["result"]), s["direction"]),
                "nvidia": _takes(json.loads(s["result"]), s["direction"]),
            }
        )
    n = len(rows)
    op, nv = _side(rows, "opus"), _side(rows, "nvidia")
    leader = luck = None
    if n >= TARGET:
        d = [x["r"] * (x["opus"] - x["nvidia"]) for x in rows]
        t = sum(d)
        leader = "tie" if abs(t) < 1e-9 else "opus" if t > 0 else "nvidia"
        if leader != "tie":
            luck = _luck(d if t > 0 else [-x for x in d])
    name = {"opus": "Claude Opus", "nvidia": "NVIDIA"}.get(leader)
    if leader is None:
        head = f"No leader yet: {n} of {TARGET} finished ideas. Needs about {TARGET} before it means anything."
    elif leader == "tie":
        head = f"It is a tie after {n} finished ideas."
    else:
        head = (
            f"{name} is ahead after {n} finished ideas ({op['totalR']:+.2f}R for Opus, {nv['totalR']:+.2f}R for"
            " NVIDIA). " + ("The lead is unlikely to be luck." if luck < 0.05 else "The lead could still be luck.")
        )
    return {
        "headline": head,
        "leader": leader,
        "luck": luck,
        "resolved": n,
        "target": TARGET,
        "judgedByBoth": both,
        "agreementRate": round(agree / both, 3) if both else None,
        "late": late,
        "opus": op,
        "nvidia": nv,
        "waiting": len(pending(c, time.time())),
        "model": nim.get_model(c),
        "note": (
            "Both get the same data and the same instructions. NVIDIA's answer is only recorded; it never changes your"
            " list. Only verdicts given before an idea filled count."
        ),
    }
