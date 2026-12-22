"""Opens the real screens in a real browser, with made-up prices, and checks what a person would see. Skipped when
Playwright or a browser is missing, unless SETOCX_NEED_BROWSER is set (as on GitHub)."""

import math, os, random, threading, time
import pytest
from test_desktop import env  # noqa: F401

NEED = bool(os.environ.get("SETOCX_NEED_BROWSER"))
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    if NEED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

PAGES = [
    "today",
    "paper",
    "time",
    "overview",
    "markets",
    "vault",
    "intelligence",
    "research",
    "analytics",
    "simulator",
    "settings",
]


def browser(p):
    """Edge is on every Windows PC. Elsewhere: Chrome, then Playwright's own browser."""
    err = None
    for how in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
        try:
            return p.chromium.launch(**how)
        except Exception as e:
            err = e
    if NEED:
        raise err
    pytest.skip("no browser found")


def fill(db, config):
    c = db.connect()
    now = int(time.time()) // 3600 * 3600
    rg = random.Random(1)
    for s in config.CRYPTO + config.STOCKS:
        crypto, p, out = s in config.CRYPTO, 100.0, []
        for t in range(now - 60 * 86400, now, 3600):
            g = time.gmtime(t)
            if not crypto and (g.tm_wday > 4 or not 14 <= g.tm_hour <= 20):
                continue
            o = p
            p *= math.exp(rg.gauss(0, 0.006))
            out.append(
                (s, "1h", t, o, max(o, p) * 1.002, min(o, p) * 0.998, p, 1000, "coinbase" if crypto else "alpaca-iex")
            )
        c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)", out)
    for n in ("coinbase", "alpaca-bars", "alpaca-news"):
        db.ok(c, n)
    c.commit()
    c.close()


@pytest.fixture
def page(env):
    import uvicorn
    from tradebot import config, db

    c, _, home = env
    fill(db, config)
    srv = uvicorn.Server(uvicorn.Config(c.app, host="127.0.0.1", port=0, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        assert t.is_alive()
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    try:
        with sync_playwright() as p:
            b = browser(p)
            pg = b.new_page(viewport={"width": 1360, "height": 900})
            pg.errors = []
            pg.on("pageerror", lambda e: pg.errors.append(str(e)))
            pg.root = f"http://127.0.0.1:{port}/"
            pg.route(
                "**/*", lambda r: r.continue_() if r.request.url.startswith(pg.root) else r.abort()
            )  # nothing leaves this PC
            pg.add_init_script(
                "try { sessionStorage.setItem('sx.welcome', '1') } catch (e) {}"
            )  # the first run goes to Settings once
            pg.clock.install()
            yield pg
            b.close()
    finally:
        srv.should_exit = True
        t.join(10)


def show(pg, route):
    pg.goto("about:blank")
    pg.goto(pg.root + "#/" + route)
    pg.clock.run_for(3500)
    pg.wait_for_function("document.querySelector('#view')?.innerText.length > 40")


def test_every_page_opens_without_an_error(page):
    for r in PAGES:
        show(page, r)
        assert page.evaluate("location.hash") == "#/" + r
        text = page.inner_text("#view")
        assert "undefined" not in text and "NaN" not in text and "[object" not in text, r
    assert page.errors == []


def test_a_failed_update_is_shown_and_then_recovers(page):
    """The old fault: one failed update froze the screen, which still said the data was live."""
    show(page, "overview")
    state = lambda: page.inner_text(".conn")
    assert "Not updating" not in state()
    page.route("**/api/feed*", lambda r: r.abort())
    page.clock.run_for(61000)
    page.wait_for_function("document.querySelector('.conn').innerText.includes('Not updating')")
    page.unroute("**/api/feed*")
    page.clock.run_for(61000)
    page.wait_for_function("!document.querySelector('.conn').innerText.includes('Not updating')")
    assert page.errors == []


def test_a_problem_is_shown_above_every_page_and_goes_away(page, monkeypatch):
    from setocx_desktop import health

    monkeypatch.setitem(health._state, "problems", [{"key": "x", "text": "No new coin prices <b>are</b> arriving."}])
    for r in ("overview", "settings"):
        show(page, r)
        page.wait_for_selector("#sxhealth .note")
        assert page.inner_text("#sxhealth") == "No new coin prices <b>are</b> arriving."
    monkeypatch.setitem(health._state, "problems", [])
    page.clock.run_for(61000)
    page.wait_for_function("!document.querySelector('#sxhealth .note')")


def test_second_backup_folder_can_be_set_on_the_settings_page(page, tmp_path_factory):
    d = tmp_path_factory.mktemp("copy")
    show(page, "settings")
    page.wait_for_selector("#stcopy")
    page.fill("#stcopy", str(d))
    page.click("[data-act=stsave]")
    page.wait_for_function("document.querySelector('#view').innerText.includes('Second copy is on')")
    assert (d / "SETOCX-backup").is_dir() and page.errors == []


def test_backup_dates_and_long_source_messages_in_settings(page):
    """Two old faults: backup dates shown as January, and a long status that ran out of its card."""
    feed = page.request.get(page.root + "api/feed").json()
    feed["sources"].append(
        {"name": "coindesk", "lastOkAt": feed["generatedAt"], "fault": True, "error": "Too many requests: " + "x" * 120}
    )
    page.route("**/api/feed*", lambda r: r.fulfill(json=feed))
    page.set_viewport_size({"width": 1000, "height": 900})
    show(page, "settings")
    page.wait_for_selector("#stcopy")
    page.click("[data-act=stsave]")
    page.wait_for_function("document.querySelector('#view').innerText.includes('Last backup')")
    text = page.inner_text("#view")
    today = time.strftime("%d %b", time.gmtime())
    assert f"Last backup: {today}" in text and f"Restore test passed {today}" in text
    outside = """() => [...document.querySelectorAll('#view .card')].flatMap(c => [...c.querySelectorAll('td')]
      .filter(e => !e.closest('.tscroll') && e.getBoundingClientRect().right > c.getBoundingClientRect().right + 1)).length"""
    assert page.evaluate(outside) == 0 and page.errors == []


def test_reliability_line_shows_when_settings_opens_first(page):
    """It was missing when the first self-check answered after Settings was already drawn."""
    up = {"pct": 99.5, "days": 3, "goalDays": 30, "goal": 99}
    page.route("**/api/selfcheck*", lambda r: r.fulfill(json={"ok": True, "problems": [], "uptime": up}))
    page.goto(page.root + "#/settings")
    page.wait_for_selector("#sxup", state="attached")
    assert page.inner_text("#sxup") == ""
    page.fill("#stcopy", "typing")
    page.clock.run_for(3500)
    page.wait_for_function("document.querySelector('#sxup').innerText.includes('99.5%')")
    assert page.input_value("#stcopy") == "typing" and page.errors == []
