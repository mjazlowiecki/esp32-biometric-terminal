#pragma once

#include <stdint.h>

#include "esp_err.h"

typedef struct
{
    uint32_t start;       // chwila START, UTC time
    uint16_t activity_id; // 0 = nic nie trwa
    uint8_t flags;        // EVENT_FLAG_* z rekordu START (czyli czy czas byl pewny)
} session_t;

esp_err_t sessions_init(void);

// Trwajaca sesja uzytkownika albo NULL, gdy nic nie trwa
const session_t *sessions_get(uint16_t user_id);

esp_err_t sessions_stop(uint16_t user_id);

//teraz tak, jesli cos TRWA to najpierw zapisac STOP a potem 
// START nastepnej aktywnosci, czyli zmiana aktywnosci
esp_err_t sessions_start(uint16_t user_id, uint16_t activity_id);

// zapisuje w dzienniku- ze pod user_id zarejestrowano nowa osobe
esp_err_t sessions_enroll(uint16_t user_id);

// wzorzec user_id usunieto z czytnika - zapis DELETE (porzuca otwarta sesje)
esp_err_t sessions_delete(uint16_t user_id);