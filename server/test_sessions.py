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