"""SETOCX local dashboard: starts the engine on 127.0.0.1 and opens the dashboard in your browser."""

import json, os, socket, subprocess, sys, threading, time, urllib.request, webbrowser
import uvicorn
from . import paths, server, single

PORT = 8765


def port_free(p):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", p))
        return True
    except OSError:
        return False
    finally:
        s.close()


def open_ui(url):
    """Opens the dashboard as its own Microsoft Edge window; falls back to the default browser."""
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        exe = os.path.join(os.getenv(base) or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}"])
                return
            except OSError:
                break
    webbrowser.open(url)


def already_running():
    """True if SETOCX itself is already answering on the usual port (second click on the shortcut)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/app", timeout=5) as r:
            return json.load(r).get("paperOnly") is True
    except Exception:
        return False


def save_error(e):
    """Records a refresh failure, on its own connection (the failed one may be unusable)."""
    from tradebot import db
    from . import keystore

    try:
        c = db.connect()
        try:
            db.err(c, "refresh", keystore.redact(f"{type(e).__name__}: {e}")[:300])
            c.commit()
        finally:
            c.close()
    except Exception:
        pass


_ai = threading.Lock()


def ai_round():
    """News notes, then the AI council, then the Opus review, in that order: the council may only remove ideas from
    Opus's queue. Returns False if a round is still going."""
    if not _ai.acquire(blocking=False):
        return False
    try:
        from . import council, review, store

        try:
            council.news_notes(store.conn())  # news notes: Gemini if its key is set, else NVIDIA (optional)
        except Exception as e:
            from tradebot import db
            from . import keystore

            c = store.conn()
            db.err(c, "nvidia", keystore.redact(str(e))[:150])
            c.commit()
        council.safe_tick()  # AI council: may only remove ideas from Opus's queue (optional)
        review.tick()  # Opus review of gated ideas (optional, rate-limited)
        return True
    except Exception as e:
        save_error(e)
        return False
    finally:
        _ai.release()


def refresh_loop():
    """Pulls fresh prices and news every few minutes and lets the rules look for ideas. The AI steps can take many
    minutes, so they run beside it, one round at a time."""
    from tradebot import config, db, ingest, learn
    from . import health, uptime

    while True:
        try:
            conn = db.connect()
            ingest.run_ingest(conn)
            learn.run_cycle(conn, weekly=False)  # settle, then champion, spike and shadow ideas
            learn.weekly_job_background(config.DB_PATH)  # Sunday learning job and catch-up, in its own thread
            if not _ai.locked():
                threading.Thread(
                    target=ai_round, daemon=True, name="ai-round"
                ).start()  # never makes prices or new ideas wait
            if conn.execute("SELECT 1 FROM source_health WHERE name='refresh'").fetchone():
                db.ok(conn, "refresh")
                conn.commit()  # an earlier failure is over
            from . import versus

            versus.tick()  # NVIDIA's own verdict on the same ideas, recorded only (optional, own thread)
            health.beat("update")
            uptime.mark()
        except Exception as e:
            save_error(e)
        try:
            from . import storage

            storage.tick()  # moves finished files to the Recycle Bin
        except Exception:
            pass
        time.sleep(max(120, config.POLL_SECONDS))


def main(background=False):
    if not single.acquire("engine") or (not port_free(PORT) and already_running()):
        for _ in range(60):  # a second click while the first copy is still starting
            if already_running():
                break
            time.sleep(1)
        if background:
            return  # started with Windows while SETOCX is already open
        time.sleep(2 if not single.windows() else 0)  # the first copy may be opening its window right now
        if not single.keep_one():
            open_ui(f"http://127.0.0.1:{PORT}/")
        return
    (paths.data_dir() / "closed-on-purpose").unlink(missing_ok=True)  # opened again after "Stop SETOCX" (see watch.pyw)
    if not background:
        single.close_all()
    port = PORT if port_free(PORT) else 0
    app = server.build_app()
    if port == 0:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    threading.Thread(target=refresh_loop, daemon=True).start()
    from . import vault

    threading.Thread(target=vault.loop, daemon=True).start()  # the user's saved assets: own thread, own database
    from . import timemachine

    threading.Thread(
        target=timemachine.loop, daemon=True
    ).start()  # virtual trades on old dates: own thread, own database, once a week
    from . import paperbook

    threading.Thread(
        target=paperbook.loop, daemon=True
    ).start()  # paper account, forecasts and trade notes: own thread, own database
    from . import health

    threading.Thread(target=health.loop, daemon=True).start()  # says so when prices, trades or backups stop
    if not background:
        threading.Timer(1.5, lambda: open_ui(f"http://127.0.0.1:{port}/")).start()
    print(f"SETOCX is running at http://127.0.0.1:{port}/  (close this window to stop it)")
    srv.run()


if __name__ == "__main__":
    main("--background" in sys.argv[1:])
