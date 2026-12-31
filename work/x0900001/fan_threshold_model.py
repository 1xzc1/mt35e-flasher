#!/usr/bin/env python3
"""Offline model of the MT35E 2.1 (x0900001) cooling-fan stage-1 temperature thresholds.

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
    ``0xA007B3A8`` (file ``0x733A8``), same interpolation: rising uses the odd
    bytes, falling the even bytes.

* ``D000112A`` (offset added to the channel-A rising threshold) comes from a
  call to the table helper at CAL ``0xA007B3C0`` (file ``0x733C0``).  The
  helper index is at most 10 for any temperature difference (output of
  ``0xA004CB2E`` is clamped to 0xA00), and the bytes ``0x733C0..0x733CB`` are
  all zero, so this term is 0 for the whole operating range.

* Empirical mapping between the raw threshold ``R`` (units of the filtered
  coolant channel ``D0001578``, ~ (T+40)*4/3 + 1) and the OBD ECT display
  (``raw[39] - 40``) confirmed by the 2026-12-31 live log:
      display_ect(R) = ((R - 1) * 3) // 4 - 40
  Stock stage-1 pair (199, 203) -> fan OFF at 108 °C, ON at 111 °C
  (raw[39]=148 off, 151 on; 112 °C is reached two samples later).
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


def stage1_thresholds(data: bytes, e09: int = 194) -> dict[str, object]:
    h = pairs(data, H_OFF)
    l = pairs(data, L_OFF)
    x = pairs(data, X_OFF)
    # Stage 1 (index 0): rising uses odd byte (bit3=1), falling uses even byte.
    on_a = interp_threshold(l[0][1], h[0][1], e09)
    off_a = interp_threshold(l[0][0], h[0][0], e09)
    # Channel B (D0000C3F) uses table X directly (even byte = off, odd = on).
    return {
        "H": h,
        "L": l,
        "X": x,
        "A_on_raw": on_a,
        "A_off_raw": off_a,
        "A_on_ect": ect_display(on_a),
        "A_off_ect": ect_display(off_a),
        "B_on_raw": x[0][1],
        "B_off_raw": x[0][0],
    }


def main(argv: list[str]) -> int:
    for name in argv[1:]:
        data = Path(name).read_bytes()
        res = stage1_thresholds(data)
        print(f"{name}")
        print(f"  H pairs: {res['H']}")
        print(f"  L pairs: {res['L']}")
        print(f"  X pairs: {res['X']}")
        print(
            "  channel A stage1: ON raw={} (~{} °C ECT), OFF raw={} (~{} °C ECT)".format(
                res["A_on_raw"], res["A_on_ect"], res["A_off_raw"], res["A_off_ect"]
            )
        )
        for e09 in (174, 184, 194):
            r = stage1_thresholds(data, e09)
            print(
                f"    E09={e09}: ON raw={r['A_on_raw']} ({r['A_on_ect']} °C), "
                f"OFF raw={r['A_off_raw']} ({r['A_off_ect']} °C)"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
