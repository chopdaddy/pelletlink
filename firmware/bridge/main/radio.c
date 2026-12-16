/*
 * 802.15.4 side: emulate the Harman wireless room sensor (short 0x0081, PAN from stove_ids.h).
 *   scan (beacon requests, ch 11..26) -> association -> report every 17.19 s
 *   echoing the stove's clock; rescan after 4 un-ACKed reports.
 * While linked, the radio sleeps between reports (like the battery sensor it replaces)
 * so the shared 2.4 GHz front end is free for Wi-Fi most of the time.
 * Transmits only while g.enabled is true.
 */
#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "esp_attr.h"
#include "esp_timer.h"
#include "esp_ieee802154.h"
#include "bridge.h"

#if __has_include("stove_ids.h")
#include "stove_ids.h"
#else
#pragma message "stove_ids.h not found: building with placeholder IDs, the bridge will not transmit"
#include "stove_ids.example.h"
#endif

#define REPORT_US   17190000LL
#define WAKE_US     30000LL      /* wake the receiver this long before each report */
#define LISTEN_MS   50           /* stay awake after a report for the ACK and the clock broadcast */
#define TXPOWER_DBM 20

static const uint8_t PAN[2] = {STOVE_PAN_ID & 0xff, STOVE_PAN_ID >> 8};
/* The original sensor's EUI-64 as sent on air (little-endian). */
static const uint8_t EUI[8] = SENSOR_EUI_ONAIR;

enum { EV_RX, EV_TXDONE, EV_TXFAIL };
typedef struct {
    uint8_t type, len, ch, acked;
    int8_t rssi;
    int err;
    uint8_t d[127];
} ev_t;

static QueueHandle_t s_q;
static uint8_t s_txbuf[128];

void IRAM_ATTR esp_ieee802154_receive_done(uint8_t *frame, esp_ieee802154_frame_info_t *info)
{
    ev_t e = {.type = EV_RX, .ch = info->channel, .rssi = info->rssi};
    uint8_t n = frame[0];
    e.len = n >= 2 ? n - 2 : 0;
    if (e.len > 127) e.len = 127;
    memcpy(e.d, frame + 1, e.len);
    BaseType_t w = pdFALSE;
    xQueueSendFromISR(s_q, &e, &w);
    esp_ieee802154_receive_handle_done(frame);
    if (w) portYIELD_FROM_ISR();
}

void IRAM_ATTR esp_ieee802154_transmit_done(const uint8_t *frame, const uint8_t *ack,
                                            esp_ieee802154_frame_info_t *ack_info)
{
    ev_t e = {.type = EV_TXDONE, .acked = ack != NULL};
    BaseType_t w = pdFALSE;
    xQueueSendFromISR(s_q, &e, &w);
    if (ack) esp_ieee802154_receive_handle_done(ack);
    if (w) portYIELD_FROM_ISR();
}

void IRAM_ATTR esp_ieee802154_transmit_failed(const uint8_t *frame, esp_ieee802154_tx_error_t err)
{
    ev_t e = {.type = EV_TXFAIL, .err = err};
    BaseType_t w = pdFALSE;
    xQueueSendFromISR(s_q, &e, &w);
    if (w) portYIELD_FROM_ISR();
}

/* ---------------------------------------------------------------- frames */

typedef struct { int type, dmode, smode, payload; const uint8_t *dpan, *dst, *span, *src; } hdr_t;

static bool parse_hdr(const uint8_t *d, int len, hdr_t *h)
{
    if (len < 3) return false;
    uint16_t fc = d[0] | d[1] << 8;
    h->type = fc & 7;
    h->dmode = (fc >> 10) & 3;
    h->smode = (fc >> 14) & 3;
    bool comp = fc & 0x40;
    int p = 3;
    h->dpan = h->dst = h->span = h->src = NULL;
    if (h->dmode) { h->dpan = d + p; p += 2; h->dst = d + p; p += h->dmode == 2 ? 2 : 8; }
    if (h->smode) {
        if (!comp || !h->dmode) { h->span = d + p; p += 2; } else h->span = h->dpan;
        h->src = d + p; p += h->smode == 2 ? 2 : 8;
    }
    h->payload = p;
    return p <= len;
}

static uint8_t s_mac_seq = 0x40, s_nwk_seq = 1;
static bool s_have_clock;
static int64_t s_clock_ref_us;
static int s_clock_ref_s;
static uint8_t s_b1_hi, s_b2_lo, s_b3 = 0x9a;

static void learn_clock(const uint8_t *p)
{
    int m = p[0] & 0x3f, h = p[1] & 0x1f, s = ((p[2] >> 4) << 2) | (p[0] >> 6);
    s_clock_ref_s = h * 3600 + m * 60 + s;
    s_clock_ref_us = esp_timer_get_time();
    s_b1_hi = p[1] & 0xe0;
    s_b2_lo = p[2] & 0x0f;
    s_b3 = p[3];
    s_have_clock = true;
    g.clock_s = s_clock_ref_s;
}

static void on_rx(const ev_t *e)
{
    hdr_t h;
    if (!parse_hdr(e->d, e->len, &h)) return;
    const uint8_t *p = e->d + h.payload;
    int pl = e->len - h.payload;
    if (h.type == 1 && h.span && !memcmp(h.span, PAN, 2) && h.smode == 2 && h.src[0] == 0 && h.src[1] == 0
        && pl >= 18 && p[11] == 0x08) {
        learn_clock(p + 13);
        g.stove_rssi = e->rssi;
    }
}

static int send(const uint8_t *f, int n, bool cca, bool *acked)
{
    s_txbuf[0] = n + 2;
    memcpy(s_txbuf + 1, f, n);
    if (esp_ieee802154_transmit(s_txbuf, cca) != ESP_OK) return -1;
    ev_t e;
    int64_t until = esp_timer_get_time() + 100000;
    while (esp_timer_get_time() < until) {
        if (xQueueReceive(s_q, &e, pdMS_TO_TICKS(5)) != pdTRUE) continue;
        if (e.type == EV_TXDONE) { if (acked) *acked = e.acked; return 0; }
        if (e.type == EV_TXFAIL) { if (acked) *acked = false; return e.err; }
        if (e.type == EV_RX) on_rx(&e);
    }
    return -2;
}

static int build_report(uint8_t *f, float tf)
{
    if (tf < 40) tf = 40;
    if (tf > 90) tf = 90;
    int c100 = (int)((tf - 32.0f) * 500.0f / 9.0f + 0.5f);   /* 0.01 C */
    int n = 0;
    f[n++] = 0x61; f[n++] = 0x88; f[n++] = s_mac_seq++;
    f[n++] = PAN[0]; f[n++] = PAN[1]; f[n++] = 0x00; f[n++] = 0x00;
    f[n++] = 0x81; f[n++] = 0x00;
    int p0 = n;
    const uint8_t hdr[] = {0x04, 0x02, PAN[0], PAN[1], 0x00, 0x00, PAN[0], PAN[1], 0x81, 0x00};
    memcpy(f + n, hdr, sizeof hdr); n += sizeof hdr;
    f[n++] = s_nwk_seq++;
    f[n++] = 0x03;
    f[n++] = c100 & 0xff; f[n++] = c100 >> 8;
    f[n++] = PAN[0]; f[n++] = PAN[1];
    f[n++] = 0x2e;
    if (s_have_clock) {
        int s = (s_clock_ref_s + (int)((esp_timer_get_time() - s_clock_ref_us) / 1000000)) % 86400;
        int h = s / 3600, m = (s / 60) % 60, sec = s % 60;
        f[n++] = 0x71;
        f[n++] = m | (sec & 3) << 6;
        f[n++] = h | s_b1_hi;
        f[n++] = (sec >> 2) << 4 | s_b2_lo;
        f[n++] = s_b3;
    } else {
        f[n++] = 0x09; f[n++] = 0x00; f[n++] = 0x00; f[n++] = 0x01; f[n++] = 0x0e;
    }
    f[n++] = 0x7c; f[n++] = 0x23;
    uint8_t sum = 0;
    for (int i = p0 + 11; i < n; i++) sum += f[i];
    f[n++] = sum;
    return n;
}

static void drain(int ms)
{
    ev_t e;
    int64_t until = esp_timer_get_time() + ms * 1000LL;
    while (esp_timer_get_time() < until)
        if (xQueueReceive(s_q, &e, pdMS_TO_TICKS(10)) == pdTRUE && e.type == EV_RX) on_rx(&e);
}

static void set_link(const char *s) { g.link = s; g.state_dirty = true; printf("{\"ev\":\"link\",\"state\":\"%s\",\"ch\":%d}\n", s, g.channel); }

/* ---------------------------------------------------------------- states */

static int scan(void)
{
    esp_ieee802154_set_promiscuous(true);
    set_link("searching");
    while (g.enabled) {
        for (int ch = 11; ch <= 26 && g.enabled; ch++) {
            esp_ieee802154_set_channel(ch);
            esp_ieee802154_receive();
            uint8_t f[19] = {0x03, 0xc8, s_mac_seq++, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
            memcpy(f + 9, EUI, 8);
            f[17] = 0x07; f[18] = ch;
            send(f, 19, true, NULL);
            int64_t until = esp_timer_get_time() + 40000;
            ev_t e;
            while (esp_timer_get_time() < until) {
                if (xQueueReceive(s_q, &e, pdMS_TO_TICKS(2)) != pdTRUE || e.type != EV_RX) continue;
                hdr_t h;
                if (parse_hdr(e.d, e.len, &h) && h.type == 0 && h.span && !memcmp(h.span, PAN, 2)) {
                    g.channel = ch;
                    g.stove_rssi = e.rssi;
                    return ch;
                }
            }
        }
        for (int i = 0; i < 180 && g.enabled; i++) vTaskDelay(pdMS_TO_TICKS(100));
    }
    return 0;
}

static bool associate(int ch)
{
    set_link("joining");
    esp_ieee802154_set_promiscuous(false);
    esp_ieee802154_set_panid(STOVE_PAN_ID);
    esp_ieee802154_set_extended_address(EUI);
    esp_ieee802154_set_short_address(0xfffe);
    esp_ieee802154_set_channel(ch);
    esp_ieee802154_receive();
    for (int attempt = 0; attempt < 3 && g.enabled; attempt++) {
        uint8_t f[20] = {0x63, 0xc8, s_mac_seq++, PAN[0], PAN[1], 0x00, 0x00};
        memcpy(f + 7, EUI, 8);
        f[15] = 0x01; f[16] = 0x00; f[17] = EUI[5]; f[18] = EUI[6]; f[19] = EUI[7];   /* top of own EUI-64 */
        bool acked = false;
        send(f, 20, true, &acked);
        int64_t until = esp_timer_get_time() + 1000000;
        ev_t e;
        while (esp_timer_get_time() < until) {
            if (xQueueReceive(s_q, &e, pdMS_TO_TICKS(5)) != pdTRUE || e.type != EV_RX) continue;
            hdr_t h;
            if (!parse_hdr(e.d, e.len, &h)) continue;
            const uint8_t *p = e.d + h.payload;
            if (h.type == 3 && h.dmode == 3 && !memcmp(h.dst, EUI, 8) && e.len - h.payload >= 4 && p[0] == 0x02) {
                uint16_t sa = p[1] | p[2] << 8;
                printf("{\"ev\":\"assoc_resp\",\"short\":\"0x%04x\",\"status\":%d}\n", sa, p[3]);
                if (p[3] != 0) return false;
                esp_ieee802154_set_short_address(sa);
                return true;
            }
            on_rx(&e);
        }
        vTaskDelay(pdMS_TO_TICKS(500));
    }
    return false;
}

static void report_loop(int ch)
{
    set_link("linked");
    bool hist[20] = {0};
    int hi = 0, nh = 0, fails = 0;
    int64_t next = esp_timer_get_time();
    while (g.enabled) {
        int64_t wait = next - WAKE_US - esp_timer_get_time();
        if (wait > 0) {                 /* asleep: nothing to hear, check g.enabled every 100 ms */
            vTaskDelay(pdMS_TO_TICKS(wait > 100000 ? 100 : (wait / 1000 + 1)));
            continue;
        }
        esp_ieee802154_receive();       /* wake up */
        drain((int)((next - esp_timer_get_time()) / 1000));
        next += REPORT_US;
        bool fb;
        float tf = bridge_effective_temp(&fb);
        uint8_t f[64];
        int n = build_report(f, tf);
        bool acked = false;
        int r = send(f, n, true, &acked);
        drain(LISTEN_MS);   /* the stove's clock broadcast follows within a few ms */
        esp_ieee802154_sleep();
        hist[hi] = acked; hi = (hi + 1) % 20; if (nh < 20) nh++;
        int a = 0;
        for (int i = 0; i < nh; i++) a += hist[i];
        g.acked = a; g.sent = nh;
        g.sent_f = tf; g.fallback = fb;
        g.reports_total++; if (acked) g.ack_total++;
        g.state_dirty = true;
        fails = acked ? 0 : fails + 1;
        printf("{\"ev\":\"report\",\"ch\":%d,\"temp_f\":%.2f,\"fallback\":%s,\"result\":%d,\"acked\":%s}\n",
               ch, tf, fb ? "true" : "false", r, acked ? "true" : "false");
        if (fails >= 4) { esp_ieee802154_receive(); return; }
    }
    esp_ieee802154_receive();
}

static void radio_task(void *arg)
{
#ifdef STOVE_IDS_PLACEHOLDER
    /* Never transmit with example addresses: they would impersonate nobody's sensor at best. */
    esp_ieee802154_set_promiscuous(true);
    set_link("unconfigured");
    printf("{\"ev\":\"error\",\"msg\":\"placeholder stove IDs: create main/stove_ids.h (see README), transmit disabled\"}\n");
    for (;;) drain(1000);
#endif
    for (;;) {
        if (!g.enabled || !g.accepted) {
            esp_ieee802154_set_promiscuous(true);   /* receive only, no auto-ACK */
            set_link(g.accepted ? "stopped" : "not accepted");
            while (!g.enabled || !g.accepted) drain(500);
        }
        int ch = scan();
        if (!ch) continue;
        if (!associate(ch)) continue;
        report_loop(ch);
    }
}

void radio_start(void)
{
    s_q = xQueueCreate(64, sizeof(ev_t));
    ESP_ERROR_CHECK(esp_ieee802154_enable());
    esp_ieee802154_set_promiscuous(true);
    esp_ieee802154_set_rx_when_idle(true);
    esp_ieee802154_set_txpower(TXPOWER_DBM);
    xTaskCreate(radio_task, "radio", 6144, NULL, 10, NULL);
}
