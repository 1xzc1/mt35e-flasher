#!/usr/bin/env python3
"""Offline model of the MT35E 2.1 (x0900001) cooling-fan stage temperature thresholds.

Recovered from the stock image ``MT35E_2.1_stock_2026-12-31.bin``:

* ``0xA004CB2E`` computes the temperature-allowed fan stage from the filtered
  coolant temperature ``D0001578``.  Two branches run in parallel and the
  result is the maximum of both:

  - channel A (``D0001578``), tables H/L at CAL ``0xA007B398`` / ``0xA007B3A0``
    (file ``0x73398`` / ``0x733A0``), 4 pairs ``[off, on]``:
    H = [(199,203), (202,206), (205,209), (205,209)]
    L = [(181,184), (186,191), (191,195), (191,195)]
    ``D000113C`` bit 3 is always set after the first scheduler tick
    (``0xA004D3A6``), so rising transitions use the odd bytes ("on" column,
    CA36) and falling transitions use the even bytes ("off" column, C96A).
    The pair is interpolated from L to H by ``D0000E09`` in 174..194
    (194 = normal warm value).
  - channel B (``D0000C3F``, second temperature channel), table X at CAL
    ``0xA007B3A8`` (file ``0x733A8``), compared directly (even=off, odd=on);
    left at stock values as a high-temperature backup channel.

* ``D000112A`` (offset added to the channel-A rising threshold) is 0: the
  table helper at CAL ``0xA007B3C0`` (file ``0x733C0``) is indexed at most 10
  while bytes ``0x733C0..0x733CB`` are zeros.

* Empirical mapping between the raw threshold ``R`` (units of the filtered
  coolant channel ``D0001578``) and the OBD ECT display (``raw[39] - 40``)
  confirmed by the 2026-12-31 live log:
      display_ect(R) = ((R - 1) * 3) // 4 - 40
  Stock stage-1 pair (199, 203) -> fan OFF at 108 °C, ON at 111 °C
  (raw[39]=148 off, 151 on; 112 °C is reached two samples later).

Patched fan profile in ``x0900001_*fan108_105_480k.bin`` (table H):
  stage 1: off 195 (105 °C) / on 199 (108 °C)   [stock 199/203 = 108/111]
  stage 2: off 200 (109 °C) / on 204 (112 °C)   [stock 202/206 = 110/113]
  stage 3: off 203 (111 °C) / on 207 (114 °C)   [stock 205/209 = 113/116]
  stage 4: off 203 (111 °C) / on 207 (114 °C)   [stock 205/209 = 113/116]
This keeps the stock 3 °C hysteresis and shifts the stages down to the
requested 108/105 °C stage 1 and ~112/114 °C upper speeds (thermostat 105 °C).
"""

from __future__ import annotations

import sys
from pathlib import Path

H_OFF = 0x73398
L_OFF = 0x733A0
X_OFF = 0x733A8


def pairs(data: bytes, off: int) -> list[tuple[int, int]]:
    raw = data[off : off + 8]
    return [(raw[2 * i], raw[2 * i + 1]) for i in range(4)]


def interp_threshold(low: int, high: int, e09: int) -> int:
    """Exact integer interpolation used by 0xA004CA36 / 0xA004C96A."""
    if e09 <= 174:
        return low
    if e09 >= 194:
        return high
    ratio = ((e09 - 174) * 0x10000) // 20
    return low + ((ratio * (high - low)) >> 16)


def ect_display(raw_threshold: int) -> int:
    return ((raw_threshold - 1) * 3) // 4 - 40


def stage_thresholds(data: bytes, e09: int = 194) -> list[dict[str, int]]:
    h = pairs(data, H_OFF)
    l = pairs(data, L_OFF)
    out: list[dict[str, int]] = []
    for i in range(4):
        on_raw = interp_threshold(l[i][1], h[i][1], e09)
        off_raw = interp_threshold(l[i][0], h[i][0], e09)
        out.append(
            {
                "stage": i + 1,
                "on_raw": on_raw,
                "off_raw": off_raw,
                "on_ect": ect_display(on_raw),
                "off_ect": ect_display(off_raw),
            }
        )
    return out


def main(argv: list[str]) -> int:
    for name in argv[1:]:
        data = Path(name).read_bytes()
        print(f"{name}")
        print(f"  H pairs [off, on]: {pairs(data, H_OFF)}")
        print(f"  L pairs [off, on]: {pairs(data, L_OFF)}")
        print(f"  X pairs [off, on]: {pairs(data, X_OFF)}")
        for e09 in (174, 184, 194):
            st = stage_thresholds(data, e09)
            print(
                f"  E09={e09}: "
                + ", ".join(
                    f"S{s['stage']} ON {s['on_ect']}°C({s['on_raw']})/OFF {s['off_ect']}°C({s['off_raw']})"
                    for s in st
                )
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
