# Сборка портативного Windows-пакета MT35E Flasher

Пакет: `dist/windows/MT35E-Flasher-Windows-Portable.zip`
SHA-256 zip: `8b3a2823ceb0c02b919dfa6313a424055f34da273ba1fc2d849eebd8a06278ca`

## Что внутри
- `MT35E-Flasher-Windows/`
  - `GUI/MT35E-Flasher.exe` — GUI (PyInstaller onedir, оконный, Tkinter)
  - `CLI/MT35E-CLI.exe` — консольный интерфейс (PyInstaller onedir)
  - `FILES/` — стоковый baseline, 4 EGR-кандидата, E2/fan-кандидат, отчёты
  - `MT35E-GUI.bat`, `MT35E-Live.bat`, `MT35E-CLI.bat`
  - `README_WINDOWS.txt`, `SHA256SUMS.txt`, `LICENSE`

## Как пересобрать на Windows
1. Установить Python 3.10.11 (32-bit) и `pip install pyinstaller pyserial`.
2. Разложить в `C:\mt35e_work\build\`:
   - `gui_entry.py`, `cli_entry.py`, `build_portable.py`, `README_WINDOWS.txt` из `packaging/windows/`;
   - папку `files/` с `README_FILES.txt`, baseline, кандидатами и отчётами из `work/x0900001/`.
3. Исходники приложения — в `C:\mt35e-flasher\mt35e_flasher\`.
4. Запустить: `C:\Python310\python.exe C:\mt35e_work\build\build_portable.py`.
5. Результат: `C:\mt35e_work\build\MT35E-Flasher-Windows-Portable.zip`.

## Проверка (выполнена на Windows, 31.12.2026)
- Извлечён zip в чистую папку `C:\mt35e_clean_test`, `PATH=C:\Windows\System32` (без Python).
- `SHA256SUMS.txt`: 1974 файла, расхождений 0.
- `CLI\MT35E-CLI.exe checksum FILES\x0900001_egr_off_480k.bin` — КС OK (`474C`, `31 02=F4D3`).
- `CLI\MT35E-CLI.exe live --sim --count 1` — OK.
- `CLI\MT35E-CLI.exe program --sim FILES\x0900001_egr_off_480k.bin` — полная sim-последовательность OK (491520 байт, 1967 блоков, КС `F4D3`).
- `GUI\MT35E-Flasher.exe --sim` — процесс жив >4 с (Tkinter запускается), затем закрыт.
- Python/PyInstaller на «чистой» машине не требуется; драйвер CHIPSOFT J2534 (или COM-порт) ставится отдельно.
