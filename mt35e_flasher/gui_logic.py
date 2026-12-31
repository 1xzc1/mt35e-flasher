"""GUI-independent logic for MT35E Flasher (local checks, safety guards).

Kept free of tkinter so it can be unit-tested without a display and reused by
the future programming wizard.
"""

from __future__ import annotations

import gzip
import hashlib
import zlib
from dataclasses import dataclass
from pathlib import Path

from .firmware import FirmwareError, format_size, load_firmware
from .mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_PROG_BASE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_SIZE,
    mt35e_calibration_checksum,
    mt35e_calibration_marker,
    mt35e_image_checksum,
    mt35e_stored_calibration_checksum,
)

# Reference stock image written by GlobalTIS SPS on 31.12.2026 (491 520 bytes).
MT35E_STOCK_SHA256 = "ae8f800a752302ab2f6e2f29056af4303550316b5a6c177b4f1181e1df3db0a8"
MT35E_STOCK_MD5 = "1e6a647a5c5b51e6884a9ddadf36c283"
MT35E_STOCK_CRC32 = 0x36E2A273
MT35E_STOCK_SUM16 = 0x133E
MT35E_STOCK_FILENAME = "MT35E_2.1_stock_2026-12-31.bin"
MT35E_STOCK_PATH = f"incoming/dumps/{MT35E_STOCK_FILENAME}"

_GZIP_MAGIC = b"\x1f\x8b"


@dataclass(frozen=True)
class ImageReport:
    """Result of a local (no ECU) firmware/dump inspection."""

    path: str
    size: int
    sha256: str
    md5: str
    crc32: int
    sum16: int
    is_prog_size: bool
    is_stock: bool
    compressed: bool
    warnings: tuple[str, ...] = ()
    # Internal calibration checksum (MT35E 2.1: field at 0x70000, marker 0x70002).
    cal_checksum_stored: int | None = None
    cal_checksum_calc: int | None = None
    cal_marker: int | None = None

    @property
    def cal_checksum_ok(self) -> bool | None:
        if self.cal_checksum_stored is None or self.cal_checksum_calc is None:
            return None
        return self.cal_checksum_stored == self.cal_checksum_calc

    @property
    def cal_marker_ok(self) -> bool | None:
        if self.cal_marker is None:
            return None
        return self.cal_marker == MT35E_CAL_CHECKSUM_MARKER

    @property
    def internal_checksum_valid(self) -> bool | None:
        """True/False for a 480 KiB image, None for other sizes."""
        if not self.is_prog_size:
            return None
        return bool(self.cal_checksum_ok and self.cal_marker_ok)

    def lines(self) -> list[str]:
        size_txt = f"{self.size} байт ({self.size:#x})"
        if self.is_prog_size:
            size_txt += f" — ✓ ровно {MT35E_PROG_SIZE} байт (0x78000)"
        else:
            size_txt += f" — ✗ нужен образ {MT35E_PROG_SIZE} байт (0x78000) для прошивки MT35E"
        out = [
            f"Файл    : {self.path}",
            f"Размер  : {size_txt}",
            f"SHA-256 : {self.sha256}",
            f"MD5     : {self.md5}",
            f"CRC32   : {self.crc32:08X}",
            f"sum16   : {self.sum16:04X}  (контрольная сумма ЭБУ, рутина 31 02)",
        ]
        if self.compressed:
            out.insert(1, "Формат  : gzip (.bin1) — распакован")
        if self.is_prog_size and self.cal_checksum_stored is not None:
            if self.cal_marker_ok is False:
                out.append(
                    f"Внутр.КС: ✗ маркер 0x{self.cal_marker:02X} по смещению 0x70002 "
                    f"(ожидается 0x{MT35E_CAL_CHECKSUM_MARKER:02X}) — формат не MT35E 2.1"
                )
            elif self.cal_checksum_ok:
                out.append(
                    f"Внутр.КС: {self.cal_checksum_stored:04X} ✓ (поле 0x70000 LE, "
                    "сумма 16-битных слов всего образа кроме поля КС; маркер 0xDC)"
                )
            else:
                out.append(
                    f"Внутр.КС: ✗ в файле {self.cal_checksum_stored:04X}, расчёт {self.cal_checksum_calc:04X} "
                    "— исправить: python -m mt35e_flasher checksum FILE --fix -o FIXED.bin"
                )
        elif self.is_prog_size:
            # Report constructed manually without checksum details.
            out.append("Внутр.КС: ? не проверялась")
        if self.is_stock:
            out.append(
                f"Эталон  : ✓ совпадает со стоковым образом SPS ({MT35E_STOCK_FILENAME}, sum16 {MT35E_STOCK_SUM16:04X})"
            )
        else:
            out.append(
                "Эталон  : ✗ отличается от стокового образа SPS "
                f"(ожидался SHA-256 {MT35E_STOCK_SHA256[:16]}…)"
            )
        for warning in self.warnings:
            out.append(f"Внимание: {warning}")
        return out


def inspect_image_file(path: str | Path) -> ImageReport:
    """Inspect a .bin/.hex image or a gzip-compressed SPS cache file (.bin1)."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FirmwareError(f"файл не найден: {p}")
    raw = p.read_bytes()
    compressed = raw[:2] == _GZIP_MAGIC
    if compressed:
        try:
            data = gzip.decompress(raw)
        except OSError as exc:
            raise FirmwareError(f"{p}: не удалось распаковать gzip: {exc}") from exc
        if not data:
            raise FirmwareError(f"{p}: пустой gzip-файл")
    else:
        data = load_firmware(p).data

    size = len(data)
    sha256 = hashlib.sha256(data).hexdigest()
    md5 = hashlib.md5(data).hexdigest()
    crc32 = zlib.crc32(data) & 0xFFFFFFFF
    sum16 = mt35e_image_checksum(data)
    is_prog_size = size == MT35E_PROG_SIZE
    is_stock = sha256 == MT35E_STOCK_SHA256
    warnings: list[str] = []
    cal_stored = cal_calc = cal_marker = None
    if not is_prog_size:
        warnings.append(
            f"размер {format_size(size)} не равен {MT35E_PROG_SIZE} байт — для program и pre-flight не подходит"
        )
    else:
        cal_stored = mt35e_stored_calibration_checksum(data)
        cal_calc = mt35e_calibration_checksum(data)
        cal_marker = mt35e_calibration_marker(data)
        if cal_marker != MT35E_CAL_CHECKSUM_MARKER:
            warnings.append(
                f"маркер калибровочного блока 0x{cal_marker:02X} по смещению 0x70002 "
                f"не равен 0x{MT35E_CAL_CHECKSUM_MARKER:02X}: формат не MT35E 2.1"
            )
        elif cal_stored != cal_calc:
            warnings.append(
                f"внутренняя контрольная сумма не совпадает: в файле {cal_stored:04X}, "
                f"расчёт {cal_calc:04X} — исправить: python -m mt35e_flasher checksum FILE --fix -o FIXED.bin"
            )
        if not is_stock:
            warnings.append(
                "образ отличается от стокового SPS: модифицированный образ"
                + (
                    "; внутренняя КС верна"
                    if cal_marker == MT35E_CAL_CHECKSUM_MARKER and cal_stored == cal_calc
                    else "; внутренняя КС/маркер требуют исправления"
                )
            )
    return ImageReport(
        path=str(p),
        size=size,
        sha256=sha256,
        md5=md5,
        crc32=crc32,
        sum16=sum16,
        is_prog_size=is_prog_size,
        is_stock=is_stock,
        compressed=compressed,
        warnings=tuple(warnings),
        cal_checksum_stored=cal_stored,
        cal_checksum_calc=cal_calc,
        cal_marker=cal_marker,
    )


@dataclass(frozen=True)
class PreflightReport:
    """Read-only readiness checks before a possible MT35E programming run."""

    ok: bool
    lines: tuple[str, ...]


def build_preflight_report(
    *,
    image: ImageReport | None,
    image_error: str | None = None,
    voltage_mv: int | None,
    voltage_warning: str | None = None,
    ecu_is_mt35e: bool = False,
    ecu_summary: str = "",
    vin: str | None = None,
    ecu_error: str | None = None,
) -> PreflightReport:
    """Format safe pre-flight checks: image, voltage, ECU identification.

    Only local data and read-only K-line services are represented here; the
    manual items (SPS closed, ignition ON, stable power) are shown unchecked.
    """
    lines: list[str] = []
    ok = True

    if image is None:
        ok = False
        lines.append(f"✗ Образ: {image_error or 'файл образа не выбран'}")
    elif not image.is_prog_size:
        ok = False
        lines.append(
            f"✗ Образ: {image.size} байт, нужен ровно {MT35E_PROG_SIZE} байт (0x78000), "
            f"диапазон {MT35E_PROG_BASE:#x}..{MT35E_PROG_BASE + MT35E_PROG_SIZE - 1:#x}"
        )
    else:
        kind = "стоковый образ SPS" if image.is_stock else "модифицированный образ (не совпадает со стоком)"
        lines.append(
            f"✓ Образ: {image.size} байт, {MT35E_PROG_BLOCKS} блоков по 250 байт, "
            f"sum16 {image.sum16:04X}, SHA-256 {image.sha256[:16]}… — {kind}"
        )
        if image.internal_checksum_valid is False:
            ok = False
            if image.cal_marker_ok is False:
                lines.append(
                    f"✗ Внутренняя КС: маркер 0x{image.cal_marker:02X} по смещению 0x70002 "
                    f"(ожидается 0x{MT35E_CAL_CHECKSUM_MARKER:02X}) — образ не MT35E 2.1"
                )
            else:
                lines.append(
                    f"✗ Внутренняя КС: в файле {image.cal_checksum_stored:04X}, "
                    f"расчёт {image.cal_checksum_calc:04X} — исправьте: "
                    "python -m mt35e_flasher checksum FILE --fix -o FIXED.bin"
                )
        elif image.internal_checksum_valid:
            lines.append(
                f"✓ Внутренняя КС: {image.cal_checksum_stored:04X} (поле 0x70000, маркер 0xDC) — верна"
            )
            if not image.is_stock:
                lines.append(
                    "  Внимание: образ модифицированный; прошейте его только если уверены в изменениях."
                )
        else:
            lines.append("? Внутренняя КС: не проверялась (нет данных)")

    if voltage_mv is None or voltage_mv <= 0:
        ok = False
        detail = f" ({voltage_warning})" if voltage_warning else ""
        lines.append(f"✗ Питание: не удалось измерить напряжение{detail}")
    elif voltage_mv < 10_500:
        ok = False
        extra = f" ({voltage_warning})" if voltage_warning else ""
        lines.append(
            f"✗ Питание: {voltage_mv / 1000:.2f} В — ниже 10.5 В, прошивка запрещена{extra}"
        )
    else:
        extra = f"; предупреждение: {voltage_warning}" if voltage_warning else ""
        lines.append(f"✓ Питание: {voltage_mv / 1000:.2f} В (порог 10.5 В){extra}")

    if ecu_error:
        ok = False
        lines.append(f"✗ ЭБУ: ошибка идентификации: {ecu_error}")
    elif ecu_is_mt35e:
        extra = f"; {ecu_summary}" if ecu_summary else ""
        if vin:
            extra += f"; VIN {vin}"
        lines.append(f"✓ ЭБУ: опознан как MT35E/Delphi{extra}")
    else:
        ok = False
        extra = f" ({ecu_summary})" if ecu_summary else ""
        lines.append(f"✗ ЭБУ: не опознан как MT35E/Delphi{extra}")

    lines.append("☐ SPS/Tech2Win закрыты — проверьте вручную")
    lines.append("☐ Зажигание ON, питание стабильно 13.8–14.2 В — проверьте вручную")
    if ok:
        lines.append(
            "Итог: безопасные проверки пройдены. Мастер прошивки — следующий этап; "
            "запись пока доступна только через CLI program."
        )
    else:
        lines.append("Итог: не всё готово — исправьте пункты с ✗.")
    return PreflightReport(ok=ok, lines=tuple(lines))


@dataclass(frozen=True)
class TerminalGuard:
    title: str
    message: str


def terminal_guard(req: bytes) -> TerminalGuard | None:
    """Return a confirmation dialog description for dangerous raw requests.

    Safe diagnostic services (1A, 18, 21, 23, 35, 3E, ...) and 10 85 return None.
    """
    if not req:
        return None
    sid = req[0]
    sub = req[1] if len(req) >= 2 else None
    if sid == 0x10:
        if sub == 0x85:
            return None
        return TerminalGuard(
            "Опасный запрос: смена сессии (10)",
            "Запрос меняет диагностическую сессию ЭБУ (10 …).\n"
            "Сессия 10 85 используется штатной последовательностью unlock; другие сессии могут "
            "изменить поведение ЭБУ. Продолжить отправку?",
        )
    if sid == 0x27:
        if sub == 0x02:
            return TerminalGuard(
                "Опасный запрос: SecurityAccess 27 02",
                "Вы отправляете ключ SecurityAccess (27 02) вручную.\n"
                "Неверный ключ может увеличить счётчик неудачных попыток и включить блокировку "
                "доступа. Ключ должен быть вычислен из seed алгоритмом 0x0C. Продолжить?",
            )
        return TerminalGuard(
            "Опасный запрос: SecurityAccess (27)",
            "Запрос SecurityAccess (27 …). Не отправляйте случайные ключи 27 02: "
            "неверный ключ может привести к блокировке доступа. Продолжить?",
        )
    if sid == 0x31:
        return TerminalGuard(
            "Опасный запрос: рутина 31",
            "Вызов рутины 31 …: ID 01 — стирание FLASH, ID 02 — проверка контрольной суммы; "
            "неизвестные рутины могут стереть или изменить память ЭБУ. Продолжить?",
        )
    if sid in (0x34, 0x36, 0x37):
        what = {0x34: "RequestDownload (34)", 0x36: "TransferData (36)", 0x37: "RequestTransferExit (37)"}[sid]
        return TerminalGuard(
            f"Опасный запрос: {what}",
            f"Сервис {what} используется для загрузки данных/прошивки. На реальном ЭБУ это может "
            "изменить память. Продолжить?",
        )
    if sid == 0x3B:
        return TerminalGuard(
            "Опасный запрос: запись данных 3B",
            "WriteDataByLocalIdentifier (3B …): может изменить VIN, код сервиса или дату "
            "программирования в ЭБУ. Продолжить?",
        )
    if sid == 0x11:
        return TerminalGuard(
            "Опасный запрос: сброс ЭБУ 11",
            "ECUReset (11 …): ЭБУ сбросится и вернётся в default-сессию; незавершённая операция "
            "будет прервана. Продолжить?",
        )
    if sid == 0x82:
        return TerminalGuard(
            "Опасный запрос: StopCommunication 82",
            "StopCommunication (82) завершает K-line-связь с ЭБУ. Продолжить?",
        )
    if sid == 0x83:
        return TerminalGuard(
            "Опасный запрос: AccessTimingParameter 83",
            "AccessTimingParameter (83 …) изменяет тайминги K-line; неверные параметры могут "
            "нарушить связь. Продолжить?",
        )
    return None
