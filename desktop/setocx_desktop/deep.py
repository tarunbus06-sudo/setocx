"""Optional "Deep analysis": Claude Opus reviews the engine's candidate ideas using the user's own Claude subscription,
through Claude Code in headless mode (`claude -p`). No API key, no API billing. ANALYSIS ONLY: Claude is given no tools,
the prompt contains only the idea data, and the answer is stored as text. Nothing here places or suggests orders.
The dashboard works fully without this."""

import hashlib, json, os, shutil, subprocess, tempfile, time
from . import analysis

MODEL = "opus"  # Claude Code alias for the current Opus
EFFORT = "high"
TIMEOUT_S = 420

from .analysis import Analysis, Point, SYSTEM, schema, eligible, idea_payload, clip as _clip  # noqa


# ---------- claude CLI ----------
def claude_path():
    return shutil.which("claude")


def _env():
    """Run Claude Code on the subscription login: an API key in the environment would switch it to API billing."""
    e = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    e["CLAUDE_CODE_SKIP_PROMPT_HISTORY"] = "1"
    return e


def _run(args, prompt, timeout):
    exe = claude_path()
    if not exe:
        raise FileNotFoundError("Claude Code is not installed")
    with tempfile.TemporaryDirectory(
        prefix="setocx-deep-"
    ) as cwd:  # empty folder: no CLAUDE.md, hooks or project files to load
        return subprocess.run(
            [exe, "-p", *args],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=_env(),
            encoding="utf-8",
            errors="replace",
        )


BASE_ARGS = [
    "--model",
    MODEL,
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--output-format",
    "json",
    "--permission-mode",
    "dontAsk",
    "--max-turns",
    "3",
    "--setting-sources",
    "project",
    "--disable-slash-commands",
]  # no user-level hooks, plugins or skills; cwd is an empty temp dir


def check():
    """Is Claude Code installed and signed in? Uses one tiny request."""
    if not claude_path():
        return {
            "ok": False,
            "installed": False,
            "message": (
                "Claude Code is not installed on this PC. Deep analysis is optional; the dashboard works without it."
            ),
        }
    try:
        p = _run(BASE_ARGS + ["--effort", "low"], "Reply with the single word OK.", 120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "installed": True, "message": "Claude Code did not answer in time."}
    out = _parse(p.stdout)
    if p.returncode != 0 or not out or out.get("is_error"):
        text = str((out or {}).get("result") or p.stderr or "")[:200].lower()
        if "login" in text or "auth" in text or "sign" in text:
            return {
                "ok": False,
                "installed": True,
                "message": "Claude Code is not signed in. Open Claude Code once and sign in with your Claude account.",
            }
        return {"ok": False, "installed": True, "message": "Claude Code gave an error. Open it once to check it works."}
    return {"ok": True, "installed": True, "message": "Claude Code works with your Claude account."}


def _parse(stdout):
    try:
        return json.loads(stdout)
    except Exception:
        return None


# ---------- run ----------
def analyse_one(payload):
    args = BASE_ARGS + ["--effort", EFFORT, "--append-system-prompt", SYSTEM, "--json-schema", json.dumps(schema())]
    p = _run(args, analysis.user_prompt(payload), TIMEOUT_S)
    out = _parse(p.stdout)
    if p.returncode != 0 or not out or out.get("is_error"):
        raise RuntimeError("Claude Code reported an error")
    so = out.get("structured_output")
    if so is None:
        so = analysis.extract_json(out.get("result") or "", Analysis.model_validate)
    return Analysis.model_validate(so)


def analyse_batch(payloads):
    """Up to MAX_IDEAS_PER_RUN ideas in one claude call (saves Claude Code's per-call overhead). Raises if the answer
    does not cover every idea once."""
    ids = [p["idea_id"] for p in payloads]
    args = BASE_ARGS + [
        "--effort",
        EFFORT,
        "--append-system-prompt",
        SYSTEM + analysis.BATCH_NOTE,
        "--json-schema",
        json.dumps(schema(True)),
    ]
    p = _run(args, analysis.batch_prompt(payloads), TIMEOUT_S * 2)
    out = _parse(p.stdout)
    if p.returncode != 0 or not out or out.get("is_error"):
        raise RuntimeError("Claude Code reported an error")
    so = out.get("structured_output")
    if so is None:
        so = analysis.extract_json(out.get("result") or "", lambda o: o["reviews"])
    return analysis.check_batch(so["reviews"], ids)


def analyse(c, idea_ids=None, now=None, progress=None, force_ids=(), once_per_idea=False):
    return analysis.run(
        c, "claude", MODEL, analyse_one, idea_ids, now, progress, once_per_idea, analyse_batch, force_ids
    )


def cached(c, idea_id):
    return analysis.cached(c, idea_id)
