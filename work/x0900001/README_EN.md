# Working folder x0900001 — safe baseline

## Vehicle / software
- Opel Meriva A 1.6 Z16XEP, ECU Delphi/ACDelco MT35E
- Current software ID: `JY_FHWC_D06001_Z16XEP_x0900001`
- Hardware number: `12249823` (JY D06001)

## Files in this folder
- `x0900001_safe_baseline_480k.bin` — safe baseline, **byte-for-byte stock**.
- `checksum_report.txt` — `python -m mt35e_flasher checksum` report.

## Baseline check
- Size: 491 520 bytes (480 KiB)
- SHA-256: `ae8f800a752302ab2f6e2f29056af4303550316b5a6c177b4f1181e1df3db0a8`
- Calibration checksum: stored `0x8AC6`, calculated `0x8AC6`, marker `0xDC` — **OK**
- Transfer checksum `31 02`: `0x133E`

## Excluded from work
- TUN `X0700001` (`JY_FDMR...`) **is not used**: it is a different software version and is not suitable for the current ECU `x0900001`.
- There are no copies of X0700001 in the project working folder; files in `Downloads`/`Documents` were not deleted.

## Tune status
- Prepared a local **E2 (rear O2 sensor + catalyst)** file:
  `x0900001_e2_dk2_cat_480k.bin`
- Change report: `E2_REPORT.md`, checksum check: `e2_checksum_report.txt`.
- Found and confirmed from the live log the fan threshold (channel `D0001578`, table `H`, `0x73398`/`0x73399`):
  stock `199` (off ≈ 108 °C) / `203` (on ≈ 111 °C, displayed as 112 °C after 2 samples).
- Prepared a local candidate **E2 + fan ≈ 108 °C on / ≈ 105 °C off** (105 °C thermostat):
  `x0900001_e2_fan108_105_480k.bin` (table H `0x73398..0x7339F`: `C3 C7 C8 CC CB CF CB CF` = steps 1–4
  108/105 → 112/109 → 114/111 °C; checksum `0x7A6D`, `31 02 = 0x116D`,
  SHA-256 `6fd2dda154b50a98636e7162e92ca613d7408fa488a3639cd5dfaea7fb4983d3`).
- Report: `FAN_PATCH_REPORT.md`, checksum check: `fan108_105_checksum_report.txt`, threshold model: `fan_threshold_model.py`.
- **EGR off** (on a separate request; fuel/ignition timing were not touched):
  - zeroed 2 target EGR opening maps `0x724D0..0x725CE` and `0x725CF..0x726CD` (2×255 bytes, `0xA0048B34`);
  - zeroed all EGR DTC masks: P0400 var `0x0a/0x0b/0x0c` (`0x72CA6/8/A`) and P1405 var `0x01/0x02` (`0x72CFC/FE`);
  - built separate candidates (all with checksum OK, marker `0xDC`):
    - `x0900001_egr_off_480k.bin` — EGR off on stock; checksum `0x474C`, `31 02 = 0xF4D3`, SHA-256 `19e95faa…7abdf`;
    - `x0900001_egr_off_fan108_105_480k.bin` — EGR off + fan 108/105 → 112/109 → 114/111; checksum `0x3D42`, `31 02 = 0xF4AB`, SHA-256 `e3119678…e8844`;
    - `x0900001_e2_egr_off_480k.bin` — E2 + EGR off; checksum `0x40FD`, `31 02 = 0xF429`, SHA-256 `b90572a9…5e87`;
    - `x0900001_e2_egr_off_fan108_105_480k.bin` — E2 + EGR off + fan 108/105 → 112/109 → 114/111; checksum `0x36F3`, `31 02 = 0xF401`, SHA-256 `ba97d2df…64b3`;
  - report: `EGR_OFF_REPORT.md`, checksum check: `egr_off_checksum_report.txt`, build: `build_egr_candidates.py`.
- TwinPort / EVAP and fuel/ignition timing were **not changed**; steps 2–4 and the second channel (`0x733A8`) were not changed.
- Writing to the ECU is not performed at this stage.

## Real flashing 02.01.2027 (completed)
- Flashed candidate `x0900001_e2_egr_off_fan108_105_480k.bin` (E2 + EGR off + fan
  108/105 → 112/109 → 114/111 °C; SHA-256 `ba97d2df…64b3`, checksum `36F3`, `31 02 = F401`):
  `program` wrote all 1967 blocks, the ECU confirmed checksum `F401`; after `NRC 0x37` on the repeated
  `27 02`, the SPS tail was completed with the `finish` command (10.5 s pause + fast init fixed in the code),
  `3B 90/98/99` + `31 08` were executed, the `1A 80/90 + DTC` post-check passed, and the engine
  started. DTCs `P0170`, `P1700`, `P1612` remained as before (31 08 does not clear them).
- Details and logs: `backups/` on the work laptop; guide — in `README_RU.md` / `README_EN.md`.

## Next safe step
1. After a test drive, check Live data (EGR: live byte 58 near the closed value ~48–49,
   without P0400/P1405; fan: on ~108 °C / off ~105 °C) and DTCs.
2. Other candidates (`egr_off`, `e2_egr_off`, ...) were not written to the ECU; before any writing —
   separate confirmation, a backup and stable power.
