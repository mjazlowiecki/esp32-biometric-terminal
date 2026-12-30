"""Dashboard terminali IoT Flask, ta sama baza SQLite co terminal_server.py."""
import hmac
import os
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash
import db
from sessions import (DELETE, Session, assign_persons, build_sessions, check_limits, fingers_end,
                      pending_enrollments, summarize)
DB_PATH = os.environ.get("DB_PATH", "server/events.db")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)  # podpis ciasteczka sesji
ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH")  # brak -> nikt sie nie zaloguje
app.config.update(SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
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

ACTIONS = {1: "START", 2: "STOP", 3: "ENROLL", 4: "DELETE"}
NOTES = {  # kody z sessions.py -> opis dla czlowieka
    "przerwana_startem": "porzucona: nowy START bez STOP (czas nieliczony)",
    "przerwana_enroll": "porzucona: ENROLL w trakcie (czas nieliczony)",
    "przerwana_delete": "porzucona: usunięcie wzorca palca w trakcie (czas nieliczony)",
    "stop_bez_start": "STOP bez START (brak sesji)",
    "inna_aktywnosc": "STOP z inną aktywnością niż START",
    "ujemny_czas": "STOP wcześniej niż START (czas nieliczony)",
    "czas_niepewny": "niepewny czas (zegar terminala niezsynchronizowany)",
    "za_krotka": "krótsza niż minimum aktywności",
    "za_dluga": "dłuższa niż maksimum aktywności",
}


def who_label(person_id, device, user, persons):
    """Osoba z tabeli persons albo nieprzypisany palec konkretnego terminala"""
    if person_id is not None:
        return persons.get(person_id, f"osoba #{person_id}")
    return f"nieprzypisany palec: {device} / ID {user}"


def act_label(act, acts):
    return acts[act]["name"] if act in acts else f"nieznana ({act})"

@app.template_filter("czas")
def czas(ts):
    """Sekundy UTC (pole ts zdarzenia) -> czas lokalny serwera"""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


@app.template_filter("czas_iso")
def czas_iso(s):
    """Tekst ISO z UTC (terminals.changed_at) -> czas lokalny serwera"""
    return datetime.fromisoformat(s).astimezone().strftime("%Y-%m-%d %H:%M:%S")

def parse_period(args):
    """?od=RRRR-MM-DD&do=RRRR-MM-DD (daty wlacznie) -> (od, do, komunikat_bledu).
    Brak dat -> ostatnie 7 dni; zla data -> ostatnie 7 dni + komunikat (strona nie pada)."""
    today = date.today()
    default = (today - timedelta(days=6), today)
    try:
        od = date.fromisoformat(args["od"]) if args.get("od") else default[0]
        do = date.fromisoformat(args["do"]) if args.get("do") else default[1]
    except ValueError:
        return default[0], default[1], "Niepoprawna data – pokazano ostatnie 7 dni."
    if od > do:
        od, do = do, od                     # zamienione daty: uprzejmie poprawiamy
    return od, do, None


def local_midnight_ts(d):
    """Polnoc dnia d w strefie lokalnej serwera -> sekundy UTC (jak pole ts)"""
    return int(datetime.combine(d, time.min).timestamp())


@app.template_filter("hm")
def hm(seconds):
    """Sekundy -> 'h:mm', np. 4500 -> '1:15'"""
    h, rest = divmod(int(seconds), 3600)
    return f"{h}:{rest // 60:02d}"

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

@app.route("/raport")
def raport():
    od, do, error = parse_period(request.args)
    start_ts = local_midnight_ts(od)
    end_ts = local_midnight_ts(do + timedelta(days=1))   # daty wlacznie -> przedzial [od, do+1)

    conn = get_db()
    events = conn.execute("SELECT device, seq, ts, user, act, action, flags FROM events").fetchall()
    acts = {r["id"]: r for r in conn.execute("SELECT id, name, min_min, max_min FROM activities")}
    fingers = conn.execute("SELECT device, finger_id, from_seq, person_id FROM fingers").fetchall()
    persons = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM persons")}

    sessions, anomalies = build_sessions(events)
    check_limits(sessions, {a: (r["min_min"], r["max_min"]) for a, r in acts.items()})
    assign_persons(sessions, fingers, events)
    totals = summarize(sessions, start_ts, end_ts)

    rows = []
    for (who, act), seconds in totals.items():
        if who[0] == "osoba":
            name = who_label(who[1], None, None, persons)
        else:
            name = who_label(None, who[1], who[2], persons)
        rows.append({"who": name, "act": act_label(act, acts), "seconds": seconds})
    rows.sort(key=lambda r: (r["who"], r["act"]))

    # anomalia jako "pusta sesja" tylko do wyswietlenia: ta sama funkcja ustali osobe
    ghosts = [Session(a["device"], a["user"], a["act"], a["seq"], a["ts"],
                      state="anomalia", notes=[a["reason"]]) for a in anomalies]
    assign_persons(ghosts, fingers, events)
    
    issues = []
    for s in sessions + ghosts:
        if s.notes and start_ts <= s.start_ts < end_ts:
            issues.append({"ts": s.start_ts,
                           "who": who_label(s.person_id, s.device, s.user, persons),
                           "act": act_label(s.act, acts),
                           "seconds": s.duration,
                           "notes": [NOTES.get(n, n) for n in s.notes]})
    issues.sort(key=lambda r: r["ts"])

    return render_template("raport.html", od=od, do=do, error=error, rows=rows, issues=issues)

@app.route("/osoby")
def osoby():
    conn = get_db()
    events = conn.execute("SELECT device, seq, ts, user, action FROM events").fetchall()
    fingers = conn.execute("SELECT device, finger_id, from_seq FROM fingers").fetchall()
    people = conn.execute(
        "SELECT p.name, f.device, f.finger_id, f.from_seq "
        "FROM persons p LEFT JOIN fingers f ON f.person_id = p.id "
        "ORDER BY p.name, f.device, f.finger_id, f.from_seq").fetchall()
    pending = pending_enrollments(events, fingers)

    ends = fingers_end(fingers, events)
    ts_of = {(e["device"], e["seq"]): e["ts"] for e in events}
    rows = []
    for p in people:
        row = dict(p)
        end = ends.get((p["device"], p["finger_id"], p["from_seq"]))
        if end:
            row["end_seq"], row["end_ts"] = end[0], ts_of[(p["device"], end[0])]
            row["end_kind"] = "usunięcie wzorca" if end[1] == DELETE else "ponowna rejestracja numeru"
        rows.append(row)
    persons = conn.execute("SELECT id, name FROM persons ORDER BY name").fetchall()
    return render_template("osoby.html", people=rows, pending=pending, persons=persons)

@app.route("/aktywnosci")
def aktywnosci():
    activities = get_db().execute("SELECT id, name, min_min, max_min FROM activities ORDER BY id").fetchall()
    return render_template("aktywnosci.html", activities=activities)

@app.post("/aktywnosci/zmien")
def aktywnosc_zmien():
    try:
        act_id, min_min, max_min = (int(request.form[k]) for k in ("id", "min_min", "max_min"))
        name = request.form["name"].strip()
    except (KeyError, ValueError):
        flash("Niepoprawne dane formularza – nic nie zmieniono.", "err")
        return redirect(url_for("aktywnosci"))
    if not 1 <= len(name) <= 50:
        error = "Nazwa musi mieć 1–50 znaków."
    elif not (0 <= min_min <= 1440 and 0 <= max_min <= 1440):
        error = "Limity muszą być w zakresie 0–1440 min (0 = bez limitu)."
    elif min_min and max_min and min_min > max_min:
        error = "MIN nie może być większy niż MAX – każda sesja byłaby naruszeniem."
    else:
        error = None
    conn = get_db()
    if error is None and conn.execute("SELECT 1 FROM activities WHERE name = ? AND id != ?",
                                      (name, act_id)).fetchone():
        error = f"Aktywność o nazwie {name} już istnieje."
    if error:
        flash(error + " Nic nie zmieniono.", "err")
        return redirect(url_for("aktywnosci"))
    cur = conn.execute("UPDATE activities SET name = ?, min_min = ?, max_min = ? WHERE id = ?",
                       (name, min_min, max_min, act_id))
    conn.commit()
    if cur.rowcount == 0:
        flash("Nie ma takiej aktywności – nic nie zmieniono.", "err")
    else:
        flash(f"Zapisano aktywność {act_id}: {name}, MIN {min_min}, MAX {max_min}.")
    return redirect(url_for("aktywnosci"))

@app.post("/osoby/dodaj")
def osoba_dodaj():
    name = request.form.get("name", "").strip()
    if not 1 <= len(name) <= 100:
        flash("Podaj imię i nazwisko (1–100 znaków).", "err")
        return redirect(url_for("osoby"))
    conn = get_db()
    try:
        conn.execute("INSERT INTO persons (name) VALUES (?)", (name,))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        flash(f"Osoba {name} już istnieje – nic nie dodano.", "err")
    else:
        flash(f"Dodano osobę: {name}")
    return redirect(url_for("osoby"))

@app.post("/osoby/przypisz")
def rejestracja_przypisz():
    try:
        device = request.form["device"]
        finger, seq, person_id = (int(request.form[k]) for k in ("finger", "seq", "person_id"))
    except (KeyError, ValueError):
        flash("Niepoprawne dane formularza – nic nie przypisano.", "err")
        return redirect(url_for("osoby"))

    conn = get_db()
    person = conn.execute("SELECT name FROM persons WHERE id = ?", (person_id,)).fetchone()
    events = conn.execute("SELECT device, seq, ts, user, action FROM events").fetchall()
    fingers = conn.execute("SELECT device, finger_id, from_seq FROM fingers").fetchall()
    waiting = {(e["device"], e["user"], e["seq"]) for e in pending_enrollments(events, fingers)}
    if person is None or (device, finger, seq) not in waiting:
        flash("Ta rejestracja już nie czeka albo osoba nie istnieje – nic nie przypisano.", "err")
        return redirect(url_for("osoby"))

    conn.execute("INSERT INTO fingers (device, finger_id, from_seq, person_id) VALUES (?, ?, ?, ?)",
                 (device, finger, seq, person_id))
    conn.commit()
    flash(f"Przypisano: {device} / ID {finger} (od #{seq}) → {person['name']}")
    return redirect(url_for("osoby"))

def safe_next(target):
    """Adres powrotu po zalogowaniu - tylko sciezka w obrebie panelu (bez przekierowania na obca strone)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("index")


@app.route("/logowanie", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        if ADMIN_PASSWORD_HASH and check_password_hash(ADMIN_PASSWORD_HASH, request.form.get("password", "")):
            session.clear()                  # nowa sesja po zalogowaniu
            session["admin"] = True
            session.permanent = True         # wygasa po PERMANENT_SESSION_LIFETIME
            return redirect(safe_next(request.args.get("next")))
        error = "Niepoprawne hasło."
        app.logger.warning("Nieudane logowanie z %s", request.remote_addr)
    return render_template("logowanie.html", error=error, configured=bool(ADMIN_PASSWORD_HASH))

PUBLIC_ENDPOINTS = {"login", "static"}  # jedyne strony dostepne bez zalogowania


@app.before_request
def require_login():
    """Straznik: kazde zadanie poza PUBLIC_ENDPOINTS wymaga zalogowanego administratora."""
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if not session.get("admin"):
        target = (request.full_path if request.query_string else request.path) if request.method == "GET" else url_for("index")
        return redirect(url_for("login", next=target))
    if request.method == "POST":                      # zapis: wymagany token CSRF z formularza
        token = session.get("csrf")
        if not token or not hmac.compare_digest(request.form.get("csrf", ""), token):
            abort(400)
    return None

def csrf_token():
    """Losowy token sesji do ukrytego pola formularzy (wstawiany w szablonach)."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token
app.jinja_env.globals["MENU"] = [("index", "Przegląd"), ("raport", "Raport"), ("osoby", "Osoby"), ("aktywnosci", "Aktywności")]
@app.post("/wyloguj")
def logout():
    session.clear()
    return redirect(url_for("login"))