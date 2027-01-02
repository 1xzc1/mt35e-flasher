"""Post-programming verification: 1A 80 / 1A 90 identifiers and DTC.

After the final ``82``/``31 08`` sequence the ECU is in a stopped diagnostic
state.  This module re-initialises K-line (fast init 81), reads ``1A 80`` and
``1A 90`` and compares VIN, Shopcode and programming date with what ``program``
wrote via ``3B 90/98/99``; then it reads DTC via ``read_dtc_auto`` to confirm
the ECU is alive in normal mode and no incomplete-programming fault remains.
"""

from __future__ import annotations
from .i18n import tr

from dataclasses import dataclass, field
from typing import Callable, Sequence

from .kwp import Dtc, KwpClient
from .mt35e import IdentificationResult, identify_ecu, read_dtc_auto

StepFn = Callable[[str], None]


@dataclass(frozen=True)
class PostProgramCheckResult:
    """Outcome of the quick post-programming check."""

    ok: bool
    ident_ok: bool
    vin_ok: bool
    vin_90_ok: bool
    vin_80_ok: bool
    shopcode_ok: bool
    prog_date_ok: bool
    dtc_clear: bool
    expected_vin: str
    expected_shopcode: str
    expected_prog_date: str
    actual_vin_90: str | None
    actual_vin_80: str | None
    actual_shopcode: str | None
    actual_prog_date: str | None
    dtcs: tuple[Dtc, ...] = ()
    ident: IdentificationResult = field(default_factory=IdentificationResult)
    looks_like_mt35e: bool = False
    dtc_variant: tuple[int, int] | None = None
    error: str | None = None
    dtc_error: str | None = None
    dtcs_before: tuple[Dtc, ...] | None = None
    new_dtcs: tuple[Dtc, ...] = ()
    pre_existing_dtcs: tuple[Dtc, ...] = ()
    dtc_ok: bool = False

    def lines(self) -> list[str]:
        if self.error:
            return [tr(f"✗ Пост-проверка не выполнена: {self.error}")]
        out: list[str] = []
        mark = lambda good: "✓" if good else "✗"  # noqa: E731
        out.append(
            tr(f"{mark(self.vin_90_ok)} VIN 1A 90: {self.actual_vin_90 or '—'} "
            f"(ожидалось {self.expected_vin})")
        )
        out.append(
            tr(f"{mark(self.vin_80_ok)} VIN 1A 80: {self.actual_vin_80 or '—'} "
            f"(ожидалось {self.expected_vin})")
        )
        out.append(
            tr(f"{mark(self.shopcode_ok)} Shopcode 1A 80: {self.actual_shopcode or '—'} "
            f"(ожидалось {self.expected_shopcode})")
        )
        out.append(
            tr(f"{mark(self.prog_date_ok)} Дата программирования 1A 80: "
            f"{self.actual_prog_date or '—'} (ожидалось {self.expected_prog_date})")
        )
        if self.dtc_error:
            out.append(tr(f"✗ DTC: не удалось прочитать — {self.dtc_error}"))
        elif self.dtc_clear:
            out.append(tr("✓ DTC: кодов неисправностей нет"))
        elif self.dtc_ok:
            codes = ", ".join(
                f"{dtc.code_text} (status {dtc.status:#04x})" for dtc in self.pre_existing_dtcs
            )
            out.append(
                tr(f"✓ DTC: новых кодов нет; остались прежние (до прошивки): {codes} — "
                "проверьте после поездки")
            )
        else:
            codes = ", ".join(
                f"{dtc.code_text} (status {dtc.status:#04x})" for dtc in self.new_dtcs
            )
            out.append(tr(f"✗ DTC: новые коды — {codes}"))
            if self.pre_existing_dtcs:
                old_codes = ", ".join(d.code_text for d in self.pre_existing_dtcs)
                out.append(tr(f"  (до прошивки уже были: {old_codes})"))
        if self.ok:
            dtc_txt = tr("DTC нет") if self.dtc_clear else tr("новых DTC нет")
            out.append(
                tr("Итог: пост-проверка пройдена — ЭБУ на связи в штатном режиме, "
                f"VIN/Shopcode/дата записаны, {dtc_txt}.")
            )
        else:
            out.append(tr("Итог: пост-проверка требует внимания — см. пункты с ✗."))
        return out

    def report(self) -> str:
        return "\n".join(self.lines())


def _vin_from_90(ident: IdentificationResult) -> str | None:
    raw = ident.values.get(0x90)
    if raw and len(raw) >= 17 and all(0x20 <= b <= 0x7E for b in raw[:17]):
        return raw[:17].decode("ascii")
    return None


def evaluate_postcheck(
    ident: IdentificationResult,
    dtcs: Sequence[Dtc],
    *,
    expected_vin: str,
    expected_shopcode: str,
    expected_prog_date: str,
    dtc_variant: tuple[int, int] | None = None,
    dtc_error: str | None = None,
    dtcs_before: Sequence[Dtc] | None = None,
) -> PostProgramCheckResult:
    """Compare identifiers read from the ECU with the values written by program."""
    exp_vin = expected_vin.strip()
    exp_shop = expected_shopcode.strip()
    exp_date = expected_prog_date.strip()
    info = ident.ident_80
    actual_vin_90 = _vin_from_90(ident)
    actual_vin_80 = info.vin if info is not None else None
    actual_shop = info.shopcode if info is not None else None
    actual_date = info.programming_date if info is not None else None
    vin_90_ok = actual_vin_90 == exp_vin
    vin_80_ok = actual_vin_80 == exp_vin
    vin_ok = vin_90_ok and vin_80_ok
    shop_ok = actual_shop == exp_shop
    date_ok = actual_date == exp_date
    looks = ident.looks_like_mt35e
    ident_ok = bool(looks and vin_ok and shop_ok and date_ok)
    dtc_tuple = tuple(dtcs)
    dtc_clear = dtc_error is None and len(dtc_tuple) == 0
    before_tuple = tuple(dtcs_before) if dtcs_before is not None else None
    if before_tuple is None:
        pre_codes: set[int] = set()
        new_tuple = dtc_tuple
        pre_existing = ()
    else:
        pre_codes = {d.code for d in before_tuple}
        new_tuple = tuple(d for d in dtc_tuple if d.code not in pre_codes)
        pre_existing = tuple(d for d in dtc_tuple if d.code in pre_codes)
    dtc_ok = dtc_error is None and len(new_tuple) == 0
    return PostProgramCheckResult(
        ok=bool(ident_ok and dtc_ok),
        ident_ok=ident_ok,
        vin_ok=vin_ok,
        vin_90_ok=vin_90_ok,
        vin_80_ok=vin_80_ok,
        shopcode_ok=shop_ok,
        prog_date_ok=date_ok,
        dtc_clear=dtc_clear,
        expected_vin=exp_vin,
        expected_shopcode=exp_shop,
        expected_prog_date=exp_date,
        actual_vin_90=actual_vin_90,
        actual_vin_80=actual_vin_80,
        actual_shopcode=actual_shop,
        actual_prog_date=actual_date,
        dtcs=dtc_tuple,
        ident=ident,
        looks_like_mt35e=bool(looks),
        dtc_variant=dtc_variant,
        dtc_error=dtc_error,
        dtcs_before=before_tuple,
        new_dtcs=new_tuple,
        pre_existing_dtcs=pre_existing,
        dtc_ok=dtc_ok,
    )


def _failed_result(
    message: str,
    *,
    expected_vin: str,
    expected_shopcode: str,
    expected_prog_date: str,
) -> PostProgramCheckResult:
    return PostProgramCheckResult(
        ok=False,
        ident_ok=False,
        vin_ok=False,
        vin_90_ok=False,
        vin_80_ok=False,
        shopcode_ok=False,
        prog_date_ok=False,
        dtc_clear=False,
        expected_vin=expected_vin,
        expected_shopcode=expected_shopcode,
        expected_prog_date=expected_prog_date,
        actual_vin_90=None,
        actual_vin_80=None,
        actual_shopcode=None,
        actual_prog_date=None,
        error=message,
    )


def run_post_program_check(
    client: KwpClient,
    *,
    expected_vin: str,
    expected_shopcode: str,
    expected_prog_date: str,
    step: StepFn | None = None,
    init_timeout_ms: int = 6000,
    timeout_ms: int = 5000,
    pre_existing_dtcs: Sequence[Dtc] | None = None,
) -> PostProgramCheckResult:
    """Re-init K-line, read 1A 80/90 and DTC, compare with expected values."""
    try:
        if step is not None:
            step(tr("Пост-проверка: переинициализация K-line (fast init 81)…"))
        client.start_communication("fast", timeout_ms=init_timeout_ms)
        if step is not None:
            step(tr("Пост-проверка: fast init 81 — выполнено"))
        ident = identify_ecu(client, ids=(0x80, 0x90), timeout_ms=timeout_ms)
        if step is not None:
            step(
                tr(f"Пост-проверка: 1A 80 / 1A 90 прочитаны "
                f"(VIN {ident.vin or '—'}, shopcode {ident.shopcode or '—'}) — выполнено")
            )
    except Exception as exc:  # noqa: BLE001
        if step is not None:
            step(tr(f"Пост-проверка: ошибка связи — {exc}"))
        return _failed_result(
            tr(f"нет связи с ЭБУ в штатном режиме: {exc}"),
            expected_vin=expected_vin,
            expected_shopcode=expected_shopcode,
            expected_prog_date=expected_prog_date,
        )

    dtcs: tuple[Dtc, ...] = ()
    variant: tuple[int, int] | None = None
    dtc_error: str | None = None
    try:
        dtc_list, variant = read_dtc_auto(client, timeout_ms=timeout_ms)
        dtcs = tuple(dtc_list)
        if step is not None:
            step(tr(f"Пост-проверка: DTC прочитаны ({len(dtcs)}) — выполнено"))
    except Exception as exc:  # noqa: BLE001
        dtc_error = str(exc)
        if step is not None:
            step(tr(f"Пост-проверка: DTC не прочитаны — {exc}"))
    return evaluate_postcheck(
        ident,
        dtcs,
        expected_vin=expected_vin,
        expected_shopcode=expected_shopcode,
        expected_prog_date=expected_prog_date,
        dtc_variant=variant,
        dtc_error=dtc_error,
        dtcs_before=pre_existing_dtcs,
    )
