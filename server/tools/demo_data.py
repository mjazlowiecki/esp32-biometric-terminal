"""Dane DEMONSTRACYJNE do dashboardu - NIE sa to wyniki pomiarow.

Uzycie
    & .\\server\\.venv\\Scripts\\python.exe server\\tools\\demo_data.py server\\demo.db
Baza tworzona od nowa przy kazdym uruchomieniu; staly seed -> te same dane
(wzgledem dnia uruchomienia: ostatnie 6 pelnych dni)
"""
import os
import random
import struct
import sys
import zlib
from datetime import date, datetime, time, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))  # katalog server/ -> import db
import db

START, STOP, ENROLL, DELETE = 1, 2, 3, 4
DEV_A, DEV_B = "a4f00f5dc7d8", "a4f00f5d4540"


def crc(seq, ts, user, act, action, flags):
    """Ta sama formula co w terminalu i serwerze (kontrakt)"""
    return zlib.crc32(struct.pack("<IIHHBB2s", seq, ts, user, act, action, flags, b"\0\0"))

class Demo:
    """Zbiera zdarzenia, a przy zapisie nadaje im seq w kolejnosci czasu - jak prawdziwy terminal."""

    def __init__(self):
        self.events = []  # (device, ts, user, act, action, flags, osoba_dla_ENROLL)

    def add(self, device, user, act, action, when, flags=1, enroll_person=None):
        self.events.append((device, int(when.timestamp()), user, act, action, flags, enroll_person))

    def session(self, device, user, act, start, minutes, flags=1):
        self.add(device, user, act, START, start, flags)
        self.add(device, user, act, STOP, start + timedelta(minutes=minutes), flags)
        return start + timedelta(minutes=minutes)  # koniec = poczatek nastepnej (zmiana aktywnosci)

    def write(self, conn):
        seq = {}
        for device, ts, user, act, action, flags, person in sorted(self.events, key=lambda e: (e[0], e[1])):
            seq[device] = seq.get(device, 0) + 1
            s = seq[device]
            conn.execute(
                "INSERT INTO events (device, seq, ts, user, act, action, flags, crc) VALUES (?,?,?,?,?,?,?,?)",
                (device, s, ts, user, act, action, flags, crc(s, ts, user, act, action, flags)))
            if person is not None:  # ENROLL: od tego zdarzenia palec nalezy do osoby
                conn.execute("INSERT INTO fingers VALUES (?, ?, ?, ?)", (device, user, s, person))
        conn.commit()
        return sum(seq.values())

def scenario(demo, today):
    rnd = random.Random(2026)  # staly seed -> powtarzalne dane
    days = [today - timedelta(days=back) for back in range(6, 0, -1)]
    workers = [(DEV_A, 1), (DEV_A, 2), (DEV_B, 1)]  # (terminal, palec)

    for day in days:
        if day.weekday() >= 5:  # sobota, niedziela
            continue
        for device, finger in workers:
            t = datetime.combine(day, time(8, rnd.randint(0, 25)))
            t = demo.session(device, finger, 1, t, rnd.randint(200, 250))   # Praca
            t = demo.session(device, finger, 3, t, rnd.randint(10, 20))     # Przerwa (MAX 15)
            t = demo.session(device, finger, 1, t, rnd.randint(150, 200))   # Praca
            if device == DEV_B:
                demo.session(device, finger, 4, t, rnd.randint(30, 70))     # Nauka (MIN 45)
            elif rnd.random() < 0.5:
                demo.session(device, finger, 2, t, rnd.randint(30, 80))     # Spotkanie (MAX 60)

    workdays = [d for d in days if d.weekday() < 5]
    # Ponowne uzycie numeru palca: na terminalu A palec 2 przejmuje Dawid (ENROLL przed praca)
    demo.add(DEV_A, 2, 0, DELETE, datetime.combine(workdays[-2], time(7, 45)))   # Bartosz odchodzi (RODO)
    demo.add(DEV_A, 2, 0, ENROLL, datetime.combine(workdays[-2], time(7, 50)), enroll_person=4)
    # Porzucona sesja: Celina zaczyna Spotkanie i bez STOP zaczyna Prace
    t = datetime.combine(workdays[-3], time(17, 0))
    demo.add(DEV_B, 1, 2, START, t)
    demo.session(DEV_B, 1, 1, t + timedelta(minutes=30), 30)
    # Niepewny czas (np. RTC po utracie baterii): jedna sesja z flags=0
    demo.session(DEV_A, 1, 1, datetime.combine(workdays[-4], time(17, 0)), 45, flags=0)
    # STOP bez START: Celina wybiera STOP przed rozpoczeciem dnia (brak otwartej sesji)
    demo.add(DEV_B, 1, 1, STOP, datetime.combine(workdays[-1], time(7, 30)))
    # Usuniecie wzorca (RODO): Anna cofa zgode, pod zwolnionym ID 1 rejestruje sie nowa osoba,
    # ktorej administrator jeszcze nie przypisal -> jej czas nie moze trafic do Anny
    t = datetime.combine(workdays[-1], time(19, 0))
    demo.add(DEV_A, 1, 0, DELETE, t)
    demo.add(DEV_A, 1, 0, ENROLL, t + timedelta(minutes=5))
    demo.session(DEV_A, 1, 1, t + timedelta(minutes=10), 60)
    # Palec bez przypisanej osoby (nowa osoba, administrator jeszcze nie przypisal)
    demo.session(DEV_A, 3, 1, datetime.combine(workdays[-1], time(9, 0)), 120)

def main(path):
    for suffix in ("", "-wal", "-shm"):  # zawsze od nowa
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    conn = db.connect(path)
    conn.executemany("INSERT INTO persons (id, name) VALUES (?, ?)",
                     [(1, "Anna K."), (2, "Bartosz M."), (3, "Celina W."), (4, "Dawid S.")])
    conn.executemany("INSERT INTO fingers VALUES (?, ?, ?, ?)",  # zarejestrowani przed uruchomieniem systemu
                     [(DEV_A, 1, 0, 1), (DEV_A, 2, 0, 2), (DEV_B, 1, 0, 3)])
    demo = Demo()
    scenario(demo, date.today())
    n = demo.write(conn)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")   # ten sam format co terminal_server.py
    conn.executemany("INSERT INTO terminals VALUES (?, ?, ?)", [(DEV_A, "online", now), (DEV_B, "offline", now)])
    conn.commit()
    conn.close()
    print(f"Zapisano {n} zdarzen demonstracyjnych do {path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "server/demo.db")