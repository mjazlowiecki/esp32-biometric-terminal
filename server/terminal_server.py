import json
import sqlite3
import os
import random
import struct
import zlib
import db
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

BROKER = os.environ.get("MQTT_HOST", "127.0.0.1")  # bez localhost (Windows: ::1)
MQTT_USER = os.environ.get("MQTT_USER")            # brak = anonimowo (broker dev na laptopie)
MQTT_PASSWORD = os.environ.get("MQTT_PASSWORD")
CLIENT_ID = os.environ.get("MQTT_CLIENT_ID", "terminal-server")
DB_PATH = os.environ.get("DB_PATH", "server/events.db")
RECORD_NO_CRC = struct.Struct("<IIHHBB2s")  # pierwsze 16 B rekordu

# Test odpornosci: ulamek ACK celowo pomijanych PO zapisie w bazie
# (symulacja awarii serwera miedzy COMMIT a ACK). 0 = normalna praca.
DROP_ACK = float(os.environ.get("DROP_ACK", "0"))

DB = db.connect(DB_PATH)

def crc_ok(ev):
    raw = RECORD_NO_CRC.pack(ev["seq"], ev["ts"], ev["user"], ev["act"],
                             ev["action"], ev["flags"], b"\x00\x00")
    return zlib.crc32(raw) == ev["crc"]

# Zakresy pol wg typow w rekordzie (kontrakt, p. 3): u32 / u16 / u8
LIMITS = {"seq": 0xFFFFFFFF, "ts": 0xFFFFFFFF, "user": 0xFFFF, "act": 0xFFFF,
          "action": 0xFF, "flags": 0xFF, "crc": 0xFFFFFFFF}

def parse_event(payload):
    """Tresc wiadomosci -> slownik zdarzenia albo ValueError z opisem problemu."""
    ev = json.loads(payload)  # zly JSON albo zle UTF-8 -> ValueError (podklasy)
    if not isinstance(ev, dict):
        raise ValueError("JSON nie jest obiektem")
    for field, maks in LIMITS.items():
        v = ev.get(field)
        if type(v) is not int or not 0 <= v <= maks:
            raise ValueError(f"pole '{field}' = {v!r}, oczekiwano liczby 0..{maks}")
    return ev

def ts():
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]  # np. 12:41:07.318


def on_disconnect(client, userdata, flags, reason_code, properties):
    print(f"{ts()} Rozlaczono z brokerem: {reason_code} - ponawianie automatyczne")

def on_connect(client, userdata, flags, reason_code, properties):
    print(f"{ts()} Polaczono z brokerem: {reason_code}")
    client.subscribe([("terminal/+/events", 1), ("terminal/+/status", 1)])

def store_event(device, ev):
    """Zapis zdarzenia; zwraca 'nowe' / 'duplikat' / opis konfliktu. Bledy bazy -> sqlite3.Error."""
    cur = DB.execute(
        "INSERT OR IGNORE INTO events (device, seq, ts, user, act, action, flags, crc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (device, ev["seq"], ev["ts"], ev["user"], ev["act"], ev["action"], ev["flags"], ev["crc"]))
    DB.commit()  # najpierw trwaly zapis...

    if cur.rowcount == 1:
        return "nowe"
    (stored_crc,) = DB.execute("SELECT crc FROM events WHERE device = ? AND seq = ?",
                               (device, ev["seq"])).fetchone()
    if stored_crc == ev["crc"]:
        return "duplikat"
    DB.execute(
        "INSERT INTO conflicts (device, seq, ts, user, act, action, flags, crc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (device, ev["seq"], ev["ts"], ev["user"], ev["act"], ev["action"], ev["flags"], ev["crc"]))
    DB.commit()
    return "!!! KONFLIKT: inne zdarzenie z tym samym numerem - zapisane w 'conflicts'"

UPSERT_STATUS = (
    "INSERT INTO terminals (device, status, changed_at) VALUES (?, ?, ?) "
    "ON CONFLICT(device) DO UPDATE SET status = excluded.status, changed_at = excluded.changed_at "
    "WHERE terminals.status != excluded.status")  # tylko faktyczna zmiana (retained po restarcie nie przesuwa czasu)

def on_status(device, payload):
    status = payload.decode(errors="replace")
    if status not in ("online", "offline"):
        print(f"{ts()} | {device}: ZLY STATUS {payload[:40]!r} - pominiety")
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")  # np. 2026-12-06T13:45:00+00:00
    try:
        cur = DB.execute(UPSERT_STATUS, (device, status, now))
        DB.commit()
    except sqlite3.Error as e:
        DB.rollback()
        print(f"{ts()} | {device}: BLAD BAZY przy statusie - {e}")
        return
    if cur.rowcount:
        print(f"{ts()} | {device}: status -> {status}")

def on_message(client, userdata, msg):
    _, device, kind = msg.topic.split("/")   # terminal/<dev>/events|status
    if kind == "status":
        on_status(device, msg.payload)
        return
    try:
        ev = parse_event(msg.payload)
    except ValueError as e:
        print(f"{ts()} | {device}: ZLA WIADOMOSC - {e} - odrzucone, bez ACK; "
              f"tresc: {msg.payload[:80]!r}")
        return

    if not crc_ok(ev):
        print(f"{ts()} | {device} #{ev['seq']}: ZLE CRC - odrzucone, bez ACK")
        return  # terminal wysle ponownie
    
    try:
        kind = store_event(device, ev)
    except sqlite3.Error as e:
        DB.rollback()  # porzuc niedokonczona transakcje
        print(f"{ts()} | {device} #{ev['seq']}: BLAD BAZY - {e} - bez ACK (terminal ponowi)")
        return
    
    print(f"{ts()} | {device} #{ev['seq']:<4} user {ev['user']} akt {ev['act']} "
          f"akcja {ev['action']} -> {kind}, ACK")
    
    if random.random() < DROP_ACK:
        print(f"{ts()}    [TEST] ACK celowo pominiety")
        return
    client.publish(f"terminal/{device}/ack", str(ev["seq"]), qos=1)  # potem ACK - nawet dla duplikatu


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID)
if MQTT_USER:
    client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
client.on_connect = on_connect
client.on_message = on_message

jm = DB.execute("PRAGMA journal_mode").fetchone()[0]
sy = DB.execute("PRAGMA synchronous").fetchone()[0]  # 2 = FULL
print(f"{ts()} Baza: {DB_PATH} (journal_mode={jm}, synchronous={sy})")

client.connect(BROKER, 1883)
client.on_disconnect = on_disconnect
client.loop_forever()