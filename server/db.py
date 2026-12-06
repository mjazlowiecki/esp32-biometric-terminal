"""Wspolny dostep do bazy polaczenie z ustawieniami PRAGMA i schemat """
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    device  TEXT    NOT NULL,
    seq     INTEGER NOT NULL,
    ts      INTEGER NOT NULL,
    user    INTEGER NOT NULL,
    act     INTEGER NOT NULL,
    action  INTEGER NOT NULL,
    flags   INTEGER NOT NULL,
    crc     INTEGER NOT NULL,
    received_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (device, seq)
);
CREATE TABLE IF NOT EXISTS conflicts (
    device TEXT, seq INTEGER, ts INTEGER, user INTEGER, act INTEGER,
    action INTEGER, flags INTEGER, crc INTEGER,
    received_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS activities (
    id      INTEGER PRIMARY KEY,
    name    TEXT    NOT NULL,
    min_min INTEGER NOT NULL DEFAULT 0,     -- minimalny czas sesji [min], 0 = bez limitu
    max_min INTEGER NOT NULL DEFAULT 0      -- maksymalny czas sesji [min], 0 = bez limitu
);
CREATE TABLE IF NOT EXISTS persons (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS fingers (
    device    TEXT    NOT NULL,
    finger_id INTEGER NOT NULL,             -- ID szablonu w czytniku (pole 'user' zdarzenia)
    from_seq  INTEGER NOT NULL,             -- od ktorego zdarzenia (seq ENROLL; 0 = od poczatku)
    person_id INTEGER NOT NULL REFERENCES persons(id),
    PRIMARY KEY (device, finger_id, from_seq)
);
CREATE TABLE IF NOT EXISTS terminals (
    device     TEXT PRIMARY KEY,
    status     TEXT NOT NULL,               -- 'online' / 'offline' 
    changed_at TEXT NOT NULL
);
INSERT OR IGNORE INTO activities (id, name, min_min, max_min) VALUES
    (1, 'Praca', 0, 0), (2, 'Spotkanie', 0, 60), (3, 'Przerwa', 0, 15),
    (4, 'Nauka', 45, 0), (5, 'Test A', 0, 0), (6, 'Test B', 0, 0);
"""

def connect(path, schema=True):
    """Polaczenie z bazą: ustawienia wymagane przez gwarancje 'ACK po COMMIT' + schemat, jesli schema=True"""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")   # trwale w pliku bazy; odczyt nie blokuje zapisu
    db.execute("PRAGMA synchronous=FULL")   # na polaczenie: fsync przy kazdym COMMIT
    db.execute("PRAGMA foreign_keys=ON")    # na polaczenie: SQLite domyslnie NIE sprawdza kluczy obcych
    if schema:
        db.executescript(SCHEMA)            # CREATE ... IF NOT EXISTS + aktywnosci: raz przy starcie programu
    return db