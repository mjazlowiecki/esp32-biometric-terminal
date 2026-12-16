#include "ui.h"

#include <stdbool.h>
#include <stdio.h>
#include <time.h>

#include "activities.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "event_store.h"
#include "fingerprint.h"
#include "indicators.h"
#include "net.h"
#include "sessions.h"
#include "timesync.h"

static const char *TAG = "ui";

#define UI_MESSAGE_MS         2000  // jak dlugo widac komunikat
#define UI_CHOOSE_TIMEOUT_MS  15000 // powrot z listy po 15 s bez ruchu
#define UI_LIST_ROWS          4     // ile pozycji listy miesci sie na ekranie
#define UI_LINE_LEN           22    // 128 px / 6 px na znak = 21 znakow + '\0'
#define UI_ACTIVE_ROWS        2     // pozycje menu widoczne na ekranie aktywnosci
#define UI_CONFIRM_TIMEOUT_MS 10000 // brak decyzji = NIE

#define UI_ADMIN_TIMEOUT_MS 10000
#define UI_ADMIN_ID         0 // admin - czyli pierwszy zarejestrowany palec

#define UI_BAD_IMAGE_LIMIT 3 // tyle zlych odczytow z rzedu (~1,5 s), zanim pokazemy komunikat
typedef enum
{
    UI_MAIN,        // ekran glowny: zegar, status, "Przyloz palec"
    UI_CHOOSE,      // wybor aktywnosci
    UI_MESSAGE,     // komunikat na chwile, potem powrot
    UI_ACTIVE,      // trwajaca aktywnosc uzytkownika
    UI_CONFIRM,     // potwierdzenie zakonczenia/zmiany
    UI_ADMIN,       // czekanie na palec administratora
    UI_ADMIN_MENU,  // administrator rozpoznany: wybor Dodaj / Usun
    UI_DEL_FINGER,  // czekanie na palec do usuniecia
    UI_DEL_CONFIRM, // potwierdzenie usuniecia (domyslnie NIE)
} ui_state_t;

static u8g2_t *s_d;
static ui_state_t s_state;
static int64_t s_entered_us; // kiedy weszlismy do biezacego stanu
static bool s_dirty;         // ekran do przerysowania

static bool s_finger_armed; // czujnik byl pusty od wejscia do UI_MAIN
static bool s_fp_failing;   // czytnik zglasza bledy (do jednorazowego logu)
static uint16_t s_user_id;  // kto jest obslugiwany (po rozpoznaniu)
static size_t s_cursor;     // zaznaczona pozycja listy
static char s_msg1[UI_LINE_LEN];
static char s_msg2[UI_LINE_LEN];

static bool s_confirm_yes; // w ekranie CONFIRM czy zaznaczone TAK?

static uint8_t s_bad_images; // zle odczyty z rzedu przy wciaz przylozonym palcu

static void ui_enter(ui_state_t state)
{
    ESP_LOGI(TAG, "stan %d -> %d", s_state, state);
    s_state      = state;
    s_entered_us = esp_timer_get_time();
    s_dirty      = true;

    if (state == UI_MAIN || state == UI_ADMIN || state == UI_DEL_FINGER)
    {
        s_finger_armed = false; // najpierw musi zobaczyc pusty czujnik
    }
    if (state == UI_CONFIRM || state == UI_DEL_CONFIRM)
    {
        s_confirm_yes = false; // bezpieczna wartosc domyslna: NIE
    }
}

static uint32_t ui_ms_in_state(void)
{
    return (uint32_t)((esp_timer_get_time() - s_entered_us) / 1000);
}

// uzytkownik cos zrobil: licz timeout stanu od nowa i przerysuj
static void ui_touch(void)
{
    s_entered_us = esp_timer_get_time();
    s_dirty      = true;
}

static size_t list_first(size_t cursor, size_t rows)
{
    return (cursor >= rows) ? cursor - (rows - 1) : 0;
}

static void draw_row(int y, const char *left, const char *right, bool selected)
{
    int w = u8g2_GetDisplayWidth(s_d);
    if (selected)
    {
        u8g2_DrawBox(s_d, 0, y - 9, w, 11);
        u8g2_SetDrawColor(s_d, 0);
    }
    u8g2_DrawStr(s_d, 2, y, left);
    u8g2_DrawStr(s_d, w - u8g2_GetStrWidth(s_d, right) - 2, y, right);
    u8g2_SetDrawColor(s_d, 1); // ZAWSZE przywroc - kolor to stan globalny biblioteki
}

static void fmt_hms(char *buf, size_t len, int64_t sec)
{
    const int64_t max = 9999LL * 3600 + 59 * 60 + 59; // 9999:59:59 = 10 znakow
    if (sec > max)
    {
        sec = max; // sesja trwajaca ponad 416 dni i tak jest zapomniana
    }
    snprintf(buf, len, "%ld:%02d:%02d", (long)(sec / 3600), (int)(sec / 60 % 60), (int)(sec % 60));
}

static void draw_main(void)
{
    time_t now = time(NULL);
    struct tm t;
    localtime_r(&now, &t);

    char time_str[9];  // "HH:MM:SS" + '\0'
    char date_str[11]; // "DD.MM.YYYY" + '\0'
    strftime(time_str, sizeof(time_str), "%H:%M:%S", &t);
    strftime(date_str, sizeof(date_str), "%d.%m.%Y", &t);

    int w = u8g2_GetDisplayWidth(s_d);
    u8g2_ClearBuffer(s_d);

    u8g2_SetFont(s_d, u8g2_font_6x10_tr);
    u8g2_DrawStr(s_d, 0, 8, net_is_connected() ? "WiFi" : "offline");
    if (!timesync_is_valid())
    {
        u8g2_DrawStr(s_d, w - u8g2_GetStrWidth(s_d, "czas?"), 8, "czas?");
    }

    u8g2_SetFont(s_d, u8g2_font_logisoso24_tn);
    u8g2_DrawStr(s_d, (w - u8g2_GetStrWidth(s_d, time_str)) / 2, 36, time_str);

    u8g2_SetFont(s_d, u8g2_font_6x10_tr);
    u8g2_DrawStr(s_d, (w - u8g2_GetStrWidth(s_d, date_str)) / 2, 48, date_str);

    const char *hint = event_store_is_ready() ? "Przyloz palec" : "Brak karty SD!";
    u8g2_DrawStr(s_d, (w - u8g2_GetStrWidth(s_d, hint)) / 2, 62, hint);

    u8g2_SendBuffer(s_d);
}

static void draw_choose(void)
{
    int w        = u8g2_GetDisplayWidth(s_d);
    size_t n     = activities_count();
    size_t first = list_first(s_cursor, UI_LIST_ROWS);

    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);

    char header[UI_LINE_LEN];
    snprintf(header, sizeof(header), "ID %u: wybierz", s_user_id);
    u8g2_DrawStr(s_d, 0, 8, header);
    u8g2_DrawHLine(s_d, 0, 10, w);

    for (size_t row = 0; row < UI_LIST_ROWS && first + row < n; row++)
    {
        const activity_t *a = activities_get(first + row);
        int y               = 21 + row * 11;

        char limit[12] = "";
        if (a->max_min != ACTIVITY_NO_LIMIT)
        {
            snprintf(limit, sizeof(limit), "max %um", a->max_min);
        }
        else if (a->min_min != ACTIVITY_NO_LIMIT)
        {
            snprintf(limit, sizeof(limit), "min %um", a->min_min);
        }

        draw_row(y, a->name, limit, first + row == s_cursor);
    }

    u8g2_SendBuffer(s_d);
}

//"Zakoncz" + wszystkie aktywnosci poza trwajaca
static size_t active_menu_len(uint16_t current)
{
    return 1 + activities_count() - (activities_find(current) != NULL ? 1 : 0);
}

// poz. menu k >= 1 -> k-ta aktywnosc z pominieciem trwajacej
static const activity_t *active_menu_activity(size_t k, uint16_t current)
{
    size_t seen = 0;
    for (size_t i = 0; i < activities_count(); i++)
    {
        const activity_t *a = activities_get(i);
        if (a->id == current)
        {
            continue;
        }

        seen++; // ile nieskreslonych minietych
        if (seen == k)
        {
            return a;
        }
    }
    return NULL;
}

// czas trwania sesji w sekundach -> false gdzy nie da sie go policzyc
static bool session_elapsed(const session_t *s, int64_t *out)
{
    if (s == NULL || !(s->flags & EVENT_FLAG_TIME_SYNCED) || !timesync_is_valid())
    {
        return false;
    }
    int64_t now = (int64_t)time(NULL);
    if (now < (int64_t)s->start)
    {
        return false; // zegar cofniety - bez zgadywania czasu
    }
    *out = now - (int64_t)s->start;
    return true;
}

static void draw_active(void)
{
    const session_t *s  = sessions_get(s_user_id);
    const activity_t *a = (s != NULL) ? activities_find(s->activity_id) : NULL;
    int w               = u8g2_GetDisplayWidth(s_d);
    char line[UI_LINE_LEN];

    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);

    snprintf(line, sizeof(line), "ID %u: %s", s_user_id, a ? a->name : "?");
    u8g2_DrawStr(s_d, 0, 8, line);
    u8g2_DrawHLine(s_d, 0, 10, w);

    int64_t elapsed = 0;
    bool known      = session_elapsed(s, &elapsed);

    char hms[11];
    if (known)
    {
        fmt_hms(hms, sizeof(hms), elapsed);
        snprintf(line, sizeof(line), "Trwa:      %s", hms);
    }
    else
    {
        snprintf(line, sizeof(line), "Trwa:      ?");
    }

    u8g2_DrawStr(s_d, 0, 21, line);
    if (known && a != NULL)
    {
        int64_t min_s = (int64_t)a->min_min * 60;
        int64_t max_s = (int64_t)a->max_min * 60;

        if (a->min_min != ACTIVITY_NO_LIMIT && elapsed < min_s)
        {
            fmt_hms(hms, sizeof(hms), min_s - elapsed);
            snprintf(line, sizeof(line), "Min. za:   %s", hms);
        }
        else if (a->max_min != ACTIVITY_NO_LIMIT && elapsed <= max_s)
        {
            fmt_hms(hms, sizeof(hms), max_s - elapsed);
            snprintf(line, sizeof(line), "Do limitu: %s", hms);
        }
        else if (a->max_min != ACTIVITY_NO_LIMIT)
        {
            fmt_hms(hms, sizeof(hms), elapsed - max_s);
            snprintf(line, sizeof(line), "Przekr.:   %s", hms);
        }
        else if (a->min_min != ACTIVITY_NO_LIMIT)
        {
            snprintf(line, sizeof(line), "Minimum osiagniete");
        }
        else
        {
            snprintf(line, sizeof(line), "Bez limitu");
        }
        u8g2_DrawStr(s_d, 0, 32, line);
    }
    uint16_t current = (s != NULL) ? s->activity_id : 0;
    size_t n         = active_menu_len(current);
    size_t first     = list_first(s_cursor, UI_ACTIVE_ROWS);

    for (size_t row = 0; row < UI_ACTIVE_ROWS && first + row < n; row++)
    {
        size_t k = first + row;
        if (k == 0)
        {
            snprintf(line, sizeof(line), "Zakoncz");
        }
        else
        {
            const activity_t *m = active_menu_activity(k, current);
            snprintf(line, sizeof(line), "Zmien: %s", m ? m->name : "?");
        }
        draw_row(43 + row * 11, line, "", k == s_cursor);
    }
    u8g2_SendBuffer(s_d);
}

static void ui_set_text(const char *line1, const char *line2)
{
    snprintf(s_msg1, sizeof(s_msg1), "%s", line1);
    snprintf(s_msg2, sizeof(s_msg2), "%s", line2);
}

static void ui_message(const char *line1, const char *line2)
{
    ui_set_text(line1, line2);
    ui_enter(UI_MESSAGE);
}

static void draw_option(int x, int y, int w, const char *text, bool selected)
{
    if (selected)
    {
        u8g2_DrawBox(s_d, x, y - 9, w, 11);
        u8g2_SetDrawColor(s_d, 0);
    }
    u8g2_DrawStr(s_d, x + (w - u8g2_GetStrWidth(s_d, text)) / 2, y, text);
    u8g2_SetDrawColor(s_d, 1);
}

static void draw_confirm(void)
{
    const session_t *s    = sessions_get(s_user_id);
    uint16_t current      = (s != NULL) ? s->activity_id : 0;
    const activity_t *cur = activities_find(current);
    int w                 = u8g2_GetDisplayWidth(s_d);
    char line[UI_LINE_LEN];

    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);

    // pytanie i nazwa: co konczymy albo na co zmieniamy
    const activity_t *shown = (s_cursor == 0) ? cur : active_menu_activity(s_cursor, current);
    u8g2_DrawStr(s_d, 0, 8, (s_cursor == 0) ? "Zakonczyc?" : "Zmienic na:");
    u8g2_DrawHLine(s_d, 0, 10, w);
    snprintf(line, sizeof(line), "%s", shown ? shown->name : "?");
    u8g2_DrawStr(s_d, 0, 21, line);

    // ostrzezenie: konczymy BIEZACA aktywnosc przed jej minimum
    int64_t elapsed;
    if (cur != NULL && cur->min_min != ACTIVITY_NO_LIMIT && session_elapsed(s, &elapsed) &&
        elapsed < (int64_t)cur->min_min * 60)
    {
        char hms[11];
        fmt_hms(hms, sizeof(hms), (int64_t)cur->min_min * 60 - elapsed);
        u8g2_DrawStr(s_d, 0, 34, "Ponizej minimum!");
        snprintf(line, sizeof(line), "Brakuje:   %s", hms);
        u8g2_DrawStr(s_d, 0, 45, line);
    }

    draw_option(0, 60, w / 2, "NIE", !s_confirm_yes);
    draw_option(w / 2, 60, w / 2, "TAK", s_confirm_yes);
    u8g2_SendBuffer(s_d);
}

static void draw_message(void)
{
    int w = u8g2_GetDisplayWidth(s_d);
    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);
    u8g2_DrawFrame(s_d, 0, 0, w, u8g2_GetDisplayHeight(s_d));
    u8g2_DrawStr(s_d, (w - u8g2_GetStrWidth(s_d, s_msg1)) / 2, 28, s_msg1);
    u8g2_DrawStr(s_d, (w - u8g2_GetStrWidth(s_d, s_msg2)) / 2, 44, s_msg2);
    u8g2_SendBuffer(s_d);
}

// true raz na kazda nowa sekunde zegara - wykrywanie zbocza
static bool ui_new_second(void)
{
    static time_t s_last_sec;
    time_t now = time(NULL);
    if (now != s_last_sec)
    {
        s_last_sec = now;
        return true;
    }
    return false;
}

static const char *const ADMIN_MENU[] = {"Dodaj palec", "Usun palec"};
#define ADMIN_MENU_LEN (sizeof(ADMIN_MENU) / sizeof(ADMIN_MENU[0]))

static void draw_admin_menu(void)
{
    int w = u8g2_GetDisplayWidth(s_d);
    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);
    u8g2_DrawStr(s_d, 0, 8, "Administrator");
    u8g2_DrawHLine(s_d, 0, 10, w);
    for (size_t i = 0; i < ADMIN_MENU_LEN; i++)
    {
        draw_row(21 + 11 * i, ADMIN_MENU[i], "", i == s_cursor);
    }
    u8g2_SendBuffer(s_d);
}

static void draw_del_confirm(void)
{
    int w = u8g2_GetDisplayWidth(s_d);
    char line[UI_LINE_LEN];

    u8g2_ClearBuffer(s_d);
    u8g2_SetFont(s_d, u8g2_font_6x10_tr);
    u8g2_DrawStr(s_d, 0, 8, "Usunac palec?");
    u8g2_DrawHLine(s_d, 0, 10, w);
    snprintf(line, sizeof(line), "ID %u", s_user_id);
    u8g2_DrawStr(s_d, 0, 21, line);

    if (sessions_get(s_user_id) != NULL)
    {
        u8g2_DrawStr(s_d, 0, 34, "Trwajaca sesja");
        u8g2_DrawStr(s_d, 0, 45, "zostanie porzucona");
    }

    draw_option(0, 60, w / 2, "NIE", !s_confirm_yes);
    draw_option(w / 2, 60, w / 2, "TAK", s_confirm_yes);
    u8g2_SendBuffer(s_d);
}

static void ui_draw(void)
{
    switch (s_state)
    {
        case UI_MAIN:
            draw_main();
            break;
        case UI_CHOOSE:
            draw_choose();
            break;
        case UI_MESSAGE:
        case UI_ADMIN:
            draw_message();
            break;
        case UI_ACTIVE:
            draw_active();
            break;
        case UI_CONFIRM:
            draw_confirm();
            break;
        case UI_ADMIN_MENU:
            draw_admin_menu();
            break;
        case UI_DEL_FINGER:
            draw_message();
            break;
        case UI_DEL_CONFIRM:
            draw_del_confirm();
            break;
    }
}

typedef enum
{
    FINGER_NONE,      // brak palca, czujnik nieuzbrojony albo blad czytnika
    FINGER_MATCH,     // rozpoznano, numer w *id
    FINGER_NO_MATCH,  // palca nie ma w bazie
    FINGER_BAD_IMAGE, // palec przylozony, obraz nieczytelny
} finger_t;

// sprawdzenie czujnika: uzbrajanie + identyfikacja + jedn. log bledow
static finger_t finger_poll(uint16_t *id)
{
    if (!s_finger_armed)
    {
        if (fp_capture() == ESP_ERR_NOT_FOUND)
        {
            s_finger_armed = true; // czujnik pusty wiec od razu reakcja na przylozenie palca
        }
        return FINGER_NONE;
    }

    fp_id_result_t res;
    uint16_t score;
    esp_err_t err = fp_identify(&res, id, &score);
    if (err != ESP_OK)
    {
        if (!s_fp_failing)
        {
            ESP_LOGW(TAG, "Czytnik nie odpowiada: %s", esp_err_to_name(err));
            s_fp_failing = true;
        }
        return FINGER_NONE;
    }
    if (s_fp_failing)
    {
        ESP_LOGI(TAG, "Czytnik znowu odpowiada");
        s_fp_failing = false;
    }

    switch (res)
    {
        case FP_ID_MATCH:
            ESP_LOGI(TAG, "Rozpoznano ID %u (wynik %u)", *id, score);
            return FINGER_MATCH;
        case FP_ID_NO_MATCH:
            return FINGER_NO_MATCH;
        case FP_ID_NO_FINGER:
            break;
        case FP_ID_BAD_IMAGE:
            return FINGER_BAD_IMAGE;
    }
    return FINGER_NONE;
}

static void main_check_finger(void)
{
    uint16_t id;
    finger_t f = finger_poll(&id);
    if (f != FINGER_BAD_IMAGE)
    {
        s_bad_images = 0; // seria przerwana: dopasowanie, odrzucenie albo zdjety palec
    }

    switch (f)
    {
        case FINGER_MATCH:
            s_user_id = id;
            s_cursor  = 0;
            indicate_success();
            ui_enter(sessions_get(id) != NULL ? UI_ACTIVE : UI_CHOOSE);
            break;
        case FINGER_NO_MATCH:
            indicate_error();
            ui_message("Nie rozpoznano", "Sprobuj ponownie");
            break;
        case FINGER_BAD_IMAGE:
            if (++s_bad_images >= UI_BAD_IMAGE_LIMIT)
            {
                s_bad_images = 0;
                indicate_error();
                ui_message("Zly odczyt palca", "Przyloz ponownie");
            }
            break; // ponizej limitu: cicho probujemy dalej, palec wciaz lezy
        case FINGER_NONE:
            break;
    }
}
// rysuj natychmiast - dla operacji blokujacych petle - nie ui_tick()
static void ui_show_now(const char *line1, const char *line2)
{
    ui_set_text(line1, line2);
    draw_message();
}

// wolaj w trakcie fp_enroll
static void enroll_step_cb(fp_enroll_step_t step)
{
    switch (step)
    {
        case FP_STEP_PLACE_FIRST:
            ui_show_now("Nowy uzytkownik:", "Przyloz palec");
            break;
        case FP_STEP_REMOVE:
            ui_show_now("Zabierz palec", "");
            break;
        case FP_STEP_PLACE_SECOND:
            ui_show_now("Przyloz ten sam", "palec ponownie");
            break;
    }
}

static void enroll_run(void)
{
    uint16_t id;
    // TODO
    esp_err_t err = fp_enroll(&id, enroll_step_cb); //~4 s, max. 3 x 10 s

    if (err == ESP_OK)
    {
        char line[UI_LINE_LEN];
        snprintf(line, sizeof(line), "Dodano ID %u", id);
        ESP_LOGI(TAG, "Zarejestrowano nowego uzytkownika: ID %u", id);

        if (sessions_enroll(id) == ESP_OK)
        {
            indicate_success();
            ui_message("Zarejestrowano", line);
        }
        else
        {
            // szablon JEST w czytniku - osoba moze sie logowac - dziennik o tym nie wie
            indicate_error();
            ui_message(line, "Blad zapisu SD!");
        }
        return;
    }

    ESP_LOGW(TAG, "Rejestracja nieudana: %s", esp_err_to_name(err));
    indicate_error();
    switch (err)
    {
        case ESP_ERR_TIMEOUT:
            ui_message("Przekroczono czas", "Sprobuj ponownie");
            break;
        case ESP_ERR_INVALID_STATE:
            ui_message("Rozne palce!", "Sproboj ponownie");
            break;
        case ESP_ERR_NOT_FOUND:
            ui_message("Baza pelna", "");
            break;
        case ESP_ERR_NOT_ALLOWED:
        {
            char line[UI_LINE_LEN];
            snprintf(line, sizeof(line), "jako ID %u", id);
            ui_message("Palec juz w bazie", line);
            break;
        }
        case FP_ERR_BAD_IMAGE:
            ui_message("Zly odczyt palca", "Sprobuj ponownie");
            break;
        default:
            ui_message("Blad rejestracji", "Sprawdz czytnik");
            break;
    }
}

// long press na mainie
static void admin_begin(void)
{
    uint16_t count;
    if (fp_template_count(&count) != ESP_OK)
    {
        indicate_error();
        ui_message("czytnik nie", "odpowiada");
        return;
    }

    if (count == 0)
    {
        // dla pustej bazy - pierwsz uzytkownik zostaje administratorem
        ESP_LOGW(TAG, "Pusta baza - rejestracja bez autoryzacji [przypisanie do ID %u]",
                 UI_ADMIN_ID);
        enroll_run();
        return;
    }

    ui_set_text("Przyloz palec", "administratora");
    ui_enter(UI_ADMIN);
}

static void admin_check_finger(void)
{
    uint16_t id;
    switch (finger_poll(&id))
    {
        case FINGER_MATCH:
            if (id == UI_ADMIN_ID)
            {
                indicate_success(); // jak przy kazdym rozpoznaniu
                s_cursor = 0;       // domyslnie "Dodaj palec"
                ui_enter(UI_ADMIN_MENU);
            }
            else
            {
                ESP_LOGW(TAG, "ID %u bez uprawnien probowal wejsc do menu administratora", id);
                indicate_error();
                ui_message("Brak uprawnien", "(tylko administrator)");
            }
            break;
        case FINGER_NO_MATCH:
            indicate_error();
            ui_message("Brak uprawnien", "(tylko administrator)");
            break;
        case FINGER_NONE:
            break;
        case FINGER_BAD_IMAGE:
            break; // probujemy dalej - do konca czasu na palec
    }
}

static void del_check_finger(void)
{
    uint16_t id;
    switch (finger_poll(&id))
    {
        case FINGER_MATCH:
            if (id == UI_ADMIN_ID)
            {
                indicate_error();
                ui_message("Nie mozna usunac", "administratora");
            }
            else
            {
                indicate_success();
                s_user_id = id;
                ui_enter(UI_DEL_CONFIRM);
            }
            break;
        case FINGER_NO_MATCH:
            indicate_error();
            ui_message("Palca nie ma", "w bazie");
            break;
        case FINGER_NONE:
            break;
        case FINGER_BAD_IMAGE:
            break; // probujemy dalej - do konca czasu na palec
    }
}

static void delete_run(uint16_t id)
{
    if (fp_delete(id) != ESP_OK)
    {
        indicate_error();
        ui_message("Blad usuwania", "Sprawdz czytnik"); // nic nie usunieto
        return;
    }
    ESP_LOGI(TAG, "Usunieto wzorzec ID %u", id);

    char line[UI_LINE_LEN];
    snprintf(line, sizeof(line), "Usunieto ID %u", id);
    if (sessions_delete(id) == ESP_OK)
    {
        indicate_success();
        ui_message("Palec usuniety", line);
    }
    else
    {
        // wzorzec JEST usuniety (dane biometryczne skasowane) - dziennik o tym nie wie
        indicate_error();
        ui_message(line, "Blad zapisu SD!");
    }
}

void ui_tick(void)
{
    switch (s_state)
    {
        case UI_MAIN:
            main_check_finger();
            if (ui_new_second())
            {
                s_dirty = true; // nowa sekunda zegara
            }
            break;
        case UI_CHOOSE:
            if (ui_ms_in_state() > UI_CHOOSE_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN);
            }
            break;
        case UI_MESSAGE:
            if (ui_ms_in_state() > UI_MESSAGE_MS)
            {
                ui_enter(UI_MAIN);
            }
            break;
        case UI_ACTIVE:
            if (ui_new_second())
            {
                s_dirty = true; // licznik trwa, tyka
            }
            if (ui_ms_in_state() > UI_CHOOSE_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN);
            }
            break;
        case UI_CONFIRM:
            if (ui_new_second())
            {
                s_dirty = true; //
            }
            if (ui_ms_in_state() > UI_CONFIRM_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN); //
            }
            break;
        case UI_ADMIN:
            admin_check_finger();
            if (s_state == UI_ADMIN && ui_ms_in_state() > UI_ADMIN_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN);
            }
            break;
        case UI_ADMIN_MENU:
            if (ui_ms_in_state() > UI_ADMIN_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN); // administrator odszedl - nie zostawiamy otwartego menu
            }
            break;
        case UI_DEL_FINGER:
            del_check_finger();
            if (s_state == UI_DEL_FINGER && ui_ms_in_state() > UI_ADMIN_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN);
            }
            break;
        case UI_DEL_CONFIRM:
            if (ui_ms_in_state() > UI_CONFIRM_TIMEOUT_MS)
            {
                ui_enter(UI_MAIN); // brak decyzji = NIE
            }
            break;
    }

    if (s_dirty)
    {
        ui_draw();
        s_dirty = false;
    }
}

void ui_init(u8g2_t *display)
{
    s_d = display;
    ui_enter(UI_MAIN);
    ui_tick(); // od razu narysuj ekran
}

static void active_press(uint16_t current)
{
    const activity_t *cur = activities_find(current);
    const char *cur_name  = cur ? cur->name : "?"; // nazwa przed stopem

    if (s_cursor == 0)
    {
        if (sessions_stop(s_user_id) == ESP_OK)
        {
            indicate_success();
            ui_message("Zakonczono:", cur_name);
        }
        else
        {
            indicate_error();
            ui_message("Blad zapisu!", "Sprawdz karte SD");
        }
        return;
    }

    const activity_t *next = active_menu_activity(s_cursor, current);
    if (next == NULL)
    {
        return; // kursor poza menu
    }

    if (sessions_start(s_user_id, next->id) == ESP_OK)
    {
        indicate_success();
        ui_message("Zmieniono na:", next->name);
    }
    else if (sessions_get(s_user_id) == NULL)
    {
        indicate_error();
        ui_message("Zakonczono, ale", "START nie zapisany!"); // STOP przeszedl, START nie
    }
    else
    {
        indicate_error();
        ui_message("Blad zapisu!", "Sprawdz karte SD");
    }
}

void ui_on_encoder(encoder_event_t ev)
{
    switch (s_state)
    {
        case UI_MAIN:
            if (ev == ENC_EVENT_LONG_PRESS && event_store_is_ready())
            {
                admin_begin();
            }
            break;

        case UI_CHOOSE:
            if (ev == ENC_EVENT_RIGHT && s_cursor + 1 < activities_count())
            {
                s_cursor++;
                ui_touch();
            }
            else if (ev == ENC_EVENT_LEFT && s_cursor > 0)
            {
                s_cursor--;
                ui_touch();
            }
            else if (ev == ENC_EVENT_PRESS)
            {
                const activity_t *a = activities_get(s_cursor);
                if (sessions_start(s_user_id, a->id) == ESP_OK)
                {
                    indicate_success();
                    ui_message("Rozpoczeto:", a->name);
                }
                else
                {
                    indicate_error();
                    ui_message("Blad zapisu!", "Sprawdz karte SD");
                }
            }
            else if (ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // wstecz
            }
            break;

        case UI_MESSAGE:
            if (ev == ENC_EVENT_PRESS)
            {
                ui_enter(UI_MAIN); // klik skraca komunikat
            }
            break;
        case UI_ACTIVE:
        {
            const session_t *s = sessions_get(s_user_id);
            uint16_t current   = (s != NULL) ? s->activity_id : 0;

            if (ev == ENC_EVENT_RIGHT && s_cursor + 1 < active_menu_len(current))
            {
                s_cursor++;
                ui_touch();
            }
            else if (ev == ENC_EVENT_LEFT && s_cursor > 0)
            {
                s_cursor--;
                ui_touch();
            }
            else if (ev == ENC_EVENT_PRESS)
            {
                ui_enter(UI_CONFIRM); // zapis dopiero po TAK
            }
            else if (ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // wstecz
            }
            break;
        }
        case UI_CONFIRM:
            if (ev == ENC_EVENT_RIGHT || ev == ENC_EVENT_LEFT)
            {
                s_confirm_yes = (ev == ENC_EVENT_RIGHT); // r = tak l; = nie
                ui_touch();
            }
            else if (ev == ENC_EVENT_PRESS && s_confirm_yes)
            {
                const session_t *s = sessions_get(s_user_id);
                active_press((s != NULL) ? s->activity_id : 0);
            }
            else if (ev == ENC_EVENT_PRESS || ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_ACTIVE); // wstecz
            }
            break;
        case UI_ADMIN:
            if (ev == ENC_EVENT_PRESS || ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // anuluj
            }
            break;
        case UI_ADMIN_MENU:
            if (ev == ENC_EVENT_RIGHT && s_cursor + 1 < ADMIN_MENU_LEN)
            {
                s_cursor++;
                ui_touch();
            }
            else if (ev == ENC_EVENT_LEFT && s_cursor > 0)
            {
                s_cursor--;
                ui_touch();
            }
            else if (ev == ENC_EVENT_PRESS)
            {
                if (s_cursor == 0)
                {
                    enroll_run();
                }
                else
                {
                    ui_set_text("Przyloz palec", "do usuniecia");
                    ui_enter(UI_DEL_FINGER);
                }
            }
            else if (ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // wstecz
            }
            break;
        case UI_DEL_FINGER:
            if (ev == ENC_EVENT_PRESS || ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // anuluj
            }
            break;
        case UI_DEL_CONFIRM:
            if (ev == ENC_EVENT_RIGHT || ev == ENC_EVENT_LEFT)
            {
                s_confirm_yes = (ev == ENC_EVENT_RIGHT);
                ui_touch();
            }
            else if (ev == ENC_EVENT_PRESS && s_confirm_yes)
            {
                delete_run(s_user_id);
            }
            else if (ev == ENC_EVENT_PRESS || ev == ENC_EVENT_LONG_PRESS)
            {
                ui_enter(UI_MAIN); // NIE albo wstecz - nic nie usuwamy
            }
            break;
    }
}