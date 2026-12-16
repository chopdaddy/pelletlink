/* Wi-Fi (5 GHz preferred, then 2.4 GHz) + MQTT with Home Assistant discovery.
 * Logs what the boot scan saw and why Wi-Fi disconnects; restarts MQTT if it stays down. */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_mac.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "mqtt_client.h"
#include "sdkconfig.h"
#include "bridge.h"

#define BASE "harman_stove"

static esp_mqtt_client_handle_t s_mqtt;
static volatile bool s_wifi_up, s_mqtt_up, s_connect_ok;
static volatile int s_wifi_ch;
static char s_uri[96];
static char s_host[33];   /* DHCP hostname; default CONFIG_LWIP_LOCAL_HOSTNAME */

/* ---------------------------------------------------------------- NVS */

static void nvs_str(const char *key, char *out, size_t len, const char *def)
{
    nvs_handle_t h;
    out[0] = 0;
    if (nvs_open("bridge", NVS_READONLY, &h) == ESP_OK) {
        size_t l = len;
        if (nvs_get_str(h, key, out, &l) != ESP_OK) out[0] = 0;
        nvs_close(h);
    }
    if (!out[0] && def) snprintf(out, len, "%s", def);
}

static void nvs_put(const char *key, const char *val)
{
    nvs_handle_t h;
    if (nvs_open("bridge", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_str(h, key, val);
        nvs_commit(h);
        nvs_close(h);
    }
}

/* Fallback settings persist in flash so they hold even if MQTT is down at boot. */
void net_save_settings(void)
{
    char v[16];
    snprintf(v, sizeof v, "%.1f", g.fallback_f); nvs_put("fb_f", v);
    snprintf(v, sizeof v, "%d", g.hold_min);     nvs_put("hold", v);
}

void net_save_accepted(void) { nvs_put("accepted", "1"); }

void net_load_settings(void)
{
    char v[16];
    nvs_str("accepted", v, sizeof v, NULL);
    g.accepted = v[0] == '1';
    nvs_str("fb_f", v, sizeof v, NULL);
    if (v[0]) { float f = atof(v); if (f >= 40 && f <= 90) g.fallback_f = f; }
    nvs_str("hold", v, sizeof v, NULL);
    if (v[0]) { int m = atoi(v); if (m >= 5 && m <= 240) g.hold_min = m; }
    nvs_str("host", s_host, sizeof s_host, CONFIG_LWIP_LOCAL_HOSTNAME);
    if (!net_hostname_valid(s_host)) snprintf(s_host, sizeof s_host, "%s", CONFIG_LWIP_LOCAL_HOSTNAME);
}

/* One DNS label: 1-32 letters, digits or hyphens, not starting or ending with a hyphen. */
bool net_hostname_valid(const char *n)
{
    size_t l = strlen(n);
    if (l < 1 || l > 32 || n[0] == '-' || n[l - 1] == '-') return false;
    for (size_t i = 0; i < l; i++) {
        char c = n[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-')) return false;
    }
    return true;
}

void net_save_hostname(const char *name) { nvs_put("host", name); }
const char *net_hostname(void) { return s_host; }

void net_save_wifi(const char *ssid, const char *pass) { nvs_put("ssid", ssid); nvs_put("pass", pass); }
void net_save_uri(const char *uri) { nvs_put("uri", uri); }

/* ---------------------------------------------------------------- MQTT */

static void pub(const char *topic, const char *msg, bool retain)
{
    if (s_mqtt_up) esp_mqtt_client_publish(s_mqtt, topic, msg, 0, 1, retain);
}

#define DEV "\"dev\":{\"ids\":[\"harman_stove_bridge\"],\"name\":\"Harman Stove Bridge\",\"mdl\":\"XIAO ESP32-C5 802.15.4 bridge\",\"mf\":\"DIY\",\"sw\":\"" FW_VERSION "\"}," \
            "\"avty_t\":\"" BASE "/status\",\"stat_t\":\"" BASE "/state\""

static void discovery(void)
{
    char m[700];
    snprintf(m, sizeof m, "{\"name\":\"Reported temperature\",\"uniq_id\":\"hsb_set\",\"cmd_t\":\"" BASE "/report_temp/set\","
             "\"val_tpl\":\"{{ value_json.set_f }}\",\"min\":40,\"max\":90,\"step\":0.1,\"unit_of_meas\":\"°F\","
             "\"mode\":\"box\",\"ret\":true,\"ic\":\"mdi:thermometer\"," DEV "}");
    pub("homeassistant/number/harman_stove/set/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Fallback temperature\",\"uniq_id\":\"hsb_fb\",\"cmd_t\":\"" BASE "/fallback_f/set\","
             "\"val_tpl\":\"{{ value_json.fallback_f }}\",\"min\":40,\"max\":90,\"step\":0.5,\"unit_of_meas\":\"°F\","
             "\"mode\":\"box\",\"ret\":true,\"ent_cat\":\"config\"," DEV "}");
    pub("homeassistant/number/harman_stove/fallback/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Hold time\",\"uniq_id\":\"hsb_hold\",\"cmd_t\":\"" BASE "/hold_min/set\","
             "\"val_tpl\":\"{{ value_json.hold_min }}\",\"min\":5,\"max\":240,\"step\":1,\"unit_of_meas\":\"min\","
             "\"mode\":\"box\",\"ret\":true,\"ent_cat\":\"config\"," DEV "}");
    pub("homeassistant/number/harman_stove/hold/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Transmit\",\"uniq_id\":\"hsb_en\",\"cmd_t\":\"" BASE "/enable/set\","
             "\"val_tpl\":\"{{ 'ON' if value_json.enabled else 'OFF' }}\",\"ret\":true,\"ic\":\"mdi:radio-tower\"," DEV "}");
    pub("homeassistant/switch/harman_stove/enable/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Temperature sent\",\"uniq_id\":\"hsb_sent\",\"dev_cla\":\"temperature\","
             "\"unit_of_meas\":\"°F\",\"val_tpl\":\"{{ value_json.sent_f }}\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/sent/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Link\",\"uniq_id\":\"hsb_link\",\"val_tpl\":\"{{ value_json.link }}\",\"ic\":\"mdi:link\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/link/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Channel\",\"uniq_id\":\"hsb_ch\",\"val_tpl\":\"{{ value_json.channel }}\",\"ent_cat\":\"diagnostic\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/channel/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Stove signal\",\"uniq_id\":\"hsb_rssi\",\"dev_cla\":\"signal_strength\",\"unit_of_meas\":\"dBm\","
             "\"val_tpl\":\"{{ value_json.rssi }}\",\"ent_cat\":\"diagnostic\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/rssi/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"ACK rate\",\"uniq_id\":\"hsb_ack\",\"unit_of_meas\":\"%%\",\"val_tpl\":\"{{ value_json.ack_pct }}\","
             "\"ent_cat\":\"diagnostic\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/ack/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Stove clock\",\"uniq_id\":\"hsb_clock\",\"val_tpl\":\"{{ value_json.stove_clock }}\","
             "\"ent_cat\":\"diagnostic\",\"ic\":\"mdi:clock-outline\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/clock/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Hostname\",\"uniq_id\":\"hsb_host\",\"val_tpl\":\"{{ value_json.host }}\","
             "\"ent_cat\":\"diagnostic\",\"ic\":\"mdi:lan\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/host/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Wi-Fi signal\",\"uniq_id\":\"hsb_wrssi\",\"dev_cla\":\"signal_strength\",\"unit_of_meas\":\"dBm\","
             "\"val_tpl\":\"{{ value_json.wifi_rssi }}\",\"ent_cat\":\"diagnostic\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/wrssi/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Wi-Fi channel\",\"uniq_id\":\"hsb_wch\",\"val_tpl\":\"{{ value_json.wifi_ch }}\","
             "\"ent_cat\":\"diagnostic\",\"ic\":\"mdi:wifi\"," DEV "}");
    pub("homeassistant/sensor/harman_stove/wch/config", m, true);
    snprintf(m, sizeof m, "{\"name\":\"Fallback active\",\"uniq_id\":\"hsb_fbact\",\"dev_cla\":\"problem\","
             "\"val_tpl\":\"{{ 'ON' if value_json.fallback else 'OFF' }}\"," DEV "}");
    pub("homeassistant/binary_sensor/harman_stove/fallback/config", m, true);
}

static void publish_state(void)
{
    char m[500], clk[12] = "unknown";
    int wrssi = 0;
    if (s_wifi_up) esp_wifi_sta_get_rssi(&wrssi);
    if (g.clock_s >= 0) snprintf(clk, sizeof clk, "%02d:%02d", g.clock_s / 3600, (g.clock_s / 60) % 60);
    snprintf(m, sizeof m,
             "{\"enabled\":%s,\"set_f\":%.1f,\"sent_f\":%.2f,\"fallback\":%s,\"fallback_f\":%.1f,\"hold_min\":%d,"
             "\"link\":\"%s\",\"channel\":%d,\"rssi\":%d,\"ack_pct\":%d,\"stove_clock\":\"%s\",\"reports\":%lu,\"acks\":%lu,\"host\":\"%s\",\"wifi_rssi\":%d,\"wifi_ch\":%d,\"fw\":\"" FW_VERSION "\"}",
             g.enabled ? "true" : "false", g.set_f, g.sent_f, g.fallback ? "true" : "false", g.fallback_f, g.hold_min,
             (const char *)g.link, g.channel, g.stove_rssi, g.sent ? 100 * g.acked / g.sent : 0, clk,
             (unsigned long)g.reports_total, (unsigned long)g.ack_total, s_host, wrssi, s_wifi_ch);
    pub(BASE "/state", m, true);
}

void net_publish_ota(const char *msg) { pub(BASE "/ota", msg, false); }

static void on_mqtt(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t e = data;
    switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED:
        s_mqtt_up = true;
        printf("{\"ev\":\"mqtt\",\"state\":\"connected\"}\n");
        esp_mqtt_client_subscribe(s_mqtt, BASE "/+/set", 1);
        pub(BASE "/status", "online", true);
        discovery();
        g.state_dirty = true;
        ota_mark_valid_if_pending();   /* a freshly updated image has proven it can reconnect */
        break;
    case MQTT_EVENT_DISCONNECTED:
        s_mqtt_up = false;
        printf("{\"ev\":\"mqtt\",\"state\":\"disconnected\"}\n");
        break;
    case MQTT_EVENT_ERROR:
        if (e->error_handle)
            printf("{\"ev\":\"mqtt\",\"state\":\"error\",\"type\":%d,\"tls_err\":\"0x%x\",\"errno\":%d,\"refused\":%d}\n",
                   e->error_handle->error_type, e->error_handle->esp_tls_last_esp_err,
                   e->error_handle->esp_transport_sock_errno, e->error_handle->connect_return_code);
        break;
    case MQTT_EVENT_DATA: {
        char topic[64], val[32];
        snprintf(topic, sizeof topic, "%.*s", e->topic_len, e->topic);
        if (!strcmp(topic, BASE "/ota/set")) {   /* longer payload than the numeric commands */
            char cmd[300];
            snprintf(cmd, sizeof cmd, "%.*s", e->data_len, e->data);
            printf("{\"ev\":\"cmd\",\"topic\":\"%s\"}\n", topic);
            if (e->retain) printf("{\"ev\":\"ota\",\"state\":\"ignored retained update command\"}\n");
            else ota_start(cmd);
            break;
        }
        snprintf(val, sizeof val, "%.*s", e->data_len, e->data);
        if (!strcmp(topic, BASE "/report_temp/set")) {
            float v = atof(val);
            if (v >= 40 && v <= 90) { g.set_f = v; g.set_at_us = esp_timer_get_time(); }
        } else if (!strcmp(topic, BASE "/fallback_f/set")) {
            float v = atof(val);
            if (v >= 40 && v <= 90 && v != g.fallback_f) { g.fallback_f = v; net_save_settings(); }
        } else if (!strcmp(topic, BASE "/hold_min/set")) {
            int v = atoi(val);
            if (v >= 5 && v <= 240 && v != g.hold_min) { g.hold_min = v; net_save_settings(); }
        } else if (!strcmp(topic, BASE "/enable/set")) {
            g.enabled = !strcasecmp(val, "ON");
        }
        printf("{\"ev\":\"cmd\",\"topic\":\"%s\",\"value\":\"%s\"}\n", topic, val);
        g.state_dirty = true;
        break;
    }
    default:
        break;
    }
}

/* ---------------------------------------------------------------- Wi-Fi */

static void on_wifi(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    static int last_reason = -1, repeats;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (s_connect_ok) esp_wifi_connect();    /* held back until the boot scan is done */
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *d = data;
        s_wifi_up = false;
        /* Log each new reason, then only every 20th repeat, so a failing connect doesn't flood the console. */
        if (d->reason != last_reason || ++repeats % 20 == 0)
            printf("{\"ev\":\"wifi\",\"state\":\"disconnected\",\"reason\":%d,\"rssi\":%d}\n", d->reason, d->rssi);
        if (d->reason != last_reason) repeats = 0;
        last_reason = d->reason;
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = data;
        s_wifi_up = true;
        last_reason = -1;
        wifi_ap_record_t ap;
        int ch = 0, rssi = 0;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) { ch = ap.primary; rssi = ap.rssi; }
        s_wifi_ch = ch;
        printf("{\"ev\":\"wifi\",\"ip\":\"" IPSTR "\",\"host\":\"%s\",\"wifi_channel\":%d,\"band\":\"%s\",\"rssi\":%d}\n",
               IP2STR(&ev->ip_info.ip), s_host, ch, ch > 14 ? "5GHz" : "2.4GHz", rssi);
    }
}

static void net_task(void *arg)
{
    char ssid[33], pass[65];
    nvs_str("ssid", ssid, sizeof ssid, NULL);
    nvs_str("pass", pass, sizeof pass, NULL);
    nvs_str("uri", s_uri, sizeof s_uri, NULL);
    if (!ssid[0]) {
        printf("{\"ev\":\"wifi\",\"state\":\"not configured\",\"hint\":\"run tools/bridge_setup.py\"}\n");
        vTaskDelete(NULL);
    }
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_t *sta = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(sta, s_host);   /* sent in DHCP requests */
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_wifi, NULL);
    wifi_config_t wc = {0};
    strncpy((char *)wc.sta.ssid, ssid, sizeof wc.sta.ssid);           /* 32 bytes, may be unterminated */
    strncpy((char *)wc.sta.password, pass, sizeof wc.sta.password);   /* 64 bytes, may be unterminated */
    wc.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
    wc.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);
    ESP_ERROR_CHECK(esp_wifi_start());
    /* Boot scan: show where this SSID is visible, so a 2.4 GHz fallback can be explained. */
    wifi_scan_config_t sc = {.ssid = (uint8_t *)ssid, .show_hidden = true};
    if (esp_wifi_scan_start(&sc, true) == ESP_OK) {
        uint16_t n = 12;
        wifi_ap_record_t recs[12];
        esp_wifi_scan_get_ap_records(&n, recs);
        printf("{\"ev\":\"wifi_scan\",\"found\":%u}\n", n);
        for (int i = 0; i < n; i++)
            printf("{\"ev\":\"wifi_scan\",\"ch\":%d,\"band\":\"%s\",\"rssi\":%d}\n",
                   recs[i].primary, recs[i].primary > 14 ? "5GHz" : "2.4GHz", recs[i].rssi);
    }
    esp_wifi_set_band_mode(WIFI_BAND_MODE_5G_ONLY);   /* keep Wi-Fi off the 2.4 GHz band if possible */
    s_connect_ok = true;
    esp_wifi_connect();
    int64_t t0 = esp_timer_get_time();
    bool fell_back = false;
    while (!s_wifi_up) {
        vTaskDelay(pdMS_TO_TICKS(500));
        ota_check_rollback();
        if (!fell_back && esp_timer_get_time() - t0 > 40000000LL) {
            printf("{\"ev\":\"wifi\",\"state\":\"no 5 GHz connection, allowing 2.4 GHz\"}\n");
            esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);
            esp_wifi_disconnect();
            fell_back = true;
        }
    }
    if (!s_uri[0]) {
        printf("{\"ev\":\"mqtt\",\"state\":\"not configured\",\"hint\":\"run tools/bridge_setup.py --mqtt mqtt://<broker>:1883\"}\n");
        vTaskDelete(NULL);
    }
    esp_mqtt_client_config_t mc = {
        .broker.address.uri = s_uri,
        .session.last_will = {.topic = BASE "/status", .msg = "offline", .qos = 1, .retain = 1},
        .credentials.client_id = "harman_stove_bridge",
    };
    s_mqtt = esp_mqtt_client_init(&mc);
    esp_mqtt_client_register_event(s_mqtt, ESP_EVENT_ANY_ID, on_mqtt, NULL);
    esp_mqtt_client_start(s_mqtt);
    int64_t last = 0, down_since = 0, last_kick = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(250));
        ota_check_rollback();
        int64_t now = esp_timer_get_time();
        /* Watchdog: the MQTT client retries on its own, but if it stays down for 3 min restart
         * it, and every third attempt also drop and rejoin Wi-Fi. */
        if (s_mqtt_up) down_since = last_kick = 0;
        else if (!down_since) down_since = last_kick = now;
        else if (now - last_kick > 180000000LL) {
            static int kicks;
            last_kick = now;
            kicks++;
            printf("{\"ev\":\"mqtt\",\"state\":\"down %lld s, restarting client%s\"}\n",
                   (long long)((now - down_since) / 1000000), kicks % 3 == 0 ? " and Wi-Fi" : "");
            esp_mqtt_client_stop(s_mqtt);
            if (kicks % 3 == 0) esp_wifi_disconnect();   /* the disconnect handler reconnects */
            esp_mqtt_client_start(s_mqtt);
        }
        if (s_mqtt_up && (g.state_dirty || now - last > 60000000LL)) {
            g.state_dirty = false;
            last = now;
            publish_state();
        }
    }
}

void net_start(void) { xTaskCreate(net_task, "net", 6144, NULL, 5, NULL); }
