"""Non-secret app state (spend cap, AI cache, AI usage log) in the same SQLite file as the engine."""

import json, time
from tradebot import db

DDL = """
CREATE TABLE IF NOT EXISTS app_settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS ai_analysis(
  cache_key TEXT PRIMARY KEY, idea_id TEXT, model TEXT, created_at INTEGER, result TEXT, cost_usd REAL);
CREATE INDEX IF NOT EXISTS ai_analysis_idea ON ai_analysis(idea_id, created_at);
CREATE TABLE IF NOT EXISTS ai_usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL);
"""


def conn():
    c = db.connect()
    c.executescript(DDL)
    return c


def get_setting(c, k, default=None):
    r = c.execute("SELECT v FROM app_settings WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def set_setting(c, k, v):
    c.execute("INSERT INTO app_settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))
    c.commit()
