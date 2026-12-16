# pelletlink

**Unofficial wireless room-sensor bridge for Harman pellet stoves (IEEE 802.15.4 → Home Assistant). Not affiliated with Harman.**

> [!CAUTION]
> ## Disclaimer: read this before using anything in this repository
>
> **This is experimental, hobbyist, proof-of-concept code. It is NOT
> production-quality software.** It has been tested on exactly one stove, by
> one person, for a short time. It has known gaps and hard-coded values, and it
> has not been reviewed, certified or safety-tested by anyone.
>
> **It changes how your pellet stove works in a way the manufacturer never
> intended.** The bridge impersonates the stove's wireless room sensor. The
> stove decides when to heat, and how much, based on whatever temperature the
> bridge reports. A bug, a misconfiguration, a network failure, or a wrong
> value from Home Assistant or any other system can make the stove heat when
> it shouldn't, keep heating longer than intended, or stop heating when you
> need it.
>
> **By using any part of this project you accept that:**
>
> - **You use it entirely at your own risk.** The authors and contributors
>   accept no responsibility or liability for any damage, injury, death, fire,
>   carbon monoxide exposure, frozen pipes, property loss, or other harm
>   arising from its use or misuse. The software is provided "AS IS",
>   **without warranty of any kind**, as stated in the [MIT License](LICENSE),
>   which governs all use.
> - **It may void your stove's warranty** and may conflict with the
>   manufacturer's installation and operating instructions. It may also affect
>   your homeowner's insurance coverage. Check before you use it.
> - **You remain responsible for safe operation of your appliance.** Never
>   disable, bypass or modify the stove's built-in safety controls. Keep
>   working smoke and carbon monoxide detectors. Follow the manufacturer's
>   instructions and your local building and fire codes. Never leave the stove
>   unattended while testing.
> - **You are responsible for complying with radio regulations** in your
>   country, for example FCC Part 15 in the United States. Only transmit to
>   equipment you own.
> - **This is not professional advice.** Nothing here comes from a qualified
>   heating technician or electrician, or replaces one.
>
> This project is **independent and not affiliated with, endorsed by, or
> supported by Harman, Hearth & Home Technologies, Microchip, Espressif or
> Seeed Studio.** All trademarks belong to their owners and are used only to
> identify compatible products. The protocol was worked out by passively
> receiving the radio traffic of the author's own equipment, for
> interoperability. No manufacturer code is included.
>
> **If you do not accept these terms, do not use this project.**

Reverse-engineered radio protocol for the wireless room sensor of Harman pellet
stoves, plus an ESP32-C5 firmware that stands in for the sensor so the stove can
be driven from Home Assistant.

The bridge has replaced the sensor on the stove it was developed on: the stove
accepts its reports, ACKs them, and shows the temperature it sends on the panel.

### Tested hardware

This is the **only** combination it has been tested with:

| Component | Tested with |
|---|---|
| Stove | **Harman Accentra 52i TC** pellet insert (one unit) |
| Wireless room sensor (assembly) | **Harman part 3-20-777556 Rev D** (per the case label), the complete sensor as sold |
| Sensor circuit board | **3-20-777553 REV D**, marked "HARMAN TOUCH SENSOR". Its main microcontroller is covered by an inspection label and has not been identified |
| Sensor radio | Plug-on **Microchip MRF24J40MA REV 3** module with PCB antenna. Its label reads "Contains Tx Module", FCC ID **OA3MRF24J40MA**, IC **7693A-24J40MA**. These are Microchip's certifications for the module, so FCC filings do not cover Harman's protocol |
| Stove control-board firmware | Not recorded |
| Bridge board | **Seeed Studio XIAO ESP32-C5** (ESP32-C5HR8, chip rev. v1.2), ESP-IDF v6.1.1 |
| Receive tools | HackRF and the XIAO ESP32-C5 running `firmware/sniffer/` |

Other Harman models that use sensor assembly 3-20-777556 may well use the same protocol,
but nobody has confirmed that. If you try another model, check with the
receive-only tools first, and please report what you find.

Contents:

- [Tested hardware](#tested-hardware)
- [Quick start](#quick-start)

1. [Physical layer](#1-physical-layer)
2. [Transport layer (IEEE 802.15.4 MAC)](#2-transport-layer-ieee-802154-mac)
3. [Messaging protocol](#3-messaging-protocol)
4. [Open questions](#4-open-questions)
5. [Running the bridge on a Seeed XIAO ESP32-C5](#5-running-the-bridge-on-a-seeed-xiao-esp32-c5)
6. [Home Assistant](#6-home-assistant)
7. [Capture and analysis tools](#7-capture-and-analysis-tools)
8. [Repository layout](#8-repository-layout)

---

## Quick start

You need:

- a supported stove and sensor (see [Tested hardware](#tested-hardware));
- a Seeed XIAO ESP32-C5;
- ESP-IDF v6.1.1;
- Python 3.10+;
- an MQTT broker;
- Home Assistant with the MQTT integration.

Run the commands from the repository root. Details for each step are in
[§5](#5-running-the-bridge-on-a-seeed-xiao-esp32-c5).

1. Read the [disclaimer](#pelletlink), then accept the terms:
   `python3 tools/accept_risks.py`
2. Find your PAN ID: on the stove panel, open *Wireless Room Sensor* and
   convert "Sensor ID" from decimal to hex.
3. Capture your sensor's EUI-64 with the receive-only sniffer. Run
   `python3 tools/c5_sniff.py` with the original sensor in place, then pull
   and reinsert its batteries:

   ```sh
   . ~/esp/esp-idf-v6.1.1/export.sh
   (cd firmware/sniffer && idf.py set-target esp32c5 && idf.py -p /dev/ttyACM0 build flash)
   python3 tools/c5_sniff.py --channel 11 --all
   ```

4. Create your address file:

   ```sh
   cp firmware/bridge/main/stove_ids.example.h firmware/bridge/main/stove_ids.h
   ```

   In it, set `STOVE_PAN_ID` and `SENSOR_EUI_ONAIR`, and delete the
   `STOVE_IDS_PLACEHOLDER` line.
5. Build and flash the bridge:
   `(cd firmware/bridge && idf.py set-target esp32c5 && idf.py -p /dev/ttyACM0 build flash)`
6. Set up Wi-Fi and the broker. This asks you to accept the terms again:
   `python3 tools/bridge_setup.py --ssid "YourSSID" --mqtt mqtt://<broker>:1883`
7. In Home Assistant, the **Harman Stove Bridge** device appears through MQTT
   discovery. Feed it a temperature, either with the example package in
   `homeassistant/` or by publishing °F to `harman_stove/report_temp/set`.
8. Remove the original sensor's batteries and turn on **Transmit**. The
   console should show `link linked` and reports with `"acked":true`.

---

## 1. Physical layer

| | |
|---|---|
| Radio | Microchip **MRF24J40MA** module in the sensor |
| Standard | **IEEE 802.15.4-2003**, 2.4 GHz PHY |
| Modulation | O-QPSK with half-sine shaping, DSSS: 32-chip sequences, 2 Mchip/s, 250 kbit/s |
| Channels | 802.15.4 channels **11–26**, centre frequency 2405 + 5 × (ch − 11) MHz |
| Encryption | None |

It is **not** a sub-GHz OOK/FSK link. The `harmanrf/` toolkit still contains
sub-GHz analysis code from before the radio was identified.

**The channel is not fixed.** The stove picks a channel each time the sensor
joins. Channels 13, 25, 11, 12 and 25 again were observed across sensor
battery pulls and stove power cycles. Any receiver or bridge must scan.

**Signal levels.** A receiver in the next room saw both the stove and the sensor
at about −72 to −96 dBm. Channels 19–26 overlap busy 2.4 GHz Wi-Fi, which overloaded a HackRF at high
gain (see [§7](#7-capture-and-analysis-tools)).

Because it is plain 802.15.4, any 802.15.4 radio can receive it: an ESP32-C5/C6,
a CC2531/CC2652 sniffer, or an SDR. An SDR also needs an O-QPSK demodulator,
which `harmanrf/ieee802154.py` provides.

## 2. Transport layer (IEEE 802.15.4 MAC)

### Addressing

| | Short address | EUI-64 (as written) | PAN ID |
|---|---|---|---|
| Stove (coordinator) | `0x0000` | `0b:dd:50:ff:fe:XX:XX:XX` | `0xPPPP` |
| Sensor | `0x0081` (assigned) | `0b:dd:54:ff:fe:XX:XX:XX` | `0xPPPP` |

**Every address and frame in this README uses placeholders** for the parts
that identify a particular unit. The unit-specific low three bytes of each
EUI-64 are replaced with `12:34:56` (sensor) and `ab:cd:ef` (stove), and the
PAN with `0x3456`. Checksums in the examples are recalculated to match. The
prefixes `0b:dd:54` (sensor) and `0b:dd:50` (stove) and the `ff:fe` filler
are as observed. They look like a product-type prefix, but only one pair of
devices has been seen.

Fields go on air little-endian, so the example sensor EUI
`0b:dd:54:ff:fe:12:34:56` appears in frames as `56 34 12 fe ff 54 dd 0b`.

**The PAN ID is the bound sensor's ID.** The stove's control panel has a
*Wireless Room Sensor* screen showing "Sensor ID = *n*", along with *Enable
Communication* and *Select Sensor* buttons. On the unit studied:

- that number, in decimal, equalled the PAN ID;
- the PAN ID equalled the **low two bytes of the sensor's EUI-64**.

In placeholder terms: "Sensor ID = 13398" = PAN `0x3456` = sensor EUI-64
ending in `34:56`. So the stove names its network after the sensor it is bound
to, and you can read your PAN ID from that screen. This has been confirmed on
one unit only.

### Frame types seen

All frames use frame version 0 (2003), with the FCS (CRC-16/KERMIT) appended as
in the standard. Byte strings below are the PSDU without the FCS.

| Frame | Frame control | Notes |
|---|---|---|
| Sensor report | `61 88` | Data, ACK requested, PAN compression, short → short (`0x0081` → `0x0000`) |
| Stove broadcast | `41 88` | Data, no ACK, short → broadcast `0xFFFF` |
| ACK | `02 00` | Standard immediate ACK |
| Beacon request | `03 c8` | Command, see below (non-standard) |
| Beacon | `00 80` | Stove's answer to a beacon request |
| Association request | `63 c8` | Command `0x01` |
| Association response | `63 cc` | Command `0x02`, long → long |

### Joining

On power-up, or after it loses the stove, the sensor joins with something
close to standard 802.15.4 association:

1. **Active scan.** The sensor sends a beacon request on every channel from
   11 to 26, about 34 ms apart:

   ```
   03 c8 <seq> ff ff ff ff ff ff <sensor EUI-64> 07 <channel>
   ```

   This is **not** a standard beacon request. A standard one has no source
   address. This one carries the sensor's EUI-64 with source PAN `0xFFFF`, and
   appends one extra byte after the `0x07` command: the channel number it was
   sent on.

2. **Beacon.** The stove answers with a beacon on the channel it has chosen.
   The stove sends nothing at all until a sensor finds it.

3. **Association request,** sent to the coordinator (`0x0000`) from the
   sensor's EUI-64:

   ```
   63 c8 <seq> 56 34 00 00 <sensor EUI-64> 01 00 54 dd 0b
   ```

   `01` is the command and `00` the capability byte. The capability is 0x00:
   reduced-function device, receiver off when idle, and no address requested,
   yet the stove assigns one anyway. The three trailing bytes are
   non-standard. They equal the top three bytes of the sensor's EUI-64
   (`…54 dd 0b`).

4. **Association response,** sent immediately. The sensor does not have to
   poll with a Data Request first:

   ```
   63 cc <seq> 56 34 <sensor EUI-64> <stove EUI-64> 02 81 00 00 50 dd 0b
   ```

   This assigns short address `0x0081` with status `00` (success). Again three
   extra bytes follow: the top of the **stove's** EUI-64 (`…50 dd 0b`).

When a re-joining sensor finds the stove on a different channel, that is
normal. A bridge has to scan with beacon requests and re-associate whenever its
reports stop being ACKed.

### Steady state

- The sensor sends a report **every 17.19 s** with ACK requested. The stove
  ACKs it.
- About **3–5 ms later** the stove broadcasts its clock to `0xFFFF`. It
  sometimes repeats this broadcast.
- While the sensor is silent, the stove sends nothing.

## 3. Messaging protocol

Every data frame, in either direction, carries the same application header in
the MAC payload:

```
04 02 | <PAN> <dst short> | <PAN> <src short> | nwk-seq | type | body … | sum8
```

- `04 02`: constant. Its meaning is unknown, possibly a protocol ID and version.
- Addresses repeat the MAC addresses, each preceded by the PAN.
- `nwk-seq`: a per-sender counter that increments by one per message. It is
  separate from the MAC sequence number.
- **`sum8`** = (sum of the bytes from `type` up to, but not including, the
  checksum) & 0xFF. It matched on every captured frame.

### Type `03`: sensor report (sensor → stove)

| Offset after `type` | Bytes | Meaning |
|---|---|---|
| 0 | 2 | **Room temperature**, uint16 little-endian, units of **0.01 °C** |
| 2 | 2 | The PAN again (`56 34` in the examples) |
| 4 | 1 | Unknown, about `0x29`–`0x31` (41–49). Battery level? |
| 5 | 1 | Date/flags byte (see the clock section below). `0x71` once the clock is synced, `0x09` before |
| 6 | 3 | Clock, copied from the stove |
| 9 | 1 | Year/flag byte, copied from the stove (`0x9a`) |
| 10 | 2 | `7c 23`: constant, unknown |
| 12 | 1 | sum8 |

Example from the real sensor. The full PSDU minus FCS is:

```
61 88 a1 56 34 00 00 81 00                  MAC header
04 02 56 34 00 00 56 34 81 00 7b            app header, nwk-seq 0x7b
03 9d 09 56 34 2f 71 f1 14 8c 9a 7c 23 9d   type 03, …, sum 0x9d
```

Reading the body:

- `0x099d` = 2461 → **24.61 °C** (76.3 °F).
- Clock `f1 14 8c` → **20:49:35**.

### Type `08`: stove broadcast (stove → all)

| Offset after `type` | Bytes | Meaning |
|---|---|---|
| 0 | 1 | Date/flags byte (`0x70`) |
| 1 | 3 | Clock |
| 4 | 1 | Year/flag byte (`0x9a`) |
| 5 | 1 | sum8 |

Example: `41 88 7b 56 34 ff ff 00 00 | 04 02 56 34 ff ff 56 34 00 00 e0 | 08 70 b8 16 6c 9a 4c`.
The clock here reads 22:56:26.

The stove is the time master and the sensor copies the stove's clock into its
reports. The broadcast holds nothing else; in particular, **the setpoint is not
on the air.** Changing the setpoint on the stove panel from 75 to 74 changed
nothing in either frame. The stove keeps the setpoint itself and only needs the
room temperature.

### Clock and date encoding

With `b0 b1 b2` the three clock bytes:

```
minute = b0 & 0x3f
second = ((b2 >> 4) << 2) | (b0 >> 6)
hour   = b1 & 0x1f
```

The surrounding bytes very likely carry the date. This decoding fits every
frame, but only one real date (2026-12-14) has been observed:

```
day   = (date/flags byte) >> 3        0x70 → 14, 0x71 → 14, 0x09 → 1
month = b2 & 0x0f                     0xc → 12
year  = (year/flag byte) & 0x7f       0x9a → 26, 0x0e → 14
```

Before the sensor has heard the stove, its report carries `09 | 00 00 01 | 0e`.
Under this decoding that is **2014-01-01 00:00:00** with the top bit of the
year byte clear. The top bit (`0x80`) may be a "clock valid" flag. The low
three bits of the date/flags byte are 0 from the stove and 1 from the sensor.
That could be a device-type flag rather than a weekday.

### Minimum viable sensor

The bridge firmware does exactly this and the stove accepts it:

1. Scan with the beacon request above until a beacon from your PAN answers.
2. Associate with your sensor's EUI-64 and get `0x0081`.
3. Every 17.19 s, send a type `03` report with the temperature. Once a stove
   broadcast has been heard, echo its clock, running it forward locally;
   before that, send the unset value.
4. After four un-ACKed reports in a row, go back to step 1.

The stove ACKed 22 of 22 reports in the first test. Its panel followed the
reported value (70 °F, then 74 °F) within one report.

## 4. Open questions

Contributions welcome. A capture from a second stove would answer several of
these at once.

- **Does the Sensor ID = PAN = low EUI bytes relationship hold on other
  units?** It held on the one unit studied ([§2](#addressing)).
- **Is the stove bound to one sensor EUI, and how does pairing work?** The
  bridge reuses the original sensor's EUI-64. The stove's *Wireless Room
  Sensor* screen has *Enable Communication* and *Select Sensor* buttons, and
  *Select Sensor* appears to bind a new sensor. That suggests the stove is bound to one
  sensor at a time, and binding a new one replaces the old binding. No
  binding exchange has been captured yet, so it is unknown what it sends, or
  whether the bridge could bind under its own EUI-64 instead of copying the
  original sensor's.
- **The unknown byte at offset 4** of the sensor report (41–49). Battery
  voltage, signal quality and firmware version are all candidates. The bridge
  sends `0x2e` and the stove does not seem to care.
- **The `7c 23` constant** in the sensor report, and the `04 02` application
  header.
- **The date decoding** in [§3](#clock-and-date-encoding). It needs captures
  on other dates, including another month and year. The meaning of the low
  bits of the date/flags byte is also unknown.
- **The beacon payload.** The stove's beacon has never been captured with a
  valid FCS, so its superframe spec and payload are unknown. The bridge only
  checks the source PAN.
- **Why the extra bytes** after the standard command frames: the channel byte
  in the beacon request and the EUI tails in association.
- **Stove behaviour when reports stop.** How long does the stove take before it
  flags a lost sensor or falls back to its own probe, and what does it show on
  the panel?
- **Low-battery and other alarms.** Only type `03` and type `08` messages have
  been observed.

## 5. Running the bridge on a Seeed XIAO ESP32-C5

### 0. Accept the risks first

Every step below asks you to accept the project's risk and authorization
terms first. Doing so confirms:

- that you have read the [disclaimer](#pelletlink);
- that you use this at your own risk;
- that you will only use it on equipment you **own or are authorized to use
  it with**.

Run this once from the repository root:

```sh
python3 tools/accept_risks.py      # or: uv run harmanrf accept
```

It shows the terms and records your acceptance only if you type `I ACCEPT`.
The record goes to `~/.config/harmanrf/risk-acknowledged`, and you will be
asked again if the terms change. Until then:

- **the firmware builds stop with an error**, so nothing can be flashed;
- **the receive tools exit** (`c5_sniff.py`, `harman_capture.py`,
  `harmanrf sniff`), offering the prompt if run in a terminal;
- **`bridge_setup.py` asks you to type it again every time**, because it
  prepares a board that can transmit. Only then does it send an `accept`
  command to the board. The bridge firmware stores that in flash and **never
  transmits until it has received it**, whatever the Transmit switch says.

The firmware in `firmware/bridge/` replaces the sensor. It:

- talks to the stove over 802.15.4. While linked, its 802.15.4 receiver sleeps
  between reports, as a battery sensor would, waking 30 ms before each report
  and listening 50 ms after it for the stove's ACK and clock broadcast;
- connects to Wi-Fi, preferring 5 GHz so Wi-Fi stays off the 2.4 GHz band the
  stove uses, and falling back to 2.4 GHz after 40 s. The C5 shares one 2.4 GHz
  front end between Wi-Fi and 802.15.4; sleeping between reports is what keeps
  2.4 GHz Wi-Fi and MQTT usable while the stove link is up;
- logs a boot scan of the configured SSID (channel, band, signal for each
  access point) and the reason code for every Wi-Fi disconnect, so a 2.4 GHz
  fallback can be explained;
- connects to an MQTT broker and announces itself to Home Assistant with MQTT
  discovery. If MQTT stays down for 3 minutes it restarts the MQTT client, and
  every third time also reconnects Wi-Fi.

It has been tested only on the **Seeed Studio XIAO ESP32-C5**
(ESP32-C5HR8, chip revision v1.2) with **ESP-IDF v6.1.1**. The ESP32-C6 has the
same 802.15.4 radio but only 2.4 GHz Wi-Fi. It should work after removing the
`esp_wifi_set_band_mode()` calls in `net.c`, but that is untested.

### Safety behaviour

- **It boots with transmit OFF.** It transmits only after the Home Assistant
  *Transmit* switch, or the console command `on`, enables it. Because that
  switch is retained in MQTT, once it is on the bridge resumes transmitting
  after a reboot.
- **Remove the batteries from the original sensor** before turning the bridge
  on. Otherwise two devices answer with the same address.
- **If Home Assistant stops refreshing** the temperature for *hold time*
  minutes (default 30), the bridge reports the *fallback temperature* instead
  (default 80 °F). The fallback and hold time are stored in flash, so they hold
  even if MQTT is down at boot.
- It transmits at **+20 dBm**, the chip's maximum for 802.15.4 (`TXPOWER_DBM`
  in `radio.c`).

### 1. Find your own sensor's addresses

The bridge needs your own stove network's PAN ID and your sensor's EUI-64.

**PAN ID:** open the *Wireless Room Sensor* screen on the stove's control
panel and convert "Sensor ID" from decimal to hex. For example, 13398 is
`0x3456`.

**EUI-64:** this has to be captured with the receive-only sniffer firmware.
Its last two bytes should match the PAN ID, which is a useful cross-check.
Building the sniffer requires the acceptance from step 0, and so does
`c5_sniff.py`:

```sh
cd firmware/sniffer
idf.py set-target esp32c5
idf.py -p /dev/ttyACM0 build flash
cd ../..
python3 tools/c5_sniff.py --channel 11 --all
```

Then pull the batteries from the sensor and put them back. Beacon requests
go out on every channel, so channel 11 catches one:

```
03 c8 .. ff ff ff ff ff ff <EUI-64> 07 0b
```

The association request and response follow on the stove's channel; lock
there with `--channel N` to see them. The PAN ID is also the 2 bytes after
the sequence number in the association request, least significant byte first.

Once you have created `stove_ids.h` (next step), rebuild the sniffer. It
then auto-hunts for your PAN instead of the placeholder.

### 2. Set your addresses in the bridge

Your unit's addresses go in one file that git ignores, so they never end up
in a commit:

```sh
cp firmware/bridge/main/stove_ids.example.h firmware/bridge/main/stove_ids.h
```

Edit `stove_ids.h`:

- set `STOVE_PAN_ID` to your PAN;
- set `SENSOR_EUI_ONAIR` to your sensor's EUI-64 in on-air byte order, least
  significant byte first, exactly as it appears in the beacon request;
- delete the `STOVE_IDS_PLACEHOLDER` line.

The bridge derives everything else from these two values. That includes the
PAN copies in the application header and report body, and the EUI tail in
the association request.

**While the placeholders are in use, the bridge refuses to transmit.** It
reports link state `unconfigured` and prints an error at boot. The build
prints a note when `stove_ids.h` is missing.

If your stove assigns a short address other than `0x0081`, change the two
hard-coded `0x81, 0x00` in `build_report()` in `radio.c` too. The bridge prints
the assigned address as `assoc_resp` on the console.

### 3. Install ESP-IDF v6.1.1

Follow Espressif's
[Linux/macOS setup guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32c5/get-started/linux-macos-setup.html).
In short:

```sh
mkdir -p ~/esp && cd ~/esp
git clone -b v6.1.1 --recursive https://github.com/espressif/esp-idf.git esp-idf-v6.1.1
cd esp-idf-v6.1.1 && ./install.sh esp32c5
. ~/esp/esp-idf-v6.1.1/export.sh     # in every new shell
```

On Linux, add yourself to the serial group (`dialout` on Fedora/Debian), then
log out and back in, so you can open `/dev/ttyACM0`.

### 4. Build and flash

Connect the XIAO by USB-C. It appears as `/dev/ttyACM0` (USB Serial/JTAG).

```sh
cd firmware/bridge
idf.py set-target esp32c5
idf.py -p /dev/ttyACM0 build flash monitor     # Ctrl+] leaves the monitor
```

The first build downloads the `espressif/mqtt` component. The board prints JSON
lines, starting with

```json
{"ev":"boot","fw":"harman_bridge 1.5","slot":"ota_0","host":"pelletlink","fallback_f":80.0,"hold_min":30,"accepted":false}
{"ev":"error","msg":"terms not accepted on this board: run tools/bridge_setup.py; transmit disabled"}
{"ev":"wifi","state":"not configured","hint":"run tools/bridge_setup.py"}
```

If flashing fails, hold **BOOT**, tap **RESET**, release **BOOT**, and retry.

### 5. Give it Wi-Fi and the MQTT broker

Close `idf.py monitor` first, because only one program can hold the port. Then
run:

```sh
python3 tools/bridge_setup.py --port /dev/ttyACM0 --ssid "YourSSID" --mqtt mqtt://192.0.2.10:1883
```

It first shows the risk and authorization terms and asks you to type
`I ACCEPT` again. Then it sends `accept` to the board, which records it in
flash. Next it asks for the Wi-Fi password without echoing it and stores it
only in the board's flash. The broker URI is required: there is no built-in
default, and the bridge does not connect to MQTT until one is set. The board
restarts and the script waits until it reports `mqtt connected`. The broker must allow the bridge's connection: this firmware
does not do MQTT authentication or TLS.

The bridge announces itself on the network as `pelletlink`, so it shows up
under that name in your router's client list. To use another name, add
`--hostname <name>` (letters, digits and hyphens, up to 32 characters), or
use the `host` console command below.

### 6. Console commands

Over the same USB serial port, one command per line:

| Command | Effect |
|---|---|
| `accept` | Record that the owner accepted the terms (saved; `bridge_setup.py` sends it after you type `I ACCEPT`). Required before any transmission |
| `on` / `x` | Start / stop transmitting |
| `t71.5` | Report 71.5 °F (local test, counts as a fresh value) |
| `fb65` | Fallback temperature 65 °F (40–90, saved) |
| `hold45` | Hold time 45 min (5–240, saved) |
| `wifi<TAB>ssid<TAB>pass` | Store Wi-Fi and restart (what `bridge_setup.py` sends) |
| `mqtt<TAB>uri` | Store the broker URI and restart |
| `host<TAB>name` | Store the network hostname (default `pelletlink`; empty restores the default). Applies after a restart |
| `restart` | Restart the board |

### 7. First transmission

1. Remove the batteries from the original sensor.
2. Turn on the *Transmit* switch in Home Assistant, or type `on` in the
   console.
3. Watch the console. You should see these events in order:
   - `link searching`
   - `link joining`
   - `assoc_resp` with `status 0`
   - `link linked`
   - `report` events every 17 s with `"acked":true`
4. The stove panel shows the reported temperature within about 20 s.

### 8. Firmware updates over the network (OTA)

From firmware 1.5 the bridge can be updated over Wi-Fi, so it doesn't have to
come back to a computer. 1.5 changes the flash layout to two firmware slots
(`firmware/bridge/partitions.csv`), so **the first 1.5 install must be over USB**
(`idf.py -p /dev/ttyACM0 flash`). Settings, Wi-Fi, MQTT and the acceptance are
kept: the settings partition doesn't move.

After that, build as usual and run:

```sh
python3 tools/ota_push.py --mqtt mqtt://192.0.2.10:1883
```

It serves `build/harman_bridge.bin` from your computer over HTTP, publishes
`"<url> <sha256>"` to `harman_stove/ota/set`, and prints the bridge's progress
from `harman_stove/ota`. The bridge downloads into the spare slot, retrying
stalls and up to 3 whole attempts, and installs the image only if its SHA-256
matches. It then restarts into it.

**Rollback:** the new firmware counts as good only once it has reconnected to
MQTT, and the tool waits for that (`new firmware confirmed`). If it crashes
first, or isn't on MQTT within 5 minutes, the bootloader goes back to the
previous firmware on its own.

**If the bridge can't reach your computer** (`cannot connect to URL`), your
Wi-Fi probably isolates wireless clients from each other. Copy the `.bin` to a
machine the bridge can reach, such as the MQTT broker host, serve it there with
`python3 -m http.server 8070`, and add
`--url http://<that-host>:8070/harman_bridge.bin`. The SHA-256 is still taken
from your local build, so the files must be identical.

**Security:** the update command is accepted from anyone who can publish to
your MQTT broker, and the firmware doesn't require authentication or TLS. The
SHA-256 check protects against corrupted downloads, not against someone on
your network deliberately pushing their own image with its own hash. Keep the
broker on a trusted network, or add broker authentication and ACLs. Retained
update commands are ignored.

## 6. Home Assistant

The bridge announces a device, **Harman Stove Bridge**, through MQTT discovery,
with these entities:

| Entity | Type | MQTT command topic |
|---|---|---|
| Reported temperature | number, °F | `harman_stove/report_temp/set` |
| Fallback temperature | number, °F (config) | `harman_stove/fallback_f/set` |
| Hold time | number, min (config) | `harman_stove/hold_min/set` |
| Transmit | switch | `harman_stove/enable/set` |
| Temperature sent, Link, Fallback active | sensors | — |
| Channel, Stove signal, ACK rate, Stove clock, Hostname, Wi-Fi signal, Wi-Fi channel | diagnostic sensors | — |

State is published as JSON on `harman_stove/state`. Availability uses
`harman_stove/status` (`online`, or `offline` via the last will).

Whatever publishes a number to `harman_stove/report_temp/set` drives the stove.
`homeassistant/harman_stove_package.yaml` is an example Home Assistant package.
It averages several room temperature sensors and sends the mean every 5
minutes and on every change. Replace the entity IDs with your own, then
include it under `homeassistant: packages:`. The automation must refresh the
value more often than the hold time, or the bridge switches to the fallback.

The package also adds an **Online** connectivity sensor on the bridge device
(`binary_sensor.harman_stove_bridge_online`). It reads `harman_stove/status`
directly, so it shows Disconnected, rather than going unavailable like the
bridge's own entities, when the bridge drops off Wi-Fi or MQTT. Use it for
notifications.

The package also adds an override: a **Stove temperature override** switch and a
**Stove override temperature** number (40–90 °F, default 75). While the switch is on, the
automation sends the override value instead of the average, refreshing it the
same way. The stove still heats to its own setpoint, so an override below the
setpoint makes it heat and one above makes it idle. Turn the switch off to go
back to the average. An override that is left on stays on, including across
restarts, until it is turned off. The override temperature returns to 75 °F
whenever Home Assistant restarts; change `initial:` in the package to use a
different default.

## 7. Capture and analysis tools

You don't need these to run the bridge. They are how the protocol was found.

- **`tools/harman_capture.py`**: a standalone, receive-only HackRF capture app.
  - It hunts all 16 channels, locks on the stove network, decodes reports
    live, and saves frames, events and raw IQ snippets to a zip.
  - Gain is reduced automatically per channel group when Wi-Fi saturates the
    ADC.
  - It falls back to a lighter hunting mode on slow CPUs.
  - Needs `hackrf_transfer` and Python with numpy.
  - Usage is in [`tools/README.md`](tools/README.md); `--pan` sets your PAN.
- **`firmware/sniffer/` + `tools/c5_sniff.py`**: a receive-only ESP32-C5/C6
  sniffer. It runs in promiscuous mode with auto-ACK disabled, so it never
  transmits. The C5 prints frames as JSON and the script decodes them with the
  same decoder as the HackRF tool. Much more sensitive and convenient than the
  HackRF for this signal.
- **`harmanrf` command** (`uv run harmanrf …`, or `pip install .` and then
  `harmanrf …`). Every command is receive-only or offline:
  - `harmanrf decode <hex>` decodes an 802.15.4 frame and the Harman payload;
  - `harmanrf sniff [--channel N]` is a live HackRF sniffer;
  - `harmanrf analyze <file.cs8>` analyses a recording offline;
  - `harmanrf accept` accepts the terms.
- **`harmanrf/`**: a Python library. `harman.py` decodes the application
  payload; `ieee802154.py` is an O-QPSK modulator/demodulator and MAC parser;
  `sniff.py` is a live HackRF sniffer; `acceptance.py` handles the risk
  acknowledgement.
  The other modules are a generic sub-GHz OOK/FSK and checksum-search toolkit
  from before the radio was identified.

Tests (synthetic decode, hunt plan, gain control, clock and payload decoding, acceptance):

```sh
uv run pytest
```

## 8. Repository layout

```
firmware/bridge/       ESP-IDF sensor emulator + Wi-Fi/MQTT bridge (the application)
firmware/sniffer/      ESP-IDF receive-only 802.15.4 sniffer
tools/                 HackRF capture app, C5 sniffer viewer, bridge setup, OTA push, accept_risks.py
homeassistant/         Example Home Assistant package
harmanrf/              Python RF analysis library
tests/                 pytest suite
AGENTS.md              Compact rules, commands and protocol summary for coding agents
REPO_MAP.md            File-by-file map of the repository (for agents)
```

Nothing in this repository transmits unless you explicitly enable it. The
HackRF tools and the sniffer firmware are receive-only. The bridge transmits
only while its Transmit switch is on.

## License

[MIT](LICENSE)
