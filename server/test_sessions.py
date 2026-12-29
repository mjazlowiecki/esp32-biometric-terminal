from sessions import Session, build_sessions, check_limits, assign_persons, START, STOP, ENROLL, DELETE, summarize, pending_enrollments, fingers_end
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

def test_s14_delete_porzuca_otwarta_sesje():
    sessions, anomalies = build_sessions([ev(1, START), ev(2, DELETE, act=0)])
    assert len(sessions) == 1
    s = sessions[0]
    assert (s.state, s.end_seq, s.notes) == ("porzucona", 2, ["przerwana_delete"])
    assert anomalies == []


def test_s14_delete_bez_otwartej_sesji_nic_nie_tworzy():
    assert build_sessions([ev(1, DELETE, act=0)]) == ([], [])

def test_s6_stop_bez_start_to_anomalia():
    sessions, anomalies = build_sessions([ev(1, STOP)])
    assert sessions == []
    assert anomalies == [{"device": "d1", "user": 2, "seq": 1, "ts": 1060, "act": 1,
                          "reason": "stop_bez_start"}]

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


def test_s10_dwa_palce_niezalezne():
    # palec 2 zaczyna i NIE konczy; w tym czasie palec 3 zaczyna i konczy
    events = [ev(1, START, user=2), ev(2, START, user=3), ev(3, STOP, user=3)]
    sessions, anomalies = build_sessions(events)
    assert [(s.user, s.state) for s in sessions] == [(2, "w_toku"), (3, "zamknieta")]
    assert anomalies == []


def test_s11_ten_sam_palec_i_seq_na_dwoch_terminalach():
    events = [ev(1, START, device="A"),                               # A: palec 2 w toku
              ev(1, START, device="B"), ev(2, STOP, device="B")]      # ten sam palec i seq na B
    sessions, _ = build_sessions(events)
    assert [(s.device, s.state) for s in sessions] == [("A", "w_toku"), ("B", "zamknieta")]


def test_s12_kolejnosc_wg_seq_nie_ts_ani_wejscia():
    events = [ev(4, STOP, ts=1090), ev(1, START, ts=1000),            # wejscie pomieszane,
              ev(3, START, ts=1030), ev(2, STOP, ts=1060)]            # #3 ma ts mniejszy niz #2
    sessions, anomalies = build_sessions(events)
    assert anomalies == []
    assert [(s.start_seq, s.end_seq, s.duration) for s in sessions] == [(1, 2, 60), (3, 4, 60)]

LIMITS = {1: (0, 0), 3: (0, 15), 4: (45, 0)}   # Praca bez limitow, Przerwa max 15, Nauka min 45


def closed_session(act, minutes):
    """Jedna zamknieta sesja danej aktywnosci, trwajaca podana liczbe minut."""
    sessions, _ = build_sessions([ev(1, START, act=act, ts=0), ev(2, STOP, act=act, ts=minutes * 60)])
    return sessions


@pytest.mark.parametrize("act, minutes, expected", [
    (3, 16, ["za_dluga"]),    # Przerwa ponad limit
    (3, 15, []),              # Przerwa rowno w limicie - w porzadku
    (4, 44, ["za_krotka"]),   # Nauka ponizej minimum
    (4, 45, []),              # Nauka rowno minimum - w porzadku
    (1, 600, []),             # Praca: 0 = bez limitu
    (99, 600, []),            # aktywnosc spoza tabeli: bez uwag o limitach
])
def test_s13_limity_aktywnosci(act, minutes, expected):
    sessions = closed_session(act, minutes)
    check_limits(sessions, LIMITS)
    assert sessions[0].notes == expected


def test_s13_limity_nie_dotycza_sesji_bez_czasu():
    sessions, _ = build_sessions([ev(1, START, act=3)])   # Przerwa w toku
    check_limits(sessions, LIMITS)
    assert sessions[0].notes == []

FINGERS = [  # celowo nie po kolei - funkcja ma sama uporzadkowac
    {"device": "d1", "finger_id": 2, "from_seq": 120, "person_id": 11},  # Bartek od ENROLL #120
    {"device": "d2", "finger_id": 2, "from_seq": 0,   "person_id": 12},  # inny terminal, od poczatku
    {"device": "d1", "finger_id": 2, "from_seq": 5,   "person_id": 10},  # Ania od ENROLL #5
]


@pytest.mark.parametrize("device, user, start_seq, expected", [
    ("d1", 2, 87, 10),     # P1: miedzy wpisami -> Ania
    ("d1", 2, 130, 11),    # P2: po ponownym uzyciu numeru palca -> Bartek
    ("d1", 2, 120, 11),    # P3: granica from_seq == seq -> juz nowy wpis
    ("d1", 2, 3, None),    # P4: przed pierwszym wpisem -> nieprzypisany
    ("d2", 2, 50, 12),     # P5: ten sam numer palca na innym terminalu
    ("d1", 3, 50, None),   # P6: palec bez zadnego wpisu
])
def test_p_osoba_wg_from_seq(device, user, start_seq, expected):
    s = Session(device, user, 1, start_seq, 0)   # act=1, start_ts=0 - tu bez znaczenia
    assign_persons([s], FINGERS)
    assert s.person_id == expected


EVENTS_D1_2 = [  # granice przypisania palca 2 na d1 (celowo nie po kolei)
    ev(200, DELETE, act=0),   # Bartek usuniety
    ev(5, ENROLL, act=0),     # Ania zarejestrowana (wpis w FINGERS od #5)
    ev(80, START),            # zwykle zdarzenia - nie sa granicami
    ev(85, STOP),
    ev(120, ENROLL, act=0),   # Bartek zarejestrowany (wpis od #120)
    ev(100, DELETE, act=0),   # Ania usunieta
    ev(210, ENROLL, act=0),   # nowa osoba - administrator jeszcze nie przypisal
]


@pytest.mark.parametrize("start_seq, expected", [
    (87, 10),     # P7: ENROLL #5 rowny from_seq nie konczy wpisu; START/STOP to nie granice
    (110, None),  # P8: po DELETE #100 wpis Ani wygasl
    (130, 11),    # P9: wpis Bartka od jego ENROLL #120
    (215, None),  # P10: ENROLL #210 bez wpisu -> nieprzypisany (przed poprawka: Bartek)
])
def test_p_granice_enroll_delete(start_seq, expected):
    s = Session("d1", 2, 1, start_seq, 0)
    assign_persons([s], FINGERS, EVENTS_D1_2)
    assert s.person_id == expected


def test_p11_zdarzenia_innych_palcow_i_terminali_nie_koncza_przypisania():
    others = [ev(50, DELETE, act=0, user=3),         # inny palec, ten sam terminal
              ev(60, ENROLL, act=0, device="d2")]    # ten sam palec, inny terminal
    s = Session("d1", 2, 1, 87, 0)
    assign_persons([s], FINGERS, others)
    assert s.person_id == 10


def ses(start_ts, minutes, act=1, person=10, state="zamknieta", device="d1", user=2):
    """Gotowa sesja do testow zestawien (bez build_sessions)."""
    return Session(device, user, act, 1, start_ts, end_seq=2, end_ts=start_ts + minutes * 60,
                   state=state, person_id=person)


def test_z1_sumuje_sesje_tej_samej_osoby_i_aktywnosci():
    total = summarize([ses(1000, 30), ses(5000, 45)], 0, 10_000)
    assert total == {(("osoba", 10), 1): 75 * 60}


def test_z2_pomija_porzucone_w_toku_i_ujemne():
    sessions = [ses(1000, 10),                          # liczona
                ses(2000, 60, state="porzucona"),
                ses(3000, 60, state="w_toku"),
                ses(4000, -5)]                          # zamknieta, ale ujemny czas
    assert summarize(sessions, 0, 10_000) == {(("osoba", 10), 1): 600}


@pytest.mark.parametrize("start, counted", [
    (999, False),    # przed poczatkiem okresu
    (1000, True),    # dokladnie na poczatku - wchodzi
    (1999, True),
    (2000, False),   # dokladnie na koncu - juz nie (przedzial [od, do))
])
def test_z3_granice_okresu(start, counted):
    total = summarize([ses(start, 10)], 1000, 2000)
    assert total == ({(("osoba", 10), 1): 600} if counted else {})


def test_z4_nieprzypisany_palec_osobno_wg_terminala_i_numeru():
    sessions = [ses(1000, 10, person=None, device="d1", user=3),
                ses(2000, 20, person=None, device="d2", user=3)]
    assert summarize(sessions, 0, 10_000) == {
        (("palec", "d1", 3), 1): 600, (("palec", "d2", 3), 1): 1200}


def test_z5_rozne_osoby_i_aktywnosci_osobno():
    sessions = [ses(1000, 10, act=1, person=10), ses(2000, 20, act=3, person=10),
                ses(3000, 30, act=1, person=11)]
    assert summarize(sessions, 0, 10_000) == {
        (("osoba", 10), 1): 600, (("osoba", 10), 3): 1200, (("osoba", 11), 1): 1800}

def enroll_list(events, fingers=()):
    return [(e["device"], e["user"], e["seq"], e["deleted_seq"]) for e in pending_enrollments(events, fingers)]


def test_e1_enroll_bez_wpisu_czeka_na_przypisanie():
    assert enroll_list([ev(5, ENROLL, act=0)]) == [("d1", 2, 5, None)]


def test_e2_enroll_z_wpisem_od_tego_zdarzenia_nie_czeka():
    fingers = [{"device": "d1", "finger_id": 2, "from_seq": 5, "person_id": 10}]
    assert enroll_list([ev(5, ENROLL, act=0)], fingers) == []


def test_e3_usuniety_wzorzec_czeka_z_numerem_delete():
    events = [ev(5, ENROLL, act=0), ev(9, START), ev(10, STOP), ev(12, DELETE, act=0)]
    assert enroll_list(events) == [("d1", 2, 5, 12)]


def test_e4_wpis_sprzed_enroll_go_nie_pokrywa():
    fingers = [{"device": "d1", "finger_id": 2, "from_seq": 0, "person_id": 10}]
    assert enroll_list([ev(5, ENROLL, act=0)], fingers) == [("d1", 2, 5, None)]


def test_e5_terminale_i_palce_osobno():
    events = [ev(7, ENROLL, act=0, device="d2"), ev(3, ENROLL, act=0, user=4), ev(8, DELETE, act=0)]
    assert enroll_list(events) == [("d1", 4, 3, None), ("d2", 2, 7, None)]
    
ENTRY_D1_2_FROM_5 = {"device": "d1", "finger_id": 2, "from_seq": 5, "person_id": 10}


def test_k1_wpis_bez_pozniejszej_granicy_trwa():
    assert fingers_end([ENTRY_D1_2_FROM_5], [ev(5, ENROLL, act=0), ev(9, START)]) == {}


def test_k2_delete_konczy_wpis():
    events = [ev(5, ENROLL, act=0), ev(64, DELETE, act=0)]
    assert fingers_end([ENTRY_D1_2_FROM_5], events) == {("d1", 2, 5): (64, DELETE)}


def test_k3_konczy_pierwsza_pozniejsza_granica():
    events = [ev(200, ENROLL, act=0), ev(5, ENROLL, act=0), ev(120, ENROLL, act=0)]
    assert fingers_end([ENTRY_D1_2_FROM_5], events) == {("d1", 2, 5): (120, ENROLL)}


def test_k4_granice_innych_palcow_i_terminali_nie_koncza():
    events = [ev(50, DELETE, act=0, user=3), ev(60, DELETE, act=0, device="d2")]
    assert fingers_end([ENTRY_D1_2_FROM_5], events) == {}