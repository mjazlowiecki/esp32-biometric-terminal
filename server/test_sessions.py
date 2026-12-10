from sessions import Session, build_sessions, START, STOP, ENROLL
import pytest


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

def test_s8_ujemny_czas_to_uwaga_i_brak_czasu():
    sessions, _ = build_sessions([ev(1, START, ts=1000), ev(2, STOP, ts=990)])  # zegar cofniety
    s = sessions[0]
    assert (s.state, s.notes, s.duration) == ("zamknieta", ["ujemny_czas"], None)


@pytest.mark.parametrize("start_flags, stop_flags", [(0, 1), (1, 0), (0, 0)])
def test_s9_niepewny_czas_to_uwaga(start_flags, stop_flags):
    sessions, _ = build_sessions([ev(1, START, flags=start_flags), ev(2, STOP, flags=stop_flags)])
    s = sessions[0]
    assert (s.state, s.notes, s.duration) == ("zamknieta", ["czas_niepewny"], 60)  # uwaga raz


def test_s10_dwa_palce_na_przemian_niezalezne():
    events = [ev(1, START, user=2), ev(2, START, user=3), ev(3, STOP, user=2), ev(4, STOP, user=3)]
    sessions, anomalies = build_sessions(events)
    assert [(s.user, s.state, s.start_seq, s.end_seq) for s in sessions] == [
        (2, "zamknieta", 1, 3), (3, "zamknieta", 2, 4)]
    assert anomalies == []


def test_s11_ten_sam_palec_i_seq_na_dwoch_terminalach():
    events = [ev(1, START, device="A"), ev(1, START, device="B"),     # ten sam seq: dozwolone
              ev(2, STOP, device="A"), ev(2, STOP, device="B")]
    sessions, _ = build_sessions(events)
    assert [(s.device, s.state, s.duration) for s in sessions] == [
        ("A", "zamknieta", 60), ("B", "zamknieta", 60)]


def test_s12_kolejnosc_wg_seq_nie_ts_ani_wejscia():
    events = [ev(4, STOP, ts=1090), ev(1, START, ts=1000),            # wejscie pomieszane,
              ev(3, START, ts=1030), ev(2, STOP, ts=1060)]            # #3 ma ts mniejszy niz #2
    sessions, anomalies = build_sessions(events)
    assert anomalies == []
    assert [(s.start_seq, s.end_seq, s.duration) for s in sessions] == [(1, 2, 60), (3, 4, 60)]