#pragma once

#include "esp_err.h"
#include <stdint.h>

#define FP_CAPACITY       1000

typedef enum 
{
    FP_STEP_PLACE_FIRST,  // przyloz palec (1. raz)
    FP_STEP_REMOVE,       // zabierz palec
    FP_STEP_PLACE_SECOND, // przyloz ten sam palec ponownie
} fp_enroll_step_t;

typedef enum {
    FP_ID_NO_FINGER,    // nikt nie przylozyl palca
    FP_ID_MATCH,        // rozpoznano: wynik w *id i *score
    FP_ID_NO_MATCH,     //brak w bazie
    FP_ID_BAD_IMAGE,    // palec przylozony, ale obraz nieczytelny - przyloz ponownie
} fp_id_result_t;

// zly obraz palca (GenChar 0x06 / 0x07 / 0x15) - to nie awaria czytnika
#define FP_ERR_BAD_IMAGE ESP_ERR_INVALID_SIZE

//proba identyfikacji 1:N
//return - czy komuniakcja sie udala
//*result  - co wyszlo?
esp_err_t fp_identify(fp_id_result_t *result, uint16_t *id, uint16_t *score);

typedef void (*fp_enroll_cb_t)(fp_enroll_step_t step);

esp_err_t fp_init(void);

esp_err_t fp_template_count(uint16_t *count);
esp_err_t fp_capture(void);

// usuniecie wzorca z pamieci czytnika (DeletChar, N = 1):
//   ESP_OK              - usunieto (miejsce wolne dla kolejnej rejestracji)
//   ESP_ERR_INVALID_ARG - id poza zakresem bazy
//   ESP_FAIL            - czytnik odmowil (kod 0x10 lub inny)
//   inne                - blad komunikacji z czytnikiem
esp_err_t fp_delete(uint16_t id);
esp_err_t fp_find_free_id(uint16_t *id);



// rej. nowego palca -zwraca:
//   ESP_OK                - zapisano, numer w *out_id
//   ESP_ERR_NOT_FOUND     - baza pelna
//   ESP_ERR_TIMEOUT       - uzytkownik nie przylozyl / nie zabral palca w czasie
//   ESP_ERR_INVALID_STATE - dwa przylozenia to rozne palce
//   ESP_FAIL              - zly obraz albo blad zapisu w czytniku
//   ESP_ERR_NOT_ALLOWED   - ten palec juz jest w bazie (numer w *out_id)
//   inne                  - blad komunikacji z czytnikiem
esp_err_t fp_enroll(uint16_t *out_id, fp_enroll_cb_t on_step);