# REPO_MAP.md
File→purpose map for agents. Rules/commands/protocol: AGENTS.md. Keep in sync when files are added/moved.

- README.md: disclaimer, tested HW, quick start, §1 PHY, §2 MAC/join, §3 messages, §4 open Qs, §5 bridge setup, §6 HA, §7 tools, §8 layout.
- AGENTS.md: agent rules, commands, protocol. REPO_MAP.md: this. LICENSE: MIT. .gitignore: captures, builds, stove_ids.h, secrets.
- pyproject.toml/uv.lock: dist "pelletlink", pkg harmanrf, script harmanrf→harmanrf.cli:main.
- harmanrf/acceptance.py: risk gate (stdlib only; tools load by path).
- harmanrf/cli.py: harmanrf CLI. harmanrf/harman.py: Harman payload decode (decode_payload, clock, date).
- harmanrf/ieee802154.py: O-QPSK mod/demod, FCS, parse_mac. harmanrf/sniff.py: live HackRF sniffer (BlockDecoder, run).
- harmanrf/hackrf.py: hackrf_transfer wrappers (info/record/scan; RX only). harmanrf/{dsp,decode,analyze,correlate,checksums,protocol,iq}.py: legacy sub-GHz OOK/FSK + checksum-search toolkit.
- tools/harman_capture.py: standalone RX-only HackRF capture (hunt/lock, auto-gain, zip out); needs --pan or --channel; own copy of payload decode (sensor_reading). tools/README.md: its manual.
- tools/c5_sniff.py: reads sniffer JSON over serial, decodes via harman_capture. tools/bridge_setup.py: wifi/mqtt/hostname/accept to bridge over serial. tools/accept_risks.py: accept terms. tools/ota_push.py: OTA update over MQTT+HTTP (stdlib MQTT client; --url to serve elsewhere).
- firmware/require_acceptance.cmake: configure-time gate (included by both projects).
- firmware/sniffer/main/main.c: RX-only promiscuous sniffer, auto-ACK off, hunts PAN from stove_ids(.example).h; cmds c<N>, h.
- firmware/bridge/partitions.csv: nvs@0x9000 (unchanged), otadata, phy, ota_0/ota_1 1.875 MB; sdkconfig.defaults enables rollback.
- firmware/bridge/main/: main.c (console: accept,on,x,t<F>,fb<F>,hold<min>,wifi\t..,mqtt\t..,host\t..,restart; bridge_effective_temp), radio.c (802.15.4 scan/assoc/report, TX gates; RX sleeps between reports when linked), net.c (WiFi boot scan + disconnect reasons, 5G-pref→AUTO@40s, MQTT watchdog 3 min, DHCP hostname from NVS "host" else CONFIG_LWIP_LOCAL_HOSTNAME=pelletlink, MQTT+HA discovery, NVS settings), ota.c (MQTT harman_stove/ota/set "<url> <sha256>" → download to spare slot, 3 attempts, SHA-256 check, rollback unless MQTT within 5 min; progress on harman_stove/ota), bridge.h (shared state g, FW_VERSION), stove_ids.example.h, idf_component.yml (espressif/mqtt).
- firmware/*/sdkconfig.defaults: esp32c5, IEEE802154, coex, USB-JTAG console. dependencies.lock committed.
- homeassistant/harman_stove_package.yaml: example avg-temp sensor + Online connectivity binary_sensor (harman_stove/status) + override (input_boolean.harman_stove_override, input_number.harman_stove_override_temperature) + automation → harman_stove/report_temp/set (example entity ids).
- tests/: test_capture_tool (decode/hunt/gain/clock), test_cli_acceptance (payload, CLI, gate), test_ieee802154, test_roundtrip/test_correlate (legacy toolkit).
- .github/ISSUE_TEMPLATE/: issue forms: hardware_report.yml (other stoves/sensors, label hardware-report), bug_report.yml; blank issues off. Both demand placeholder IDs.
- MQTT: harman_stove/{report_temp,fallback_f,hold_min,enable}/set, /state (JSON), /status (LWT); discovery homeassistant/<comp>/harman_stove/*.
- Not in repo: captures/ (real IDs), build/, managed_components/, sdkconfig.
