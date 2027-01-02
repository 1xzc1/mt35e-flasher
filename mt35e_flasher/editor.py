"""Mini firmware editor for MT35E 2.1 (x0900001): system toggles + fan thresholds.

Only confirmed patches are applied:
  * EGR: zero both target-opening maps and EGR DTC masks (P0400/P1405);
  * E2: zero rear O2 / catalyst DTC masks (P0136 x3, P0141, P0420);
  * fan: table H (0x73398..0x7339F), four [off, on] raw pairs.

The original image is never modified on disk unless the user explicitly saves
over it; all other bytes are preserved as-is.
"""

from __future__ import annotations
from .i18n import tr

import base64
import gzip
import hashlib
import json
import os
import re
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .compat import is_confirmed_x0900001
from .firmware import FirmwareError, FirmwareImage, load_firmware
from .gui_logic import MT35E_STOCK_SHA256
from .mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_PROG_SIZE,
    mt35e_calibration_marker,
    mt35e_fix_calibration_checksum,
    mt35e_image_checksum,
    mt35e_verify_calibration_checksum,
)

# ---------------------------------------------------------------------------
# Confirmed patch locations (x0900001)
# ---------------------------------------------------------------------------

EGR_MAP_RANGES = ((0x724D0, 0x726CE),)  # two 255-byte target-opening maps
EGR_MASK_WORDS = (0x72CA6, 0x72CA8, 0x72CAA, 0x72CFC, 0x72CFE)
E2_MASK_WORDS = (0x72C6A, 0x72C6C, 0x72C6E, 0x72C70, 0x72CAC)

FAN_H_OFF = 0x73398
FAN_STAGES = 4
FAN_PRESET_NAME = "108/105 → 112/109 → 114/111"
# [off, on] raw pairs for stages 1..4 (table H).
FAN_PRESET_RAW: tuple[int, ...] = (195, 199, 200, 204, 203, 207, 203, 207)
FAN_STOCK_RAW: tuple[int, ...] = (199, 203, 202, 206, 205, 209, 205, 209)
# (on °C, off °C) for the preset, used for display/tests.
FAN_PRESET_STAGES_C: tuple[tuple[int, int], ...] = ((108, 105), (112, 109), (114, 111), (114, 111))
FAN_MIN_TEMP_C = 40
FAN_MAX_TEMP_C = 140
FAN_PROFILES_FILENAME = "fan_profiles.json"
FAN_PROFILES_ENV = "MT35E_FAN_PROFILES"

# Stock EGR maps (zlib+base64, 510 bytes) used to restore EGR ON when the opened
# file already has them zeroed (e.g. an EGR-off candidate).
_STOCK_EGR_MAPS = zlib.decompress(
    base64.b64decode(
        "eNqN0G0LgjAQB/BBDKIXCW4+nc71oCste2AVlQV+/0/VRagnQfR/dz/utt0Y+44EAElBawCH1JBh9IQT0NjD+bADxnw0HJHjUStQvLNQYXsT7DCreRJ1I9barZnFIYFjuUwjn0CVY0MH0tpNlkLQgWOM+Q1/RCTKE1MC9bO5F0oQaJpzoSSF284o3+uhviL0L2X1w5a5BgLX/XpBlmO3U5nPkqA/43IolimQQ8/4Xyr0ejhVBiekJJDr2BeCAG7vue6negFpnRx7"
    )
)
assert len(_STOCK_EGR_MAPS) == 0x726CE - 0x724D0

_STOCK_EGR_MASKS: dict[int, bytes] = {
    0x72CA6: b"\x43\x01",
    0x72CA8: b"\x43\x01",
    0x72CAA: b"\x23\x01",
    0x72CFC: b"\x43\x01",
    0x72CFE: b"\x43\x01",
}
_STOCK_E2_MASKS: dict[int, bytes] = {off: b"\x43\x01" for off in E2_MASK_WORDS}

_EDITED_SUFFIX_RE = re.compile(r"_edited(_\d+)?$")


class UnconfirmedRevisionError(FirmwareError):
    """Image is not the confirmed x0900001 revision; explicit override needed."""


# ---------------------------------------------------------------------------
# Fan temperature helpers (same model as fan_threshold_model.py)
# ---------------------------------------------------------------------------

def ect_from_raw(raw: int) -> int:
    """Displayed ECT °C for a table-H raw threshold value (E09=194)."""
    return ((int(raw) - 1) * 3) // 4 - 40


def raw_for_ect(temp_c: int) -> int:
    """Find the table-H byte whose ECT display best matches ``temp_c``."""
    if isinstance(temp_c, bool) or not isinstance(temp_c, int):
        raise ValueError(tr("температура должна быть целым числом °C"))
    if not (FAN_MIN_TEMP_C <= temp_c <= FAN_MAX_TEMP_C):
        raise ValueError(
            tr(f"температура {temp_c} °C вне диапазона {FAN_MIN_TEMP_C}..{FAN_MAX_TEMP_C} °C")
        )
    best_raw = 0
    best_diff = 10**9
    for raw in range(256):
        diff = abs(ect_from_raw(raw) - temp_c)
        if diff < best_diff:
            best_diff = diff
            best_raw = raw
            if diff == 0:
                break
    if best_diff != 0:
        raise ValueError(tr(f"невозможно представить {temp_c} °C порогом таблицы H"))
    return best_raw


@dataclass(frozen=True)
class ToggleState:
    """Boolean system state detected in the image (None = mixed/unknown)."""

    enabled: bool | None
    detail: str


@dataclass(frozen=True)
class FanStageC:
    stage: int
    on_c: int
    off_c: int


@dataclass(frozen=True)
class FanProfile:
    """Named set of four (on °C, off °C) fan threshold pairs."""

    name: str
    stages: tuple[tuple[int, int], ...]

    def stages_text(self) -> str:
        return " → ".join(f"{on}/{off}" for on, off in self.stages)


def validate_fan_stages(stages: Sequence[Sequence[int]]) -> tuple[tuple[int, int], ...]:
    """Validate four (on, off) temperature pairs; return normalized tuples."""
    if len(stages) != FAN_STAGES:
        raise ValueError(tr(f"нужно {FAN_STAGES} ступени вентилятора"))
    out: list[tuple[int, int]] = []
    for i, pair in enumerate(stages):
        try:
            on_c, off_c = int(pair[0]), int(pair[1])
        except Exception as exc:  # noqa: BLE001
            raise ValueError(tr(f"ступень {i + 1}: нужны два целых значения °C")) from exc
        if on_c <= off_c:
            raise ValueError(
                tr(f"ступень {i + 1}: температура включения ({on_c}) должна быть выше выключения ({off_c})")
            )
        try:
            raw_for_ect(on_c)
            raw_for_ect(off_c)
        except ValueError as exc:
            raise ValueError(tr(f"ступень {i + 1}: {exc}")) from exc
        out.append((on_c, off_c))
    return tuple(out)


def default_fan_profiles_path(base_dir: str | Path | None = None) -> Path:
    """Local JSON preset store (override with ``MT35E_FAN_PROFILES``)."""
    env = os.environ.get(FAN_PROFILES_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    if base_dir is not None:
        return Path(base_dir).expanduser() / FAN_PROFILES_FILENAME
    return Path(FAN_PROFILES_FILENAME)


def _write_fan_profiles(path: Path, profiles: Sequence[FanProfile]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "profiles": [
            {"name": p.name, "stages": [[on, off] for on, off in p.stages]}
            for p in profiles
        ],
    }
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def load_fan_profiles(path: str | Path | None = None) -> list[FanProfile]:
    """Load local JSON fan presets; missing file = no profiles."""
    p = Path(path).expanduser() if path is not None else default_fan_profiles_path()
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(tr(f"не удалось прочитать профили {p}: {exc}")) from exc
    if isinstance(raw, dict):
        items = raw.get("profiles", [])
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError(tr(f"{p}: ожидается JSON-объект с полем profiles"))
    if not isinstance(items, list):
        raise ValueError(tr(f"{p}: поле profiles должно быть списком"))
    by_name: dict[str, FanProfile] = {}
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(tr(f"{p}: профиль #{idx + 1} должен быть объектом"))
        name = str(item.get("name", "")).strip()
        if not name:
            raise ValueError(tr(f"{p}: профиль #{idx + 1} без названия"))
        stages_raw = item.get("stages")
        if not isinstance(stages_raw, (list, tuple)):
            raise ValueError(tr(f"{p}: профиль «{name}» без поля stages"))
        try:
            stages = validate_fan_stages(stages_raw)
        except ValueError as exc:
            raise ValueError(tr(f"{p}: профиль «{name}»: {exc}")) from exc
        by_name[name.casefold()] = FanProfile(name=name, stages=stages)
    return list(by_name.values())


def save_fan_profile(
    name: str,
    stages: Sequence[Sequence[int]],
    path: str | Path | None = None,
) -> FanProfile:
    """Save/replace a named fan preset in the local JSON file."""
    clean = str(name).strip()
    if not clean:
        raise ValueError(tr("название профиля не задано"))
    if len(clean) > 80:
        raise ValueError(tr("название профиля слишком длинное (максимум 80 символов)"))
    profile = FanProfile(name=clean, stages=validate_fan_stages(stages))
    p = Path(path).expanduser() if path is not None else default_fan_profiles_path()
    profiles = load_fan_profiles(p)
    replaced = False
    out: list[FanProfile] = []
    for existing in profiles:
        if existing.name.casefold() == clean.casefold():
            out.append(profile)
            replaced = True
        else:
            out.append(existing)
    if not replaced:
        out.append(profile)
    _write_fan_profiles(p, out)
    return profile


def delete_fan_profile(name: str, path: str | Path | None = None) -> bool:
    """Remove a named fan preset; return True if something was removed."""
    key = str(name).strip().casefold()
    p = Path(path).expanduser() if path is not None else default_fan_profiles_path()
    profiles = load_fan_profiles(p)
    kept = [profile for profile in profiles if profile.name.casefold() != key]
    if len(kept) == len(profiles):
        return False
    _write_fan_profiles(p, kept)
    return True


class FirmwareEditor:
    """In-memory editor for a 480 KiB MT35E 2.1 image.

    Patch offsets and the calibration-checksum field are confirmed only for the
    x0900001 revision (tokens Z16XEP / D06001 / 12249823 JY / FHWC).  Other
    revisions can still be edited, but require an explicit
    ``allow_unknown_revision=True`` (the GUI asks the user for confirmation):
    the same offsets are applied to the new image and the report is marked as
    unverified.
    """

    def __init__(
        self,
        data: bytes,
        *,
        path: str | Path | None = None,
        allow_unknown_revision: bool = False,
    ) -> None:
        loaded = bytes(data)
        if len(loaded) != MT35E_PROG_SIZE:
            raise FirmwareError(
                tr(f"размер образа {len(loaded)} байт не равен {MT35E_PROG_SIZE} (480 КиБ)")
            )
        if mt35e_calibration_marker(loaded) != MT35E_CAL_CHECKSUM_MARKER:
            raise FirmwareError(
                tr(f"маркер 0x{mt35e_calibration_marker(loaded):02X} не равен 0xDC — "
                "это не образ MT35E 2.1")
            )
        self.confirmed_revision = is_confirmed_x0900001(loaded)
        self.unverified_revision = not self.confirmed_revision
        if self.unverified_revision and not allow_unknown_revision:
            raise UnconfirmedRevisionError(
                tr("образ не опознан как подтверждённая ревизия x0900001 "
                "(Z16XEP / D06001 / 12249823 JY / FHWC) — смещения патчей и КС "
                "могут не подходить для другой ревизии ПО; откройте его с явным "
                "подтверждением (allow_unknown_revision=True / «Всё равно открыть»)")
            )
        self.loaded_bytes = loaded
        self.path: str | None = str(path) if path is not None else None
        self.changes_report_path: Path | None = None
        self.checksum_fixed_on_load = not mt35e_verify_calibration_checksum(loaded)
        baseline = mt35e_fix_calibration_checksum(loaded)
        self._baseline = bytearray(baseline)
        self.data = bytearray(baseline)

        maps_active = any(b != 0 for start, end in EGR_MAP_RANGES for b in baseline[start:end])
        masks_active = any(
            bytes(baseline[off : off + 2]) != b"\x00\x00" for off in EGR_MASK_WORDS
        )
        if maps_active:
            start, end = EGR_MAP_RANGES[0]
            self._egr_maps_on = bytes(baseline[start:end])
        else:
            self._egr_maps_on = _STOCK_EGR_MAPS
        self._egr_masks_on = {
            off: (bytes(baseline[off : off + 2]) if masks_active else _STOCK_EGR_MASKS[off])
            for off in EGR_MASK_WORDS
        }
        e2_active = any(
            bytes(baseline[off : off + 2]) != b"\x00\x00" for off in E2_MASK_WORDS
        )
        self._e2_masks_off = {
            off: (bytes(baseline[off : off + 2]) if e2_active else _STOCK_E2_MASKS[off])
            for off in E2_MASK_WORDS
        }

    # -- metadata ----------------------------------------------------------
    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def sum16(self) -> int:
        return mt35e_image_checksum(bytes(self.data))

    @property
    def is_stock(self) -> bool:
        return self.sha256 == MT35E_STOCK_SHA256

    @property
    def has_unsaved_changes(self) -> bool:
        return bytes(self.data) != bytes(self._baseline)

    def _recalc_checksum(self) -> None:
        self.data = bytearray(mt35e_fix_calibration_checksum(bytes(self.data)))

    def reset_changes(self) -> None:
        self.data = bytearray(self._baseline)

    # -- EGR ---------------------------------------------------------------
    def _egr_maps_zero(self) -> bool:
        return all(b == 0 for start, end in EGR_MAP_RANGES for b in self.data[start:end])

    def _egr_masks_zero(self) -> bool:
        return all(bytes(self.data[off : off + 2]) == b"\x00\x00" for off in EGR_MASK_WORDS)

    def egr_state(self) -> ToggleState:
        maps_zero = self._egr_maps_zero()
        masks_zero = self._egr_masks_zero()
        if maps_zero and masks_zero:
            return ToggleState(False, tr("EGR отключён: карты и маски P0400/P1405 обнулены"))
        if not maps_zero and not masks_zero:
            return ToggleState(True, tr("EGR активен: карты и маски P0400/P1405 на месте"))
        parts = []
        parts.append(tr("карты открытия обнулены") if maps_zero else tr("карты открытия не нулевые"))
        parts.append(tr("маски DTC обнулены") if masks_zero else tr("маски DTC не нулевые"))
        return ToggleState(None, tr("EGR: смешанное состояние (") + ", ".join(parts) + ")")

    def set_egr(self, enabled: bool) -> None:
        if enabled:
            start, end = EGR_MAP_RANGES[0]
            self.data[start:end] = self._egr_maps_on
            for off, value in self._egr_masks_on.items():
                self.data[off : off + 2] = value
        else:
            for start, end in EGR_MAP_RANGES:
                self.data[start:end] = b"\x00" * (end - start)
            for off in EGR_MASK_WORDS:
                self.data[off : off + 2] = b"\x00\x00"
        self._recalc_checksum()

    # -- E2 ----------------------------------------------------------------
    def _e2_masks_zero(self) -> bool:
        return all(bytes(self.data[off : off + 2]) == b"\x00\x00" for off in E2_MASK_WORDS)

    def e2_state(self) -> ToggleState:
        zero_count = sum(
            1 for off in E2_MASK_WORDS if bytes(self.data[off : off + 2]) == b"\x00\x00"
        )
        if zero_count == len(E2_MASK_WORDS):
            return ToggleState(True, tr("E2 включён: маски P0136/P0141/P0420 обнулены"))
        if zero_count == 0:
            return ToggleState(False, tr("E2 выключен: маски P0136/P0141/P0420 активны"))
        return ToggleState(
            None, tr(f"E2: смешанное состояние ({zero_count} из {len(E2_MASK_WORDS)} масок обнулено)")
        )

    def set_e2(self, enabled: bool) -> None:
        for off in E2_MASK_WORDS:
            self.data[off : off + 2] = b"\x00\x00" if enabled else self._e2_masks_off[off]
        self._recalc_checksum()

    # -- fan ---------------------------------------------------------------
    def fan_raw(self) -> tuple[int, ...]:
        return tuple(self.data[FAN_H_OFF : FAN_H_OFF + 2 * FAN_STAGES])

    def fan_stages(self) -> list[FanStageC]:
        raw = self.fan_raw()
        return [
            FanStageC(
                stage=i + 1,
                on_c=ect_from_raw(raw[2 * i + 1]),
                off_c=ect_from_raw(raw[2 * i]),
            )
            for i in range(FAN_STAGES)
        ]

    def fan_profile(self) -> str:
        raw = self.fan_raw()
        if raw == FAN_PRESET_RAW:
            return tr(f"Наш профиль {FAN_PRESET_NAME}")
        if raw == FAN_STOCK_RAW:
            return tr("Стоковый профиль")
        return tr("Пользовательский профиль")

    def fan_is_preset(self) -> bool:
        return self.fan_raw() == FAN_PRESET_RAW

    def fan_is_stock(self) -> bool:
        return self.fan_raw() == FAN_STOCK_RAW

    def _set_fan_raw(self, values: Sequence[int]) -> None:
        if len(values) != 2 * FAN_STAGES:
            raise ValueError(tr(f"нужно {2 * FAN_STAGES} байт таблицы H"))
        raw = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 255):
                raise ValueError(tr(f"некорректный raw-порог {value!r}"))
            raw.append(value)
        for i in range(FAN_STAGES):
            off_raw, on_raw = raw[2 * i], raw[2 * i + 1]
            if on_raw <= off_raw:
                raise ValueError(tr(f"ступень {i + 1}: порог включения должен быть выше выключения"))
        self.data[FAN_H_OFF : FAN_H_OFF + 2 * FAN_STAGES] = bytes(raw)
        self._recalc_checksum()

    def set_fan_preset(self) -> None:
        self._set_fan_raw(FAN_PRESET_RAW)

    def set_fan_stock(self) -> None:
        self._set_fan_raw(FAN_STOCK_RAW)

    def set_fan_custom(self, stages: Sequence[tuple[int, int]]) -> None:
        """Set stages as (on °C, off °C) pairs; validates hysteresis and range."""
        if len(stages) != FAN_STAGES:
            raise ValueError(tr(f"нужно {FAN_STAGES} ступени"))
        raw: list[int] = []
        for i, pair in enumerate(stages):
            try:
                on_c, off_c = int(pair[0]), int(pair[1])
            except Exception as exc:  # noqa: BLE001
                raise ValueError(tr(f"ступень {i + 1}: нужны два целых значения °C")) from exc
            if on_c <= off_c:
                raise ValueError(
                    tr(f"ступень {i + 1}: температура включения ({on_c}) должна быть выше выключения ({off_c})")
                )
            raw.append(raw_for_ect(off_c))
            raw.append(raw_for_ect(on_c))
        self._set_fan_raw(raw)

    # -- changes report ----------------------------------------------------
    @staticmethod
    def _egr_state_of(data: bytes) -> ToggleState:
        maps_zero = all(b == 0 for start, end in EGR_MAP_RANGES for b in data[start:end])
        masks_zero = all(bytes(data[off : off + 2]) == b"\x00\x00" for off in EGR_MASK_WORDS)
        if maps_zero and masks_zero:
            return ToggleState(False, tr("EGR отключён: карты и маски P0400/P1405 обнулены"))
        if not maps_zero and not masks_zero:
            return ToggleState(True, tr("EGR активен: карты и маски P0400/P1405 на месте"))
        return ToggleState(None, tr("EGR: смешанное состояние"))

    @staticmethod
    def _e2_state_of(data: bytes) -> ToggleState:
        zero_count = sum(
            1 for off in E2_MASK_WORDS if bytes(data[off : off + 2]) == b"\x00\x00"
        )
        if zero_count == len(E2_MASK_WORDS):
            return ToggleState(True, tr("E2 включён: маски P0136/P0141/P0420 обнулены"))
        if zero_count == 0:
            return ToggleState(False, tr("E2 выключен: маски P0136/P0141/P0420 активны"))
        return ToggleState(None, tr(f"E2: смешанное состояние ({zero_count} из {len(E2_MASK_WORDS)})"))

    @staticmethod
    def _fan_profile_of_raw(raw: Sequence[int]) -> str:
        tup = tuple(raw)
        if tup == FAN_PRESET_RAW:
            return tr(f"Наш профиль {FAN_PRESET_NAME}")
        if tup == FAN_STOCK_RAW:
            return tr("Стоковый профиль")
        return tr("Пользовательский профиль")

    @staticmethod
    def _fan_stages_of_raw(raw: Sequence[int]) -> list[FanStageC]:
        return [
            FanStageC(
                stage=i + 1,
                on_c=ect_from_raw(raw[2 * i + 1]),
                off_c=ect_from_raw(raw[2 * i]),
            )
            for i in range(FAN_STAGES)
        ]

    def changes_report(self, saved_path: str | Path | None = None) -> str:
        """Human-readable summary of edits relative to the opened image."""
        before = bytes(self._baseline)
        after = bytes(self.data)
        saved = Path(saved_path).expanduser() if saved_path is not None else (
            Path(self.path) if self.path else None
        )
        lines: list[str] = [
            tr("Отчёт об изменениях MT35E Flasher"),
            tr(f"Дата: {time.strftime('%Y-%m-%d %H:%M:%S')}"),
        ]
        if self.unverified_revision:
            lines.append(
                tr("ВНИМАНИЕ: образ не опознан как подтверждённая ревизия x0900001 — "
                "применены смещения x0900001 (EGR/E2/вентилятор/КС); проверьте результат на ЭБУ!")
            )
        lines += [
            tr(f"Исходный файл: {self.path or tr('(не указан)')}"),
            tr(f"Сохранённый файл: {saved or tr('(не указан)')}"),
            tr(f"Размер: {len(after)} байт"),
            "",
            tr("Изменения относительно исходного образа:"),
        ]

        # EGR
        egr_before = self._egr_state_of(before)
        egr_after = self._egr_state_of(after)
        b_txt = _state_label(egr_before.enabled)
        a_txt = _state_label(egr_after.enabled)
        if egr_before.enabled == egr_after.enabled:
            lines.append(tr(f"  EGR: без изменений ({a_txt})"))
        else:
            lines.append(f"  EGR: {b_txt} -> {a_txt}")
            if egr_after.enabled is False:
                lines.append(
                    tr("    обнулены карты открытия 0x724D0..0x726CD (2×255 байт) и маски "
                    "P0400/P1405 (0x72CA6/8/A, 0x72CFC/FE)")
                )
            elif egr_after.enabled is True:
                lines.append(tr("    восстановлены карты открытия EGR и маски P0400/P1405"))

        # E2
        e2_before = self._e2_state_of(before)
        e2_after = self._e2_state_of(after)
        b_txt = _state_label(e2_before.enabled)
        a_txt = _state_label(e2_after.enabled)
        if e2_before.enabled == e2_after.enabled:
            lines.append(tr(f"  E2: без изменений ({a_txt})"))
        else:
            lines.append(f"  E2: {b_txt} -> {a_txt}")
            if e2_after.enabled is True:
                lines.append(
                    tr("    обнулены маски P0136 (×3), P0141, P0420 "
                    "(0x72C6A/6C/6E/70/AC)")
                )
            elif e2_after.enabled is False:
                lines.append(tr("    восстановлены маски P0136 (×3), P0141, P0420"))

        # Fan
        raw_before = tuple(before[FAN_H_OFF : FAN_H_OFF + 2 * FAN_STAGES])
        raw_after = tuple(after[FAN_H_OFF : FAN_H_OFF + 2 * FAN_STAGES])
        fan_before = self._fan_profile_of_raw(raw_before)
        fan_after = self._fan_profile_of_raw(raw_after)
        if raw_before == raw_after:
            stages_txt = ", ".join(
                tr(f"С{s.stage} {s.on_c}/{s.off_c}")
                for s in self._fan_stages_of_raw(raw_after)
            )
            lines.append(tr(f"  Вентилятор: без изменений ({fan_after}; {stages_txt} °C)"))
        else:
            lines.append(tr(f"  Вентилятор: {fan_before} -> {fan_after}"))
            before_stages = self._fan_stages_of_raw(raw_before)
            after_stages = self._fan_stages_of_raw(raw_after)
            for sb, sa in zip(before_stages, after_stages):
                if (sb.on_c, sb.off_c) != (sa.on_c, sa.off_c):
                    lines.append(
                        tr(f"    Ступень {sa.stage}: {sb.on_c}/{sb.off_c} -> "
                        f"{sa.on_c}/{sa.off_c} °C (вкл/выкл)")
                    )
            lines.append(
                tr("    таблица H 0x73398..0x7339F: ")
                + " ".join(f"{b:02X}" for b in raw_before)
                + " -> "
                + " ".join(f"{b:02X}" for b in raw_after)
            )

        # Checksums
        stored_before = int.from_bytes(before[0x70000:0x70002], "little")
        stored_after = int.from_bytes(after[0x70000:0x70002], "little")
        sum_before = mt35e_image_checksum(before)
        sum_after = mt35e_image_checksum(after)
        lines.append(
            tr(f"  Внутренняя КС: {stored_before:04X} -> {stored_after:04X} (маркер "
            f"0x{after[0x70002]:02X}); 31 02 (sum16): {sum_before:04X} -> {sum_after:04X}")
        )
        if self.checksum_fixed_on_load:
            orig_stored = int.from_bytes(self.loaded_bytes[0x70000:0x70002], "little")
            lines.append(
                tr(f"    примечание: при открытии внутренняя КС в файле была {orig_stored:04X} "
                f"и исправлена в памяти на {stored_before:04X}")
            )

        # Byte diff ranges
        ranges: list[tuple[int, int]] = []
        i = 0
        n = len(after)
        while i < n:
            if before[i] == after[i]:
                i += 1
                continue
            start = i
            while i < n and before[i] != after[i]:
                i += 1
            ranges.append((start, i))
        total = sum(e - s for s, e in ranges)
        if not ranges:
            lines.append(tr("  Изменения байт: нет"))
        else:
            lines.append(
                tr(f"  Изменено байт: {total} в {len(ranges)} диапазон(ах):")
            )
            for start, end in ranges:
                lines.append(tr(f"    0x{start:05X}..0x{end - 1:05X} — {end - start} байт"))
        lines.append("")
        lines.append(tr("Отчёт сформирован автоматически MT35E Flasher."))
        return "\n".join(lines) + "\n"

    # -- saving ------------------------------------------------------------
    def save_as(self, path: str | Path) -> Path:
        target = Path(path).expanduser()
        self._recalc_checksum()
        report = self.changes_report(saved_path=target)
        FirmwareImage(data=bytes(self.data)).write_atomic(target)
        report_path = changes_report_path_for(target)
        try:
            report_path.write_text(report, encoding="utf-8")
            self.changes_report_path = report_path
        except OSError:
            # The firmware image is already saved; a failed human-readable
            # report must not leave the editor in a stale "unsaved" state.
            self.changes_report_path = None
        self.path = str(target)
        self._baseline = bytearray(self.data)
        self.loaded_bytes = bytes(self.data)
        self.checksum_fixed_on_load = False
        return target


def _state_label(enabled: bool | None) -> str:
    if enabled is True:
        return tr("ВКЛ")
    if enabled is False:
        return tr("ВЫКЛ")
    return tr("СМЕШАННО")


def changes_report_path_for(path: str | Path) -> Path:
    """Path of the ``<name>_changes.txt`` report next to a saved image."""
    p = Path(path).expanduser()
    return p.with_name(f"{p.stem}_changes.txt")


def default_edited_path(path: str | Path) -> Path:
    """Choose a new ``<name>_edited.bin`` path without overwriting existing files."""
    p = Path(path).expanduser()
    base = _EDITED_SUFFIX_RE.sub("", p.stem) or p.stem
    target = p.with_name(f"{base}_edited.bin")
    n = 2
    while target.exists():
        target = p.with_name(f"{base}_edited_{n}.bin")
        n += 1
    return target


def load_image_bytes(path: str | Path) -> bytes:
    """Load .bin/.hex or a gzip-compressed SPS .bin1 cache file as raw bytes."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FirmwareError(tr(f"файл не найден: {p}"))
    raw = p.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except OSError as exc:
            raise FirmwareError(tr(f"{p}: не удалось распаковать gzip: {exc}")) from exc
    return load_firmware(p).data
