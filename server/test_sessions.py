from sessions import Session, build_sessions, START, STOP, ENROLL


def ev(seq, action, act=1, ts=None, user=2, device="d1", flags=1):
    """Zdarzenie testowe; domyslnie ts = 1000 + 60*seq (kolejne zdarzenia co minute)"""
    return {"device": device, "seq": seq, "ts": 1000 + 60 * seq if ts is None else ts,
            "user": user, "act": act, "action": action, "flags": flags}


def test_s1_start_stop_to_jedna_zamknieta_sesja():
    sessions, anomalies = build_sessions([ev(1, START), ev(2, STOP)])
    assert len(sessions) == 1
    s = sessions[0]
    assert (s.state, s.act, s.start_seq, s.end_seq) == ("zamknieta", 1, 1, 2)
    assert s.duration == 60
    assert anomalies == []


def test_s2_zmiana_aktywnosci_to_dwie_sesje():
    events = [ev(1, START, act=1), ev(2, STOP, act=1),             # ts 1060 -> 1120
              ev(3, START, act=2, ts=1120), ev(4, STOP, act=2)]    # ta sama sekunda; 1120 -> 1240
    sessions, _ = build_sessions(events)
    assert [(s.act, s.state, s.duration) for s in sessions] == [
        (1, "zamknieta", 60), (2, "zamknieta", 120)]


def test_s3_start_bez_stop_to_sesja_w_toku():
    sessions, _ = build_sessions([ev(1, START)])
    assert len(sessions) == 1
    assert sessions[0].state == "w_toku"
    assert sessions[0].duration is None

def test_s4_start_przy_otwartej_porzuca_poprzednia():
    sessions, _ = build_sessions([ev(1, START, act=1), ev(2, START, act=2)])
    first, second = sessions
    assert (first.state, first.notes, first.end_seq) == ("porzucona", ["przerwana_startem"], 2)
    assert first.duration is None                      # porzuconej nie liczymy
    assert (second.act, second.state) == (2, "w_toku")


def test_s5_enroll_porzuca_otwarta_sesje():
    sessions, _ = build_sessions([ev(1, START), ev(2, ENROLL, act=0)])
    assert len(sessions) == 1                          # ENROLL sam nie tworzy sesji
    s = sessions[0]
    assert (s.state, s.notes, s.end_seq) == ("porzucona", ["przerwana_enroll"], 2)


def test_s6_stop_bez_start_to_anomalia():
    sessions, anomalies = build_sessions([ev(1, STOP)])
    assert sessions == []
    assert anomalies == [{"device": "d1", "user": 2, "seq": 1, "reason": "stop_bez_start"}]


def test_s7_stop_innej_aktywnosci_zamyka_z_uwaga():
    sessions, _ = build_sessions([ev(1, START, act=1), ev(2, STOP, act=2)])
    s = sessions[0]
    assert (s.state, s.notes, s.duration) == ("zamknieta", ["inna_aktywnosc"], 60)