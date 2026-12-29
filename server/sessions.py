"""Sesje START -> STOP liczone ze zdarzen"""
from dataclasses import dataclass, field

START, STOP, ENROLL, DELETE = 1, 2, 3, 4  # pole 'action' zdarzenia (kontrakt; DELETE od 16.12)
@dataclass
class Session:
    device: str
    user: int                    # ID palca (pole 'user' zdarzenia)
    act: int
    start_seq: int
    start_ts: int
    end_seq: int | None = None
    end_ts: int | None = None
    state: str = "w_toku"        # 'zamknieta' / 'w_toku' / 'porzucona'
    notes: list = field(default_factory=list)  # uwagi, np. 'czas niepewny'
    person_id: int | None = None  # osoba wg fingers (assign_persons); None = palec nieprzypisany

    @property
    def duration(self):
        """Czas w sekundach; None dla sesji niezamknietej lub z ujemnym czasem (skok zegara)"""
        if self.state != "zamknieta" or self.end_ts < self.start_ts:
            return None
        return self.end_ts - self.start_ts

FLAG_TIME_SYNCED = 0x01  # bit0 pola 'flags': znacznik czasu z zegara uznanego za zsynchronizowany
    
def _note(session, code):
    """Dopisz uwage, jesli jej jeszcze nie ma (np. oba znaczniki niepewne -> jedna uwaga)."""
    if code not in session.notes:
        session.notes.append(code)

def _abandon(session, ev, reason):
    """Sesja przerwana bez STOP: zapamietaj zdarzenie, ktore ja przerwalo; czas nieliczony."""
    session.end_seq, session.end_ts = ev["seq"], ev["ts"]
    session.state = "porzucona"
    session.notes.append(reason)

def build_sessions(events):
    """Zdarzenia (slowniki lub sqlite3.Row z kolumnami tabeli events) -> (sesje, anomalie).

    Kolejnosc na wejsciu dowolna: funkcja sama porzadkuje po (device, user, seq).
    """
    sessions, anomalies = [], []
    open_by_finger = {}  # (device, user) -> otwarta Session (ten sam obiekt co na liscie)

    for ev in sorted(events, key=lambda e: (e["device"], e["user"], e["seq"])):
        finger = (ev["device"], ev["user"])
        current = open_by_finger.get(finger)

        if ev["action"] == START:
            if current is not None:                       # S4: nowy START bez STOP poprzedniej
                _abandon(current, ev, "przerwana_startem")
            s = Session(ev["device"], ev["user"], ev["act"], ev["seq"], ev["ts"])
            sessions.append(s)
            open_by_finger[finger] = s
            if not (ev["flags"] & FLAG_TIME_SYNCED):          # S9: niepewny czas poczatku
                _note(s, "czas_niepewny")

        elif ev["action"] == STOP:
            if current is None:                           # S6: nie ma czego zamknac
                anomalies.append({"device": ev["device"], "user": ev["user"],
                                  "seq": ev["seq"], "ts": ev["ts"], "act": ev["act"],
                                  "reason": "stop_bez_start"})
            else:
                if ev["act"] != current.act:              # S7: zamykamy, ale z uwaga
                    _note(current, "inna_aktywnosc")
                current.end_seq, current.end_ts = ev["seq"], ev["ts"]
                current.state = "zamknieta"
                if not (ev["flags"] & FLAG_TIME_SYNCED):  # S9: niepewny czas konca
                    _note(current, "czas_niepewny")
                if current.end_ts < current.start_ts:     # S8: skok zegara do tylu
                    _note(current, "ujemny_czas")
                del open_by_finger[finger]

        elif ev["action"] in (ENROLL, DELETE) and current is not None:  # S5, S14
            reason = "przerwana_enroll" if ev["action"] == ENROLL else "przerwana_delete"
            _abandon(current, ev, reason)
            del open_by_finger[finger]

    return sessions, anomalies

def check_limits(sessions, limits):
    """Dopisuje uwagi 'za_krotka' / 'za_dluga' wg limitow aktywnosci.

    limits: {act: (min_min, max_min)} z tabeli activities; 0 = bez limitu.
    Dotyczy tylko sesji z policzonym czasem (duration nie None).
    """
    for s in sessions:
        if s.duration is None or s.act not in limits:     # bez czasu albo aktywnosc spoza tabeli
            continue
        min_min, max_min = limits[s.act]
        if min_min and s.duration < min_min * 60:
            _note(s, "za_krotka")
        if max_min and s.duration > max_min * 60:
            _note(s, "za_dluga")

def assign_persons(sessions, fingers, events=()):
    """Ustawia s.person_id wg wpisu fingers z najwiekszym from_seq <= s.start_seq
    (ten sam terminal i numer palca). Wpis obowiazuje do najblizszego pozniejszego
    zdarzenia ENROLL lub DELETE tego palca (events). Brak wpisu -> None (palec nieprzypisany).

    fingers: wiersze z kolumnami device, finger_id, from_seq, person_id (kolejnosc dowolna).
    """
    index = {}  # (device, finger_id) -> [(from_seq, person_id), ...]
    for f in fingers:
        index.setdefault((f["device"], f["finger_id"]), []).append((f["from_seq"], f["person_id"]))
    for entries in index.values():
        entries.sort()                      # rosnaco wg from_seq (krotki porownywane od pierwszego pola)

    bounds = _boundaries(events)  # (device, finger_id) -> [(seq, action), ...]

    for s in sessions:
        s.person_id = None
        key = (s.device, s.user)
        last = max((seq for seq, _ in bounds.get(key, []) if seq <= s.start_seq), default=0)
        for from_seq, person_id in index.get(key, []):
            if from_seq > s.start_seq:
                break                       # ten i kolejne wpisy sa pozniejsze niz sesja
            if from_seq >= last:            # wpis sprzed ostatniego ENROLL/DELETE juz wygasl
                s.person_id = person_id

def summarize(sessions, start_ts, end_ts):
    """Sumy czasu [s] wg (osoba, aktywnosc) dla sesji zamknietych z policzonym czasem,
    rozpoczetych w przedziale polotwartym [start_ts, end_ts).

    Klucz osoby: ("osoba", person_id) albo ("palec", device, user) dla nieprzypisanych.
    Zwraca slownik {(klucz_osoby, act): sekundy}.
    """
    totals = {}
    for s in sessions:
        if s.duration is None or not (start_ts <= s.start_ts < end_ts):
            continue                                    # bez czasu albo poza okresem [od, do)
        who = ("osoba", s.person_id) if s.person_id is not None else ("palec", s.device, s.user)
        key = (who, s.act)
        totals[key] = totals.get(key, 0) + s.duration
    return totals

def pending_enrollments(events, fingers):
    """Zdarzenia ENROLL bez wpisu w fingers od tego zdarzenia -> lista do przypisania osobie.
    Wynik posortowany wg (terminal, palec, seq); deleted_seq = numer DELETE, jesli wzorzec usunieto."""
    assigned = {(f["device"], f["finger_id"], f["from_seq"]) for f in fingers}
    pending, current = [], {}  # current: (device, finger_id) -> ostatni ENROLL tego palca
    for e in sorted(events, key=lambda e: (e["device"], e["user"], e["seq"])):
        key = (e["device"], e["user"])
        if e["action"] == ENROLL:
            item = {"device": e["device"], "user": e["user"], "seq": e["seq"], "ts": e["ts"],
                    "deleted_seq": None}
            current[key] = item
            if (e["device"], e["user"], e["seq"]) not in assigned:
                pending.append(item)
        elif e["action"] == DELETE and key in current:
            current.pop(key)["deleted_seq"] = e["seq"]
    return pending

def _boundaries(events):
    """Granice wpisow fingers: (device, finger_id) -> [(seq, action), ...] dla ENROLL/DELETE."""
    bounds = {}
    for e in events:
        if e["action"] in (ENROLL, DELETE):
            bounds.setdefault((e["device"], e["user"]), []).append((e["seq"], e["action"]))
    return bounds


def fingers_end(fingers, events):
    """Koniec kazdego wpisu fingers -> {(device, finger_id, from_seq): (seq, action)}.
    Koniec = pierwsza granica (ENROLL/DELETE) tego palca scisle pozniejsza niz from_seq;
    wpis bez konca nie ma klucza (obowiazuje nadal)."""
    bounds = _boundaries(events)
    ends = {}
    for f in fingers:
        later = [b for b in bounds.get((f["device"], f["finger_id"]), []) if b[0] > f["from_seq"]]
        if later:
            ends[(f["device"], f["finger_id"], f["from_seq"])] = min(later)
    return ends