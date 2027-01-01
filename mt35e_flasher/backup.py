"""Live ECU backup and identifier dump before programming (P0 safety)."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .firmware import FirmwareImage
from .gui_logic import MT35E_STOCK_SHA256
from .kwp import KwpClient, format_hex
from .mt35e import (
    FlashError,
    IdentificationResult,
    decode_ident_value,
    identify_ecu,
    mt35e_image_checksum,
    mt35e_read_flash,
)

ProgressFn = Callable[[int, int], None]
IDENTIFIER_IDS = tuple(range(0x80, 0xA0))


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
    reset_delay_s: float = 0.8,
    adapter_label: str = "",
    voltage_mv: int | None = None,
    ident_ids: Iterable[int] = IDENTIFIER_IDS,
) -> LiveBackupResult:
    """Read identifiers (1A 80..9F) + full 491520-byte FLASH before erase.

    The backup and JSON are written before the ECU reset; then the ECU is reset
    (11 01) and K-line fast init is attempted so the following program sequence
    starts from a clean normal session.  If the backup read fails, no write is
    allowed to start.
    """
    started = time.monotonic()
    out_dir_p = Path(out_dir).expanduser()
    out_dir_p.mkdir(parents=True, exist_ok=True)
    ts = timestamp or time.strftime("%Y%m%d-%H%M%S")
    ts_safe = _safe_token(ts) or "now"

    ident = identify_ecu(client, ids=tuple(ident_ids))
    safe_vin = _safe_token(ident.vin) or "ECU"
    backup_path = _unique_path(out_dir_p / f"{safe_vin}_{ts_safe}.bin")

    data = mt35e_read_flash(client, reset=False, progress=progress)
    img = FirmwareImage(data=data)
    saved = img.write_atomic(backup_path)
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
    )
    ident_json_path = saved.with_name(saved.stem + "_ident.json")
    _write_json(ident_json_path, payload)
    log_ident_json_path: Path | None = None
    if log_path is not None:
        lp = Path(log_path).expanduser()
        log_ident_json_path = lp.with_name(lp.stem + "_ident.json")
        _write_json(log_ident_json_path, payload)

    # Return the ECU to a clean state for the programming sequence.  The
    # backup is already safely on disk if this fails.
    try:
        client.request(b"\x11\x01", timeout_ms=5000)
        if reset_delay_s > 0:
            time.sleep(reset_delay_s)
        client.start_communication("fast", timeout_ms=6000)
    except Exception as exc:  # noqa: BLE001
        raise FlashError(
            f"живой бэкап сохранён ({saved}), но не удалось перезапустить сессию ЭБУ: {exc}"
        ) from exc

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
    )
