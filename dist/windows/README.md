# Windows portable build

Портативная сборка не хранится в ветке `main` (чтобы не раздувать историю git).
Она публикуется в **GitHub Releases**:

- Актуальный релиз: <https://github.com/1xzc1/mt35e-flasher/releases/latest>
- Релиз `v0.1.0`: <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.0>

## Файлы релиза `v0.1.0`

| Файл | Размер | SHA-256 |
|---|---:|---|
| `MT35E-Flasher-Windows-Portable.zip` | 18 181 264 байт | `2a8db71783794d070a347e9717641990f2d0e73a1bd4cf093afe53b5a8de0f64` |
| `SHA256SUMS.txt` | 1974 файла | — |
| `README_WINDOWS.txt` | — | — |

В `main` оставлены `SHA256SUMS.txt` и `README_WINDOWS.txt` для справки; сам zip скачивается
из раздела Releases. Проверка после скачивания:

```powershell
Get-FileHash .\MT35E-Flasher-Windows-Portable.zip -Algorithm SHA256
```

Ожидаемый SHA-256 для `v0.1.0`:
`2a8db71783794d070a347e9717641990f2d0e73a1bd4cf093afe53b5a8de0f64`.

Сборка: Python 3.10.11 32-bit + PyInstaller. В публичный zip **не входит**
`mt35e_flasher.local_config` (проверка PYZ выполняется сборщиком).
