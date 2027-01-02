# MT35E Flasher

A cross-platform tool for working with the **Delphi/ACDelco MT35E 2.1** (Opel Meriva A, Z16XEP, K-line)
via a **CHIPSOFT J2534 Pro** adapter: identification, fault codes, live data, FLASH reading
and flashing via the SPS sequence (KWP2000), internal checksum, verification and backups.

Includes a **CLI** and **GUI (Tkinter)**, a built-in **simulator** for testing without hardware, and **two interface
languages** (Russian / English): the **«🌐 English / 🌐 Русский»** button in the GUI header, the
`--lang ru|en` option or the `MT35E_LANG` environment variable for the CLI. [Russian version](README_RU.md).

**Language:** Russian by default; the GUI selection is saved to `settings.json` (in the data directory,
next to `backups/`/`logs/`, excluded from git). CLI: `python -m mt35e_flasher --lang en …` or
`MT35E_LANG=en python -m mt35e_flasher …`; `--lang` can be placed anywhere in the command line.

> ## ⚠️ DISCLAIMER / USE AT YOUR OWN RISK
>
> **Use at your own risk, without any warranty.**
> The software, firmware, dumps, calibrations and documentation are provided
> **"AS IS"**, without warranties of operability, fitness for a particular purpose,
> and without any liability of the authors for any consequences: ECU damage ("bricking"), vehicle
> failure, accidents, data loss, violation of environmental standards or legal requirements.
> Writing modified firmware to a real ECU may irreversibly damage the unit and the vehicle.
> Before any write, make a backup, ensure stable power, and have a recovery plan
> (SPS/programmer). Do not use on public roads or where
> prohibited by law. Details — [DISCLAIMER.md](DISCLAIMER.md).

> ## ⚠️ Before the first real write (must-read)
>
> * **The full flashing cycle has been verified on a real ECU** (02.01.2027, Opel Meriva A Z16XEP, MT35E 2.1,
>   software `x0900001`): FLASH read, `unlock`, `program` (erase + 1967 blocks + `31 02`), `finish`
>   (`3B 90/98/99` + `31 08`) and post-check; after flashing the engine started. Step-by-step —
>   **[Complete flashing guide](#complete-flashing-guide-for-mt35e-21-real-ecu)**.
> * **Use at your own risk, without warranties.** Even a verified sequence
>   does not protect against power/communication loss, a different software/ECU revision, a different adapter version or operator
>   error. For the first live write, a **spare/replacement MT35E ECU on a bench with
>   a 13.8–14.2 V laboratory power supply** is preferable to a working car.
> * In the car: a charger/bench PSU at **13.8–14.2 V**, ignition ON, engine not running,
>   SPS/Tech2Win/DPS closed, laptop on mains power, direct USB, a fresh live backup and a recovery plan
>   (SPS/programmer). Do not press anything or disconnect anything during the write.
> * **Timing nuance (found and fixed 02.01.2027):** after two `11 01` resets, before a repeated
>   `SecurityAccess` the real ECU requires a pause of ~10 s; an early `27 02` gets
>   `NRC 0x37 (requiredTimeDelayNotExpired)`. The current `program` version waits 10.5 s,
>   repeats fast init and repeats `27 01/02` only on `NRC 0x37`. If `31 02` has already confirmed
>   the checksum and the program stopped at the repeated `27` — use **`finish`**: it completes
>   `3B 90/98/99` and `31 08` **without erasing or rewriting FLASH**.
> * **DTCs:** on the real ECU, a successful `31 08` did not clear the stored fault codes (`P0170`,
>   `P1700`, `P1612` remained with their previous statuses); the post-check compares DTCs with the snapshot taken before
>   flashing or with the `--baseline-dtc` list.
> * **Language:** the GUI and CLI support Russian and English (`--lang en`, `MT35E_LANG=en`, the
>   «🌐 English / 🌐 Русский» button in the GUI); switching the language in the GUI restarts the window (the adapter
>   is disconnected) and is saved to `settings.json`. The English translation is a complete string catalog
>   (`mt35e_flasher/i18n_en.py`); if no translation is available, the string remains in Russian.
> * Even in a perfect scenario, keep `backups/` until you confirm that the car has started and
>   completed a test cycle.

> ## ⚠️ Project status (updated 02.01.2027)
>
> * **Real flashing was performed on 02.01.2027** on an Opel Meriva A 1.6 Z16XEP (MT35E 2.1, `x0900001`):
>   `program` wrote the candidate `x0900001_e2_egr_off_fan108_105_480k.bin` (E2 + EGR off + fan
>   108/105 → 112/109 → 114/111 °C; 491,520 bytes, SHA-256 `ba97d2df…64b3`, internal checksum `36F3`,
>   `31 02 = F401`), the ECU confirmed checksum `F401`; `finish` wrote the VIN/Shopcode/date `2027-01-02` and
>   executed `31 08`; the post-check `1A 80/90 + DTC` passed, no new DTCs, the engine started.
>   Details, timings and procedure — in the [complete guide](#complete-flashing-guide-for-mt35e-21-real-ecu).
> * **A timing bug was found and fixed:** the missing pause after resets before a repeated
>   `27 01/02` led to `NRC 0x37` even after a successful FLASH write. Added: a 10.5 s pause,
>   a repeated fast init and a safe retry only on `NRC 0x37`; added the `finish` command
>   (completion without erasing) and the read-only `postcheck` command.
> * `unlock` (`10 85` + `27 01/02` + `11 01`) and FLASH reading were verified on a real ECU earlier
>   (31.12.2026).
> * SecurityAccess: the key is **computed dynamically** from any 16-bit seed using the SPS `0x0C`
>   algorithm (there is no hard-coded key): `key = ~(bswap16(seed) + 0x82E9) & 0xFFFF`; on the real ECU seed `1E31` → key `4BF8`.
> * **Reading MT35E 2.1 FLASH over OBD works** via the SPS/GM KWP2000 dialect: `23 <addr:3> <size:1>`
>   **without ALFID** (the `CKwp2000ServiceCollection::ReadMemoryByAddress` method from `spsvcs.dll`). Verified
>   on a real ECU on 31.12.2026: 250-byte blocks match the stock SPS image byte-for-byte;
>   CLI command — `read-mt35e`. The standard format with ALFID (`23 33 ...`) is rejected by this ECU (NRC 0x12).
> * Stock image from the SPS cache (local file, not included in the public repository): `incoming/dumps/MT35E_2.1_stock_2026-12-31.bin` (491,520 bytes,
>   SHA-256 `ae8f800a…db0a8`, sum16 `0x133E`).
> * **The internal checksum of MT35E 2.1 calibrations was found and implemented**: a 2-byte LE field at offset
>   `0x70000` (OBD `0xA78000`, TriCore `0xA0078000`), marker `0xDC` at `0x70002`; the checksum equals the
>   sum of 16-bit LE words of the entire image (excluding the field itself) modulo 65536. Stock: `0x8AC6`.
>   Command `checksum FILE [--fix -o FIXED.bin]`, validation in `program` and GUI pre-flight;
>   details — **[docs/CHECKSUM.md](docs/CHECKSUM.md)**.
> * The old `read`/`write` commands (standard KWP2000 services with ALFID) are kept only for the
>   simulator/bench ECUs and are not suitable for a real MT35E 2.1; in the GUI the “KWP2000 (experimental)”
>   tab is shown in the simulator only and is always hidden on a real ECU (even in “Expert mode”).
>   Use `read-mt35e` for reading and `program` for writing (and `finish` to complete the tail).
> * Details: **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)**, GUI improvement plan:
>   **[docs/GUI_IMPROVEMENTS.md](docs/GUI_IMPROVEMENTS.md)**, technical reports — in `work/x0900001/`
>   (E2, EGR off, fan thresholds, checksum) and `docs/CHECKSUM.md`.
> * **Proprietary binary dumps and firmware images** (`incoming/dumps/*.bin`, `work/x0900001/*.bin`)
>   are not included in the public repository (local copies are ignored via `.gitignore`); use your
>   own dumps. Personal logs (SPS/session logs), VIN/Shopcode and third-party proprietary utilities
>   are also not included.
> * The portable build is published in **GitHub Releases**:
>   <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.1> — `MT35E-Flasher-Windows-Portable.zip`
>   (18,325,314 bytes, SHA-256 `c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0`).
>   The public build **does not contain** `mt35e_flasher.local_config` (PYZ check after build);
>   the heavy zip is not stored in `main` — see `dist/windows/README_EN.md`.

---

## Features

| Feature | CLI | GUI | Notes |
|---|---|---|---|
| Port / CHIPSOFT discovery | `ports` | ⟳ in the window | VID `0483`, PID `5740` |
| Connect to adapter | `--transport auto/native/j2534` | automatically | native USB CDC without DLL; on Windows — J2534 DLL if installed |
| K-line initialization (ISO 14230) | fast / five-baud | fast | 10,400 baud, target `0x11`, source `0xF1` |
| ECU identification | `ident`, `info`, `shopcode` | "ECU" tab, flashing wizard | `1A 80..9F`: VIN (`1A 90`/`1A 80`), **Shopcode and programming date from `1A 80`** (offsets 17..26 and 28..30) |
| Read/clear DTCs | `dtc read`, `dtc clear` | "ECU" tab | `18 02 FF 00` with fallback variants |
| Live data (read-only) | `live [--interval 0.5] [--count N] [--csv FILE]` | "Live data" tab | KWP `21 01`: ECT, IAT, MAP, RPM, speed, ignition timing, MAF, TPS, STFT; raw 106-byte frame, byte changes, CSV log; in GUI — automatic fan detector by byte 19 (`0x10`/`0x20`/`0x40`/`0x80` — stages 1–4) recording ON/OFF temperatures |
| Arbitrary KWP2000 request | `raw`, `terminal` | "Terminal" tab | hex request → hex response |
| Safe probing | `probe` | — | read-only: `3E`, `23`, `35`, `18`, `21` |
| Read MT35E 2.1 FLASH (OBD) | `read-mt35e -o FILE` | "MT35E Flashing" tab → "Read ECU firmware (MT35E 2.1)" | SPS dialect `23 <addr:3> <size:1>` without ALFID; 491,520 bytes in 250-byte blocks, ~1967 requests (~10–13 min on K-line); progress bar, saving to `backups/`, auto-verification of SHA-256 against stock and local images; verified on a real ECU |
| Read FLASH (standard) | `read` | simulator only | `upload` (0x35/0x36) or `rba` (0x23) with ALFID; does not work for MT35E 2.1, tab hidden on real ECU |
| Verify against file | `verify` | "Verify file against ECU" | byte-by-byte comparison + difference ranges |
| Write FLASH (exp.) | `write` | simulator only | **experimental** for standard KWP2000: `download` (0x34/0x36/0x37) or `wma` (0x3D), pre/post steps, backup, verification; do not use on a real MT35E 2.1 |
| `unlock` access check | `unlock` | "MT35E Flashing" tab | `10 85` + `27 01/02` (seed `1E31` → key `4BF8`) + `11 01`; in GUI, fast init is performed after the reset; `unlock` itself is verified on a real ECU |
| MT35E checksum validate/recompute | `checksum FILE [--fix -o OUT]` | "MT35E Flashing" tab (status) | Internal checksum of calibrations (field `0x70000`, marker `0xDC`); `--fix` recomputes the checksum and shows the new `31 02`; works locally, without an ECU |
| Image validation and pre-flight | — | "MT35E Flashing" tab | locally: `.bin/.hex/.bin1` (gzip), SHA-256/MD5/CRC32/sum16, internal checksum and marker, comparison with stock; pre-flight: image + power + ECU identification (read-only) + **software compatibility check**: image tokens (e.g. `Z16XEP`, `D06001`, `12249823 JY`, `FHWC` for `x0900001`; read from catalog `0x77FC0`) must be found in the ECU `1A 80` response |
| Real MT35E flashing | `program [--post-check] [--recover]`, `finish`, `postcheck` | "MT35E Flashing" tab → "Flashing wizard (step-by-step)" | Verified SPS sequence (tested on a real ECU on 02.01.2027): erase, 491,520 bytes in 250-byte blocks, checksum check, 10.5 s pause + fast init before the repeated `27`, `3B`, `31 08`; before writing starts it checks marker `0xDC`, internal checksum and software compatibility with `1A 80` (`--force-compat` — bypass in CLI); CLI validates VIN/Shopcode/date before backup and forbids `T000000000` for real; before `31 01` voltage is re-checked (`mv<=0` blocks); live backup 491,520 bytes + JSON of `1A 80..9F` and DTCs (or an explicit `--recover` from a fresh backup); `finish` completes the tail without erasing; `postcheck --post-check` — `1A 80/90 + DTC` check |
| Mini firmware editor | — | "Firmware editor" tab | Open a dump/image (confirmed `x0900001` revision — Z16XEP / D06001 / 12249823 JY / FHWC — opens immediately; other revisions require explicit “at your own risk” confirmation and use the same offsets with a warning in the report) → no raw hex: EGR systems (on/off), E2 (HO2S + catalyst) with colored toggles and statuses from the file; Twinport/EVAP shown as unconfirmed; fan thresholds: "Our profile 108/105" button + custom values for 4 stages; saving to a new `.bin` with internal checksum recomputation and a `<name>_changes.txt` report |
| Backup | `--backup` (exp. `write`), `program` — live backup | automatically before writing | Before start, write permissions and ≥ 10 MB free space in the backup folder are checked; `program` and the GUI wizard read the actual 491,520-byte ECU image into `backups/<VIN>_<timestamp>.bin` + JSON of `1A 80..9F` identifiers before erasing; after reading — `11 01` → fast init → 0.5 s pause with RX buffer flush; skipping is only via `--skip-live-backup` |
| Simulator | `--sim` | "Simulator" radio button | virtual CHIPSOFT + 512 KiB demo ECU |
| Traffic logging | `--log FILE`, `-v` | automatically to `logs/gui_*.log` | full TX/RX to file |
| Interface language | `--lang ru\|en`, `MT35E_LANG` | «🌐 English / 🌐 Русский» button in the header | Russian and English; GUI selection is saved to `settings.json`, CLI flag applies to a single run |

---

## Installation and launch

Requires **Python 3.10+**. The simulator and tests need no third-party packages.

```bash
cd mt35e-flasher
python -m pip install pyserial          # only needed for a real adapter in native USB mode
python -m unittest discover -s tests    # 271 tests, no hardware required
```

Launch from the project directory:

```bash
python -m mt35e_flasher --help
python -m mt35e_flasher gui              # graphical interface
python -m mt35e_flasher info --sim       # simulator check
```

Optionally, you can install the package (`pip install -e .`) — the `mt35e-flasher` command will appear.

### How the program communicates with CHIPSOFT J2534 Pro

1. **Native mode (default outside Windows; `--transport native`)** — a CHIPSOFT J2534
   Lite/Mid/Pro adapter in J2534 mode is a USB CDC-ACM device `0483:5740`. The program
   speaks its binary protocol directly through a virtual COM port:
   * Windows: `COMx`, `pyserial` is required (the CHIPSOFT J2534 driver usually already installs a COM port);
   * macOS: `/dev/cu.usbmodem*`;
   * Linux: `/dev/ttyACM*` (the `dialout` group may be needed).
   The vendor DLL is not required. The protocol is taken from the project's open documentation
   [`chipsoft-j2534`](https://github.com/dezemand/chipsoft-j2534) (MIT/Apache-2.0).
2. **J2534 DLL (`--transport j2534`, `--dll FILE`)** — Windows only. The official
   CHIPSOFT `j2534_interface.dll` is used (or another J2534-1 DLL). With `--transport auto` on Windows
   the program itself looks for the CHIPSOFT DLL in the registry (`HKLM\SOFTWARE\PassThruSupport.04.04` and
   `WOW6432Node`) and uses it; if the DLL is absent — it falls back to native USB mode.
   Forced: `--transport native` or `--transport j2534 --dll "C:\...\j2534_interface.dll"`.

Adapter firmware **1.5.x** in J2534 mode is required (not K-Line/CANHacker). The native driver
checks this and warns on a mismatch (`--skip-firmware-check` disables the check).

---

### Other J2534-1 adapters (not just CHIPSOFT)

The `j2534.py` transport implements the standard SAE J2534-1 PassThru API, so any J2534-1 DLL
installed in Windows can be connected to the program if it supports **ISO 14230 K-line 10,400 baud**
and supports the required ioctls (see below). **CHIPSOFT J2534 Pro takes priority**: it is selected by
default, verified on a real MT35E, and CHIPSOFT's native USB mode works without a DLL. **All
other J2534-1 adapters are used at your own risk**: they have not been tested, are marked in the GUI
as "third-party — use at your own risk", a separate confirmation is requested on connection, and a warning
is printed in the CLI.

- **GUI**: the "Adapter" block now has a **"J2534 DLL"** list — "Auto: CHIPSOFT J2534 → COM port",
  "COM port (native USB, no J2534)" and all J2534 DLLs found in the Windows registry
  (`HKLM\SOFTWARE\PassThruSupport.04.04` and `WOW6432Node`). The ⟳ button refreshes both COM ports and the DLL list.
- **CLI**: `ports` now also shows installed J2534 DLLs; `--transport j2534 --dll "C:\...\adapter.dll"`
  — explicitly select any J2534-1 DLL; without `--dll`, CHIPSOFT is selected, and if CHIPSOFT is absent and exactly
  one J2534 DLL is installed — that one. If there are several DLLs, specify `--dll` or select in the GUI.
- **Requirements for a third-party adapter**: Windows; a **32-bit** J2534-1 DLL (the Windows build is built on
  32-bit Python 3.10.11 — a 64-bit DLL will not load; for 64-bit DLLs rebuild the package from source
  with 64-bit Python 3.10 via `packaging/windows/build_portable.py`), protocol `ISO14230` (K-line, flag
  `ISO9141_K_LINE_ONLY`), `PassThruIoctl(FAST_INIT)` (or `--init five` for 5-baud initialization
  if the adapter and ECU support it), a `PASS` filter, preferably `READ_VBATT` and `SET_CONFIG(P1_MAX)`.
  Some adapters require external power/12 V on OBD pin 16 and ground.
- **What has not been tested**: on a real car only CHIPSOFT J2534 Pro has been tested. Tactrix OpenPort,
  Scanmatik, XHorse/Mini VCI and other J2534-1 adapters are theoretically compatible but require testing:
  first read-only (`info`, `ident`, live data) with ignition ON, no writing. If the adapter does not
  report `READ_VBATT`, the GUI pre-flight/wizard will show "failed to measure voltage" (CLI `program`
  will print a warning); without `FAST_INIT` use `--init five` if supported.
- **Errors**: if the DLL is not J2534-1 (no `PassThru*` exports), a clear error is printed;
  with several DLLs and no selection — a list of installed libraries.

## Connecting to the car / ECU

**On an Opel Meriva A (Z16XEP, MT35E 2.1):**
OBD-II connector under the handbrake/in the tunnel, K-line on OBD pin 7, +12 V power on 16, ground on 4/5.
Ignition on. Check the voltage — the program displays it on connection and
warns if it is low (< 11 V). Writing to a real ECU requires at least 10.5 V
(preferably a stabilized 13.8–14.2 V power supply).

**On the bench (MT35E ECU "K" connector, per CombiLoader help):**

| Pin | Purpose |
|---|---|
| 52 | Switched power (K15, ignition) |
| 16 | Main relay control |
| 2, 14 | Power after the main relay (K30P) |
| 1, 63 | Ground |
| 54 | K-line |
| 43 / 11 | CAN-L / CAN-H (not used for the K-line version) |

Check the exact relay and power connection diagram in the documentation for the specific ECU; do not apply
12 V to the signal pins. For initial acquaintance, use the **simulator** and read-only operations.

---

## Quick start (CLI)

> For **MT35E 2.1**, use `read-mt35e` (FLASH read), `program` (flashing via the
> SPS sequence), `finish` (completion without erasing if `program` stopped after
> `31 02`) and `postcheck` (post-flash check, read-only). The old `read`/`write` are
> experimental and not suitable for this ECU (see the spoiler below). The full step-by-step procedure —
> **[Complete flashing guide](#complete-flashing-guide-for-mt35e-21-real-ecu)** and the warning
> at the top of the README.

```bash
# 0. Language: Russian by default; English — --lang en or MT35E_LANG=en
MT35E_LANG=en python -m mt35e_flasher --help
python -m mt35e_flasher --lang en info --sim

# 1. List ports; * marks CHIPSOFT
python -m mt35e_flasher ports

# 2. Demo on the simulator (no adapter, no risk)
python -m mt35e_flasher info --sim
python -m mt35e_flasher probe --sim
python -m mt35e_flasher read-mt35e --sim -o demo_stock.bin
python -m mt35e_flasher unlock --sim
python -m mt35e_flasher program --sim work/x0900001/x0900001_safe_baseline_480k.bin \
    --vin W0L0TEST000000001 --shopcode T000000000 --prog-date 2026-12-31 --post-check
python -m mt35e_flasher finish --sim --vin W0L0TEST000000001 --shopcode T000000000 \
    --prog-date 2026-12-31 --post-check --baseline-dtc P0171,P0300,P0420
python -m mt35e_flasher postcheck --sim --vin W0L0TEST000000001 --shopcode T123456789 \
    --prog-date 2026-12-31 --baseline-dtc P0171,P0300,P0420

# 3. Real adapter (macOS/Linux — native USB; Windows — auto: DLL or COM)
python -m mt35e_flasher info --port /dev/cu.usbmodemXXXX --log logs/info.log -v
python -m mt35e_flasher info --port COM5 --transport native --log logs/info.log -v
python -m mt35e_flasher info --transport j2534 --dll "C:\CHIPSOFT\j2534_interface.dll" --log logs/info.log -v

# 4. Read-only: full MT35E 2.1 FLASH dump (491,520 bytes, ~10–13 min)
python -m mt35e_flasher read-mt35e -o stock.bin --port COM5 --log logs/read.log

# 5. Safe SecurityAccess check (no erase/write)
python -m mt35e_flasher unlock --port COM5

# 6. Flashing via the SPS sequence (details — "Complete flashing guide").
#    Always start on the simulator — see step 2 above.
#    Real ECU (erase + write 491520 bytes): only deliberately, after a live backup;
#    shopcode — the vehicle's original code (T000000000 is forbidden for real); for the first live
#    write, a replacement ECU on a bench with a 13.8–14.2 V PSU is preferable:
#    T12345XXXXX is an example, replace it with the vehicle's original shopcode:
python -m mt35e_flasher program image.bin --port COM5 --shopcode T123456789 \
    --vin W0L0TEST000000001 --prog-date 2027-01-02 --allow-real-write --post-check \
    --log logs/program.log

# 7. If program stopped AFTER a confirmed 31 02 (e.g. NRC 0x37 on 27 02):
#    do NOT erase/reflash again; complete the SPS tail without writing FLASH:
python -m mt35e_flasher finish --port COM5 --vin W0L0TEST000000001 \
    --shopcode T123456789 --prog-date 2027-01-02 --yes --post-check

# 8. Post-flash check (read-only): 1A 80/90 + DTCs against baseline
python -m mt35e_flasher postcheck --port COM5 --vin W0L0TEST000000001 \
    --shopcode T123456789 --prog-date 2027-01-02 --baseline-dtc "P0170,P1700,P1612"
```

<details>
<summary>Experimental <code>read</code> / <code>write</code> commands (not for MT35E 2.1)</summary>

These are the standard KWP2000 services `0x23`/`0x35`/`0x36`/`0x34` with ALFID — MT35E 2.1 rejects them
(NRC `0x12`/`0x11`); the commands are kept for the simulator/bench ECUs and debugging. In the GUI, the
"KWP2000 (experimental)" tab is shown in the simulator only and is never shown on a real ECU (even in
"Expert mode"). Do not use them to read/write MT35E 2.1 in the car — use `read-mt35e` and `program`.

```bash
python -m mt35e_flasher read --sim -o demo_512k.bin
python -m mt35e_flasher verify --sim demo_512k.bin
python -m mt35e_flasher write --sim mod.bin --backup backup.bin --yes
# real ECU (only for compatible ECUs, not MT35E 2.1):
python -m mt35e_flasher write mod.bin --port COM5 --backup backup.bin --experimental-write
```

</details>

In all commands except `ports`/`gui`, you can use `--sim`. Details for each command:
`python -m mt35e_flasher <command> --help`.

### Commands

| Command | What it does |
|---|---|
| `ports` | Lists serial ports, looks for CHIPSOFT (`0483:5740`) |
| `info` | Adapter, voltage, K-line initialization, ECU identification, DTCs |
| `ident [--ids 80-9F]` | ECU identification only (`1A xx`); `1A 80` also shows Shopcode and programming date |
| `shopcode` | Read Shopcode from the ECU (read-only `1A 80`): VIN, Shopcode (10 ASCII), programming date |
| `dtc read` / `dtc clear` | Read/clear fault codes |
| `live [--interval 0.5] [--count N] [--csv FILE]` | **Read-only live data** (`21 01`): ECT, IAT, MAP, RPM, speed, ignition timing, MAF, TPS, STFT; `--csv` writes samples and raw frames |
| `raw "1A 90"` | One arbitrary KWP2000 request; `--no-response` — do not wait for a response |
| `probe [--length 16] [--bases 0x80000000,...] [--sessions]` | Safe check of `3E`, `23`, `35`, `18`, `21` on candidate bases; `--sessions` additionally scans sessions `10 85/86/87/89` and repeats the read check in them |
| `read -o FILE [--size 512K] [--address ADDR] [--method auto\|upload\|rba] [--pre HEX]` | Read FLASH/region to `.bin` (overwrite only with `--overwrite`); `--pre` — steps before reading (e.g. `--pre "10 86"`) |
| `verify FILE [--size ...] [--address ...] [--method ...]` | Read FLASH and compare with the file; exit code 1 on differences |
| `write FILE [--backup FILE] [--method download\|wma] [--address ADDR] [--pre HEX] [--post HEX]` | Experimental write; a real ECU requires `--experimental-write` and `--backup` |
| `unlock [--no-reset]` | Safe check of `10 85` + `27 01/02` (seed `1E 31` → key `4B F8`) + reset `11 01`; erases and writes nothing |
| `read-mt35e -o FILE [--address 0xA08000] [--size 491520] [--block-size 250] [--compare STOCK] [--no-reset]` | **Read MT35E 2.1 FLASH over OBD** (read-only): `10 85` + `27 01/02`, then blocks `23 <addr:3> <size:1>`; saves `.bin`, prints SHA-256/MD5/CRC32/sum16, can compare with a reference |
| `checksum FILE [--fix -o FIXED.bin]` | **Internal checksum of MT35E 2.1 calibrations** (locally, no ECU): checks field `0x70000`, marker `0xDC` and `31 02`; `--fix` recomputes the checksum and saves the corrected image; exit code 1 on mismatch |
| `program FILE [--vin VIN] [--shopcode CODE] [--prog-date YYYY-MM-DD] [--live-backup-dir DIR] [--skip-live-backup] [--force-compat] [--allow-real-write] [--post-check]` | Real MT35E 2.1 flashing via the SPS sequence (verified on a real ECU on 02.01.2027): image exactly 491520 bytes (0x78000), marker `0xDC` and internal checksum check before start; matching image tokens against the ECU `1A 80` response (`--force-compat` — bypass); checking the backup folder (writable, ≥ 10 MB) and an automatic live backup (491520 bytes + JSON `1A 80..9F` + DTCs) with reinitialization after it; checking the ECU `31 02`; 10.5 s pause + fast init before the repeated `27 01/02` (retry only on `NRC 0x37`); `--post-check` — after writing, fast init, `1A 80/90`+DTCs and VIN/Shopcode/date matching; a real ECU requires `--allow-real-write` and `PROGRAM` confirmation |
| `finish [--vin VIN] [--shopcode CODE] [--prog-date YYYY-MM-DD] [--yes] [--post-check]` | Completion of SPS **without erasing or rewriting FLASH** (if `31 02` has already confirmed the checksum and `program` stopped at the repeated `27`/`NRC 0x37`): `11 01` → fast init → 10.5 s pause → fast init → `27 01/02` → `83 00/03` → `3B 90/98/99` → `82` → fast init → `31 08` → `82`; a real ECU requires `FINISH` confirmation (or `--yes`) |
| `postcheck [--vin VIN] [--shopcode CODE] [--prog-date YYYY-MM-DD] [--baseline-dtc P0170,...]` | Post-flash check (read-only): fast init → `1A 80/90` → matching VIN/Shopcode/date against expected → DTCs; codes from `--baseline-dtc` are treated as pre-existing rather than new; exit code 1 on `✗` |
| `terminal` | Interactive KWP2000 terminal (`:q` — quit, `:tp` — TesterPresent) |
| `gui [--sim] [--port PORT] [--tab ecu\|live\|mt35e\|flash\|log]` | Graphical interface; `--tab live` opens directly on the "Live data" tab |

### Connection and Flash parameters (common)

| Option | Default | Meaning |
|---|---|---|
| `--transport auto\|native\|j2534` | `auto` | `auto`: J2534 DLL on Windows if available, otherwise native USB CDC |
| `--dll FILE` | registry search | path to the J2534 DLL |
| `--port PORT` | auto-detect | COM port / `/dev/cu.usbmodem*` (native mode) |
| `--baud` | `10400` | K-line baud rate |
| `--init fast\|five\|none` | `fast` | fast initialization (StartCommunication via the adapter), 5-baud, or no initialization |
| `--five-addr` | `0x33` | address for 5-baud initialization |
| `--target` / `--source` | `0x11` / `0xF1` | ECU and KWP2000 tester addresses |
| `--timeout-ms` | `1500` | ECU response timeout per request |
| `--init-timeout-ms` | `6000` | initialization timeout |
| `--p1-max` | `40` | J2534 `P1_MAX` (0.5 ms units → 20 ms) |
| `--alfid` | `0x44` | address/size format: high nibble — size length, low nibble — address length (4+4 bytes) |
| `--size` | `512K` | read region size (`512K`, `1M`, `0x80000`, ...) |
| `--address` | scan candidates | FLASH base for `read`/`verify`/`write` |
| `--method` (`read`) | `auto` | `upload` = `0x35`+`0x36`; `rba` = `0x23`; `auto` = scan |
| `--chunk-size` (`read`/`wma`) | `60` / `48` | block size for `0x23` / `0x3D` |
| `--log FILE` / `-v` / `-vv` | — | full log to file / INFO to console / DEBUG (including all frames) |

---

## Complete flashing guide for MT35E 2.1 (real ECU)

> **Verified on 02.01.2027** on a real Opel Meriva A 1.6 Z16XEP (Delphi MT35E 2.1, software `x0900001`):
> FLASH read, `unlock`, `program`, `finish`, and post-check; the engine started after flashing.
> Flashed local candidate `work/x0900001/x0900001_e2_egr_off_fan108_105_480k.bin` (binaries are not included in the repository; E2 + EGR off +
> fan 108/105 → 112/109 → 114/111 °C; SHA-256 `ba97d2df…64b3`, checksum `36F3`, `31 02 = F401`).
> All checks are equally mandatory for any other image or software revision.

### 0. What you will need

- An Opel Meriva A Z16XEP vehicle with MT35E 2.1 **or a spare MT35E 2.1 ECU on the bench**.
- A **CHIPSOFT J2534 Pro** adapter (preferred; USB, firmware 1.5.x). Other J2534-1 adapters — at your own risk.
- A charger or bench power supply at **13.8–14.2 V**; the laptop runs on mains power.
- Close GM SPS / Tech2Win / DPS / CombiLoader and any other programs occupying the K-line/COM port.
- An image file exactly **491,520 bytes (480 KiB)**: `.bin` (the GUI also supports `.hex` and the SPS gzip cache `.bin1`).
- At least 10 MB of free space in `backups/` and a recovery plan (SPS/stock image/programmer).
- Windows: portable build from [GitHub Releases](https://github.com/1xzc1/mt35e-flasher/releases)
  (`MT35E-GUI.bat` / `MT35E-CLI.bat`) or Python 3.10 + `pyserial` (see "Installation and launch").

### 1. Vehicle preparation

1. Ignition **ON**, engine **not running**; transmission in P/N (manual — neutral, parking brake).
2. Connect the charger/bench power supply and wait for **13.8–14.2 V**. The hard lockout threshold is 10.5 V;
   below 11 V a warning is displayed. Do not flash "on battery power alone".
3. Laptop on mains power; connect the adapter USB cable directly, without hubs. During flashing, do not touch
   the adapter, cable, ignition, or laptop lid (Windows sleep is blocked in software only).
4. Close SPS/Tech2Win/DPS/CombiLoader and diagnostic scanners. Make sure the COM port is free.
5. Read and save the current DTCs (`info` or `dtc read`) — these are the **baseline** for post-check.

### 2. Image preparation and verification

```bash
python -m mt35e_flasher checksum work/x0900001/x0900001_e2_egr_off_fan108_105_480k.bin
```

Expected: `491520 bytes`, SHA-256, checksum field `0x70000`, marker `0xDC`, `31 02 = F401`, and "Checksum: OK".
`program` and the GUI pre-flight repeat the size, marker, and internal checksum checks before connecting to the ECU.
If the checksum does not match or the marker is missing, fix it: `checksum FILE --fix -o FIXED.bin` (for `.bin1`,
the GUI will decompress gzip to `.bin`). **Do not flash an image that has not passed `checksum`.**

The image tokens from catalog `0x77FC0` (`Z16XEP`, `D06001`, `12249823 JY`, `FHWC` for `x0900001`) must
be present in the ECU's `1A 80` response — this is checked by pre-flight (GUI) and `program` (CLI). Matching tokens
confirms the software family, but not bit-level compatibility with another revision; the only bypass is
`--force-compat`/the expert checkbox, at your own risk.

### 3. Simulator practice (risk-free)

```bash
python -m mt35e_flasher program --sim work/x0900001/x0900001_safe_baseline_480k.bin \
    --vin W0L0TEST000000001 --shopcode T000000000 --prog-date 2026-12-31 --post-check
python -m mt35e_flasher finish --sim --vin W0L0TEST000000001 --shopcode T000000000 \
    --prog-date 2026-12-31 --post-check
python -m mt35e_flasher postcheck --sim --vin W0L0TEST000000001 --shopcode T123456789 \
    --prog-date 2026-12-31 --baseline-dtc P0171,P0300,P0420
```

The simulator reproduces the SPS sequence, `31 02`, `31 08` retries on `NRC 0x21`, and post-check,
but does not replace verification on a real ECU.

### 4. Connection and pre-write checks (read-only)

```bash
python -m mt35e_flasher ports
python -m mt35e_flasher info --port COM3 --transport native --log logs/info.log -v
python -m mt35e_flasher unlock --port COM3 --transport native --log logs/unlock.log -v
```

- `ports` will show `* COM3` (CHIPSOFT, VID `0483:PID 5740`). On Windows you can omit `--transport
  native`: `auto` will use the CHIPSOFT J2534 DLL if installed; `--port COM3 --transport native`
  explicitly uses USB CDC. On macOS/Linux the port is usually `/dev/cu.usbmodemXXXX`.
- `info` must show CHIPSOFT J2534 Pro, voltage **≥ 13.8 V** (write lockout < 10.5 V),
  `StartCommunication: OK`, VIN (`1A 90`), VIN/Shopcode/date (`1A 80`), and DTCs.
- `unlock` safely checks `10 85` → `27 01` (seed `1E 31`) → `27 02` (key `4B F8`) → `11 01`;
  it erases and writes nothing.
- Optionally, take a full manual dump (read-only, ~10–13 min):
  `python -m mt35e_flasher read-mt35e -o backups/stock_manual.bin --port COM3 --transport native --log logs/read.log`
  — `program` still performs its own live backup immediately before erasing.

### 5. Flashing via CLI (`program`)

```bash
python -m mt35e_flasher program work/x0900001/x0900001_e2_egr_off_fan108_105_480k.bin \
    --port COM3 --transport native \
    --vin <VIN_17_CHARS> --shopcode <SHOPCODE_10_CHARS> --prog-date 2027-01-02 \
    --allow-real-write --post-check --log logs/program.log
```

- `--shopcode` — **the vehicle's original Shopcode** (10 ASCII chars from `1A 80`: `info` or the
  "Shopcode from ECU" button in the GUI). The anonymized `T000000000` is forbidden for a real ECU. `--vin` — 17
  characters; `--prog-date` — `YYYY-MM-DD` (defaults to today) and is written as BCD to `3B 99` (4 bytes).
- Without `--allow-real-write`, writing is locked. After the checks, the CLI asks you to type **`PROGRAM`**
  (non-interactively — `--yes`, only with full awareness).
- Additional flags: `--skip-live-backup` (skip reading the live backup — at your own risk),
  `--live-backup-dir DIR`, `--force-compat`, `--force-ecu`, `--allow-low-voltage`, `--post-check`,
  `--reset-delay-ms` (800), `--block-timeout-ms` (5000), `--step-timeout-ms` (5000).
- For the Windows package, the same arguments are passed via `MT35E-CLI.bat`.

**Sequence and actual timings (CHIPSOFT J2534 Pro, 02.01.2027):**

1. Image and VIN/Shopcode/date field validation **before connecting**; then `1A 80/81/82/90`,
   compat check, voltage check.
2. **Live backup** of 491,520 bytes to `backups/<VIN>_<YYYYMMDD-HHMMSS>.bin` + `_ident.json`
   (`1A 80..9F`, decoding, and **pre-flash DTCs** `dtcs_before`): ~1967 `23` requests in
   250-byte blocks — **~10–13 minutes**. Before reading, folder permissions and ≥ 10 MB of free space are checked;
   on a read error, writing is aborted before erasing.
3. Clean handoff: `11 01` → 0.8 s pause → clear RX buffer → fast init → 0.5 s pause → clear
   buffer → re-check voltage.
4. `10 85` → `27 01/02` (seed `1E 31` → key `4B F8`) → `31 FD` → `83 00` → `83 03` → voltage
   check → **`31 01` (erase, ~20 s, with NRC 0x78)** → `34` → **1967 × `36`** (250 bytes, address
   `0xA08000..`; in our run **~53 minutes**, ~1.62 s/block) → `37` → **`31 02`**.
   The ECU returns the 16-bit sum of the image bytes; for our candidate this is **`F401`**. On mismatch,
   the program stops before resetting (for recovery, see "If flashing stopped").
5. `11 01` → fast init → `11 01` → fast init → **10.5 s pause** → **fast init** → `27 01/02`
   (on `NRC 0x37` — pause, fast init, and retry this step only) → `83 00/03` → `3B 90` (VIN) →
   `3B 98` (Shopcode) → `3B 99` (date) → `82` → fast init → `31 08` (up to 2 retries on `NRC 0x21`,
   as in SPS) → `82`.
6. `--post-check`: fast init → `1A 80` + `1A 90` → verify VIN (both sources), Shopcode, and date against
   the written values → read DTCs → compare with `dtcs_before` (if a live backup was made).
   New DTCs → `ok=False`; only pre-existing ones → `ok=True` with a note. Result: exit code 0 or 1.

> **Full-cycle time with a live backup in our run — ~65–80 minutes** (backup ~13 min + writing
> ~53–54 min + checks). Allow for this time, keep the charger connected, and do not disconnect
> the laptop/adapter. If `program` has already received `31 02` with the correct checksum and stopped at a repeated `27`
> (`NRC 0x37`) — **do not reflash**, use `finish` (step 7).

### 6. Flashing via GUI wizard

1. Launch `MT35E-GUI.bat` (Windows) or `python -m mt35e_flasher gui`. At the top there must be a red
   banner **"REAL ECU — FLASH WRITE"**; in `--sim` — a green "SIMULATOR".
2. Connect to the adapter/ECU (CHIPSOFT / COM3).
3. **"MT35E Flashing"** tab, step 1: select the file → "Check" (491,520 B, internal checksum,
   marker `0xDC`, `31 02`, comparison with stock).
4. Step 2: VIN, Shopcode (`T000000000` is forbidden for a real ECU), programming date. On
   "Check readiness", VIN and Shopcode are pulled from the ECU (`1A 90`/`1A 80`).
5. Step 3: tick every checklist item: charger connected; voltage 13.8–14.2 V; laptop on
   mains power; adapter connected to the vehicle and PC; SPS/Tech2Win closed; ignition ON, engine not running;
   "I understand the risk of erasing/reflashing".
6. Step 4: "Check readiness" (read-only: image, voltage, `1A 80/81/82/90`, compat) →
   "⚠ Flash MT35E (REAL ECU)…" → verify the file/VIN/Shopcode/date and type **`PROGRAM`**.
7. Step 5: progress of 1967 blocks, elapsed time and ETA, step checklist. The live backup is performed
   automatically before writing (progress and ETA in step 5); the "Skip live backup" checkbox requires
   a valid 491,520 B file (checksum/marker) selected in advance and is off by default — skipping
   is allowed only if the file was read from this exact vehicle.
8. When finished, click **"Post-write check (1A 80/90 + DTC)"**. If the wizard stopped
   at a repeated `SecurityAccess` (`NRC 0x37`) **after** `31 02` has already reported the correct checksum:
   close the GUI (free COM3), leave the ignition ON (engine not running), connect
   the charger, and run `finish` from the CLI (below), then `postcheck`/the post-check button.

### 7. If flashing stopped: `finish`, recovery, retry

- **Stop after `31 02` with the correct checksum, but before `3B 90/98/99`/`31 08`** (for example, `NRC 0x37` on
  the repeated `27 02`): **FLASH has already been written and verified by the ECU — do not erase or reflash
  it.** The `finish` command completes only the SPS tail (VIN/Shopcode/date + `31 08`):
  ```bash
  # Engine NOT running, ignition ON, charger connected, GUI closed (COM3 free)
  python -m mt35e_flasher finish --port COM3 --transport native \
      --vin <VIN_17_CHARS> --shopcode <SHOPCODE_10_CHARS> --prog-date 2027-01-02 \
      --yes --post-check --log logs/finish.log
  ```
  `finish` runs `11 01` → fast init → 10.5 s pause → fast init → `27 01/02` (with a safe
  retry on `NRC 0x37`) → `83 00/03` → `3B 90/98/99` → `82` → fast init → `31 08` (with retries
  on `NRC 0x21`) → `82`, then with `--post-check` — `1A 80/90` + DTCs. Without `--yes` it asks you to type
  `FINISH`. Flags: `--force-ecu`, `--allow-low-voltage`, `--reset-delay-ms` (800),
  `--step-timeout-ms` (5000), `--post-check`. **FLASH erase and write are not performed.**
- **Stop before `31 01` (erasing has not started yet)**: you can safely restart `program`
  from the beginning — the live backup will be taken again.
- **Stop during `31 01`/`36`/`37`/`31 02` or checksum mismatch at `31 02`**: emergency situation.
  Do not retry `program` blindly and do not start the engine. Check power and communication; close all
  programs. Recovery — `program --recover` from a fresh (≤ 2 h) valid live backup in
  `backups/` (full erase and write, uses tokens/VIN/Shopcode from the backup if `1A 80`
  does not respond), or stock SPS/stock image, or a programmer. Without a valid backup, `--recover` will not
  start. If the ECU does not respond to `10 85`/`27 01` after a failed erase, or the backup was skipped
  (`--skip-live-backup`), `--recover` will not help — an external programmer (desoldering AM29BL802CB)
  or SPS is required.
- **Verifying what was written**: after `finish`, run `postcheck` (below) or `info`; if in doubt —
  `read-mt35e -o after.bin` (~10–13 min) and compare the SHA-256 with the image file. For our candidate,
  `31 02` already confirmed `F401`.

### 8. Post-flash verification (read-only)

```bash
python -m mt35e_flasher postcheck --port COM3 --transport native \
    --vin <VIN_17_CHARS> --shopcode <SHOPCODE_10_CHARS> --prog-date 2027-01-02 \
    --baseline-dtc "P0170,P1700,P1612"
```

- `postcheck` performs fast init, reads `1A 80` and `1A 90`, verifies VIN (both sources), Shopcode, and
  date against the expected values, and reads DTCs. It writes nothing to the ECU.
- `--baseline-dtc` (comma-separated; the flag can be repeated) — codes that were already present **before** flashing;
  they are shown as "pre-existing" rather than "new". Without a baseline, any read DTC is considered new
  (`program --post-check` behaves the same way if no live backup was made).
- Success: `✓ VIN 1A 90`, `✓ VIN 1A 80`, `✓ Shopcode 1A 80`, `✓ Programming date 1A 80`,
  `✓ DTC: no new codes; pre-existing codes remain…`, and `[OK] Post-check passed — completed`
  (return code 0; on `✗` — 1). In `finish`/`postcheck` you can omit the expected fields — missing
  values are then taken from the current ECU (but for an honest comparison it is better to specify them explicitly).
- **Result on 02.01.2027 after flashing and `finish`:** VIN `1A 80`/`1A 90`, Shopcode, and date
  `2027-01-02` matched; `1A 80` tokens (`12249823 JY`, `FHWC`, `D06001`, `Z16XEP`) are in place; DTCs —
  the same three pre-existing codes (`P0170` 0x02, `P1700` 0x1a, `P1612` 0x10), no new ones; the engine started.

### 9. After flashing: startup and test drive

1. Disconnect the charger; switch the ignition off/on and start the engine. Check the instrument
   cluster (Check Engine, etc.).
2. Read DTCs (`info`, `postcheck`, or `dtc read`).
3. Warm up the engine and check Live data (the "Live data" tab or
   `live --count 20 --interval 0.5 --csv live.csv`): ECT, fan activation (for our profile
   108/105 → 112/109 → 114/111 °C), EGR/fuel trim parameters.
4. After a short test drive, read DTCs again: codes that were not in the baseline —
   a reason for diagnosis.
5. Keep `backups/` (backup, `_ident.json`, `_program.log`, `finish`/`postcheck` reports) until
   the vehicle is confirmed to be operating normally.

### 10. Common flashing problems

| Symptom | Cause and solution |
|---|---|
| `27 02: NRC 0x37 requiredTimeDelayNotExpired` after resets | key sent earlier than ~10 s after `11 01`; the current version waits 10.5 s + fast init and retries only on `NRC 0x37`. If `31 02` has already passed — use `finish` |
| after the pause, `27 01` does not respond | during the pause the ECU closed the K-line session; a repeated fast init after the pause is required (already built in) |
| `KLine bus not found` / `21 01` with no response | ignition off, engine started, voltage drop, or USB/adapter busy; turn the ignition on, do not touch the cable |
| `Voltage … below 10.5 V` | connect a charger/bench power supply at 13.8–14.2 V; `--allow-low-voltage` — only with full awareness |
| `Checksum mismatch` (`31 02`) | do not reset or reflash blindly; recovery — `program --recover`/SPS/programmer |
| `Failed to open port COM3: Access denied` | port is busy with the GUI/SPS/Tech2Win/scanner; close the program and check `ports` |
| DTCs after flashing | if the codes match the baseline, they are pre-existing codes (`31 08` did not clear them); new codes — diagnose |
| Wizard/CLI stopped at `27` after `31 02` | close the GUI, ignition ON (engine not running), charger connected → `finish --yes --post-check` |

---

## Experimental `read` / `write` (standard KWP2000, not for MT35E 2.1)

> These commands use standard services with ALFID and **are not suitable for MT35E 2.1** (the ECU responds
> `NRC 0x12`/`0x11`). For MT35E 2.1 use `read-mt35e`, `program` and `probe`; `verify` is only for
> comparing an already-read file. This section is kept for other/bench ECUs and historical reference.

### Reading (`read`, `verify`, `probe`)

For each base from `--bases`/candidates (`0x80000000`, `0xA0000000`, `0x00000000` — in the cached
and uncached TriCore aliases and at address 0) in `auto` mode:

1. **RequestUpload** `35 00 44 <addr:4> <size:4>` → `75 <LFI> <maxBlock>`; then a `36` → `76 <data>`
   loop until `size` bytes are received; `37` → `77`. If the ECU responds negatively (NRC), the next variant is tried.
2. **ReadMemoryByAddress** `23 44 <addr:4> <size:4>` in blocks of `--chunk-size` (usually 60 bytes) → `63 <data>`.

Both variants of `lengthFormatIdentifier` in the `0x75`/`0x74` response are supported (the number of length
bytes in the high or low nibble), as are K-line messages longer than 63 bytes (format `0x80` + a separate length byte).
If the ECU supports the standard services, FLASH will be read. For MT35E 2.1 these services
are rejected with `NRC` — this is expected; use `read-mt35e` (SPS dialect `23 <addr:3> <size:1>`).

### Writing (`write`) — experimental only

1. A `.bin`/`.hex` file is loaded, and size warnings are shown (the standard is 512 KiB; the
   AM29BL802CB chip is physically 8 Mbit = 1 MiB, so `read --size 1M` is also possible).
2. On a real ECU, writing does not start without `--experimental-write`.
3. **Mandatory backup:** the program reads the current FLASH (`read --method auto`, 512 KiB,
   trying all bases) and saves it to `--backup`; if reading fails, writing is aborted. The write address
   defaults to the one from the successful backup read.
4. Checks: voltage ≥ 10.5 V (`--allow-low-voltage` to disable), ECU identification as
   MT35E/Delphi via `1A 80/81/82/90` (`--force-ecu` to disable), size 512 KiB
   (`--allow-size-mismatch` to disable). In the console you must type `WRITE` (`--yes` to skip).
5. `download` method: `34 <dfi=0> <44> <addr:4> <size:4>` → `74 ...`, then `36 <data>` → `76`
   blocks, then `37` → `77`. `wma` method: `3D 44 <addr:4> <data>` → `7D` blocks.
6. `--pre "10 85"`, `--pre "31 01 ..."`, `--pre "sleep:500"` and `--post ...` let you add
   arbitrary KWP2000 steps (session change, SecurityAccess with an already known key, LaunchRoutine
   erase, etc.) without editing the code. Each step must receive a positive response.
7. Unless `--no-verify` is specified, after writing the FLASH is read back and compared byte by byte; on
   differences, exit code 1 and the mismatch ranges are reported.

**What `write` does not do:** it does not recalculate the MT35E firmware checksum, does not perform
SecurityAccess, and does not erase flash. For a real MT35E 2.1, use the `program` command below.

### Real MT35E 2.1 flashing (`unlock`, `program`, `finish`, `postcheck`) — SPS sequence

The sequence was captured from SPS (`incoming/session_logs/spslog_2026-12-31_programming.txt`) and
**fully verified on a real ECU** of a Meriva A Z16XEP (MT35E 2.1, `x0900001`) on 31.12.2026 (read,
`unlock`) and 02.01.2027 (`program` + `finish` + post-check). The step-by-step order is in the
[“Complete Flashing Guide”](#complete-flashing-guide-for-mt35e-21-real-ecu).

1. `81` (fast init) → `C1 EF 8F`; `10 85` → `50 85` (session 0x85; `10 89` is not used).
2. `27 01` → seed `1E 31`; `27 02 4B F8` → `67 02`. The key is computed by SPS algorithm 0x0C:
   `key = ~(bswap16(seed) + 0x82E9) & 0xFFFF` (for `1E31` → `4BF8`; verified against `dllsecurity.dll`
   and on the real ECU).
3. `31 FD` → `7F 31 78` … `71 FD`; `83 00` → `C3 00 00 FE 01 FE 00`; `83 03 00 FE 01 FE 00` → `C3 03`;
   `31 01` (erase) → `7F 31 78` ×6 … `71 01`.
4. `34` → `74 FF`; then 1967 blocks of `36 <addr:3> <data:250>` → `76` (address from `0xA08000` in steps of 250,
   last block 20 bytes; total 491520 bytes = 0x78000, range 0xA08000..0xA7FFFF); `37` → `77`.
5. `31 02` → `7F 31 78` … `71 02 <checksum:2>`: the ECU returns a 16-bit sum of the image bytes
   (`sum(data) & 0xFFFF`; for the stock image from the cache — `0x133E`). The program verifies it and stops before
   reset on mismatch. This is the **transport** checksum; before starting, `program` also
   checks the **internal** calibration checksum (field `0x70000`, marker `0x70002`) — see `docs/CHECKSUM.md`.
6. `11 01` → `51`, fast init, `11 01` → `51`, fast init → **10.5 s pause** → **fast init** →
   repeat `27 01/02` (the real ECU responds `NRC 0x37 requiredTimeDelayNotExpired` if `27 02` is sent
   earlier than ~10 s after reset; on `NRC 0x37` — pause, fast init and retry only this step);
   `83 00/03`; `3B 90 <VIN:17>` → `7B 90`, `3B 98 <shopcode:10>` → `7B 98` (SPS writes `T000000000`),
   `3B 99 <BCD date:4>` → `7B 99`.
7. `82` → `C2`; fast init; `31 08` → `7F 31 21` ×2 … `71 08`; `82` → `C2`. On the real ECU on
   02.01.2027, `31 08` **did not clear** the stored DTCs — the post-check compares them against the snapshot taken before
   flashing (or the `--baseline-dtc` list).

The `program` command prints `[OK] … — done` after each operation. In real ECU mode,
it requires `--allow-real-write`, confirmation by typing `PROGRAM`, voltage ≥ 10.5 V and
ECU identification as MT35E (`--force-ecu` / `--allow-low-voltage` to disable the checks).

**Protection before erasing (P0):**
- **Live backup.** Before `31 01` (erase), `program` automatically reads the **actual ECU
  image** (491 520 bytes, `0xA08000..0xA7FFFF`, using the same SPS `23` dialect, 250-byte blocks with a
  5 s timeout, ~10–13 min) and saves it as `backups/<VIN>_<YYYYMMDD-HHMMSS>.bin` (the folder can be changed with
  `--live-backup-dir`). **Before starting the 13-minute read**, it checks that the backup folder is
  writable (trial file) and that there is ≥ 10 MB of free disk space — otherwise writing is aborted before
  erasing (relevant for a portable build on a USB stick or in Program Files). If reading fails,
  writing does not start. The backup can only be skipped with an explicit `--skip-live-backup` (at your own
  risk). In the real run on 02.01.2027, the live backup took ~13 minutes and transferring the 1967 `36` blocks —
  ~53 minutes; the full cycle with backup and checks is **~65–80 minutes** (the earlier estimates of 23–26 minutes
  turned out to be optimistic for native K-line on CHIPSOFT).
- **Clean “backup → flashing” handoff.** After reading and saving the backup, it performs `11 01`,
  a 0.8 s pause, adapter RX buffer flush, fast init, a 0.5 s pause and another buffer flush —
  only then does `10 85 → 27 01/02 → 31 01` begin. P1_MAX=40 (20 ms between bytes) and the
  step/block timeouts of 5 s remain as standard; `83 00/83 03` in the flashing sequence were not changed.
- **Post-check after writing.** The wizard button “Verify after writing (1A 80/90 + DTC)”,
  CLI `program --post-check`, `finish --post-check` or the separate read-only `postcheck` command:
  fast init, read `1A 80` and `1A 90`, compare VIN (both sources), Shopcode and date with what was
  written by `3B 90/98/99`, then read DTCs (`18 …`). Pre-flash DTCs are saved in `_ident.json`
  (`dtcs_before`); new codes are distinguished from previously existing ones (old ones are shown separately as a
  note, not a flashing error). In `postcheck`/`finish`, the baseline can be set explicitly:
  `--baseline-dtc "P0170,P1700,P1612"`. The report is itemized with ✓/✗, exit code 1 on `✗`.
- **Completing `finish` (without erasing FLASH).** If `program` has already received `31 02` with the correct checksum,
  but stopped at the repeated `27` (`NRC 0x37`) or another tail step, the `finish` command (CLI)
  performs `11 01` → fast init → 10.5 s pause → fast init → `27 01/02` → `83 00/03` →
  `3B 90/98/99` → `82` → fast init → `31 08` → `82` and `--post-check`. FLASH is neither erased nor
  rewritten. On the real ECU on 02.01.2027, this is exactly how flashing was completed after `NRC 0x37`.
- **Identifiers in JSON.** Together with the backup, the raw responses `1A 80..9F` and their decoding
  (`VIN`, `Shopcode`, programming date, Part/Software tokens) are saved to
  `backups/<VIN>_<timestamp>_ident.json`; with `--log FILE`, a copy is written next to the log
  (`<log>_ident.json`). This is local personal data — the `backups/` folder and `*_ident.json`
  are excluded from git.
- **Windows sleep lock.** During `program` and `read-mt35e` (CLI) and the flashing wizard (GUI),
  `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` is called and the state is
  restored in `finally`. Closing the lid or manual sleep is not prevented — laptop power
  must be connected to mains.
- **GUI wizard** performs the live backup and saves the identifiers JSON automatically before
  writing; backup progress is shown in step 5; before `PROGRAM` confirmation it checks the backup
  folder. The progress indicator shows both **elapsed time** and ETA (`… · elapsed 05:12 ·
  ETA 07:40`). After writing completes, the post-check button “Verify after writing
  (1A 80/90 + DTC)” becomes available.
- **Power and airtime before erasing.** Voltage (`READ_VBATT`) is re-checked after the
  live backup and once more immediately before `31 01` inside `program`; unmeasurable voltage
  (`mv <= 0`) always blocks writing (`ensure_flash_voltage`). Background `TesterPresent (3E)`
  is suspended for the entire read/backup/flashing period (`keepalive_suspended`), and
  `auto_recover` is disabled after a successful `10 85` and in `mt35e_read_flash`.
- **Recovery from interrupted flashing (explicit mode).** If `31 02` did not confirm the checksum or a failure
  occurred before/during erase/write — the “Recover interrupted flashing…” button in step 4
  or `program --recover`: searches `backups/` for a recent (≤ 2 h) valid pair
  `<...>.bin` + `<...>_ident.json` (491 520 B, internal checksum, SHA-256, `1A 80` tokens), verifies
  the selected image against the backup tokens and allows writing it even if `1A 80` on the ECU does not respond
  or returns garbage; the live backup is skipped in this case (an already captured and verified one is used).
  This is **not** a silent `compat` bypass: without a valid backup the mode is unavailable.
- **Skipping the live backup in the GUI:** the checkbox “Skip live backup (I already have a current
  backup)” requires specifying an existing file of exactly 491 520 bytes with a valid internal checksum/marker
  (`validate_existing_backup`), shows SHA-256/sum16 and is off by default.
- **Portable paths and operation log.** `backups/`, `logs/`, `fan_profiles.json` are tied to
  the package directory (frozen), and if permissions are missing — to `%LOCALAPPDATA%\MT35E-Flasher` (override
  `MT35E_DATA_DIR`). The real flashing log is duplicated to
  `backups/<VIN>_<timestamp>_program.log` along with `.bin` and `_ident.json`.

**P1/P2 (GUI/CLI parity and diagnostics):**
- **Software compatibility check.** Before allowing writing (pre-flight, re-check in the wizard
  and in the CLI `program`), the image tokens from catalog `0x77FC0` (`Z16XEP`, `D06001`, `12249823 JY`,
  `FHWC`) are searched for in the ECU's `1A 80` response. If at least one token is not found (e.g. the ECU has an old
  software version before SPS), pre-flight is marked as failed, and the wizard blocks writing; in the CLI
  it can only be bypassed with an explicit `--force-compat`. This is a software/calibration family check, not a transmission type check
  (there is no MT/Easytronic flag in the engine ECU identification).
- **FLASH reading in the GUI.** On the “MT35E Flashing” → “Checks” tab (now scrollable),
  the **“Read ECU firmware (MT35E 2.1)”** button: the same 1967 `23` blocks, progress bar and ETA,
  saving to `backups/` (or a chosen path), checking the folder/space before reading, cancel via the
  “Cancel” button, auto-comparison of SHA-256 against the stock image and local images (`incoming/dumps`, `work/x0900001`),
  Windows sleep lock during reading and suspension of `TesterPresent`.
- **Editor change report.** On “Save As…”, a `<name>_changes.txt` file is created alongside:
  EGR/E2/fan transitions by stage (°C), H table before/after, internal checksum and `31 02`,
  count and ranges of changed bytes.
- **Fan detector in Live.** In the “Live data” window, fan status is read from byte 19
  of the `21 01` frame (bits `0x10`/`0x20`/`0x40`/`0x80` — stages 1–4); ON/OFF transitions and stages
  are logged with ECT, and the latest temperatures “on at … °C” / “off at … °C”
  are shown below ECT. Adaptation reset (`31 xx`) was deliberately not added: there is no confirmed
  learning reset routine for MT35E 2.1, and `14` is only DTC clearing.

**SPS cache and checksums (verified 31.12.2026):** `C:\Users\<user>\sps\spsCache` contains
`umt35k_2.bin0` (315 bytes gzip → 632-byte script) and `x0900001.bin1` (202539 bytes gzip → image
491520 bytes). After flashing, `spsDebug` contains the same files (`umt35k_2.bin`, `x0900001.bin`),
`VIT2_11_0.txt` and `spslog.txt`; the MD5 of the cache and `spsDebug` match. Image checksums:
`SHA-256 ae8f800a752302ab2f6e2f29056af4303550316b5a6c177b4f1181e1df3db0a8`,
`MD5 1e6a647a5c5b51e6884a9ddadf36c283`, `CRC32 0x36E2A273`, `sum16 0x133E` (confirmed by the ECU).
The stock image's internal calibration checksum is `0x8AC6` (field `0x70000` LE), marker `0xDC` (`0x70002`),
the sum of 16-bit words of the whole image is `0x158C` = `2 * 0x8AC6 mod 65536`; see `docs/CHECKSUM.md`.
Copies of the files are in `incoming/sps_dump/`.

### Flashing via GM DPS / GlobalTIS SPS (alternative path)

Besides the `program` command, the image can be written with standard GM tools — but with different limitations.

**GlobalTIS SPS.** SPS downloads the stock image from the GM server itself and writes it via CHIPSOFT J2534 Pro;
the file inside SPS cannot be substituted. The SPS cache (`spsCache\umt35k_2.bin0`, `x0900001.bin1`) is
**gzip**: 315 → 632 B (script `umt35k_2.bin`) and 202 539 → 491 520 B (image `x0900001.bin`). In
`spsDebug`, the `*.bin` files may also be gzip-compressed (in our case `umt35k_2.bin` was a 315 B gzip,
`x0900001.bin` — a 202 539 B gzip) — check the signature/size and unpack rather than
renaming. After SPS, `1A 80` (VIN, Shopcode, programming date) and the files
`spsDebug\VIT*` are updated.

**GM DPS (Development Programming System, verified with 4.52.2000).** DPS supports KWP2000/UART/J2534
and accepts calibration archives, but its archive is **not just a ZIP of two files**:

- A DPS archive is a ZIP with component files and a `.tbl` table (`DPS Standard Archive`). Example:
  `C:\DpsArch\Set_MEC_to_zero_ECM.zip` contains `ECM_MecToZero.bin` + `Set_MEC_to_zero_ECM.tbl`
  (part file name, `Utility File` type, size). A simple ZIP of `umt35k_2.bin` and `x0900001.bin` without a
  `.tbl` will most likely be rejected by DPS as a non-DPS archive.
- For MT35E, the same utility format applies: the unpacked `umt35k_2.bin` is **632 B**
  (`sha256 643aaf08…9ccd6b`; 24-byte header + 38 records of 16 B) and the `x0900001.bin` image is
  **491 520 B** (marker `0xDC` at `0x70002`, internal checksum `0x70000` recalculated; for the full combo
  E2 + EGR off + fan, the expected `31 02` = `0xF401`).
- Build with the standard **Service Programming Archive Tool (SPAT)**: `Create New Archive` → template
  `calfil01.DTM` (2 parts: `Utility File` + 1 `Calibration File`) → name/comments → select
  `umt35k_2.bin` as Utility and the edited `x0900001.bin` as calibration → `Build`. SPAT creates the `.tbl` and ZIP itself.
  Manual reverse assembly of the `.tbl` is not recommended.
- In DPS: **CHIPSOFT J2534 Pro** interface (preferred adapter), KWP2000 / K-line protocol, target
  `0x11`. Before writing, open the archive in DPS and make sure it loads without `Invalid Utility File /
  Checksum error`; then write with a charger at 13.8–14.2 V. After writing, check `1A 80`
  (VIN, Shopcode, programming date), `31 02` and the absence of DTCs.
- **Status:** the DPS archive with the modified image has **not yet been tested** on a real car; the DPS/SPS
  engine is standard, but substituting the calibration in the archive is a non-standard scenario and is the user's
  responsibility. If you need a verified path, use `program` (the same SPS sequence)
  or SPS for the stock image.

### Voltage and power warning

* `info`/`probe`/`read` work even on USB power (the adapter may show 0 V on pin 16
  if OBD is not connected) — but K-line will not work without vehicle power (the adapter returns
  `K-line not found`).
* At voltage < 11 V a warning is shown; writing to a real ECU at < 10.5 V is blocked.
* For writing, use a stabilized 13.8–14.2 V power supply with current limiting.

---

## GUI

Launch: `python -m mt35e_flasher gui` (or `--sim`).

![MT35E Flasher — “MT35E Flashing” tab: flashing wizard (simulator mode)](docs/screenshots/mt35e_wizard.png)

**The operating mode is visible at a glance:** the window header shows a colored banner — red
**“⚠ REAL ECU — WRITING TO FLASH”** in real car mode and green
**“● SIMULATOR — real ECU is not touched”** in `--sim`; the window title and the label/color of the write
button (“⚠ Flash MT35E (REAL ECU)…” / “Flash MT35E (simulator)…”) change along with it.
The screenshot shows simulator mode; in the editor below you can see the red real-mode banner.

**Interface language:** in the upper-right corner of the header is the **“🌐 English / 🌐 Русский”** button. A click
switches the language, saves the choice in `settings.json` and restarts the window in the new language (if an
adapter was connected, it first asks for confirmation and disconnects it; during an operation the button
shows a warning). The `MT35E_LANG` environment variable takes priority over the saved
setting at startup.

Tabs (stages 1–3 and P0/P1/P2 implemented):

* **ECU: identification and faults** — “Identify ECU” (identification + DTCs), “Read faults”,
  “Clear faults”.
* **Live data** — read-only (`21 01`, ReadDataByLocalIdentifier): the “▶ Start live data”
  and “■ Stop” buttons, interval selection (0.2/0.5/1.0 s), auto-CSV during polling and a separate
  **“Save log…”** button to export the accumulated sample buffer (decoded channels + `raw_hex`)
  to a chosen CSV file for further analysis. **ECT (coolant, PID 0x05)** is shown prominently, along with
  the session min/max range; **fan detector** by byte 19 (`0x10` —
  stage 1, `0x20/0x40/0x80` — stages 2–4): current status and latest recorded temperatures
  “on at … °C / off at … °C”, transitions are logged; table of ECT, IAT, MAP, RPM, speed,
  ignition timing, MAF, TPS, STFT; raw 106-byte frame and list of changed bytes. No writes to the ECU are performed. When idle, the client itself sends `TesterPresent (3E)`
  every ~1.5 s so the ECU does not close the session on S2; if communication is still lost, safe
  diagnostic requests (`1A`/`18`/`21`/`23`/`10`/`3E`) automatically reopen it
  (`81` fast init) and are retried once (auto-retry is disabled during programming).
* **MT35E flashing** — safe operations without erasing/writing:
  * **“Check access (unlock)”** — `10 85` → `27 01` (seed) → `27 02` (key `4BF8`) → `11 01`
    (can be disabled with a checkbox) + fast init after reset so communication with the ECU is restored;
    steps and result are shown in the window.
  * **“Image / dump — local check”** — `.bin`, `.hex` or SPS gzip cache `.bin1`: size,
    SHA-256, MD5, CRC32, sum16, internal calibration checksum and `0xDC` marker (with a `checksum --fix` hint),
    comparison against the SPS stock image; works without an ECU connection.
  * **“Pre-flight: flashing readiness”** — read-only: image (491 520 bytes, sum16, internal checksum/
    marker), voltage (10.5 V threshold), ECU identification `1A 80/81/82/90` (MT35E/Delphi, VIN),
    **software compatibility** (image tokens `Z16XEP`/`D06001`/`12249823 JY`/`FHWC` must be in `1A 80`)
    + manual items (SPS closed, ignition ON). If the tokens do not match, pre-flight fails.
  * **“ECU FLASH reading (MT35E 2.1, read-only)”** — the “Read ECU firmware (MT35E 2.1)” button:
    491 520 bytes in 250-byte blocks, progress bar/ETA, saving to `backups/` or a chosen file,
    auto-comparison of SHA-256 against the stock image and local images; Windows does not sleep during reading.
  * **“Flashing wizard (step-by-step)”** — step-by-step writing using the verified SPS
    sequence: step 1 — local image check; step 2 — VIN (populated from the ECU during the check),
    shopcode (10 ASCII; for a real ECU the anonymized `T000000000` is forbidden) and programming
    date; step 3 — readiness checklist: “Charger connected”,
    “Voltage is normal (13.8–14.2 V)”, “Laptop powered from mains”, “Adapter connected to the
    car and PC”, “SPS/Tech2Win closed”, “Ignition ON, engine not running”, “I understand:
    FLASH will be erased and the ECU reflashed” (in the simulator the last item is optional); step 4 —
    “Check readiness” (read-only) and “Flash MT35E…” (for a real ECU — type
    `PROGRAM`); step 5 — progress of 1967 blocks, ETA, step checklist and summary with `31 02` checksum. The
    write button is inactive until all steps are completed; closing the window is blocked during writing.
    When an image file is selected, the checksum check starts immediately; if the internal checksum does not match or is
    missing (with a valid `0xDC` marker), the GUI offers to recalculate it and save a fixed
    copy `<name>_fixed.bin` (the original file is not modified; gzip `.bin1` is unpacked to `.bin`).
    Shopcode is populated automatically: the `MT35E_SHOPCODE` environment variable takes priority, then the
    local build file `mt35e_flasher/local_config.py` (`HARDCODED_SHOPCODE`, in `.gitignore`
    and not published), then a search through `shopcode.txt`, SPS `VIT2*.txt` (`~/sps/spsDebug`) and
    `FLASH_PLAN.txt`; if not found, `T000000000` remains, and for a real ECU it must be entered
    manually. **With the ECU connected, Shopcode and VIN are read from the ECU (1A 80/1A 90):** the
    “Shopcode from ECU” button in step 2 and automatically on “Check readiness” (pre-flight); the
    `1A 80` response contains Shopcode (10 ASCII, offset 17..26) and the BCD programming date (28..30),
    written by SPS via `3B 98/99`.
* **“Firmware editor”** — a mini editor for the MT35E 2.1 image (“Firmware editor” tab):
  the “Open firmware file…” button (`.bin`/`.hex`/`.bin1`), with no raw hex display. On the left — a list of
  systems with toggles and colored badges (green “ON”, gray “OFF”, yellow “MIXED”):
  **EGR** (opening maps + P0400/P1405 masks), **E2** (masks P0136×3, P0141, P0420); states
  are determined from the opened file, so an already modified image shows the actual settings.
  Twinport and EVAP are shown with an “N/A” badge (disabling is not confirmed for `x0900001`; the editor
  does not touch them). On the right — fan thresholds: current profile, the “Our profile 108/105” button
  (108/105 → 112/109 → 114/111 °C), “Stock thresholds” and separate “On/Off °C” fields for each of the
  4 stages with an “Apply custom values” button. **Custom profiles:** a set of thresholds (e.g. for a
  92 °C or 88 °C thermostat) can be saved under a name to the local JSON `fan_profiles.json`
  (the “Save current thresholds as profile…” button), then selected in the “Profiles” list and loaded
  with the “Load” button or deleted; the path can be overridden with the `MT35E_FAN_PROFILES` variable.
  The profiles file is in `.gitignore` (local user settings). Changes are applied in memory;
  on saving (“Save As…”, default `<name>_edited.bin`) the internal checksum is recalculated,
  all other bytes are preserved as is; a report `<name>_changes.txt` is written alongside (what was changed,
  fan thresholds, checksum, byte ranges); after saving, the file is automatically inserted into the
  flashing wizard.
  Screenshots: [`docs/screenshots/editor_combo.png`](docs/screenshots/editor_combo.png),
  [`docs/screenshots/editor_stock.png`](docs/screenshots/editor_stock.png),
  [`docs/screenshots/editor_custom.png`](docs/screenshots/editor_custom.png).
* **KWP2000 (experimental)** — legacy experimental read/verify/write using standard
  KWP2000 services (`0x35/0x36`, `0x23`, `0x34/0x36/0x37`, `0x3D`). The tab is shown **in the
  simulator only**; on a real ECU it is always hidden, even when “Expert mode” is enabled (that mode
  only disables confirmations for dangerous terminal requests). For MT35E 2.1, reading does not work
  and writing has not been tested.
* **Terminal and log** — live log (all TX/RX frames are written to the file, main events to the window),
  sending an arbitrary hex request, `TesterPresent`. Dangerous requests (`27`, `31`, `34–37`, `3B`,
  `11`, `82`, `83`, `10` except `10 85`) require confirmation; “Expert mode” disables
  confirmations for dangerous terminal requests.

Improvement plan and stage status: **[docs/GUI_IMPROVEMENTS.md](docs/GUI_IMPROVEMENTS.md)**.

If during experimental writing the real ECU is not recognized as MT35E, the GUI asks whether to continue
(analogous to `--force-ecu`). At voltage below 10.5 V, writing is aborted.

---

## Simulator (`--sim`)

`mt35e_flasher/sim.py` contains:

* `VirtualChipSoftAdapter` — emulator of the CHIPSOFT binary protocol (port, commands, statuses, filters,
  fast/five-baud init, message queues);
* `SimulatedMT35EEcu` — demo ECU with 512 KiB FLASH (a deterministic image with the banner
  `DELCO MT35E 2.1 K-LINE DEMO FIRMWARE`), VIN, DTCs and standard services
  `10/14/18/1A/21/23/34/35/36/37/3D/3E/81/82`, **as well as the verified MT35E 2.1 sequence**:
  `10 85`, `27 01/02` (seed `1E31` → key `4BF8`), `31 FD/01/02/08`, `83 00/03`,
  `34` without parameters, `36` with a 3-byte address and 250-byte blocks (491520 bytes in `prog_region`),
  `37`, `11 01`, `3B 90/98/99`, `82`. `unlock --sim`, `program --sim`,
  `finish --sim` and `postcheck --sim` work against it.

The simulator is intended for tests, GUI/CLI demos and pipeline debugging. It does not replace verification
on a real ECU, but it reproduces the frame format, addressing, `31 02` checksum, handling of
`NRC 0x21` in `31 08` and DTC retention (as on the real ECU on 02.01.2027 — `31 08` does not clear them).

---

## Architecture

```
mt35e_flasher/
  constants.py      CHIPSOFT and J2534 protocols/flags/config/statuses, address candidates
  transport.py      Message, TransportError, SerialBytePort (pyserial), port discovery, VirtualPort
  chipsoft.py       ChipSoftDevice — native CHIPSOFT J2534 protocol over USB CDC (no DLL)
  j2534.py          J2534DllDevice — optional PassThru transport via DLL (Windows)
  kline.py          ISO 14230 K-line message encoding/decoding and ALFID parsing
  kwp.py            KwpClient: requests, NRC, ResponsePending, KWP2000 services
  live.py           MT35E live data (21 01): 106-byte frame decoding, ECT/IAT/MAP/RPM/TPS/…,
                    raw frame/change formatting, CSV header, fan detector (byte 19)
  backup.py         ECU live backup and 1A 80..9F JSON, folder/space check, reinit, validate_existing_backup
  postcheck.py      post-flash check: fast init, 1A 80/90 ↔ 3B 90/98/99, DTC
  recovery.py       explicit recovery mode for interrupted flashing from a recent backup (2 h)
  app_paths.py      selection of a writable data directory (package / %LOCALAPPDATA% / MT35E_DATA_DIR)
  compat.py         software compatibility check: image tokens (catalog 0x77FC0) ↔ ECU 1A 80 response
                    (Z16XEP/D06001/12249823 JY/FHWC — example for x0900001)
  editor.py         mini firmware editor (EGR/E2/fan) and change report
  power.py          Windows sleep lock during long operations
  i18n.py           ru/en localization: tr(), catalog, f-string templates, settings.json, MT35E_LANG
  i18n_en.py        English string catalog (790+ exact strings and 470+ templates)
  mt35e.py          high-level operations: identify, DTC, read/write flash, probe (including per-session),
                    MT35E internal calibration checksum and transport sum16
  firmware.py       .bin/.hex, SHA-256, comparison, atomic write, backups
  session.py        session opening (native / j2534 / sim), power check
  cli.py            CLI
  gui.py            Tkinter GUI: “ECU”, “Live data”, “MT35E flashing” tabs (checks, wizard,
                    live backup, FLASH reading, recovery, post-check), “Firmware editor”
                    with JSON profiles, experimental KWP2000, terminal/log
  gui_logic.py      GUI-independent logic: image/dump check, pre-flight, terminal guard
  sim.py            virtual adapter + demo ECU
tests/              271 unit tests (no hardware), including GUI logic, Tk scenarios, live data/fan detector, MT35E reading, live backup, software compatibility, editor and fan JSON profiles, checksums and C stub for the J2534 DLL
```

Data flow: `KwpClient` → `ChipSoftDevice/J2534DllDevice` → adapter → K-line → ECU.
K-line message in J2534 form: `[fmt, target, source, payload...]` without a checksum
(for payload > 63 bytes: `[0x80, target, source, len, payload...]`). The adapter adds/verifies the
ISO 14230 checksum itself. `KwpClient` ignores loopback echo (`RX_TX_MSG_TYPE`/`RX_TX_INDICATION`),
handles negative responses `7F <SID> <NRC>` and `NRC 0x78` (ResponsePending).

---

## If something does not work / standard KWP2000 services

For **MT35E 2.1, the protocol has already been reverse-engineered and verified**:
- FLASH reading — `read-mt35e` / GUI button “Read ECU firmware (MT35E 2.1)” (SPS dialect
  `23 <addr:3> <size:1>` without ALFID; verified on a real ECU);
- `unlock` — `10 85` + `27 01/02` (seed `1E31` → key `4BF8`), verified on a real ECU;
- flashing — `program` (full SPS sequence; verified on a real ECU on 02.01.2027),
  completion without erasing — `finish`, post-flash check — `postcheck`; the order is in
  the [“Complete Flashing Guide”](#complete-flashing-guide-for-mt35e-21-real-ecu).

If communication cannot be established or a command is rejected:
1. Connect the adapter and the car/ECU (ignition ON), run diagnostics:
   ```bash
   python -m mt35e_flasher info --log logs/info.log -v
   python -m mt35e_flasher probe --log logs/probe.log -v
   ```
2. Look at `logs/info.log` / `logs/probe.log`: all TX/RX bytes are there. `info` shows the adapter,
   voltage, response to `1A 80..90` and DTCs; `probe` — availability of the service services.
3. Check the adapter and power: CHIPSOFT J2534 Pro (or the selected J2534-1 DLL), +12 V on OBD pin 16,
   ground, ignition ON, the port is not busy with SPS/other programs, voltage ≥ 10.5 V (13.8–14.2 V
   recommended for writing).
4. For MT35E 2.1, do not use the standard `read`/`write` with ALFID (`23 33 …`, `35/36`): this ECU
   responds `NRC 0x12`/`0x11` — this is expected and not a sign of a “locked bootloader”. The working commands are
   `read-mt35e`, `unlock`, `program`; alternative paths for the stock image are GM SPS or a DPS archive (see
   the “Flashing via GM DPS / GlobalTIS SPS” section).
5. If you have **a different software/ECU revision of MT35E 2.1** and the compat check does not find the image tokens —
   send the `info`/`probe` and `ident` logs (without personal VIN/shopcode if you do not want to publish them):
   tokens are read from the image catalog, but the sequence may differ. For recovery
   after a failed write, use the “Recover interrupted flashing” mode / `program --recover`
   with a recent backup.
6. The original CombiLoader (Delphi MT35E J2534 module) or MD Flasher (license 040) remain an
   alternative for recovery/writing via CHIPSOFT J2534 Pro, but are not required for this tool
   to work.

---

## Common issues

| Symptom | What to check |
|---|---|
| `CHIPSOFT J2534 adapter not found` | Is the adapter in J2534 mode (firmware 1.5.x)? USB cable? `python -m mt35e_flasher ports`; is `pyserial` installed? |
| `No module named serial` | `python -m pip install pyserial` (or use `--sim`) |
| `unsupported adapter firmware (1.5.x needed)` | Reflash the adapter into J2534 mode with current CHIPSOFT firmware; for debugging `--skip-firmware-check` |
| `K-line not found; is the adapter powered from the car?` | No +12 V on OBD pin 16 / ground; is the ignition on; on the bench — ECU power |
| `fast init: no response from the ECU` | Ignition, K-line pin 7 OBD / pin 54 ECU; try `--init five --five-addr 0x33`; check `--p1-max`; another target (`--target 0x10`) |
| `ReadMemoryByAddress/RequestUpload ... NRC 0x11/0x12` | Expected for MT35E 2.1: use `read-mt35e` (SPS dialect `23 <addr:3> <size:1>`) / `program`; standard `read`/`write` with ALFID are not suitable |
| Windows: `CHIPSOFT J2534 DLL not found` | Install the CHIPSOFT J2534 driver or use `--transport native`; or `--dll path_to_dll` |
| Port busy | Close other programs (ChipLoader, CombiLoader, diagnostic scanners) |
| Write rejected | Requires `--experimental-write`, `--backup FILE`, voltage ≥ 10.5 V, a recognized MT35E, `WRITE` confirmation; for a non-standard size `--allow-size-mismatch` |

---

## Documentation

* [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — user guide: installation, CLI, GUI,
  verified MT35E 2.1 protocol, seed→key algorithm, dumps and SPS cache, simulator, common issues.
* [docs/GUI_IMPROVEMENTS.md](docs/GUI_IMPROVEMENTS.md) — audit of the original GUI, improvement
  proposals (P0/P1/P2), target layout of the “MT35E Flashing” tab, phased plan and implementation
  status (stages 1–3 and P0/P1/P2/§16–18 completed).
* [docs/OBD_READ_RESEARCH.md](docs/OBD_READ_RESEARCH.md) — network overview: how and with what to read an MT35E 2.1 dump via OBD (CombiLoader/ECUF/MD Flasher/KT200II, 480/512/1024 KB formats, AM29BL802CB programmer), sources and limitations.
* [docs/CHECKSUM.md](docs/CHECKSUM.md) — MT35E 2.1 internal calibration checksum: formula, `0x70000` field/`0xDC` marker, confirmation by ECU code, `checksum` command, differences from `31 02`.
* `SESSION_STATE.md` — local technical work log (not in the repository; maintained by the author).

---

## Development and tests

```bash
python -m unittest discover -s tests -v
```

* 271 tests (macOS: `Ran 271 tests — OK (skipped=1)`; Windows 8.1 32-bit: `Ran 271 tests — OK (skipped=3)`, including live data and all Tk scenarios): CHIPSOFT protocol (frames, statuses, filters, fast/five-baud, loopback, firmware),
  KWP2000 (K-line encoding, services, NRC, upload/download, non-standard maxBlock),
  FLASH pipeline on the simulator (reading, cancellation, download/wma writing, pre/post steps, errors),
  firmware files (.bin/.hex, comparison, backups), CLI (all commands on `--sim`, write protection),
  MT35E internal checksum (`checksum`/`--fix`, marker, code/calibration edits, `program` refusing
  before contacting the ECU, stock dump),
  live backup and identifiers JSON (`test_backup`), sleep lock (`test_power`),
  software compatibility (`test_compat`), change report, editor thresholds and fan JSON profiles
  (`test_editor`), fan detector (`FanDetector` in `test_live`), `1A 80/90 + DTC` post-check
  (`test_postcheck`, including `postcheck --sim` and `--baseline-dtc`), `finish`
  (completion without erasing) and `27` retry on `NRC 0x37` (`test_mt35e_program`), RU/EN
  localization (`test_i18n`: catalog, templates, `settings.json`, `--lang`/`MT35E_LANG`, CLI in English;
  Tk scenarios `language_en`, `language_toggle`, `wizard_en`, including a check for the absence of Russian
  strings in the English GUI), backup folder/space check and clean
  “backup → flashing” handoff (`test_backup`), recovery from a recent backup (`test_recovery`),
  portable paths (`test_app_paths`), power protection and keepalive/auto_recover suspension
  (`test_session`, `test_keepalive`), the “real ECU / simulator” mode banner and profiles in
  Tk scenarios (including `recovery_gui`),
  GUI logic (image/dump and gzip check, internal checksum in the report/pre-flight, terminal guard)
  and Tk scenarios in separate processes (MT35E tab, unlock, pre-flight, experimental tab
  isolation, flashing wizard, live backup, FLASH reading, editor; skipped when no display is available),
  J2534 DLL wrapper via a C stub (`cc`/`clang`/`gcc`, otherwise the test is skipped).
* Verified: macOS — `Ran 271 tests — OK (skipped=1)` (only the real Windows API test
  `test_power` is skipped; live data and Tk scenarios run). Windows 8.1, 32-bit Python 3.10.11 —
  `Ran 271 tests — OK (skipped=3)` (the 3 skips are POSIX J2534 stub tests; all Tk scenarios and
  the real `test_real_windows_setthreadexecutionstate` with `ctypes.windll.kernel32.SetThreadExecutionState`
  passed). The portable build is published in GitHub Releases (`v0.1.1`); `main` retains
  `dist/windows/README_EN.md`, `README_WINDOWS_EN.txt` / `README_WINDOWS_RU.txt` and `SHA256SUMS.txt` (see `dist/windows/README_EN.md`).
* Real hardware is not used in the tests. The native CHIPSOFT protocol is verified against
  documentation and unit tests; the J2534 wrapper — against a C stub. On the first connection to real
  hardware, start with `info` and `probe --log logs/probe.log -v`.

---

## Credits and links

* [chipsoft-j2534](https://github.com/dezemand/chipsoft-j2534) — open description of the USB protocol
  for CHIPSOFT J2534 Lite/Mid/Pro adapters.
* SAE J2534-1 (PassThru API), ISO 14230-2/-3 (KWP2000), ISO 14229 (ALFID/service formats).
* CombiLoader help for the Delphi MT35E (J2534) module: “K” connector pinout, K-line/CAN versions.

## Support the author

If you enjoyed this, buy the author a coffee ☕

Boosty: **https://boosty.to/bugaevegor**

The GUI has a **“☕ Buy the author a coffee”** button in the upper-right corner for this: it opens a window
with the support text, a clickable link, and “Open Boosty” and “Copy link” buttons. The link can be
overridden with the `MT35E_DONATION_URL` environment variable (or `DONATION_URL` in the local
`local_config.py`). Screenshot: [`docs/screenshots/donation.png`](docs/screenshots/donation.png).

## License and disclaimer

MIT (see `LICENSE`). The program is provided “as is”, without warranties. Working with the ECU and Flash
is potentially dangerous: firmware loss, immobilizer loss and the inability to start the engine are possible.
Use only on your own car/equipment, with a backup and at your own risk. Do not
use the tool for unauthorized odometer or immobilizer tampering or any other unlawful activity; comply with local
emissions and inspection requirements.
