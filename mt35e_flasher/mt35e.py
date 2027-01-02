"""High-level MT35E 2.1 (Opel Meriva A, K-line) operations.

Only KWP2000 standard services are used here.  The proprietary programming
sequence of the real MT35E (erase/program kernel, security access, checksum)
is not publicly documented; the read/write routines below are therefore
"standard KWP2000" candidates which must be verified on a real ECU.
"""

from __future__ import annotations
from .i18n import tr

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Iterable, Sequence

from . import constants as c
from .firmware import format_size
from .kwp import (
    Dtc,
    KwpClient,
    KwpError,
    KwpProtocolError,
    NegativeResponseError,
    NoResponseError,
    format_hex,
)

log = logging.getLogger("mt35e")

# Publicly known parameters for the MT35E 2.1 K-line variant.
MT35E_FLASH_SIZE = 512 * 1024        # typical tuning file size (.bin)
MT35E_FLASH_MAX = 1024 * 1024        # AM29BL802CB is 8 Mbit = 1 MiB
MT35E_KLINE_BAUD = 10_400
MT35E_TARGET = 0x11                  # engine ECU on Opel K-line
MT35E_SOURCE = 0xF1                  # tester
# Flash base addresses to try with standard services.  These are candidates,
# not confirmed constants for the MT35E memory map.
MT35E_BASE_CANDIDATES = (0x80000000, 0xA0000000, 0x00000000)

IDENT_LABELS = {
    0x80: "ECU identification",
    0x81: "ECU identification 2",
    0x82: "ECU identification 3",
    0x83: "ECU identification 4",
    0x84: "ECU identification 5",
    0x85: "ECU identification 6",
    0x86: "ECU identification 7",
    0x87: "Part number",
    0x88: "Software version",
    0x89: "Software index",
    0x8A: "Hardware version",
    0x90: "VIN",
    0x91: "Hardware number",
    0x92: "Software number",
    0x93: "Calibration ID",
    0x94: "Calibration date",
    0x9B: "Serial / tester code",
}

DTC_READ_VARIANTS = ((0x02, 0xFF00), (0x00, 0xFF00), (0x02, 0xFFFF))

# ---------------------------------------------------------------------------
# Real MT35E 2.1 programming sequence (captured from GlobalTIS SPS, 31.12.2026)
# ---------------------------------------------------------------------------
MT35E_PROG_BASE = 0xA08000          # start address sent in each 0x36 block
MT35E_PROG_SIZE = 491520            # 0x78000 bytes (0xA08000..0xA7FFFF)
MT35E_PROG_BLOCK_SIZE = 250         # data bytes per TransferData (0x36) block
MT35E_PROG_BLOCKS = (MT35E_PROG_SIZE + MT35E_PROG_BLOCK_SIZE - 1) // MT35E_PROG_BLOCK_SIZE
MT35E_PROG_SEED = 0x1E31            # seed observed on the real ECU 27 01 (not used for the key)
MT35E_SECURITY_ALGO = 0x0C          # SPS script "27 0c": algorithm selector 0x0C
MT35E_SECURITY_CONST = 0x82E9       # constant of algorithm 0x0C (see mt35e_security_key)
# Minimum pause after the 11 01 reset before the repeated 27 01/02 sequence.
# Verified on the real ECU (02.01.2027): a 27 02 sent ~1 s after the reset is
# rejected with NRC 0x37 (requiredTimeDelayNotExpired); SPS waits before it.
MT35E_SECURITY_DELAY_S = 10.5
MT35E_DEFAULT_SHOPCODE = b"T000000000"  # written by SPS via 3B 98 (VIT2 shopcode)
# Internal calibration checksum verified by the ECU application:
# field at OBD-image offset 0x70000 = OBD address 0xA78000 = TriCore 0xA0078000.
MT35E_CAL_CHECKSUM_OFFSET = 0x70000
MT35E_CAL_CHECKSUM_SIZE = 2
MT35E_CAL_CHECKSUM_MARKER_OFFSET = 0x70002
MT35E_CAL_CHECKSUM_MARKER = 0xDC


class FlashError(Exception):
    pass


class FlashCancelled(FlashError):
    """Raised when the user cancels a long read/verify operation."""


def _check_cancel(cancel: CancelFn | None) -> None:
    if cancel is not None and cancel():
        raise FlashCancelled(tr("операция отменена пользователем"))


def _ascii_runs(data: bytes, min_len: int = 3) -> list[str]:
    runs: list[str] = []
    cur = bytearray()
    for b in data + b"\x00":
        if 0x20 <= b <= 0x7E:
            cur.append(b)
        else:
            if len(cur) >= min_len:
                text = cur.decode("ascii").strip()
                if text and any(ch.isalnum() for ch in text):
                    runs.append(text)
            cur.clear()
    return runs


def _decode_ident_80(data: bytes) -> str | None:
    """Decode the mixed binary/ASCII 0x80 record of a real MT35E 2.1 ECU.

    Layout observed on Opel Meriva A Z16XEP (D060015): VIN (17 ASCII bytes),
    tester/part strings, 'DEL', calibration/software strings such as
    ``D060015Z16XEP`` and a tester code (``POP3309``).
    """
    if len(data) < 20 or not all(0x20 <= b <= 0x7E for b in data[:17]):
        return None
    vin = data[:17].decode("ascii")
    if not vin[:3].upper().startswith("W0L"):
        return None
    return f"VIN {vin}; " + " | ".join(_ascii_runs(data[17:]))


def decode_ident_value(data: bytes, ident: int | None = None) -> str:
    if not data:
        return ""
    if ident == 0x80:
        decoded = _decode_ident_80(data)
        if decoded:
            return decoded
    if len(data) >= 2 and all(0x20 <= b <= 0x7E for b in data):
        return data.decode("ascii")
    return format_hex(data)


@dataclass
@dataclass(frozen=True)
class Ident80Info:
    """Decoded fields of the MT35E 1A 80 identification record."""

    raw: bytes
    vin: str | None = None
    shopcode: str | None = None
    programming_date: str | None = None


def parse_ident_80(data: bytes) -> Ident80Info:
    """Parse the mixed binary/ASCII MT35E 1A 80 record.

    Layout observed on a real Z16XEP MT35E 2.1 (before/after SPS):
      0..16   VIN (17 ASCII)
      17..26  shopcode (10 ASCII, written by 3B 98; e.g. T000000000)
      27      space
      28..30  programming date BCD YY MM DD (3B 99; e.g. 26 12 31 = 2026-12-31)
      31..    DEL ... calibration/software/tester strings
    """
    raw = bytes(data)
    vin: str | None = None
    if len(raw) >= 17 and all(0x20 <= b <= 0x7E for b in raw[:17]):
        text = raw[:17].decode("ascii")
        if text[:3].upper().startswith("W0L"):
            vin = text
    shopcode: str | None = None
    if len(raw) >= 27:
        part = raw[17:27]
        if all(0x20 <= b <= 0x7E for b in part):
            text = part.decode("ascii").strip()
            if len(text) == 10 and text.isalnum():
                shopcode = text
    programming_date: str | None = None
    if len(raw) >= 31:
        def _bcd(v: int) -> int | None:
            hi, lo = v >> 4, v & 0x0F
            if hi > 9 or lo > 9:
                return None
            return hi * 10 + lo

        yy, mm, dd = _bcd(raw[28]), _bcd(raw[29]), _bcd(raw[30])
        if yy is not None and mm is not None and dd is not None and 1 <= mm <= 12 and 1 <= dd <= 31:
            programming_date = f"20{yy:02d}-{mm:02d}-{dd:02d}"
    return Ident80Info(raw=raw, vin=vin, shopcode=shopcode, programming_date=programming_date)


@dataclass
class IdentificationResult:
    values: dict[int, bytes] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)

    @property
    def ident_80(self) -> Ident80Info | None:
        raw = self.values.get(0x80)
        return parse_ident_80(raw) if raw else None

    @property
    def shopcode(self) -> str | None:
        info = self.ident_80
        return info.shopcode if info is not None else None

    @property
    def programming_date(self) -> str | None:
        info = self.ident_80
        return info.programming_date if info is not None else None

    @property
    def vin(self) -> str | None:
        raw = self.values.get(0x90)
        if raw and len(raw) >= 17 and all(0x20 <= b <= 0x7E for b in raw[:17]):
            return raw[:17].decode("ascii")
        info = self.ident_80
        return info.vin if info is not None else None

    @property
    def looks_like_mt35e(self) -> bool:
        blob = b" ".join(self.values.values()).upper()
        if b"MT35" in blob or b"DELCO" in blob or b"DELPHI" in blob:
            return True
        # Real MT35E 0x80 record: "... DEL ... D060015Z16XEP ..." and VIN W0L...
        if b"DEL" in blob and (b"Z16XE" in blob or b"D0600" in blob):
            return True
        return False

    def lines(self) -> list[str]:
        out: list[str] = []
        for ident in sorted(self.values):
            label = IDENT_LABELS.get(ident, f"ID {ident:#04x}")
            shown = decode_ident_value(self.values[ident], ident)
            out.append(f"  0x{ident:02X} {label:<22} : {shown}  [{format_hex(self.values[ident])}]")
        if not self.values:
            out.append(tr("  (ЭБУ не вернул ни одного идентификатора штатными запросами 1A 80..9F)"))
        return out


def identify_ecu(
    client: KwpClient,
    ids: Iterable[int] | None = None,
    *,
    timeout_ms: int | None = None,
    progress: Callable[[int, int, bytes | None], None] | None = None,
) -> IdentificationResult:
    """Probe ReadEcuIdentification (0x1A) for each identifier; safe read-only."""
    id_list = list(ids) if ids is not None else list(range(0x80, 0xA0))
    result = IdentificationResult()
    for idx, ident in enumerate(id_list):
        try:
            value = client.read_identification(ident, timeout_ms=timeout_ms)
            result.values[ident] = value
            if progress:
                progress(idx + 1, len(id_list), value)
        except NegativeResponseError as exc:
            result.errors[ident] = f"NRC {exc.nrc:#04x}"
            if progress:
                progress(idx + 1, len(id_list), None)
        except NoResponseError as exc:
            result.errors[ident] = str(exc)
            if progress:
                progress(idx + 1, len(id_list), None)
            break
    return result


def read_dtc_auto(
    client: KwpClient, *, timeout_ms: int | None = None
) -> tuple[list[Dtc], tuple[int, int]]:
    """Try a few common variants of ReadDTCByStatus; return (dtcs, variant)."""
    last: Exception | None = None
    for status, group in DTC_READ_VARIANTS:
        try:
            return client.read_dtc_by_status(
                status=status, group=group, timeout_ms=timeout_ms
            ), (status, group)
        except NegativeResponseError as exc:
            last = exc
        except KwpProtocolError as exc:
            last = exc
    if last is not None:
        raise last
    raise FlashError(tr("не удалось прочитать коды неисправностей"))


# ---------------------------------------------------------------------------
# Real MT35E programming helpers
# ---------------------------------------------------------------------------
StepFn = Callable[[str], None]
ProgressFn = Callable[[int, int], None]
CancelFn = Callable[[], bool]


def _prog_step(step: StepFn | None, message: str) -> None:
    """Log and report completion of one protocol operation."""
    log.info("%s", message)
    if step is not None:
        step(message)


def mt35e_security_key(seed: int) -> bytes:
    """Compute the 27 02 key for a seed (SPS algorithm 0x0C, MT35E 2.1).

    Extracted from GlobalTIS SPS ``dllsecurity.dll``:
    ``CSecurity::SetSeedAndGetKey(seed, algo=0x010C, &key)`` runs a 4-step
    16-bit bytecode table entry 0x0C, which reduces to::

        key = ~(bswap16(seed) + 0x82E9) & 0xFFFF

    Verified against the real ECU: seed 0x1E31 -> key 0x4BF8 (27 02 accepted).
    The SPS utility script's ``27 0c`` entry is this algorithm selector, not a
    KWP2000 subfunction (the actual wire request is 27 01 / 27 02).
    """
    seed &= 0xFFFF
    swapped = ((seed & 0xFF) << 8) | (seed >> 8)
    key = (~(swapped + MT35E_SECURITY_CONST)) & 0xFFFF
    return key.to_bytes(2, "big")


def mt35e_image_checksum(data: bytes) -> int:
    """16-bit additive BYTE checksum returned by routine 31 02 (SPS: 0x133E).

    This is the transfer/protocol checksum over all 491 520 bytes.  It is NOT
    the internal calibration checksum stored in the image (see
    :func:`mt35e_calibration_checksum`).
    """
    return sum(data) & 0xFFFF


def mt35e_word_sum16(data: bytes) -> int:
    """Sum of little-endian 16-bit words over *data* modulo 65536."""
    if len(data) % 2:
        raise FlashError(tr("для 16-битной суммы нужна чётная длина данных"))
    total = 0
    for i in range(0, len(data), 2):
        total += data[i] | (data[i + 1] << 8)
    return total & 0xFFFF


def _require_prog_size(data: bytes) -> None:
    if len(data) != MT35E_PROG_SIZE:
        raise FlashError(
            tr(f"образ MT35E должен быть {MT35E_PROG_SIZE} байт (0x78000, 480 КиБ), получено {len(data)}")
        )


def mt35e_calibration_marker(data: bytes) -> int:
    """Format marker byte at offset 0x70002 (0xDC for MT35E 2.1)."""
    _require_prog_size(data)
    return data[MT35E_CAL_CHECKSUM_MARKER_OFFSET]


def mt35e_stored_calibration_checksum(data: bytes) -> int:
    """Stored internal checksum word at offset 0x70000 (little-endian)."""
    _require_prog_size(data)
    off = MT35E_CAL_CHECKSUM_OFFSET
    return int.from_bytes(data[off : off + MT35E_CAL_CHECKSUM_SIZE], "little")


def mt35e_calibration_checksum(data: bytes) -> int:
    """Internal calibration checksum expected for a 491 520-byte MT35E image.

    Extracted from the ECU application code at TriCore addresses 0xA28266
    (word-sum loop), 0xA2838C and 0xA286C0 (verification).  The word at
    OBD-image offset 0x70000 (OBD address 0xA78000, TriCore 0xA0078000) is a
    little-endian 16-bit checksum satisfying::

        checksum == sum16_le(all other 16-bit words of the 480 KiB image) mod 65536

    The ECU computes the sum over the whole image minus the stored word and
    compares the result with the stored word.  For the stock SPS image the
    stored checksum is 0x8AC6; byte at offset 0x70002 is the format marker
    0xDC.  Editing any other byte of the image changes the required checksum.
    """
    _require_prog_size(data)
    off = MT35E_CAL_CHECKSUM_OFFSET
    stored = int.from_bytes(data[off : off + MT35E_CAL_CHECKSUM_SIZE], "little")
    return (mt35e_word_sum16(data) - stored) & 0xFFFF


def mt35e_verify_calibration_checksum(data: bytes) -> bool:
    """Return True if the image has the MT35E 2.1 marker and a valid checksum.

    The ECU application (code at OBD addresses 0xA286C0 and 0xA2838C) accepts
    the stored checksum only when the marker byte at 0x70002 is 0xDC; any other
    marker sets the checksum-error flag (the only exception is the unrelated
    0xAA layout with a zero dword at offset 0x7803E, not supported here).
    """
    return (
        mt35e_calibration_marker(data) == MT35E_CAL_CHECKSUM_MARKER
        and mt35e_stored_calibration_checksum(data) == mt35e_calibration_checksum(data)
    )


def mt35e_fix_calibration_checksum(data: bytes) -> bytes:
    """Return image with the internal checksum at 0x70000 recalculated.

    Only byte offsets 0x70000..0x70001 are changed; the marker at 0x70002 must
    already be 0xDC (MT35E 2.1 calibration block format).
    """
    _require_prog_size(data)
    marker = mt35e_calibration_marker(data)
    if marker != MT35E_CAL_CHECKSUM_MARKER:
        raise FlashError(
            tr(f"неподдерживаемый формат калибровочного блока: маркер {marker:#04x} "
            f"по смещению {MT35E_CAL_CHECKSUM_MARKER_OFFSET:#x}, "
            f"ожидается {MT35E_CAL_CHECKSUM_MARKER:#04x} (MT35E 2.1)")
        )
    fixed = bytearray(data)
    off = MT35E_CAL_CHECKSUM_OFFSET
    new = mt35e_calibration_checksum(data)
    fixed[off : off + 2] = new.to_bytes(2, "little")
    return bytes(fixed)


def mt35e_bcd_date(value: date | datetime | str | bytes | None = None) -> bytes:
    """Encode a date as 4 BCD bytes YYYYMMDD (SPS wrote 20 26 12 31)."""
    if value is None:
        value = date.today()
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        if len(raw) != 4:
            raise ValueError("BCD date must be 4 bytes")
        return raw
    if isinstance(value, str):
        text = value.strip().replace(".", "-").replace("/", "-")
        if len(text) == 8 and text.isdigit():
            value = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        else:
            value = date.fromisoformat(text)
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        raise ValueError("unsupported date value")
    year, month, day = value.year, value.month, value.day
    if not (2000 <= year <= 2099):
        raise ValueError("year must be 2000..2099")

    def bcd(n: int) -> int:
        if not (0 <= n <= 99):
            raise ValueError(f"invalid BCD component {n}")
        return ((n // 10) << 4) | (n % 10)

    return bytes((bcd(year // 100), bcd(year % 100), bcd(month), bcd(day)))


def read_ecu_ident_80(client: KwpClient) -> Ident80Info:
    """Read and parse the 1A 80 record (VIN, shopcode, programming date)."""
    raw = client.read_identification(0x80)
    info = parse_ident_80(raw)
    if not info.shopcode and not info.vin:
        raise FlashError(
            tr("ответ 1A 80 не распознан как запись MT35E (нет VIN/shopcode); "
            f"получено {format_hex(raw[:32])}…")
        )
    return info


def read_ecu_shopcode(client: KwpClient) -> str:
    """Read the shopcode written by 3B 98 from the ECU 1A 80 identification record."""
    info = read_ecu_ident_80(client)
    if not info.shopcode:
        raise FlashError(
            tr("shopcode не найден в ответе 1A 80 (ожидались 10 ASCII-символов по смещению 17..26)")
        )
    return info.shopcode


def read_ecu_vin(client: KwpClient) -> str:
    """Read the 17-char VIN via 1A 90, falling back to the 1A 80 record."""
    try:
        raw = client.read_identification(0x90)
        if len(raw) >= 17 and raw[:3].upper() == b"W0L":
            vin = raw[:17].decode("ascii")
            return vin
    except Exception as exc:  # noqa: BLE001
        log.debug("1A 90 VIN read failed: %s", exc)
    try:
        raw = client.read_identification(0x80)
        if len(raw) >= 17 and raw[:3].upper() == b"W0L":
            return raw[:17].decode("ascii")
    except Exception as exc:  # noqa: BLE001
        log.debug("1A 80 VIN read failed: %s", exc)
    raise FlashError(tr("не удалось прочитать VIN (1A 90/1A 80); укажите VIN явно"))


def _check_session_response(resp: bytes, sub: int, title: str) -> None:
    if len(resp) < 2 or resp[0] != 0x50 or resp[1] != sub:
        raise KwpProtocolError(tr(f"{title}: неожиданный ответ {format_hex(resp)}"), resp)


def mt35e_unlock(
    client: KwpClient,
    *,
    reset: bool = True,
    step: StepFn | None = None,
    timeout_ms: int | None = None,
) -> bytes:
    """Safe non-destructive probe: 10 85 + 27 01/02 + optional 11 01 reset.

    Computes the 27 02 key dynamically for every 16-bit seed with the SPS
    algorithm 0x0C (no hard-coded key).  Does not call any routine that erases
    or writes memory.
    """
    old_long = client.long_format
    client.long_format = True
    try:
        resp = client.request(b"\x10\x85", timeout_ms=timeout_ms)
        _check_session_response(resp, 0x85, "StartDiagnosticSession 10 85")
        _prog_step(step, tr("Сессия 10 85 — выполнено"))

        resp = client.request(b"\x27\x01", timeout_ms=timeout_ms)
        if len(resp) != 4 or resp[0] != 0x67 or resp[1] != 0x01:
            raise KwpProtocolError(tr(f"27 01: неожиданный ответ {format_hex(resp)}"), resp)
        seed = int.from_bytes(resp[2:4], "big")
        _prog_step(step, tr(f"SecurityAccess 27 01: seed {format_hex(resp[2:4])} — выполнено"))

        key = mt35e_security_key(seed)
        resp = client.request(b"\x27\x02" + key, timeout_ms=timeout_ms)
        if len(resp) < 2 or resp[0] != 0x67 or resp[1] != 0x02:
            raise KwpProtocolError(tr(f"27 02: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr(f"SecurityAccess 27 02: ключ {format_hex(key)} принят — выполнено"))

        if reset:
            resp = client.request(b"\x11\x01", timeout_ms=timeout_ms)
            if not resp or resp[0] != 0x51:
                raise KwpProtocolError(tr(f"ECU reset 11 01: неожиданный ответ {format_hex(resp)}"), resp)
            _prog_step(step, tr("Сброс ЭБУ 11 01 — выполнено"))
        return key
    finally:
        client.long_format = old_long


def mt35e_read_flash(
    client: KwpClient,
    *,
    base: int = MT35E_PROG_BASE,
    size: int = MT35E_PROG_SIZE,
    block_size: int = MT35E_PROG_BLOCK_SIZE,
    reset: bool = True,
    step: StepFn | None = None,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    timeout_ms: int | None = None,
    block_timeout_ms: int | None = None,
    retries: int = 2,
) -> bytes:
    """Read MT35E 2.1 FLASH through OBD using the SPS/GM KWP2000 dialect.

    Sequence (read-only): 10 85, 27 01/02 (algorithm 0x0C), then repeated
    ``23 <addr:3> <size:1>`` (KWP2000 service 0x23 WITHOUT ALFID, exactly as
    ``CKwp2000ServiceCollection::ReadMemoryByAddress`` in SPS ``spsvcs.dll``).
    Verified on the real ECU on 31.12.2026: 250-byte reads match the stock
    SPS image byte-for-byte; response is ``0x63`` + data.  Optional ``11 01``
    reset at the end.
    """
    if base < 0 or base > 0xFFFFFF:
        raise FlashError(tr(f"адрес {base:#x} не помещается в 3 байта"))
    if size <= 0 or base + size > 0x1000000:
        raise FlashError(tr(f"некорректный диапазон чтения: {base:#x} + {size:#x}"))
    if not (1 <= block_size <= MT35E_PROG_BLOCK_SIZE):
        raise FlashError(tr(f"размер блока должен быть 1..{MT35E_PROG_BLOCK_SIZE}, получено {block_size}"))
    retries = max(0, int(retries))
    old_long = client.long_format
    old_auto_recover = client.auto_recover
    client.long_format = True
    # Allow a safe re-open only for the very first 10 85 (idle S2 expiry).
    # Once the programming session is open, a silent fast init would lose the
    # security state and break the remaining 1967 blocks; per-block timeouts
    # are retried in-place below.
    client.auto_recover = True
    try:
        resp = client.request(b"\x10\x85", timeout_ms=timeout_ms)
        _check_session_response(resp, 0x85, "StartDiagnosticSession 10 85")
        client.auto_recover = False
        _prog_step(step, tr("Сессия 10 85 — выполнено"))

        resp = client.request(b"\x27\x01", timeout_ms=timeout_ms)
        if len(resp) != 4 or resp[0] != 0x67 or resp[1] != 0x01:
            raise KwpProtocolError(tr(f"27 01: неожиданный ответ {format_hex(resp)}"), resp)
        seed = int.from_bytes(resp[2:4], "big")
        _prog_step(step, tr(f"SecurityAccess 27 01: seed {format_hex(resp[2:4])} — выполнено"))
        key = mt35e_security_key(seed)
        resp = client.request(b"\x27\x02" + key, timeout_ms=timeout_ms)
        if len(resp) < 2 or resp[0] != 0x67 or resp[1] != 0x02:
            raise KwpProtocolError(tr(f"27 02: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr(f"SecurityAccess 27 02: ключ {format_hex(key)} принят — выполнено"))

        data = bytearray()
        offset = 0
        blocks = 0
        block_timeout = block_timeout_ms if block_timeout_ms is not None else timeout_ms
        while offset < size:
            _check_cancel(cancel)
            chunk_len = min(block_size, size - offset)
            address = base + offset
            req = bytes([0x23]) + address.to_bytes(3, "big") + bytes([chunk_len])
            resp = None
            for attempt in range(retries + 1):
                try:
                    resp = client.request(req, timeout_ms=block_timeout)
                    break
                except NoResponseError:
                    if attempt >= retries:
                        raise FlashError(
                            tr(f"чтение {address:#08x} ({chunk_len} байт): нет ответа после "
                            f"{retries + 1} попыт(ок)")
                        )
            assert resp is not None
            if not resp or resp[0] != 0x63:
                raise KwpProtocolError(
                    tr(f"23 {address:#08x}: неожиданный ответ {format_hex(resp[:24])}"), resp
                )
            payload = resp[1:]
            if len(payload) != chunk_len:
                raise KwpProtocolError(
                    tr(f"23 {address:#08x}: ожидалось {chunk_len} байт, получено {len(payload)}"),
                    resp,
                )
            data.extend(payload)
            offset += chunk_len
            blocks += 1
            if progress:
                progress(offset, size)
        _prog_step(step, tr(f"Чтение FLASH: {size} байт, {blocks} блоков — выполнено"))

        if reset:
            resp = client.request(b"\x11\x01", timeout_ms=timeout_ms)
            if not resp or resp[0] != 0x51:
                raise KwpProtocolError(tr(f"ECU reset 11 01: неожиданный ответ {format_hex(resp)}"), resp)
            _prog_step(step, tr("Сброс ЭБУ 11 01 — выполнено"))
        return bytes(data)
    finally:
        client.long_format = old_long
        client.auto_recover = old_auto_recover


@dataclass
class MT35EProgrammingResult:
    elapsed_s: float
    checksum: int
    ecu_checksum: int
    blocks: int
    bytes_written: int
    vin: str
    shopcode: str
    prog_date: str

    def summary(self) -> str:
        return (
            tr(f"запись {self.bytes_written} байт ({self.blocks} блоков), "
            f"контрольная сумма {self.checksum:04X}, ЭБУ подтвердил {self.ecu_checksum:04X}, "
            f"время {self.elapsed_s:.1f} с")
        )


@dataclass
class MT35EFinishResult:
    elapsed_s: float
    vin: str
    shopcode: str
    prog_date: str

    def summary(self) -> str:
        return (
            tr(f"VIN {self.vin}, shopcode {self.shopcode}, "
            f"дата программирования {self.prog_date}, время {self.elapsed_s:.1f} с")
        )


def _normalize_mt35e_program_fields(
    vin: str | None,
    shopcode: bytes | str,
    prog_date: date | datetime | str | bytes | None,
    *,
    client: KwpClient | None = None,
) -> tuple[str, bytes, str, bytes, bytes, str]:
    if vin is None:
        if client is None:
            raise FlashError(tr("VIN не указан"))
        vin_text = read_ecu_vin(client)
    else:
        vin_text = str(vin).strip()
    try:
        vin_bytes = vin_text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise FlashError(tr("VIN должен быть ASCII")) from exc
    if len(vin_bytes) != 17:
        raise FlashError(tr(f"VIN должен быть длиной 17 символов, получено {len(vin_bytes)}"))
    if isinstance(shopcode, str):
        shop_text = shopcode
        shop_bytes = shopcode.encode("ascii")
    else:
        shop_bytes = bytes(shopcode)
        shop_text = shop_bytes.decode("ascii", "replace")
    if len(shop_bytes) != 10:
        raise FlashError(tr(f"код 3B 98 должен быть длиной 10 байт, получено {len(shop_bytes)}"))
    try:
        date_bytes = mt35e_bcd_date(prog_date)
    except ValueError as exc:
        raise FlashError(tr(f"некорректная дата программирования: {exc}")) from exc
    date_text = f"{date_bytes[0]:02X}{date_bytes[1]:02X}-{date_bytes[2]:02X}-{date_bytes[3]:02X}"
    return vin_text, vin_bytes, shop_text, shop_bytes, date_bytes, date_text


def _mt35e_reauth_after_reset(
    client: KwpClient,
    *,
    step: StepFn | None,
    step_timeout_ms: int,
    init_timeout_ms: int,
    retry_delay_s: float,
    attempts: int = 3,
) -> tuple[int, bytes]:
    """Repeat 27 01/02 after an ECU reset.

    The real MT35E rejects 27 02 with NRC 0x37 (requiredTimeDelayNotExpired)
    if SecurityAccess is requested too soon after the reset.  Only this NRC
    is retried (after waiting ``retry_delay_s`` and a fresh fast init); wrong
    keys or other errors abort immediately.
    """
    for attempt in range(1, attempts + 1):
        try:
            resp = client.request(b"\x27\x01", timeout_ms=step_timeout_ms)
            if len(resp) != 4 or resp[0] != 0x67 or resp[1] != 0x01:
                raise KwpProtocolError(
                    tr(f"27 01 (повторно): неожиданный ответ {format_hex(resp)}"), resp
                )
            seed = int.from_bytes(resp[2:4], "big")
            key = mt35e_security_key(seed)
            _prog_step(
                step, tr(f"SecurityAccess 27 01 (повторно): seed {format_hex(resp[2:4])} — выполнено")
            )
            resp = client.request(b"\x27\x02" + key, timeout_ms=step_timeout_ms)
            if len(resp) < 2 or resp[0] != 0x67 or resp[1] != 0x02:
                raise KwpProtocolError(
                    tr(f"27 02 (повторно): неожиданный ответ {format_hex(resp)}"), resp
                )
        except NegativeResponseError as exc:
            if exc.nrc == 0x37 and attempt < attempts:
                log.warning(
                    tr("27 02 (повторно): NRC 0x37 requiredTimeDelayNotExpired — "
                    "пауза %.1f с и повтор (попытка %d из %d)"),
                    retry_delay_s,
                    attempt,
                    attempts,
                )
                _prog_step(
                    step,
                    tr(f"SecurityAccess после сброса: ЭБУ просит паузу (NRC 0x37), "
                    f"ждём {retry_delay_s:.1f} с — выполнено"),
                )
                if retry_delay_s > 0:
                    time.sleep(retry_delay_s)
                client.start_communication("fast", timeout_ms=init_timeout_ms)
                _prog_step(step, tr("Fast Init перед повтором SecurityAccess — выполнено"))
                continue
            raise
        _prog_step(
            step,
            tr(f"Повторный SecurityAccess (seed {format_hex(seed.to_bytes(2, 'big'))}, "
            f"ключ {format_hex(key)}) — выполнено"),
        )
        return seed, key
    raise AssertionError("unreachable")


def _mt35e_finish_after_reset(
    client: KwpClient,
    *,
    vin_text: str,
    vin_bytes: bytes,
    shop_text: str,
    shop_bytes: bytes,
    date_bytes: bytes,
    step: StepFn | None,
    step_timeout_ms: int,
    init_timeout_ms: int,
    reauth_delay_s: float,
    busy_retries: int = 4,
) -> None:
    """Post-reset SPS tail: re-auth, 83 00/03, 3B 90/98/99, 82, 31 08, 82."""
    if reauth_delay_s > 0:
        _prog_step(
            step,
            tr(f"Пауза {reauth_delay_s:.1f} с после сброса перед повторным SecurityAccess…"),
        )
        time.sleep(reauth_delay_s)
        _prog_step(
            step, tr(f"Пауза {reauth_delay_s:.1f} с после сброса — выполнено")
        )
        # After the pause the ECU no longer answers 27 01 until K-line is
        # re-initialised; SPS also sends a fresh fast init right before re-auth.
        client.start_communication("fast", timeout_ms=init_timeout_ms)
        _prog_step(step, tr("Fast Init перед повторным SecurityAccess — выполнено"))
    _mt35e_reauth_after_reset(
        client,
        step=step,
        step_timeout_ms=step_timeout_ms,
        init_timeout_ms=init_timeout_ms,
        retry_delay_s=reauth_delay_s,
    )

    # 13. Timing parameters again.
    resp = client.request(b"\x83\x00", timeout_ms=step_timeout_ms)
    if len(resp) < 2 or resp[0] != 0xC3 or resp[1] != 0x00:
        raise KwpProtocolError(tr(f"83 00 (повторно): неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr("Тайминги 83 00 (повторно) — выполнено"))
    resp = client.request(b"\x83\x03\x00\xFE\x01\xFE\x00", timeout_ms=step_timeout_ms)
    if len(resp) < 2 or resp[0] != 0xC3 or resp[1] != 0x03:
        raise KwpProtocolError(tr(f"83 03 (повторно): неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr("Тайминги 83 03 (повторно) — выполнено"))

    # 14. Write VIN (3B 90), shopcode (3B 98), programming date (3B 99).
    resp = client.request(b"\x3B\x90" + vin_bytes, timeout_ms=step_timeout_ms)
    if len(resp) < 2 or resp[0] != 0x7B or resp[1] != 0x90:
        raise KwpProtocolError(tr(f"3B 90: неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr(f"Запись VIN 3B 90 ({vin_text}) — выполнено"))

    resp = client.request(b"\x3B\x98" + shop_bytes, timeout_ms=step_timeout_ms)
    if len(resp) < 2 or resp[0] != 0x7B or resp[1] != 0x98:
        raise KwpProtocolError(tr(f"3B 98: неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr(f"Запись кода 3B 98 ({shop_text}) — выполнено"))

    resp = client.request(b"\x3B\x99" + date_bytes, timeout_ms=step_timeout_ms)
    if len(resp) < 2 or resp[0] != 0x7B or resp[1] != 0x99:
        raise KwpProtocolError(tr(f"3B 99: неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr(f"Запись даты 3B 99 ({format_hex(date_bytes)}) — выполнено"))

    # 15. Stop communication, fast init, final routine 31 08, stop again.
    resp = client.request(b"\x82", timeout_ms=step_timeout_ms)
    if not resp or resp[0] != 0xC2:
        raise KwpProtocolError(tr(f"82: неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr("Остановка обмена 82 — выполнено"))
    client.start_communication("fast", timeout_ms=init_timeout_ms)
    _prog_step(step, tr("Fast Init перед рутиной 31 08 — выполнено"))

    resp = client.request(b"\x31\x08", timeout_ms=step_timeout_ms, busy_retries=busy_retries)
    if len(resp) < 2 or resp[0] != 0x71 or resp[1] != 0x08:
        raise KwpProtocolError(tr(f"31 08: неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr("Рутина 31 08 — выполнено"))

    resp = client.request(b"\x82", timeout_ms=step_timeout_ms)
    if not resp or resp[0] != 0xC2:
        raise KwpProtocolError(tr(f"82 (финал): неожиданный ответ {format_hex(resp)}"), resp)
    _prog_step(step, tr("Финальная остановка обмена 82 — выполнено"))


def mt35e_finish_programming(
    client: KwpClient,
    *,
    vin: str | None = None,
    shopcode: bytes | str = MT35E_DEFAULT_SHOPCODE,
    prog_date: date | datetime | str | bytes | None = None,
    step: StepFn | None = None,
    step_timeout_ms: int = 5000,
    reset_delay_s: float = 0.8,
    init_timeout_ms: int = 6000,
    reauth_delay_s: float = MT35E_SECURITY_DELAY_S,
    busy_retries: int = 4,
) -> MT35EFinishResult:
    """Complete the SPS sequence after 31 02 already confirmed the FLASH.

    Does NOT erase or rewrite FLASH.  Performs a clean reset + fast init,
    waits out the post-reset SecurityAccess delay, re-authenticates, sends
    83 00/03, writes VIN/Shopcode/date (3B 90/98/99), stops communication,
    runs fast init, routine 31 08 (with busy retries) and stops again.
    """
    vin_text, vin_bytes, shop_text, shop_bytes, date_bytes, date_text = (
        _normalize_mt35e_program_fields(vin, shopcode, prog_date, client=client)
    )
    old_long = client.long_format
    old_auto_recover = client.auto_recover
    client.long_format = True
    client.auto_recover = False
    started = time.monotonic()
    try:
        if not client.comm_active:
            client.start_communication("fast", timeout_ms=init_timeout_ms)
        resp = client.request(b"\x11\x01", timeout_ms=step_timeout_ms)
        if not resp or resp[0] != 0x51:
            raise KwpProtocolError(tr(f"11 01: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr("Сброс ЭБУ 11 01 перед завершением — выполнено"))
        if reset_delay_s > 0:
            time.sleep(reset_delay_s)
        client.start_communication("fast", timeout_ms=init_timeout_ms)
        _prog_step(step, tr("Fast Init после сброса — выполнено"))
        _mt35e_finish_after_reset(
            client,
            vin_text=vin_text,
            vin_bytes=vin_bytes,
            shop_text=shop_text,
            shop_bytes=shop_bytes,
            date_bytes=date_bytes,
            step=step,
            step_timeout_ms=step_timeout_ms,
            init_timeout_ms=init_timeout_ms,
            reauth_delay_s=reauth_delay_s,
            busy_retries=busy_retries,
        )
        return MT35EFinishResult(
            elapsed_s=time.monotonic() - started,
            vin=vin_text,
            shopcode=shop_text,
            prog_date=date_text,
        )
    finally:
        client.auto_recover = old_auto_recover
        client.long_format = old_long


def mt35e_program_flash(
    client: KwpClient,
    image: bytes,
    *,
    vin: str | None = None,
    shopcode: bytes | str = MT35E_DEFAULT_SHOPCODE,
    prog_date: date | datetime | str | bytes | None = None,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    step: StepFn | None = None,
    step_timeout_ms: int = 5000,
    block_timeout_ms: int = 5000,
    reset_delay_s: float = 0.8,
    reauth_delay_s: float = MT35E_SECURITY_DELAY_S,
    init_timeout_ms: int = 6000,
    voltage_check: Callable[[], object] | None = None,
) -> MT35EProgrammingResult:
    """Flash a 491 520-byte MT35E 2.1 image using the sequence captured from SPS.

    The routine performs the complete, confirmed sequence: 10 85, 27 01/02,
    31 FD, 83 00/03, 31 01 (erase), 34, 1967 x 36 (3-byte address + 250 bytes),
    37, 31 02 (ECU checksum), two 11 01 resets with fast init, re-auth,
    3B 90/98/99 (VIN/shopcode/date), 82, fast init, 31 08, 82.

    ``step`` is called after every completed operation.  The image is checked
    against the ECU checksum from routine 31 02 before resetting the ECU.
    """
    data = bytes(image)
    if len(data) != MT35E_PROG_SIZE:
        raise FlashError(
            tr(f"образ MT35E должен быть {MT35E_PROG_SIZE} байт (0x78000, 480 КиБ), "
            f"получено {len(data)}")
        )
    marker = mt35e_calibration_marker(data)
    if marker != MT35E_CAL_CHECKSUM_MARKER:
        raise FlashError(
            tr(f"неподдерживаемый формат образа: маркер {marker:#04x} по смещению "
            f"{MT35E_CAL_CHECKSUM_MARKER_OFFSET:#x}, ожидается {MT35E_CAL_CHECKSUM_MARKER:#04x} "
            "(MT35E 2.1)")
        )
    if not mt35e_verify_calibration_checksum(data):
        stored = mt35e_stored_calibration_checksum(data)
        expected = mt35e_calibration_checksum(data)
        raise FlashError(
            tr(f"внутренняя контрольная сумма образа не совпадает: в файле {stored:04X}, "
            f"расчёт {expected:04X} (поле 2 байта LE по смещению {MT35E_CAL_CHECKSUM_OFFSET:#x}); "
            "исправьте: python -m mt35e_flasher checksum FILE --fix -o FIXED.bin")
        )
    vin_text, vin_bytes, shop_text, shop_bytes, date_bytes, date_text = (
        _normalize_mt35e_program_fields(vin, shopcode, prog_date, client=client)
    )

    expected_checksum = mt35e_image_checksum(data)
    old_long = client.long_format
    old_auto_recover = client.auto_recover
    client.long_format = True
    # Allow the safe automatic re-open only for the very first 10 85 request
    # (in case the diagnostic session expired while idle).  Once the
    # programming session starts, a silent re-init would lose the security
    # state and is never acceptable, so recovery is disabled below.
    client.auto_recover = True
    started = time.monotonic()
    try:
        # 1. Extended diagnostic session (the real ECU rejects 0x89; SPS uses 0x85).
        resp = client.request(b"\x10\x85", timeout_ms=step_timeout_ms)
        _check_session_response(resp, 0x85, "StartDiagnosticSession 10 85")
        client.auto_recover = False
        _prog_step(step, tr("Сессия 10 85 — выполнено"))

        # 2. Security access: key computed dynamically from the received seed.
        resp = client.request(b"\x27\x01", timeout_ms=step_timeout_ms)
        if len(resp) != 4 or resp[0] != 0x67 or resp[1] != 0x01:
            raise KwpProtocolError(tr(f"27 01: неожиданный ответ {format_hex(resp)}"), resp)
        seed = int.from_bytes(resp[2:4], "big")
        _prog_step(step, tr(f"SecurityAccess 27 01: seed {format_hex(resp[2:4])} — выполнено"))
        key = mt35e_security_key(seed)
        resp = client.request(b"\x27\x02" + key, timeout_ms=step_timeout_ms)
        if len(resp) < 2 or resp[0] != 0x67 or resp[1] != 0x02:
            raise KwpProtocolError(tr(f"27 02: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr(f"SecurityAccess 27 02: ключ {format_hex(key)} принят — выполнено"))

        # 3. Routine 31 FD.
        client.start_routine_by_local_id(0xFD, timeout_ms=step_timeout_ms)
        _prog_step(step, tr("Рутина 31 FD — выполнено"))

        # 4. Timing parameters.
        resp = client.request(b"\x83\x00", timeout_ms=step_timeout_ms)
        if len(resp) < 2 or resp[0] != 0xC3 or resp[1] != 0x00:
            raise KwpProtocolError(tr(f"83 00: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr("Тайминги 83 00 — выполнено"))
        resp = client.request(b"\x83\x03\x00\xFE\x01\xFE\x00", timeout_ms=step_timeout_ms)
        if len(resp) < 2 or resp[0] != 0xC3 or resp[1] != 0x03:
            raise KwpProtocolError(tr(f"83 03: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr("Тайминги 83 03 — выполнено"))

        # 5. Last-moment supply check immediately before erase (after backup,
        # 11 01/fast init and any 10–13 minute pause).
        if voltage_check is not None:
            voltage_check()
            _prog_step(step, tr("Проверка напряжения перед 31 01 — выполнено"))
        # Routine 31 01 (erase).
        client.start_routine_by_local_id(0x01, timeout_ms=step_timeout_ms)
        _prog_step(step, tr("Рутина 31 01 (стирание) — выполнено"))

        # 6. RequestDownload: bare 34 -> 74 FF.
        resp = client.request(b"\x34", timeout_ms=step_timeout_ms)
        if not resp or resp[0] != 0x74:
            raise KwpProtocolError(tr(f"34: неожиданный ответ {format_hex(resp)}"), resp)
        _prog_step(step, tr(f"RequestDownload 34 — выполнено (ответ {format_hex(resp)})"))

        # 7. TransferData: 0x36 + 3-byte address + 250 data bytes (last 20).
        offset = 0
        block_count = 0
        while offset < len(data):
            _check_cancel(cancel)
            chunk = data[offset : offset + MT35E_PROG_BLOCK_SIZE]
            address = MT35E_PROG_BASE + offset
            if address > 0xFFFFFF:
                raise FlashError(tr(f"адрес {address:#x} не помещается в 3 байта"))
            extra = client.download_block(
                address.to_bytes(3, "big") + chunk, timeout_ms=block_timeout_ms
            )
            if extra:
                log.debug(tr("0x36 ответ содержит дополнительные байты: %s"), format_hex(extra))
            offset += len(chunk)
            block_count += 1
            if progress:
                progress(offset, len(data))
        _prog_step(
            step,
            tr(f"TransferData 36: {len(data)} байт, {block_count} блоков — выполнено"),
        )

        # 8. RequestTransferExit 37.
        client.request_transfer_exit(timeout_ms=block_timeout_ms)
        _prog_step(step, tr("RequestTransferExit 37 — выполнено"))

        # 9. Routine 31 02 -> ECU returns 2-byte additive checksum (SPS: 13 3E).
        extra = client.start_routine_by_local_id(0x02, timeout_ms=step_timeout_ms)
        if len(extra) < 2:
            raise KwpProtocolError(tr("31 02 не вернула контрольную сумму"), extra)
        ecu_checksum = int.from_bytes(extra[:2], "big")
        if ecu_checksum != expected_checksum:
            raise FlashError(
                tr(f"контрольная сумма не совпала: ЭБУ {ecu_checksum:#06x}, образ {expected_checksum:#06x}")
            )
        _prog_step(
            step,
            tr(f"Рутина 31 02 (проверка) — выполнено, контрольная сумма {ecu_checksum:04X}"),
        )

        # 10-11. Reset, fast init, reset again, fast init (exactly as SPS).
        for reset_title, init_title in (
            (tr("Сброс ЭБУ 11 01 — выполнено"), tr("Fast Init после сброса — выполнено")),
            (tr("Повторный сброс ЭБУ 11 01 — выполнено"), tr("Fast Init (повторно) — выполнено")),
        ):
            resp = client.request(b"\x11\x01", timeout_ms=step_timeout_ms)
            if not resp or resp[0] != 0x51:
                raise KwpProtocolError(tr(f"11 01: неожиданный ответ {format_hex(resp)}"), resp)
            _prog_step(step, reset_title)
            if reset_delay_s > 0:
                time.sleep(reset_delay_s)
            client.start_communication("fast", timeout_ms=init_timeout_ms)
            _prog_step(step, init_title)

        # 12-15. Pause after reset (real ECU NRC 0x37 otherwise), re-auth,
        # 83 00/03, 3B 90/98/99, 82, fast init, 31 08, 82.
        _mt35e_finish_after_reset(
            client,
            vin_text=vin_text,
            vin_bytes=vin_bytes,
            shop_text=shop_text,
            shop_bytes=shop_bytes,
            date_bytes=date_bytes,
            step=step,
            step_timeout_ms=step_timeout_ms,
            init_timeout_ms=init_timeout_ms,
            reauth_delay_s=reauth_delay_s,
        )

        return MT35EProgrammingResult(
            elapsed_s=time.monotonic() - started,
            checksum=expected_checksum,
            ecu_checksum=ecu_checksum,
            blocks=block_count,
            bytes_written=offset,
            vin=vin_text,
            shopcode=shop_text,
            prog_date=date_text,
        )
    finally:
        client.auto_recover = old_auto_recover
        client.long_format = old_long


# ---------------------------------------------------------------------------
# Flash reading
# ---------------------------------------------------------------------------


def read_flash_rba(
    client: KwpClient,
    base: int,
    size: int,
    *,
    alfid: int = 0x44,
    chunk_size: int = 60,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    pause_s: float = 0.0,
) -> bytes:
    """Read flash with ReadMemoryByAddress (0x23), chunk by chunk."""
    if not (1 <= chunk_size <= 254):
        raise ValueError("chunk_size must be 1..254")
    out = bytearray()
    while len(out) < size:
        _check_cancel(cancel)
        n = min(chunk_size, size - len(out))
        addr = base + len(out)
        data = client.read_memory_by_address(addr, n, alfid=alfid)
        if len(data) == 0:
            raise FlashError(tr(f"0x23 вернул 0 байт по адресу {addr:#x}"))
        if len(data) > n:
            data = data[:n]
        out += data
        if progress:
            progress(len(out), size)
        if pause_s:
            time.sleep(pause_s)
    if len(out) != size:
        raise FlashError(tr(f"прочитано {len(out)} из {size} байт"))
    return bytes(out)


def read_flash_upload(
    client: KwpClient,
    base: int,
    size: int,
    *,
    alfid: int = 0x44,
    dfi: int = 0x00,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    block_timeout_ms: int = 5000,
) -> bytes:
    """Read flash with RequestUpload (0x35) + TransferData (0x36) + Exit (0x37)."""
    max_block = client.request_upload(base, size, alfid=alfid, dfi=dfi)
    # A KWP2000 K-line message payload is at most 255 bytes (SID + data),
    # so at most 254 data bytes can arrive in a 0x76 response.
    data_per_block = max(1, min(254, max_block - 1))
    log.info(tr("RequestUpload OK: maxNumberOfBlockLength=%d -> по %d байт"), max_block, data_per_block)
    out = bytearray()
    try:
        while len(out) < size:
            _check_cancel(cancel)
            block = client.upload_block(timeout_ms=block_timeout_ms)
            if not block:
                raise FlashError(tr(f"0x36 вернул пустой блок на смещении {len(out):#x}"))
            remaining = size - len(out)
            if len(block) > remaining:
                block = block[:remaining]
            out += block
            if progress:
                progress(len(out), size)
    finally:
        # Always try to finish the transfer cleanly.
        try:
            client.request_transfer_exit(timeout_ms=block_timeout_ms)
        except Exception as exc:  # noqa: BLE001 - best effort
            log.debug(tr("RequestTransferExit после upload: %s"), exc)
    if len(out) != size:
        raise FlashError(tr(f"прочитано {len(out)} из {size} байт"))
    return bytes(out)


@dataclass
class ReadResult:
    data: bytes
    base: int
    method: str
    elapsed_s: float


def read_flash(
    client: KwpClient,
    size: int = MT35E_FLASH_SIZE,
    *,
    base: int | None = None,
    method: str = "auto",
    bases: Sequence[int] = MT35E_BASE_CANDIDATES,
    alfid: int = 0x44,
    chunk_size: int = 60,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
) -> ReadResult:
    """Read a full flash image using standard KWP2000 candidates.

    method: "auto" (try upload then 0x23 per base), "upload", "rba".
    Raises FlashError with details of every failed attempt.
    """
    if method not in ("auto", "upload", "rba"):
        raise ValueError("method must be auto, upload or rba")
    candidates = [base] if base is not None else list(bases)
    methods = ["upload", "rba"] if method == "auto" else [method]
    failures: list[str] = []
    for addr in candidates:
        for m in methods:
            started = time.monotonic()
            log.info(tr("Чтение FLASH: метод=%s, база=%#x, размер=%d"), m, addr, size)
            try:
                if m == "upload":
                    data = read_flash_upload(
                        client, addr, size, alfid=alfid, progress=progress, cancel=cancel
                    )
                else:
                    data = read_flash_rba(
                        client, addr, size, alfid=alfid, chunk_size=chunk_size, progress=progress, cancel=cancel
                    )
                return ReadResult(data=data, base=addr, method=m, elapsed_s=time.monotonic() - started)
            except NegativeResponseError as exc:
                msg = f"{m} @ {addr:#x}: NRC {exc.nrc:#04x} ({exc})"
                log.info(tr("Не вышло: %s"), msg)
                failures.append(msg)
            except NoResponseError as exc:
                msg = tr(f"{m} @ {addr:#x}: нет ответа ({exc})")
                log.info(tr("Не вышло: %s"), msg)
                failures.append(msg)
            except FlashCancelled:
                raise
            except (KwpError, FlashError, ValueError) as exc:
                msg = f"{m} @ {addr:#x}: {exc}"
                log.info(tr("Не вышло: %s"), msg)
                failures.append(msg)
    detail = "\n  ".join(failures) if failures else tr("нет попыток")
    raise FlashError(
        tr("Не удалось прочитать FLASH штатными сервисами KWP2000.\n"
        "Вероятно, MT35E 2.1 требует проприетарную последовательность/ядро.\n"
        "Подробности попыток:\n  ") + detail
    )


# ---------------------------------------------------------------------------
# Flash writing (experimental!)
# ---------------------------------------------------------------------------
def run_pre_steps(client: KwpClient, steps: Sequence[str] | None, *, timeout_ms: int | None = None) -> None:
    """Run user-supplied steps before flashing.

    Each step is either a hex KWP2000 request (``"10 85"``, ``"31 01 FF 00"``)
    or ``sleep:<ms>``.  Every request must get a positive response.
    """
    for step in steps or []:
        text = step.strip()
        if not text:
            continue
        low = text.lower()
        if low.startswith("sleep:") or low.startswith("wait:"):
            ms = int(text.split(":", 1)[1].strip(), 0)
            log.info(tr("Пауза %d мс"), ms)
            time.sleep(max(0, ms) / 1000.0)
            continue
        req = bytes.fromhex(text.replace(" ", "").replace(",", "").replace("0x", ""))
        if not req:
            continue
        resp = client.request(req, timeout_ms=timeout_ms)
        log.info("Pre-step OK: %s -> %s", format_hex(req), format_hex(resp))


def write_flash_download(
    client: KwpClient,
    base: int,
    data: bytes,
    *,
    alfid: int = 0x44,
    dfi: int = 0x00,
    pre_steps: Sequence[str] | None = None,
    post_steps: Sequence[str] | None = None,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    block_timeout_ms: int = 5000,
    step_timeout_ms: int | None = None,
) -> None:
    """Write flash with RequestDownload (0x34) + TransferData (0x36) + Exit.

    EXPERIMENTAL: no erase routine or security access is done unless supplied
    via pre_steps.  A real MT35E may reject this or, worse, erase flash and
    fail mid-way.  Only run with a verified backup and on a bench ECU.
    """
    if not data:
        raise ValueError("empty firmware")
    run_pre_steps(client, pre_steps, timeout_ms=step_timeout_ms)
    _check_cancel(cancel)
    max_block = client.request_download(base, len(data), alfid=alfid, dfi=dfi, timeout_ms=step_timeout_ms)
    data_per_block = max(1, min(254, max_block - 1))
    log.info(tr("RequestDownload OK: maxNumberOfBlockLength=%d -> по %d байт"), max_block, data_per_block)
    offset = 0
    failed: BaseException | None = None
    try:
        while offset < len(data):
            _check_cancel(cancel)
            chunk = data[offset : offset + data_per_block]
            client.download_block(chunk, timeout_ms=block_timeout_ms)
            offset += len(chunk)
            if progress:
                progress(offset, len(data))
    except BaseException as exc:  # noqa: BLE001 - re-raised after cleanup
        failed = exc
        raise
    finally:
        try:
            client.request_transfer_exit(timeout_ms=block_timeout_ms)
        except Exception as exc:  # noqa: BLE001
            log.debug(tr("RequestTransferExit после download: %s"), exc)
            if failed is None:
                raise FlashError(tr(f"RequestTransferExit не прошёл: {exc}")) from exc
    if failed is None and offset == len(data):
        try:
            run_pre_steps(client, post_steps, timeout_ms=step_timeout_ms)
        except Exception as exc:  # noqa: BLE001
            raise FlashError(tr(f"пост-шаги после записи не прошли: {exc}")) from exc


def write_flash_wma(
    client: KwpClient,
    base: int,
    data: bytes,
    *,
    alfid: int = 0x44,
    chunk_size: int = 48,
    pre_steps: Sequence[str] | None = None,
    post_steps: Sequence[str] | None = None,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    block_timeout_ms: int = 5000,
    step_timeout_ms: int | None = None,
) -> None:
    """Write memory with WriteMemoryByAddress (0x3D).

    EXPERIMENTAL: standard KWP2000 ``3D`` usually requires an unlocked
    programming session and does not erase flash by itself.
    """
    if not data:
        raise ValueError("empty firmware")
    if not (1 <= chunk_size <= 240):
        raise ValueError("chunk_size must be 1..240")
    run_pre_steps(client, pre_steps, timeout_ms=step_timeout_ms)
    offset = 0
    while offset < len(data):
        _check_cancel(cancel)
        chunk = data[offset : offset + chunk_size]
        client.write_memory_by_address(base + offset, chunk, alfid=alfid, timeout_ms=block_timeout_ms)
        offset += len(chunk)
        if progress:
            progress(offset, len(data))
    run_pre_steps(client, post_steps, timeout_ms=step_timeout_ms)


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------
@dataclass
class ProbeItem:
    name: str
    ok: bool
    detail: str = ""


def _probe_memory_services(
    client: KwpClient, bases: Sequence[int], length: int, suffix: str = ""
) -> list[ProbeItem]:
    items: list[ProbeItem] = []
    for base in bases:
        # ReadMemoryByAddress (0x23)
        name = tr(f"ReadMemoryByAddress @ {base:#010x} ({length} байт){suffix}")
        try:
            data = client.read_memory_by_address(base, length)
            text = format_hex(data)
            ascii_part = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in data[:16])
            items.append(ProbeItem(name, True, f"{text}  |{ascii_part}|"))
        except Exception as exc:  # noqa: BLE001
            items.append(ProbeItem(name, False, str(exc)))

        # RequestUpload (0x35) + one TransferData (0x36)
        name = tr(f"RequestUpload @ {base:#010x} ({length} байт){suffix}")
        try:
            max_block = client.request_upload(base, length)
            block = b""
            try:
                block = client.upload_block()
            finally:
                try:
                    client.request_transfer_exit()
                except Exception:
                    pass
            items.append(
                ProbeItem(name, True, f"max_block={max_block}, data={format_hex(block[:length])}")
            )
        except Exception as exc:  # noqa: BLE001
            items.append(ProbeItem(name, False, str(exc)))
    return items


def probe_read_services(
    client: KwpClient,
    *,
    bases: Sequence[int] = MT35E_BASE_CANDIDATES,
    length: int = 16,
    try_sessions: bool = False,
) -> list[ProbeItem]:
    """Safe read-only probe of standard KWP2000 services at candidate bases.

    Starting a diagnostic session changes ECU state until timeout/power cycle
    but performs no writes.  ``try_sessions`` additionally scans session modes
    and retries the read services inside accepted non-default sessions.
    """
    items: list[ProbeItem] = []
    try:
        resp = client.tester_present()
        items.append(ProbeItem("TesterPresent (3E)", True, format_hex(resp)))
    except Exception as exc:  # noqa: BLE001
        items.append(ProbeItem("TesterPresent (3E)", False, str(exc)))

    items.extend(_probe_memory_services(client, bases, length))

    if try_sessions:
        accepted: list[int] = []
        for mode in (0x81, 0x85, 0x86, 0x87, 0x89):
            try:
                resp = client.start_diagnostic_session(mode)
                accepted.append(mode)
                items.append(ProbeItem(f"StartDiagnosticSession {mode:#04x}", True, format_hex(resp)))
            except Exception as exc:  # noqa: BLE001
                items.append(ProbeItem(f"StartDiagnosticSession {mode:#04x}", False, str(exc)))
        for mode in accepted:
            if mode == 0x81:
                continue
            try:
                client.start_diagnostic_session(mode)
            except Exception as exc:  # noqa: BLE001
                items.append(ProbeItem(tr(f"Повторный вход в сессию {mode:#04x}"), False, str(exc)))
                continue
            items.extend(_probe_memory_services(client, bases, length, suffix=tr(f" [сессия {mode:#04x}]")))
        try:
            client.start_diagnostic_session(0x81)
            items.append(ProbeItem(tr("Возврат в сессию 0x81"), True, ""))
        except Exception as exc:  # noqa: BLE001
            items.append(ProbeItem(tr("Возврат в сессию 0x81"), False, str(exc)))

    # ReadDTCByStatus
    try:
        dtcs, variant = read_dtc_auto(client)
        items.append(
            ProbeItem(
                f"ReadDTCByStatus (status={variant[0]:#04x}, group={variant[1]:#06x})",
                True,
                tr(f"{len(dtcs)} кодов") + (": " + ", ".join(d.code_text for d in dtcs[:8]) if dtcs else ""),
            )
        )
    except Exception as exc:  # noqa: BLE001
        items.append(ProbeItem("ReadDTCByStatus (18 ..)", False, str(exc)))

    for lid in (0x01, 0x02):
        try:
            data = client.read_data_by_local_id(lid)
            items.append(ProbeItem(f"ReadDataByLocalId {lid:#04x}", True, format_hex(data)))
        except Exception as exc:  # noqa: BLE001
            items.append(ProbeItem(f"ReadDataByLocalId {lid:#04x}", False, str(exc)))
    return items


def format_probe(items: Iterable[ProbeItem]) -> str:
    lines: list[str] = []
    for it in items:
        mark = "OK  " if it.ok else "FAIL"
        lines.append(f"  [{mark}] {it.name}" + (f" -> {it.detail}" if it.detail else ""))
    return "\n".join(lines)
