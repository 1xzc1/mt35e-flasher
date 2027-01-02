"""Firmware image handling: BIN/Intel HEX loading, saving, comparing, hashing."""

from __future__ import annotations
from .i18n import tr

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path


class FirmwareError(Exception):
    pass


def parse_size(text: str | int) -> int:
    """Parse sizes like ``512K``, ``1M``, ``0x80000`` or plain bytes."""
    if isinstance(text, int):
        return text
    s = str(text).strip().replace("_", "").replace(" ", "")
    if not s:
        raise ValueError("empty size")
    mult = 1
    upper = s.upper()
    if upper.endswith("KB"):
        mult, s = 1024, s[:-2]
    elif upper.endswith("K"):
        mult, s = 1024, s[:-1]
    elif upper.endswith("MB"):
        mult, s = 1024 * 1024, s[:-2]
    elif upper.endswith("M"):
        mult, s = 1024 * 1024, s[:-1]
    elif upper.endswith("B"):
        s = s[:-1]
    value = int(s, 0)
    if value < 0:
        raise ValueError("size must not be negative")
    return value * mult


def format_size(n: int) -> str:
    if n % (1024 * 1024) == 0:
        return tr(f"{n // (1024 * 1024)} МиБ ({n} байт)")
    if n % 1024 == 0:
        return tr(f"{n // 1024} КиБ ({n} байт)")
    return tr(f"{n} байт")


def parse_int(text: str | int) -> int:
    if isinstance(text, int):
        return text
    return int(str(text).strip(), 0)


def load_intel_hex(text: str) -> bytes:
    """Parse Intel HEX into a contiguous image starting at address 0."""
    memory: dict[int, int] = {}
    upper = 0
    saw_eof = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise FirmwareError(tr(f"Intel HEX: строка {lineno} не начинается с ':'"))
        try:
            data = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise FirmwareError(tr(f"Intel HEX: некорректный hex в строке {lineno}")) from exc
        if len(data) < 5:
            raise FirmwareError(tr(f"Intel HEX: слишком короткая строка {lineno}"))
        count = data[0]
        if len(data) != count + 5:
            raise FirmwareError(tr(f"Intel HEX: неверная длина записи в строке {lineno}"))
        if (sum(data) & 0xFF) != 0:
            raise FirmwareError(tr(f"Intel HEX: неверная контрольная сумма в строке {lineno}"))
        addr = (data[1] << 8) | data[2]
        rtype = data[3]
        payload = data[4 : 4 + count]
        if rtype == 0x00:
            base = upper + addr
            for i, b in enumerate(payload):
                memory[base + i] = b
        elif rtype == 0x01:
            saw_eof = True
            break
        elif rtype == 0x02:
            if count != 2:
                raise FirmwareError(tr(f"Intel HEX: плохая запись типа 02 в строке {lineno}"))
            upper = int.from_bytes(payload, "big") << 4
        elif rtype == 0x04:
            if count != 2:
                raise FirmwareError(tr(f"Intel HEX: плохая запись типа 04 в строке {lineno}"))
            upper = int.from_bytes(payload, "big") << 16
        elif rtype in (0x03, 0x05):
            continue
        else:
            raise FirmwareError(tr(f"Intel HEX: неизвестный тип записи {rtype:#04x} в строке {lineno}"))
    if not memory:
        raise FirmwareError(tr("Intel HEX: нет данных"))
    start = min(memory)
    end = max(memory) + 1
    # Shift so the image starts at offset 0; gaps are erased-flash (0xFF).
    length = end - start
    image = bytearray(b"\xff") * length
    for addr, b in memory.items():
        image[addr - start] = b
    return bytes(image)


@dataclass
class FirmwareImage:
    data: bytes
    name: str = "firmware.bin"

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    def save(self, path: str | os.PathLike[str], *, backup_existing: bool = True) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if backup_existing and target.exists():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = target.with_name(f"{target.name}.{stamp}.bak")
            backup.write_bytes(target.read_bytes())
        target.write_bytes(self.data)
        return target

    def write_atomic(self, path: str | os.PathLike[str]) -> Path:
        """Write to a temporary file, fsync it and replace target atomically."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        try:
            with open(tmp, "wb") as fh:
                fh.write(self.data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return target

    def compare(self, other: "FirmwareImage | bytes") -> list[tuple[int, int, int, int]]:
        """Return differing ranges as (start, end, first_a, first_b) inclusive-exclusive."""
        b = other.data if isinstance(other, FirmwareImage) else bytes(other)
        a = self.data
        n = max(len(a), len(b))
        ranges: list[tuple[int, int, int, int]] = []
        i = 0
        while i < n:
            va = a[i] if i < len(a) else -1
            vb = b[i] if i < len(b) else -1
            if va == vb:
                i += 1
                continue
            start = i
            while i < n and (a[i] if i < len(a) else -1) != (b[i] if i < len(b) else -1):
                i += 1
            ranges.append((start, i, a[start] if start < len(a) else -1, b[start] if start < len(b) else -1))
        return ranges


def load_firmware(path: str | os.PathLike[str]) -> FirmwareImage:
    p = Path(path)
    if not p.exists():
        raise FirmwareError(tr(f"файл не найден: {p}"))
    raw = p.read_bytes()
    if p.suffix.lower() == ".hex" or raw.lstrip()[:1] == b":":
        try:
            text = raw.decode("ascii")
            data = load_intel_hex(text)
        except UnicodeDecodeError as exc:
            raise FirmwareError(tr(f"{p}: не удалось прочитать Intel HEX как ASCII")) from exc
    else:
        data = raw
    if not data:
        raise FirmwareError(tr(f"{p}: пустой файл"))
    return FirmwareImage(data=data, name=p.name)


def firmware_warnings(img: FirmwareImage) -> list[str]:
    warnings: list[str] = []
    if img.size != 512 * 1024:
        warnings.append(
            tr(f"размер образа {format_size(img.size)} не равен стандартным 512 КиБ (524288 байт)")
        )
    if img.size > 1024 * 1024:
        warnings.append(tr("размер больше 1 МиБ — это больше ёмкости AM29BL802CB"))
    if img.data and all(b == 0xFF for b in img.data[: min(len(img.data), 4096)]):
        warnings.append(tr("начало образа заполнено 0xFF — возможно, это пустой дамп или неверный файл"))
    if img.data and all(b == 0x00 for b in img.data[: min(len(img.data), 4096)]):
        warnings.append(tr("начало образа заполнено 0x00 — возможно, это не прошивка ЭБУ"))
    return warnings
