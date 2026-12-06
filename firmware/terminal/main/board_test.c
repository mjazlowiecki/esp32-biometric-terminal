#include "board_test.h"

#include "driver/gpio.h"
#include "driver/uart.h"
#include "ds3231.h"
#include "encoder.h"
#include "esp_log.h"
#include "fingerprint.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "i2c_bus.h"
#include "indicators.h"
#include "oled.h"
#include <stdio.h>
#include <string.h>
#include <unistd.h> // fsync

#include "esp_timer.h"
#include "sdcard.h"

static const char *TAG = "board_test";

#define SD_TEST_PATH   SDCARD_MOUNT_POINT "/BTEST.BIN"
#define SD_TEST_BLOCK  512
#define SD_TEST_BLOCKS 128

#define FP_TOUCH_GPIO GPIO_NUM_32
#define FP_TEST_MS    15000

static void sd_fill(uint8_t *buf, int block)
{
    for (int i = 0; i < SD_TEST_BLOCK; i++)
    {
        buf[i] = (uint8_t)(block * 7 + i); // inny wzor w kazdym bloku
    }
}

static void test_indicators(void)
{
    static const struct
    {
        led_t led;
        const char *name;
    } leds[] = {
        {LED_GREEN, "zielona (GPIO13)"},
        {LED_YELLOW, "zolta (GPIO4)"},
        {LED_RED, "czerwona (GPIO33)"},
    };

    for (int i = 0; i < sizeof(leds) / sizeof(leds[0]); i++)
    {
        ESP_LOGI(TAG, "LED %s", leds[i].name);
        led_set(leds[i].led, true);
        vTaskDelay(pdMS_TO_TICKS(1000));
        led_set(leds[i].led, false);
    }

    ESP_LOGI(TAG, "Buzzer: ton 2700 Hz przez 5 s - mierz");
    ESP_ERROR_CHECK(buzzer_tone(2700));
    vTaskDelay(pdMS_TO_TICKS(5000));
    buzzer_off();
    ESP_LOGI(TAG, "Buzzer: cisza przez 5 s - mierz");
    vTaskDelay(pdMS_TO_TICKS(5000));
}

static void test_encoder(void)
{
    ESP_ERROR_CHECK(encoder_init());
    ESP_LOGI(TAG, "Enkoder: krec w prawo i w lewo, kliknij, przytrzymaj > 0,8 s");

    int position = 0;
    encoder_event_t event;

    while (true)
    {
        if (!encoder_get_event(&event, portMAX_DELAY))
        {
            continue;
        }

        switch (event)
        {
            case ENC_EVENT_RIGHT:
                position++;
                ESP_LOGI(TAG, "PRAWO  pozycja %d", position);
                break;
            case ENC_EVENT_LEFT:
                position--;
                ESP_LOGI(TAG, "LEWO   pozycja %d", position);
                break;
            case ENC_EVENT_PRESS:
                ESP_LOGI(TAG, "KLIK");
                buzzer_beep(2700, 50);
                break;
            case ENC_EVENT_LONG_PRESS:
                ESP_LOGI(TAG, "DLUGIE NACISNIECIE");
                buzzer_beep(500, 200);
                break;
        }
    }
}

static void test_i2c_rtc(void)
{
    ESP_LOGI(TAG, "--- I2C + DS3231 ---");
    ESP_ERROR_CHECK(i2c_bus_init());
    i2c_bus_scan();

    ESP_ERROR_CHECK(ds3231_init()); // tylko rejestruje urzadzenie - jeszcze nic nie wysyla

    for (int i = 0; i < 3; i++)
    {
        struct tm t;
        bool valid;
        esp_err_t err = ds3231_read_time(&t, &valid);
        if (err != ESP_OK)
        {
            ESP_LOGE(TAG, "DS3231 nie odpowiada (%s)", esp_err_to_name(err));
            return;
        }
        ESP_LOGI(TAG, "DS3231: %04d-%02d-%02d %02d:%02d:%02d, czas %s", t.tm_year + 1900,
                 t.tm_mon + 1, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec,
                 valid ? "wazny" : "NIEWAZNY (OSF)");
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void test_oled(void)
{
    ESP_LOGI(TAG, "--- OLED ---");
    i2c_bus_scan();               // teraz 3 urzadzenia: 0x3C, 0x57, 0x68
    ESP_ERROR_CHECK(oled_init()); // bez wyswietlacza nie przerwie - zaloguje bledy I2C

    u8g2_t *u8g2 = oled_get();
    u8g2_ClearBuffer(u8g2);
    u8g2_DrawFrame(u8g2, 0, 0, 128, 64); // ramka na samych krawedziach ekranu
    u8g2_SetFont(u8g2, u8g2_font_6x10_tf);
    u8g2_DrawStr(u8g2, 6, 20, "Test plytki rev. 2");
    u8g2_DrawStr(u8g2, 6, 36, "OLED na J5");
    u8g2_DrawBox(u8g2, 6, 46, 20, 10); // wypelniony prostokat
    u8g2_SendBuffer(u8g2);

    ESP_LOGI(TAG, "OLED: sprawdz ramke, 2 napisy i prostokat");
}

static void test_fp_loopback(void)
{
    ESP_LOGI(TAG, "--- Petla UART2: J2 pin 3 zwarty z pinem 4, czytnik odlaczony ---");
    ESP_ERROR_CHECK(fp_init()); // pominac, jesli fp_init() bylo juz wywolane wczesniej

    const uint8_t out[]     = {0x55, 0xAA, 0x0F, 0xF0};
    uint8_t in[sizeof(out)] = {0};

    uart_flush_input(UART_NUM_2);
    uart_write_bytes(UART_NUM_2, out, sizeof(out));
    int got = uart_read_bytes(UART_NUM_2, in, sizeof(in), pdMS_TO_TICKS(100));

    ESP_LOGI(TAG, "odebrano %d/%d B: %02X %02X %02X %02X", got, (int)sizeof(out), in[0], in[1],
             in[2], in[3]);
}

static void test_sdcard(void)
{
    ESP_LOGI(TAG, "--- Karta SD ---");
    if (sdcard_init() != ESP_OK)
    {
        ESP_LOGE(TAG, "Karta SD: montowanie nieudane");
        return;
    }

    static uint8_t buf[SD_TEST_BLOCK]; // static: nie obciaza stosu main_task
    static uint8_t expected[SD_TEST_BLOCK];

    // --- zapis ---
    FILE *f = fopen(SD_TEST_PATH, "wb");
    if (f == NULL)
    {
        ESP_LOGE(TAG, "Karta SD: nie mozna utworzyc pliku");
        return;
    }
    int64_t t0 = esp_timer_get_time();
    for (int b = 0; b < SD_TEST_BLOCKS; b++)
    {
        sd_fill(buf, b);
        if (fwrite(buf, 1, SD_TEST_BLOCK, f) != SD_TEST_BLOCK)
        {
            ESP_LOGE(TAG, "Karta SD: blad zapisu bloku %d", b);
            fclose(f);
            return;
        }
    }
    fflush(f);        // bufor biblioteki C -> FATFS
    fsync(fileno(f)); // FATFS -> fizycznie na karte
    fclose(f);
    int write_ms = (int)((esp_timer_get_time() - t0) / 1000);

    // --- odczyt i porownanie ---
    f = fopen(SD_TEST_PATH, "rb");
    if (f == NULL)
    {
        ESP_LOGE(TAG, "Karta SD: nie mozna otworzyc pliku do odczytu");
        return;
    }
    int bad_blocks = 0;
    t0             = esp_timer_get_time();
    for (int b = 0; b < SD_TEST_BLOCKS; b++)
    {
        sd_fill(expected, b);
        if (fread(buf, 1, SD_TEST_BLOCK, f) != SD_TEST_BLOCK ||
            memcmp(buf, expected, SD_TEST_BLOCK) != 0)
        {
            bad_blocks++;
        }
    }
    fclose(f);
    int read_ms = (int)((esp_timer_get_time() - t0) / 1000);

    remove(SD_TEST_PATH);

    int kb = SD_TEST_BLOCKS * SD_TEST_BLOCK / 1024;
    ESP_LOGI(TAG,
             "Karta SD: %d KB, zapis %d ms (%d KB/s), odczyt %d ms (%d KB/s), bledne bloki: %d", kb,
             write_ms, kb * 1000 / write_ms, read_ms, kb * 1000 / read_ms, bad_blocks);
}

static void test_fingerprint(void)
{
    ESP_LOGI(TAG, "--- Czytnik R307 ---");
    if (fp_init() != ESP_OK)
    {
        ESP_LOGE(TAG, "Czytnik: fp_init nieudane");
        return;
    }

    uint16_t count;
    if (fp_template_count(&count) != ESP_OK)
    {
        ESP_LOGE(TAG, "Czytnik: brak odpowiedzi (UART / Q1 / zasilanie)");
        return;
    }
    ESP_LOGI(TAG, "Czytnik OK, szablonow w pamieci: %u", count);

    gpio_config_t touch = {
        .pin_bit_mask = 1ULL << FP_TOUCH_GPIO,
        .mode         = GPIO_MODE_INPUT,
        .pull_up_en   = GPIO_PULLUP_DISABLE,   // bez podciagania - chcemy zobaczyc,
        .pull_down_en = GPIO_PULLDOWN_DISABLE, // co naprawde wystawia czytnik
        .intr_type    = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&touch));

    ESP_LOGI(TAG, "Przez 15 s: przykladaj i zabieraj palec (tez nieznany)");
    int last_touch = -1;
    int64_t end    = esp_timer_get_time() + (int64_t)FP_TEST_MS * 1000;

    while (esp_timer_get_time() < end)
    {
        int t = gpio_get_level(FP_TOUCH_GPIO);
        if (t != last_touch)
        {
            ESP_LOGI(TAG, "TOUCH (GPIO32) = %d", t);
            last_touch = t;
        }

        fp_id_result_t result;
        uint16_t id, score;
        if (fp_identify(&result, &id, &score) == ESP_OK)
        {
            if (result == FP_ID_MATCH)
            {
                ESP_LOGI(TAG, "Rozpoznano: ID %u, wynik %u", id, score);
            }
            else if (result == FP_ID_NO_MATCH)
            {
                ESP_LOGI(TAG, "Palec spoza bazy");
            }
        }
        vTaskDelay(pdMS_TO_TICKS(100));
    }
    ESP_LOGI(TAG, "Czytnik: koniec testu");
}

void board_test_run(void)
{
    ESP_LOGI(TAG, "=== Test plytki rev. 2 ===");
    ESP_ERROR_CHECK(indicators_init());

    // test_indicators(); // raz na starcie - szybki przeglad diod i buzzera
    // test_fp_loopback();
    // test_i2c_rtc();
    // test_oled();
    // test_sdcard();
    test_fingerprint();
    // test_encoder(); // interaktywny, nie wraca - zawsze ostatni
}
