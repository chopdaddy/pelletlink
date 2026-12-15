#pragma once
/*
 * Addresses of YOUR stove's network. Copy this file to stove_ids.h (which git
 * ignores) and fill in the values for your own sensor; README §5 explains how
 * to capture them with the receive-only sniffer.
 *
 * While these placeholders are in use the bridge never transmits.
 */
#define STOVE_IDS_PLACEHOLDER 1

/* PAN ID of the stove network (on air little-endian, e.g. 0x3456 -> 56 34). */
#define STOVE_PAN_ID 0x3456

/* The original sensor's EUI-64, written in on-air byte order (least significant
 * byte first): 0b:dd:54:ff:fe:12:34:56 -> {0x56, 0x34, 0x12, 0xfe, 0xff, 0x54, 0xdd, 0x0b}. */
#define SENSOR_EUI_ONAIR {0x56, 0x34, 0x12, 0xfe, 0xff, 0x54, 0xdd, 0x0b}
