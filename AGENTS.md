# AGENTS.md
pelletlink: unofficial 802.15.4 room-sensor bridge, Harman pellet stoves→Home Assistant (MQTT). Not affiliated w/ Harman. Protocol+setup docs: README.md (authoritative; update it with any protocol change).

## Hard rules
- NO RF TX w/o explicit owner approval per session. Receive-only: tools/*, firmware/sniffer, `harmanrf sniff`. firmware/bridge TXes only if enabled+accepted+real IDs.
- Public repo: never commit real PAN/EUI-64/Sensor ID, LAN IPs/hostnames, SSIDs, emails, names, serials, captures. Placeholders only: PAN 0x3456, sensor EUI 0b:dd:54:ff:fe:12:34:56 (on air 56 34 12 fe ff 54 dd 0b), stove EUI ..:ab:cd:ef, broker 192.0.2.x. Recompute sum8 if example bytes change.
- Real IDs live only in firmware/bridge/main/stove_ids.h (gitignored); template stove_ids.example.h (STOVE_IDS_PLACEHOLDER ⇒ bridge refuses TX).
- Risk gate, don't weaken/bypass: harmanrf/acceptance.py (TERMS_VERSION, phrase "I ACCEPT", ~/.config/harmanrf/risk-acknowledged); firmware/require_acceptance.cmake (HARMANRF_TERMS_VERSION must equal TERMS_VERSION) fails configure w/o it; bridge_setup.py always re-prompts then sends `accept`; bridge NVS "accepted" gates TX. Never accept terms on user's behalf (tests: tmp HOME).
- Commits: no AI attribution/Co-Authored-By; descriptive msg. Author from repo config (GitHub noreply). Branch main. Ask before push/visibility changes.
- Naming: project=pelletlink; make-specific code keeps "harman" (harmanrf, harman_capture, harman_bridge, harman_stove/ MQTT) so other makes can be added beside it. Don't rename MQTT topics/HA ids (breaks live installs).
- README style: no "we"/"I"; Harman named only descriptively.

## Commands
- py tests: `uv run pytest` (testpaths=tests; 28 pass). CLI: `uv run harmanrf {decode HEX|sniff [--channel N]|analyze F.cs8|accept}`.
- fw: `. ~/esp/esp-idf-v6.1.1/export.sh; cd firmware/{bridge,sniffer}; idf.py set-target esp32c5; idf.py build` (needs acceptance file). Test-build w/o touching user ack: `HOME=<tmp w/ .config/harmanrf/risk-acknowledged containing terms_version=1> IDF_TOOLS_PATH=~/.espressif idf.py build`. Flash: `idf.py -p /dev/ttyACM0 flash` (user approval; TX-capable). OTA (fw>=1.5): `python3 tools/ota_push.py --mqtt mqtt://<broker>:1883 [--url http://<host>:8070/x.bin]` (user approval; same as flashing).
- Serial: /dev/ttyACM0 (USB-Serial/JTAG), JSON lines out, line cmds in.

## Protocol (short)
PHY 802.15.4 2.4GHz O-QPSK, ch11-26 (2405+5(ch-11)MHz), unencrypted; channel changes on every rejoin. Stove=coord 0x0000; sensor assigned 0x0081. PAN = panel "Sensor ID" (dec) = low 2B of sensor EUI-64.
Join: sensor beacon-req each ch ~34ms `03c8 seq ffff ffff ffff <EUI> 07 <ch>` (nonstd: src EUI + ch byte) → stove beacon → assoc-req `63c8 seq PAN 0000 <EUI> 01 00 <EUI[5:8]>` → assoc-resp `63cc seq PAN <sEUI> <stEUI> 02 8100 00 <stEUI[5:8]>`.
App payload: `04 02 | PAN dst | PAN src | nwkseq | type | body | sum8`, sum8=Σ(type..pre-sum)&0xFF.
type03 sensor→stove every 17.19s, ackreq: `T u16le 0.01°C | PAN | b16(?) | dflag | clk3 | yr | 7c 23 | sum`; unset clock `09 000001 0e`. type08 stove bcast 3-5ms after ACK: `dflag | clk3 | yr | sum`.
clk: min=b0&0x3f hr=b1&0x1f sec=(b2>>4)<<2|b0>>6; hypothesis day=dflag>>3 mon=b2&0xf yr=2000+(yr&0x7f), yr bit7=valid?. Setpoint never on air.
Bridge: scan→assoc (cloned EUI)→report loop echoing stove clock; 4 un-ACKed→rescan; fallback temp after hold_min w/o HA refresh; TX +20dBm.
Open Qs: README §4.

## Repo map
See REPO_MAP.md (file→purpose, MQTT topics, what's excluded). Update it when adding/moving files.
