"""The share of planned updates that were made. The PC's clocks are made up."""

import pytest
from test_desktop import env  # noqa: F401
from setocx_desktop import uptime

T, B = 2_000_000 * 900, 900


def run(blocks, boot=T - 9999, slept=0):
    for b in blocks:
        uptime.mark(T + b * B + 5, (boot, slept))


def test_every_block_on_time(env):
    run(range(100))
    r = uptime.report(T + 100 * B)
    assert r["pct"] == 100 and r["missedMinutes"] == 0 and r["days"] == pytest.approx(1, abs=0.1)


def test_a_stop_while_the_pc_is_on_counts_against_it(env):
    run(range(50))
    run(range(60, 100))
    r = uptime.report(T + 100 * B)
    assert r["pct"] == 90 and r["missedMinutes"] == 150


def test_sleep_and_shutdown_do_not(env):
    run(range(20))
    run(range(40, 60), slept=20 * B)
    run(range(80, 100), boot=T + 79 * B)
    r = uptime.report(T + 100 * B)
    assert r["pct"] >= 98 and r["awayHours"] == pytest.approx(10, abs=0.6)


def test_closed_for_longer_than_it_slept(env):
    run(range(20))
    run(range(40, 60), slept=10 * B)
    r = uptime.report(T + 60 * B)
    assert r["missedMinutes"] == pytest.approx(150, abs=15)


def test_only_the_last_30_days_count(env):
    run([0])
    run(range(40 * 96, 71 * 96))
    assert uptime.report(T + 71 * 96 * B)["pct"] == 100


def test_nothing_yet(env):
    assert uptime.report() is None


def test_this_pc_can_be_read():
    import os

    s = uptime.pc()
    assert s is None if os.name != "nt" else s[0] > 1e9 and s[1] >= 0


def test_shown_with_the_self_check(env):
    run(range(3))
    assert env[0].get("/api/selfcheck").json()["uptime"]["goalDays"] == 30
