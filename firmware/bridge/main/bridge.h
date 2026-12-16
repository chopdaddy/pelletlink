#pragma once
#include <stdbool.h>
#include <stdint.h>

#define FW_VERSION "1.5"

/* Shared state between the radio task, the network task and the serial console.
 * Written from several tasks; every field is a single word, read without locks. */
typedef struct {
    /* commands (from MQTT / serial) */
    volatile bool enabled;            /* transmit at all */
    volatile bool accepted;           /* owner accepted the risk/authorization terms (NVS) */
    volatile float set_f;             /* temperature HA asked us to report */
    volatile int64_t set_at_us;       /* when set_f last arrived (0 = never) */
    volatile float fallback_f;        /* reported when set_f is stale */
    volatile int hold_min;            /* how long set_f stays valid without a refresh */
    /* radio status (to MQTT) */
    volatile const char *link;        /* idle/searching/joining/linked/stopped */
    volatile int channel;
    volatile int stove_rssi;
    volatile float sent_f;            /* what the last report actually carried */
    volatile bool fallback;           /* last report used fallback_f */
    volatile int acked, sent;         /* over the last 20 reports */
    volatile int clock_s;             /* stove time of day, -1 unknown */
    volatile uint32_t reports_total, ack_total;
    volatile bool state_dirty;        /* ask the net task to publish */
} bridge_t;

extern bridge_t g;

float bridge_effective_temp(bool *is_fallback);
void radio_start(void);
void net_start(void);
void net_load_settings(void);
void net_save_settings(void);
void net_save_accepted(void);
void net_save_wifi(const char *ssid, const char *pass);
void net_save_uri(const char *uri);
bool net_hostname_valid(const char *name);
void net_save_hostname(const char *name);   /* "" = back to the default; applies at next restart */
const char *net_hostname(void);
void net_publish_ota(const char *msg);
void ota_start(const char *cmd);              /* "<http-url> <sha256-hex>" */
void ota_mark_valid_if_pending(void);
void ota_check_rollback(void);
const char *ota_running_slot(void);
