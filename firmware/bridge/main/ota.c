/*
 * Over-the-air firmware update, started over MQTT:
 *   harman_stove/ota/set   "<http-url> <sha256-hex>"
 * The image is downloaded into the spare OTA slot and its SHA-256 (of the whole .bin file)
 * must match before the board switches to it. Progress goes to harman_stove/ota and the console.
 *
 * Rollback: the new image boots "pending verify". It marks itself valid once MQTT connects
 * (ota_mark_valid_if_pending, from net.c). If it has not connected within OTA_VERIFY_US, or
 * crashes before that, the bootloader returns to the previous image.
 */
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <ctype.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_ota_ops.h"
#include "esp_http_client.h"
#include "psa/crypto.h"
#include "bridge.h"

#define OTA_VERIFY_US (5 * 60 * 1000000LL)

static volatile bool s_busy;
static char s_url[200];
static uint8_t s_want[32];

static void status(const char *fmt, ...)
{
    char m[160];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(m, sizeof m, fmt, ap);
    va_end(ap);
    printf("{\"ev\":\"ota\",\"state\":\"%s\"}\n", m);
    net_publish_ota(m);
}

static bool parse_hex32(const char *s, uint8_t *out)
{
    for (int i = 0; i < 32; i++) {
        if (!isxdigit((unsigned char)s[2 * i]) || !isxdigit((unsigned char)s[2 * i + 1])) return false;
        char b[3] = {s[2 * i], s[2 * i + 1], 0};
        out[i] = (uint8_t)strtoul(b, NULL, 16);
    }
    return s[64] == 0 || isspace((unsigned char)s[64]);
}

/* One download attempt into `part`. Returns NULL on success (image written, hash in `sha`). */
static const char *download(const esp_partition_t *part, uint8_t sha[32], int64_t *bytes)
{
    static uint8_t buf[2048];
    esp_http_client_config_t hc = {.url = s_url, .timeout_ms = 10000, .buffer_size = 2048};
    esp_http_client_handle_t c = esp_http_client_init(&hc);
    esp_ota_handle_t oh = 0;
    psa_hash_operation_t hash = PSA_HASH_OPERATION_INIT;
    const char *err = NULL;
    static char msg[48];

    if (!c || esp_http_client_open(c, 0) != ESP_OK) { err = "cannot connect to URL"; goto out; }
    int64_t total = esp_http_client_fetch_headers(c);
    int code = esp_http_client_get_status_code(c);
    if (code != 200) { snprintf(msg, sizeof msg, "HTTP %d", code); err = msg; goto out; }
    if (psa_hash_setup(&hash, PSA_ALG_SHA_256) != PSA_SUCCESS) { err = "sha256 init"; goto out; }
    if (esp_ota_begin(part, OTA_SIZE_UNKNOWN, &oh) != ESP_OK) { err = "ota begin"; goto out; }
    int64_t got = 0, idle_since = esp_timer_get_time();
    int last_pct = -1;
    for (;;) {
        int n = esp_http_client_read(c, (char *)buf, sizeof buf);
        if (n == -ESP_ERR_HTTP_EAGAIN) {          /* no data yet: allow up to 30 s of silence */
            if (esp_timer_get_time() - idle_since > 30000000LL) { err = "download stalled"; goto out; }
            continue;
        }
        if (n < 0) { snprintf(msg, sizeof msg, "download error %d at %lld bytes", n, (long long)got); err = msg; goto out; }
        if (n == 0) {
            if (esp_http_client_is_complete_data_received(c)) break;
            snprintf(msg, sizeof msg, "download ended at %lld bytes", (long long)got); err = msg; goto out;
        }
        idle_since = esp_timer_get_time();
        psa_hash_update(&hash, buf, n);
        if (esp_ota_write(oh, buf, n) != ESP_OK) { err = "flash write (image too large or invalid?)"; goto out; }
        got += n;
        int pct = total > 0 ? (int)(100 * got / total) : -1;
        if (pct >= 0 && pct / 25 != last_pct / 25) { last_pct = pct; status("downloading %d%%", pct); }
    }
    size_t sl = 0;
    psa_hash_finish(&hash, sha, 32, &sl);
    if (esp_ota_end(oh) != ESP_OK) { oh = 0; err = "image validation failed"; goto out; }
    oh = 0;
    *bytes = got;
out:
    if (oh) esp_ota_abort(oh);
    psa_hash_abort(&hash);
    if (c) esp_http_client_cleanup(c);
    return err;
}

static void ota_task(void *arg)
{
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    const char *err = NULL;
    uint8_t sha[32];
    int64_t bytes = 0;

    if (!part) { err = "no OTA partition (flash once over USB with the OTA partition table)"; goto fail; }
    psa_crypto_init();
    status("downloading to %s", part->label);
    for (int attempt = 1; attempt <= 3; attempt++) {
        err = download(part, sha, &bytes);
        if (!err) break;
        if (attempt < 3) { status("attempt %d failed (%s), retrying", attempt, err); vTaskDelay(pdMS_TO_TICKS(3000)); }
    }
    if (err) goto fail;
    if (memcmp(sha, s_want, 32)) { err = "SHA-256 mismatch, not installed"; goto fail; }
    if (esp_ota_set_boot_partition(part) != ESP_OK) { err = "set boot partition"; goto fail; }
    status("installed %lld bytes, restarting", (long long)bytes);
    vTaskDelay(pdMS_TO_TICKS(1500));   /* let the status message go out */
    esp_restart();
fail:
    status("failed: %s", err);
    s_busy = false;
    vTaskDelete(NULL);
}

void ota_start(const char *cmd)
{
    if (s_busy) { status("failed: update already running"); return; }
    const char *sp = strchr(cmd, ' ');
    if (!sp || (size_t)(sp - cmd) >= sizeof s_url || strncmp(cmd, "http://", 7)) {
        status("failed: expected \"http://host:port/file.bin <sha256>\"");
        return;
    }
    while (*sp == ' ') sp++;
    if (strlen(sp) < 64 || !parse_hex32(sp, s_want)) { status("failed: bad SHA-256"); return; }
    snprintf(s_url, sizeof s_url, "%.*s", (int)(strchr(cmd, ' ') - cmd), cmd);
    s_busy = true;
    xTaskCreate(ota_task, "ota", 8192, NULL, 4, NULL);
}

/* ---------------------------------------------------------------- rollback */

static bool pending(void)
{
    esp_ota_img_states_t st;
    const esp_partition_t *run = esp_ota_get_running_partition();
    return run && esp_ota_get_state_partition(run, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY;
}

void ota_mark_valid_if_pending(void)
{
    if (pending()) {
        esp_ota_mark_app_valid_cancel_rollback();
        status("new firmware confirmed");
    }
}

void ota_check_rollback(void)
{
    if (pending() && esp_timer_get_time() > OTA_VERIFY_US) {
        printf("{\"ev\":\"ota\",\"state\":\"no MQTT within 5 min of an update, rolling back\"}\n");
        fflush(stdout);
        esp_ota_mark_app_invalid_rollback_and_reboot();
    }
}

const char *ota_running_slot(void)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    return run ? run->label : "?";
}
