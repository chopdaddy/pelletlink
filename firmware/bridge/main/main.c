/*
 * Harman room-sensor bridge for ESP32-C5 (Home Assistant via MQTT).
 *
 * Home Assistant sets the temperature this board reports to the stove
 * (MQTT harman_stove/report_temp/set, retained, in F). If that value is not
 * refreshed within hold_min minutes (HA or MQTT down), fallback_f is reported
 * instead. harman_stove/enable/set OFF stops all transmission.
 *
 * USB serial console (one command per line):
 *   wifi<TAB>ssid<TAB>password   store Wi-Fi credentials and restart
 *   mqtt<TAB>uri                 store broker URI, e.g. mqtt://192.0.2.10:1883 (required)
 *   host<TAB>name                store the network hostname (default "pelletlink"; empty
 *                                restores the default). Applies at the next restart.
 *   restart                      restart the board
 *   accept                       record that the owner accepted the risk and authorization
 *                                terms (sent by tools/bridge_setup.py; saved in flash).
 *                                The bridge never transmits until this has been received.
 *   x                            stop transmitting (until enabled again via MQTT or "on")
 *   on                           start transmitting
 *   t<F>                         set reported temperature locally, e.g. t71.5
 *   fb<F>                        set fallback temperature, e.g. fb65
 *   hold<min>                    set hold time in minutes, e.g. hold45
 */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "nvs_flash.h"
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "sdkconfig.h"
#include "bridge.h"

bridge_t g = {
    .enabled = false,   /* never transmit on boot; HA (retained enable=ON) or "on" turns it on */
    .set_f = 70.0f, .fallback_f = 80.0f, .hold_min = 30,
    .link = "idle", .clock_s = -1,
};

float bridge_effective_temp(bool *is_fallback)
{
    int64_t now = esp_timer_get_time();
    bool stale = g.set_at_us == 0 || now - g.set_at_us > (int64_t)g.hold_min * 60000000LL;
    *is_fallback = stale;
    return stale ? g.fallback_f : g.set_f;
}

static void console_task(void *arg)
{
    char line[160];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!strncmp(line, "wifi\t", 5)) {
            char *ssid = line + 5, *pass = strchr(ssid, '\t');
            if (pass) {
                *pass++ = 0;
                net_save_wifi(ssid, pass);
                printf("{\"ev\":\"saved\",\"what\":\"wifi\",\"ssid\":\"%s\"}\n", ssid);
                fflush(stdout);
                vTaskDelay(pdMS_TO_TICKS(300));
                esp_restart();
            }
        } else if (!strncmp(line, "mqtt\t", 5)) {
            net_save_uri(line + 5);
            printf("{\"ev\":\"saved\",\"what\":\"mqtt\"}\n");
            fflush(stdout);
            vTaskDelay(pdMS_TO_TICKS(300));
            esp_restart();
        } else if (!strncmp(line, "host\t", 5)) {
            const char *h = line + 5;
            if (!h[0] || net_hostname_valid(h)) {
                net_save_hostname(h);
                printf("{\"ev\":\"saved\",\"what\":\"host\",\"host\":\"%s\",\"note\":\"applies after restart\"}\n",
                       h[0] ? h : CONFIG_LWIP_LOCAL_HOSTNAME);
            } else {
                printf("{\"ev\":\"error\",\"msg\":\"hostname: 1-32 letters, digits or hyphens, no leading/trailing hyphen\"}\n");
            }
        } else if (!strcmp(line, "restart")) {
            fflush(stdout);
            vTaskDelay(pdMS_TO_TICKS(300));
            esp_restart();
        } else if (!strcmp(line, "accept")) {
            g.accepted = true;
            net_save_accepted();
            printf("{\"ev\":\"saved\",\"what\":\"accepted\"}\n");
        } else if (!strcmp(line, "x")) {
            g.enabled = false;
        } else if (!strcmp(line, "on")) {
            g.enabled = true;
        } else if (!strncmp(line, "fb", 2)) {
            float v = atof(line + 2);
            if (v >= 40 && v <= 90) { g.fallback_f = v; net_save_settings(); }
        } else if (!strncmp(line, "hold", 4)) {
            int v = atoi(line + 4);
            if (v >= 5 && v <= 240) { g.hold_min = v; net_save_settings(); }
        } else if (line[0] == 't') {
            float v = atof(line + 1);
            if (v >= 40 && v <= 90) { g.set_f = v; g.set_at_us = esp_timer_get_time(); }
        }
        g.state_dirty = true;
    }
    vTaskDelete(NULL);
}

void app_main(void)
{
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) { nvs_flash_erase(); nvs_flash_init(); }
    usb_serial_jtag_driver_config_t ucfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    usb_serial_jtag_driver_install(&ucfg);
    usb_serial_jtag_vfs_use_driver();
    setvbuf(stdin, NULL, _IONBF, 0);
    net_load_settings();
    printf("{\"ev\":\"boot\",\"fw\":\"harman_bridge " FW_VERSION "\",\"slot\":\"%s\",\"host\":\"%s\",\"fallback_f\":%.1f,\"hold_min\":%d,\"accepted\":%s}\n",
           ota_running_slot(), net_hostname(), g.fallback_f, g.hold_min, g.accepted ? "true" : "false");
    if (!g.accepted)
        printf("{\"ev\":\"error\",\"msg\":\"terms not accepted on this board: run tools/bridge_setup.py; transmit disabled\"}\n");
    xTaskCreate(console_task, "console", 4096, NULL, 3, NULL);
    net_start();
    radio_start();
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        fflush(stdout);
    }
}
