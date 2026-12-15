/*
 * Harman room-sensor sniffer for ESP32-C5 / C6.  RECEIVE ONLY.
 *
 * The radio runs in promiscuous mode, which in ESP-IDF also disables every
 * automatic ACK; we disable them again explicitly and print the setting at boot.
 * This program never calls esp_ieee802154_transmit*().
 *
 * Output: one JSON object per line on the USB serial port.
 *   {"ev":"frame","t_us":..,"ch":25,"rssi":-40,"lqi":200,"psdu":"6188..."}   (psdu without FCS;
 *                                     the hardware only delivers frames whose FCS checked OK)
 *   {"ev":"status",...} every 15 s, {"ev":"lock"/"lost"/"hunt",...}
 * Input lines: "c<N>" = stay on channel N (11-26), "h" = hunt again.
 */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "esp_attr.h"
#include "esp_err.h"
#include "esp_timer.h"
#include "esp_ieee802154.h"
#include "nvs_flash.h"
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"

/* Defined in the driver but not in the public header. */
extern esp_err_t esp_ieee802154_set_auto_ack_tx(bool enable);
extern esp_err_t esp_ieee802154_set_auto_ack_rx(bool enable);
extern bool esp_ieee802154_get_auto_ack_tx(void);

/* PAN ID to hunt for: taken from the bridge's stove_ids.h if you created it (README §5). */
#if __has_include("../../bridge/main/stove_ids.h")
#include "../../bridge/main/stove_ids.h"
#else
#include "../../bridge/main/stove_ids.example.h"
#endif
#define PAN_LO (STOVE_PAN_ID & 0xff)
#define PAN_HI (STOVE_PAN_ID >> 8)
#define HUNT_DWELL_US   (20 * 1000000LL)  /* sensor reports every ~17.2 s */
#define LOST_AFTER_US   (45 * 1000000LL)

typedef struct {
    uint8_t len;          /* MHR + payload, without FCS */
    uint8_t ch;
    int8_t rssi;
    uint8_t lqi;
    int64_t t_us;
    uint8_t data[127];
} rx_item_t;

static QueueHandle_t s_rxq;
static volatile uint32_t s_rx_dropped;

void IRAM_ATTR esp_ieee802154_receive_done(uint8_t *frame, esp_ieee802154_frame_info_t *info)
{
    rx_item_t it;
    uint8_t n = frame[0];
    it.len = n >= 2 ? n - 2 : 0;
    if (it.len > sizeof(it.data)) it.len = sizeof(it.data);
    memcpy(it.data, frame + 1, it.len);
    it.ch = info->channel;
    it.rssi = info->rssi;
    it.lqi = info->lqi;
    it.t_us = esp_timer_get_time();
    BaseType_t woken = pdFALSE;
    if (xQueueSendFromISR(s_rxq, &it, &woken) != pdTRUE) s_rx_dropped++;
    esp_ieee802154_receive_handle_done(frame);
    if (woken) portYIELD_FROM_ISR();
}

/* Is this frame part of the stove network (our PAN in either PAN field)? */
static bool is_stove(const rx_item_t *it)
{
    if (it->len < 5) return false;
    uint16_t fc = it->data[0] | it->data[1] << 8;
    int dmode = (fc >> 10) & 3, smode = (fc >> 14) & 3;
    bool comp = fc & 0x40;
    int p = 3;
    if (dmode) {
        if (p + 2 > it->len) return false;
        if (it->data[p] == PAN_LO && it->data[p + 1] == PAN_HI) return true;
        p += 2 + (dmode == 2 ? 2 : 8);
    }
    if (smode && !comp && p + 2 <= it->len)
        return it->data[p] == PAN_LO && it->data[p + 1] == PAN_HI;
    return false;
}

static volatile int s_forced = 0;   /* channel set by the user, 0 = hunt */

static void set_channel(int ch)
{
    ESP_ERROR_CHECK(esp_ieee802154_set_channel(ch));
    ESP_ERROR_CHECK(esp_ieee802154_receive());
}

static void stdin_task(void *arg)
{
    char line[32];
    while (fgets(line, sizeof line, stdin)) {
        if (line[0] == 'c') {
            int ch = atoi(line + 1);
            if (ch >= 11 && ch <= 26) s_forced = ch;
        } else if (line[0] == 'h') {
            s_forced = -1;   /* request hunt */
        }
    }
    vTaskDelete(NULL);
}

void app_main(void)
{
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    usb_serial_jtag_driver_config_t ucfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    usb_serial_jtag_driver_install(&ucfg);
    usb_serial_jtag_vfs_use_driver();
    setvbuf(stdin, NULL, _IONBF, 0);

    s_rxq = xQueueCreate(64, sizeof(rx_item_t));
    ESP_ERROR_CHECK(esp_ieee802154_enable());
    ESP_ERROR_CHECK(esp_ieee802154_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_ieee802154_set_auto_ack_tx(false));
    ESP_ERROR_CHECK(esp_ieee802154_set_auto_ack_rx(false));
    ESP_ERROR_CHECK(esp_ieee802154_set_rx_when_idle(true));
    printf("{\"ev\":\"boot\",\"fw\":\"harman_sniffer 1.0\",\"receive_only\":true,\"auto_ack_tx\":%s}\n",
           esp_ieee802154_get_auto_ack_tx() ? "true" : "false");

    {   /* Report the radio's TX power settings (read only; nothing is transmitted). */
        esp_ieee802154_txpower_table_t tbl;
        esp_ieee802154_get_power_table(&tbl);
        printf("{\"ev\":\"txpower\",\"current_dbm\":%d,\"per_channel_dbm\":[", esp_ieee802154_get_txpower());
        for (int i = 0; i < 16; i++) printf("%s%d", i ? "," : "", tbl.channel[i]);
        printf("]}\n");
    }
    xTaskCreate(stdin_task, "stdin", 3072, NULL, 3, NULL);

    int ch = 11, locked = 0;
    int64_t dwell_start = esp_timer_get_time(), last_stove = 0, last_status = 0;
    uint32_t n_frames = 0, n_stove = 0;
    set_channel(ch);
    printf("{\"ev\":\"hunt\",\"ch\":%d}\n", ch);

    rx_item_t it;
    for (;;) {
        if (xQueueReceive(s_rxq, &it, pdMS_TO_TICKS(200)) == pdTRUE) {
            n_frames++;
            bool st = is_stove(&it);
            printf("{\"ev\":\"frame\",\"t_us\":%lld,\"ch\":%d,\"rssi\":%d,\"lqi\":%d,\"stove\":%s,\"psdu\":\"",
                   (long long)it.t_us, it.ch, it.rssi, it.lqi, st ? "true" : "false");
            for (int i = 0; i < it.len; i++) printf("%02x", it.data[i]);
            printf("\"}\n");
            if (st) {
                n_stove++;
                last_stove = it.t_us;
                if (!locked) {
                    locked = 1;
                    printf("{\"ev\":\"lock\",\"ch\":%d}\n", ch);
                }
            }
        }
        int64_t now = esp_timer_get_time();
        int f = s_forced;
        if (f > 0) {
            s_forced = 0;
            ch = f; locked = 1; last_stove = now;
            set_channel(ch);
            printf("{\"ev\":\"lock\",\"ch\":%d,\"by\":\"user\"}\n", ch);
        } else if (f < 0) {
            s_forced = 0;
            locked = 0; dwell_start = now;
            printf("{\"ev\":\"hunt\",\"ch\":%d}\n", ch);
        }
        if (locked && now - last_stove > LOST_AFTER_US) {
            locked = 0; dwell_start = now;
            printf("{\"ev\":\"lost\",\"ch\":%d}\n", ch);
        }
        if (!locked && now - dwell_start > HUNT_DWELL_US) {
            ch = ch >= 26 ? 11 : ch + 1;
            dwell_start = now;
            set_channel(ch);
            printf("{\"ev\":\"hunt\",\"ch\":%d}\n", ch);
        }
        if (now - last_status > 15000000LL) {
            last_status = now;
            printf("{\"ev\":\"status\",\"t_us\":%lld,\"ch\":%d,\"locked\":%s,\"frames\":%lu,\"stove\":%lu,\"dropped\":%lu}\n",
                   (long long)now, ch, locked ? "true" : "false", (unsigned long)n_frames,
                   (unsigned long)n_stove, (unsigned long)s_rx_dropped);
        }
        fflush(stdout);
    }
}
