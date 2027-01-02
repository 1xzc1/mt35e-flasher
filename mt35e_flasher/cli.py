"""Command-line interface for MT35E Flasher."""

from __future__ import annotations
from .i18n import get_language, normalize_language, resolve_initial_language, set_language, tr

import argparse
import csv
import logging
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

from . import __version__
from . import constants as c
from .chipsoft import ChipSoftDevice
from .firmware import (
    FirmwareError,
    FirmwareImage,
    firmware_warnings,
    format_size,
    load_firmware,
    parse_int,
    parse_size,
)
from .kwp import (
    Dtc,
    KwpClient,
    KwpError,
    NegativeResponseError,
    NoResponseError,
    format_hex,
    parse_dtc_code,
)
from .live import (
    LIVE_CLI_TABLE_HEADER,
    LIVE_CSV_HEADER,
    LIVE_LOCAL_ID,
    format_live_table_line,
    read_live_frame,
)
from .mt35e import (
    MT35E_BASE_CANDIDATES,
    MT35E_DEFAULT_SHOPCODE,
    MT35E_FLASH_SIZE,
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_CAL_CHECKSUM_OFFSET,
    MT35E_KLINE_BAUD,
    MT35E_PROG_BASE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_BLOCK_SIZE,
    MT35E_PROG_SIZE,
    MT35E_SECURITY_DELAY_S,
    MT35E_SOURCE,
    MT35E_TARGET,
    FlashError,
    IdentificationResult,
    format_probe,
    identify_ecu,
    mt35e_calibration_checksum,
    mt35e_calibration_marker,
    mt35e_finish_programming,
    mt35e_fix_calibration_checksum,
    mt35e_image_checksum,
    mt35e_program_flash,
    mt35e_read_flash,
    mt35e_stored_calibration_checksum,
    mt35e_unlock,
    probe_read_services,
    read_dtc_auto,
    read_ecu_ident_80,
    read_flash,
    run_pre_steps,
    write_flash_download,
    write_flash_wma,
)
from .app_paths import default_backups_dir
from .backup import check_backup_target, make_live_backup
from .compat import check_software_compat
from .gui_logic import validate_program_fields
from .j2534 import discover_j2534_dlls
from .postcheck import run_post_program_check
from .recovery import RecoveryBackup, find_recent_backup, load_recovery_pair
from .power import keep_awake
from .session import EcuSession, check_battery, ensure_flash_voltage, open_j2534, open_native, open_sim, resolve_transport
from .transport import AdapterError, TransportError, discover_ports

log = logging.getLogger("mt35e.cli")

EPILOG = """\
Примеры:
  python -m mt35e_flasher ports
  python -m mt35e_flasher info --sim
  python -m mt35e_flasher probe --port /dev/cu.usbmodemXXXX --log logs/session.log
  python -m mt35e_flasher read -o stock.bin --port COM5 --log logs/read.log
  python -m mt35e_flasher verify stock.bin --port COM5
  python -m mt35e_flasher write mod.bin --port COM5 --backup backup.bin \\
      --experimental-write --no-verify
  python -m mt35e_flasher gui
"""


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------
class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        if record.levelno >= logging.WARNING:
            return f"{record.levelname}: {msg}"
        return msg


class ProgressPrinter:
    """Simple throttled progress bar writing to stderr."""

    def __init__(self, label: str = tr("Прогресс"), stream=None, min_interval: float = 0.1) -> None:
        self.label = label
        self.stream = stream or sys.stderr
        self.min_interval = min_interval
        self._last_t = 0.0
        self._last_line_len = 0
        self._finished = False
        self._enabled = hasattr(self.stream, "isatty") and bool(getattr(self.stream, "isatty", lambda: False)())

    def __call__(self, done: int, total: int) -> None:
        if self._finished:
            return
        now = time.monotonic()
        final = done >= total
        if not final and now - self._last_t < self.min_interval:
            return
        self._last_t = now
        pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
        width = 28
        filled = int(width * pct / 100.0)
        bar = "#" * filled + "-" * (width - filled)
        text = f"{self.label}: [{bar}] {pct:5.1f}%  {format_size(done)} / {format_size(total)}"
        if self._enabled:
            pad = max(0, self._last_line_len - len(text))
            self.stream.write("\r" + text + " " * pad)
            self.stream.flush()
            self._last_line_len = len(text)
        else:
            self.stream.write(text + "\n")
            self.stream.flush()
        if final:
            if self._enabled:
                self.stream.write("\n")
            self.stream.flush()
            self._finished = True

    def finish(self) -> None:
        if not self._finished:
            if self._enabled:
                self.stream.write("\n")
            self.stream.flush()
            self._finished = True


def _print_adapter_header(session: EcuSession) -> None:
    print(tr(f"Адаптер : {session.device.summary()}"))
    if session.simulated:
        print(tr("Режим   : СИМУЛЯТОР (железо не используется)"))
    else:
        print(tr(f"Порт    : {session.port_name}"))
    try:
        mv, warn = check_battery(session.device)
        if mv:
            print(tr(f"Питание : {mv / 1000.0:.2f} В") + (f"  (!) {warn}" if warn else ""))
    except Exception as exc:  # noqa: BLE001
        print(tr(f"Питание : не измерено ({exc})"))
    print(tr(f"K-line  : ISO 14230, {MT35E_KLINE_BAUD} бод, target={MT35E_TARGET:#04x}, source={MT35E_SOURCE:#04x}"))
    if session.client.last_key_bytes:
        print(f"StartCommunication: OK, key bytes {format_hex(session.client.last_key_bytes)}")
    else:
        print("StartCommunication: OK")


def _print_ident(ident: IdentificationResult) -> None:
    print(tr("Идентификация ЭБУ (0x1A):"))
    for line in ident.lines():
        print(line)
    if ident.vin:
        print(f"  VIN: {ident.vin}")
    if ident.shopcode:
        date_txt = tr(f"; дата программирования: {ident.programming_date}") if ident.programming_date else ""
        print(f"  Shopcode: {ident.shopcode}{date_txt}")
    if ident.values:
        print(
            tr("  Похоже на MT35E/Delphi: ")
            + (tr("да") if ident.looks_like_mt35e else tr("не подтверждено (проверьте вручную)"))
        )


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------
def add_conn_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group(tr("подключение"))
    g.add_argument("--sim", action="store_true", help=tr("работать со встроенным симулятором (без адаптера)"))
    g.add_argument(
        "--transport",
        choices=("auto", "native", "j2534"),
        default="auto",
        help=tr("auto: CHIPSOFT J2534 DLL на Windows (если установлена), иначе нативный USB CDC; "
        "native: USB CDC; j2534: любая J2534-1 DLL (CHIPSOFT или --dll/единственная установленная)"),
    )
    g.add_argument(
        "--dll",
        metavar="FILE",
        help=tr("путь к J2534-1 DLL (по умолчанию — CHIPSOFT, либо единственная установленная J2534 DLL)"),
    )
    g.add_argument("--port", help=tr("COM-порт или /dev/cu.usbmodem* для нативного режима (по умолчанию — автопоиск)"))
    g.add_argument("--baud", type=parse_int, default=MT35E_KLINE_BAUD, help=tr("скорость K-line (по умолчанию 10400)"))
    g.add_argument("--init", choices=("fast", "five", "none"), default="fast", help=tr("тип инициализации K-line"))
    g.add_argument("--five-addr", type=parse_int, default=0x33, help=tr("адрес для 5-бодной инициализации (0x33)"))
    g.add_argument("--target", type=parse_int, default=MT35E_TARGET, help=tr("адрес ЭБУ (по умолчанию 0x11)"))
    g.add_argument("--source", type=parse_int, default=MT35E_SOURCE, help=tr("адрес тестера (по умолчанию 0xF1)"))
    g.add_argument("--timeout-ms", type=int, default=1500, help=tr("таймаут ответа ЭБУ, мс (1500)"))
    g.add_argument("--init-timeout-ms", type=int, default=6000, help=tr("таймаут инициализации, мс (6000)"))
    g.add_argument("--p1-max", type=int, default=40, help=tr("J2534 P1_MAX в единицах 0.5 мс (40 = 20 мс)"))
    g.add_argument("--no-kline-only", action="store_true", help=tr("не выставлять флаг ISO9141_K_LINE_ONLY"))
    g.add_argument("--skip-firmware-check", action="store_true", help=tr("не проверять версию прошивки адаптера"))
    g.add_argument("--log", metavar="FILE", help=tr("файл полного лога обмена (DEBUG)"))
    g.add_argument("-v", "--verbose", action="count", default=0, help=tr("подробный вывод в консоль (-v, -vv)"))


def add_read_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--size", default="512K", help=tr("сколько байт читать (512K, 1M, 0x80000); по умолчанию 512K"))
    p.add_argument("--alfid", type=parse_int, default=0x44,
                   help=tr("AddressAndLengthFormatIdentifier (0x44 = 4 байта адреса + 4 байта размера)"))
    p.add_argument("--address", type=parse_int, help=tr("базовый адрес flash (по умолчанию — перебор кандидатов)"))
    p.add_argument("--method", choices=("auto", "upload", "rba"), default="auto", help=tr("сервис чтения"))
    p.add_argument("--chunk-size", type=int, default=60, help=tr("размер блока для 0x23 (по умолчанию 60)"))
    p.add_argument("--pre", action="append", default=[], metavar="HEX|sleep:MS",
                   help=tr("шаг перед чтением: hex-запрос KWP2000 (например, '10 86') или sleep:500 (можно повторять)"))


@contextmanager
def connected(args: argparse.Namespace, *, quiet_header: bool = False) -> Iterator[EcuSession]:
    if args.sim:
        session = open_sim(
            init=args.init,
            five_baud_address=args.five_addr,
            request_timeout_ms=args.timeout_ms,
            p1_max=args.p1_max,
        )
    elif resolve_transport(getattr(args, "transport", "auto"), getattr(args, "dll", None)) == "j2534":
        session = open_j2534(
            getattr(args, "dll", None),
            baud=args.baud,
            k_line_only=not args.no_kline_only,
            target=args.target,
            source=args.source,
            init=args.init,
            five_baud_address=args.five_addr,
            init_timeout_ms=args.init_timeout_ms,
            request_timeout_ms=args.timeout_ms,
            p1_max=args.p1_max,
        )
    else:
        session = open_native(
            args.port,
            baud=args.baud,
            k_line_only=not args.no_kline_only,
            target=args.target,
            source=args.source,
            init=args.init,
            five_baud_address=args.five_addr,
            init_timeout_ms=args.init_timeout_ms,
            request_timeout_ms=args.timeout_ms,
            check_firmware=not args.skip_firmware_check,
            p1_max=args.p1_max,
        )
    try:
        if not quiet_header:
            _print_adapter_header(session)
        yield session
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
def setup_logging(args: argparse.Namespace) -> Path | None:
    root = logging.getLogger("mt35e")
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    root.propagate = False
    console = logging.StreamHandler(sys.stderr)
    if args.verbose >= 2:
        console.setLevel(logging.DEBUG)
    elif args.verbose == 1:
        console.setLevel(logging.INFO)
    else:
        console.setLevel(logging.WARNING)
    console.setFormatter(ConsoleFormatter())
    root.addHandler(console)

    log_path: Path | None = Path(args.log).expanduser() if getattr(args, "log", None) else None
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_path, encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
            )
            root.addHandler(fh)
        except OSError as exc:
            print(tr(f"WARNING: не удалось открыть лог {log_path}: {exc}"), file=sys.stderr)
            log_path = None
    return log_path


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------
def cmd_ports(args: argparse.Namespace) -> int:
    ports = discover_ports()
    if not ports:
        print(tr("Последовательные порты не найдены."))
        try:
            import serial  # noqa: F401
        except ImportError:
            print(tr("Установлен ли pyserial?  python -m pip install pyserial"))
        print(tr("Подключите CHIPSOFT (USB CDC) или J2534-адаптер и проверьте питание/зажигание."))
    else:
        print(tr("Найденные порты ( * — CHIPSOFT J2534, VID 0483:PID 5740):"))
        for p in ports:
            extra = f"  [VID {p.vid:04x}:PID {p.pid:04x}]" if p.vid is not None else ""
            print(f"  {p.label()}{extra}")
        if not any(p.is_chipsoft for p in ports):
            print(tr("\nCHIPSOFT-адаптер не опознан автоматически. Если это он, укажите его порт через --port."))
    try:
        dlls = discover_j2534_dlls()
    except Exception:  # noqa: BLE001
        dlls = []
    if dlls:
        print(tr("\nУстановленные J2534 DLL (Windows):"))
        for info in dlls:
            print(f"  {info.label()}")
        print(
            tr("  Использование: --transport j2534 [--dll PATH]; CHIPSOFT выбирается автоматически, "
            "единственная установленная DLL — тоже.")
        )
    else:
        print(tr("\nJ2534 DLL в реестре Windows не найдены (или это не Windows)."))
    return 0 if (ports or dlls) else 1


def _connect_for_info(args: argparse.Namespace) -> int:
    with connected(args) as s:
        try:
            sn = s.device.serial_number()
            print(tr(f"Серийный номер адаптера: {format_hex(sn)}"))
        except Exception as exc:  # noqa: BLE001
            print(tr(f"Серийный номер: не прочитан ({exc})"))
        ident = identify_ecu(s.client)
        print()
        _print_ident(ident)
        print()
        try:
            dtcs, variant = read_dtc_auto(s.client)
            if dtcs:
                print(tr(f"Коды неисправностей ({len(dtcs)}, вариант {variant[0]:#04x}/{variant[1]:#06x}):"))
                for d in dtcs:
                    print(f"  {d.code_text}  status={d.status:#04x}")
            else:
                print(tr("Коды неисправностей: нет"))
        except Exception as exc:  # noqa: BLE001
            print(tr(f"Коды неисправностей: не прочитаны ({exc})"))
    return 0


def cmd_ident(args: argparse.Namespace) -> int:
    with connected(args) as s:
        ids = None
        if args.ids:
            lo_s, hi_s = args.ids.split("-", 1) if "-" in args.ids else (args.ids, args.ids)
            # Identifier types are customarily written in hex (80-9F).
            lo = int(lo_s, 16) if not lo_s.lower().startswith("0x") else int(lo_s, 0)
            hi = int(hi_s, 16) if not hi_s.lower().startswith("0x") else int(hi_s, 0)
            ids = range(lo, hi + 1)
        ident = identify_ecu(s.client, ids=ids)
        _print_ident(ident)
    return 0 if ident.values else 1


def cmd_shopcode(args: argparse.Namespace) -> int:
    with connected(args) as s:
        info = read_ecu_ident_80(s.client)
        print(f"VIN: {info.vin or '—'}")
        print(f"Shopcode: {info.shopcode or '—'}")
        print(tr(f"Дата программирования: {info.programming_date or '—'}"))
        if not info.shopcode:
            print(
                tr("Shopcode не найден в ответе 1A 80 (ожидались 10 ASCII по смещению 17..26)."),
                file=sys.stderr,
            )
            return 1
    return 0


def cmd_dtc(args: argparse.Namespace) -> int:
    with connected(args) as s:
        if args.action == "read":
            dtcs, variant = read_dtc_auto(s.client)
            print(tr(f"Вариант запроса: status={variant[0]:#04x}, group={variant[1]:#06x}"))
            if not dtcs:
                print(tr("Коды неисправностей отсутствуют."))
            for d in dtcs:
                print(f"  {d.code_text}  status={d.status:#04x}")
            return 0
        # clear
        try:
            before, _ = read_dtc_auto(s.client)
            print(tr(f"До очистки: {', '.join(d.code_text for d in before) if before else tr('нет кодов')}"))
        except Exception:  # noqa: BLE001
            pass
        resp = s.client.clear_dtc()
        print(f"ClearDiagnosticInformation: {format_hex(resp)}")
        try:
            after, _ = read_dtc_auto(s.client)
            print(tr(f"После очистки: {', '.join(d.code_text for d in after) if after else tr('нет кодов')}"))
        except Exception as exc:  # noqa: BLE001
            print(tr(f"Повторное чтение не удалось: {exc}"))
        return 0


def cmd_live(args: argparse.Namespace) -> int:
    interval = float(args.interval)
    if interval < 0:
        print(tr("Ошибка: --interval не может быть отрицательным"), file=sys.stderr)
        return 2
    count = int(args.count)
    if count < 0:
        print(tr("Ошибка: --count не может быть отрицательным"), file=sys.stderr)
        return 2
    csv_path = Path(args.csv).expanduser() if args.csv else None
    csv_file = None
    writer = None
    samples = 0
    errors = 0
    started = time.monotonic()
    try:
        with connected(args) as s:
            print(
                tr("Live данные: KWP 21 01 (ReadDataByLocalIdentifier), только чтение; "
                f"интервал {interval:.2f} с") + (f"; CSV: {csv_path}" if csv_path else "")
            )
            print(tr(LIVE_CLI_TABLE_HEADER))
            if csv_path is not None:
                csv_path.parent.mkdir(parents=True, exist_ok=True)
                csv_file = csv_path.open("w", newline="", encoding="utf-8")
                writer = csv.writer(csv_file)
                writer.writerow(LIVE_CSV_HEADER)
            try:
                while count == 0 or samples < count:
                    tick = time.monotonic()
                    wall = time.time()
                    elapsed = tick - started
                    try:
                        frame = read_live_frame(s.client, LIVE_LOCAL_ID)
                    except Exception as exc:  # noqa: BLE001
                        errors += 1
                        print(tr(f"Ошибка опроса 21 01: {exc}"), file=sys.stderr)
                        if count and samples + errors >= count:
                            break
                    else:
                        samples += 1
                        print(format_live_table_line(frame, wall_time=wall), flush=True)
                        if writer is not None:
                            writer.writerow(frame.csv_row(wall_time=wall, elapsed_s=elapsed))
                            if csv_file is not None:
                                csv_file.flush()
                    if count and samples >= count:
                        break
                    wait = interval - (time.monotonic() - tick)
                    if wait > 0:
                        time.sleep(wait)
            except KeyboardInterrupt:
                print(tr("\nОстановлено пользователем (Ctrl+C)."), file=sys.stderr)
    finally:
        if csv_file is not None:
            csv_file.close()
    elapsed = time.monotonic() - started
    if errors:
        print(tr(f"Ошибок опроса: {errors}"), file=sys.stderr)
    extra = f", CSV: {csv_path}" if csv_path is not None else ""
    print(
        tr(f"[OK] Live данные: {samples} сэмплов за {elapsed:.1f} с (21 {LIVE_LOCAL_ID:02X}, только чтение){extra} — выполнено")
    )
    return 0 if samples > 0 else 1


def cmd_raw(args: argparse.Namespace) -> int:
    text = args.hex.replace(" ", "").replace(",", "").replace("0x", "")
    try:
        req = bytes.fromhex(text)
    except ValueError as exc:
        print(tr(f"Ошибка: некорректный hex '{args.hex}': {exc}"), file=sys.stderr)
        return 2
    if not req:
        print(tr("Ошибка: пустой запрос"), file=sys.stderr)
        return 2
    with connected(args) as s:
        resp = s.client.send_raw(
            req,
            timeout_ms=args.timeout_ms,
            expect_response=not args.no_response,
        )
        if resp is None:
            print(tr("(ответ не запрашивался)"))
            return 0
        print(tr(f"Ответ: {format_hex(resp)}"))
        if len(resp) >= 3 and resp[0] == 0x7F:
            from .kwp import NRC_DESCRIPTIONS

            print(
                tr(f"Отрицательный ответ: SID {resp[1]:#04x}, NRC {resp[2]:#04x} "
                f"({NRC_DESCRIPTIONS.get(resp[2], 'unknown')})")
            )
            return 1
        return 0


def cmd_probe(args: argparse.Namespace) -> int:
    with connected(args) as s:
        ident = identify_ecu(s.client)
        _print_ident(ident)
        print()
        print(tr(f"Безопасное зондирование (только чтение), длина {args.length} байт:"))
        bases = [parse_int(b) for b in args.bases.split(",")] if args.bases else list(MT35E_BASE_CANDIDATES)
        items = probe_read_services(s.client, bases=bases, length=args.length, try_sessions=args.sessions)
        print(format_probe(items))
        read_ok = any(it.ok and ("ReadMemory" in it.name or "RequestUpload" in it.name) for it in items)
        print()
        if read_ok:
            print(tr("Вывод: минимум один стандартный сервис чтения работает — можно пробовать команду read."))
        else:
            print(
                tr("Вывод: стандартные KWP2000 сервисы чтения недоступны.\n"
                "Для чтения/записи MT35E 2.1 нужна проприетарная последовательность; см. README.")
            )
        print(tr("Сохраните полный лог (--log file) и покажите его разработчику для уточнения профиля."))
    return 0


def _read_and_report(s: EcuSession, args: argparse.Namespace, *, label: str = tr("Чтение FLASH")) -> tuple[FirmwareImage, object]:
    size = parse_size(args.size)
    prog = ProgressPrinter(label)
    result = read_flash(
        s.client,
        size=size,
        base=args.address,
        method=args.method,
        alfid=args.alfid,
        chunk_size=args.chunk_size,
        progress=prog,
    )
    prog.finish()
    img = FirmwareImage(data=result.data)
    print(
        tr(f"Прочитано: {format_size(len(result.data))}, метод={result.method}, "
        f"база={result.base:#010x}, время={result.elapsed_s:.1f} с")
    )
    print(f"SHA-256 : {img.sha256}")
    for w in firmware_warnings(img):
        print(f"WARNING: {w}")
    return img, result


def cmd_read(args: argparse.Namespace) -> int:
    if not args.sim:
        print(
            tr("Устаревшая команда стандартного KWP2000: на реальном MT35E 2.1 не работает. "
            "Используйте read-mt35e (чтение) и program (запись)."),
            file=sys.stderr,
        )
    out = Path(args.output).expanduser()
    if out.exists() and not args.overwrite:
        print(tr(f"Ошибка: файл {out} уже существует (используйте --overwrite или другое имя)."), file=sys.stderr)
        return 2
    with connected(args) as s:
        run_pre_steps(s.client, args.pre)
        img, _result = _read_and_report(s, args)
        target = img.write_atomic(out)
        print(tr(f"Сохранено: {target}"))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    if not args.sim:
        print(
            tr("Устаревшая команда стандартного KWP2000: на реальном MT35E 2.1 не работает. "
            "Используйте read-mt35e (чтение) и program (запись)."),
            file=sys.stderr,
        )
    img = load_firmware(args.firmware)
    print(tr(f"Эталон : {args.firmware} — {format_size(img.size)}, SHA-256 {img.sha256}"))
    for w in firmware_warnings(img):
        print(f"WARNING: {w}")
    if args.size == "512K":
        args.size = str(img.size)
    with connected(args) as s:
        run_pre_steps(s.client, args.pre)
        read_img, _ = _read_and_report(s, args, label=tr("Чтение для сверки"))
    diffs = img.compare(read_img)
    if img.size != read_img.size:
        print(tr(f"РАЗМЕР НЕ СОВПАДАЕТ: файл {format_size(img.size)}, прочитано {format_size(read_img.size)}"))
    if not diffs:
        print(tr("РЕЗУЛЬТАТ: содержимое совпадает побайтно. OK"))
        return 0
    total = sum(e - s for s, e, _a, _b in diffs)
    print(tr(f"РЕЗУЛЬТАТ: ОБНАРУЖЕНЫ РАЗЛИЧИЯ: {len(diffs)} диапазон(ов), {total} байт"))
    for start, end, va, vb in diffs[:10]:
        print(tr(f"  {start:#08x}..{end - 1:#08x} ({end - start} байт): файл {va:#04x}, ЭБУ {vb:#04x}"))
    if len(diffs) > 10:
        print(tr(f"  ... и ещё {len(diffs) - 10} диапазон(ов)"))
    return 1


def cmd_write(args: argparse.Namespace) -> int:
    img = load_firmware(args.firmware)
    print(tr(f"Прошивка: {args.firmware} — {format_size(img.size)}, SHA-256 {img.sha256}"))
    for w in firmware_warnings(img):
        print(f"WARNING: {w}")
    if img.size > 1024 * 1024:
        print(tr("Ошибка: образ больше 1 МиБ — это больше ёмкости AM29BL802CB."), file=sys.stderr)
        return 2

    real = not args.sim
    if real:
        if not args.experimental_write:
            print(
                tr("ЗАПИСЬ НА РЕАЛЬНЫЙ ЭБУ ЗАБЛОКИРОВАНА.\n"
                "Штатная последовательность записи MT35E 2.1 не документирована; запись через\n"
                "стандартные KWP2000-сервисы — эксперимент с риском «увала» блока.\n"
                "Если вы понимаете риск и сделали резервную копию, добавьте --experimental-write."),
                file=sys.stderr,
            )
            return 2
        if not args.backup:
            print(
                tr("Ошибка: для записи на реальный ЭБУ обязателен --backup FILE.\n"
                "Перед записью программа сама прочитает и сохранит текущий FLASH; если чтение\n"
                "не удастся, запись будет отменена (без резервной копии писать нельзя)."),
                file=sys.stderr,
            )
            return 2
        if img.size != MT35E_FLASH_SIZE and not args.allow_size_mismatch:
            print(
                tr(f"Ошибка: размер прошивки {format_size(img.size)} не равен {format_size(MT35E_FLASH_SIZE)}.\n"
                "Для нестандартного размера добавьте --allow-size-mismatch (на свой риск)."),
                file=sys.stderr,
            )
            return 2

    with connected(args) as s:
        ident = identify_ecu(s.client, ids=(0x80, 0x81, 0x82, 0x87, 0x88, 0x89, 0x90))
        if ident.values:
            print(tr("Идентификация:"), "; ".join(
                f"{i:02X}={ident.values[i]!r}" for i in sorted(ident.values)
            ))
        # Backup first: mandatory for real ECU, optional (by path) in sim.
        write_base = args.address
        if args.backup or real:
            backup_path = Path(args.backup).expanduser()
            if backup_path.exists() and not args.overwrite_backup:
                print(tr(f"Ошибка: файл резервной копии {backup_path} уже существует (--overwrite-backup)."), file=sys.stderr)
                return 2
            print(tr("Читаю резервную копию FLASH перед записью (поток: upload/0x23, перебор баз) ..."))
            prog = ProgressPrinter(tr("Резервная копия"))
            try:
                backup = read_flash(
                    s.client,
                    size=MT35E_FLASH_SIZE,
                    method="auto",
                    alfid=args.alfid,
                    progress=prog,
                )
            except Exception as exc:  # noqa: BLE001
                prog.finish()
                print(
                    tr("Ошибка: не удалось прочитать резервную копию — запись отменена.\n"
                    f"Причина: {exc}"),
                    file=sys.stderr,
                )
                return 3
            prog.finish()
            bimg = FirmwareImage(data=backup.data)
            bimg.write_atomic(backup_path)
            print(
                tr(f"Резервная копия сохранена: {backup_path} "
                f"({format_size(len(backup.data))}, база {backup.base:#010x}, метод {backup.method})")
            )
            if write_base is None:
                write_base = backup.base
        if write_base is None:
            write_base = MT35E_BASE_CANDIDATES[0]

        if real:
            mv, warn = check_battery(s.device)
            if mv and mv < 10_500 and not args.allow_low_voltage:
                print(
                    tr(f"Ошибка: напряжение {mv / 1000:.2f} В ниже 10.5 В — запись отменена "
                    "(--allow-low-voltage, чтобы проигнорировать)."),
                    file=sys.stderr,
                )
                return 2
            if warn:
                print(f"WARNING: {warn}")
            if not ident.looks_like_mt35e and not args.force_ecu:
                print(
                    tr("Ошибка: ЭБУ не опознан как MT35E/Delphi по идентификаторам 1A 80/81/82/90.\n"
                    "Проверьте подключение/зажигание; для продолжения добавьте --force-ecu (на свой риск)."),
                    file=sys.stderr,
                )
                return 2

        print()
        print(tr("ПЛАН ЗАПИСИ:"))
        print(tr(f"  метод     : {args.method}") + (tr(" (ЭКСПЕРИМЕНТАЛЬНО)") if real else tr(" (симулятор)")))
        print(tr(f"  адрес     : {write_base:#010x}"))
        print(tr(f"  размер    : {format_size(img.size)}"))
        print(f"  ALFID     : {args.alfid:#04x}")
        print(f"  pre-steps : {args.pre or '—'}")
        if args.backup or real:
            print(f"  backup    : {Path(args.backup).expanduser() if args.backup else '—'}")
        print(tr(f"  проверка  : {tr('выполняется после записи') if not args.no_verify else tr('ОТКЛЮЧЕНА')}"))
        if real:
            print()
            print(tr("!!! ВНИМАНИЕ !!!"))
            print(tr("Запись идёт по НЕПОДТВЕРЖДЁННОЙ для MT35E 2.1 последовательности стандартных"))
            print(tr("сервисов KWP2000. Реальный блок может стереться и не записаться. Лучше"))
            print(tr("проверять на снятом ЭБУ на столе с лабораторным питанием."))
            if not args.yes:
                try:
                    answer = input(tr("Введите WRITE (заглавными), чтобы продолжить: ")).strip()
                except EOFError:
                    answer = ""
                if answer != "WRITE":
                    print(tr("Отменено пользователем."))
                    return 2

        prog = ProgressPrinter(tr("Запись FLASH"))
        try:
            if args.method == "download":
                write_flash_download(
                    s.client,
                    write_base,
                    img.data,
                    alfid=args.alfid,
                    pre_steps=args.pre,
                    post_steps=args.post,
                    progress=prog,
                    block_timeout_ms=args.block_timeout_ms,
                    step_timeout_ms=args.block_timeout_ms,
                )
            else:
                write_flash_wma(
                    s.client,
                    write_base,
                    img.data,
                    alfid=args.alfid,
                    chunk_size=args.chunk_size,
                    pre_steps=args.pre,
                    post_steps=args.post,
                    progress=prog,
                    block_timeout_ms=args.block_timeout_ms,
                    step_timeout_ms=args.block_timeout_ms,
                )
        finally:
            prog.finish()
        print(tr("Команда записи завершена без ошибок."))

        if args.no_verify:
            print(tr("Проверка после записи отключена (--no-verify)."))
            return 0
        print(tr("Проверяю записанное чтением FLASH ..."))
        try:
            vprog = ProgressPrinter(tr("Проверка"))
            vres = read_flash(
                s.client,
                size=img.size,
                base=write_base,
                method="auto",
                alfid=args.alfid,
                progress=vprog,
            )
            vprog.finish()
        except Exception as exc:  # noqa: BLE001
            print(tr(f"Ошибка: запись прошла, но проверить чтением не удалось: {exc}"), file=sys.stderr)
            print(tr("НЕ считайте операцию успешной без проверки!"), file=sys.stderr)
            return 3
        read_img = FirmwareImage(data=vres.data)
        diffs = img.compare(read_img)
        if not diffs and img.size == read_img.size:
            print(tr("ПРОВЕРКА ПРОЙДЕНА: записанное совпадает с файлом побайтно."))
            return 0
        total = sum(e - st for st, e, _a, _b in diffs)
        print(tr(f"ПРОВЕРКА НЕ ПРОЙДЕНА: {len(diffs)} диапазон(ов), {total} байт различий"))
        for start, end, va, vb in diffs[:10]:
            print(tr(f"  {start:#08x}..{end - 1:#08x}: файл {va:#04x}, ЭБУ {vb:#04x}"))
        return 1


def cmd_unlock(args: argparse.Namespace) -> int:
    """Safe security-access test: 10 85 + 27 01/02 + 11 01 (no erase/write)."""

    def step(message: str) -> None:
        print(f"[OK] {message}", flush=True)

    with connected(args) as s:
        print(tr("Безопасная проверка: 10 85 + 27 01/02, без стирания и записи FLASH."))
        mt35e_unlock(
            s.client,
            reset=not args.no_reset,
            step=step,
            timeout_ms=args.step_timeout_ms,
        )
        print(tr("[OK] Проверка SecurityAccess завершена успешно."))
    return 0


def cmd_read_mt35e(args: argparse.Namespace) -> int:
    """Read MT35E 2.1 FLASH via OBD (SPS/GM KWP2000 bare 0x23), read-only."""
    import hashlib
    import zlib

    out = Path(args.output).expanduser()
    if out.exists() and out.is_dir():
        print(tr(f"Ошибка: {out} — это папка, укажите имя файла .bin."), file=sys.stderr)
        return 2
    if out.exists() and not args.overwrite:
        print(tr(f"Ошибка: файл {out} уже существует (используйте --overwrite или другое имя)."), file=sys.stderr)
        return 2
    if args.block_size < 1 or args.block_size > MT35E_PROG_BLOCK_SIZE:
        print(tr(f"Ошибка: --block-size должен быть 1..{MT35E_PROG_BLOCK_SIZE}."), file=sys.stderr)
        return 2
    try:
        check_backup_target(out.parent)
    except FlashError as exc:
        print(tr(f"Ошибка: запись дампа невозможна: {exc}"), file=sys.stderr)
        return 2

    def step(message: str) -> None:
        print(f"[OK] {message}", flush=True)

    with keep_awake():
        with connected(args) as s:
            s.suspend_keepalive()
            mv, warn = check_battery(s.device)
            if mv:
                print(tr(f"Питание : {mv / 1000.0:.2f} В") + (f" ({warn})" if warn else ""))
            print(
                tr(f"Чтение FLASH MT35E 2.1 (только чтение): {args.address:#08x}.."
                f"{args.address + args.size - 1:#08x}, {format_size(args.size)}, "
                f"блок {args.block_size} байт, метод 23 <addr:3> <size:1> (SPS-диалект)")
            )
            prog = ProgressPrinter(tr("Чтение MT35E"))
            try:
                data = mt35e_read_flash(
                    s.client,
                    base=args.address,
                    size=args.size,
                    block_size=args.block_size,
                    reset=not args.no_reset,
                    step=step,
                    progress=prog,
                    timeout_ms=args.timeout_ms,
                    block_timeout_ms=args.timeout_ms,
                    retries=args.retries,
                )
            finally:
                prog.finish()
            img = FirmwareImage(data=data)
            saved = img.write_atomic(out)
            checksum = mt35e_image_checksum(data)
            print(tr(f"[OK] Дамп сохранён: {saved} — {format_size(len(data))}"))
            print(f"SHA-256 : {img.sha256}")
            print(f"MD5     : {hashlib.md5(data).hexdigest()}")
            print(f"CRC32   : {zlib.crc32(data) & 0xFFFFFFFF:08X}")
            print(f"sum16   : {checksum:04X}")
            if args.compare:
                ref = load_firmware(args.compare)
                diffs = ref.compare(img)
                if ref.size == img.size and not diffs:
                    print(tr(f"Сверка с {args.compare}: содержимое совпадает побайтно. OK"))
                else:
                    total = sum(e - st for st, e, _a, _b in diffs)
                    print(
                        tr(f"Сверка с {args.compare}: РАЗЛИЧИЯ — {len(diffs)} диапазон(ов), "
                        f"{total} байт (размер файла {ref.size}, прочитано {img.size})")
                    )
                    for start, end, va, vb in diffs[:10]:
                        print(tr(f"  {start:#08x}..{end - 1:#08x}: эталон {va:#04x}, ЭБУ {vb:#04x}"))
                    return 1
    return 0


def cmd_checksum(args: argparse.Namespace) -> int:
    """Check/recalculate the internal MT35E calibration checksum (local, no ECU)."""
    img = load_firmware(args.firmware)
    if img.size != MT35E_PROG_SIZE:
        print(
            tr(f"Ошибка: нужен образ MT35E ровно {MT35E_PROG_SIZE} байт (0x78000, 480 КиБ), "
            f"а файл {args.firmware} — {format_size(img.size)}."),
            file=sys.stderr,
        )
        return 2
    stored = mt35e_stored_calibration_checksum(img.data)
    calc = mt35e_calibration_checksum(img.data)
    checksum_ok = stored == calc
    marker = mt35e_calibration_marker(img.data)
    marker_ok = marker == MT35E_CAL_CHECKSUM_MARKER
    valid = checksum_ok and marker_ok
    transfer = mt35e_image_checksum(img.data)
    print(tr(f"Файл     : {args.firmware} — {format_size(img.size)}"))
    print(f"SHA-256  : {img.sha256}")
    print(
        tr(f"Поле КС  : смещение {MT35E_CAL_CHECKSUM_OFFSET:#x} "
        f"(OBD {0xA08000 + MT35E_CAL_CHECKSUM_OFFSET:#x}, TriCore {0xA0008000 + MT35E_CAL_CHECKSUM_OFFSET:#x}), "
        "2 байта little-endian")
    )
    print(tr(f"В файле  : {stored:04X}"))
    print(tr(f"Расчёт   : {calc:04X}  (сумма 16-битных слов LE всего образа, кроме поля КС, mod 65536)"))
    print(tr(f"Маркер   : {marker:#04x}") + ("" if marker_ok else tr(f"  (ожидается {MT35E_CAL_CHECKSUM_MARKER:#04x})")))
    print(tr(f"31 02    : {transfer:04X}  (sum байт всего образа — контрольная сумма передачи/чтения)"))
    if not marker_ok:
        print(
            tr(f"WARNING: байт маркера по смещению {MT35E_CAL_CHECKSUM_MARKER_OFFSET:#x} не равен "
            f"{MT35E_CAL_CHECKSUM_MARKER:#04x}; формат образа отличается от MT35E 2.1.")
        )
    if checksum_ok:
        print(tr("КС       : OK — расчёт совпадает с полем в файле."))
    else:
        print(
            tr(f"КС       : НЕ СОВПАДАЕТ — в файле {stored:04X}, должно быть {calc:04X} "
            f"(разница {(calc - stored) & 0xFFFF:04X}).")
        )
    if valid:
        print(tr("Статус   : OK — внутренняя контрольная сумма и маркер верны."))
    elif not marker_ok:
        print(tr("Статус   : НЕВЕРНЫЙ ФОРМАТ — маркер не 0xDC, образ не MT35E 2.1."))
    else:
        print(tr("Статус   : НЕ СОВПАДАЕТ — внутренняя контрольная сумма неверна (ЭБУ запишет ошибку)."))
    if not args.fix:
        return 0 if valid else 1
    if not args.output:
        print(tr("Ошибка: для --fix нужен -o/--output FILE (куда записать исправленный образ)."), file=sys.stderr)
        return 2
    if not marker_ok:
        print(
            tr(f"Ошибка: --fix не меняет маркер формата; байт {MT35E_CAL_CHECKSUM_MARKER_OFFSET:#x} = "
            f"{marker:#04x}, а должен быть {MT35E_CAL_CHECKSUM_MARKER:#04x}. "
            "Исправьте маркер вручную только если уверены, что это образ MT35E 2.1."),
            file=sys.stderr,
        )
        return 2
    fixed_data = mt35e_fix_calibration_checksum(img.data)
    fixed_img = FirmwareImage(data=fixed_data, name=Path(args.output).name)
    target = fixed_img.write_atomic(args.output)
    print(
        tr(f"[OK] Внутренняя КС пересчитана: {stored:04X} → {mt35e_stored_calibration_checksum(fixed_data):04X}; "
        f"31 02 (sum байт) → {mt35e_image_checksum(fixed_data):04X}; сохранено: {target}")
    )
    return 0


def cmd_program(args: argparse.Namespace) -> int:
    img = load_firmware(args.firmware)
    if img.size != MT35E_PROG_SIZE:
        print(
            tr(f"Ошибка: для реальной последовательности MT35E нужен образ {MT35E_PROG_SIZE} байт "
            f"(480 КиБ, 0x78000), а файл {args.firmware} — {format_size(img.size)}."),
            file=sys.stderr,
        )
        return 2
    checksum = mt35e_image_checksum(img.data)
    print(tr(f"Прошивка : {args.firmware} — {format_size(img.size)}, SHA-256 {img.sha256}"))
    print(tr(f"Адрес    : 0xA08000..0xA7FFFF, блок 250 байт, блоков {MT35E_PROG_BLOCKS}"))
    print(tr(f"Контрольная сумма образа (sum16): {checksum:04X}"))
    real = not args.sim
    recovery: RecoveryBackup | None = None
    vin_write = args.vin
    shopcode_write = args.shopcode
    backup_dir = (
        Path(args.live_backup_dir).expanduser()
        if getattr(args, "live_backup_dir", None)
        else default_backups_dir()
    )
    if args.recover and not real:
        print(tr("Ошибка: --recover доступен только для реального ЭБУ."), file=sys.stderr)
        return 2
    if real:
        if not args.allow_real_write:
            print(
                tr("ЗАПИСЬ НА РЕАЛЬНЫЙ ЭБУ ЗАБЛОКИРОВАНА.\n"
                "Используется подтверждённая последовательность SPS (стирание 31 01 + запись 491520 байт).\n"
                "Перед стиранием выполняется живой бэкап ЭБУ (491520 байт) и сохраняются идентификаторы 1A 80..9F.\n"
                "Если вы понимаете риск и питание стабильно, добавьте --allow-real-write."),
                file=sys.stderr,
            )
            return 2
        if args.recover:
            recovery = find_recent_backup(backup_dir)
            if recovery is None:
                print(
                    tr(f"Ошибка: режим восстановления: в {backup_dir} не найдено валидной пары "
                    "<...>.bin + <...>_ident.json за последние 2 часа."),
                    file=sys.stderr,
                )
                return 2
            print(tr("[OK] Режим восстановления: найден проверенный бэкап — выполнено"))
            for line in recovery.lines():
                print("  " + line)
            if not args.vin:
                vin_write = recovery.vin
            if args.shopcode == MT35E_DEFAULT_SHOPCODE.decode("ascii") and recovery.shopcode:
                shopcode_write = recovery.shopcode
                print(tr(f"[OK] Shopcode для восстановления взят из бэкапа: {shopcode_write}"))
        if not args.yes:
            try:
                answer = input(tr("Введите PROGRAM (заглавными), чтобы начать запись: ")).strip()
            except EOFError:
                answer = ""
            if answer != "PROGRAM":
                print(tr("Отменено пользователем."))
                return 2

    # Validate VIN/shopcode/date BEFORE connecting and the 10-13 minute live
    # backup.  GUI forbids T000000000 on a real ECU; CLI must do the same.
    pre_errors, pre_warnings = validate_program_fields(
        vin_write or ("X" * 17), shopcode_write, args.prog_date or "", real=real
    )
    if pre_errors:
        print(tr("Ошибка: некорректные данные для записи:"), file=sys.stderr)
        for err in pre_errors:
            print(f"  - {err}", file=sys.stderr)
        return 2
    for warning in pre_warnings:
        print(f"WARNING: {warning}")

    def step(message: str) -> None:
        print(f"[OK] {message}", flush=True)

    pre_dtcs = None
    with keep_awake():
        with connected(args) as s:
            s.suspend_keepalive()
            if not real and args.post_check:
                # Simulator has no live backup; capture the DTC baseline before
                # programming so pre-existing codes are not reported as new.
                try:
                    pre_dtcs, _ = read_dtc_auto(s.client)
                except Exception as exc:  # noqa: BLE001
                    print(tr(f"WARNING: не удалось прочитать DTC до прошивки: {exc}"))
                    pre_dtcs = None
            voltage_check = None
            if real:
                ident = None
                try:
                    ident = identify_ecu(s.client, ids=(0x80, 0x81, 0x82, 0x90))
                except Exception as exc:  # noqa: BLE001
                    if recovery is None:
                        raise
                    print(
                        tr("WARNING: режим восстановления: 1A 80/90 не прочитаны "
                        f"({exc}); используются токены бэкапа")
                    )
                if ident is None:
                    ident = IdentificationResult()
                _print_ident(ident)
                resolved_vin = vin_write or ident.vin or ""
                field_errors, field_warnings = validate_program_fields(
                    resolved_vin, shopcode_write, args.prog_date or "", real=True
                )
                if field_errors:
                    print(tr("Ошибка: некорректные данные для записи:"), file=sys.stderr)
                    for err in field_errors:
                        print(f"  - {err}", file=sys.stderr)
                    return 2
                for warning in field_warnings:
                    print(f"WARNING: {warning}")
                if recovery is None:
                    if not ident.looks_like_mt35e and not args.force_ecu:
                        print(
                            tr("Ошибка: ЭБУ не опознан как MT35E/Delphi (добавьте --force-ecu, если уверены)."),
                            file=sys.stderr,
                        )
                        return 2
                    compat = check_software_compat(img.data, ident.values.get(0x80, b""))
                    if compat.ok:
                        print(f"[OK] {compat.lines()[0].lstrip('✓ ')}")
                    elif not args.force_compat:
                        print(
                            tr("Ошибка: проверка совместимости ПО не пройдена:\n")
                            + "\n".join(compat.lines())
                            + tr("\nЗапись отменена. Если уверены — добавьте --force-compat."),
                            file=sys.stderr,
                        )
                        return 2
                    else:
                        print(
                            tr("WARNING: --force-compat — совместимость ПО не подтверждена: ") + compat.summary,
                            file=sys.stderr,
                        )
                else:
                    try:
                        load_recovery_pair(
                            recovery.backup_path, recovery.ident_json_path, max_age_hours=None
                        )
                    except ValueError as exc:
                        print(tr(f"Ошибка: режим восстановления: бэкап больше не валиден: {exc}"), file=sys.stderr)
                        return 2
                    live_ok = False
                    if ident.looks_like_mt35e:
                        live_compat = check_software_compat(img.data, ident.values.get(0x80, b""))
                        live_ok = live_compat.ok
                    if live_ok:
                        print(tr("[OK] Режим восстановления: ЭБУ отвечает на 1A 80, токены совпадают"))
                    else:
                        compat_b = check_software_compat(img.data, recovery.raw_ident_80)
                        if not compat_b.ok:
                            print(
                                tr("Ошибка: режим восстановления: токены 1A 80 из бэкапа не совпадают "
                                "с образом: ") + compat_b.summary,
                                file=sys.stderr,
                            )
                            return 2
                        print(
                            tr("[OK] Режим восстановления: 1A 80 недоступен/не совпадает; используются "
                            f"токены/VIN/Shopcode из бэкапа {recovery.backup_path.name} — выполнено")
                        )
                mv, warn = ensure_flash_voltage(s.device, allow_low=args.allow_low_voltage)
                if warn:
                    print(f"WARNING: {warn}")
                voltage_check = lambda: ensure_flash_voltage(  # noqa: E731
                    s.device, allow_low=args.allow_low_voltage
                )

                if recovery is not None:
                    print(
                        tr("[OK] Режим восстановления: живой бэкап пропущен, используется проверенный "
                        f"бэкап {recovery.backup_path.name} — выполнено")
                    )
                elif not args.skip_live_backup:
                    try:
                        check_backup_target(backup_dir)
                    except FlashError as exc:
                        print(
                            tr(f"Ошибка: живой бэкап невозможен: {exc}\n"
                            "Запись отменена до стирания FLASH."),
                            file=sys.stderr,
                        )
                        return 2
                    log_path = Path(args.log).expanduser() if getattr(args, "log", None) else None
                    print(
                        tr(f"Живой бэкап ЭБУ перед стиранием: читаю 491 520 байт (~10–13 мин) → {backup_dir}"),
                        flush=True,
                    )
                    bprog = ProgressPrinter(tr("Живой бэкап"))
                    try:
                        backup = make_live_backup(
                            s.client,
                            out_dir=backup_dir,
                            log_path=log_path,
                            progress=bprog,
                            step=step,
                            reset_delay_s=args.reset_delay_ms / 1000.0,
                            settle_delay_s=0.5,
                            adapter_label=s.device.summary(),
                            voltage_mv=mv or None,
                        )
                    finally:
                        bprog.finish()
                    print(
                        tr(f"[OK] Живой бэкап сохранён: {backup.backup_path} — {format_size(backup.size)}, "
                        f"SHA-256 {backup.sha256[:16]}…, sum16 {backup.sum16:04X}, "
                        f"сток: {tr('да') if backup.is_stock else tr('нет')}")
                    )
                    pre_dtcs = backup.dtcs_before
                    ident_line = tr(f"[OK] Идентификаторы 1A 80..9F сохранены: {backup.ident_json_path}")
                    if backup.log_ident_json_path is not None:
                        ident_line += tr(f" (копия рядом с логом: {backup.log_ident_json_path})")
                    print(ident_line)
                else:
                    print(
                        tr("WARNING: --skip-live-backup: живой бэкап ЭБУ и JSON идентификаторов "
                        "перед стиранием пропущены (на свой страх и риск)."),
                        file=sys.stderr,
                    )
                # Repeated check immediately before programming/erase, after the
                # 10-13 minute backup pause.
                mv2, warn2 = ensure_flash_voltage(s.device, allow_low=args.allow_low_voltage)
                if warn2:
                    print(f"WARNING: {warn2}")
                step(tr(f"Повторная проверка питания перед стиранием: {mv2 / 1000.0:.2f} В"))

            prog = ProgressPrinter(tr("Запись MT35E")) if not args.sim else None
            try:
                result = mt35e_program_flash(
                    s.client,
                    img.data,
                    vin=vin_write,
                    shopcode=shopcode_write,
                    prog_date=args.prog_date,
                    progress=prog,
                    step=step,
                    block_timeout_ms=args.block_timeout_ms,
                    step_timeout_ms=args.step_timeout_ms,
                    reset_delay_s=0.0 if args.sim else args.reset_delay_ms / 1000.0,
                    reauth_delay_s=0.0 if args.sim else MT35E_SECURITY_DELAY_S,
                    voltage_check=voltage_check,
                )
            finally:
                if prog is not None:
                    prog.finish()
            print(tr(f"[OK] Программирование MT35E завершено: {result.summary()}"))
            if args.post_check:
                print(
                    tr("Пост-проверка после прошивки: fast init → 1A 80/1A 90 → DTC (только чтение)…")
                )
                post = run_post_program_check(
                    s.client,
                    expected_vin=result.vin,
                    expected_shopcode=result.shopcode,
                    expected_prog_date=result.prog_date,
                    pre_existing_dtcs=pre_dtcs,
                    step=step,
                )
                print(post.report())
                if post.ok:
                    print(tr("[OK] Пост-проверка после прошивки пройдена — выполнено"))
                else:
                    print(
                        tr("[!] Пост-проверка после прошивки требует внимания — см. пункты с ✗."),
                        file=sys.stderr,
                    )
                    return 1
    return 0


def _parse_baseline_dtcs(items: Sequence[str]) -> list[Dtc] | None:
    """Parse --baseline-dtc values (P0170,P1700,...) into DTC objects."""
    result: list[Dtc] = []
    for item in items:
        for token in item.replace(";", ",").split(","):
            token = token.strip()
            if token:
                result.append(Dtc(parse_dtc_code(token), 0))
    return result if result else None


def cmd_finish(args: argparse.Namespace) -> int:
    """Complete SPS steps 12-15 after 31 02 already confirmed FLASH (no erase)."""
    real = not args.sim
    vin_write = args.vin
    shopcode_write = args.shopcode
    prog_date = args.prog_date or time.strftime("%Y-%m-%d")
    if real and not args.yes:
        try:
            answer = input(tr("Введите FINISH (заглавными), чтобы завершить программирование: ")).strip()
        except EOFError:
            answer = ""
        if answer != "FINISH":
            print(tr("Отменено пользователем."))
            return 2
    pre_errors, pre_warnings = validate_program_fields(
        vin_write or ("X" * 17), shopcode_write, prog_date, real=real
    )
    if pre_errors:
        print(tr("Ошибка: некорректные данные для записи:"), file=sys.stderr)
        for err in pre_errors:
            print(f"  - {err}", file=sys.stderr)
        return 2
    for warning in pre_warnings:
        print(f"WARNING: {warning}")
    try:
        baseline_dtcs = _parse_baseline_dtcs(args.baseline_dtc)
    except ValueError as exc:
        print(tr(f"Ошибка: {exc}"), file=sys.stderr)
        return 2

    def step(message: str) -> None:
        print(f"[OK] {message}", flush=True)

    with keep_awake():
        with connected(args) as s:
            s.suspend_keepalive()
            if real:
                ident = identify_ecu(s.client, ids=(0x80, 0x81, 0x82, 0x90))
                _print_ident(ident)
                if not ident.looks_like_mt35e and not args.force_ecu:
                    print(
                        tr("Ошибка: ЭБУ не опознан как MT35E/Delphi (добавьте --force-ecu, если уверены)."),
                        file=sys.stderr,
                    )
                    return 2
                resolved_vin = vin_write or ident.vin or ""
                field_errors, field_warnings = validate_program_fields(
                    resolved_vin, shopcode_write, prog_date, real=True
                )
                if field_errors:
                    print(tr("Ошибка: некорректные данные для записи:"), file=sys.stderr)
                    for err in field_errors:
                        print(f"  - {err}", file=sys.stderr)
                    return 2
                for warning in field_warnings:
                    print(f"WARNING: {warning}")
                mv, warn = ensure_flash_voltage(s.device, allow_low=args.allow_low_voltage)
                if warn:
                    print(f"WARNING: {warn}")
                step(tr(f"Питание перед завершением: {mv / 1000.0:.2f} В"))
            result = mt35e_finish_programming(
                s.client,
                vin=vin_write,
                shopcode=shopcode_write,
                prog_date=prog_date,
                step=step,
                step_timeout_ms=args.step_timeout_ms,
                reset_delay_s=0.0 if args.sim else args.reset_delay_ms / 1000.0,
                reauth_delay_s=0.0 if args.sim else MT35E_SECURITY_DELAY_S,
            )
            print(tr(f"[OK] Завершение программирования MT35E — выполнено: {result.summary()}"))
            if args.post_check:
                print(tr("Пост-проверка: fast init → 1A 80/1A 90 → DTC (только чтение)…"))
                post = run_post_program_check(
                    s.client,
                    expected_vin=result.vin,
                    expected_shopcode=result.shopcode,
                    expected_prog_date=result.prog_date,
                    pre_existing_dtcs=baseline_dtcs,
                    step=step,
                )
                print(post.report())
                if post.ok:
                    print(tr("[OK] Пост-проверка пройдена — выполнено"))
                else:
                    print(
                        tr("[!] Пост-проверка требует внимания — см. пункты с ✗."),
                        file=sys.stderr,
                    )
                    return 1
    return 0


def cmd_postcheck(args: argparse.Namespace) -> int:
    """Read-only post-programming check: 1A 80/90 + DTC vs expected values."""
    try:
        baseline = _parse_baseline_dtcs(args.baseline_dtc)
    except ValueError as exc:
        print(tr(f"Ошибка: {exc}"), file=sys.stderr)
        return 2

    def step(message: str) -> None:
        print(f"[OK] {message}", flush=True)

    with connected(args) as s:
        s.suspend_keepalive()
        expected_vin = args.vin
        expected_shop = args.shopcode
        expected_date = args.prog_date
        if not expected_vin or not expected_shop or not expected_date:
            ident = identify_ecu(s.client, ids=(0x80, 0x90))
            info = ident.ident_80
            if not expected_vin:
                expected_vin = ident.vin or ""
            if not expected_shop:
                expected_shop = (info.shopcode if info else None) or ""
            if not expected_date:
                expected_date = (info.programming_date if info else None) or ""
            print(tr("Ожидаемые значения не заданы полностью — недостающие взяты из текущего ЭБУ."))
        post = run_post_program_check(
            s.client,
            expected_vin=expected_vin,
            expected_shopcode=expected_shop,
            expected_prog_date=expected_date,
            pre_existing_dtcs=baseline,
            step=step,
        )
        print(post.report())
        if post.ok:
            print(tr("[OK] Пост-проверка пройдена — выполнено"))
            return 0
        print(tr("[!] Пост-проверка требует внимания — см. пункты с ✗."), file=sys.stderr)
        return 1


def cmd_terminal(args: argparse.Namespace) -> int:
    with connected(args) as s:
        print(tr("Интерактивный KWP2000-терминал. Вводите hex-запрос (например: 1A 90)."))
        print(tr("Команды: :q — выход, :tp — TesterPresent, :help — справка."))
        while True:
            try:
                line = input("KWP> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            low = line.lower()
            if low in (":q", ":quit", "quit", "exit", ":exit"):
                break
            if low in (":h", ":help", "help", "?"):
                print(tr("  <hex>  — отправить запрос KWP2000 и показать ответ, например: 1A 90"))
                print("  :tp    — TesterPresent (3E)")
                print(tr("  :q     — выход"))
                continue
            try:
                if low == ":tp":
                    resp = s.client.tester_present()
                else:
                    req = bytes.fromhex(line.replace(" ", "").replace(",", "").replace("0x", ""))
                    resp = s.client.request(req)
                print(f"RX: {format_hex(resp)}")
            except NegativeResponseError as exc:
                print(tr(f"Отрицательный ответ: {exc}"))
            except (KwpError, TransportError) as exc:
                print(tr(f"Ошибка: {exc}"))
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    try:
        from .gui import run_gui
    except Exception as exc:  # noqa: BLE001
        print(tr(f"Не удалось загрузить GUI (Tkinter): {exc}"), file=sys.stderr)
        return 2
    return run_gui(
        sim=bool(getattr(args, "sim", False)),
        port=getattr(args, "port", None),
        initial_tab=getattr(args, "tab", None),
        language=get_language(),
    )


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mt35e-flasher",
        description=tr("MT35E Flasher — K-line (KWP2000) загрузчик/диагностика для Delphi MT35E 2.1 "
        "(Opel Meriva A) через адаптер CHIPSOFT J2534 Pro."),
        epilog=tr(EPILOG),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--lang",
        choices=("ru", "en"),
        default=None,
        help=tr("язык интерфейса и сообщений: ru (русский) или en (English); также MT35E_LANG"),
    )
    sub = parser.add_subparsers(dest="command", metavar=tr("КОМАНДА"))

    p = sub.add_parser("ports", help=tr("список COM-портов, CHIPSOFT и установленных J2534 DLL"))
    p.set_defaults(func=cmd_ports, log=None, verbose=0)

    p = sub.add_parser("gui", help=tr("запустить графический интерфейс (Tkinter)"))
    p.add_argument("--sim", action="store_true", help=tr("стартовать с подключённым симулятором"))
    p.add_argument("--port", help=tr("порт адаптера"))
    p.add_argument(
        "--tab",
        choices=("ecu", "live", "mt35e", "flash", "log"),
        help=tr("вкладка при запуске (по умолчанию ecu; live — Live данные)"),
    )
    p.set_defaults(func=cmd_gui, log=None, verbose=0)

    p = sub.add_parser("info", parents=[], help=tr("адаптер, идентификация ЭБУ, коды неисправностей"))
    add_conn_args(p)
    p.set_defaults(func=cmd_info_entry)

    p = sub.add_parser("ident", help=tr("идентификация ЭБУ (ReadEcuIdentification 0x1A)"))
    add_conn_args(p)
    p.add_argument("--ids", help=tr("диапазон ID, например 80-9F (по умолчанию весь)"))
    p.set_defaults(func=cmd_ident)

    p = sub.add_parser("shopcode", help=tr("прочитать Shopcode из ЭБУ (1A 80, только чтение)"))
    add_conn_args(p)
    p.set_defaults(func=cmd_shopcode)

    p = sub.add_parser("dtc", help=tr("чтение/очистка кодов неисправностей"))
    add_conn_args(p)
    p.add_argument("action", choices=("read", "clear"), nargs="?", default="read")
    p.set_defaults(func=cmd_dtc)

    p = sub.add_parser(
        "live",
        help=tr("Live данные (KWP 21 01, только чтение): ECT, IAT, MAP, RPM, TPS и др., опрос/CSV"),
    )
    add_conn_args(p)
    p.add_argument("--interval", type=float, default=0.5, help=tr("интервал опроса, с (0.5)"))
    p.add_argument("--count", type=int, default=0, help=tr("сколько сэмплов снять (0 = до Ctrl+C)"))
    p.add_argument("--csv", metavar="FILE", help=tr("сохранять сэмплы и сырые кадры в CSV"))
    p.set_defaults(func=cmd_live)

    p = sub.add_parser("raw", help=tr("отправить произвольный KWP2000-запрос (hex)"))
    add_conn_args(p)
    p.add_argument("hex", help=tr('запрос в hex, например "1A 90"'))
    p.add_argument("--no-response", action="store_true", help=tr("не ждать ответа"))
    p.set_defaults(func=cmd_raw)

    p = sub.add_parser("probe", help=tr("безопасно проверить стандартные сервисы чтения (без записи)"))
    add_conn_args(p)
    p.add_argument("--length", type=int, default=16, help=tr("сколько байт читать в пробе (16)"))
    p.add_argument("--bases", help=tr("список базовых адресов через запятую (по умолчанию кандидаты MT35E)"))
    p.add_argument("--sessions", action="store_true",
                   help=tr("дополнительно проверить сессии 10 85/86/87/89 и сервисы чтения в них (без записи)"))
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("read", help=tr("прочитать FLASH/область в .bin (устаревшая команда, не для MT35E 2.1: только симулятор/стенд)"))
    add_conn_args(p)
    add_read_args(p)
    p.add_argument("-o", "--output", required=True, help=tr("куда сохранить .bin"))
    p.add_argument("--overwrite", action="store_true", help=tr("перезаписать существующий файл"))
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("verify", help=tr("прочитать FLASH и сравнить с файлом (устаревшая команда, не для MT35E 2.1)"))
    add_conn_args(p)
    add_read_args(p)
    p.add_argument("firmware", help=tr("эталонный .bin/.hex"))
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("write", help=tr("записать прошивку (устаревшая экспериментальная команда, не для MT35E 2.1)"))
    add_conn_args(p)
    p.add_argument("firmware", help=tr("файл прошивки .bin/.hex"))
    p.add_argument("--address", type=parse_int, help=tr("адрес записи (по умолчанию — база из резервной копии)"))
    p.add_argument("--method", choices=("download", "wma"), default="download",
                   help=tr("download = 0x34/0x36/0x37 (по умолчанию), wma = 0x3D"))
    p.add_argument("--alfid", type=parse_int, default=0x44,
                   help=tr("AddressAndLengthFormatIdentifier (0x44 = 4 байта адреса + 4 байта размера)"))
    p.add_argument("--chunk-size", type=int, default=48, help=tr("блок для метода wma (48)"))
    p.add_argument("--pre", action="append", default=[], metavar="HEX|sleep:MS",
                   help=tr("шаг перед записью: hex-запрос KWP2000 или sleep:500 (можно повторять)"))
    p.add_argument("--post", action="append", default=[], metavar="HEX|sleep:MS",
                   help=tr("шаг после записи (можно повторять)"))
    p.add_argument("--backup", metavar="FILE", help=tr("файл резервной копии (обязателен для реального ЭБУ)"))
    p.add_argument("--overwrite-backup", action="store_true", help=tr("перезаписать существующую резервную копию"))
    p.add_argument("--block-timeout-ms", type=int, default=5000, help=tr("таймаут блока/шага, мс (5000)"))
    p.add_argument("--no-verify", action="store_true", help=tr("не проверять запись чтением"))
    p.add_argument("--experimental-write", action="store_true",
                   help=tr("разрешить запись на реальный ЭБУ (осознанный риск)"))
    p.add_argument("--yes", action="store_true", help=tr("не спрашивать подтверждение WRITE"))
    p.add_argument("--allow-low-voltage", action="store_true", help=tr("не блокировать запись при U < 10.5 В"))
    p.add_argument("--allow-size-mismatch", action="store_true", help=tr("разрешить образ не 512 КиБ"))
    p.add_argument("--force-ecu", action="store_true", help=tr("писать, даже если ЭБУ не опознан как MT35E"))
    p.set_defaults(func=cmd_write)

    p = sub.add_parser(
        "unlock",
        help=tr("безопасно проверить SecurityAccess (10 85 + 27 01/02 + сброс 11 01), без записи"),
    )
    add_conn_args(p)
    p.add_argument("--no-reset", action="store_true", help=tr("не делать сброс 11 01 после проверки"))
    p.add_argument("--step-timeout-ms", type=int, default=5000, help=tr("таймаут шага, мс (5000)"))
    p.set_defaults(func=cmd_unlock)

    p = sub.add_parser(
        "read-mt35e",
        help=tr("прочитать FLASH MT35E 2.1 (491520 байт) через OBD: 23 <addr:3> <size:1> (SPS-диалект), только чтение"),
    )
    add_conn_args(p)
    p.add_argument("-o", "--output", required=True, help=tr("куда сохранить дамп (.bin)"))
    p.add_argument("--address", type=parse_int, default=MT35E_PROG_BASE, help=tr(f"адрес начала (по умолчанию {MT35E_PROG_BASE:#x})"))
    p.add_argument("--size", type=parse_int, default=MT35E_PROG_SIZE, help=tr(f"размер, байт (по умолчанию {MT35E_PROG_SIZE})"))
    p.add_argument("--block-size", type=int, default=MT35E_PROG_BLOCK_SIZE, help=tr(f"блок чтения 1..{MT35E_PROG_BLOCK_SIZE} (250)"))
    p.add_argument("--retries", type=int, default=2, help=tr("повторы при отсутствии ответа на блок (2)"))
    p.add_argument("--no-reset", action="store_true", help=tr("не делать сброс 11 01 после чтения"))
    p.add_argument("--overwrite", action="store_true", help=tr("перезаписать существующий файл"))
    p.add_argument("--compare", metavar="FILE", help=tr("сравнить считанное с эталонным файлом"))
    p.set_defaults(func=cmd_read_mt35e)

    p = sub.add_parser(
        "checksum",
        help=tr("проверить/пересчитать внутреннюю контрольную сумму калибровок MT35E (локально, 480 КиБ)"),
    )
    p.add_argument("firmware", help=tr("образ .bin/.hex ровно 491520 байт (0x78000)"))
    p.add_argument("--fix", action="store_true", help=tr("пересчитать внутреннюю КС и записать исправленный файл"))
    p.add_argument("-o", "--output", help=tr("куда сохранить исправленный образ (обязательно с --fix)"))
    p.set_defaults(func=cmd_checksum, log=None, verbose=0)

    p = sub.add_parser(
        "program",
        help=tr("записать образ MT35E 2.1 (491520 байт) по подтверждённой последовательности SPS"),
    )
    add_conn_args(p)
    p.add_argument("firmware", help=tr("образ .bin ровно 491520 байт (0x78000)"))
    p.add_argument("--vin", help=tr("VIN для 3B 90 (по умолчанию читается из ЭБУ 1A 90)"))
    p.add_argument("--shopcode", default=MT35E_DEFAULT_SHOPCODE.decode("ascii"),
                   help=tr("код для 3B 98, 10 ASCII-символов (по умолчанию T000000000)"))
    p.add_argument("--prog-date", help=tr("дата для 3B 99: YYYY-MM-DD (по умолчанию сегодня)"))
    p.add_argument("--block-timeout-ms", type=int, default=5000, help=tr("таймаут блока 36, мс (5000)"))
    p.add_argument("--step-timeout-ms", type=int, default=5000, help=tr("таймаут шага, мс (5000)"))
    p.add_argument("--reset-delay-ms", type=int, default=800, help=tr("пауза после сброса 11 01, мс (800)"))
    p.add_argument("--live-backup-dir", default=None,
                   help=tr("папка для живого бэкапа ЭБУ и JSON идентификаторов "
                        "(по умолчанию backups рядом с приложением/в рабочей папке)"))
    p.add_argument("--skip-live-backup", action="store_true",
                   help=tr("не читать живой бэкап ЭБУ и идентификаторы перед стиранием (на свой страх и риск)"))
    p.add_argument("--force-compat", action="store_true",
                   help=tr("разрешить запись, даже если токены 1A 80 не совпали с образом (на свой страх и риск)"))
    p.add_argument("--allow-real-write", action="store_true",
                   help=tr("разрешить реальную запись (стирание и перепрошивка ЭБУ!)"))
    p.add_argument("--yes", action="store_true", help=tr("не спрашивать подтверждение PROGRAM"))
    p.add_argument("--allow-low-voltage", action="store_true", help=tr("не блокировать запись при U < 10.5 В"))
    p.add_argument("--force-ecu", action="store_true", help=tr("писать, даже если ЭБУ не опознан как MT35E"))
    p.add_argument("--post-check", action="store_true",
                   help=tr("после записи выполнить быструю проверку 1A 80/90 + DTC (VIN/Shopcode/дата)"))
    p.add_argument("--recover", action="store_true",
                   help=tr("восстановление прерванной прошивки: явно использовать свежий живой бэкап "
                        "из --live-backup-dir (2 ч) вместо живого чтения и 1A 80"))
    p.set_defaults(func=cmd_program)

    p = sub.add_parser(
        "finish",
        help=tr("дозавершить SPS без стирания: 27 → 83 → 3B 90/98/99 → 82 → fast init → 31 08 → 82"),
    )
    add_conn_args(p)
    p.add_argument("--vin", help=tr("VIN для 3B 90 (по умолчанию читается из ЭБУ 1A 90)"))
    p.add_argument("--shopcode", default=MT35E_DEFAULT_SHOPCODE.decode("ascii"),
                   help=tr("код для 3B 98, 10 ASCII-символов (по умолчанию T000000000)"))
    p.add_argument("--prog-date", help=tr("дата для 3B 99: YYYY-MM-DD (по умолчанию сегодня)"))
    p.add_argument("--step-timeout-ms", type=int, default=5000, help=tr("таймаут шага, мс (5000)"))
    p.add_argument("--reset-delay-ms", type=int, default=800, help=tr("пауза после сброса 11 01, мс (800)"))
    p.add_argument("--yes", action="store_true", help=tr("не спрашивать подтверждение FINISH"))
    p.add_argument("--allow-low-voltage", action="store_true", help=tr("не блокировать при U < 10.5 В"))
    p.add_argument("--force-ecu", action="store_true", help=tr("продолжить, даже если ЭБУ не опознан как MT35E"))
    p.add_argument("--post-check", action="store_true",
                   help=tr("после завершения проверить 1A 80/90 + DTC"))
    p.add_argument("--baseline-dtc", action="append", default=[],
                   help=tr("исходные DTC до прошивки для --post-check через запятую "
                        "(например, P0170,P1700,P1612): они не считаются новыми (можно повторять)"))
    p.set_defaults(func=cmd_finish)

    p = sub.add_parser(
        "postcheck",
        help=tr("проверка после прошивки (только чтение): 1A 80/90 ↔ VIN/Shopcode/дата + DTC"),
    )
    add_conn_args(p)
    p.add_argument("--vin", help=tr("ожидаемый VIN (по умолчанию — текущий из ЭБУ)"))
    p.add_argument("--shopcode", help=tr("ожидаемый Shopcode (по умолчанию — текущий из 1A 80)"))
    p.add_argument("--prog-date", help=tr("ожидаемая дата программирования YYYY-MM-DD (по умолчанию — текущая)"))
    p.add_argument("--baseline-dtc", action="append", default=[],
                   help=tr("исходные DTC до прошивки через запятую (например, P0170,P1700,P1612): "
                        "они не считаются новыми (можно повторять)"))
    p.set_defaults(func=cmd_postcheck)

    p = sub.add_parser("terminal", help=tr("интерактивный KWP2000-терминал"))
    add_conn_args(p)
    p.set_defaults(func=cmd_terminal)

    return parser


def cmd_info_entry(args: argparse.Namespace) -> int:
    return _connect_for_info(args)


def configure_stdio() -> None:
    """Make console output UTF-8 and non-crashing on Windows cp1251/cp866.

    Redirected stdout/stderr on a Russian Windows uses cp1251, which cannot
    encode characters like ``→``, ``✓``, ``✗``; without this the CLI could
    raise UnicodeEncodeError after a successful programming run.  On real
    Windows consoles Python uses WriteConsoleW, so UTF-8 is displayed natively;
    redirected logs also become UTF-8 instead of local code page.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _extract_lang_option(argv: Sequence[str]) -> tuple[list[str], str | None]:
    """Extract ``--lang``/``--lang=`` anywhere in argv before building the parser.

    The language must be known before argparse builds help texts and epilog.
    """
    cleaned: list[str] = []
    lang: str | None = None
    i = 0
    items = list(argv)
    while i < len(items):
        arg = items[i]
        if arg == "--lang":
            if i + 1 < len(items):
                lang = items[i + 1]
                i += 2
                continue
            cleaned.append(arg)
            i += 1
            continue
        if arg.startswith("--lang="):
            lang = arg.split("=", 1)[1]
            i += 1
            continue
        cleaned.append(arg)
        i += 1
    return cleaned, lang


def main(argv: Sequence[str] | None = None) -> int:
    configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cleaned_argv, lang_arg = _extract_lang_option(raw_argv)
    if lang_arg is not None:
        norm = normalize_language(lang_arg)
        if norm is None:
            print(
                tr(f"Ошибка: неподдерживаемый язык {lang_arg!r} (ожидается ru или en)."),
                file=sys.stderr,
            )
            return 2
        set_language(norm)
    else:
        set_language(resolve_initial_language())
    parser = build_parser()
    args = parser.parse_args(cleaned_argv)
    if not args.command:
        parser.print_help()
        return 0
    log_path = setup_logging(args)
    if log_path is not None:
        print(tr(f"Лог обмена: {log_path}"), file=sys.stderr)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print(tr("\nПрервано пользователем."), file=sys.stderr)
        return 130
    except AdapterError as exc:
        print(tr(f"Ошибка адаптера: {exc}"), file=sys.stderr)
        return 2
    except TransportError as exc:
        print(tr(f"Ошибка связи: {exc}"), file=sys.stderr)
        return 2
    except (FlashError, KwpError) as exc:
        print(tr(f"Ошибка: {exc}"), file=sys.stderr)
        return 2
    except FirmwareError as exc:
        print(tr(f"Ошибка файла прошивки: {exc}"), file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(tr(f"Файл не найден: {exc}"), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        if getattr(args, "verbose", 0) and args.verbose >= 2:
            raise
        print(tr(f"Непредвиденная ошибка: {exc.__class__.__name__}: {exc}"), file=sys.stderr)
        print(tr("Запустите с -vv для трассировки или пришлите лог (--log file)."), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
