"""One-time side experiment: NVIDIA and Opus each judge the same ideas with the same prompt and schema.
Verdicts go only to experiments/decision_compare.jsonl. The app database is opened read-only; live settings and verdicts
are untouched.
"""

import json, pathlib, sqlite3, sys, time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "desktop"), str(ROOT / "tradebot")]
from setocx_desktop import analysis, deep, keystore, nim, paths

c = sqlite3.connect((paths.data_dir() / "setocx.db").as_uri() + "?mode=ro", uri=True)
c.row_factory = sqlite3.Row
payloads = [analysis.idea_payload(c, r) for r in analysis.eligible(c)]
ids = [p["idea_id"] for p in payloads]
nv_model = nim.get_model(c)
assert payloads, "no eligible ideas"


def nvidia():
    """Streams the answer: the hosted reasoning model is slow and a plain request gets cut off by the gateway."""
    import requests

    msgs = [
        {
            "role": "system",
            "content": (
                analysis.SYSTEM
                + analysis.BATCH_NOTE
                + "\nThe JSON object must match this JSON schema:\n"
                + json.dumps(analysis.schema(True))
            ),
        },
        {"role": "user", "content": analysis.batch_prompt(payloads)},
    ]
    for n in range(3):
        t0 = time.time()
        text, think, fin = [], 0, None
        try:
            with requests.post(
                nim.BASE + "/chat/completions",
                headers=nim._headers(),
                stream=True,
                timeout=(30, 240),
                json={"model": nv_model, "temperature": 0.1, "max_tokens": 16000, "stream": True, "messages": msgs},
            ) as r:
                print("nvidia attempt", n + 1, "http", r.status_code, flush=True)
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line.startswith(b"data: {"):
                        continue
                    ch = (json.loads(line[6:]).get("choices") or [{}])[0]
                    d = ch.get("delta") or {}
                    text.append(d.get("content") or "")
                    think += bool(d.get("reasoning_content"))
                    fin = ch.get("finish_reason") or fin
            o = analysis.extract_json("".join(text), lambda o: o["reviews"])
            print("nvidia answered in", round(time.time() - t0), "s", fin, flush=True)
            return analysis.check_batch(o["reviews"], ids), n + 1
        except Exception as e:
            print(
                "failed after",
                round(time.time() - t0),
                "s:",
                keystore.redact(f"{type(e).__name__}: {str(e)[:300]}"),
                "| finish",
                fin,
                "| thinking chunks",
                think,
                "| text",
                "".join(text)[:200],
                flush=True,
            )
            time.sleep(10)
    raise RuntimeError("NVIDIA gave no valid answer")


with ThreadPoolExecutor(2) as ex:
    fo, fn = ex.submit(deep.analyse_batch, payloads), ex.submit(nvidia)
    res = {}
    for name, f in (("opus", fo), ("nvidia", fn)):
        try:
            r = f.result()
            r, tries = r if isinstance(r, tuple) else (r, 1)
            print(name, "done", flush=True)
            res[name] = {"tries": tries, "reviews": {k: v.model_dump() for k, v in r.items()}}
        except Exception as e:
            res[name] = {"error": keystore.redact(f"{type(e).__name__}: {e}")[:300]}
out = ROOT / "experiments"
out.mkdir(exist_ok=True)
rec = {
    "at": int(time.time()),
    "prompt": analysis.PROMPT_VERSION,
    "nvidia_model": nv_model,
    "opus_model": deep.MODEL,
    "payloads": payloads,
    "results": res,
}
with open(out / "decision_compare.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, default=str) + "\n")
print(json.dumps({"model": nv_model, "payloads": payloads, "results": res}, indent=1, default=str))
