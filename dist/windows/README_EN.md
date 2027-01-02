# Windows portable build

The portable build is not stored in the `main` branch (to keep the git history small).
It is published in **GitHub Releases**:

- Latest release: <https://github.com/1xzc1/mt35e-flasher/releases/latest>
- Release `v0.1.1`: <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.1>
- Previous release `v0.1.0`: <https://github.com/1xzc1/mt35e-flasher/releases/tag/v0.1.0>

## Files of release `v0.1.1` (02.01.2027)

| File | Size | SHA-256 |
|---|---:|---|
| `MT35E-Flasher-Windows-Portable.zip` | 18,325,314 bytes | `c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0` |
| `SHA256SUMS.txt` | 1976 files | — |
| `README_WINDOWS_RU.txt` | — | — |
| `README_WINDOWS_EN.txt` | — | — |

`main` keeps `SHA256SUMS.txt`, `README_WINDOWS_RU.txt` and `README_WINDOWS_EN.txt` for reference;
the zip itself is downloaded from Releases. Verify after download:

```powershell
Get-FileHash .\MT35E-Flasher-Windows-Portable.zip -Algorithm SHA256
```

Expected SHA-256 for `v0.1.1`:
`c757a0f3b73ebdc0c9e30a7b1dc95555fed5eb5e0f2e3a94e945cf11ef735ac0`.

What's new in `v0.1.1` compared to `v0.1.0`:
- bilingual RU/EN interface: **“🌐 English / 🌐 Русский”** button in the GUI, `--lang ru|en` and
  `MT35E_LANG` in the CLI, preference saved to `settings.json`;
- `27 02` timing fix (`NRC 0x37`): 10.5 s pause after reset, repeated fast init, safe retry only
  on `NRC 0x37`;
- new **`finish`** command (completes `3B 90/98/99` + `31 08` without erasing FLASH) and
  **`postcheck`** (read-only `1A 80/90 + DTC` check with `--baseline-dtc`);
- real flashing verified on a car on 02.01.2027; `31 08` does not clear pre-existing DTCs.

Build: Python 3.10.11 32-bit + PyInstaller. The public zip **does not include**
`mt35e_flasher.local_config` (PYZ check is performed by the build script; `i18n_en` is included in
the PYZ). Clean extraction: 1976 files, `SHA256SUMS.txt` — 0 mismatches.
