# harman_capture.py — HackRF capture tool (receive only)

Two files, no install beyond numpy. It **never transmits** (it only runs `hackrf_transfer -r`).

## 1. Set up the computer (once)

**HackRF tools**
- Fedora: `sudo dnf install hackrf hackrf-firmware`
- Debian/Ubuntu/Raspberry Pi OS: `sudo apt install hackrf`
- macOS: `brew install hackrf`
- Windows: install the HackRF tools so that `hackrf_transfer` is on PATH (e.g. the
  PothosSDR bundle). Windows is untested; Linux is preferred.

Plug in the HackRF and run `hackrf_info`. If its firmware version is much older than the
tools version, update it (on Fedora: `hackrf_spiflash -w /usr/share/hackrf/firmware-bin/hackrf_one_usb.bin`,
then unplug/replug).

**Python 3.10+ with numpy**, either:
- `uv run harman_capture.py` (uv installs numpy automatically), or
- `python3 -m pip install numpy` then `python3 harman_capture.py`

Copy `harman_capture.py` **and `harmanrf/acceptance.py`** into the same folder on the computer
(USB stick, scp, etc.). The first run shows the project's risk and authorization terms and
continues only if you type `I ACCEPT`. That confirms you have read the disclaimer in the main
README and will only receive from equipment you own or are authorized to use it with.

## 2. Place it

Walls weaken 2.4 GHz signals. Put the HackRF
**in the same room as the room sensor, ideally with a clear line (doorway) to the stove too**.
The stock antenna fully extended, pointing up.

## 3. Run

    python3 harman_capture.py --pan 0x1234      # your stove network's PAN ID

It hunts all 16 channels for the stove network, then locks on and prints each
sensor report, e.g.

**Don't know your PAN yet?** Run `python3 harman_capture.py --channel 11`, which logs every
frame on that channel, then pull the sensor batteries for a few seconds and put them back. The
sensor's beacon requests (sent on every channel) and, if the stove happens to be on channel 11,
the association exchange show up in `frames.jsonl`. The main README (§5, step 1) explains how
to read the PAN and sensor EUI-64 out of them.

    20:41:07.512 ch25  -52.3dB FCS-ok  data 0x0081->0x0000 seq=131  temp 72.00F (22.22C) sum=ok

Every 15 s it prints a status line (also saved in the log):

    .. 20:41:15 ch[25] | logged 12, stove 9 | gain 32/18 | ADC peak 64/127, clipped 0.00% | cpu 35% | dropped 0%

- **Gain is automatic per group of channels**: if more than 0.2% of samples clip (strong Wi-Fi
  on the upper channels), it lowers the gain for those channels only and retries, and prints
  `clipping on ch[...]: lowering gain`. The lower channels keep full sensitivity.
  `--lna/--vga` set the starting gain; `--no-auto-gain` disables this.
- If nothing is heard for a few minutes, try a higher start gain (`--vga 32`) or move it closer.
- **cpu / dropped**: on a slow laptop it skips data rather than stalling, and reports how much.
  If `dropped` stays above ~10%, close other programs, or use `--channel N` once the channel is known
  (a single channel needs far less CPU than hunting).

At start it benchmarks the CPU and picks the hunting mode (4 channels at 20 Msps, or 2 channels
at 10 Msps on slower machines). If no HackRF is connected it says so and exits.

**Type notes** at any time and press Enter. They are timestamped into the log, e.g.
`holding sensor in hand`, `sensor back on wall`, `stove panel shows 74`.

Stop with **Ctrl+C**. It writes `captures/session_YYYYMMDD_HHMMSS.zip`.

**Keep capture zips private.** They contain your stove's and sensor's network addresses
and raw radio traffic. Before sharing a capture in an issue, replace the addresses with
placeholders, as the main README does.

## 4. Suggested capture session

1. ~10 minutes untouched (sensor in its normal spot).
2. Note `warming start`, hold the sensor in your hand ~3 minutes, note `warming end`.
3. Put it back, let it cool ~5 minutes.
4. Optional but valuable: note what the **stove panel** shows (room temp / setpoint / mode),
   and any change you make on the stove panel (e.g. `setpoint 70 -> 74`).
5. Optional: pull the sensor batteries for 1 minute (note it), then reinsert (note it).
   That shows how the sensor rejoins the stove.

## Options

    --channel N        skip hunting, stay on channel N (11-26)
    --minutes N        stop automatically after N minutes
    --lna / --vga      gains (default 32 / 24)
    --all-frames       also log other networks' frames (bigger files)
    --no-snippets      don't save raw IQ snippets (much smaller zip)
    --pan 0x1234       stove network PAN ID (required for hunting)

## Output (inside the zip)

- `frames.jsonl` — every decoded stove-network frame plus all ACKs, with timestamps, RSSI,
  checksum status, MAC fields and the decoded temperature.
- `events.jsonl` — hunt/lock/lost events and your notes.
- `snippets/*.npy` — ~6 ms of raw complex IQ (10 Msps, channel-centred) around each stove-network frame.
- `session.json` — settings and `hackrf_info`.
