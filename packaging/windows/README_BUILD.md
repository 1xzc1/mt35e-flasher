# Сборка портативного Windows-пакета MT35E Flasher

Публикация: GitHub Releases `v0.1.0` — <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.0>
Ассет: `MT35E-Flasher-Windows-Portable.zip` (18 181 264 байт)
SHA-256 zip: `2a8db71783794d070a347e9717641990f2d0e73a1bd4cf093afe53b5a8de0f64`
(в `main` тяжёлый zip не хранится; см. `dist/windows/README.md`)

Пересобран: 01.01.2027 на Windows 8.1, Python 3.10.11 **32-bit**, PyInstaller (onedir).

## Что внутри
- `MT35E-Flasher-Windows/`
  - `GUI/MT35E-Flasher.exe` — GUI (PyInstaller onedir, оконный, Tkinter)
  - `CLI/MT35E-CLI.exe` — консольный интерфейс (PyInstaller onedir)
  - `FILES/` — стоковый baseline, 4 EGR-кандидата, E2/fan-кандидат, отчёты
  - `MT35E-GUI.bat`, `MT35E-Live.bat`, `MT35E-CLI.bat`
  - `README_WINDOWS.txt`, `SHA256SUMS.txt`, `LICENSE`
- Во `FILES/` и в справке `CLI\MT35E-CLI.exe program --help` есть `--post-check`,
  `--force-compat`, `--live-backup-dir`, `--skip-live-backup`.

## Как пересобрать на Windows
1. Установить Python 3.10.11 (32-bit) и `pip install pyinstaller pyserial`.
2. Разложить в `C:\mt35e_work\build\`:
   - `gui_entry.py`, `cli_entry.py`, `build_portable.py`, `README_WINDOWS.txt` из `packaging/windows/`;
   - папку `files/` с `README_FILES.txt`, baseline, кандидатами и отчётами из `work/x0900001/`.
3. Исходники приложения — в `C:\mt35e-flasher\mt35e_flasher\`. Локальный `local_config.py`
   (gitignored) можно держать для запуска из исходников, но `build_portable.py` исключает
   `mt35e_flasher.local_config` из публичной сборки и проверяет PYZ после сборки.
4. Запустить: `C:\Python310\python.exe C:\mt35e_work\build\build_portable.py`.
5. Результат: `C:\mt35e_work\build\MT35E-Flasher-Windows-Portable.zip`.

## Проверка (выполнена на Windows 8.1, 01.01.2027)

**Исходники и тесты (32-bit Python 3.10.11):**
- `C:\Python310\python.exe -m unittest discover -s tests -v` →
  `Ran 244 tests in 143.212s — OK (skipped=3)`.
- 3 пропуска — тесты POSIX-заглушки J2534 (`test_j2534_stub`/`test_j2534_select` собирают `.so`);
  все 11 Tk-сценариев GUI прошли.
- `tests/test_power.py`: `test_real_windows_setthreadexecutionstate` — **ok** (реальный вызов
  `ctypes.windll.kernel32.SetThreadExecutionState` на 32-битном Python; остальные тесты — с моками).
- На macOS: `Ran 244 tests — OK (skipped=1)` (пропущен только тест Windows API).

**Чистая папка `C:\mt35e_clean_test_new\MT35E-Flasher-Windows` (из zip, без Python в PATH):**
- **Проверка PYZ:** `mt35e_flasher.local_config` отсутствует в GUI/CLI exe (build_portable.py
  выполнил `--exclude-module mt35e_flasher.local_config` и автоматическую проверку PYZ; реальный
  shopcode в публичный zip больше не встраивается).
- `SHA256SUMS.txt`: 1974 файла, расхождений 0.
- `CLI\MT35E-CLI.exe checksum FILES\x0900001_e2_egr_off_fan108_105_480k.bin` — КС `36F3`,
  `31 02 = F401`, маркер `0xDC`, статус OK.
- `CLI\MT35E-CLI.exe live --sim --count 1` — 1 сэмпл, OK.
- `CLI\MT35E-CLI.exe program --sim FILES\x0900001_e2_egr_off_fan108_105_480k.bin --vin W0L0TEST000000001
  --shopcode T000000000 --prog-date 2026-12-31 --post-check` — полная sim-последовательность
  (491520 байт, 1967 блоков, КС `F401`) и пост-проверка `1A 80/90 + DTC` пройдены; вывод UTF-8.
- `GUI\MT35E-Flasher.exe --sim` — процесс жив >6 с (Tkinter запускается), затем закрыт.
- **Найденный и исправленный при проверке дефект:** на Windows с перенаправленным stdout в cp1251
  CLI падал с `UnicodeEncodeError` на символах `→`/`✓`/`✗` (в т.ч. в `program --post-check`).
  В `cli.py` добавлен `configure_stdio()` (`sys.stdout/stderr.reconfigure(encoding="utf-8",
  errors="replace")`), пересобрано и перепроверено; тест `test_configure_stdio_sets_utf8_and_replace_errors`.

**Развёрнуто:** `C:\MT35E-Flasher-Windows\` обновлён из новой сборки (старая папка сохранена как
`C:\mt35e_work\MT35E-Flasher-Windows_prev_20270103`, локальные `FLASH_PLAN.txt` и
`SESSION_STATE_LOCAL.txt` восстановлены). Python/PyInstaller на «чистой» машине не требуется;
драйвер CHIPSOFT J2534 (или COM-порт) ставится отдельно.
