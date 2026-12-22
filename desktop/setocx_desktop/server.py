"""Builds the one FastAPI app: engine API + desktop routes + the UI files. Binds to 127.0.0.1 only."""

import json, os
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from . import keystore, paths, routes, store


def build_app():
    from tradebot import api, config, learn
    from . import review

    learn.set_opus_provider(
        review.opus_confirmed_ids
    )  # Opus-confirmed subset of the stop-rule record is joined here, in the desktop layer
    config.DB_PATH = str(paths.data_dir() / "setocx.db")
    os.environ["TRADEBOT_HISTORY_DB"] = str(
        paths.data_dir() / "backtest_v2.db"
    )  # long price history for the weekly learning, if it was downloaded
    store.conn().close()
    try:
        keystore.apply_to_engine()
    except keystore.KeystoreError:
        pass
    app = api.app
    if not getattr(app.state, "sx_built", False):
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])  # blocks DNS-rebinding

        @app.middleware("http")
        async def csrf(request: Request, call_next):
            """All writes (engine and desktop routes): same-machine Origin/Referer only, and JSON content type.
            A cross-site form can only send simple content types, so this blocks forged POSTs from other web pages."""
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                o, rf = request.headers.get("origin"), request.headers.get("referer")
                from urllib.parse import urlsplit

                u = urlsplit(rf) if rf else None
                rf_origin = f"{u.scheme}://{u.netloc}" if u else None
                if (o and not routes.ORIGIN_OK.match(o)) or (rf_origin and not routes.ORIGIN_OK.match(rf_origin)):
                    return JSONResponse({"detail": "bad origin"}, status_code=403)
                if (
                    request.method in ("POST", "PUT", "PATCH")
                    and "application/json" not in request.headers.get("content-type", "").lower()
                ):
                    return JSONResponse({"detail": "JSON required"}, status_code=415)
            r = await call_next(request)
            r.headers.setdefault(
                "Cache-Control", "no-cache"
            )  # the page always matches the installed version after an update
            return r

        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != "/api/feed"]

        @app.get("/api/feed")
        def feed():
            from . import review

            return review.apply_to_feed(api.feed())

        app.include_router(routes.router)
        from . import assistant_routes

        app.include_router(assistant_routes.router)
        from . import council_routes

        app.include_router(council_routes.router)
        from . import vault_routes

        app.include_router(vault_routes.router)
        from . import paper_routes

        app.include_router(paper_routes.router)
        web = paths.web_dir()

        @app.get("/", response_class=HTMLResponse)
        def index():
            html = (web / "index.html").read_text(encoding="utf-8")
            return html.replace("<body>", "<body><script>window.SX_DESKTOP=true</script>", 1)

        app.mount("/", StaticFiles(directory=str(web)), name="web")
        app.state.sx_built = True
    return app
