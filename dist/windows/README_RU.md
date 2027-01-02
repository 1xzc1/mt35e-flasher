# Windows portable build

Портативная сборка не хранится в ветке `main` (чтобы не раздувать историю git).
Она публикуется в **GitHub Releases**:

- Актуальный релиз: <https://github.com/1xzc1/mt35e-flasher/releases/latest>
- Релиз `v0.1.1`: <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.1>
- Предыдущий релиз `v0.1.0`: <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.0>

## Файлы релиза `v0.1.1` (02.01.2027)

| Файл | Размер | SHA-256 |
|---|---:|---|
| `MT35E-Flasher-Windows-Portable.zip` | 18 325 314 байт | `c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0` |
| `SHA256SUMS.txt` | 1976 файлов | — |
| `README_WINDOWS_RU.txt` | — | — |
| `README_WINDOWS_EN.txt` | — | — |

В `main` оставлены `SHA256SUMS.txt`, `README_WINDOWS_RU.txt` и `README_WINDOWS_EN.txt` для справки;
сам zip скачивается из раздела Releases. Проверка после скачивания:

```powershell
Get-FileHash .\MT35E-Flasher-Windows-Portable.zip -Algorithm SHA256
```

Ожидаемый SHA-256 для `v0.1.1`:
`c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0`.

Что нового в `v0.1.1` относительно `v0.1.0`:
- двуязычный интерфейс RU/EN: кнопка **«🌐 English / 🌐 Русский»** в GUI, `--lang ru|en` и
  `MT35E_LANG` в CLI, сохранение выбора в `settings.json`;
- исправление тайминга `27 02` (`NRC 0x37`): пауза 10.5 с после сброса, повторный fast init,
  безопасный повтор только при `NRC 0x37`;
- новые команды **`finish`** (дозавершение `3B 90/98/99` + `31 08` без стирания FLASH) и
  **`postcheck`** (read-only проверка `1A 80/90 + DTC` с `--baseline-dtc`);
- реальная прошивка проверена на автомобиле 02.01.2027; `31 08` не очищает прежние DTC.

Сборка: Python 3.10.11 32-bit + PyInstaller. В публичный zip **не входит**
`mt35e_flasher.local_config` (проверка PYZ выполняется сборщиком; `i18n_en` в PYZ включён).
Чистая распаковка: 1976 файлов, `SHA256SUMS.txt` — расхождений 0.
