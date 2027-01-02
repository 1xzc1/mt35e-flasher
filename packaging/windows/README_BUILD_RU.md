# Сборка портативного Windows-пакета MT35E Flasher

Публикация: GitHub Releases `v0.1.1` — <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.1>
Ассет: `MT35E-Flasher-Windows-Portable.zip` (18 325 314 байт)
SHA-256 zip: `c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0`
(в `main` тяжёлый zip не хранится; см. `dist/windows/README_RU.md`)

Пересобран: 02.01.2027 на Windows 8.1, Python 3.10.11 **32-bit**, PyInstaller (onedir).

## Что внутри
- `MT35E-Flasher-Windows/`
  - `GUI/MT35E-Flasher.exe` — GUI (PyInstaller onedir, оконный, Tkinter; кнопка RU/EN)
  - `CLI/MT35E-CLI.exe` — консольный интерфейс (PyInstaller onedir; `--lang ru|en`)
  - `FILES/` — стоковый baseline, 4 EGR-кандидата, E2/fan-кандидат, отчёты,
    `README_FILES_RU.txt` / `README_FILES_EN.txt`
  - `MT35E-GUI.bat`, `MT35E-Live.bat`, `MT35E-CLI.bat`
  - `README_WINDOWS_RU.txt`, `README_WINDOWS_EN.txt`, `SHA256SUMS.txt`, `LICENSE`
- `build_portable.py` добавляет `--exclude-module mt35e_flasher.local_config` и
  `--hidden-import mt35e_flasher.i18n_en`, затем проверяет PYZ: `local_config` отсутствует,
  `i18n_en`/`i18n` на месте.
- В справке `CLI\MT35E-CLI.exe program --help` / `finish --help` / `postcheck --help` есть
  `--post-check`, `--force-compat`, `--live-backup-dir`, `--skip-live-backup`, `--baseline-dtc`,
  `--lang`.

## Как пересобрать на Windows
1. Установить Python 3.10.11 (32-bit) и `pip install pyinstaller pyserial`. Для сборки под 64-битные J2534 DLL используйте 64-битный Python 3.10 x64 — тот же `build_portable.py` соберёт x64-пакет (скрипт печатает разрядность сборки и предупреждает про 32-bit).
2. Разложить в `C:\mt35e_work\build\`:
   - `gui_entry.py`, `cli_entry.py`, `build_portable.py`, `README_WINDOWS_RU.txt`,
     `README_WINDOWS_EN.txt` из `packaging/windows/`;
   - папку `files/` с `README_FILES_RU.txt`, `README_FILES_EN.txt`, baseline, кандидатами и
     отчётами из `work/x0900001/`.
3. Исходники приложения — в `C:\mt35e-flasher\mt35e_flasher\`. Локальный `local_config.py`
   (gitignored) можно держать для запуска из исходников, но `build_portable.py` исключает
   `mt35e_flasher.local_config` из публичной сборки и проверяет PYZ после сборки.
4. Запустить: `C:\Python310\python.exe C:\mt35e_work\build\build_portable.py`.
5. Результат: `C:\mt35e_work\build\MT35E-Flasher-Windows-Portable.zip`.

## Проверка (выполнена на Windows 8.1, 02.01.2027)

**Исходники и тесты (32-bit Python 3.10.11):**
- `C:\Python310\python.exe -m unittest discover -s tests` →
  `Ran 271 tests in 155.160s — OK (skipped=3)`.
- 3 пропуска — тесты POSIX-заглушки J2534 (`test_j2534_stub`/`test_j2534_select` собирают `.so`);
  все 14 Tk-сценариев GUI прошли, включая `language_en`, `language_toggle`, `wizard_en`.
- `tests/test_power.py`: `test_real_windows_setthreadexecutionstate` — **ok** (реальный вызов
  `ctypes.windll.kernel32.SetThreadExecutionState` на 32-битном Python; остальные тесты — с моками).
- На macOS: `Ran 271 tests — OK (skipped=1)` (пропущен только тест Windows API).

**Чистая папка `C:\mt35e_work\clean_test_i18n\MT35E-Flasher-Windows` (из zip, без Python в PATH):**
- **Проверка PYZ:** `mt35e_flasher.local_config` отсутствует в GUI/CLI exe; `mt35e_flasher.i18n` и
  `mt35e_flasher.i18n_en` присутствуют (build_portable.py проверяет PYZ автоматически).
- `SHA256SUMS.txt`: 1976 файлов, расхождений 0.
- `CLI\MT35E-CLI.exe --lang en --help` — английская справка, 0 кириллических символов.
- `CLI\MT35E-CLI.exe --lang en finish --sim --vin W0L0TEST000000001 --shopcode T000000000
  --prog-date 2026-12-31 --post-check --baseline-dtc P0171,P0300,P0420` — английский вывод,
  `[OK] Verification passed — done`, 0 кириллических символов.
- `CLI\MT35E-CLI.exe finish --sim ...` без `--lang` — русский вывод, `[OK] Пост-проверка пройдена — выполнено`.
- `GUI\MT35E-Flasher.exe --sim --lang en` — процесс жив >7 с (Tkinter запускается), затем закрыт.
- `GUI\MT35E-Flasher.exe --sim` / GUI-сценарии `language_en`, `language_toggle`, `wizard_en` —
  английский интерфейс без русских остатков, переключатель сохраняет `settings.json`, полный
  sim-мастер прошивки и пост-проверка проходят на английском.
- `program --sim --post-check` (русский, 271 тест) и `postcheck --sim` — без регрессий; DTC после
  `31 08` в симуляторе сохраняются (как на реальном ЭБУ).

**Развёрнуто:** `C:\MT35E-Flasher-Windows\` обновлён из новой сборки с сохранением `backups/`,
`logs/`, `FLASH_PLAN.txt` и `SESSION_STATE_LOCAL.txt` (старая версия сохранена в
`C:\mt35e_work\MT35E-Flasher-Windows_prev_i18n`). Python/PyInstaller на «чистой» машине не
требуется; драйвер CHIPSOFT J2534 (или COM-порт) ставится отдельно.
