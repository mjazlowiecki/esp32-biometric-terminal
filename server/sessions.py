"""Sesje START -> STOP liczone ze zdarzen"""
from dataclasses import dataclass, field

START, STOP, ENROLL = 1, 2, 3  # pole 'action' zdarzenia (kontrakt)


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

    @property
    def duration(self):
        """Czas w sekundach; None dla sesji niezamknietej lub z ujemnym czasem (skok zegara)"""
        if self.state != "zamknieta" or self.end_ts < self.start_ts:
            return None
        return self.end_ts - self.start_ts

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

        elif ev["action"] == STOP:
            if current is None:                           # S6: nie ma czego zamknac
                anomalies.append({"device": ev["device"], "user": ev["user"],
                                  "seq": ev["seq"], "reason": "stop_bez_start"})
            else:
                if ev["act"] != current.act:              # S7: zamykamy, ale z uwaga
                    current.notes.append("inna_aktywnosc")
                current.end_seq, current.end_ts = ev["seq"], ev["ts"]
                current.state = "zamknieta"
                del open_by_finger[finger]

        elif ev["action"] == ENROLL and current is not None:   # S5: pod tym ID nowa osoba
            _abandon(current, ev, "przerwana_enroll")
            del open_by_finger[finger]

    return sessions, anomalies