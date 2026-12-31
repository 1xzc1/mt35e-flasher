#!/usr/bin/env python3
"""Build local EGR-off candidates for x0900001 (no ECU access).

EGR off = target opening maps zeroed + all EGR DTC masks zeroed:
  * maps 0x724D0..0x725CE and 0x725CF..0x726CD (2 x 255 bytes, 17x15) -> 0x00
    (target EGR valve opening in 0xA0048B34, called from 0xA002A6F6)
  * P0400 var 0x0a/0x0b/0x0c: 0x72CA6, 0x72CA8, 0x72CAA -> 00 00
  * P1405 var 0x01/0x02:      0x72CFC, 0x72CFE -> 00 00
    (P0400 var 0x00 at 0x72CA4 is already 00 00 in stock)

Optional overlays:
  * fan profile (stage 1 ON≈108/off≈105 °C; stage 2 ON≈112/off≈109; stage 3/4 ON≈114/off≈111):
      0x73398/99 = 195/199, 0x7339A/9B = 200/204, 0x7339C/9D = 203/207, 0x7339E/9F = 203/207
  * E2: masks 0x72C6A, 0x72C6C, 0x72C6E, 0x72C70, 0x72CAC -> 00 00
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from mt35e_flasher.mt35e import (
    mt35e_calibration_checksum,
    mt35e_fix_calibration_checksum,
    mt35e_image_checksum,
    mt35e_stored_calibration_checksum,
)

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "work" / "x0900001"
STOCK = WORK / "x0900001_safe_baseline_480k.bin"

EGR_MAP_RANGES = ((0x724D0, 0x726CE),)  # [0x724D0, 0x726CE) = both 255-byte maps
EGR_MASK_WORDS = (0x72CA6, 0x72CA8, 0x72CAA, 0x72CFC, 0x72CFE)
E2_MASK_WORDS = (0x72C6A, 0x72C6C, 0x72C6E, 0x72C70, 0x72CAC)


def apply_egr_off(data: bytearray) -> None:
    for start, end in EGR_MAP_RANGES:
        data[start:end] = b"\x00" * (end - start)
    for off in EGR_MASK_WORDS:
        data[off : off + 2] = b"\x00\x00"


def apply_e2(data: bytearray) -> None:
    for off in E2_MASK_WORDS:
        data[off : off + 2] = b"\x00\x00"


def apply_fan(data: bytearray) -> None:
    # Table H pairs [off, on] for stages 1..4, calibrated to ECT display ≈
    # ((R-1)*3)//4 - 40 at warm D0000E09=194 (same model as stock stage 1).
    data[0x73398] = 195  # stage 1 OFF (≈105 °C), stock 199
    data[0x73399] = 199  # stage 1 ON  (≈108 °C), stock 203
    data[0x7339A] = 200  # stage 2 OFF (≈109 °C), stock 202
    data[0x7339B] = 204  # stage 2 ON  (≈112 °C), stock 206
    data[0x7339C] = 203  # stage 3 OFF (≈111 °C), stock 205
    data[0x7339D] = 207  # stage 3 ON  (≈114 °C), stock 209
    data[0x7339E] = 203  # stage 4 OFF (≈111 °C), stock 205
    data[0x7339F] = 207  # stage 4 ON  (≈114 °C), stock 209


def build(name: str, egr: bool, fan: bool, e2: bool) -> dict[str, object]:
    src = STOCK.read_bytes()
    data = bytearray(src)
    if egr:
        apply_egr_off(data)
    if fan:
        apply_fan(data)
    if e2:
        apply_e2(data)
    fixed = mt35e_fix_calibration_checksum(bytes(data))
    out = WORK / name
    out.write_bytes(fixed)
    diff = [i for i in range(len(src)) if src[i] != fixed[i]]
    res = {
        "file": name,
        "sha256": sha256(fixed).hexdigest(),
        "stored": mt35e_stored_calibration_checksum(fixed),
        "calc": mt35e_calibration_checksum(fixed),
        "sum31_02": mt35e_image_checksum(fixed),
        "diff_vs_stock": len(diff),
    }
    print(
        f"{name}: sha256={res['sha256']} cal={res['stored']:04X}/{res['calc']:04X} "
        f"31_02={res['sum31_02']:04X} diff_vs_stock={res['diff_vs_stock']}"
    )
    return res


def main() -> None:
    build("x0900001_egr_off_480k.bin", egr=True, fan=False, e2=False)
    build("x0900001_egr_off_fan108_105_480k.bin", egr=True, fan=True, e2=False)
    build("x0900001_e2_egr_off_480k.bin", egr=True, fan=False, e2=True)
    build("x0900001_e2_egr_off_fan108_105_480k.bin", egr=True, fan=True, e2=True)


if __name__ == "__main__":
    main()
