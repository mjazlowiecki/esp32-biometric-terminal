"""Dashboard terminali IoT ta sama baza SQLite co terminal_server.py"""
import os
import sqlite3
from datetime import datetime

from flask import Flask, g, render_template

import db

DB_PATH = os.environ.get("DB_PATH", "server/events.db")

app = Flask(__name__)
db.connect(DB_PATH).close()  # raz przy starcie: schemat + aktywnosci; zadania HTTP juz nie zapisuja schematu


def get_db():
    """Polaczenie na czas jednego zadania HTTP otwierane przy pierwszym uzyciu w tym zadaniu"""
    if "db" not in g:
        g.db = db.connect(DB_PATH, schema=False)
        g.db.row_factory = sqlite3.Row  # wiersz jak slownik: e["seq"], w szablonie e.seq
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()

ACTIONS = {1: "START", 2: "STOP", 3: "ENROLL"}


@app.template_filter("czas")
def czas(ts):
    """Sekundy UTC (pole ts zdarzenia) -> czas lokalny serwera"""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


@app.template_filter("czas_iso")
def czas_iso(s):
    """Tekst ISO z UTC (terminals.changed_at) -> czas lokalny serwera"""
    return datetime.fromisoformat(s).astimezone().strftime("%Y-%m-%d %H:%M:%S")


@app.route("/")
def index():
    conn = get_db()
    terminals = conn.execute(
        "SELECT t.device, t.status, t.changed_at, "
        "       (SELECT MAX(seq) FROM events e WHERE e.device = t.device) AS last_seq "
        "FROM terminals t ORDER BY t.device").fetchall()
    events = conn.execute(
        "SELECT e.device, e.seq, e.ts, e.user, e.act, a.name AS act_name, e.action, e.flags "
        "FROM events e LEFT JOIN activities a ON a.id = e.act "
        "ORDER BY e.received_at DESC, e.seq DESC LIMIT 20").fetchall()
    return render_template("index.html", terminals=terminals, events=events, actions=ACTIONS)