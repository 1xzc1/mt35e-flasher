MT35E Flasher — portable build for a "clean" Windows
=====================================================

⚠️ USE AT YOUR OWN RISK, WITHOUT ANY WARRANTIES.
The program and firmware files are provided "AS IS". The authors are not
liable for damage to the ECU/vehicle, system failures, traffic accidents, data
loss or any other consequences. Writing to a real ECU is a potentially
irreversible operation; make a stock backup, ensure stable power at 13.8–14.2 V
and have a recovery plan (SPS/programmer). See DISCLAIMER in the repository for details.

ECU software version: JY_FHWC_D06001_Z16XEP_x0900001 (Opel Meriva A 1.6 Z16XEP, Delphi MT35E 2.1).
Build: standalone (Python 3.10.11 32-bit + PyInstaller). No need to install Python or pip.
Runs on Windows 7/8/10/11 (32- and 64-bit).

Interface language / Language
-----------------------------
  - Russian and English. In the GUI, use the «🌐 English / 🌐 Русский» button in the upper-right
    corner of the header: it switches the language, saves the choice to settings.json in the package root (or
    %LOCALAPPDATA%\MT35E-Flasher if the package folder is read-only) and restarts the window
    (a connected adapter is disconnected after confirmation).
  - CLI: MT35E-CLI.bat --lang en ... (or --lang ru; can be placed anywhere on the line) or
    the MT35E_LANG=en environment variable. Example: MT35E-CLI.bat --lang en --help
  - Tabs, buttons, tooltips, dialogs, wizard steps, post-check and CLI help are fully
    translated; if a translation is missing, the line remains in Russian.

What's new in this build (02.01.2027)
-------------------------------------
  - **Real flashing of MT35E 2.1 verified on a vehicle (02.01.2027)**: the candidate
    x0900001_e2_egr_off_fan108_105_480k.bin was written (31 02 = F401), the SPS tail was completed
    with the finish command (3B 90/98/99 + 31 08), the 1A 80/90 + DTC post-check passed, and the engine
    started. The full guide is in README_RU.md / README_EN.md of the repository and in the CLI help.
  - **27 02 timing fix (NRC 0x37):** after two 11 01 resets, a 10.5 s pause,
    a repeated fast init and a 27 01/02 retry were added, only on NRC 0x37 (requiredTimeDelayNotExpired).
  - **New finish command:** completes 27 01/02 → 83 00/03 → 3B 90/98/99 → 82 → fast init →
    31 08 → 82 WITHOUT erasing or rewriting FLASH (if 31 02 has already confirmed the checksum). Supports
    --post-check and --baseline-dtc; without --yes it asks you to enter FINISH.
  - **New read-only postcheck command:** fast init → 1A 80/1A 90 → verify VIN/Shopcode/date →
    DTC; --baseline-dtc "P0170,P1700,P1612" treats pre-existing codes as pre-existing (31 08 on a real ECU
    does not clear DTCs).
  - **Bilingual RU/EN interface** (button in the GUI, --lang/MT35E_LANG in the CLI, settings.json).
  - Updated README files: README_WINDOWS_RU.txt / README_WINDOWS_EN.txt,
    FILES\README_FILES_RU.txt / README_FILES_EN.txt.
  - Color-coded mode banner in the window header: red «REAL ECU — FLASH WRITE» and green
    «SIMULATOR»; the window title and the write button change with the mode.
  - Live ECU backup before erasing (491 520 bytes + JSON of identifiers 1A 80..9F), checking
    write permissions and ≥ 10 MB of free space in backups/ before starting, a clean "backup → erase"
    handoff (11 01 → fast init → 0.5 s pause with RX buffer flush).
  - Software compatibility check (1A 80 tokens ↔ image), MT35E FLASH reading with a GUI button,
    editor change report (<name>_changes.txt), JSON fan threshold profiles.
  - Post-write check: the «Verify after writing (1A 80/90 + DTC)» button and the
    program --post-check CLI flag (VIN/Shopcode/date + DTC, read-only); DTCs before flashing
    are saved to _ident.json and new codes are distinguished from pre-existing ones.
  - The progress indicator shows both elapsed time and ETA; live fan detector.
  - Repeated voltage check after the live backup and immediately before 31 01;
    unmeasurable voltage (READ_VBATT) blocks writing; TesterPresent/auto-reconnect
    are disabled during reading/backup/flashing.
  - Explicit "Interrupted flashing recovery" mode (button in the wizard / program --recover):
    uses a fresh backup <...>.bin + <...>_ident.json from backups/ (2 h) and its 1A 80 tokens
    if the ECU does not respond to identification after an interruption.
  - Portable paths: backups/, logs/, fan_profiles.json next to the package; if write
    permissions are missing — %LOCALAPPDATA%\MT35E-Flasher. The flashing operation log is duplicated to
    backups\<VIN>_<timestamp>_program.log.
  - local_config.py is NOT included in the public build (the real shopcode is not embedded).
  - Tests: Ran 271 tests — OK (skipped=3) on Windows 8.1 (32-bit Python 3.10.11; the 3 skips are the
    POSIX J2534 stub), including the English GUI/CLI. Python/PyInstaller are not
    required on the user's machine.

Folder contents
---------------
  MT35E-GUI.bat      — launch the graphical interface (double-click)
  MT35E-Live.bat     — launch the GUI directly on the "Live data" tab
  MT35E-CLI.bat      — console launcher (arguments are passed to MT35E-CLI.exe)
  GUI\               — MT35E-Flasher.exe (windowed application) + _internal
  CLI\               — MT35E-CLI.exe (console application) + _internal
  FILES\             — stock baseline, candidates and reports (see FILES\README_FILES_RU.txt / _EN.txt)
  README_WINDOWS_RU.txt / README_WINDOWS_EN.txt — this guide (RU/EN)
  SHA256SUMS.txt     — checksums of all package files (sha256)

Quick start (no vehicle, functionality check)
---------------------------------------------
  1. Run MT35E-GUI.bat — the "MT35E Flasher" window will open.
     To test without an ECU, you can run:  GUI\MT35E-Flasher.exe --sim
  2. Check the file checksum (console):
       MT35E-CLI.bat checksum FILES\x0900001_e2_egr_off_fan108_105_480k.bin
     Expected: "Checksum: OK", marker 0xdc, status OK.
  3. Check Live mode on the simulator:
       MT35E-CLI.bat live --sim --count 2

Connecting to a vehicle
-----------------------
  - A real CHIPSOFT J2534 Pro adapter requires the CHIPSOFT J2534 driver to be installed
    (not included in the package; install it separately from the manufacturer's website). The GUI/CLI use the
    installed J2534 DLL (if needed, the DLL path is set in the GUI or via the --dll parameter).
  - Alternative: native USB CDC mode (--transport native, CHIPSOFT COM port).
  - Read-only diagnostics: GUI — "Identify ECU", "Live data" tab;
    CLI:  MT35E-CLI.bat info   /   MT35E-CLI.bat live
  - IMPORTANT: nothing is written to the ECU without explicit confirmation. Real writing (program)
    requires --allow-real-write and entering PROGRAM; on 02.01.2027 the full cycle was verified for the first time on
    a real Opel Meriva A Z16XEP (MT35E 2.1, x0900001): program (E2 + EGR off + fan
    108/105) → finish → postcheck, the engine started. For any other software/vehicle revision, all
    checks are mandatory; before writing — power 13.8–14.2 V, stock backup, SPS/programmer
    as the recovery path. Do not interrupt erasing/writing; if stopped after 31 02,
    use finish (without erasing), otherwise program --recover from a fresh backup.
  - Full step-by-step guide: README_RU.md / README_EN.md in the repository (section
    "Complete flashing guide").

What's inside FILES\
-------------------
  x0900001_safe_baseline_480k.bin             — stock (SHA-256 ae8f800a…db0a8)
  x0900001_egr_off_480k.bin                   — EGR off
  x0900001_egr_off_fan108_105_480k.bin        — EGR off + fan 108/105 °C
  x0900001_e2_egr_off_480k.bin                — E2 + EGR off
  x0900001_e2_egr_off_fan108_105_480k.bin     — E2 + EGR off + fan 108/105 °C
  E2_REPORT.md, EGR_OFF_REPORT.md, FAN_PATCH_REPORT.md, README_FILES_RU.txt / README_FILES_EN.txt — descriptions and checksums
  All candidates: 480 KiB, internal checksum recalculated, marker 0xDC; verified with the checksum command.

Logs and settings
-----------------
  GUI/CLI write logs to the logs subfolder next to the user profile/working folder,
  if --log is enabled; the GUI window shows the log on screen. The package is portable: deleting the folder
  removes the program (saved logs, if you specified them, remain where you saved them).
