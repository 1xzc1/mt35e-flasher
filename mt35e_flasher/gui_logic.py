"""GUI-independent logic for MT35E Flasher (local checks, safety guards).

Kept free of tkinter so it can be unit-tested without a display and reused by
the future programming wizard.
"""

from __future__ import annotations
from .i18n import tr

import gzip
import hashlib
import os
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .compat import SoftwareCompat
from .firmware import FirmwareError, FirmwareImage, format_size, load_firmware
from .mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_DEFAULT_SHOPCODE,
    MT35E_PROG_BASE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_SIZE,
    mt35e_bcd_date,
    mt35e_calibration_checksum,
    mt35e_calibration_marker,
    mt35e_fix_calibration_checksum,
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
        size_txt = tr(f"{self.size} байт ({self.size:#x})")
        if self.is_prog_size:
            size_txt += tr(f" — ✓ ровно {MT35E_PROG_SIZE} байт (0x78000)")
        else:
            size_txt += tr(f" — ✗ нужен образ {MT35E_PROG_SIZE} байт (0x78000) для прошивки MT35E")
        out = [
            tr(f"Файл    : {self.path}"),
            tr(f"Размер  : {size_txt}"),
            f"SHA-256 : {self.sha256}",
            f"MD5     : {self.md5}",
            f"CRC32   : {self.crc32:08X}",
            tr(f"sum16   : {self.sum16:04X}  (контрольная сумма ЭБУ, рутина 31 02)"),
        ]
        if self.compressed:
            out.insert(1, tr("Формат  : gzip (.bin1) — распакован"))
        if self.is_prog_size and self.cal_checksum_stored is not None:
            if self.cal_marker_ok is False:
                out.append(
                    tr(f"Внутр.КС: ✗ маркер 0x{self.cal_marker:02X} по смещению 0x70002 "
                    f"(ожидается 0x{MT35E_CAL_CHECKSUM_MARKER:02X}) — формат не MT35E 2.1")
                )
            elif self.cal_checksum_ok:
                out.append(
                    tr(f"Внутр.КС: {self.cal_checksum_stored:04X} ✓ (поле 0x70000 LE, "
                    "сумма 16-битных слов всего образа кроме поля КС; маркер 0xDC)")
                )
            else:
                out.append(
                    tr(f"Внутр.КС: ✗ в файле {self.cal_checksum_stored:04X}, расчёт {self.cal_checksum_calc:04X} "
                    "— исправить: python -m mt35e_flasher checksum FILE --fix -o FIXED.bin")
                )
        elif self.is_prog_size:
            # Report constructed manually without checksum details.
            out.append(tr("Внутр.КС: ? не проверялась"))
        if self.is_stock:
            out.append(
                tr(f"Эталон  : ✓ совпадает со стоковым образом SPS ({MT35E_STOCK_FILENAME}, sum16 {MT35E_STOCK_SUM16:04X})")
            )
        else:
            out.append(
                tr("Эталон  : ✗ отличается от стокового образа SPS "
                f"(ожидался SHA-256 {MT35E_STOCK_SHA256[:16]}…)")
            )
        for warning in self.warnings:
            out.append(tr(f"Внимание: {warning}"))
        return out


def find_matching_images(
    sha256: str, size: int, dirs: Sequence[str | Path] = ()
) -> list[str]:
    """Return paths of local ``*.bin`` files matching the given size and SHA-256."""
    digest = sha256.lower()
    matches: list[str] = []
    for raw_dir in dirs:
        directory = Path(raw_dir)
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.glob("*.bin")):
            try:
                if candidate.stat().st_size != size:
                    continue
                if hashlib.sha256(candidate.read_bytes()).hexdigest() == digest:
                    matches.append(str(candidate))
            except OSError:
                continue
    return matches


def inspect_image_file(path: str | Path) -> ImageReport:
    """Inspect a .bin/.hex image or a gzip-compressed SPS cache file (.bin1)."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FirmwareError(tr(f"файл не найден: {p}"))
    raw = p.read_bytes()
    compressed = raw[:2] == _GZIP_MAGIC
    if compressed:
        try:
            data = gzip.decompress(raw)
        except OSError as exc:
            raise FirmwareError(tr(f"{p}: не удалось распаковать gzip: {exc}")) from exc
        if not data:
            raise FirmwareError(tr(f"{p}: пустой gzip-файл"))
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
            tr(f"размер {format_size(size)} не равен {MT35E_PROG_SIZE} байт — для program и pre-flight не подходит")
        )
    else:
        cal_stored = mt35e_stored_calibration_checksum(data)
        cal_calc = mt35e_calibration_checksum(data)
        cal_marker = mt35e_calibration_marker(data)
        if cal_marker != MT35E_CAL_CHECKSUM_MARKER:
            warnings.append(
                tr(f"маркер калибровочного блока 0x{cal_marker:02X} по смещению 0x70002 "
                f"не равен 0x{MT35E_CAL_CHECKSUM_MARKER:02X}: формат не MT35E 2.1")
            )
        elif cal_stored != cal_calc:
            warnings.append(
                tr(f"внутренняя контрольная сумма не совпадает: в файле {cal_stored:04X}, "
                f"расчёт {cal_calc:04X} — исправить: python -m mt35e_flasher checksum FILE --fix -o FIXED.bin")
            )
        if not is_stock:
            warnings.append(
                tr("образ отличается от стокового SPS: модифицированный образ")
                + (
                    tr("; внутренняя КС верна")
                    if cal_marker == MT35E_CAL_CHECKSUM_MARKER and cal_stored == cal_calc
                    else tr("; внутренняя КС/маркер требуют исправления")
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
    vin: str | None = None
    voltage_mv: int | None = None
    ecu_is_mt35e: bool = False
    shopcode: str | None = None
    prog_date: str | None = None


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
    shopcode: str | None = None,
    prog_date: str | None = None,
    software_compat: SoftwareCompat | None = None,
) -> PreflightReport:
    """Format safe pre-flight checks: image, voltage, ECU identification.

    Only local data and read-only K-line services are represented here; the
    manual items (SPS closed, ignition ON, stable power) are shown unchecked.
    """
    lines: list[str] = []
    ok = True

    if image is None:
        ok = False
        lines.append(tr(f"✗ Образ: {image_error or tr('файл образа не выбран')}"))
    elif not image.is_prog_size:
        ok = False
        lines.append(
            tr(f"✗ Образ: {image.size} байт, нужен ровно {MT35E_PROG_SIZE} байт (0x78000), "
            f"диапазон {MT35E_PROG_BASE:#x}..{MT35E_PROG_BASE + MT35E_PROG_SIZE - 1:#x}")
        )
    else:
        kind = tr("стоковый образ SPS") if image.is_stock else tr("модифицированный образ (не совпадает со стоком)")
        lines.append(
            tr(f"✓ Образ: {image.size} байт, {MT35E_PROG_BLOCKS} блоков по 250 байт, "
            f"sum16 {image.sum16:04X}, SHA-256 {image.sha256[:16]}… — {kind}")
        )
        if image.internal_checksum_valid is False:
            ok = False
            if image.cal_marker_ok is False:
                lines.append(
                    tr(f"✗ Внутренняя КС: маркер 0x{image.cal_marker:02X} по смещению 0x70002 "
                    f"(ожидается 0x{MT35E_CAL_CHECKSUM_MARKER:02X}) — образ не MT35E 2.1")
                )
            else:
                lines.append(
                    tr(f"✗ Внутренняя КС: в файле {image.cal_checksum_stored:04X}, "
                    f"расчёт {image.cal_checksum_calc:04X} — исправьте: "
                    "python -m mt35e_flasher checksum FILE --fix -o FIXED.bin")
                )
        elif image.internal_checksum_valid:
            lines.append(
                tr(f"✓ Внутренняя КС: {image.cal_checksum_stored:04X} (поле 0x70000, маркер 0xDC) — верна")
            )
            if not image.is_stock:
                lines.append(
                    tr("  Внимание: образ модифицированный; прошейте его только если уверены в изменениях.")
                )
        else:
            lines.append(tr("? Внутренняя КС: не проверялась (нет данных)"))

    if voltage_mv is None or voltage_mv <= 0:
        ok = False
        detail = f" ({voltage_warning})" if voltage_warning else ""
        lines.append(tr(f"✗ Питание: не удалось измерить напряжение{detail}"))
    elif voltage_mv < 10_500:
        ok = False
        extra = f" ({voltage_warning})" if voltage_warning else ""
        lines.append(
            tr(f"✗ Питание: {voltage_mv / 1000:.2f} В — ниже 10.5 В, прошивка запрещена{extra}")
        )
    else:
        extra = tr(f"; предупреждение: {voltage_warning}") if voltage_warning else ""
        lines.append(tr(f"✓ Питание: {voltage_mv / 1000:.2f} В (порог 10.5 В){extra}"))

    if ecu_error:
        ok = False
        lines.append(tr(f"✗ ЭБУ: ошибка идентификации: {ecu_error}"))
    elif ecu_is_mt35e:
        extra = f"; {ecu_summary}" if ecu_summary else ""
        if vin:
            extra += f"; VIN {vin}"
        lines.append(tr(f"✓ ЭБУ: опознан как MT35E/Delphi{extra}"))
    else:
        ok = False
        extra = f" ({ecu_summary})" if ecu_summary else ""
        lines.append(tr(f"✗ ЭБУ: не опознан как MT35E/Delphi{extra}"))
    if shopcode:
        date_txt = tr(f"; дата программирования {prog_date}") if prog_date else ""
        lines.append(f"✓ Shopcode (1A 80): {shopcode}{date_txt}")
    elif ecu_is_mt35e:
        lines.append(tr("? Shopcode: не найден в ответе 1A 80"))

    if software_compat is not None:
        lines.extend(software_compat.lines())
        if not software_compat.ok:
            ok = False

    lines.append(tr("☐ SPS/Tech2Win закрыты — проверьте вручную"))
    lines.append(
        tr("☐ Зажигание ON, двигатель не запущен; питание 13.8–14.2 В (зарядное устройство) — проверьте вручную")
    )
    if ok:
        lines.append(
            tr("Итог: безопасные проверки пройдены. Откройте вкладку «Мастер прошивки (step-by-step)», "
            "отметьте чек-лист и введите PROGRAM.")
        )
    else:
        lines.append(tr("Итог: не всё готово — исправьте пункты с ✗."))
    return PreflightReport(
        ok=ok,
        lines=tuple(lines),
        vin=vin,
        voltage_mv=voltage_mv,
        ecu_is_mt35e=bool(ecu_is_mt35e),
        shopcode=shopcode,
        prog_date=prog_date,
    )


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
            tr("Опасный запрос: смена сессии (10)"),
            tr("Запрос меняет диагностическую сессию ЭБУ (10 …).\n"
            "Сессия 10 85 используется штатной последовательностью unlock; другие сессии могут "
            "изменить поведение ЭБУ. Продолжить отправку?"),
        )
    if sid == 0x27:
        if sub == 0x02:
            return TerminalGuard(
                tr("Опасный запрос: SecurityAccess 27 02"),
                tr("Вы отправляете ключ SecurityAccess (27 02) вручную.\n"
                "Неверный ключ может увеличить счётчик неудачных попыток и включить блокировку "
                "доступа. Ключ должен быть вычислен из seed алгоритмом 0x0C. Продолжить?"),
            )
        return TerminalGuard(
            tr("Опасный запрос: SecurityAccess (27)"),
            tr("Запрос SecurityAccess (27 …). Не отправляйте случайные ключи 27 02: "
            "неверный ключ может привести к блокировке доступа. Продолжить?"),
        )
    if sid == 0x31:
        return TerminalGuard(
            tr("Опасный запрос: рутина 31"),
            tr("Вызов рутины 31 …: ID 01 — стирание FLASH, ID 02 — проверка контрольной суммы; "
            "неизвестные рутины могут стереть или изменить память ЭБУ. Продолжить?"),
        )
    if sid in (0x34, 0x36, 0x37):
        what = {0x34: "RequestDownload (34)", 0x36: "TransferData (36)", 0x37: "RequestTransferExit (37)"}[sid]
        return TerminalGuard(
            tr(f"Опасный запрос: {what}"),
            tr(f"Сервис {what} используется для загрузки данных/прошивки. На реальном ЭБУ это может "
            "изменить память. Продолжить?"),
        )
    if sid == 0x3B:
        return TerminalGuard(
            tr("Опасный запрос: запись данных 3B"),
            tr("WriteDataByLocalIdentifier (3B …): может изменить VIN, код сервиса или дату "
            "программирования в ЭБУ. Продолжить?"),
        )
    if sid == 0x11:
        return TerminalGuard(
            tr("Опасный запрос: сброс ЭБУ 11"),
            tr("ECUReset (11 …): ЭБУ сбросится и вернётся в default-сессию; незавершённая операция "
            "будет прервана. Продолжить?"),
        )
    if sid == 0x82:
        return TerminalGuard(
            tr("Опасный запрос: StopCommunication 82"),
            tr("StopCommunication (82) завершает K-line-связь с ЭБУ. Продолжить?"),
        )
    if sid == 0x83:
        return TerminalGuard(
            tr("Опасный запрос: AccessTimingParameter 83"),
            tr("AccessTimingParameter (83 …) изменяет тайминги K-line; неверные параметры могут "
            "нарушить связь. Продолжить?"),
        )
    return None

# ---------------------------------------------------------------------------
# Programming wizard (GUI-independent checks)
# ---------------------------------------------------------------------------

MT35E_DEFAULT_SHOPCODE_TEXT = MT35E_DEFAULT_SHOPCODE.decode("ascii")

# (key, label, required_in_simulator).  "risk" is mandatory for a real ECU and
# optional in the simulator; all other items are required in both modes.
PROGRAM_CHECKLIST_ITEMS: tuple[tuple[str, str, bool], ...] = (
    ("charger", "Подключено зарядное устройство", True),
    ("voltage", "Напряжение в норме (13.8–14.2 В)", True),
    ("laptop_power", "Питание ноутбука от сети", True),
    ("adapter_connected", "Адаптер подключён к автомобилю и ПК", True),
    ("sps_closed", "SPS/Tech2Win закрыты", True),
    ("ignition_on", "Зажигание ON, двигатель не запущен", True),
    ("risk", "Понимаю: стирание FLASH и перепрошивка ЭБУ", False),
)


def validate_program_fields(
    vin: str, shopcode: str, prog_date: str, *, real: bool
) -> tuple[list[str], list[str]]:
    """Validate the 3B 90/98/99 fields before programming; return (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []
    vin_s = vin.strip()
    try:
        vin_b = vin_s.encode("ascii")
    except UnicodeEncodeError:
        errors.append(tr("VIN: допустимы только ASCII-символы"))
        vin_b = b""
    if len(vin_b) != 17:
        errors.append(tr(f"VIN: нужно 17 ASCII-символов (сейчас {len(vin_b)})"))

    shop_s = shopcode.strip()
    try:
        shop_b = shop_s.encode("ascii")
    except UnicodeEncodeError:
        errors.append(tr("Shopcode: допустимы только ASCII-символы"))
        shop_b = b""
    if len(shop_b) != 10:
        errors.append(tr(f"Shopcode: нужно 10 ASCII-символов (сейчас {len(shop_b)})"))
    if shop_s == MT35E_DEFAULT_SHOPCODE_TEXT:
        if real:
            errors.append(
                tr("Shopcode: для реального ЭБУ укажите исходный код автомобиля "
                f"(обезличенный {MT35E_DEFAULT_SHOPCODE_TEXT} не допускается)")
            )
        else:
            warnings.append(tr(f"Shopcode обезличенный {MT35E_DEFAULT_SHOPCODE_TEXT} (в симуляторе допустимо)"))

    date_s = prog_date.strip()
    if date_s:
        try:
            mt35e_bcd_date(date_s)
        except ValueError as exc:
            errors.append(tr(f"Дата программирования: {exc} (нужно YYYY-MM-DD, 2000–2099)"))
    return errors, warnings


@dataclass(frozen=True)
class ProgramReadiness:
    """Result of the step-by-step program wizard readiness check."""

    ok: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]


def evaluate_program_readiness(
    *,
    connected: bool,
    image_path: str,
    image: ImageReport | None,
    image_error: str | None,
    preflight_ok: bool,
    preflight_image_path: str | None,
    flags: Mapping[str, bool],
    vin: str,
    shopcode: str,
    prog_date: str,
    real: bool,
) -> ProgramReadiness:
    """Check every wizard step and return blockers/warnings (no Tk required)."""
    blockers: list[str] = []
    warnings: list[str] = []

    if not connected:
        blockers.append(tr("Шаг 0: подключитесь к адаптеру/ЭБУ"))

    path = image_path.strip()
    if image is None:
        blockers.append(tr("Шаг 1: проверьте образ — ") + (image_error or tr("файл не выбран")))
    else:
        if path and Path(image.path).expanduser().resolve(strict=False) != Path(path).expanduser().resolve(strict=False):
            blockers.append(tr("Шаг 1: образ изменён — нажмите «Проверить локально»"))
        if image.compressed:
            blockers.append(tr("Шаг 1: образ сжат gzip (.bin1) — для прошивки нужен распакованный .bin"))
        if not image.is_prog_size:
            blockers.append(
                tr(f"Шаг 1: размер образа {image.size} байт, нужен ровно {MT35E_PROG_SIZE} байт")
            )
        elif image.internal_checksum_valid is False:
            blockers.append(tr("Шаг 1: внутренняя КС/маркер образа неверны — исправьте checksum --fix"))
        elif image.internal_checksum_valid is None:
            blockers.append(tr("Шаг 1: внутренняя КС образа не проверена"))
        if image.is_prog_size and image.internal_checksum_valid and not image.is_stock:
            warnings.append(tr("выбран модифицированный образ (отличается от стокового SPS)"))

    if not preflight_ok:
        blockers.append(tr("Шаг 4: выполните «Проверить готовность» (только чтение)"))
    elif preflight_image_path != path:
        blockers.append(tr("Шаг 4: образ изменён после проверки — повторите «Проверить готовность»"))

    for key, label, required_in_sim in PROGRAM_CHECKLIST_ITEMS:
        if real or required_in_sim:
            if not flags.get(key, False):
                blockers.append(tr(f"Шаг 3: отметьте «{tr(label)}»"))

    field_errors, field_warnings = validate_program_fields(vin, shopcode, prog_date, real=real)
    blockers.extend(field_errors)
    warnings.extend(field_warnings)

    return ProgramReadiness(ok=not blockers, blockers=tuple(blockers), warnings=tuple(warnings))


def format_program_progress(done: int, total: int, elapsed_s: float) -> str:
    """Human-readable progress line with block number, speed and ETA."""
    done = max(0, min(int(done), int(total)))
    pct = 100.0 * done / total if total > 0 else 0.0
    blocks_done = min(MT35E_PROG_BLOCKS, (done + 249) // 250)
    speed = done / elapsed_s if elapsed_s > 0 else 0.0
    eta = (total - done) / speed if speed > 0 and done < total else 0.0
    eta_txt = f"{int(eta) // 60:02d}:{int(eta) % 60:02d}"
    elapsed_txt = f"{int(elapsed_s) // 60:02d}:{int(elapsed_s) % 60:02d}"
    speed_txt = tr(f"{speed / 1024:.1f} КиБ/с") if speed > 0 else "—"
    size_txt = tr(f"{done / 1024:.1f}/{total / 1024:.1f} КиБ") if total else tr("0/0 КиБ")
    return (
        tr(f"{pct:5.1f}% · блок {blocks_done}/{MT35E_PROG_BLOCKS} · "
        f"{size_txt} · {speed_txt} · прошло {elapsed_txt} · ETA {eta_txt}")
    )

# ---------------------------------------------------------------------------
# Auto-fix of the internal calibration checksum on opening an image
# ---------------------------------------------------------------------------

_FIXED_SUFFIX_RE = re.compile(r"_fixed(_\d+)?$")


def default_fixed_path(path: str | Path) -> Path:
    """Choose a new ``<name>_fixed.bin`` path without overwriting existing files."""
    p = Path(path).expanduser()
    base = _FIXED_SUFFIX_RE.sub("", p.stem) or p.stem
    target = p.with_name(f"{base}_fixed.bin")
    n = 2
    while target.exists():
        target = p.with_name(f"{base}_fixed_{n}.bin")
        n += 1
    return target


def fix_image_checksum_file(
    path: str | Path, out_path: str | Path | None = None
) -> tuple[Path, ImageReport]:
    """Recalculate the MT35E internal checksum and save a corrected copy.

    Supports .bin, .hex and gzip-compressed .bin1 (the output is always an
    uncompressed .bin).  Refuses images with a wrong size or a non-0xDC marker;
    the original file is never modified.
    """
    p = Path(path).expanduser()
    if not p.exists():
        raise FirmwareError(tr(f"файл не найден: {p}"))
    raw = p.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(raw)
        except OSError as exc:
            raise FirmwareError(tr(f"{p}: не удалось распаковать gzip: {exc}")) from exc
    else:
        data = load_firmware(p).data
    if len(data) != MT35E_PROG_SIZE:
        raise FirmwareError(
            tr(f"размер образа {len(data)} байт не равен {MT35E_PROG_SIZE} (0x78000) — "
            "внутреннюю КС пересчитывать нельзя")
        )
    marker = mt35e_calibration_marker(data)
    if marker != MT35E_CAL_CHECKSUM_MARKER:
        raise FirmwareError(
            tr(f"маркер 0x{marker:02X} по смещению 0x70002 не равен 0x{MT35E_CAL_CHECKSUM_MARKER:02X} — "
            "это не формат MT35E 2.1, внутреннюю КС не пересчитать")
        )
    fixed = mt35e_fix_calibration_checksum(data)
    target = Path(out_path).expanduser() if out_path is not None else default_fixed_path(p)
    FirmwareImage(data=fixed).write_atomic(target)
    return target, inspect_image_file(target)


# ---------------------------------------------------------------------------
# Automatic shopcode lookup (local machine only; nothing is hard-coded)
# ---------------------------------------------------------------------------

_SHOPCODE_VALUE_RE = re.compile(r"^[A-Za-z0-9]{10}$")
_VIT_SHOPCODE_RE = re.compile(r"^\s*shopcode\s*=\s*([A-Za-z0-9]{10})\s*$", re.MULTILINE)
_PLAN_SHOPCODE_RE = re.compile(r"--shopcode\s+([A-Za-z0-9]{10})(?![A-Za-z0-9])")


def _valid_local_shopcode(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip().strip("\"'")
    if not _SHOPCODE_VALUE_RE.fullmatch(s):
        return None
    if s == MT35E_DEFAULT_SHOPCODE_TEXT:
        return None
    return s


def parse_vit_shopcode(text: str) -> str | None:
    """Extract ``shopcode = XXXXXXXXXX`` from an SPS VIT2 debug file."""
    for match in _VIT_SHOPCODE_RE.finditer(text):
        code = _valid_local_shopcode(match.group(1))
        if code:
            return code
    return None


def parse_flash_plan_shopcode(text: str) -> str | None:
    """Extract ``--shopcode XXXXXXXXXX`` from FLASH_PLAN.txt."""
    for match in _PLAN_SHOPCODE_RE.finditer(text):
        code = _valid_local_shopcode(match.group(1))
        if code:
            return code
    return None


def parse_shopcode_file(text: str) -> str | None:
    """Parse a local shopcode.txt (raw value or ``shopcode=...``)."""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        value = line.split("=", 1)[1] if "=" in line else line
        code = _valid_local_shopcode(value)
        if code:
            return code
    return None


def _unique_paths(paths: Sequence[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def detect_local_shopcode(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    extra_dirs: Sequence[Path] | None = None,
    sps_debug_dirs: Sequence[Path] | None = None,
) -> tuple[str | None, str | None]:
    """Find the car's shopcode automatically on this machine.

    Returns ``(shopcode, source)`` or ``(None, None)``.  The sanitized default
    ``T000000000`` is never treated as a detected value.  Lookup order:
    environment variable, local ``shopcode.txt``, SPS ``VIT2*.txt`` debug files,
    ``FLASH_PLAN.txt`` (--shopcode ...).
    """
    home_p = Path(home).expanduser() if home is not None else Path.home()
    env_map = os.environ if env is None else env

    code = _valid_local_shopcode(env_map.get("MT35E_SHOPCODE"))
    if code:
        return code, tr("переменная окружения MT35E_SHOPCODE")

    base_dirs: list[Path] = [Path(cwd).expanduser() if cwd is not None else Path.cwd()]
    base_dirs.extend(Path(d).expanduser() for d in (extra_dirs or []))
    if os.name == "nt" and env_map.get("APPDATA"):
        base_dirs.append(Path(env_map["APPDATA"]) / "MT35EFlasher")
    base_dirs.append(home_p / ".config" / "mt35e-flasher")
    base_dirs = _unique_paths(base_dirs)

    for d in base_dirs:
        for name in ("shopcode.txt", "shopcode"):
            p = d / name
            if p.is_file():
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                code = parse_shopcode_file(text)
                if code:
                    return code, tr(f"файл {p}")

    if sps_debug_dirs is None:
        sps_dirs: list[Path] = [home_p / "sps" / "spsDebug"]
        if os.name == "nt":
            try:
                users_root = home_p.parent
                if users_root.is_dir():
                    sps_dirs.extend(
                        u / "sps" / "spsDebug"
                        for u in sorted(users_root.iterdir(), key=lambda x: str(x).lower())
                        if u.is_dir()
                    )
            except OSError:
                pass
    else:
        sps_dirs = [Path(d).expanduser() for d in sps_debug_dirs]

    for d in _unique_paths(sps_dirs):
        if not d.is_dir():
            continue
        try:
            files = sorted(
                d.glob("VIT2*.txt"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            continue
        for f in files:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            code = parse_vit_shopcode(text)
            if code:
                return code, f"SPS {f.name}"

    plan_dirs = _unique_paths([*base_dirs, home_p / "Desktop"])
    for d in plan_dirs:
        for name in ("FLASH_PLAN.txt", "MT35E_FLASH_PLAN.txt"):
            p = d / name
            if p.is_file():
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                code = parse_flash_plan_shopcode(text)
                if code:
                    return code, tr(f"файл {p.name}")

    return None, None
