"""Explicit recovery mode for an interrupted programming session.

If power/K-line was lost after erase (31 01) but before all 1967 blocks were
written, normal 1A 80 identification may return NRC/garbage and the regular
compatibility check would block a retry.  A fresh live backup (``<...>.bin`` +
``<...>_ident.json``) taken by this tool shortly before the failure contains
the original 1A 80 record; it can be used **explicitly** (GUI button/CLI
``--recover``) to prove that the selected firmware matches the car before
starting a clean 10 85 -> ... -> 31 01 sequence.  It is never a silent bypass.
"""

from __future__ import annotations
from .i18n import tr

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

from .compat import SoftwareCompat, check_software_compat
from .mt35e import (
    MT35E_PROG_SIZE,
    IdentificationResult,
    parse_ident_80,
    mt35e_image_checksum,
    mt35e_verify_calibration_checksum,
)

RECOVERY_MAX_AGE_HOURS = 2.0


@dataclass(frozen=True)
class RecoveryBackup:
    """Validated backup pair usable for explicit interrupted-flash recovery."""

    backup_path: Path
    ident_json_path: Path
    vin: str | None
    shopcode: str | None
    programming_date: str | None
    sha256: str
    sum16: int
    size: int
    raw_ident_80: bytes
    ident: IdentificationResult
    compat: SoftwareCompat
    mtime: float

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - self.mtime)

    def lines(self) -> list[str]:
        out = [
            tr(f"Бэкап для восстановления: {self.backup_path}"),
            tr(f"  идентификаторы: {self.ident_json_path.name}"),
            tr(f"  размер: {self.size} байт; SHA-256: {self.sha256}"),
            tr(f"  sum16 (31 02): {self.sum16:04X}; возраст: {self.age_seconds / 60:.1f} мин"),
            tr(f"  VIN: {self.vin or '—'}; Shopcode: {self.shopcode or '—'}; "
            f"дата программирования: {self.programming_date or '—'}"),
            tr(f"  токены 1A 80 совпадают с образом: {', '.join(t.value for t in self.compat.tokens)}"),
        ]
        return out


def _extract_raw80(payload: dict) -> bytes:
    ids = payload.get("identifiers")
    if not isinstance(ids, dict):
        raise ValueError(tr("в JSON нет объекта identifiers"))
    entry = ids.get("0x80")
    if not isinstance(entry, dict) or not isinstance(entry.get("raw_hex"), str):
        raise ValueError(tr("в JSON нет сырого ответа 1A 80 (identifiers['0x80']['raw_hex'])"))
    try:
        raw = bytes.fromhex(entry["raw_hex"])
    except ValueError as exc:
        raise ValueError(tr(f"некорректный raw_hex 1A 80: {exc}")) from exc
    if len(raw) < 31:
        raise ValueError(tr("ответ 1A 80 слишком короткий"))
    return raw


def load_recovery_pair(
    backup_path: str | Path,
    ident_json_path: str | Path,
    *,
    max_age_hours: float | None = RECOVERY_MAX_AGE_HOURS,
    now: float | None = None,
) -> RecoveryBackup:
    """Validate a backup ``.bin`` + ``_ident.json`` pair for recovery."""
    bin_p = Path(backup_path).expanduser()
    json_p = Path(ident_json_path).expanduser()
    if not bin_p.is_file():
        raise ValueError(tr(f"файл бэкапа не найден: {bin_p}"))
    if not json_p.is_file():
        raise ValueError(tr(f"JSON идентификаторов не найден: {json_p}"))
    try:
        payload = json.loads(json_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(tr(f"не удалось прочитать {json_p}: {exc}")) from exc
    if not isinstance(payload, dict):
        raise ValueError(tr(f"{json_p}: ожидается JSON-объект"))
    raw80 = _extract_raw80(payload)
    info = parse_ident_80(raw80)
    ident = IdentificationResult(values={0x80: raw80})
    if not info.vin or not info.shopcode:
        raise ValueError(tr("в 1A 80 бэкапа нет VIN или Shopcode"))
    if not ident.looks_like_mt35e:
        raise ValueError(tr("1A 80 бэкапа не опознан как запись MT35E/Delphi"))

    try:
        data = bin_p.read_bytes()
    except OSError as exc:
        raise ValueError(tr(f"не удалось прочитать {bin_p}: {exc}")) from exc
    if len(data) != MT35E_PROG_SIZE:
        raise ValueError(
            tr(f"размер бэкапа {len(data)} байт не равен {MT35E_PROG_SIZE} (480 КиБ)")
        )
    if not mt35e_verify_calibration_checksum(data):
        raise ValueError(tr("внутренняя КС/маркер бэкапа неверны — это не валидный образ MT35E 2.1"))
    sha256 = hashlib.sha256(data).hexdigest()
    stored_sha = None
    backup_meta = payload.get("backup")
    if isinstance(backup_meta, dict):
        stored_sha = backup_meta.get("sha256")
    if stored_sha and str(stored_sha).lower() != sha256:
        raise ValueError(tr("SHA-256 файла бэкапа не совпадает с SHA-256 в _ident.json"))
    compat = check_software_compat(data, raw80)
    if not compat.ok:
        raise ValueError(
            tr("токены 1A 80 из _ident.json не совпадают с образом бэкапа: ") + compat.summary
        )

    mtime = max(bin_p.stat().st_mtime, json_p.stat().st_mtime)
    if max_age_hours is not None:
        cur = time.time() if now is None else now
        age_hours = max(0.0, cur - mtime) / 3600.0
        if age_hours > max_age_hours:
            raise ValueError(
                tr(f"бэкап слишком старый: {age_hours:.1f} ч (допускается {max_age_hours:.1f} ч)")
            )
    return RecoveryBackup(
        backup_path=bin_p,
        ident_json_path=json_p,
        vin=info.vin,
        shopcode=info.shopcode,
        programming_date=info.programming_date,
        sha256=sha256,
        sum16=mt35e_image_checksum(data),
        size=len(data),
        raw_ident_80=raw80,
        ident=ident,
        compat=compat,
        mtime=mtime,
    )


def find_recent_backup(
    out_dir: str | Path = "backups",
    *,
    max_age_hours: float = RECOVERY_MAX_AGE_HOURS,
    now: float | None = None,
) -> RecoveryBackup | None:
    """Return the newest valid backup pair in *out_dir* younger than the limit.

    Scans ``*_ident.json`` whose matching ``<stem>.bin`` exists, validates each
    pair (size, internal checksum, SHA, tokens, age) and returns the newest
    valid one.  Returns ``None`` if there is no suitable pair.
    """
    directory = Path(out_dir).expanduser()
    if not directory.is_dir():
        return None
    candidates: list[tuple[float, Path, Path]] = []
    for ident_path in directory.glob("*_ident.json"):
        stem = ident_path.name[: -len("_ident.json")]
        if not stem:
            continue
        bin_path = ident_path.with_name(stem + ".bin")
        if not bin_path.is_file():
            continue
        try:
            mtime = max(bin_path.stat().st_mtime, ident_path.stat().st_mtime)
        except OSError:
            continue
        candidates.append((mtime, bin_path, ident_path))
    for _mtime, bin_path, ident_path in sorted(candidates, key=lambda item: item[0], reverse=True):
        try:
            return load_recovery_pair(
                bin_path,
                ident_path,
                max_age_hours=max_age_hours,
                now=now,
            )
        except ValueError:
            continue
    return None
