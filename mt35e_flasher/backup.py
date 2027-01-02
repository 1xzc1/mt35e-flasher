"""Live ECU backup and identifier dump before programming (P0 safety)."""

from __future__ import annotations
from .i18n import tr

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .firmware import FirmwareImage
from .gui_logic import MT35E_STOCK_SHA256
from .kwp import Dtc, KwpClient, format_hex
from .mt35e import (
    MT35E_PROG_SIZE,
    FlashError,
    IdentificationResult,
    decode_ident_value,
    identify_ecu,
    mt35e_image_checksum,
    mt35e_read_flash,
    mt35e_verify_calibration_checksum,
    read_dtc_auto,
)

ProgressFn = Callable[[int, int], None]
StepFn = Callable[[str], None]
IDENTIFIER_IDS = tuple(range(0x80, 0xA0))
# The live backup is ~0.5 MiB plus JSON; require a safety margin before a
# 10–13 minute read (portable USB sticks / Program Files may be read-only).
MIN_BACKUP_FREE_BYTES = 10 * 1024 * 1024
DEFAULT_BACKUP_SETTLE_DELAY_S = 0.5
DEFAULT_READ_BLOCK_TIMEOUT_MS = 5000


@dataclass(frozen=True)
class BackupTargetCheck:
    """Result of checking the backup directory before a long read."""

    path: Path
    free_bytes: int
    min_free_bytes: int

    @property
    def free_mb(self) -> float:
        return self.free_bytes / (1024 * 1024)

    @property
    def min_free_mb(self) -> float:
        return self.min_free_bytes / (1024 * 1024)

    def line(self) -> str:
        return (
            tr(f"папка бэкапа {self.path}: запись доступна, свободно "
            f"{self.free_mb:.1f} МБ (нужно ≥ {self.min_free_mb:.0f} МБ)")
        )


def check_backup_target(
    out_dir: str | Path,
    *,
    min_free_bytes: int = MIN_BACKUP_FREE_BYTES,
) -> BackupTargetCheck:
    """Verify the backup directory is writable and has enough free space.

    Creates the directory if needed, probes write permission with a small
    temporary file (removed immediately) and checks ``shutil.disk_usage``.
    Raises :class:`FlashError` with an actionable message on any problem.
    """
    path = Path(out_dir).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FlashError(tr(f"папка для живого бэкапа {path} недоступна: {exc}")) from exc
    if not path.is_dir():
        raise FlashError(tr(f"путь для живого бэкапа {path} не является папкой"))
    probe = path / f".mt35e_write_test_{os.getpid()}_{time.time_ns()}.tmp"
    try:
        probe.write_bytes(b"probe")
    except OSError as exc:
        raise FlashError(
            tr(f"нет прав на запись в папку живого бэкапа {path}: {exc} "
            "(запустите из папки с правами записи, например не из Program Files)")
        ) from exc
    finally:
        try:
            probe.unlink()
        except OSError:
            pass
    try:
        free = shutil.disk_usage(path).free
    except OSError as exc:
        raise FlashError(tr(f"не удалось проверить свободное место в {path}: {exc}")) from exc
    if free < min_free_bytes:
        raise FlashError(
            tr(f"недостаточно свободного места для живого бэкапа в {path}: "
            f"свободно {free / (1024 * 1024):.1f} МБ, нужно не менее "
            f"{min_free_bytes / (1024 * 1024):.0f} МБ — освободите диск или укажите "
            "другую папку (--live-backup-dir / backups)")
        )
    return BackupTargetCheck(path=path, free_bytes=free, min_free_bytes=min_free_bytes)


@dataclass(frozen=True)
class ExistingBackupCheck:
    """Result of validating a user-selected existing backup file."""

    path: Path
    size: int
    sha256: str
    sum16: int
    is_stock: bool

    def line(self) -> str:
        kind = tr("стоковый SPS") if self.is_stock else tr("модифицированный")
        return (
            tr(f"{self.path.name}: {self.size} байт, SHA-256 {self.sha256[:16]}…, "
            f"sum16 {self.sum16:04X}, КС OK, {kind}")
        )


def validate_existing_backup(path: str | Path) -> ExistingBackupCheck:
    """Validate a user-selected existing backup before skipping the live read."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FlashError(tr(f"файл существующего бэкапа не найден: {p}"))
    data = p.read_bytes()
    if len(data) != MT35E_PROG_SIZE:
        raise FlashError(
            tr(f"существующий бэкап {p}: размер {len(data)} байт, нужен ровно "
            f"{MT35E_PROG_SIZE} (480 КиБ)")
        )
    if not mt35e_verify_calibration_checksum(data):
        raise FlashError(
            tr(f"существующий бэкап {p}: внутренняя КС/маркер (0xDC) неверны — "
            "это не валидный образ MT35E 2.1")
        )
    sha = hashlib.sha256(data).hexdigest()
    return ExistingBackupCheck(
        path=p,
        size=len(data),
        sha256=sha,
        sum16=mt35e_image_checksum(data),
        is_stock=sha == MT35E_STOCK_SHA256,
    )


@dataclass(frozen=True)
class LiveBackupResult:
    backup_path: Path
    ident_json_path: Path
    log_ident_json_path: Path | None
    vin: str | None
    shopcode: str | None
    programming_date: str | None
    sha256: str
    sum16: int
    size: int
    is_stock: bool
    elapsed_s: float
    ident: IdentificationResult
    dtcs_before: tuple[Dtc, ...] | None = None


def _safe_token(value: str | None) -> str:
    text = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "")).strip("_")
    return text[:32]


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def build_identifiers_payload(
    ident: IdentificationResult,
    *,
    backup_path: Path | None = None,
    sha256: str | None = None,
    sum16: int | None = None,
    size: int | None = None,
    is_stock: bool | None = None,
    adapter: str = "",
    voltage_mv: int | None = None,
    dtcs_before: Sequence[Dtc] | None = None,
    dtc_before_error: str | None = None,
) -> dict:
    """JSON-serializable identifiers (1A 80..9F) and backup metadata."""
    ids: dict[str, dict[str, str]] = {}
    for ident_id, raw in sorted(ident.values.items()):
        ids[f"0x{ident_id:02X}"] = {
            "raw_hex": format_hex(raw),
            "decoded": decode_ident_value(raw, ident_id),
        }
    errors = {f"0x{k:02X}": v for k, v in sorted(ident.errors.items())}
    payload: dict = {
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "vin": ident.vin,
        "shopcode": ident.shopcode,
        "programming_date": ident.programming_date,
        "looks_like_mt35e": ident.looks_like_mt35e,
        "identifiers": ids,
        "identifier_errors": errors,
        "dtcs_before": (
            [
                {"code": f"P{d.code:04X}", "code_num": d.code, "status": d.status}
                for d in dtcs_before
            ]
            if dtcs_before is not None
            else None
        ),
        "dtc_before_error": dtc_before_error,
    }
    if backup_path is not None:
        payload["backup"] = {
            "file": backup_path.name,
            "size": size,
            "sha256": sha256,
            "sum16": f"{sum16:04X}" if sum16 is not None else None,
            "matches_stock": is_stock,
            "address_range": "0xA08000..0xA7FFFF",
            "adapter": adapter,
            "voltage_mv": voltage_mv,
        }
    return payload


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def make_live_backup(
    client: KwpClient,
    *,
    out_dir: str | Path = "backups",
    log_path: str | Path | None = None,
    timestamp: str | None = None,
    progress: ProgressFn | None = None,
    step: StepFn | None = None,
    reset_delay_s: float = 0.8,
    settle_delay_s: float = DEFAULT_BACKUP_SETTLE_DELAY_S,
    read_block_timeout_ms: int = DEFAULT_READ_BLOCK_TIMEOUT_MS,
    adapter_label: str = "",
    voltage_mv: int | None = None,
    ident_ids: Iterable[int] = IDENTIFIER_IDS,
) -> LiveBackupResult:
    """Read identifiers (1A 80..9F) + full 491520-byte FLASH before erase.

    Before the long read the backup directory is checked for write permission
    and free space (at least 10 MiB).  The backup and JSON are written before
    the ECU reset; then the ECU is reset (11 01), the adapter RX buffer is
    cleared, K-line fast init is performed and a short settle pause follows
    (``settle_delay_s``) with a second buffer clear, so the following
    ``program`` sequence (10 85 -> 27 01/02 -> 31 01) starts from a clean
    normal session.  If the backup read fails, no write is allowed to start.
    """
    started = time.monotonic()
    target = check_backup_target(out_dir)
    out_dir_p = target.path
    if step is not None:
        step(target.line())
    ts = timestamp or time.strftime("%Y%m%d-%H%M%S")
    ts_safe = _safe_token(ts) or "now"

    ident = identify_ecu(client, ids=tuple(ident_ids))
    dtcs_before: tuple[Dtc, ...] | None = None
    dtc_before_error: str | None = None
    try:
        dtc_list, _variant = read_dtc_auto(client)
        dtcs_before = tuple(dtc_list)
    except Exception as exc:  # noqa: BLE001 - snapshot is advisory
        dtc_before_error = str(exc)
    old_auto_recover = client.auto_recover
    client.auto_recover = False
    try:
        safe_vin = _safe_token(ident.vin) or "ECU"
        backup_path = _unique_path(out_dir_p / f"{safe_vin}_{ts_safe}.bin")

        data = mt35e_read_flash(
            client,
            reset=False,
            progress=progress,
            block_timeout_ms=read_block_timeout_ms,
        )
        img = FirmwareImage(data=data)
        saved = img.write_atomic(backup_path)
        if saved.read_bytes() != data:
            raise FlashError(tr(f"записанный живой бэкап {saved} не совпадает с прочитанными данными"))
        sha256 = img.sha256
        sum16 = mt35e_image_checksum(data)
        is_stock = sha256 == MT35E_STOCK_SHA256

        payload = build_identifiers_payload(
            ident,
            backup_path=saved,
            sha256=sha256,
            sum16=sum16,
            size=len(data),
            is_stock=is_stock,
            adapter=adapter_label,
            voltage_mv=voltage_mv,
            dtcs_before=dtcs_before,
            dtc_before_error=dtc_before_error,
        )
        ident_json_path = saved.with_name(saved.stem + "_ident.json")
        _write_json(ident_json_path, payload)
        log_ident_json_path: Path | None = None
        if log_path is not None:
            lp = Path(log_path).expanduser()
            log_ident_json_path = lp.with_name(lp.stem + "_ident.json")
            _write_json(log_ident_json_path, payload)

        # Return the ECU to a clean state for the programming sequence.  The
        # backup is already safely on disk if this fails.  SPS/program address
        # all 11 01/81 frames in long format, so keep long_format=True here as
        # well.  Clearing the adapter RX buffer before fast init and after a
        # short settle pause guarantees that no stale bytes from the 10-13
        # minute read remain when 10 85 starts.
        old_long = client.long_format
        client.long_format = True
        try:
            try:
                resp = client.request(b"\x11\x01", timeout_ms=5000)
                if not resp or resp[0] != 0x51:
                    raise FlashError(tr(f"11 01: неожиданный ответ {format_hex(resp)}"))
                if reset_delay_s > 0:
                    time.sleep(reset_delay_s)
                client.clear_buffers()
                client.start_communication("fast", timeout_ms=6000)
                if settle_delay_s > 0:
                    time.sleep(settle_delay_s)
                client.clear_buffers()
            except Exception as exc:  # noqa: BLE001
                raise FlashError(
                    tr(f"живой бэкап сохранён ({saved}), но не удалось перезапустить сессию ЭБУ: {exc}")
                ) from exc
        finally:
            client.long_format = old_long
        if step is not None:
            step(
                tr(f"Переинициализация после бэкапа (11 01 → fast init → пауза "
                f"{settle_delay_s:.1f} с) — выполнено")
            )

        return LiveBackupResult(
            backup_path=saved,
            ident_json_path=ident_json_path,
            log_ident_json_path=log_ident_json_path,
            vin=ident.vin,
            shopcode=ident.shopcode,
            programming_date=ident.programming_date,
            sha256=sha256,
            sum16=sum16,
            size=len(data),
            is_stock=is_stock,
            elapsed_s=time.monotonic() - started,
            ident=ident,
            dtcs_before=dtcs_before,
        )
    finally:
        client.auto_recover = old_auto_recover
