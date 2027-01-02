# Building the MT35E Flasher portable Windows package

Published: GitHub Releases `v0.1.1` — <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.1>
Asset: `MT35E-Flasher-Windows-Portable.zip` (18,325,314 bytes)
Zip SHA-256: `c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0`
(the heavy zip is not stored in `main`; see `dist/windows/README_EN.md`)

Rebuilt: 02.01.2027 on Windows 8.1, Python 3.10.11 **32-bit**, PyInstaller (onedir).

## Contents
- `MT35E-Flasher-Windows/`
  - `GUI/MT35E-Flasher.exe` — GUI (PyInstaller onedir, windowed, Tkinter; RU/EN switch button)
  - `CLI/MT35E-CLI.exe` — console interface (PyInstaller onedir; `--lang ru|en`)
  - `FILES/` — stock baseline, 4 EGR candidates, E2/fan candidate, reports,
    `README_FILES_RU.txt` / `README_FILES_EN.txt`
  - `MT35E-GUI.bat`, `MT35E-Live.bat`, `MT35E-CLI.bat`
  - `README_WINDOWS_RU.txt`, `README_WINDOWS_EN.txt`, `SHA256SUMS.txt`, `LICENSE`
- `build_portable.py` adds `--exclude-module mt35e_flasher.local_config` and
  `--hidden-import mt35e_flasher.i18n_en`, then verifies the PYZ: no `local_config`,
  `i18n_en`/`i18n` present.
- `CLI\MT35E-CLI.exe program --help` / `finish --help` / `postcheck --help` document
  `--post-check`, `--force-compat`, `--live-backup-dir`, `--skip-live-backup`, `--baseline-dtc`,
  `--lang`.

## How to rebuild on Windows
1. Install Python 3.10.11 (32-bit) and `pip install pyinstaller pyserial`. For 64-bit J2534 DLLs use 64-bit Python 3.10 x64 — the same `build_portable.py` builds an x64 package (the script prints build bitness and warns about 32-bit).
2. Place into `C:\mt35e_work\build\`:
   - `gui_entry.py`, `cli_entry.py`, `build_portable.py`, `README_WINDOWS_RU.txt`,
     `README_WINDOWS_EN.txt` from `packaging/windows/`;
   - a `files/` folder with `README_FILES_RU.txt`, `README_FILES_EN.txt`, baseline, candidates and
     reports from `work/x0900001/`.
3. Application sources live in `C:\mt35e-flasher\mt35e_flasher\`. The local `local_config.py`
   (gitignored) may stay for source runs, but `build_portable.py` excludes
   `mt35e_flasher.local_config` from the public build and verifies the PYZ afterwards.
4. Run: `C:\Python310\python.exe C:\mt35e_work\build\build_portable.py`.
5. Result: `C:\mt35e_work\build\MT35E-Flasher-Windows-Portable.zip`.

## Verification (performed on Windows 8.1, 02.01.2027)

**Sources and tests (32-bit Python 3.10.11):**
- `C:\Python310\python.exe -m unittest discover -s tests` →
  `Ran 271 tests in 155.160s — OK (skipped=3)`.
- 3 skips are POSIX J2534 stub tests (`test_j2534_stub`/`test_j2534_select` compile `.so`);
  all 14 Tk GUI scenarios passed, including `language_en`, `language_toggle`, `wizard_en`.
- `tests/test_power.py`: `test_real_windows_setthreadexecutionstate` — **ok** (real
  `ctypes.windll.kernel32.SetThreadExecutionState` call on 32-bit Python; other tests use mocks).
- On macOS: `Ran 271 tests — OK (skipped=1)` (only the Windows API test is skipped).

**Clean folder `C:\mt35e_work\clean_test_i18n\MT35E-Flasher-Windows` (from zip, no Python in PATH):**
- **PYZ check:** `mt35e_flasher.local_config` is absent from the GUI/CLI exe; `mt35e_flasher.i18n`
  and `mt35e_flasher.i18n_en` are present (build_portable.py verifies the PYZ automatically).
- `SHA256SUMS.txt`: 1976 files, 0 mismatches.
- `CLI\MT35E-CLI.exe --lang en --help` — English help, 0 Cyrillic characters.
- `CLI\MT35E-CLI.exe --lang en finish --sim --vin W0L0TEST000000001 --shopcode T000000000
  --prog-date 2026-12-31 --post-check --baseline-dtc P0171,P0300,P0420` — English output,
  `[OK] Verification passed — done`, 0 Cyrillic characters.
- `CLI\MT35E-CLI.exe finish --sim ...` without `--lang` — Russian output,
  `[OK] Пост-проверка пройдена — выполнено`.
- `GUI\MT35E-Flasher.exe --sim --lang en` — process alive >7 s (Tkinter starts), then closed.
- `GUI\MT35E-Flasher.exe --sim` / GUI scenarios `language_en`, `language_toggle`, `wizard_en` —
  English interface with no Russian leftovers, the switch saves `settings.json`, the full sim
  flashing wizard and post-check run in English.
- `program --sim --post-check` (Russian, 271 tests) and `postcheck --sim` — no regressions;
  DTCs remain after `31 08` in the simulator (matching the real ECU).

**Deployed:** `C:\MT35E-Flasher-Windows\` updated from the new build while preserving `backups/`,
`logs/`, `FLASH_PLAN.txt` and `SESSION_STATE_LOCAL.txt` (the old version is kept in
`C:\mt35e_work\MT35E-Flasher-Windows_prev_i18n`). Python/PyInstaller is not required on a "clean"
machine; the CHIPSOFT J2534 driver (or COM port) is installed separately.
