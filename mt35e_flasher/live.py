"""Read-only live data for MT35E 2.1 (KWP2000 ReadDataByLocalIdentifier 0x21 0x01).

The ECU answers ``21 01`` with a fixed 106-byte data block (plus the positive
response header ``61 01``).  The format below was recovered from the stock
``JY_FHWC_D06001_Z16XEP_x0900001`` image (function ``0xA003FD68`` builds the
fixed 31-byte prefix and then appends 71 entries from the diagnostic PID table
at ``0xA0068F90`` via the index list at ``0xA006704C``).

The channel names/scalings for the standard OBD-style PIDs were verified by
disassembling the corresponding getters in the stock firmware and checked
against the real frame captured from the car (ignition ON, engine OFF):

* ``0x05`` Engine coolant temperature -> byte 39, ``A - 40`` °C
* ``0x06`` Short term fuel trim bank 1 -> byte 82, ``(A - 128) * 100 / 128`` %
* ``0x0B`` Intake manifold absolute pressure -> byte 47, ``A`` kPa
* ``0x0C`` Engine speed -> bytes 32..33 BE, ``AB / 4`` rpm
* ``0x0D`` Vehicle speed -> byte 36, ``A`` km/h
* ``0x0E`` Timing advance -> byte 66, ``A / 2 - 64`` degrees
* ``0x0F`` Intake air temperature -> byte 41, ``A - 40`` °C
* ``0x10`` Mass air flow -> bytes 44..45 BE, ``AB / 100`` g/s
* ``0x11`` Throttle position -> byte 55, ``A * 100 / 255`` %

All functions in this module are strictly read-only: they only issue
``21 <local_id>`` requests through :class:`mt35e_flasher.kwp.KwpClient`.
"""

from __future__ import annotations
from .i18n import tr

import csv
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .kwp import KwpClient, KwpProtocolError, format_hex

LIVE_LOCAL_ID = 0x01
LIVE_FRAME_LEN = 106
LIVE_FIXED_PART_LEN = 31  # bytes before the 71-entry diagnostic table tail


@dataclass(frozen=True)
class LiveChannel:
    """One decoded channel inside the 106-byte ``21 01`` data block."""

    key: str
    title: str
    unit: str
    pid: str
    fmt: str
    csv_name: str


# Order is the display order in CLI/GUI tables.
LIVE_CHANNELS: tuple[LiveChannel, ...] = (
    LiveChannel("ect", "Охлаждающая жидкость (ECT)", "°C", "PID 0x05", ".0f", "ect_c"),
    LiveChannel("iat", "Воздух на впуске (IAT)", "°C", "PID 0x0F", ".0f", "iat_c"),
    LiveChannel("map", "Давление во впуске (MAP)", "кПа", "PID 0x0B", ".0f", "map_kpa"),
    LiveChannel("rpm", "Обороты двигателя (RPM)", "об/мин", "PID 0x0C", ".0f", "rpm"),
    LiveChannel("speed", "Скорость автомобиля", "км/ч", "PID 0x0D", ".0f", "speed_kmh"),
    LiveChannel("timing", "Угол опережения зажигания", "°", "PID 0x0E", ".1f", "timing_deg"),
    LiveChannel("maf", "Расход воздуха (MAF)", "г/с", "PID 0x10", ".2f", "maf_gps"),
    LiveChannel("tps", "Дроссельная заслонка (TPS)", "%", "PID 0x11", ".1f", "tps_pct"),
    LiveChannel("stft", "Краткосрочная коррекция (STFT)", "%", "PID 0x06", ".1f", "stft_pct"),
)
LIVE_CHANNEL_BY_KEY: dict[str, LiveChannel] = {ch.key: ch for ch in LIVE_CHANNELS}
LIVE_KEYS: tuple[str, ...] = tuple(ch.key for ch in LIVE_CHANNELS)

# CSV columns: wall clock + elapsed seconds + decoded channels + raw frame.
LIVE_CSV_HEADER: tuple[str, ...] = (
    "time",
    "elapsed_s",
    *(ch.csv_name for ch in LIVE_CHANNELS),
    "raw_hex",
)


@dataclass(frozen=True)
class LiveFrame:
    """One decoded ``21 01`` response (106 data bytes)."""

    raw: bytes
    values: dict[str, float]
    local_id: int = LIVE_LOCAL_ID

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", bytes(self.raw))

    @property
    def length(self) -> int:
        return len(self.raw)

    @property
    def complete(self) -> bool:
        return len(self.raw) == LIVE_FRAME_LEN

    def value(self, key: str) -> float | None:
        return self.values.get(key)

    def formatted(self, key: str) -> str:
        ch = LIVE_CHANNEL_BY_KEY[key]
        val = self.values.get(key)
        if val is None:
            return "—"
        return format(val, ch.fmt)

    def ect_c(self) -> float | None:
        return self.values.get("ect")

    def csv_row(self, *, wall_time: float | None = None, elapsed_s: float = 0.0) -> list[str]:
        ts = time.time() if wall_time is None else wall_time
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) + f".{int((ts % 1) * 1000):03d}"
        cells: list[str] = [stamp, f"{elapsed_s:.3f}"]
        for ch in LIVE_CHANNELS:
            val = self.values.get(ch.key)
            cells.append("" if val is None else format(val, ch.fmt))
        cells.append(self.raw.hex())
        return cells

    def summary_line(self) -> str:
        parts: list[str] = []
        for ch in LIVE_CHANNELS:
            parts.append(
                f"{tr(ch.title).split(' (')[0]}: {self.formatted(ch.key)} {tr(ch.unit)}".strip()
            )
        return " | ".join(parts)


def _be16(data: bytes, offset: int) -> float | None:
    if len(data) < offset + 2:
        return None
    return float(int.from_bytes(data[offset : offset + 2], "big"))


# Fan status in byte 19 of the 21 01 block: bit 0x10 = stage 1, 0x20/0x40/0x80
# = stages 2/3/4 (function 0xA004C8B0, D0001126 written by the fan state machine).
# Verified on the real car: fan ON when raw[19] & 0x10 (observed 0x11 = 1st stage).
FAN_STATUS_OFFSET = 19
FAN_STAGE_BITS: tuple[tuple[int, int], ...] = (
    (0x10, 1),
    (0x20, 2),
    (0x40, 3),
    (0x80, 4),
)


def fan_stage_from_byte(value: int) -> int:
    """Return fan stage 0..4 from byte 19 (highest active stage bit wins)."""
    stage = 0
    for mask, number in FAN_STAGE_BITS:
        if value & mask:
            stage = number
    return stage


def fan_stage_from_raw(raw: bytes) -> int:
    """Fan stage 0..4 decoded from a raw 21 01 frame (byte 19)."""
    if len(raw) <= FAN_STATUS_OFFSET:
        return 0
    return fan_stage_from_byte(raw[FAN_STATUS_OFFSET])


def fan_stage_title(stage: int) -> str:
    if stage <= 0:
        return tr("ВЫКЛ")
    return tr(f"ВКЛ · ступень {stage}")


@dataclass(frozen=True)
class FanEvent:
    """One fan stage transition detected in the live stream."""

    kind: str  # "on" | "off" | "up" | "down"
    stage: int
    previous_stage: int
    ect_c: float | None
    elapsed_s: float

    def describe(self) -> str:
        ect = f"ECT {self.ect_c:.0f} °C" if self.ect_c is not None else "ECT —"
        if self.kind == "on":
            return tr(f"ВКЛ (ступень {self.stage}) при {ect}")
        if self.kind == "off":
            return tr(f"ВЫКЛ при {ect} (была ступень {self.previous_stage})")
        if self.kind == "up":
            return tr(f"ступень {self.previous_stage} → {self.stage} при {ect}")
        return tr(f"ступень {self.previous_stage} → {self.stage} (снижение) при {ect}")


class FanDetector:
    """Track fan status and log ON/OFF temperatures while polling 21 01.

    Read-only state machine: feed each decoded raw frame; it returns a
    :class:`FanEvent` only when the stage in byte 19 changes.  The last
    switching temperatures are remembered for display (e.g. "вкл при 108 °C /
    выкл при 105 °C").
    """

    def __init__(self) -> None:
        self.stage = 0
        self.events: list[FanEvent] = []
        self.last_on_ect_c: float | None = None
        self.last_off_ect_c: float | None = None
        self.last_on_stage: int | None = None
        self.last_on_elapsed_s: float | None = None
        self.last_off_elapsed_s: float | None = None

    def update(self, raw: bytes, elapsed_s: float = 0.0) -> FanEvent | None:
        new_stage = fan_stage_from_raw(raw)
        old_stage = self.stage
        if new_stage == old_stage:
            return None
        ect_c: float | None = None
        if len(raw) >= 40:
            ect_c = float(raw[39] - 40)
        if old_stage == 0 and new_stage > 0:
            kind = "on"
            self.last_on_ect_c = ect_c
            self.last_on_stage = new_stage
            self.last_on_elapsed_s = elapsed_s
        elif new_stage == 0 and old_stage > 0:
            kind = "off"
            self.last_off_ect_c = ect_c
            self.last_off_elapsed_s = elapsed_s
        elif new_stage > old_stage:
            kind = "up"
        else:
            kind = "down"
        self.stage = new_stage
        event = FanEvent(
            kind=kind,
            stage=new_stage,
            previous_stage=old_stage,
            ect_c=ect_c,
            elapsed_s=elapsed_s,
        )
        self.events.append(event)
        return event

    def status_text(self) -> str:
        parts = [tr(f"Вентилятор: {fan_stage_title(self.stage)}")]
        if self.last_on_ect_c is not None:
            parts.append(tr(f"вкл при {self.last_on_ect_c:.0f} °C"))
        if self.last_off_ect_c is not None:
            parts.append(tr(f"выкл при {self.last_off_ect_c:.0f} °C"))
        if self.last_on_ect_c is None and self.last_off_ect_c is None:
            parts.append(tr("переходы ещё не зафиксированы"))
        return " · ".join(parts)


def decode_live_frame(data: bytes, *, local_id: int = LIVE_LOCAL_ID) -> LiveFrame:
    """Decode a ``21 01`` data block (106 bytes after the ``61 01`` header).

    Short/truncated blocks are accepted: channels whose bytes are absent are
    omitted from ``values`` and displayed as ``—``.
    """
    raw = bytes(data)
    values: dict[str, float] = {}
    if len(raw) >= 40:
        values["ect"] = float(raw[39] - 40)
    if len(raw) >= 42:
        values["iat"] = float(raw[41] - 40)
    if len(raw) >= 48:
        values["map"] = float(raw[47])
    if len(raw) >= 34:
        ab = _be16(raw, 32)
        if ab is not None:
            values["rpm"] = ab / 4.0
    if len(raw) >= 37:
        values["speed"] = float(raw[36])
    if len(raw) >= 67:
        values["timing"] = raw[66] / 2.0 - 64.0
    if len(raw) >= 46:
        ab = _be16(raw, 44)
        if ab is not None:
            values["maf"] = ab / 100.0
    if len(raw) >= 56:
        values["tps"] = raw[55] * 100.0 / 255.0
    if len(raw) >= 83:
        values["stft"] = (raw[82] - 128.0) * 100.0 / 128.0
    return LiveFrame(raw=raw, values=values, local_id=local_id)


def read_live_frame(client: KwpClient, local_id: int = LIVE_LOCAL_ID) -> LiveFrame:
    """Read and decode one live-data frame. Read-only (KWP service 0x21)."""
    data = client.read_data_by_local_id(local_id)
    if not data:
        raise KwpProtocolError(tr("пустой ответ ReadDataByLocalIdentifier"))
    return decode_live_frame(data, local_id=local_id)


def changed_offsets(previous: bytes | None, current: bytes) -> list[int]:
    """Byte positions that differ between two raw frames (for GUI highlight)."""
    if previous is None:
        return []
    return [i for i in range(min(len(previous), len(current))) if previous[i] != current[i]]


def format_frame_hex(data: bytes, *, width: int = 16) -> str:
    """Format a raw frame as a multi-line, offset-labelled hex dump."""
    lines: list[str] = []
    for off in range(0, len(data), width):
        chunk = data[off : off + width]
        lines.append(f"{off:02X}: {format_hex(chunk)}")
    return "\n".join(lines)


def format_changed_bytes(previous: bytes | None, current: bytes, *, limit: int = 24) -> str:
    """Human-readable list of changed byte positions, e.g. ``39: 3E→3F``."""
    if previous is None:
        return tr("ожидание следующего кадра для сравнения…")
    positions = changed_offsets(previous, current)
    if not positions:
        return tr("изменений нет")
    parts: list[str] = []
    for pos in positions[:limit]:
        old = previous[pos] if pos < len(previous) else None
        new = current[pos]
        if old is None:
            parts.append(f"{pos:02X}: —→{new:02X}")
        else:
            parts.append(f"{pos:02X}: {old:02X}→{new:02X}")
    if len(positions) > limit:
        parts.append(tr(f"… ещё {len(positions) - limit}"))
    return tr(f"изменилось байт: {len(positions)} — ") + ", ".join(parts)


# A buffered sample is (wall clock seconds, elapsed seconds, decoded frame).
LiveSample = tuple[float, float, LiveFrame]


def write_live_csv(
    path: str | Path,
    samples: Iterable[LiveSample],
    *,
    append: bool = False,
) -> int:
    """Save buffered live samples to CSV for later analysis.

    Columns match :data:`LIVE_CSV_HEADER` (timestamps, decoded channels and
    ``raw_hex`` of every 106-byte frame).  With ``append=True`` an existing
    non-empty file is extended without repeating the header.  Returns the
    number of samples written.
    """
    out = Path(path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    new_or_empty = (not out.exists()) or out.stat().st_size == 0
    mode = "a" if append else "w"
    count = 0
    with out.open(mode, newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if mode == "w" or new_or_empty:
            writer.writerow(LIVE_CSV_HEADER)
        for wall, elapsed, frame in samples:
            writer.writerow(frame.csv_row(wall_time=wall, elapsed_s=elapsed))
            count += 1
    return count


def format_live_table_line(frame: LiveFrame, *, wall_time: float | None = None) -> str:
    """One fixed-width CLI table row."""
    ts = time.time() if wall_time is None else wall_time
    stamp = time.strftime("%H:%M:%S", time.localtime(ts))
    cols: Iterable[str] = (
        f"{stamp:>8}",
        f"{frame.formatted('ect'):>7}",
        f"{frame.formatted('iat'):>7}",
        f"{frame.formatted('map'):>8}",
        f"{frame.formatted('rpm'):>8}",
        f"{frame.formatted('speed'):>6}",
        f"{frame.formatted('timing'):>7}",
        f"{frame.formatted('maf'):>8}",
        f"{frame.formatted('tps'):>7}",
        f"{frame.formatted('stft'):>7}",
    )
    return " ".join(cols)


LIVE_CLI_TABLE_HEADER = (
    f"{'Время':>8} {'ECT°C':>7} {'IAT°C':>7} {'MAP кПа':>8} {'RPM':>8} "
    f"{'Скор':>6} {'УОЗ°':>7} {'MAF г/с':>8} {'TPS %':>7} {'STFT %':>7}"
)
