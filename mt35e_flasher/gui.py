"""Tkinter GUI for MT35E Flasher."""

from __future__ import annotations
from .i18n import get_language, resolve_initial_language, set_language, tr

import csv
import logging
import os
import queue
import re
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable

from .firmware import (
    FirmwareImage,
    firmware_warnings,
    format_size,
    load_firmware,
    parse_size,
)
from .gui_logic import (
    MT35E_STOCK_PATH,
    PROGRAM_CHECKLIST_ITEMS,
    ImageReport,
    PreflightReport,
    ProgramReadiness,
    build_preflight_report,
    default_fixed_path,
    detect_local_shopcode,
    evaluate_program_readiness,
    find_matching_images,
    fix_image_checksum_file,
    format_program_progress,
    inspect_image_file,
    terminal_guard,
)
from .editor import (
    FAN_MAX_TEMP_C,
    FAN_MIN_TEMP_C,
    FAN_STAGES,
    FanProfile,
    FirmwareEditor,
    UnconfirmedRevisionError,
    default_edited_path,
    default_fan_profiles_path,
    delete_fan_profile,
    load_fan_profiles,
    load_image_bytes,
    save_fan_profile,
    validate_fan_stages,
)
from .app_paths import resolve_data_root
from .backup import check_backup_target, make_live_backup, validate_existing_backup
from .compat import check_software_compat
from .donation import DONATION_PLATFORM, DONATION_TEXT, get_donation_url
from .j2534 import discover_j2534_dlls, is_chipsoft_info
from .kwp import format_hex
from .postcheck import PostProgramCheckResult, run_post_program_check
from .power import keep_awake
from .recovery import RecoveryBackup, find_recent_backup, load_recovery_pair
from .live import (
    FAN_STATUS_OFFSET,
    LIVE_CHANNELS,
    LIVE_CSV_HEADER,
    LIVE_FRAME_LEN,
    LIVE_LOCAL_ID,
    FanDetector,
    LiveSample,
    changed_offsets,
    format_changed_bytes,
    format_frame_hex,
    read_live_frame,
    write_live_csv,
)
from .mt35e import (
    MT35E_DEFAULT_SHOPCODE,
    MT35E_FLASH_SIZE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_SIZE,
    MT35E_SECURITY_DELAY_S,
    MT35EProgrammingResult,
    FlashError,
    IdentificationResult,
    decode_ident_value,
    identify_ecu,
    mt35e_program_flash,
    mt35e_read_flash,
    mt35e_unlock,
    read_dtc_auto,
    read_ecu_ident_80,
    read_flash,
    write_flash_download,
    write_flash_wma,
)
from .session import (
    EcuSession,
    check_battery,
    ensure_flash_voltage,
    open_j2534,
    open_native,
    open_sim,
    resolve_transport,
)
from .transport import TransportError, discover_ports

try:  # pragma: no cover - import guard
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except Exception as exc:  # pragma: no cover
    tk = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = exc
else:
    _TK_IMPORT_ERROR = None

try:  # local build override (file is gitignored and not part of the public repo)
    from .local_config import HARDCODED_SHOPCODE as _LOCAL_HARDCODED_SHOPCODE
except Exception:  # noqa: BLE001
    _LOCAL_HARDCODED_SHOPCODE = None


def _valid_shopcode_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    default = MT35E_DEFAULT_SHOPCODE.decode("ascii")
    if len(text) == 10 and text.isascii() and text.isalnum() and text != default:
        return text
    return None


MONO_FONT = ("Menlo" if sys.platform == "darwin" else "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono", 11)

J2534_AUTO_LABEL = "Авто: CHIPSOFT J2534 → COM-порт"
J2534_NATIVE_LABEL = "COM-порт (нативный USB, без J2534)"


if tk is not None:

    class ToggleSwitch(tk.Canvas):
        """Small clickable on/off switch drawn on a Canvas."""

        def __init__(
            self,
            master,
            *,
            command: Callable[[bool], None] | None = None,
            interactive: bool = True,
            dark: bool = False,
            bg: str = "#f0f0f0",
            width: int = 52,
            height: int = 26,
        ) -> None:
            super().__init__(
                master,
                width=width,
                height=height,
                highlightthickness=0,
                borderwidth=0,
                background=bg,
                cursor="hand2" if interactive else "arrow",
            )
            self._command = command
            self._interactive = interactive
            self._dark = dark
            self._on = False
            self.bind("<Button-1>", self._on_click)
            self._draw()

        def set_state(self, on: bool, *, interactive: bool | None = None) -> None:
            self._on = bool(on)
            if interactive is not None:
                self._interactive = interactive
                try:
                    self.configure(cursor="hand2" if interactive else "arrow")
                except Exception:  # noqa: BLE001
                    pass
            self._draw()

        def invoke(self) -> None:
            if not self._interactive or self._command is None:
                return
            self._on = not self._on
            self._draw()
            self._command(self._on)

        def _on_click(self, _event: object) -> None:
            self.invoke()

        def _draw(self) -> None:
            self.delete("all")
            w = int(self.cget("width"))
            h = int(self.cget("height"))
            if not self._interactive:
                track = "#3f3f46" if self._dark else "#c7c7c7"
                knob = "#71717a" if self._dark else "#f0f0f0"
            elif self._on:
                track = "#22c55e" if self._dark else "#16a34a"
                knob = "#ffffff"
            else:
                track = "#52525b" if self._dark else "#9ca3af"
                knob = "#ffffff"
            r = h // 2
            self.create_oval(1, 1, h - 1, h - 1, fill=track, outline=track)
            self.create_oval(w - h + 1, 1, w - 2, h - 1, fill=track, outline=track)
            self.create_rectangle(r, 1, w - r, h - 1, fill=track, outline=track)
            pad = 3
            d = h - 2 * pad
            x = (w - h + pad + 1) if self._on else (pad + 1)
            self.create_oval(x, pad, x + d, pad + d, fill=knob, outline=knob)

else:  # pragma: no cover - only when Tkinter is unavailable
    class ToggleSwitch:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs) -> None:
            raise RuntimeError(tr("Tkinter недоступен"))


class _QueueLogHandler(logging.Handler):
    def __init__(self, q: "queue.Queue[tuple]") -> None:
        super().__init__(level=logging.DEBUG)
        self.q = q

    def emit(self, record: logging.LogRecord) -> None:
        # Per-block TX/RX frames are written to the log file; the GUI journal
        # shows higher-level messages only so long K-line transfers stay fast.
        if record.name in ("mt35e.kwp", "mt35e.chipsoft", "mt35e.wire"):
            return
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        prefix = f"{record.levelname}: " if record.levelno >= logging.WARNING else ""
        self.q.put(("log", f"{time.strftime('%H:%M:%S')}  {prefix}{msg}"))


def run_gui(
    sim: bool = False,
    port: str | None = None,
    initial_tab: str | None = None,
    language: str | None = None,
) -> int:
    if _TK_IMPORT_ERROR is not None or tk is None:
        print(tr(f"Tkinter недоступен: {_TK_IMPORT_ERROR}"), file=sys.stderr)
        print(tr("Установите Tk (например, python3-tk) или пользуйтесь CLI."), file=sys.stderr)
        return 2
    set_language(language if language else resolve_initial_language())
    cur_sim, cur_port, cur_tab = sim, port, initial_tab
    while True:
        app = MT35EApp(sim=cur_sim, port=cur_port, initial_tab=cur_tab)
        app.mainloop()
        if not app.relaunch_requested:
            return 0
        cur_sim = app.relaunch_sim
        cur_port = app.relaunch_port
        cur_tab = app.relaunch_initial_tab


class MT35EApp:
    def __init__(self, *, sim: bool = False, port: str | None = None, initial_tab: str | None = None) -> None:
        self.root = tk.Tk()
        self.sim = bool(sim)
        self.port_arg = port
        self._initial_tab = initial_tab
        self.relaunch_requested = False
        self.relaunch_sim = bool(sim)
        self.relaunch_port = port
        self.relaunch_initial_tab = initial_tab
        self.root.title("MT35E Flasher — K-line / CHIPSOFT J2534 / J2534-1")
        self.root.geometry("1080x820")
        self.root.minsize(1000, 680)
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.session: EcuSession | None = None
        self.busy = False
        self.busy_name = ""
        self.cancel_event = threading.Event()
        self._force_write_ecu = False
        self.data_root = resolve_data_root()
        self.backups_dir = self.data_root / "backups"
        self.logs_dir = self.data_root / "logs"
        self._op_log_fh = None
        self._op_log_handler: logging.FileHandler | None = None
        self._op_log_path: Path | None = None

        # --- logging ------------------------------------------------------
        self.logger = logging.getLogger("mt35e")
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        for h in list(self.logger.handlers):
            self.logger.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
        self.gui_handler = _QueueLogHandler(self.q)
        self.gui_handler.setLevel(logging.INFO)
        self.logger.addHandler(self.gui_handler)
        log_path = self._open_log_file()
        self.log_path = log_path

        # --- variables ----------------------------------------------------
        self.mode_var = tk.StringVar(value="sim" if sim else "real")
        self.port_var = tk.StringVar(value=port or "")
        self.j2534_var = tk.StringVar(value=tr(J2534_AUTO_LABEL))
        self.j2534_note_var = tk.StringVar(value="")
        self._j2534_choices: dict[str, str] = {}
        self._j2534_choice_chipsoft: dict[str, bool] = {}
        self.conn_status_var = tk.StringVar(value=tr("Адаптер не подключён"))
        self.ecu_status_var = tk.StringVar(value=tr("ЭБУ: нет связи"))
        self.voltage_var = tk.StringVar(value=tr("Питание: —"))
        self.read_path_var = tk.StringVar()
        self.read_size_var = tk.StringVar(value="512K")
        self.read_addr_var = tk.StringVar()
        self.read_method_var = tk.StringVar(value="auto")
        self.write_path_var = tk.StringVar()
        self.write_addr_var = tk.StringVar()
        self.write_method_var = tk.StringVar(value="download")
        self.write_backup_var = tk.StringVar()
        self.write_verify_var = tk.BooleanVar(value=True)
        self.write_risk_var = tk.BooleanVar(value=False)
        self.write_pre_var = tk.StringVar()
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text_var = tk.StringVar(value=tr("Готово"))
        self.raw_var = tk.StringVar()
        self.bottom_status_var = tk.StringVar(value="")
        # MT35E tab (safe checks; program wizard is the next stage)
        self.unlock_reset_var = tk.BooleanVar(value=True)
        self._unlock_reset_requested = True
        default_image = Path(MT35E_STOCK_PATH)
        self.image_path_var = tk.StringVar(value=str(default_image) if default_image.exists() else "")
        # Programming wizard (step-by-step)
        self.prog_vin_var = tk.StringVar()
        extra_shop_dirs: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            extra_shop_dirs = [exe_dir, exe_dir.parent]
        env_shopcode = _valid_shopcode_text(os.environ.get("MT35E_SHOPCODE"))
        hard_shopcode = _valid_shopcode_text(_LOCAL_HARDCODED_SHOPCODE)
        if env_shopcode:
            detected_shopcode = env_shopcode
            self._shopcode_source = tr("переменная окружения MT35E_SHOPCODE")
        elif hard_shopcode:
            detected_shopcode = hard_shopcode
            self._shopcode_source = tr("жёстко задан в сборке")
        else:
            detected_shopcode, self._shopcode_source = detect_local_shopcode(extra_dirs=extra_shop_dirs)
        self.prog_shopcode_var = tk.StringVar(
            value=detected_shopcode or MT35E_DEFAULT_SHOPCODE.decode("ascii")
        )
        if self._shopcode_source:
            shopcode_hint = tr(f"Shopcode подставлен автоматически ({self._shopcode_source}); можно изменить.")
        else:
            shopcode_hint = (
                tr("Shopcode не найден автоматически — введите 10 ASCII (для реального ЭБУ исходный код).")
            )
        self.prog_shopcode_hint_var = tk.StringVar(value=shopcode_hint)
        self.prog_date_var = tk.StringVar(value=time.strftime("%Y-%m-%d"))
        self.prog_check_vars: dict[str, tk.BooleanVar] = {
            key: tk.BooleanVar(value=False) for key, _label, _req in PROGRAM_CHECKLIST_ITEMS
        }
        self.prog_progress_pct = tk.DoubleVar(value=0.0)
        self.prog_progress_var = tk.StringVar(value=tr("Ожидание запуска"))
        self.prog_image_summary_var = tk.StringVar(
            value=tr("Образ не проверен — нажмите «Проверить».")
        )
        self.prog_preflight_var = tk.StringVar(value=tr("Проверка готовности не выполнялась."))
        self.prog_ready_var = tk.StringVar(value=tr("Подключитесь к адаптеру/ЭБУ и выполните шаги 1–4."))
        self._last_program_result: MT35EProgrammingResult | None = None
        self._postcheck_result: PostProgramCheckResult | None = None
        self._recovery_backup: RecoveryBackup | None = None
        self._pre_existing_dtcs = None
        self.prog_recovery_var = tk.StringVar(value="")
        self.skip_backup_var = tk.BooleanVar(value=False)
        self.skip_backup_path_var = tk.StringVar(value="")
        self.skip_backup_text_var = tk.StringVar(value="")
        # Firmware editor tab (systems + fan thresholds, no raw hex)
        self.editor: FirmwareEditor | None = None
        self.editor_file_var = tk.StringVar(value=tr("Файл не открыт"))
        self.editor_meta_var = tk.StringVar(
            value=tr("Нажмите «Открыть файл прошивки…» — редактор покажет системы и пороги вентилятора.")
        )
        self.editor_status_var = tk.StringVar(value=tr("Готово"))
        self.editor_fan_profile_var = tk.StringVar(value=tr("Профиль: —"))
        self.editor_fan_vars: list[tuple[tk.StringVar, tk.StringVar]] = [
            (tk.StringVar(value=""), tk.StringVar(value="")) for _ in range(FAN_STAGES)
        ]
        self.editor_switches: dict[str, ToggleSwitch] = {}
        self.editor_badges: dict[str, tk.Label] = {}
        self.editor_sys_detail_vars: dict[str, tk.StringVar] = {}
        self._editor_dark = False
        self._editor_bg = "#f0f0f0"
        self._editor_locked_switches: list[ToggleSwitch] = []
        self._editor_spinboxes: list[ttk.Spinbox] = []
        self.fan_profiles_path = default_fan_profiles_path(base_dir=self.data_root)
        self._fan_profiles: list[FanProfile] = []
        self._donation_window: tk.Toplevel | None = None
        self._donation_link = ""
        self._donation_link_label: tk.Label | None = None
        self.donation_status_var = tk.StringVar(value="")
        self._image_report: ImageReport | None = None
        self._image_report_path = ""
        self._preflight_report: PreflightReport | None = None
        self._preflight_image_path = ""
        self._preflight_pending_path = ""
        # Read MT35E 2.1 FLASH (GUI button, read-only 23)
        self.mt35e_read_path_var = tk.StringVar(value="")
        self.mt35e_read_progress = tk.DoubleVar(value=0.0)
        self.mt35e_read_status_var = tk.StringVar(
            value=tr("Чтение FLASH MT35E 2.1 (только чтение, 1967 блоков по 250 байт).")
        )
        # Expert mode: show legacy KWP2000 tab on real adapter and skip terminal confirmations
        self.expert_var = tk.BooleanVar(value=False)
        self._experimental_tab_visible = False
        # Live data tab (read-only KWP 21 01)
        self.live_ect_var = tk.StringVar(value="— °C")
        self.live_fan_var = tk.StringVar(value=tr("Вентилятор: —"))
        self._fan_detector: FanDetector | None = None
        self.live_status_var = tk.StringVar(value=tr("Не подключено"))
        self.live_changed_var = tk.StringVar(value="")
        self.live_interval_var = tk.StringVar(value="0.5")
        self.live_csv_var = tk.BooleanVar(value=False)
        self.live_csv_path_var = tk.StringVar(value="")
        self._live_prev_raw: bytes | None = None
        self._live_samples = 0
        self._live_started = 0.0
        self._live_last_error = ""
        self._live_ect_min: float | None = None
        self._live_ect_max: float | None = None
        self._live_log_samples: list[LiveSample] = []

        self._build_style()
        self._build_ui()
        for var in (self.image_path_var, self.prog_vin_var, self.prog_shopcode_var, self.prog_date_var):
            var.trace_add("write", self._on_program_field_change)
        self._refresh_ports()
        self._update_mode_widgets()
        self._update_experimental_tab_visibility()
        self._update_actions()
        self._select_initial_tab()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_queue)
        self.root.bind_all("<MouseWheel>", self._on_wizard_wheel, add="+")
        self.root.bind_all("<Button-4>", self._on_wizard_wheel, add="+")
        self.root.bind_all("<Button-5>", self._on_wizard_wheel, add="+")
        self._append_log(tr("MT35E Flasher готов. Подключите CHIPSOFT или другой J2534-1 адаптер (Windows) / COM-порт и нажмите «Подключиться»."))
        if self.log_path:
            self._append_log(tr(f"Лог-файл: {self.log_path}"))
        if self._shopcode_source:
            self._append_log(tr(f"Shopcode подставлен автоматически ({self._shopcode_source})."))
        else:
            self._append_log(
                tr("Shopcode не найден автоматически (shopcode.txt / SPS VIT2 / FLASH_PLAN.txt) — "
                "проверьте поле в шаге 2 мастера.")
            )
        self._append_log(
            tr("Симулятор: поддерживает реальную последовательность MT35E (10 85, 27 01/02, 31 FD/01/02/08, "
            "83, 34/36/37 с 3-байтным адресом, 11 01, 3B, 82) и стандартные сервисы 23/35/36/3D.")
        )
        self._append_log(f"{tr(DONATION_TEXT)}: {get_donation_url()}")

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    @staticmethod
    def _language_button_text() -> str:
        return "🌐 English" if get_language() == "ru" else "🌐 Русский"

    def _current_tab_key(self) -> str | None:
        try:
            current = str(self.notebook.select())
            mapping = {
                str(self.tab_ecu): "ecu",
                str(self.tab_live): "live",
                str(self.tab_mt35e): "mt35e",
                str(self.tab_editor): "editor",
                str(self.tab_flash): "flash",
                str(self.tab_log): "log",
            }
            return mapping.get(current)
        except Exception:  # noqa: BLE001
            return None

    def _on_language_toggle(self) -> None:
        """Switch RU <-> EN and relaunch the GUI in the new language."""
        if self.busy:
            messagebox.showwarning(
                tr("Смена языка"),
                tr("Дождитесь завершения текущей операции."),
            )
            return
        new_lang = "en" if get_language() == "ru" else "ru"
        if self.session is not None and not messagebox.askyesno(
            tr("Смена языка"),
            tr("Смена языка перезапустит интерфейс и отключит адаптер. Продолжить?"),
        ):
            return
        set_language(new_lang, save=True, data_root=self.data_root)
        self.relaunch_requested = True
        self.relaunch_sim = self.mode_var.get() == "sim"
        self.relaunch_port = self.port_arg
        self.relaunch_initial_tab = self._current_tab_key() or self._initial_tab
        self._on_close()

    def _open_log_file(self) -> Path | None:
        try:
            log_dir = self.logs_dir
            log_dir.mkdir(parents=True, exist_ok=True)
            path = log_dir / f"gui_{time.strftime('%Y%m%d-%H%M%S')}.log"
            fh = logging.FileHandler(path, encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
            self.logger.addHandler(fh)
            return path
        except Exception:
            return None

    def _is_dark_theme(self) -> bool:
        try:
            name = str(self.root.cget("background"))
            r, g, b = self.root.winfo_rgb(name)
            return (r + g + b) / 3.0 < 32768
        except Exception:
            return False

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            if "clam" in style.theme_names() and sys.platform.startswith("linux"):
                style.theme_use("clam")
        except Exception:
            pass
        dark = self._is_dark_theme()
        # Explicit foreground colours are required: on macOS dark mode the
        # default systemLabelColor sometimes renders invisible inside frames.
        fg = "#E8E8E8" if dark else "#1A1A1A"
        muted = "#A9A9A9" if dark else "#555555"
        danger = "#FF7B72" if dark else "#A61B1B"
        style.configure("TLabel", foreground=fg)
        style.configure("Title.TLabel", font=("Helvetica", 20, "bold"), foreground=fg)
        style.configure("Subtitle.TLabel", foreground=muted)
        style.configure("Danger.TLabel", foreground=danger)
        style.configure("Ok.TLabel", foreground="#7EE787" if dark else "#166534")
        style.configure("Section.TLabelframe.Label", font=("Helvetica", 12, "bold"))
        style.configure("Action.TButton", padding=(10, 4))
        style.configure("Compact.TButton", padding=(4, 1))
        # Real-write vs simulator: prominent button colours (best effort on Aqua).
        style.configure(
            "RealWrite.TButton",
            padding=(10, 5),
            background="#B91C1C",
            foreground="#FFFFFF",
            font=("Helvetica", 11, "bold"),
        )
        style.map(
            "RealWrite.TButton",
            background=[("disabled", "#9CA3AF"), ("active", "#991B1B"), ("!disabled", "#B91C1C")],
            foreground=[("disabled", "#F3F4F6"), ("!disabled", "#FFFFFF")],
        )
        style.configure(
            "SimWrite.TButton",
            padding=(10, 5),
            background="#15803D",
            foreground="#FFFFFF",
            font=("Helvetica", 11, "bold"),
        )
        style.map(
            "SimWrite.TButton",
            background=[("disabled", "#9CA3AF"), ("active", "#166534"), ("!disabled", "#15803D")],
            foreground=[("disabled", "#F3F4F6"), ("!disabled", "#FFFFFF")],
        )
        style.configure("RowTitle.TLabel", font=("Helvetica", 12, "bold"), foreground=fg)
        style.configure("RowSub.TLabel", foreground=muted)
        style.configure("EditorFile.TLabel", font=("Helvetica", 12, "bold"), foreground=fg)

    def _build_ui(self) -> None:
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)

        # Header
        header = ttk.Frame(root, padding=(16, 12, 16, 4))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="MT35E Flasher", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Opel Meriva A · Delphi/ACDelco MT35E 2.1 · K-line ISO 14230 · CHIPSOFT J2534 / J2534-1 / COM",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Label(header, text=tr("v0.1 · экспериментальный инструмент"), style="Subtitle.TLabel").grid(
            row=0, column=1, sticky="e"
        )
        self.btn_donate = ttk.Button(
            header, text=tr("☕ Автору на кофе"), command=self._open_donation
        )
        self.btn_donate.grid(row=1, column=1, sticky="e", pady=(2, 0))
        self.btn_lang = ttk.Button(
            header, text=self._language_button_text(), command=self._on_language_toggle
        )
        self.btn_lang.grid(row=2, column=1, sticky="e", pady=(4, 0))

        # Mode banner: real ECU write warning (red) vs simulator (green).
        self.mode_banner_var = tk.StringVar(value="")
        self.mode_banner = tk.Label(
            root,
            textvariable=self.mode_banner_var,
            font=("Helvetica", 13, "bold"),
            fg="#FFFFFF",
            bg="#B91C1C",
            padx=14,
            pady=8,
            anchor="w",
            justify="left",
        )
        self.mode_banner.grid(row=1, column=0, sticky="ew", padx=16, pady=(6, 0))

        # Connection bar
        conn = ttk.LabelFrame(root, text=tr(" Адаптер "), padding=(10, 8))
        conn.grid(row=2, column=0, sticky="ew", padx=16, pady=(6, 6))
        conn.columnconfigure(5, weight=1)

        self.rb_real = ttk.Radiobutton(
            conn, text=tr("Реальный CHIPSOFT"), value="real", variable=self.mode_var, command=self._on_mode_change
        )
        self.rb_real.grid(row=0, column=0, padx=(0, 10), sticky="w")
        self.rb_sim = ttk.Radiobutton(
            conn, text=tr("Симулятор"), value="sim", variable=self.mode_var, command=self._on_mode_change
        )
        self.rb_sim.grid(row=0, column=1, padx=(0, 14), sticky="w")
        ttk.Label(conn, text=tr("Порт:")).grid(row=0, column=2, padx=(0, 4), sticky="e")
        self.port_combo = ttk.Combobox(conn, textvariable=self.port_var, width=26, state="readonly")
        self.port_combo.grid(row=0, column=3, padx=(0, 4), sticky="ew")
        self.refresh_btn = ttk.Button(conn, text="⟳", width=3, command=self._refresh_ports)
        self.refresh_btn.grid(row=0, column=4, padx=(0, 10))
        self.connect_btn = ttk.Button(conn, text=tr("Подключиться"), style="Action.TButton", command=self._on_connect)
        self.connect_btn.grid(row=0, column=6, padx=(0, 6))
        self.disconnect_btn = ttk.Button(conn, text=tr("Отключиться"), command=self._on_disconnect)
        self.disconnect_btn.grid(row=0, column=7)

        ttk.Label(conn, textvariable=self.conn_status_var).grid(
            row=1, column=0, columnspan=6, sticky="w", pady=(7, 0)
        )
        ttk.Label(conn, textvariable=self.ecu_status_var).grid(
            row=1, column=6, columnspan=2, sticky="e", pady=(7, 0)
        )
        ttk.Label(conn, text="J2534 DLL:").grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.j2534_combo = ttk.Combobox(conn, textvariable=self.j2534_var, state="readonly")
        self.j2534_combo.grid(row=2, column=2, columnspan=6, sticky="ew", pady=(6, 0))
        self.j2534_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_j2534_note())
        self.j2534_note_label = ttk.Label(
            conn,
            textvariable=self.j2534_note_var,
            style="Subtitle.TLabel",
            wraplength=1000,
            justify="left",
        )
        self.j2534_note_label.grid(row=3, column=0, columnspan=8, sticky="w", pady=(3, 0))

        # Notebook
        nb = ttk.Notebook(root)
        nb.grid(row=3, column=0, sticky="nsew", padx=16, pady=(0, 6))
        self.notebook = nb
        self.tab_ecu = ttk.Frame(nb, padding=12)
        self.tab_live = ttk.Frame(nb, padding=12)
        self.tab_mt35e = ttk.Frame(nb, padding=12)
        self.tab_editor = ttk.Frame(nb, padding=8)
        self.tab_flash = ttk.Frame(nb, padding=12)
        self.tab_log = ttk.Frame(nb, padding=12)
        nb.add(self.tab_ecu, text=tr("  ЭБУ: идентификация и ошибки  "))
        nb.add(self.tab_live, text=tr("  Live данные  "))
        nb.add(self.tab_mt35e, text=tr("  Прошивка MT35E  "))
        nb.add(self.tab_editor, text=tr("  Редактор прошивки  "))
        nb.add(self.tab_flash, text=tr("  KWP2000 (эксперим.)  "))
        nb.add(self.tab_log, text=tr("  Терминал и журнал  "))
        self._build_ecu_tab()
        self._build_live_tab()
        self._build_mt35e_tab()
        self._build_editor_tab()
        self._build_flash_tab()
        self._build_log_tab()

        # Bottom status
        bottom = ttk.Frame(root, padding=(16, 2, 16, 8))
        bottom.grid(row=4, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        ttk.Label(bottom, textvariable=self.voltage_var).grid(row=0, column=0, sticky="w")
        ttk.Label(bottom, textvariable=self.progress_text_var).grid(row=0, column=2, sticky="e")

    def _build_ecu_tab(self) -> None:
        f = self.tab_ecu
        f.columnconfigure(0, weight=1)
        f.rowconfigure(2, weight=1)
        bar = ttk.Frame(f)
        bar.grid(row=0, column=0, sticky="ew")
        self.btn_ident = ttk.Button(bar, text=tr("Идентифицировать ЭБУ"), style="Action.TButton", command=self._do_ident)
        self.btn_ident.pack(side="left")
        self.btn_dtc = ttk.Button(bar, text=tr("Прочитать ошибки"), command=lambda: self._do_dtc("read"))
        self.btn_dtc.pack(side="left", padx=(8, 0))
        self.btn_dtc_clear = ttk.Button(bar, text=tr("Очистить ошибки"), command=lambda: self._do_dtc("clear"))
        self.btn_dtc_clear.pack(side="left", padx=(8, 0))
        ttk.Label(bar, text=tr("  Только чтение — безопасно для ЭБУ."), style="Subtitle.TLabel").pack(side="left", padx=(12, 0))

        self.ecu_progress = ttk.Progressbar(f, mode="indeterminate", length=220)
        self.ecu_progress.grid(row=1, column=0, sticky="w", pady=(10, 4))

        box = ttk.Frame(f)
        box.grid(row=2, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.ecu_text = tk.Text(box, wrap="word", height=16, font=MONO_FONT, relief="solid", borderwidth=1)
        self.ecu_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.ecu_text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.ecu_text.configure(yscrollcommand=sb.set, state="disabled")

    def _build_live_tab(self) -> None:
        f = self.tab_live
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(3, weight=1)

        bar = ttk.Frame(f)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.btn_live_start = ttk.Button(
            bar, text=tr("▶ Запустить Live данные"), style="Action.TButton", command=self._do_live_start
        )
        self.btn_live_start.pack(side="left")
        self.btn_live_stop = ttk.Button(bar, text=tr("■ Стоп"), command=self._do_live_stop)
        self.btn_live_stop.pack(side="left", padx=(8, 0))
        ttk.Label(bar, text=tr("  Интервал, с:")).pack(side="left")
        self.live_interval_combo = ttk.Combobox(
            bar, textvariable=self.live_interval_var, values=("0.2", "0.5", "1.0"), width=5, state="readonly"
        )
        self.live_interval_combo.pack(side="left", padx=(4, 10))
        self.live_csv_check = ttk.Checkbutton(bar, text=tr("Авто-CSV:"), variable=self.live_csv_var)
        self.live_csv_check.pack(side="left")
        self.live_csv_entry = ttk.Entry(bar, textvariable=self.live_csv_path_var, width=22)
        self.live_csv_entry.pack(side="left", padx=(4, 2))
        self.btn_live_browse = ttk.Button(bar, text="…", width=3, command=self._browse_live_csv)
        self.btn_live_browse.pack(side="left")
        self.btn_live_save = ttk.Button(
            bar, text=tr("Сохранить лог…"), command=self._save_live_log
        )
        self.btn_live_save.pack(side="left", padx=(8, 0))

        ttk.Label(
            f,
            text=(
                tr(f"Только чтение: KWP 21 {LIVE_LOCAL_ID:02X} (ReadDataByLocalIdentifier). "
                "Никаких записей и изменения настроек ЭБУ не выполняется. "
                "ECT (PID 0x05) — для проверки включения вентилятора; при изменении байтов смотрите «Изменения». "
                "«Авто-CSV» пишет поток сразу, «Сохранить лог…» сохраняет накопленный буфер после опроса.")
            ),
            style="Subtitle.TLabel",
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 8))

        card = ttk.Frame(f)
        card.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=2)
        ect_box = ttk.LabelFrame(card, text=tr(" Охлаждающая жидкость (ECT) "), padding=(10, 6))
        ect_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ttk.Label(ect_box, textvariable=self.live_ect_var, font=("Helvetica", 26, "bold"), style="Ok.TLabel").pack(
            anchor="w"
        )
        ttk.Label(ect_box, text=tr("PID 0x05 · сырьё A − 40 °C"), style="Subtitle.TLabel").pack(anchor="w")
        ttk.Label(
            ect_box,
            textvariable=self.live_fan_var,
            style="Subtitle.TLabel",
            justify="left",
            wraplength=360,
        ).pack(anchor="w", pady=(4, 0))
        info_box = ttk.LabelFrame(card, text=tr(" Состояние опроса "), padding=(10, 6))
        info_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ttk.Label(info_box, textvariable=self.live_status_var, justify="left").pack(anchor="w")
        ttk.Label(
            info_box, textvariable=self.live_changed_var, style="Subtitle.TLabel", justify="left", wraplength=560
        ).pack(anchor="w", pady=(4, 0))

        self.live_tree = ttk.Treeview(
            f, columns=("param", "value", "unit", "pid"), show="headings", height=10, selectmode="none"
        )
        self.live_tree.heading("param", text=tr("Параметр"))
        self.live_tree.heading("value", text=tr("Значение"))
        self.live_tree.heading("unit", text=tr("Ед."))
        self.live_tree.heading("pid", text=tr("Источник"))
        self.live_tree.column("param", width=250, anchor="w", stretch=True)
        self.live_tree.column("value", width=80, anchor="e", stretch=False)
        self.live_tree.column("unit", width=64, anchor="w", stretch=False)
        self.live_tree.column("pid", width=90, anchor="w", stretch=False)
        self.live_tree.grid(row=3, column=0, sticky="nsew", padx=(0, 6))
        for ch in LIVE_CHANNELS:
            self.live_tree.insert("", "end", iid=ch.key, values=(tr(ch.title), "—", tr(ch.unit), ch.pid))

        raw_box = ttk.LabelFrame(
            f, text=tr(f" Сырой кадр 21 {LIVE_LOCAL_ID:02X} ({LIVE_FRAME_LEN} байт) "), padding=(8, 6)
        )
        raw_box.grid(row=3, column=1, sticky="nsew", padx=(6, 0))
        raw_box.columnconfigure(0, weight=1)
        raw_box.rowconfigure(0, weight=1)
        self.live_raw_text = tk.Text(raw_box, wrap="none", height=10, font=MONO_FONT, relief="solid", borderwidth=1)
        self.live_raw_text.grid(row=0, column=0, sticky="nsew")
        rsb = ttk.Scrollbar(raw_box, orient="vertical", command=self.live_raw_text.yview)
        rsb.grid(row=0, column=1, sticky="ns")
        self.live_raw_text.configure(yscrollcommand=rsb.set, state="disabled")
        self._set_text(
            self.live_raw_text,
            tr("Нажмите «Запустить Live данные» — кадры 21 01 будут опрашиваться только на чтение."),
        )

    def _build_mt35e_tab(self) -> None:
        outer = self.tab_mt35e
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        sub = ttk.Notebook(outer)
        sub.grid(row=0, column=0, sticky="nsew")
        self.mt35e_sub_nb = sub
        self.tab_mt35e_checks = ttk.Frame(sub, padding=10)
        self.tab_program_wizard = ttk.Frame(sub)
        sub.add(self.tab_mt35e_checks, text=tr("  Проверки (unlock / образ / pre-flight)  "))
        sub.add(self.tab_program_wizard, text=tr("  Мастер прошивки (step-by-step)  "))
        self._build_mt35e_checks_tab()
        self._build_program_wizard_tab()

    def _build_mt35e_checks_tab(self) -> None:
        outer = self.tab_mt35e_checks
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        try:
            bg = ttk.Style().lookup("TFrame", "background") or self.root.cget("background")
        except Exception:  # noqa: BLE001
            bg = self.root.cget("background")
        canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0, background=bg)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self._checks_canvas = canvas
        f = ttk.Frame(canvas, padding=8)
        win = canvas.create_window((0, 0), window=f, anchor="nw")

        def _on_checks_configure(_event: object) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_checks_canvas_configure(event: object) -> None:
            canvas.itemconfigure(win, width=getattr(event, "width", 0))

        f.bind("<Configure>", _on_checks_configure)
        canvas.bind("<Configure>", _on_checks_canvas_configure)

        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(1, weight=1)

        # --- unlock -----------------------------------------------------
        uf = ttk.LabelFrame(f, text=tr(" Безопасная проверка доступа (unlock) "), padding=(10, 8))
        uf.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        uf.columnconfigure(0, weight=1)
        uf.rowconfigure(2, weight=1)
        ttk.Label(
            uf,
            text=tr("10 85 → 27 01 (seed) → 27 02 (ключ алгоритма 0x0C) → 11 01.\n"
            "Ничего не стирает и не пишет FLASH."),
            style="Subtitle.TLabel",
            justify="left",
        ).grid(row=0, column=0, sticky="w")
        urow = ttk.Frame(uf)
        urow.grid(row=1, column=0, sticky="ew", pady=(8, 6))
        self.btn_unlock = ttk.Button(
            urow, text=tr("Проверить доступ (unlock)"), style="Action.TButton", command=self._do_unlock
        )
        self.btn_unlock.pack(side="left")
        ttk.Checkbutton(urow, text=tr("Сбросить ЭБУ (11 01)"), variable=self.unlock_reset_var).pack(
            side="left", padx=(10, 0)
        )
        self.unlock_text = tk.Text(uf, wrap="word", height=7, font=MONO_FONT, relief="solid", borderwidth=1)
        self.unlock_text.grid(row=2, column=0, sticky="nsew")
        self.unlock_text.configure(state="disabled")

        # --- local image / dump check ----------------------------------
        imf = ttk.LabelFrame(f, text=tr(" Образ / дамп — локальная проверка (без ЭБУ) "), padding=(10, 8))
        imf.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        imf.columnconfigure(1, weight=1)
        imf.rowconfigure(2, weight=1)
        ttk.Label(imf, text=tr("Файл:")).grid(row=0, column=0, sticky="w")
        self.image_entry_check = ttk.Entry(imf, textvariable=self.image_path_var)
        self.image_entry_check.grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        self.image_entry_check.bind("<Return>", lambda _e: self._do_image_check())
        ttk.Button(imf, text="…", width=3, command=self._browse_image_path).grid(row=0, column=2, pady=2)
        self.btn_image_check = ttk.Button(
            imf, text=tr("Проверить локально"), style="Action.TButton", command=self._do_image_check
        )
        self.btn_image_check.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 6))
        self.image_text = tk.Text(imf, wrap="word", height=7, font=MONO_FONT, relief="solid", borderwidth=1)
        self.image_text.grid(row=2, column=0, columnspan=3, sticky="nsew")
        self.image_text.configure(state="disabled")

        # --- pre-flight -------------------------------------------------
        pf = ttk.LabelFrame(f, text=tr(" Pre-flight: готовность к прошивке (только чтение) "), padding=(10, 8))
        pf.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(10, 0))
        pf.columnconfigure(0, weight=1)
        pf.rowconfigure(1, weight=1)
        prow = ttk.Frame(pf)
        prow.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.btn_preflight = ttk.Button(
            prow, text=tr("Проверить готовность"), style="Action.TButton", command=self._do_preflight
        )
        self.btn_preflight.pack(side="left")
        ttk.Label(
            prow,
            text=tr("  Образ + напряжение + идентификация ЭБУ (1A 80/81/82/90). Запись не выполняется."),
            style="Subtitle.TLabel",
        ).pack(side="left")
        self.preflight_text = tk.Text(pf, wrap="word", height=8, font=MONO_FONT, relief="solid", borderwidth=1)
        self.preflight_text.grid(row=1, column=0, sticky="nsew")
        self.preflight_text.configure(state="disabled")

        # --- read ECU FLASH (MT35E 2.1, read-only) ----------------------
        rf = ttk.LabelFrame(
            f,
            text=tr(" Чтение FLASH ЭБУ (MT35E 2.1, только чтение — SPS-диалект 23) "),
            padding=(10, 8),
        )
        rf.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        rf.columnconfigure(1, weight=1)
        rf.rowconfigure(4, weight=1)
        ttk.Label(rf, text=tr("Файл:")).grid(row=0, column=0, sticky="w")
        self.mt35e_read_entry = ttk.Entry(rf, textvariable=self.mt35e_read_path_var)
        self.mt35e_read_entry.grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        self.btn_mt35e_read_browse = ttk.Button(
            rf, text="…", width=3, command=self._browse_mt35e_read_path
        )
        self.btn_mt35e_read_browse.grid(row=0, column=2, pady=2)
        rrow = ttk.Frame(rf)
        rrow.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 4))
        self.btn_mt35e_read = ttk.Button(
            rrow,
            text=tr("Считать прошивку ЭБУ (MT35E 2.1)"),
            style="Action.TButton",
            command=self._do_mt35e_read,
        )
        self.btn_mt35e_read.pack(side="left")
        ttk.Label(
            rrow,
            text=tr("  491 520 байт · 1967 блоков · ~10–13 мин · автосверка SHA-256 со стоком"),
            style="Subtitle.TLabel",
        ).pack(side="left")
        ttk.Progressbar(rf, variable=self.mt35e_read_progress, maximum=100.0).grid(
            row=2, column=0, columnspan=3, sticky="ew"
        )
        ttk.Label(
            rf, textvariable=self.mt35e_read_status_var, style="Subtitle.TLabel", justify="left"
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(3, 4))
        self.mt35e_read_text = tk.Text(
            rf, wrap="word", height=5, font=MONO_FONT, relief="solid", borderwidth=1
        )
        self.mt35e_read_text.grid(row=4, column=0, columnspan=3, sticky="nsew")
        self.mt35e_read_text.configure(state="disabled")
        self._set_text(
            self.mt35e_read_text,
            tr("Нажмите «Считать прошивку ЭБУ (MT35E 2.1)» — файл сохранится в backups/ "
            "(или по указанному пути), SHA-256 сравним со стоком и локальными образами."),
        )

        ttk.Label(
            f,
            text=tr("ℹ Пошаговая запись — на вкладке «Мастер прошивки (step-by-step)»: "
            "образ → VIN/shopcode/дата → чек-лист готовности → проверка → PROGRAM → запись и отчёт."),
            style="Subtitle.TLabel",
            wraplength=960,
            justify="left",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self._set_text(self.unlock_text, tr("Нажмите «Проверить доступ (unlock)» — безопасная проверка SecurityAccess."))
        self._set_text(
            self.image_text,
            tr("Выберите образ (.bin/.hex) или gzip-кэш SPS (.bin1) и нажмите «Проверить локально»."),
        )
        self._set_text(
            self.preflight_text,
            tr("Нажмите «Проверить готовность» — только чтение: образ, питание, идентификация ЭБУ."),
        )

    def _build_program_wizard_tab(self) -> None:
        outer = self.tab_program_wizard
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        try:
            bg = ttk.Style().lookup("TFrame", "background") or self.root.cget("background")
        except Exception:  # noqa: BLE001
            bg = self.root.cget("background")
        canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0, background=bg)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self._wizard_canvas = canvas
        f = ttk.Frame(canvas, padding=8)
        win = canvas.create_window((0, 0), window=f, anchor="nw")
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(3, weight=1)

        def _on_content_configure(_event: object) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event: object) -> None:
            canvas.itemconfigure(win, width=getattr(event, "width", 0))

        f.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        # --- step 1: image (left) -----------------------------------------
        s1 = ttk.LabelFrame(f, text=tr(" Шаг 1. Образ прошивки (локально) "), padding=(8, 5))
        s1.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        s1.columnconfigure(0, weight=1)
        row1 = ttk.Frame(s1)
        row1.grid(row=0, column=0, sticky="ew")
        row1.columnconfigure(0, weight=1)
        self.prog_image_entry = ttk.Entry(row1, textvariable=self.image_path_var, width=16)
        self.prog_image_entry.grid(row=0, column=0, sticky="ew")
        self.prog_image_entry.bind("<Return>", lambda _e: self._do_image_check())
        self.btn_prog_browse = ttk.Button(row1, text="…", width=3, command=self._browse_image_path)
        self.btn_prog_browse.grid(row=0, column=1, padx=(4, 0))
        self.btn_prog_image_check = ttk.Button(
            row1, text=tr("Проверить"), command=self._do_image_check
        )
        self.btn_prog_image_check.grid(row=0, column=2, padx=(4, 0))
        ttk.Label(
            s1,
            textvariable=self.prog_image_summary_var,
            style="Subtitle.TLabel",
            wraplength=420,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        # --- step 2: VIN / shopcode / date (right) -------------------------
        s2 = ttk.LabelFrame(f, text=tr(" Шаг 2. Данные для записи (3B 90 / 3B 98 / 3B 99) "), padding=(8, 5))
        s2.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        s2.columnconfigure(1, weight=1)
        ttk.Label(s2, text="VIN (17):").grid(row=0, column=0, sticky="w", pady=1)
        self.prog_vin_entry = ttk.Entry(s2, textvariable=self.prog_vin_var, width=20)
        self.prog_vin_entry.grid(row=0, column=1, columnspan=3, sticky="ew", padx=(5, 0), pady=1)
        ttk.Label(s2, text="Shopcode (10):").grid(row=1, column=0, sticky="w", pady=1)
        self.prog_shopcode_entry = ttk.Entry(s2, textvariable=self.prog_shopcode_var, width=13)
        self.prog_shopcode_entry.grid(row=1, column=1, sticky="w", padx=(5, 0), pady=1)
        self.btn_prog_read_shopcode = ttk.Button(
            s2, text=tr("Shopcode из ЭБУ"), command=self._do_read_shopcode
        )
        self.btn_prog_read_shopcode.grid(row=1, column=2, columnspan=2, sticky="w", padx=(6, 0), pady=1)
        ttk.Label(s2, text=tr("Дата:")).grid(row=2, column=0, sticky="w", pady=1)
        self.prog_date_entry = ttk.Entry(s2, textvariable=self.prog_date_var, width=12)
        self.prog_date_entry.grid(row=2, column=1, sticky="w", padx=(5, 0), pady=1)
        ttk.Label(
            s2,
            text=tr("Дата — YYYY-MM-DD. VIN и shopcode читаются из ЭБУ (1A 80) при проверке готовности."),
            style="Subtitle.TLabel",
            wraplength=420,
            justify="left",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(3, 0))
        ttk.Label(
            s2,
            textvariable=self.prog_shopcode_hint_var,
            style="Subtitle.TLabel",
            wraplength=420,
            justify="left",
        ).grid(row=4, column=0, columnspan=4, sticky="w")

        # --- step 3: manual readiness checklist ---------------------------
        s3 = ttk.LabelFrame(f, text=tr(" Шаг 3. Чек-лист готовности (отметьте все пункты) "), padding=(8, 5))
        s3.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        s3.columnconfigure(0, weight=1)
        s3.columnconfigure(1, weight=1)
        self.prog_check_buttons: list[ttk.Checkbutton] = []
        for idx, (key, label, _required_in_sim) in enumerate(PROGRAM_CHECKLIST_ITEMS):
            cb = ttk.Checkbutton(
                s3,
                text=tr(label),
                variable=self.prog_check_vars[key],
                command=self._refresh_program_state,
            )
            cb.grid(row=idx // 2, column=idx % 2, sticky="w", padx=(0, 10))
            self.prog_check_buttons.append(cb)

        # --- step 4: preflight & start ------------------------------------
        s4 = ttk.LabelFrame(f, text=tr(" Шаг 4. Проверка и запуск прошивки "), padding=(8, 5))
        s4.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        s4.columnconfigure(2, weight=1)
        self.btn_prog_preflight = ttk.Button(
            s4, text=tr("Проверить готовность"), command=self._do_preflight
        )
        self.btn_prog_preflight.grid(row=0, column=0, sticky="w")
        self.btn_program = ttk.Button(
            s4, text=tr("Прошить MT35E…"), style="Action.TButton", command=self._do_program
        )
        self.btn_program.grid(row=0, column=1, sticky="w", padx=(8, 12))
        status_box = ttk.Frame(s4)
        status_box.grid(row=0, column=2, sticky="ew")
        status_box.columnconfigure(0, weight=1)
        ttk.Label(
            status_box,
            textvariable=self.prog_preflight_var,
            style="Subtitle.TLabel",
            wraplength=470,
            justify="left",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            status_box,
            textvariable=self.prog_ready_var,
            wraplength=470,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(1, 0))
        self.btn_recovery = ttk.Button(
            s4,
            text=tr("Восстановление прерванной прошивки…"),
            command=self._do_recovery_mode,
        )
        self.btn_recovery.grid(row=1, column=0, sticky="w", pady=(5, 0))
        ttk.Label(
            s4,
            textvariable=self.prog_recovery_var,
            style="Danger.TLabel",
            wraplength=650,
            justify="left",
        ).grid(row=1, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(5, 0))
        skip_row = ttk.Frame(s4)
        skip_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        ttk.Checkbutton(
            skip_row,
            text=tr("Пропустить живой бэкап (у меня уже есть актуальный бэкап)"),
            variable=self.skip_backup_var,
            command=self._refresh_skip_backup_note,
        ).pack(side="left")
        self.skip_backup_entry = ttk.Entry(
            skip_row, textvariable=self.skip_backup_path_var, width=34
        )
        self.skip_backup_entry.pack(side="left", padx=(6, 4))
        self.skip_backup_entry.bind("<FocusOut>", lambda _e: self._refresh_skip_backup_note())
        self.skip_backup_entry.bind("<Return>", lambda _e: self._refresh_skip_backup_note())
        self.btn_skip_backup_browse = ttk.Button(
            skip_row, text="…", width=3, command=self._browse_skip_backup
        )
        self.btn_skip_backup_browse.pack(side="left")
        ttk.Label(
            s4,
            textvariable=self.skip_backup_text_var,
            style="Subtitle.TLabel",
            wraplength=720,
            justify="left",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, 0))

        # --- step 5: execution, steps and result --------------------------
        s5 = ttk.LabelFrame(
            f, text=tr(" Шаг 5. Ход прошивки и результат (не выключайте зажигание/питание/USB) "), padding=(8, 5)
        )
        s5.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
        s5.columnconfigure(0, weight=1)
        s5.rowconfigure(2, weight=1)
        self.prog_progress = ttk.Progressbar(s5, variable=self.prog_progress_pct, maximum=100.0)
        self.prog_progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(
            s5,
            textvariable=self.prog_progress_var,
            style="Subtitle.TLabel",
            wraplength=850,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(2, 3))
        out = ttk.Frame(s5)
        out.grid(row=2, column=0, sticky="nsew")
        out.columnconfigure(0, weight=1)
        out.columnconfigure(1, weight=1)
        out.rowconfigure(1, weight=1)
        ttk.Label(
            out,
            text=tr("Шаги: 10 85 → 27 01/02 → 31 FD → 83 → 31 01 → 34 → 36 ×1967 → 37 → 31 02 → "
            "11 01 → 3B 90/98/99 → 82 → 31 08 → 82"),
            style="Subtitle.TLabel",
            wraplength=420,
            justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 2))
        steps_box = ttk.Frame(out)
        steps_box.grid(row=1, column=0, sticky="nsew", padx=(0, 5))
        steps_box.columnconfigure(0, weight=1)
        steps_box.rowconfigure(0, weight=1)
        self.prog_steps_text = tk.Text(
            steps_box, wrap="word", width=1, height=7, font=MONO_FONT, relief="solid", borderwidth=1
        )
        self.prog_steps_text.grid(row=0, column=0, sticky="nsew")
        ssb = ttk.Scrollbar(steps_box, orient="vertical", command=self.prog_steps_text.yview)
        ssb.grid(row=0, column=1, sticky="ns")
        self.prog_steps_text.configure(yscrollcommand=ssb.set, state="disabled")
        result_box = ttk.Frame(out)
        result_box.grid(row=1, column=1, sticky="nsew", padx=(5, 0))
        result_box.columnconfigure(0, weight=1)
        result_box.rowconfigure(1, weight=1)
        ttk.Label(result_box, text=tr("Результат:")).grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.prog_result_text = tk.Text(
            result_box, wrap="word", width=1, height=7, font=MONO_FONT, relief="solid", borderwidth=1
        )
        self.prog_result_text.grid(row=1, column=0, sticky="nsew")
        self.prog_result_text.configure(state="disabled")
        self.btn_postcheck = ttk.Button(
            result_box,
            text=tr("Проверить после записи (1A 80/90 + DTC)"),
            command=self._do_postcheck,
            state="disabled",
        )
        self.btn_postcheck.grid(row=2, column=0, sticky="w", pady=(4, 0))
        self._set_text(
            self.prog_steps_text,
            tr("Шаги прошивки появятся здесь после нажатия «Прошить MT35E…»."),
        )
        self._set_text(
            self.prog_result_text,
            tr("Прошивка ещё не запускалась. Пройдите шаги 1–4, затем введите PROGRAM для запуска."),
        )

    def _build_editor_tab(self) -> None:
        f = self.tab_editor
        f.columnconfigure(0, weight=1)
        f.rowconfigure(2, weight=1)
        try:
            bg = ttk.Style().lookup("TFrame", "background") or self.root.cget("background")
        except Exception:  # noqa: BLE001
            bg = self.root.cget("background")
        dark = self._is_dark_theme()
        self._editor_bg = bg
        self._editor_dark = dark

        top = ttk.Frame(f)
        top.grid(row=0, column=0, sticky="ew")
        self.btn_editor_open = ttk.Button(
            top, text=tr("Открыть файл прошивки…"), style="Action.TButton", command=self._editor_open
        )
        self.btn_editor_open.pack(side="left")
        self.btn_editor_save = ttk.Button(
            top, text=tr("Сохранить как…"), command=self._editor_save_as, state="disabled"
        )
        self.btn_editor_save.pack(side="left", padx=(8, 0))
        self.btn_editor_reset = ttk.Button(
            top, text=tr("Отменить изменения"), command=self._editor_reset, state="disabled"
        )
        self.btn_editor_reset.pack(side="left", padx=(8, 0))
        ttk.Label(
            top,
            text=tr("Файл на диске не меняется до «Сохранить как…»"),
            style="Subtitle.TLabel",
        ).pack(side="left", padx=(12, 0))

        info = ttk.Frame(f)
        info.grid(row=1, column=0, sticky="ew", pady=(6, 4))
        info.columnconfigure(0, weight=1)
        ttk.Label(info, textvariable=self.editor_file_var, style="EditorFile.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(info, textvariable=self.editor_status_var).grid(row=0, column=1, sticky="e")
        ttk.Label(
            info,
            textvariable=self.editor_meta_var,
            style="Subtitle.TLabel",
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w")

        content = ttk.Frame(f)
        content.grid(row=2, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1, uniform="ed")
        content.columnconfigure(1, weight=1, uniform="ed")
        content.rowconfigure(0, weight=1)

        # --- left: systems ------------------------------------------------
        left = ttk.LabelFrame(content, text=tr(" Системы (вкл / выкл) "), padding=(12, 8))
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left.columnconfigure(0, weight=1)
        systems = (
            ("egr", tr("EGR — рециркуляция ОГ"), tr("Карты открытия EGR + маски P0400 / P1405"), False),
            ("e2", tr("E2 — ДК2 + катализатор"), tr("Маски P0136 (×3), P0141, P0420"), False),
            (
                "twinport",
                tr("Twinport — заслонки впускного коллектора"),
                tr("Отключение заслонок впускного коллектора"),
                True,
            ),
            (
                "evap",
                tr("EVAP — клапан продувки адсорбера"),
                tr("Отключение клапана продувки адсорбера"),
                True,
            ),
        )
        for idx, (key, title, subtitle, locked) in enumerate(systems):
            row = ttk.Frame(left)
            row.grid(row=idx, column=0, sticky="ew", pady=(0, 4))
            row.columnconfigure(1, weight=1)
            sw = ToggleSwitch(
                row,
                command=(None if locked else (lambda on, k=key: self._editor_toggle_system(k, on))),
                interactive=not locked,
                dark=dark,
                bg=bg,
            )
            sw.grid(row=0, column=0, rowspan=3, sticky="n", padx=(0, 12))
            sw.set_state(False, interactive=not locked)
            self.editor_switches[key] = sw
            if locked:
                self._editor_locked_switches.append(sw)
            ttk.Label(row, text=title, style="RowTitle.TLabel").grid(row=0, column=1, sticky="w")
            badge = tk.Label(
                row,
                text="—",
                width=10,
                font=("Helvetica", 10, "bold"),
                fg="#ffffff",
                bg="#6b7280",
                padx=4,
                pady=2,
            )
            badge.grid(row=0, column=2, sticky="e")
            self.editor_badges[key] = badge
            ttk.Label(
                row,
                text=subtitle,
                style="RowSub.TLabel",
                wraplength=330,
                justify="left",
            ).grid(row=1, column=1, columnspan=2, sticky="w")
            detail_var = tk.StringVar(value="")
            self.editor_sys_detail_vars[key] = detail_var
            ttk.Label(
                row,
                textvariable=detail_var,
                style="Subtitle.TLabel",
                wraplength=370,
                justify="left",
            ).grid(row=2, column=1, columnspan=2, sticky="w", pady=(1, 0))

        ttk.Label(
            left,
            text=tr("Показаны фактические состояния файла; изменения — в памяти, КС пересчитывается "
            "при сохранении, остальные байты не меняются."),
            style="Subtitle.TLabel",
            wraplength=470,
            justify="left",
        ).grid(row=len(systems), column=0, sticky="w", pady=(2, 0))

        # --- right: fan thresholds ----------------------------------------
        right = ttk.LabelFrame(content, text=tr(" Вентилятор охлаждения — пороги включения "), padding=(12, 8))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right.columnconfigure(1, weight=1)
        right.columnconfigure(2, weight=1)
        ttk.Label(right, textvariable=self.editor_fan_profile_var, style="RowTitle.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(
            right,
            text=tr("Таблица H: ступени [выкл, вкл], вкл > выкл. Наш профиль: "
            "108/105 → 112/109 → 114/111 °C."),
            style="Subtitle.TLabel",
            wraplength=470,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(1, 4))
        fans_buttons = ttk.Frame(right)
        fans_buttons.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        self.btn_editor_fan_preset = ttk.Button(
            fans_buttons,
            text=tr("Наш профиль 108/105"),
            style="Action.TButton",
            command=self._editor_apply_preset,
            state="disabled",
        )
        self.btn_editor_fan_preset.pack(side="left")
        self.btn_editor_fan_stock = ttk.Button(
            fans_buttons,
            text=tr("Стоковые пороги"),
            command=self._editor_apply_stock_fan,
            state="disabled",
        )
        self.btn_editor_fan_stock.pack(side="left", padx=(8, 0))

        # 4 stages in two compact groups of two (saves vertical space).
        stages_frame = ttk.Frame(right)
        stages_frame.grid(row=3, column=0, columnspan=3, sticky="ew")
        for group in range(2):
            base = group * 3
            pad_left = 0 if group == 0 else 14
            ttk.Label(stages_frame, text=tr("Ступень"), style="RowSub.TLabel").grid(
                row=0, column=base, sticky="w", padx=(pad_left, 0)
            )
            ttk.Label(stages_frame, text=tr("Вкл, °C"), style="RowSub.TLabel").grid(
                row=0, column=base + 1, sticky="w", padx=(6, 0)
            )
            ttk.Label(stages_frame, text=tr("Выкл, °C"), style="RowSub.TLabel").grid(
                row=0, column=base + 2, sticky="w", padx=(6, 0)
            )
            for j in range(2):
                i = group * 2 + j
                on_var, off_var = self.editor_fan_vars[i]
                ttk.Label(stages_frame, text=tr(f"Ступень {i + 1}")).grid(
                    row=1 + j, column=base, sticky="w", pady=1, padx=(pad_left, 0)
                )
                on_spin = ttk.Spinbox(
                    stages_frame,
                    from_=FAN_MIN_TEMP_C,
                    to=FAN_MAX_TEMP_C,
                    increment=1,
                    width=5,
                    textvariable=on_var,
                    state="disabled",
                )
                on_spin.grid(row=1 + j, column=base + 1, sticky="w", padx=(6, 0), pady=1)
                off_spin = ttk.Spinbox(
                    stages_frame,
                    from_=FAN_MIN_TEMP_C,
                    to=FAN_MAX_TEMP_C,
                    increment=1,
                    width=5,
                    textvariable=off_var,
                    state="disabled",
                )
                off_spin.grid(row=1 + j, column=base + 2, sticky="w", padx=(6, 0), pady=1)
                self._editor_spinboxes.extend([on_spin, off_spin])
        self.btn_editor_fan_apply = ttk.Button(
            right,
            text=tr("Применить свои значения"),
            command=self._editor_apply_custom_fan,
            state="disabled",
        )
        self.btn_editor_fan_apply.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 2))

        prof_box = ttk.Frame(right)
        prof_box.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 2))
        prof_box.columnconfigure(1, weight=1)
        ttk.Label(prof_box, text=tr("Профили:"), style="RowSub.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 5)
        )
        self.editor_profile_var = tk.StringVar(value="")
        self.editor_profiles_combo = ttk.Combobox(
            prof_box,
            textvariable=self.editor_profile_var,
            state="disabled",
            values=[],
            width=14,
        )
        self.editor_profiles_combo.grid(row=0, column=1, sticky="ew", padx=(0, 5))
        self.btn_editor_profile_load = ttk.Button(
            prof_box,
            text=tr("Загрузить"),
            command=self._editor_load_profile,
            state="disabled",
        )
        self.btn_editor_profile_load.grid(row=0, column=2, sticky="e")
        self.btn_editor_profile_save = ttk.Button(
            prof_box,
            text=tr("Сохранить текущие пороги как профиль…"),
            command=self._editor_save_profile,
            state="disabled",
        )
        self.btn_editor_profile_save.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.btn_editor_profile_delete = ttk.Button(
            prof_box,
            text=tr("Удалить"),
            command=self._editor_delete_profile,
            state="disabled",
        )
        self.btn_editor_profile_delete.grid(row=1, column=2, sticky="e", pady=(4, 0))
        self._editor_refresh_profiles()
        self._editor_refresh_all()

    def _build_flash_tab(self) -> None:
        f = self.tab_flash
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(4, weight=1)

        self.progress = ttk.Progressbar(f, variable=self.progress_var, maximum=100.0)
        self.progress.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        # Read frame
        rf = ttk.LabelFrame(f, text=tr(" Чтение FLASH (эксперим., для MT35E 2.1 не работает) "), padding=(10, 6))
        rf.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        rf.columnconfigure(1, weight=1)
        ttk.Label(rf, text=tr("Файл:")).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(rf, textvariable=self.read_path_var, width=16).grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(rf, text="…", width=3, command=self._browse_read_path).grid(row=0, column=2, pady=2)

        ttk.Label(rf, text=tr("Размер:")).grid(row=1, column=0, sticky="w", pady=2)
        ttk.Combobox(
            rf, textvariable=self.read_size_var, values=("512K", "1M"), width=8, state="readonly"
        ).grid(row=1, column=1, sticky="w", padx=(6, 0), pady=2)

        ttk.Label(rf, text=tr("Адрес:")).grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(rf, textvariable=self.read_addr_var, width=12).grid(row=2, column=1, sticky="w", padx=(6, 0), pady=2)
        ttk.Label(rf, text=tr("пусто = автоперебор"), style="Subtitle.TLabel").grid(row=2, column=2, sticky="w", pady=2)

        ttk.Label(rf, text=tr("Метод:")).grid(row=3, column=0, sticky="w", pady=2)
        ttk.Combobox(
            rf, textvariable=self.read_method_var, values=("auto", "upload", "rba"), width=8, state="readonly"
        ).grid(row=3, column=1, sticky="w", padx=(6, 0), pady=2)

        rbtns = ttk.Frame(rf)
        rbtns.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        self.btn_read = ttk.Button(rbtns, text=tr("Прочитать FLASH в файл"), style="Action.TButton", command=self._do_read)
        self.btn_read.pack(side="left")
        self.btn_verify = ttk.Button(rbtns, text=tr("Сверить с ЭБУ"), command=self._do_verify)
        self.btn_verify.pack(side="left", padx=(6, 0))

        # Write frame
        wf = ttk.LabelFrame(f, text=tr(" Запись FLASH (ЭКСПЕРИМЕНТАЛЬНО) "), padding=(10, 6))
        wf.grid(row=1, column=1, sticky="nsew", padx=(6, 0))
        wf.columnconfigure(1, weight=1)
        ttk.Label(wf, text=tr("Прошивка:")).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_path_var, width=16).grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(wf, text="…", width=3, command=self._browse_write_path).grid(row=0, column=2, pady=2)

        ttk.Label(wf, text=tr("Бэкап:")).grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_backup_var, width=16).grid(row=1, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(wf, text="…", width=3, command=self._browse_backup_path).grid(row=1, column=2, pady=2)

        ttk.Label(wf, text=tr("Адрес:")).grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_addr_var, width=12).grid(row=2, column=1, sticky="w", padx=(6, 0), pady=2)
        ttk.Label(wf, text=tr("пусто = из бэкапа"), style="Subtitle.TLabel").grid(row=2, column=2, sticky="w", pady=2)

        ttk.Label(wf, text=tr("Метод:")).grid(row=3, column=0, sticky="w", pady=2)
        ttk.Combobox(
            wf, textvariable=self.write_method_var, values=("download", "wma"), width=10, state="readonly"
        ).grid(row=3, column=1, sticky="w", padx=(6, 0), pady=2)

        ttk.Label(wf, text="Pre-steps:").grid(row=4, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_pre_var, width=16).grid(row=4, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=2)

        opts = ttk.Frame(wf)
        opts.grid(row=5, column=0, columnspan=3, sticky="w", pady=(5, 0))
        ttk.Checkbutton(opts, text=tr("Проверять после записи"), variable=self.write_verify_var).pack(side="left")
        self.risk_check = ttk.Checkbutton(
            opts,
            text=tr("Понимаю риск"),
            variable=self.write_risk_var,
            command=self._update_actions,
        )
        self.risk_check.pack(side="left", padx=(10, 0))

        wbtns = ttk.Frame(wf)
        wbtns.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(7, 2))
        self.btn_write = ttk.Button(wbtns, text=tr("Записать FLASH…"), style="Action.TButton", command=self._do_write)
        self.btn_write.pack(side="left")
        self.btn_cancel = ttk.Button(wbtns, text=tr("Отмена"), command=self._on_cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=(6, 0))

        hint = ttk.Label(
            f,
            text=(
                tr("Подсказка: чтение перебирает базы 0x80000000 / 0xA0000000 / 0x00000000 и сервисы "
                "upload (0x35+0x36) → rba (0x23). Для записи нужны бэкап, метод download (0x34/0x36/0x37) "
                "или wma (0x3D), а в Pre-steps через ';' можно задать шаги: 10 85 ; sleep:500 ; 31 01 ...")
            ),
            style="Subtitle.TLabel",
            wraplength=900,
            justify="left",
        )
        hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 8))

        warn = ttk.Label(
            f,
            text=(
                tr("⚠ Для MT35E 2.1 чтение FLASH стандартными сервисами недоступно, а эта запись использует "
                "НЕПОДТВЕРЖДЁННУЮ последовательность KWP2000 — блок может стереться и не записаться. "
                "Используйте вкладку «Прошивка MT35E» (unlock, проверка образа, pre-flight). "
                "Экспериментальная запись требует бэкапа (читается до записи); при неудачном чтении она отменяется.")
            ),
            style="Danger.TLabel",
            wraplength=900,
            justify="left",
        )
        warn.grid(row=3, column=0, columnspan=2, sticky="nw")

    def _build_log_tab(self) -> None:
        f = self.tab_log
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        box = ttk.Frame(f)
        box.grid(row=0, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.log_text = tk.Text(box, wrap="none", font=MONO_FONT, relief="solid", borderwidth=1)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        ysb = ttk.Scrollbar(box, orient="vertical", command=self.log_text.yview)
        ysb.grid(row=0, column=1, sticky="ns")
        xsb = ttk.Scrollbar(box, orient="horizontal", command=self.log_text.xview)
        xsb.grid(row=1, column=0, sticky="ew")
        self.log_text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set, state="disabled")

        send = ttk.Frame(f)
        send.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        send.columnconfigure(1, weight=1)
        ttk.Label(send, text=tr("KWP2000 запрос (hex):")).grid(row=0, column=0, padx=(0, 6))
        self.raw_entry = ttk.Entry(send, textvariable=self.raw_var)
        self.raw_entry.grid(row=0, column=1, sticky="ew")
        self.raw_entry.bind("<Return>", lambda _e: self._do_raw())
        self.btn_send = ttk.Button(send, text=tr("Отправить"), command=self._do_raw)
        self.btn_send.grid(row=0, column=2, padx=(8, 0))
        self.btn_tp = ttk.Button(send, text="TesterPresent", command=self._do_tp)
        self.btn_tp.grid(row=0, column=3, padx=(6, 0))
        self.btn_clear_log = ttk.Button(send, text=tr("Очистить журнал"), command=self._clear_log)
        self.btn_clear_log.grid(row=0, column=4, padx=(6, 0))

        guard = ttk.Frame(f)
        guard.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.expert_check = ttk.Checkbutton(
            guard,
            text=tr("Экспертный режим: не запрашивать подтверждения опасных запросов в терминале "
            "(устаревшая вкладка KWP2000 на реальном ЭБУ остаётся скрытой)"),
            variable=self.expert_var,
            command=self._on_expert_change,
        )
        self.expert_check.pack(side="left")
        ttk.Label(
            guard,
            text=tr("  (по умолчанию опасно: 27/31/34–37/3B/11/82/83 требуют подтверждения)"),
            style="Subtitle.TLabel",
        ).pack(side="left")

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _action_buttons(self) -> list:
        return [
            self.btn_ident,
            self.btn_dtc,
            self.btn_dtc_clear,
            self.btn_live_start,
            self.btn_unlock,
            self.btn_preflight,
            self.btn_mt35e_read,
            self.btn_mt35e_read_browse,
            self.btn_prog_preflight,
            self.btn_recovery,
            self.btn_skip_backup_browse,
            self.btn_prog_read_shopcode,
            self.btn_read,
            self.btn_verify,
            self.btn_write,
            self.btn_send,
            self.btn_tp,
        ]

    def _update_actions(self, *_: object) -> None:
        connected = self.session is not None
        idle = not self.busy
        for b in self._action_buttons():
            b.configure(state="normal" if (connected and idle) else "disabled")
        # Local image check does not need an adapter/session.
        self.btn_image_check.configure(state="normal" if idle else "disabled")
        self.connect_btn.configure(state="normal" if (idle and not connected) else "disabled")
        self.disconnect_btn.configure(state="normal" if (connected and idle) else "disabled")
        sim = self.mode_var.get() == "sim"
        self.port_combo.configure(state="readonly" if (idle and not connected and not sim) else "disabled")
        self.j2534_combo.configure(state="readonly" if (idle and not connected and not sim) else "disabled")
        self.refresh_btn.configure(state="normal" if (idle and not connected and not sim) else "disabled")
        rb_state = "normal" if (idle and not connected) else "disabled"
        self.rb_real.configure(state=rb_state)
        self.rb_sim.configure(state=rb_state)
        self.expert_check.configure(state=rb_state)
        self.btn_cancel.configure(
            state="normal"
            if (self.busy and self.busy_name in ("read", "verify", "mt35e_read"))
            else "disabled"
        )
        self.btn_live_stop.configure(state="normal" if (self.busy and self.busy_name == "live") else "disabled")
        self.btn_live_save.configure(state="normal" if (idle and self._live_log_samples) else "disabled")
        live_idle = "normal" if idle else "disabled"
        self.live_interval_combo.configure(state="readonly" if idle else "disabled")
        self.live_csv_check.configure(state=live_idle)
        self.live_csv_entry.configure(state=live_idle)
        self.btn_live_browse.configure(state=live_idle)
        if connected and idle and self.mode_var.get() == "real" and not self.write_risk_var.get():
            self.btn_write.configure(state="disabled")
        entry_state = "normal" if idle else "disabled"
        for w in (
            self.prog_image_entry,
            self.prog_vin_entry,
            self.prog_shopcode_entry,
            self.prog_date_entry,
            self.mt35e_read_entry,
            self.skip_backup_entry,
        ):
            w.configure(state=entry_state)
        check_state = "normal" if (connected and idle) else "disabled"
        for cb in self.prog_check_buttons:
            cb.configure(state=check_state)
        self.btn_prog_browse.configure(state="normal" if idle else "disabled")
        self.btn_prog_image_check.configure(state="normal" if idle else "disabled")
        post_state = (
            "normal"
            if (connected and idle and self._last_program_result is not None)
            else "disabled"
        )
        self.btn_postcheck.configure(state=post_state)
        self._refresh_program_state()

    def _select_initial_tab(self) -> None:
        """Select the tab requested by ``gui --tab`` (if it exists)."""
        key = (self._initial_tab or "").strip().lower()
        mapping = {
            "ecu": self.tab_ecu,
            "live": self.tab_live,
            "mt35e": self.tab_mt35e,
            "editor": self.tab_editor,
            "flash": self.tab_flash,
            "log": self.tab_log,
        }
        tab = mapping.get(key)
        if tab is None:
            return
        try:
            if str(tab) in {str(t) for t in self.notebook.tabs()}:
                self.notebook.select(tab)
        except Exception:
            pass

    def _update_experimental_tab_visibility(self) -> None:
        """Show legacy KWP2000 tab in simulator only; never on a real ECU.

        Expert mode only controls terminal confirmations now: the old
        standard-KWP2000 read/write tab is guaranteed not to work on MT35E 2.1
        and is intentionally hidden from real adapters.
        """
        show = self.mode_var.get() == "sim"
        tab_id = str(self.tab_flash)
        tabs = tuple(str(t) for t in self.notebook.tabs())
        if show == (tab_id in tabs):
            self._experimental_tab_visible = tab_id in tabs
            return
        if show:
            if tab_id not in tabs:
                # Keep the experimental tab right before "Терминал и журнал".
                pos = self.notebook.index(self.tab_log) if str(self.tab_log) in tabs else len(tabs)
                self.notebook.insert(pos, self.tab_flash, text=tr("  KWP2000 (эксперим.)  "))
            self._experimental_tab_visible = True
        else:
            if self.notebook.select() == tab_id:
                self.notebook.select(self.tab_mt35e)
            if tab_id in tabs:
                self.notebook.forget(self.tab_flash)
            self._experimental_tab_visible = False

    def _on_expert_change(self) -> None:
        self._update_experimental_tab_visibility()
        if self.expert_var.get():
            self._append_log(
                tr("Экспертный режим включён: подтверждения опасных запросов в терминале отключены "
                "(устаревшая вкладка KWP2000 на реальном ЭБУ остаётся скрытой).")
            )
        else:
            self._append_log(
                tr("Экспертный режим выключен: подтверждения опасных запросов в терминале включены.")
            )

    def _set_busy(self, name: str, busy: bool) -> None:
        self.busy_name = name if busy else ""
        self.busy = busy
        self.cancel_event.clear()
        self._update_actions()

    def _require_session(self) -> EcuSession | None:
        if self.session is None:
            messagebox.showwarning(tr("Нет подключения"), tr("Сначала подключитесь к адаптеру или запустите симулятор."))
            return None
        return self.session

    def _append_ecu(self, text: str) -> None:
        self.ecu_text.configure(state="normal")
        self.ecu_text.insert("end", text)
        self.ecu_text.see("end")
        self.ecu_text.configure(state="disabled")

    def _append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text.rstrip("\n") + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        if self._op_log_fh is not None:
            try:
                stamp = time.strftime("%H:%M:%S")
                self._op_log_fh.write(f"{stamp} {text.rstrip()}\n")
                self._op_log_fh.flush()
            except Exception:  # noqa: BLE001
                pass

    def _open_program_log(self, vin: str) -> None:
        """Create a per-operation log next to backups: <VIN>_<timestamp>_program.log."""
        self._close_program_log()
        try:
            self.backups_dir.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9_-]+", "_", vin or "ECU").strip("_")[:32] or "ECU"
            path = self.backups_dir / f"{safe}_{time.strftime('%Y%m%d-%H%M%S')}_program.log"
            fh = open(path, "a", encoding="utf-8")
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
            )
            self.logger.addHandler(handler)
            self._op_log_fh = fh
            self._op_log_handler = handler
            self._op_log_path = path
            self._append_log(tr(f"Лог операции прошивки: {path}"))
        except Exception as exc:  # noqa: BLE001
            self._op_log_fh = None
            self._op_log_handler = None
            self._op_log_path = None
            self._append_log(tr(f"Не удалось создать лог операции прошивки: {exc}"))

    def _close_program_log(self) -> None:
        handler, self._op_log_handler = self._op_log_handler, None
        if handler is not None:
            try:
                self.logger.removeHandler(handler)
            except Exception:  # noqa: BLE001
                pass
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass
        fh, self._op_log_fh = self._op_log_fh, None
        if fh is not None:
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass
        self._op_log_path = None

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    @staticmethod
    def _set_text(widget, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", text.rstrip("\n") + "\n")
        widget.configure(state="disabled")

    @staticmethod
    def _append_text(widget, text: str) -> None:
        widget.configure(state="normal")
        widget.insert("end", text.rstrip("\n") + "\n")
        widget.see("end")
        widget.configure(state="disabled")

    def _refresh_ports(self) -> None:
        ports = discover_ports()
        values = [p.device for p in ports]
        cs = [p.device for p in ports if p.is_chipsoft]
        self.port_combo.configure(values=values)
        if cs:
            if not self.port_var.get() or self.port_var.get() not in values:
                self.port_var.set(cs[0])
            for p in ports:
                if p.device == self.port_var.get():
                    self.bottom_status_var.set(p.description)
        elif values and self.port_var.get() not in values:
            self.port_var.set(values[0])
        elif not values:
            self.port_var.set("")
        try:
            infos = discover_j2534_dlls()
        except Exception:  # noqa: BLE001
            infos = []
        auto_label = tr(J2534_AUTO_LABEL)
        labels = [auto_label, tr(J2534_NATIVE_LABEL)]
        choices: dict[str, str] = {}
        chip_choices: dict[str, bool] = {}
        for info in infos:
            vendor = f" ({info.vendor})" if info.vendor else ""
            chip = is_chipsoft_info(info)
            suffix = "" if chip else tr("  [сторонний — на свой страх и риск]")
            label = f"J2534: {info.name}{vendor} — {Path(info.library).name}{suffix}"
            while label in choices:
                label += " *"
            choices[label] = info.library
            chip_choices[label] = chip
            labels.append(label)
        self._j2534_choices = choices
        self._j2534_choice_chipsoft = chip_choices
        self.j2534_combo.configure(values=labels)
        if self.j2534_var.get() not in labels:
            self.j2534_var.set(auto_label)
        self._update_j2534_note()
        self._update_actions()

    def _on_mode_change(self) -> None:
        self._update_mode_widgets()
        self._update_experimental_tab_visibility()
        self._preflight_report = None
        self._preflight_image_path = ""
        self._last_program_result = None
        self._postcheck_result = None
        self._clear_recovery_mode()
        self.prog_preflight_var.set(tr("Режим изменён — выполните «Проверить готовность» заново."))
        self._update_actions()

    def _update_mode_widgets(self) -> None:
        sim = self.mode_var.get() == "sim"
        if sim:
            self.mode_banner_var.set(
                tr("● СИМУЛЯТОР — реальный ЭБУ не затрагивается · подключение и запись только виртуальные")
            )
            self.mode_banner.configure(bg="#15803D", fg="#FFFFFF")
            self.root.title(tr("MT35E Flasher — СИМУЛЯТОР"))
            self.conn_status_var.set(tr("Режим симулятора: адаптер не требуется"))
            self.voltage_var.set(tr("Питание: 13.80 В (симулятор)"))
        else:
            self.mode_banner_var.set(
                tr("⚠ РЕАЛЬНЫЙ ЭБУ — ЗАПИСЬ ВО ФЛЕШ · зажигание ON, стабильное питание 13.8–14.2 В")
            )
            self.mode_banner.configure(bg="#B91C1C", fg="#FFFFFF")
            self.root.title(tr("MT35E Flasher — РЕАЛЬНЫЙ ЭБУ"))
            if self.session is None:
                self.conn_status_var.set(tr("Адаптер не подключён"))
                self.voltage_var.set(tr("Питание: —"))

    def _browse_read_path(self) -> None:
        path = filedialog.asksaveasfilename(
            title=tr("Куда сохранить прочитанный FLASH"),
            defaultextension=".bin",
            filetypes=[(tr("Бинарный образ"), "*.bin"), (tr("Все файлы"), "*.*")],
            initialfile="mt35e_stock.bin",
        )
        if path:
            self.read_path_var.set(path)

    def _browse_write_path(self) -> None:
        path = filedialog.askopenfilename(
            title=tr("Выберите файл прошивки"),
            filetypes=[(tr("Прошивка"), "*.bin *.hex"), (tr("Все файлы"), "*.*")],
        )
        if path:
            self.write_path_var.set(path)
            if not self.write_backup_var.get():
                p = Path(path)
                self.write_backup_var.set(str(p.with_name(p.stem + "_backup.bin")))

    def _browse_backup_path(self) -> None:
        path = filedialog.asksaveasfilename(
            title=tr("Куда сохранить резервную копию FLASH"),
            defaultextension=".bin",
            filetypes=[(tr("Бинарный образ"), "*.bin"), (tr("Все файлы"), "*.*")],
            initialfile="mt35e_backup.bin",
        )
        if path:
            self.write_backup_var.set(path)

    # ------------------------------------------------------------------
    # MT35E tab: unlock, local image check, pre-flight (safe, read-only)
    # ------------------------------------------------------------------
    def _browse_image_path(self) -> None:
        path = filedialog.askopenfilename(
            title=tr("Выберите образ MT35E или дамп"),
            filetypes=[
                (tr("Образы и дампы"), "*.bin *.hex *.bin1"),
                (tr("Все файлы"), "*.*"),
            ],
        )
        if path:
            self.image_path_var.set(path)
            self._do_image_check()

    def _browse_mt35e_read_path(self) -> None:
        default = str(self.backups_dir / f"ecu_read_{time.strftime('%Y%m%d-%H%M%S')}.bin")
        path = filedialog.asksaveasfilename(
            title=tr("Куда сохранить прочитанный FLASH ЭБУ"),
            defaultextension=".bin",
            initialfile=Path(default).name,
            filetypes=[(tr("Бинарный образ MT35E"), "*.bin"), (tr("Все файлы"), "*.*")],
        )
        if path:
            self.mt35e_read_path_var.set(path)

    def _do_mt35e_read(self) -> None:
        """Read the full MT35E 2.1 FLASH (491 520 bytes, read-only) into a file."""
        session = self._require_session()
        if session is None or self.busy:
            return
        out_text = self.mt35e_read_path_var.get().strip()
        if not out_text:
            out_text = str(self.backups_dir / f"ecu_read_{time.strftime('%Y%m%d-%H%M%S')}.bin")
            self.mt35e_read_path_var.set(out_text)
        out = Path(out_text).expanduser()
        if out.exists() and out.is_dir():
            messagebox.showerror(tr("Неверный путь"), tr(f"{out} — это папка, укажите имя файла .bin."))
            return
        try:
            check_backup_target(out.parent)
        except FlashError as exc:
            messagebox.showerror(tr("Запись дампа невозможна"), str(exc))
            self._append_log(tr(f"Чтение MT35E отменено: {exc}"))
            return
        if out.exists() and not messagebox.askyesno(
            tr("Перезаписать файл?"),
            tr(f"Файл {out} уже существует. Перезаписать его прочитанным образом?"),
        ):
            return
        self.mt35e_read_progress.set(0.0)
        self.mt35e_read_status_var.set(tr("Чтение FLASH ЭБУ: 0.0% · подготовка…"))
        self._set_text(self.mt35e_read_text, tr("Чтение FLASH MT35E 2.1 (только чтение)…"))
        self.progress_var.set(0.0)
        self.progress_text_var.set(tr("Чтение MT35E: подготовка…"))
        self._append_log(
            tr(f"Чтение FLASH MT35E 2.1 (только чтение, 23, {MT35E_PROG_BLOCKS} блоков) → {out}")
        )

        def work() -> tuple[Path, ImageReport, list[str]]:
            started = time.monotonic()
            last = {"t": 0.0, "done": 0}

            def prog_cb(done: int, total: int) -> None:
                now = time.monotonic()
                if done >= total or now - last["t"] >= 0.1:
                    last["t"] = now
                    last["done"] = done
                    self.q.put(("mt35e_read_progress", done, total, now - started))

            with keep_awake(), session.keepalive_suspended():
                data = mt35e_read_flash(
                    session.client,
                    progress=prog_cb,
                    cancel=self.cancel_event.is_set,
                    block_timeout_ms=5000,
                )
                img = FirmwareImage(data=data)
                saved = img.write_atomic(out)
            report = inspect_image_file(saved)
            ref_dirs = [Path("incoming/dumps"), Path("work/x0900001")]
            matches = find_matching_images(report.sha256, report.size, ref_dirs)
            return saved, report, matches

        self._spawn("mt35e_read", work)

    def _offer_checksum_fix(self, path: str, report: ImageReport) -> tuple[str, ImageReport]:
        """If the internal checksum is wrong/missing, offer to recalculate it."""
        if not (
            report.is_prog_size
            and report.cal_marker_ok
            and report.internal_checksum_valid is False
        ):
            return path, report
        target = default_fixed_path(path)
        stored = report.cal_checksum_stored
        calc = report.cal_checksum_calc
        answer = messagebox.askyesno(
            tr("Внутренняя контрольная сумма не совпадает"),
            tr(f"В файле {Path(path).name} внутренняя КС "
            f"{stored:04X} не совпадает с расчётом {calc:04X}.\n\n"
            f"Пересчитать КС и сохранить исправленный образ как:\n{target}?\n\n"
            "Исходный файл не изменится; после пересчёта sum16 (31 02) изменится."),
        )
        if not answer:
            self._append_log(tr("Пересчёт внутренней КС: отклонён пользователем."))
            return path, report
        try:
            out, new_report = fix_image_checksum_file(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка пересчёта внутренней КС"), str(exc))
            self._append_log(tr(f"Пересчёт внутренней КС: ошибка — {exc}"))
            return path, report
        self.image_path_var.set(str(out))
        self._set_text(self.image_text, "\n".join(new_report.lines()))
        self._set_image_report(str(out), new_report)
        self._append_log(
            tr(f"[OK] Внутренняя КС пересчитана: {stored:04X} → "
            f"{new_report.cal_checksum_stored:04X}; 31 02 (sum16) {new_report.sum16:04X}; "
            f"сохранено: {out} — выполнено")
        )
        messagebox.showinfo(
            tr("Контрольная сумма исправлена"),
            tr(f"Сохранено: {out}\n31 02 (sum16): {new_report.sum16:04X}"),
        )
        return str(out), new_report

    def _do_image_check(self) -> None:
        path = self.image_path_var.get().strip()
        if not path:
            # _browse_image_path() runs the check itself after a file is chosen.
            self._browse_image_path()
            return
        try:
            report = inspect_image_file(path)
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.image_text, tr(f"ОШИБКА: {exc}"))
            self._set_image_report(path, None, str(exc))
            self._append_log(tr(f"Проверка образа: ошибка — {exc}"))
            messagebox.showerror(tr("Ошибка проверки образа"), str(exc))
            return
        self._set_text(self.image_text, "\n".join(report.lines()))
        self._set_image_report(path, report)
        verdict = tr("совпадает со стоковым SPS") if report.is_stock else tr("отличается от стокового SPS")
        if not report.is_prog_size:
            verdict += tr(f"; размер {report.size} не равен 491 520 байтам")
        elif report.internal_checksum_valid:
            verdict += tr("; внутренняя КС и маркер OK")
        elif report.cal_marker_ok is False:
            verdict += tr(f"; маркер 0x{report.cal_marker:02X} вместо 0xDC — не MT35E 2.1")
        else:
            verdict += (
                tr(f"; внутренняя КС НЕ СОВПАДАЕТ: в файле {report.cal_checksum_stored:04X}, "
                f"расчёт {report.cal_checksum_calc:04X}")
            )
        self._append_log(
            tr(f"Локальная проверка образа: {path} — {report.size} байт, "
            f"SHA-256 {report.sha256[:16]}…, sum16 {report.sum16:04X}, {verdict}.")
        )
        self._offer_checksum_fix(path, report)

    # ------------------------------------------------------------------
    # Programming wizard (step-by-step)
    # ------------------------------------------------------------------
    def _on_wizard_wheel(self, event: object) -> None:
        """Scroll the programming/checks canvases with the mouse wheel when hovered."""
        canvas = None
        try:
            x, y = self.root.winfo_pointerxy()
            target = self.root.winfo_containing(x, y)
            for candidate in (
                getattr(self, "_wizard_canvas", None),
                getattr(self, "_checks_canvas", None),
            ):
                if candidate is None or not candidate.winfo_ismapped():
                    continue
                widget = target
                while widget is not None:
                    if widget is candidate:
                        canvas = candidate
                        break
                    widget = getattr(widget, "master", None)
                if canvas is not None:
                    break
        except Exception:  # noqa: BLE001
            return
        if canvas is None:
            return
        num = getattr(event, "num", None)
        if num == 4:
            units = -3
        elif num == 5:
            units = 3
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return
            units = (-1 if delta > 0 else 1) * (1 if sys.platform == "darwin" else 3)
        canvas.yview_scroll(units, "units")

    def _scroll_wizard_to_bottom(self) -> None:
        canvas = getattr(self, "_wizard_canvas", None)
        if canvas is not None:
            try:
                canvas.yview_moveto(1.0)
            except Exception:  # noqa: BLE001
                pass

    def _on_program_field_change(self, *_args: object) -> None:
        path = self.image_path_var.get().strip()
        if self._image_report_path != path:
            self.prog_image_summary_var.set(tr("Образ не проверен — нажмите «Проверить»."))
        if self._preflight_image_path and self._preflight_image_path != path:
            self._preflight_report = None
            self._preflight_image_path = ""
            self.prog_preflight_var.set(tr("Образ изменён — выполните «Проверить готовность» заново."))
        self._refresh_program_state()

    def _set_image_report(self, path: str, report: ImageReport | None, error: str | None = None) -> None:
        self._image_report = report
        if report is None:
            self._image_report_path = ""
            self.prog_image_summary_var.set(f"✗ {error or tr('образ не проверен')}")
        else:
            self._image_report_path = path
            if report.compressed:
                ks = tr("gzip .bin1 — нужен .bin")
            elif report.internal_checksum_valid:
                ks = tr("КС OK")
            elif report.internal_checksum_valid is False:
                ks = tr("КС/маркер ✗")
            else:
                ks = tr("КС ?")
            kind = tr("стоковый SPS") if report.is_stock else tr("модиф.")
            size_txt = tr(f"{report.size} Б") if report.is_prog_size else tr(f"{report.size} Б (не 491520)")
            sha_txt = f" · SHA {report.sha256[:10]}…" if report.is_prog_size else ""
            self.prog_image_summary_var.set(
                f"✓ {size_txt} · sum16 {report.sum16:04X} · {ks} · {kind}{sha_txt}"
            )
        self._refresh_program_state()

    def _program_readiness(self) -> ProgramReadiness:
        path = self.image_path_var.get().strip()
        image = (
            self._image_report
            if (self._image_report_path and self._image_report_path == path)
            else None
        )
        image_error = None
        if image is None:
            image_error = tr("нажмите «Проверить локально»") if path else tr("файл образа не выбран")
        flags = {key: bool(var.get()) for key, var in self.prog_check_vars.items()}
        rep = self._preflight_report
        return evaluate_program_readiness(
            connected=self.session is not None,
            image_path=path,
            image=image,
            image_error=image_error,
            preflight_ok=bool(rep is not None and rep.ok),
            preflight_image_path=self._preflight_image_path or None,
            flags=flags,
            vin=self.prog_vin_var.get(),
            shopcode=self.prog_shopcode_var.get(),
            prog_date=self.prog_date_var.get(),
            real=self.mode_var.get() == "real",
        )

    def _refresh_program_state(self) -> None:
        if not hasattr(self, "btn_program"):
            return
        rd = self._program_readiness()
        if self.session is None:
            text = tr("Подключитесь к адаптеру/ЭБУ, выполните проверку готовности и отметьте чек-лист.")
        elif rd.ok:
            mode_note = (
                tr("Перед запуском потребуется ввести PROGRAM.")
                if self.mode_var.get() == "real"
                else tr("Режим симулятора: реальный ЭБУ не затрагивается.")
            )
            text = tr("✓ Готово к прошивке — нажмите «Прошить MT35E…».\n") + mode_note
            if rd.warnings:
                text += "\n" + "\n".join(tr("Внимание: ") + w for w in rd.warnings)
        else:
            shown = rd.blockers[:2]
            text = tr("Не готово:\n") + "\n".join("• " + b for b in shown)
            if len(rd.blockers) > len(shown):
                text += tr(f"\n• …и ещё {len(rd.blockers) - len(shown)}")
            if rd.warnings:
                text += "\n" + "\n".join(tr("Внимание: ") + w for w in rd.warnings)
        self.prog_ready_var.set(text)
        can = bool(self.session is not None and not self.busy and rd.ok)
        if self.mode_var.get() == "real":
            self.btn_program.configure(
                text=tr("⚠ Прошить MT35E (РЕАЛЬНЫЙ ЭБУ)…"),
                style="RealWrite.TButton",
                state="normal" if can else "disabled",
            )
        else:
            self.btn_program.configure(
                text=tr("Прошить MT35E (симулятор)…"),
                style="SimWrite.TButton",
                state="normal" if can else "disabled",
            )

    def _do_unlock(self) -> None:
        session = self._require_session()
        if session is None:
            return
        reset = bool(self.unlock_reset_var.get())
        self._unlock_reset_requested = reset
        plan = "10 85 → 27 01 → 27 02" + (" → 11 01" if reset else tr(" (без сброса)"))
        self._set_text(self.unlock_text, tr(f"Выполняется безопасная проверка: {plan} …"))
        self.ecu_progress.start(12)
        self.progress_text_var.set(tr("SecurityAccess: проверка доступа…"))

        def work() -> bytes:
            def step(message: str) -> None:
                self.q.put(("unlock_step", message))

            key = mt35e_unlock(session.client, reset=reset, step=step, timeout_ms=5000)
            if reset:
                # After 11 01 the ECU reboots and needs a new fast init, like SPS does.
                delay = 0.0 if session.simulated else 0.8
                if delay:
                    time.sleep(delay)
                try:
                    session.client.start_communication("fast", timeout_ms=6000)
                except Exception as exc:  # noqa: BLE001
                    raise FlashError(
                        tr("SecurityAccess подтверждён, но связь после сброса 11 01 не восстановлена: "
                        f"{exc}. Выключите/включите зажигание и переподключитесь.")
                    ) from exc
                self.q.put(("unlock_step", tr("Fast init после сброса 11 01 — выполнено")))
            return key

        self._spawn("unlock", work)

    def _apply_ecu_shopcode(self, shopcode: str) -> None:
        self.prog_shopcode_var.set(shopcode)
        self._shopcode_source = tr("прочитан из ЭБУ (1A 80)")
        self.prog_shopcode_hint_var.set(
            tr("Shopcode прочитан из ЭБУ (1A 80); можно изменить вручную.")
        )
        self._append_log(tr(f"[OK] Shopcode из ЭБУ (1A 80): {shopcode} — выполнено"))

    def _do_read_shopcode(self) -> None:
        session = self._require_session()
        if session is None or self.busy:
            return
        self.ecu_progress.start(12)
        self.progress_text_var.set(tr("Чтение Shopcode из ЭБУ (1A 80, только чтение)…"))

        def work() -> object:
            return read_ecu_ident_80(session.client)

        self._spawn("read_shopcode", work)

    def _do_preflight(self) -> None:
        session = self._require_session()
        if session is None:
            return
        image_path = self.image_path_var.get().strip()
        image: ImageReport | None = None
        image_error: str | None = None
        if not image_path:
            image_error = tr("файл образа не выбран (укажите .bin/.hex или gzip .bin1)")
        else:
            try:
                image = inspect_image_file(image_path)
            except Exception as exc:  # noqa: BLE001
                image_error = str(exc)
        if image is not None:
            image_path, image = self._offer_checksum_fix(image_path, image)

        self._preflight_pending_path = image_path
        self._preflight_report = None
        self._preflight_image_path = ""
        self._set_image_report(image_path, image, image_error)
        self.prog_preflight_var.set(tr("Выполняется проверка готовности (только чтение)…"))
        self._set_text(self.preflight_text, tr("Выполняется pre-flight (только чтение): образ, питание, ЭБУ …"))
        self.ecu_progress.start(12)
        self.progress_text_var.set(tr("Pre-flight: проверка готовности…"))
        self._refresh_program_state()

        recovery = self._recovery_backup

        def work() -> PreflightReport:
            mv, vwarn = check_battery(session.device)
            voltage_mv: int | None = mv if mv > 0 else None
            ident_error: str | None = None
            ident = None
            try:
                ident = identify_ecu(session.client, ids=(0x80, 0x81, 0x82, 0x90))
            except Exception as exc:  # noqa: BLE001
                ident_error = str(exc)
            ecu_summary = ""
            vin: str | None = None
            shopcode: str | None = None
            prog_date: str | None = None
            if ident is not None:
                parts = [
                    f"{i:02X}={decode_ident_value(v)}"
                    for i, v in sorted(ident.values.items())
                ]
                ecu_summary = "; ".join(parts)
                if len(ecu_summary) > 160:
                    ecu_summary = ecu_summary[:157] + "…"
                vin = ident.vin
                shopcode = ident.shopcode
                prog_date = ident.programming_date
            image_bytes: bytes | None = None
            if image is not None and image.is_prog_size:
                try:
                    image_bytes = load_image_bytes(image_path)
                except Exception:  # noqa: BLE001
                    image_bytes = None
            software_compat = None
            if image_bytes is not None:
                raw80 = ident.values.get(0x80, b"") if ident is not None else b""
                software_compat = check_software_compat(image_bytes, raw80)
            ecu_ok = bool(ident and ident.looks_like_mt35e)
            ecu_error_effective = ident_error
            ecu_summary_effective = ecu_summary
            vin_effective, shop_effective, date_effective = vin, shopcode, prog_date
            recovery_used = False

            if recovery is not None:
                live_ok = bool(
                    ecu_ok and software_compat is not None and software_compat.ok
                )
                if not live_ok:
                    # 1A 80 may be unavailable/garbled after an interrupted erase:
                    # prove the selected image against the backup's 1A 80 tokens.
                    compat_backup = (
                        check_software_compat(image_bytes, recovery.raw_ident_80)
                        if image_bytes is not None
                        else None
                    )
                    if compat_backup is not None and compat_backup.ok:
                        recovery_used = True
                        software_compat = compat_backup
                        ecu_ok = True
                        ecu_error_effective = None
                        ecu_summary_effective = (
                            tr("РЕЖИМ ВОССТАНОВЛЕНИЯ: 1A 80 недоступен/не совпадает; "
                            f"токены, VIN/Shopcode из бэкапа {recovery.backup_path.name}")
                        )
                        vin_effective = vin or recovery.vin
                        shop_effective = shopcode or recovery.shopcode
                        date_effective = prog_date or recovery.programming_date
                    else:
                        software_compat = compat_backup
            return build_preflight_report(
                image=image,
                image_error=image_error,
                voltage_mv=voltage_mv,
                voltage_warning=vwarn,
                ecu_is_mt35e=ecu_ok,
                ecu_summary=ecu_summary_effective,
                vin=vin_effective,
                ecu_error=ecu_error_effective,
                shopcode=shop_effective,
                prog_date=date_effective,
                software_compat=software_compat,
            )

        self._spawn("preflight", work)

    def _refresh_skip_backup_note(self) -> None:
        if not hasattr(self, "skip_backup_text_var"):
            return
        if not self.skip_backup_var.get():
            self.skip_backup_text_var.set("")
            return
        path = self.skip_backup_path_var.get().strip()
        if not path:
            self.skip_backup_text_var.set(
                tr("✗ Укажите существующий файл бэкапа ровно 491 520 байт (валидная внутренняя КС).")
            )
            return
        try:
            check = validate_existing_backup(path)
        except FlashError as exc:
            self.skip_backup_text_var.set(f"✗ {exc}")
            return
        self.skip_backup_text_var.set(tr("✓ Бэкап проверен: ") + check.line())

    def _browse_skip_backup(self) -> None:
        path = filedialog.askopenfilename(
            title=tr("Выберите существующий живой бэкап ЭБУ (491 520 байт)"),
            filetypes=[(tr("Бинарный образ MT35E"), "*.bin"), (tr("Все файлы"), "*.*")],
        )
        if path:
            self.skip_backup_path_var.set(path)
            self.skip_backup_var.set(True)
            self._refresh_skip_backup_note()

    def _clear_recovery_mode(self, *, log: bool = False) -> None:
        if self._recovery_backup is None:
            return
        name = self._recovery_backup.backup_path.name
        self._recovery_backup = None
        self.prog_recovery_var.set("")
        if log:
            self._append_log(tr(f"Режим восстановления: выключен (бэкап {name})."))

    def _do_recovery_mode(self) -> None:
        """Explicitly select a fresh live backup for interrupted-flash recovery."""
        session = self._require_session()
        if session is None or self.busy:
            return
        rb = find_recent_backup(self.backups_dir)
        if rb is None:
            messagebox.showwarning(
                tr("Восстановление прерванной прошивки"),
                tr(f"В папке {self.backups_dir} не найдено валидной пары "
                "<...>.bin + <...>_ident.json за последние 2 часа "
                "(размер 491 520 байт, верная внутренняя КС, SHA-256 и токены 1A 80).\n\n"
                "Если бэкап старше 2 часов, режим восстановления недоступен — "
                "используйте актуальный живой бэкап."),
            )
            self._append_log(tr("Режим восстановления: свежий валидный бэкап не найден."))
            return
        lines = rb.lines() + [
            "",
            tr("ВНИМАНИЕ: это явный режим восстановления после прерванной прошивки."),
            tr("1A 80 на ЭБУ может не отвечать или не совпадать — тогда совместимость"),
            tr("проверяется по токенам из _ident.json этого бэкапа, а живой бэкап"),
            tr("пропускается (используется уже снятый проверенный файл)."),
            tr("Продолжить?"),
        ]
        if not messagebox.askyesno(
            tr("Восстановление прерванной прошивки"), "\n".join(lines), icon="warning"
        ):
            return
        self._recovery_backup = rb
        if rb.vin:
            self.prog_vin_var.set(rb.vin)
        if rb.shopcode:
            self.prog_shopcode_var.set(rb.shopcode)
            self._shopcode_source = tr(f"бэкап восстановления {rb.backup_path.name}")
            self.prog_shopcode_hint_var.set(
                tr("Shopcode из бэкапа восстановления; можно изменить вручную.")
            )
        self.prog_recovery_var.set(
            tr(f"⚠ Режим восстановления: {rb.backup_path.name} "
            f"(VIN {rb.vin}, shopcode {rb.shopcode}); 1A 80 может быть недоступен")
        )
        self._preflight_report = None
        self._preflight_image_path = ""
        self.prog_preflight_var.set(tr("Режим восстановления: выполните «Проверить готовность»."))
        self._append_log(
            tr("[OK] Режим восстановления: выбран проверенный бэкап "
            f"{rb.backup_path} (SHA-256 {rb.sha256[:16]}…, sum16 {rb.sum16:04X}, "
            f"VIN {rb.vin}, shopcode {rb.shopcode}) — выполнено")
        )
        self._refresh_program_state()

    def _do_program(self) -> None:
        session = self._require_session()
        if session is None or self.busy:
            return
        rd = self._program_readiness()
        if not rd.ok:
            messagebox.showwarning(
                tr("Прошивка не готова"),
                tr("Выполните шаги мастера:\n\n") + "\n".join("• " + b for b in rd.blockers),
            )
            return
        path = self.image_path_var.get().strip()
        try:
            img = load_firmware(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка файла"), str(exc))
            return
        if img.size != MT35E_PROG_SIZE:
            messagebox.showerror(
                tr("Неверный размер образа"),
                tr(f"Нужен образ ровно {MT35E_PROG_SIZE} байт (480 КиБ), получено {img.size}."),
            )
            return
        vin = self.prog_vin_var.get().strip()
        shopcode = self.prog_shopcode_var.get().strip()
        prog_date = self.prog_date_var.get().strip() or None
        real = self.mode_var.get() == "real"
        sum16_txt = f"{self._image_report.sum16:04X}" if self._image_report else "—"
        plan_lines = [
            tr("Мастер прошивки MT35E (последовательность SPS):"),
            tr(f"Файл    : {path}"),
            tr(f"Размер  : {img.size} байт; блоков: {MT35E_PROG_BLOCKS}"),
            f"SHA-256 : {img.sha256}",
            f"sum16   : {sum16_txt}",
            f"VIN     : {vin}",
            f"Shopcode: {shopcode}",
            tr(f"Дата    : {prog_date or tr('сегодня')}"),
        ]
        if real:
            target = None
            skip_backup = bool(self.skip_backup_var.get())
            existing_backup = None
            if self._recovery_backup is None:
                if skip_backup:
                    try:
                        existing_backup = validate_existing_backup(
                            self.skip_backup_path_var.get().strip()
                        )
                    except FlashError as exc:
                        messagebox.showerror(tr("Пропуск живого бэкапа невозможен"), str(exc))
                        self._append_log(tr(f"Прошивка отменена: {exc}"))
                        return
                    plan_lines.append(
                        tr("Живой бэкап: ПРОПУЩЕН по галочке; используется существующий файл: ")
                        + existing_backup.line()
                    )
                else:
                    try:
                        target = check_backup_target(self.backups_dir)
                    except FlashError as exc:
                        messagebox.showerror(tr("Живой бэкап невозможен"), str(exc))
                        self._append_log(tr(f"Прошивка отменена: {exc}"))
                        return
                    plan_lines.append(tr(f"Папка бэкапа: {target.line()}."))
            else:
                plan_lines += [
                    tr(f"РЕЖИМ ВОССТАНОВЛЕНИЯ: используется бэкап {self._recovery_backup.backup_path.name}"),
                    tr("Живой бэкап перед стиранием пропускается (бэкап уже проверен)."),
                ]
            plan_lines += [
                "",
                tr("!!! РЕАЛЬНЫЙ ЭБУ: стирание FLASH и запись 491 520 байт. Ориентировочно 9–12 минут."),
                tr("Перед стиранием — живой бэкап 491 520 байт (~10–13 мин) и JSON идентификаторов.")
                if (self._recovery_backup is None and not skip_backup)
                else tr("Перед стиранием — проверка напряжения и переход к записи."),
                tr("Не выключайте зажигание, питание и USB до завершения записи."),
            ]
            answer = simpledialog.askstring(
                tr("Подтверждение прошивки MT35E"),
                "\n".join(plan_lines) + tr("\n\nВведите PROGRAM (заглавными), чтобы начать запись:"),
                parent=self.root,
            )
            if answer != "PROGRAM":
                self._append_log(tr("Прошивка MT35E отменена: подтверждение PROGRAM не введено."))
                return
        else:
            plan_lines += ["", tr("РЕЖИМ СИМУЛЯТОРА: реальный ЭБУ не затрагивается.")]
            if not messagebox.askyesno(
                tr("Прошивка MT35E (симулятор)"),
                "\n".join(plan_lines) + tr("\n\nЗапустить запись в симуляторе?"),
                icon="warning",
            ):
                self._append_log(tr("Прошивка MT35E (симулятор) отменена."))
                return
        self._start_program_worker(session, img, vin, shopcode, prog_date, real)

    def _do_postcheck(self) -> None:
        """Quick post-programming check: 1A 80/90 identifiers + DTC (read-only)."""
        session = self._require_session()
        if session is None or self.busy:
            return
        res = self._last_program_result
        if res is None:
            messagebox.showwarning(
                tr("Нет данных прошивки"),
                tr("Сначала выполните прошивку MT35E — пост-проверка сверяет VIN, Shopcode и дату "
                "с последней записью."),
            )
            return
        self.progress_text_var.set(tr("Пост-проверка: fast init → 1A 80/90 → DTC…"))
        self._append_log(
            tr("Пост-проверка после прошивки: fast init 81 → 1A 80/1A 90 → DTC (только чтение); "
            f"ожидается VIN {res.vin}, shopcode {res.shopcode}, дата {res.prog_date}.")
        )

        def work() -> PostProgramCheckResult:
            with keep_awake():
                return run_post_program_check(
                    session.client,
                    expected_vin=res.vin,
                    expected_shopcode=res.shopcode,
                    expected_prog_date=res.prog_date,
                    pre_existing_dtcs=self._pre_existing_dtcs,
                    step=lambda message: self.q.put(("prog_step", message)),
                )

        self._spawn("postcheck", work)

    def _start_program_worker(
        self,
        session: EcuSession,
        img: FirmwareImage,
        vin: str,
        shopcode: str,
        prog_date: str | None,
        real: bool,
    ) -> None:
        self._last_program_result = None
        self._postcheck_result = None
        self._pre_existing_dtcs = None
        self._set_text(self.prog_steps_text, tr("Запуск мастера прошивки…"))
        self._set_text(
            self.prog_result_text,
            tr("Прошивка выполняется… Не выключайте питание, зажигание и USB."),
        )
        self.prog_progress_pct.set(0.0)
        self.prog_progress_var.set(tr("0.0% · подготовка…"))
        self._open_program_log(vin)
        self._append_log(
            tr(f"Мастер прошивки: старт ({tr('РЕАЛЬНЫЙ ЭБУ') if real else tr('симулятор')}), "
            f"файл {img.name}, SHA-256 {img.sha256[:16]}…, VIN {vin}, shopcode {shopcode}, "
            f"дата {prog_date or tr('сегодня')}.")
        )
        recovery = self._recovery_backup
        skip_backup = bool(self.skip_backup_var.get())
        skip_backup_path = self.skip_backup_path_var.get().strip()

        def work() -> MT35EProgrammingResult:
            with keep_awake(), session.keepalive_suspended():
                voltage_check = None
                if not real:
                    # Simulator has no live backup: capture the DTC baseline
                    # before programming (the real ECU keeps stored DTCs).
                    try:
                        sim_dtcs, _ = read_dtc_auto(session.client)
                    except Exception:  # noqa: BLE001
                        sim_dtcs = None
                    if sim_dtcs is not None:
                        self.q.put(("prog_dtcs_before", sim_dtcs))
                if real:
                    mv, warn = ensure_flash_voltage(session.device, allow_low=False)
                    if warn:
                        self.q.put(("prog_info", tr(f"Внимание: {warn}")))
                    voltage_check = lambda: ensure_flash_voltage(  # noqa: E731
                        session.device, allow_low=False
                    )
                    ident = None
                    try:
                        ident = identify_ecu(
                            session.client, ids=(0x80, 0x81, 0x82, 0x90)
                        )
                    except Exception as exc:  # noqa: BLE001
                        if recovery is None:
                            raise
                        self.q.put(
                            (
                                "prog_info",
                                tr("Режим восстановления: 1A 80/90 не прочитаны "
                                f"({exc}); используются токены бэкапа"),
                            )
                        )
                    if ident is None:
                        ident = IdentificationResult()
                    raw80_live = ident.values.get(0x80, b"")
                    live_compat = (
                        check_software_compat(img.data, raw80_live) if raw80_live else None
                    )
                    live_ok = bool(
                        ident.looks_like_mt35e
                        and live_compat is not None
                        and live_compat.ok
                    )
                    if recovery is None:
                        if not ident.looks_like_mt35e:
                            raise FlashError(tr("ЭБУ не опознан как MT35E/Delphi — запись отменена"))
                        compat = check_software_compat(img.data, raw80_live)
                        if not compat.ok:
                            raise FlashError(
                                tr("Совместимость ПО не подтверждена: ")
                                + compat.summary
                                + tr(" — запись отменена")
                            )
                        self.q.put(
                            (
                                "prog_step",
                                tr("Повторная проверка ЭБУ, ПО и питания перед записью — выполнено"),
                            )
                        )
                    else:
                        try:
                            load_recovery_pair(
                                recovery.backup_path,
                                recovery.ident_json_path,
                                max_age_hours=None,
                            )
                        except ValueError as exc:
                            raise FlashError(
                                tr(f"Режим восстановления: бэкап больше не валиден: {exc}")
                            ) from exc
                        if live_ok:
                            self.q.put(
                                (
                                    "prog_info",
                                    tr("Режим восстановления: ЭБУ отвечает на 1A 80, токены совпадают"),
                                )
                            )
                        else:
                            compat_b = check_software_compat(img.data, recovery.raw_ident_80)
                            if not compat_b.ok:
                                raise FlashError(
                                    tr("Режим восстановления: токены 1A 80 из бэкапа не совпадают "
                                    "с образом: ") + compat_b.summary + tr(" — запись отменена")
                                )
                            self.q.put(
                                (
                                    "prog_info",
                                    tr("Режим восстановления: 1A 80 недоступен/не совпадает; "
                                    f"используются токены/VIN/Shopcode из бэкапа "
                                    f"{recovery.backup_path.name}"),
                                )
                            )
                        self.q.put(
                            (
                                "prog_step",
                                tr("Режим восстановления: проверка ЭБУ/ПО по бэкапу — выполнено"),
                            )
                        )

                    if recovery is not None:
                        self.q.put(
                            (
                                "prog_info",
                                tr("Режим восстановления: живой бэкап пропущен, используется "
                                f"проверенный бэкап {recovery.backup_path.name} "
                                f"(SHA-256 {recovery.sha256[:16]}…, sum16 {recovery.sum16:04X})"),
                            )
                        )
                        self.q.put(
                            (
                                "prog_step",
                                tr("Режим восстановления: живой бэкап пропущен "
                                "(используется существующий проверенный бэкап) — выполнено"),
                            )
                        )
                    elif skip_backup:
                        try:
                            existing = validate_existing_backup(skip_backup_path)
                        except FlashError as exc:
                            raise FlashError(
                                tr(f"Пропуск живого бэкапа невозможен: {exc} — запись отменена")
                            ) from exc
                        self.q.put(
                            (
                                "prog_info",
                                tr("Живой бэкап пропущен по галочке пользователя: используется "
                                f"существующий проверенный бэкап {existing.line()}"),
                            )
                        )
                        self.q.put(
                            (
                                "prog_step",
                                tr("Живой бэкап пропущен (используется существующий проверенный "
                                "файл, 491 520 байт, КС OK) — выполнено"),
                            )
                        )
                    else:
                        target = check_backup_target(self.backups_dir)
                        self.q.put(("prog_info", tr(f"Проверка папки бэкапа: {target.line()}")))
                        self.q.put(
                            (
                                "prog_info",
                                tr("Живой бэкап ЭБУ перед стиранием: читаю 491 520 байт "
                                "(~10–13 мин, в индикаторе — «прошло» и ETA)…"),
                            )
                        )
                        bstart = time.monotonic()
                        blast = {"last": 0.0}

                        def bprog(done: int, total: int) -> None:
                            now = time.monotonic()
                            if done >= total or now - blast["last"] >= 0.15:
                                blast["last"] = now
                                self.q.put(("backup_progress", done, total, now - bstart))

                        def bstep(message: str) -> None:
                            self.q.put(("prog_step", message))

                        backup = make_live_backup(
                            session.client,
                            out_dir=self.backups_dir,
                            log_path=self.log_path,
                            progress=bprog,
                            step=bstep,
                            reset_delay_s=0.8 if not session.simulated else 0.0,
                            settle_delay_s=0.5 if not session.simulated else 0.0,
                            adapter_label=session.device.summary(),
                            voltage_mv=mv or None,
                        )
                        self.q.put(
                            (
                                "prog_info",
                                tr(f"Живой бэкап сохранён: {backup.backup_path} "
                                f"({format_size(backup.size)}, SHA-256 {backup.sha256[:16]}…, "
                                f"sum16 {backup.sum16:04X}, "
                                f"сток: {tr('да') if backup.is_stock else tr('нет')})"),
                            )
                        )
                        ident_line = (
                            tr(f"Идентификаторы 1A 80..9F сохранены: {backup.ident_json_path}")
                        )
                        if backup.log_ident_json_path is not None:
                            ident_line += (
                                tr(f" (копия рядом с логом: {backup.log_ident_json_path})")
                            )
                        self.q.put(("prog_info", ident_line))
                        self.q.put(("prog_dtcs_before", backup.dtcs_before))
                        self.q.put(
                            (
                                "prog_step",
                                tr("Живой бэкап ЭБУ и идентификаторы 1A 80..9F сохранены — выполнено"),
                            )
                        )
                    mv2, warn2 = ensure_flash_voltage(session.device, allow_low=False)
                    if warn2:
                        self.q.put(("prog_info", tr(f"Внимание: {warn2}")))
                    self.q.put(
                        (
                            "prog_step",
                            tr(f"Повторная проверка питания перед стиранием: "
                            f"{mv2 / 1000.0:.2f} В — выполнено"),
                        )
                    )
                    self.q.put(
                        (
                            "prog_reset",
                            tr("Живой бэкап завершён, начинаю запись…")
                            if recovery is None
                            else tr("Режим восстановления: начинаю запись…"),
                        )
                    )

                started = time.monotonic()
                state = {"last": 0.0}

                def step_cb(message: str) -> None:
                    self.q.put(("prog_step", message))

                def prog_cb(done: int, total: int) -> None:
                    now = time.monotonic()
                    if done >= total or now - state["last"] >= 0.1:
                        state["last"] = now
                        self.q.put(("prog_progress", done, total, now - started))

                return mt35e_program_flash(
                    session.client,
                    img.data,
                    vin=vin,
                    shopcode=shopcode,
                    prog_date=prog_date,
                    progress=prog_cb,
                    step=step_cb,
                    step_timeout_ms=5000,
                    block_timeout_ms=5000,
                    reset_delay_s=0.0 if session.simulated else 0.8,
                    reauth_delay_s=0.0 if session.simulated else MT35E_SECURITY_DELAY_S,
                    voltage_check=voltage_check,
                )

        self._spawn("program", work)
        self.root.after_idle(self._scroll_wizard_to_bottom)

    # ------------------------------------------------------------------
    # Queue polling and worker plumbing
    # ------------------------------------------------------------------
    def _poll_queue(self) -> None:
        try:
            while True:
                ev = self.q.get_nowait()
                self._handle_event(ev)
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _handle_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind == "log":
            self._append_log(ev[1])
        elif kind == "unlock_step":
            self._append_text(self.unlock_text, f"[OK] {ev[1]}")
            self._append_log(f"[OK] {ev[1]}")
        elif kind == "prog_step":
            self._append_text(self.prog_steps_text, f"[OK] {ev[1]}")
            self._append_log(f"[OK] {ev[1]}")
        elif kind == "prog_info":
            self._append_text(self.prog_steps_text, str(ev[1]))
            self._append_log(str(ev[1]))
        elif kind == "prog_dtcs_before":
            self._pre_existing_dtcs = ev[1]
        elif kind == "backup_progress":
            done, total, elapsed = int(ev[1]), int(ev[2]), float(ev[3])
            pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
            self.prog_progress_pct.set(pct)
            self.prog_progress_var.set(tr("Живой бэкап: ") + format_program_progress(done, total, elapsed))
            self.progress_var.set(pct)
            self.progress_text_var.set(tr(f"Живой бэкап: {pct:5.1f}%"))
        elif kind == "prog_reset":
            self.prog_progress_pct.set(0.0)
            self.prog_progress_var.set(str(ev[1]))
        elif kind == "prog_progress":
            done, total, elapsed = int(ev[1]), int(ev[2]), float(ev[3])
            pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
            self.prog_progress_pct.set(pct)
            self.prog_progress_var.set(format_program_progress(done, total, elapsed))
            self.progress_var.set(pct)
            self.progress_text_var.set(tr(f"Прошивка MT35E: {pct:5.1f}%"))
        elif kind == "mt35e_read_progress":
            done, total, elapsed = int(ev[1]), int(ev[2]), float(ev[3])
            pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
            self.mt35e_read_progress.set(pct)
            self.mt35e_read_status_var.set(
                tr("Чтение FLASH MT35E: ") + format_program_progress(done, total, elapsed)
            )
            self.progress_var.set(pct)
            self.progress_text_var.set(tr(f"Чтение MT35E: {pct:5.1f}%"))
        elif kind == "progress":
            _kind, done, total, label = ev
            pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
            self.progress_var.set(pct)
            self.progress_text_var.set(f"{label}: {pct:5.1f}%  ({format_size(done)} / {format_size(total)})")
        elif kind == "progress_reset":
            self.progress_var.set(0.0)
            self.progress_text_var.set(ev[1] if len(ev) > 1 else tr("Готово"))
        elif kind == "connected":
            self._on_connected()
        elif kind == "connect_failed":
            self._on_connect_failed(ev[1])
        elif kind == "disconnected":
            self._on_disconnected()
        elif kind == "task_ok":
            self._on_task_ok(ev[1], ev[2])
        elif kind == "task_error":
            self._on_task_error(ev[1], ev[2])
        elif kind == "live_sample":
            self._on_live_sample(ev[1], ev[2], ev[3])
        elif kind == "live_error":
            self._on_live_error(ev[1])
        elif kind == "ask_force":
            self._on_ask_force()
        elif kind == "ecu_indeterminate":
            self.ecu_progress.start(12)
        elif kind == "ecu_done":
            self.ecu_progress.stop()
        elif kind == "indeterminate":
            self.ecu_progress.start(12)
        elif kind == "indeterminate_stop":
            self.ecu_progress.stop()

    def _spawn(self, name: str, fn: Callable[[], object], *, cancellable: bool = False) -> None:
        if self.busy:
            return
        self.cancel_event.clear()
        self._set_busy(name, True)

        def runner() -> None:
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                self.q.put(("task_error", name, str(exc)))
            else:
                self.q.put(("task_ok", name, result))

        threading.Thread(target=runner, daemon=True, name=f"mt35e-{name}").start()

    def _progress_cb(self, label: str) -> Callable[[int, int], None]:
        state = {"last": 0.0}

        def cb(done: int, total: int) -> None:
            now = time.monotonic()
            if done >= total or now - state["last"] >= 0.08:
                state["last"] = now
                self.q.put(("progress", done, total, label))

        return cb

    # ------------------------------------------------------------------
    # Connect / disconnect
    # ------------------------------------------------------------------
    def _selected_j2534(self) -> tuple[str, str | None]:
        """Return (mode, dll_path): auto / native / dll."""
        choice = self.j2534_var.get()
        if choice == tr(J2534_NATIVE_LABEL):
            return "native", None
        dll_path = self._j2534_choices.get(choice)
        if dll_path:
            return "dll", dll_path
        return "auto", None

    def _selected_j2534_is_chipsoft(self) -> bool:
        choice = self.j2534_var.get()
        if choice in self._j2534_choice_chipsoft:
            return self._j2534_choice_chipsoft[choice]
        return True  # auto / native → приоритет CHIPSOFT

    def _update_j2534_note(self) -> None:
        mode, _path = self._selected_j2534()
        if mode == "dll":
            if self._selected_j2534_is_chipsoft():
                self.j2534_note_var.set(
                    tr("CHIPSOFT J2534 DLL — приоритетный проверенный адаптер.")
                )
            else:
                self.j2534_note_var.set(
                    tr("⚠ Сторонний J2534-1 DLL: на MT35E не проверялся — подключение и запись "
                    "только на свой страх и риск. Приоритет — CHIPSOFT J2534 Pro.")
                )
        elif mode == "native":
            self.j2534_note_var.set(tr("Нативный USB CHIPSOFT (без J2534 DLL) — приоритетный режим."))
        else:
            self.j2534_note_var.set(
                tr("Приоритет: CHIPSOFT J2534 Pro. Сторонние J2534-1 адаптеры — на свой страх и риск.")
            )

    def _on_connect(self) -> None:
        if self.session is not None or self.busy:
            return
        sim = self.mode_var.get() == "sim"
        if sim:
            j_mode, dll_path = "auto", None
            use_j2534 = False
        else:
            j_mode, dll_path = self._selected_j2534()
            if j_mode == "native":
                use_j2534 = False
            elif j_mode == "dll":
                use_j2534 = True
            else:
                use_j2534 = resolve_transport("auto") == "j2534"
        port = self.port_var.get().strip() or None
        if not sim and not use_j2534 and not port:
            messagebox.showwarning(tr("Порт не выбран"), tr("Выберите порт CHIPSOFT/COM-адаптера (кнопка ⟳ обновляет список)."))
            return
        if not sim and j_mode == "dll" and not self._selected_j2534_is_chipsoft():
            if not messagebox.askyesno(
                tr("Сторонний J2534 адаптер"),
                tr("Выбран сторонний J2534-1 DLL:\n"
                f"{dll_path}\n\n"
                "Он не проверялся на MT35E 2.1. Подключение и любая запись — только на свой страх и риск.\n"
                "Приоритетный адаптер — CHIPSOFT J2534 Pro.\n\nПродолжить?"),
                icon="warning",
            ):
                self._append_log(
                    tr("Подключение отменено: сторонний J2534 адаптер не подтверждён пользователем.")
                )
                return
        self.conn_status_var.set(tr("Подключение…"))
        self.ecu_status_var.set(tr("ЭБУ: инициализация K-line…"))
        self.progress_text_var.set(tr("Инициализация K-line…"))
        self.ecu_progress.start(12)

        def work() -> EcuSession:
            if sim:
                return open_sim()
            if use_j2534:
                try:
                    return open_j2534(dll_path)
                except Exception as exc:  # noqa: BLE001
                    if j_mode != "auto" or not port:
                        raise
                    logging.getLogger("mt35e.gui").warning(
                        tr("J2534 DLL не сработала (%s) — пробую нативный USB-порт %s"), exc, port
                    )
            return open_native(port)

        self._spawn("connect", work)

    def _on_connected(self) -> None:
        self.ecu_progress.stop()
        self.busy = False
        self.busy_name = ""
        self.live_status_var.set(tr("Подключено; нажмите «Запустить Live данные» (21 01, только чтение)."))
        self._update_actions()

    def _on_connect_failed(self, message: str) -> None:
        self.ecu_progress.stop()
        self.busy = False
        self.busy_name = ""
        self.session = None
        self.conn_status_var.set(tr("Ошибка подключения"))
        self.ecu_status_var.set(tr("ЭБУ: нет связи"))
        self.progress_text_var.set(tr("Ошибка подключения"))
        self._update_actions()
        messagebox.showerror(tr("Не удалось подключиться"), message)
        self.notebook.select(self.tab_log)

    def _on_disconnect(self) -> None:
        if self.busy:
            return
        session, self.session = self.session, None
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        self.ecu_status_var.set(tr("ЭБУ: нет связи"))
        self.conn_status_var.set(tr("Адаптер отключён"))
        self.voltage_var.set(tr("Питание: —"))
        self.progress_var.set(0.0)
        self.progress_text_var.set(tr("Готово"))
        self.live_ect_var.set("— °C")
        self.live_fan_var.set(tr("Вентилятор: —"))
        self._fan_detector = None
        self.live_status_var.set(tr("Не подключено"))
        self.live_changed_var.set("")
        self._live_prev_raw = None
        for ch in LIVE_CHANNELS:
            self.live_tree.set(ch.key, "value", "—")
        self._preflight_report = None
        self._preflight_image_path = ""
        self.prog_preflight_var.set(tr("Адаптер отключён — выполните проверку готовности после подключения."))
        self._append_log(tr("Отключено."))
        self._update_actions()

    # ------------------------------------------------------------------
    # Identification / DTC
    # ------------------------------------------------------------------
    def _do_ident(self) -> None:
        session = self._require_session()
        if session is None:
            return
        self.ecu_progress.start(12)

        def work() -> object:
            ident = identify_ecu(session.client)
            dtcs_text = ""
            dtc_lines: list[str] = []
            try:
                dtcs, variant = read_dtc_auto(session.client)
                dtc_lines = [tr(f"Коды неисправностей (вариант {variant[0]:#04x}/{variant[1]:#06x}):")]
                if dtcs:
                    dtc_lines += [f"  {d.code_text}  status={d.status:#04x}" for d in dtcs]
                else:
                    dtc_lines.append(tr("  кодов нет"))
            except Exception as exc:  # noqa: BLE001
                dtc_lines = [tr(f"Коды неисправностей: не прочитаны ({exc})")]
            lines = [tr("Идентификация ЭБУ (ReadEcuIdentification 0x1A):"), *ident.lines()]
            if ident.vin:
                lines.append(f"  VIN: {ident.vin}")
            if ident.values:
                lines.append(
                    tr("  Похоже на MT35E/Delphi: ") + (tr("да") if ident.looks_like_mt35e else tr("не подтверждено"))
                )
            lines.append("")
            lines += dtc_lines
            return "\n".join(lines)

        self._spawn("ident", work)

    def _on_ident_result(self, text: str) -> None:
        self.ecu_progress.stop()
        self.ecu_text.configure(state="normal")
        self.ecu_text.delete("1.0", "end")
        self.ecu_text.insert("end", text + "\n")
        self.ecu_text.configure(state="disabled")
        # Extract a short ECU summary for the connection bar.
        for line in text.splitlines():
            if line.startswith("  0x81 ") or line.startswith("  0x80 "):
                if ":" in line:
                    val = line.split(":", 1)[1].strip().split("  [")[0]
                    self.ecu_status_var.set(tr(f"ЭБУ: {val}"))
                    break

    def _do_dtc(self, action: str) -> None:
        session = self._require_session()
        if session is None:
            return
        self.ecu_progress.start(12)

        def work() -> str:
            if action == "read":
                dtcs, variant = read_dtc_auto(session.client)
                lines = [tr(f"Коды неисправностей (вариант {variant[0]:#04x}/{variant[1]:#06x}):")]
                if not dtcs:
                    lines.append(tr("  кодов нет"))
                else:
                    lines += [f"  {d.code_text}  status={d.status:#04x}" for d in dtcs]
                return "\n".join(lines) + "\n"
            # clear
            lines = []
            try:
                before, _ = read_dtc_auto(session.client)
                lines.append(tr("До очистки: ") + (", ".join(d.code_text for d in before) if before else tr("кодов нет")))
            except Exception:
                pass
            resp = session.client.clear_dtc()
            lines.append(f"ClearDiagnosticInformation: {format_hex(resp)}")
            try:
                after, _ = read_dtc_auto(session.client)
                lines.append(tr("После очистки: ") + (", ".join(d.code_text for d in after) if after else tr("кодов нет")))
            except Exception as exc:  # noqa: BLE001
                lines.append(tr(f"Повторное чтение не удалось: {exc}"))
            return "\n".join(lines) + "\n"

        self._spawn(f"dtc_{action}", work)

    # ------------------------------------------------------------------
    # Live data (read-only KWP 21 01)
    # ------------------------------------------------------------------
    def _browse_live_csv(self) -> None:
        path = filedialog.asksaveasfilename(
            title=tr("CSV-файл для Live данных"),
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), (tr("Все файлы"), "*.*")],
            initialfile=f"live_{time.strftime('%Y%m%d-%H%M%S')}.csv",
        )
        if path:
            self.live_csv_path_var.set(path)
            self.live_csv_var.set(True)

    def _save_live_log(self) -> None:
        """Save buffered live samples to a CSV chosen by the user."""
        if not self._live_log_samples:
            messagebox.showinfo(
                tr("Нет данных Live"),
                tr("Сначала снимите несколько кадров на вкладке «Live данные», затем сохраните лог."),
            )
            return
        path = filedialog.asksaveasfilename(
            title=tr("Сохранить лог Live данных"),
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), (tr("Все файлы"), "*.*")],
            initialfile=f"live_log_{time.strftime('%Y%m%d-%H%M%S')}.csv",
        )
        if not path:
            return
        try:
            count = write_live_csv(path, self._live_log_samples)
        except OSError as exc:
            messagebox.showerror(tr("Не удалось сохранить лог"), f"{path}: {exc}")
            self._append_log(tr(f"Live данные: ошибка сохранения лога {path}: {exc}"))
            return
        self._append_log(tr(f"[OK] Лог Live данных сохранён: {count} сэмплов → {path}"))
        self.progress_text_var.set(tr(f"Live лог сохранён: {count} сэмплов"))
        messagebox.showinfo(tr("Лог сохранён"), tr(f"Сохранено {count} сэмплов:\n{path}"))

    def _do_live_start(self) -> None:
        session = self._require_session()
        if session is None or self.busy:
            return
        try:
            interval = float(self.live_interval_var.get().replace(",", "."))
            if interval < 0.1:
                raise ValueError(tr("интервал меньше 0.1 с"))
        except ValueError:
            messagebox.showerror(tr("Неверный интервал"), tr("Интервал опроса должен быть числом не меньше 0.1 с."))
            return
        csv_path: Path | None = None
        if self.live_csv_var.get():
            text = self.live_csv_path_var.get().strip()
            if not text:
                self.logs_dir.mkdir(parents=True, exist_ok=True)
                text = str(self.logs_dir / f"live_{time.strftime('%Y%m%d-%H%M%S')}.csv")
                self.live_csv_path_var.set(text)
            csv_path = Path(text).expanduser()

        self._live_prev_raw = None
        self._live_samples = 0
        self._live_started = time.monotonic()
        self._live_last_error = ""
        self._live_ect_min = None
        self._live_ect_max = None
        self._live_log_samples.clear()
        for ch in LIVE_CHANNELS:
            self.live_tree.set(ch.key, "value", "—")
        self.live_ect_var.set("— °C")
        self.live_fan_var.set(tr("Вентилятор: — (ожидание кадра)"))
        self._fan_detector = FanDetector()
        self.live_changed_var.set("")
        self.live_status_var.set(tr("Запуск опроса 21 01…"))
        self.progress_text_var.set(tr("Live данные: опрос…"))
        self._append_log(
            tr(f"Live данные: запуск опроса 21 {LIVE_LOCAL_ID:02X} (только чтение), интервал {interval:.2f} с")
            + (f", CSV: {csv_path}" if csv_path is not None else "")
        )

        kwp_logger = logging.getLogger("mt35e.kwp")
        csv_file = None
        writer = None

        def work() -> dict[str, object]:
            nonlocal csv_file, writer
            old_kwp_level = kwp_logger.level
            kwp_logger.setLevel(logging.WARNING)
            samples = 0
            errors = 0
            consecutive = 0
            started = time.monotonic()
            try:
                if csv_path is not None:
                    csv_path.parent.mkdir(parents=True, exist_ok=True)
                    new_file = (not csv_path.exists()) or csv_path.stat().st_size == 0
                    csv_file = csv_path.open("a", newline="", encoding="utf-8")
                    writer = csv.writer(csv_file)
                    if new_file:
                        writer.writerow(LIVE_CSV_HEADER)
                while not self.cancel_event.is_set():
                    tick = time.monotonic()
                    wall = time.time()
                    try:
                        frame = read_live_frame(session.client, LIVE_LOCAL_ID)
                    except Exception as exc:  # noqa: BLE001
                        errors += 1
                        consecutive += 1
                        self.q.put(("live_error", str(exc)))
                        if consecutive >= 10:
                            self.q.put(("live_error", tr(f"остановлено после 10 ошибок подряд: {exc}")))
                            break
                    else:
                        consecutive = 0
                        samples += 1
                        elapsed = tick - started
                        if writer is not None and csv_file is not None:
                            writer.writerow(frame.csv_row(wall_time=wall, elapsed_s=elapsed))
                            csv_file.flush()
                        self.q.put(("live_sample", frame, wall, elapsed))
                    wait = interval - (time.monotonic() - tick)
                    # Sleep in small chunks so "Стоп" reacts immediately.
                    while wait > 0 and not self.cancel_event.is_set():
                        chunk = min(0.05, wait)
                        time.sleep(chunk)
                        wait -= chunk
            finally:
                kwp_logger.setLevel(old_kwp_level)
                if csv_file is not None:
                    try:
                        csv_file.close()
                    except Exception:
                        pass
                    csv_file = None
            return {
                "samples": samples,
                "errors": errors,
                "csv": str(csv_path) if csv_path is not None else "",
            }

        self._spawn("live", work)

    def _do_live_stop(self) -> None:
        if self.busy and self.busy_name == "live":
            self.cancel_event.set()
            self.live_status_var.set(tr("Остановка опроса…"))
            self.progress_text_var.set(tr("Live данные: остановка…"))
            self.btn_live_stop.configure(state="disabled")

    def _on_live_sample(self, frame, wall: float, elapsed: float) -> None:
        self._live_samples += 1
        self._live_log_samples.append((wall, elapsed, frame))
        for ch in LIVE_CHANNELS:
            self.live_tree.set(ch.key, "value", frame.formatted(ch.key))
        self.live_ect_var.set(f"{frame.formatted('ect')} °C")
        ect = frame.ect_c()
        if ect is not None:
            self._live_ect_min = ect if self._live_ect_min is None else min(self._live_ect_min, ect)
            self._live_ect_max = ect if self._live_ect_max is None else max(self._live_ect_max, ect)
        if self._fan_detector is None:
            self._fan_detector = FanDetector()
        fan_event = self._fan_detector.update(frame.raw, elapsed)
        self.live_fan_var.set(self._fan_detector.status_text())
        if fan_event is not None:
            self._append_log(
                tr(f"[OK] Вентилятор: {fan_event.describe()} (t={elapsed:.1f} с, "
                f"raw[{FAN_STATUS_OFFSET}]={frame.raw[FAN_STATUS_OFFSET]:02X}) — выполнено")
            )
        prev = self._live_prev_raw
        changed = changed_offsets(prev, frame.raw)
        if self._live_samples == 1:
            self.live_changed_var.set(tr("Первый кадр — изменения байтов появятся со второго кадра."))
        else:
            self.live_changed_var.set(format_changed_bytes(prev, frame.raw))
        self._live_prev_raw = frame.raw

        stamp = time.strftime("%H:%M:%S", time.localtime(wall)) + f".{int((wall % 1) * 1000):03d}"
        text = (
            tr(f"Кадр #{self._live_samples} · {stamp} · {frame.length} байт · изменено байт: {len(changed)}\n")
            + format_frame_hex(frame.raw)
        )
        self._set_text(self.live_raw_text, text)
        ect_range = ""
        if self._live_ect_min is not None and self._live_ect_max is not None:
            ect_range = tr(f" · ECT мин/макс: {self._live_ect_min:.0f}…{self._live_ect_max:.0f} °C")
        self.live_status_var.set(
            tr(f"Опрос 21 {LIVE_LOCAL_ID:02X} · сэмплов: {self._live_samples} · прошло: {elapsed:.1f} с · "
            f"интервал: {self.live_interval_var.get()} с{ect_range} · в буфере: {len(self._live_log_samples)}\n"
            "Только чтение; запись в ЭБУ не выполняется.")
        )

    def _on_live_error(self, message: str) -> None:
        if message == self._live_last_error:
            return
        self._live_last_error = message
        self.live_status_var.set(tr(f"Ошибка опроса: {message}"))
        self._append_log(tr(f"Live данные: ошибка опроса: {message}"))

    # ------------------------------------------------------------------
    # Flash read / verify
    # ------------------------------------------------------------------
    def _do_read(self) -> None:
        session = self._require_session()
        if session is None:
            return
        path = self.read_path_var.get().strip()
        if not path:
            self._browse_read_path()
            path = self.read_path_var.get().strip()
        if not path:
            return
        out = Path(path).expanduser()
        if out.exists():
            if not messagebox.askyesno(tr("Файл существует"), tr(f"Перезаписать {out}?")):
                return
        try:
            size = parse_size(self.read_size_var.get())
            addr_txt = self.read_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError as exc:
            messagebox.showerror(tr("Неверные параметры"), str(exc))
            return
        method = self.read_method_var.get()
        self.progress_var.set(0.0)
        self.progress_text_var.set(tr("Чтение FLASH…"))
        cancel = self.cancel_event
        progress = self._progress_cb(tr("Чтение FLASH"))

        def work() -> str:
            res = read_flash(
                session.client,
                size=size,
                base=address,
                method=method,  # type: ignore[arg-type]
                progress=progress,
                cancel=cancel.is_set,
            )
            img = FirmwareImage(data=res.data)
            img.write_atomic(out)
            lines = [
                tr(f"Прочитано {format_size(len(res.data))} за {res.elapsed_s:.1f} с"),
                tr(f"Метод: {res.method}, база: {res.base:#010x}"),
                f"SHA-256: {img.sha256}",
                tr(f"Сохранено: {out}"),
            ]
            for w in firmware_warnings(img):
                lines.append(f"WARNING: {w}")
            return "\n".join(lines)

        self._spawn("read", work, cancellable=True)

    def _do_verify(self) -> None:
        session = self._require_session()
        if session is None:
            return
        path = self.write_path_var.get().strip() or self.read_path_var.get().strip()
        if not path:
            messagebox.showwarning(tr("Не выбран файл"), tr("Укажите файл прошивки (в блоке записи) для сверки."))
            return
        try:
            img = load_firmware(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка файла"), str(exc))
            return
        try:
            addr_txt = self.read_addr_var.get().strip() or self.write_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError:
            address = None
        self.progress_var.set(0.0)
        self.progress_text_var.set(tr("Чтение для сверки…"))
        cancel = self.cancel_event
        progress = self._progress_cb(tr("Сверка"))

        def work() -> str:
            res = read_flash(
                session.client,
                size=img.size,
                base=address,
                method="auto",
                progress=progress,
                cancel=cancel.is_set,
            )
            read_img = FirmwareImage(data=res.data)
            diffs = img.compare(read_img)
            if not diffs and img.size == read_img.size:
                return (
                    tr(f"СВЕРКА ПРОЙДЕНА: {path}\n"
                    f"Прочитано {format_size(len(res.data))} (метод {res.method}, база {res.base:#010x}); "
                    f"содержимое совпадает побайтно.\nSHA-256: {img.sha256}")
                )
            total = sum(e - s for s, e, _a, _b in diffs)
            lines = [tr(f"СВЕРКА НЕ ПРОЙДЕНА: {len(diffs)} диапазон(ов), {total} байт различий")]
            if img.size != read_img.size:
                lines.append(tr(f"Размер файла {format_size(img.size)}, прочитано {format_size(read_img.size)}"))
            for start, end, va, vb in diffs[:10]:
                lines.append(tr(f"  {start:#08x}..{end - 1:#08x}: файл {va:#04x}, ЭБУ {vb:#04x}"))
            if len(diffs) > 10:
                lines.append(tr(f"  ... и ещё {len(diffs) - 10} диапазон(ов)"))
            return "\n".join(lines)

        self._spawn("verify", work, cancellable=True)

    # ------------------------------------------------------------------
    # Firmware mini editor (systems + fan thresholds, no raw hex)
    # ------------------------------------------------------------------
    @staticmethod
    def _editor_state_text(state: bool | None) -> str:
        if state is True:
            return tr("ВКЛ")
        if state is False:
            return tr("ВЫКЛ")
        return tr("СМЕШАННО")

    def _editor_set_badge(self, key: str, text: str, kind: str) -> None:
        dark = self._editor_dark
        colors = {
            "on": ("#22c55e" if dark else "#15803d", "#ffffff"),
            "off": ("#6b7280" if dark else "#9ca3af", "#ffffff"),
            "mixed": ("#b45309", "#ffffff"),
            "na": ("#4b5563", "#e5e7eb"),
        }
        bg, fg = colors.get(kind, colors["na"])
        badge = self.editor_badges.get(key)
        if badge is not None:
            badge.configure(text=text, bg=bg, fg=fg)

    def _editor_update_profile_states(self) -> None:
        if not hasattr(self, "btn_editor_profile_save"):
            return
        enabled = self.editor is not None
        has_profiles = bool(self._fan_profiles)
        self.btn_editor_profile_save.configure(state="normal" if enabled else "disabled")
        list_state = "normal" if (enabled and has_profiles) else "disabled"
        self.btn_editor_profile_load.configure(state=list_state)
        self.btn_editor_profile_delete.configure(state=list_state)
        self.editor_profiles_combo.configure(
            state="readonly" if (enabled and has_profiles) else "disabled"
        )

    def _editor_refresh_profiles(self, select: str | None = None) -> None:
        if not hasattr(self, "editor_profiles_combo"):
            return
        try:
            profiles = load_fan_profiles(self.fan_profiles_path)
        except ValueError as exc:
            profiles = []
            self._append_log(tr(f"Редактор: профили вентилятора не загружены — {exc}"))
        self._fan_profiles = profiles
        names = [p.name for p in profiles]
        self.editor_profiles_combo.configure(values=names)
        current = (select or self.editor_profile_var.get() or "").strip()
        if current in names:
            self.editor_profile_var.set(current)
        elif names:
            self.editor_profile_var.set(names[0])
        else:
            self.editor_profile_var.set("")
        self._editor_update_profile_states()

    def _editor_set_controls_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.btn_editor_save.configure(state=state)
        self.btn_editor_fan_preset.configure(state=state)
        self.btn_editor_fan_stock.configure(state=state)
        self.btn_editor_fan_apply.configure(state=state)
        self._editor_update_profile_states()
        for spin in self._editor_spinboxes:
            spin.configure(state=state)
        for key in ("egr", "e2"):
            sw = self.editor_switches.get(key)
            if sw is not None:
                if enabled:
                    sw.set_state(getattr(sw, "_on", False), interactive=True)
                else:
                    sw.set_state(False, interactive=False)

    def _editor_refresh_all(self) -> None:
        ed = self.editor
        if ed is None:
            self.editor_file_var.set(tr("Файл не открыт"))
            self.editor_meta_var.set(
                tr("Нажмите «Открыть файл прошивки…» — редактор покажет системы и пороги вентилятора.")
            )
            self.editor_status_var.set(tr("Готово"))
            self.editor_fan_profile_var.set(tr("Профиль: —"))
            for key in ("egr", "e2", "twinport", "evap"):
                self.editor_sys_detail_vars[key].set("")
                self.editor_badges[key].configure(text="—" if key in ("egr", "e2") else tr("Н/Д"))
                if key in ("egr", "e2"):
                    self._editor_set_badge(key, "—", "na")
                    self.editor_switches[key].set_state(False, interactive=False)
                else:
                    self._editor_set_badge(key, tr("Н/Д"), "na")
            self.editor_sys_detail_vars["twinport"].set(
                tr("Для x0900001 не подтверждено — не изменяется.")
            )
            self.editor_sys_detail_vars["evap"].set(
                tr("Для x0900001 не подтверждено — не изменяется.")
            )
            for on_var, off_var in self.editor_fan_vars:
                on_var.set("")
                off_var.set("")
            self._editor_set_controls_enabled(False)
            self.btn_editor_reset.configure(state="disabled")
            return

        self._editor_set_controls_enabled(True)
        path_txt = Path(ed.path).name if ed.path else "—"
        self.editor_file_var.set(tr(f"Файл: {path_txt}"))
        kind = tr("стоковый образ SPS") if ed.is_stock else tr("модифицированный образ")
        meta = (
            tr(f"{len(ed.data)} Б · sum16 {ed.sum16:04X} · внутр. КС OK · "
            f"SHA-256 {ed.sha256[:16]}… · {kind}")
        )
        if ed.checksum_fixed_on_load:
            meta += tr(" · внутр. КС пересчитана в памяти")
        if ed.unverified_revision:
            meta += tr(" · ВНИМАНИЕ: ревизия не подтверждена (смещения x0900001)")
        if ed.has_unsaved_changes:
            meta += tr(" · есть несохранённые изменения")
        self.editor_meta_var.set(meta)
        if ed.has_unsaved_changes:
            self.editor_status_var.set(tr("● Есть несохранённые изменения — нажмите «Сохранить как…»"))
        elif ed.checksum_fixed_on_load:
            self.editor_status_var.set(tr("● Внутренняя КС исправлена в памяти — сохраните файл"))
        else:
            self.editor_status_var.set(tr("✓ Изменений нет"))

        for key, detect in (("egr", ed.egr_state), ("e2", ed.e2_state)):
            state = detect()
            if state.enabled is True:
                self.editor_switches[key].set_state(True, interactive=True)
                self._editor_set_badge(key, tr("ВКЛ"), "on")
            elif state.enabled is False:
                self.editor_switches[key].set_state(False, interactive=True)
                self._editor_set_badge(key, tr("ВЫКЛ"), "off")
            else:
                self.editor_switches[key].set_state(False, interactive=True)
                self._editor_set_badge(key, tr("СМЕШАННО"), "mixed")
            self.editor_sys_detail_vars[key].set(state.detail)
        self._editor_set_badge("twinport", tr("Н/Д"), "na")
        self.editor_sys_detail_vars["twinport"].set(
            tr("Для x0900001 не подтверждено — не изменяется.")
        )
        self._editor_set_badge("evap", tr("Н/Д"), "na")
        self.editor_sys_detail_vars["evap"].set(
            tr("Для x0900001 не подтверждено — не изменяется.")
        )

        self.editor_fan_profile_var.set(tr(f"Профиль: {ed.fan_profile()}"))
        stages = ed.fan_stages()
        for i, (on_var, off_var) in enumerate(self.editor_fan_vars):
            on_var.set(str(stages[i].on_c))
            off_var.set(str(stages[i].off_c))
        self.btn_editor_reset.configure(state="normal" if ed.has_unsaved_changes else "disabled")

    def _editor_open(self) -> None:
        path = filedialog.askopenfilename(
            title=tr("Открыть файл прошивки для редактирования"),
            filetypes=[(tr("Образы MT35E"), "*.bin *.hex *.bin1"), (tr("Все файлы"), "*.*")],
        )
        if not path:
            return
        try:
            data = load_image_bytes(path)
            try:
                editor = FirmwareEditor(data, path=path)
            except UnconfirmedRevisionError as exc:
                if not messagebox.askyesno(
                    tr("Ревизия ПО не подтверждена"),
                    tr("Образ не опознан как подтверждённая ревизия x0900001 "
                    "(Z16XEP / D06001 / 12249823 JY / FHWC).\n\n"
                    "Редактор применит те же смещения (EGR, E2, вентилятор, поле КС 0x70000), "
                    "но для другой ревизии ПО они могут отличаться.\n\n"
                    "Всё равно открыть образ для редактирования на свой риск?"),
                ):
                    self._append_log(tr(f"Редактор: открытие {path} отменено (ревизия не подтверждена)"))
                    return
                editor = FirmwareEditor(data, path=path, allow_unknown_revision=True)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка открытия образа"), str(exc))
            self._append_log(tr(f"Редактор: не удалось открыть {path}: {exc}"))
            return
        self.editor = editor
        self._editor_refresh_all()
        self.notebook.select(self.tab_editor)
        note = tr("; внутренняя КС пересчитана в памяти") if editor.checksum_fixed_on_load else ""
        warn = tr("; ВНИМАНИЕ: ревизия не подтверждена, смещения x0900001") if editor.unverified_revision else ""
        self._append_log(
            tr(f"[OK] Редактор: открыт образ {path}: {len(editor.data)} Б, sum16 {editor.sum16:04X}, "
            f"EGR {self._editor_state_text(editor.egr_state().enabled)}, "
            f"E2 {self._editor_state_text(editor.e2_state().enabled)}, вентилятор: {editor.fan_profile()}"
            f"{note}{warn} — выполнено")
        )

    def _editor_toggle_system(self, key: str, enabled: bool) -> None:
        ed = self.editor
        if ed is None:
            return
        if key == "egr":
            ed.set_egr(enabled)
            label = f"EGR → {tr('ВКЛ') if enabled else tr('ВЫКЛ')}"
        elif key == "e2":
            ed.set_e2(enabled)
            label = f"E2 → {tr('ВКЛ') if enabled else tr('ВЫКЛ')}"
        else:
            return
        self._editor_refresh_all()
        self._append_log(tr(f"[OK] Редактор: {label}; сохраните файл кнопкой «Сохранить как…» — выполнено"))

    def _editor_reset(self) -> None:
        ed = self.editor
        if ed is None:
            return
        ed.reset_changes()
        self._editor_refresh_all()
        self._append_log(tr("[OK] Редактор: изменения отменены — выполнено"))

    def _editor_apply_preset(self) -> None:
        ed = self.editor
        if ed is None:
            return
        ed.set_fan_preset()
        self._editor_refresh_all()
        self._append_log(
            tr("[OK] Редактор: включён профиль вентилятора 108/105 → 112/109 → 114/111 — выполнено")
        )

    def _editor_apply_stock_fan(self) -> None:
        ed = self.editor
        if ed is None:
            return
        ed.set_fan_stock()
        self._editor_refresh_all()
        self._append_log(tr("[OK] Редактор: возвращены стоковые пороги вентилятора — выполнено"))

    def _editor_apply_custom_fan(self) -> None:
        ed = self.editor
        if ed is None:
            return
        stages: list[tuple[int, int]] = []
        try:
            for i, (on_var, off_var) in enumerate(self.editor_fan_vars):
                on_c = int(on_var.get().strip())
                off_c = int(off_var.get().strip())
                stages.append((on_c, off_c))
            ed.set_fan_custom(stages)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Неверные пороги вентилятора"), str(exc))
            self._append_log(tr(f"Редактор: пороги вентилятора не применены — {exc}"))
            return
        self._editor_refresh_all()
        values = ", ".join(tr(f"С{s.stage} {s.on_c}/{s.off_c}") for s in ed.fan_stages())
        self._append_log(tr(f"[OK] Редактор: свои пороги вентилятора применены ({values} °C) — выполнено"))

    def _editor_selected_profile(self) -> FanProfile | None:
        name = self.editor_profile_var.get().strip()
        for profile in self._fan_profiles:
            if profile.name == name:
                return profile
        return None

    def _editor_load_profile(self) -> None:
        ed = self.editor
        if ed is None:
            return
        profile = self._editor_selected_profile()
        if profile is None:
            messagebox.showwarning(
                tr("Профиль не выбран"), tr("Выберите профиль в списке «Мои профили».")
            )
            return
        try:
            ed.set_fan_custom(profile.stages)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка профиля вентилятора"), str(exc))
            self._append_log(tr(f"Редактор: профиль «{profile.name}» не загружен — {exc}"))
            return
        self._editor_refresh_all()
        self._append_log(
            tr(f"[OK] Редактор: загружен профиль вентилятора «{profile.name}» "
            f"({profile.stages_text()} °C) — выполнено")
        )

    def _editor_save_profile(self) -> None:
        ed = self.editor
        if ed is None:
            return
        stages: list[tuple[int, int]] = []
        try:
            for on_var, off_var in self.editor_fan_vars:
                stages.append((int(on_var.get().strip()), int(off_var.get().strip())))
            stages = list(validate_fan_stages(stages))
        except ValueError as exc:
            messagebox.showerror(tr("Неверные пороги вентилятора"), str(exc))
            return
        initial = self.editor_profile_var.get().strip() or tr("Термостат 92 °C")
        name = simpledialog.askstring(
            tr("Сохранить профиль вентилятора"),
            tr("Название профиля (например, «Термостат 92 °C»):"),
            initialvalue=initial,
            parent=self.root,
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            messagebox.showwarning(
                tr("Название профиля"), tr("Название профиля не может быть пустым.")
            )
            return
        try:
            profile = save_fan_profile(name, stages, self.fan_profiles_path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка сохранения профиля"), str(exc))
            self._append_log(tr(f"Редактор: профиль вентилятора не сохранён — {exc}"))
            return
        self._editor_refresh_profiles(select=profile.name)
        self._append_log(
            tr(f"[OK] Редактор: профиль вентилятора «{profile.name}» "
            f"({profile.stages_text()} °C) сохранён в {self.fan_profiles_path} — выполнено")
        )

    def _editor_delete_profile(self) -> None:
        profile = self._editor_selected_profile()
        if profile is None:
            return
        if not messagebox.askyesno(
            tr("Удалить профиль?"),
            tr(f"Удалить профиль «{profile.name}» из {self.fan_profiles_path}?"),
        ):
            return
        try:
            removed = delete_fan_profile(profile.name, self.fan_profiles_path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка удаления профиля"), str(exc))
            self._append_log(tr(f"Редактор: профиль вентилятора не удалён — {exc}"))
            return
        self._editor_refresh_profiles()
        suffix = "" if removed else tr(" (не найден в файле)")
        self._append_log(
            tr(f"[OK] Редактор: профиль вентилятора «{profile.name}» удалён{suffix} — выполнено")
        )

    def _editor_save_as(self) -> None:
        ed = self.editor
        if ed is None:
            return
        base_path = Path(ed.path) if ed.path else Path.cwd() / "firmware.bin"
        default = default_edited_path(base_path)
        path = filedialog.asksaveasfilename(
            title=tr("Сохранить отредактированный образ"),
            defaultextension=".bin",
            initialdir=str(default.parent),
            initialfile=default.name,
            filetypes=[(tr("Бинарный образ MT35E"), "*.bin"), (tr("Все файлы"), "*.*")],
        )
        if not path:
            return
        target = Path(path).expanduser()
        if target.suffix.lower() != ".bin":
            target = target.with_suffix(".bin")
        if ed.path and target.resolve() == Path(ed.path).expanduser().resolve():
            if not messagebox.askyesno(
                tr("Перезаписать исходный файл?"),
                tr(f"Файл {target} — исходный открытый образ. Перезаписать его?"),
            ):
                return
        try:
            saved = ed.save_as(target)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка сохранения"), str(exc))
            self._append_log(tr(f"Редактор: ошибка сохранения — {exc}"))
            return
        try:
            report = inspect_image_file(saved)
            self.image_path_var.set(str(saved))
            self._set_text(self.image_text, "\n".join(report.lines()))
            self._set_image_report(str(saved), report)
        except Exception:  # noqa: BLE001
            pass
        self._editor_refresh_all()
        report_note = (
            tr(f"; отчёт об изменениях: {ed.changes_report_path}")
            if ed.changes_report_path is not None
            else ""
        )
        self._append_log(
            tr(f"[OK] Редактор: сохранено {saved}; sum16 {ed.sum16:04X}; внутр. КС OK{report_note}; "
            "файл подставлен в мастер прошивки — выполнено")
        )

    # ------------------------------------------------------------------
    # Flash write
    # ------------------------------------------------------------------
    def _do_write(self) -> None:
        session = self._require_session()
        if session is None:
            return
        path = self.write_path_var.get().strip()
        if not path:
            self._browse_write_path()
            path = self.write_path_var.get().strip()
        if not path:
            return
        try:
            img = load_firmware(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Ошибка файла"), str(exc))
            return
        real = self.mode_var.get() == "real"
        backup = self.write_backup_var.get().strip()
        if real:
            if not self.write_risk_var.get():
                messagebox.showwarning(tr("Подтвердите риск"), tr("Отметьте «Понимаю риск и сделал бэкап»."))
                return
            if not backup:
                messagebox.showwarning(tr("Нужна резервная копия"), tr("Укажите файл для резервной копии FLASH."))
                return
            if img.size != MT35E_FLASH_SIZE:
                if not messagebox.askyesno(
                    tr("Нестандартный размер"),
                    tr(f"Размер прошивки {format_size(img.size)} не равен 512 КиБ.\nПродолжить на свой риск?"),
                ):
                    return
        try:
            addr_txt = self.write_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError as exc:
            messagebox.showerror(tr("Неверный адрес"), str(exc))
            return
        warns = firmware_warnings(img)
        pre = [s.strip() for s in self.write_pre_var.get().split(";") if s.strip()]
        plan = (
            tr(f"Файл: {path}\nРазмер: {format_size(img.size)}\nSHA-256: {img.sha256}\n"
            f"Метод: {self.write_method_var.get()}\nАдрес: ")
            + (f"{address:#010x}" if address is not None else tr("из резервной копии"))
            + tr(f"\nРезервная копия: {backup or '—'}\n"
            f"Проверка после записи: {tr('да') if self.write_verify_var.get() else tr('НЕТ')}")
        )
        if warns:
            plan += tr("\n\nПредупреждения:\n") + "\n".join("• " + w for w in warns)
        if real:
            plan += (
                tr("\n\n!!! ВНИМАНИЕ !!!\n"
                "Запись идёт по неподтверждённой для MT35E 2.1 последовательности стандартных сервисов KWP2000.\n"
                "Реальный ЭБУ может стереться и не записаться. Сначала программа прочитает резервную копию;\n"
                "если чтение не удастся, запись будет отменена.\n\nПродолжить?")
            )
        if not messagebox.askyesno(tr("Подтверждение записи") if not real else tr("ЭКСПЕРИМЕНТАЛЬНАЯ ЗАПИСЬ"), plan, icon="warning"):
            return

        self._force_write_ecu = False
        self._start_write_worker(session, img, path, address, backup, real, pre)

    def _start_write_worker(
        self,
        session: EcuSession,
        img: FirmwareImage,
        path: str,
        address: int | None,
        backup: str,
        real: bool,
        pre: list[str],
    ) -> None:
        method = self.write_method_var.get()
        do_verify = bool(self.write_verify_var.get())
        force_ecu = self._force_write_ecu
        self.progress_var.set(0.0)
        self.progress_text_var.set(tr("Запись FLASH…"))
        progress = self._progress_cb(tr("Запись FLASH"))

        def work() -> str:
            lines: list[str] = []
            ident = identify_ecu(session.client, ids=(0x80, 0x81, 0x82, 0x87, 0x88, 0x89, 0x90))
            if ident.values:
                lines.append(
                    tr("Идентификация: ") + "; ".join(f"{i:02X}={decode_ident_value(v)}" for i, v in sorted(ident.values.items()))
                )
            if real and not ident.looks_like_mt35e and not force_ecu:
                self.q.put(("ask_force", None))
                raise RuntimeError(_NEED_FORCE_MSG)
            if real:
                mv, warn = check_battery(session.device)
                if mv and mv < 10_500:
                    raise FlashError(tr(f"напряжение {mv / 1000:.2f} В ниже 10.5 В — запись отменена"))
                if warn:
                    lines.append(f"WARNING: {warn}")

            base = address
            if backup:
                bp = Path(backup).expanduser()
                bp.parent.mkdir(parents=True, exist_ok=True)
                if bp.exists():
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    old = bp.read_bytes()
                    bp.with_name(f"{bp.name}.{stamp}.bak").write_bytes(old)
                self.q.put(("progress_reset", tr("Резервная копия…")))
                bprog = self._progress_cb(tr("Резервная копия"))
                bres = read_flash(session.client, size=MT35E_FLASH_SIZE, method="auto", progress=bprog)
                bimg = FirmwareImage(data=bres.data)
                bimg.write_atomic(bp)
                lines.append(
                    tr(f"Резервная копия: {bp} ({format_size(len(bres.data))}, база {bres.base:#010x}, метод {bres.method})")
                )
                if base is None:
                    base = bres.base
            if base is None:
                if real:
                    raise FlashError(tr("адрес записи неизвестен: укажите его вручную (поле «Адрес»)"))
                base = 0x80000000

            self.q.put(("progress_reset", tr("Запись FLASH…")))
            if method == "download":
                write_flash_download(
                    session.client,
                    base,
                    img.data,
                    pre_steps=pre,
                    progress=progress,
                    block_timeout_ms=5000,
                )
            else:
                write_flash_wma(
                    session.client,
                    base,
                    img.data,
                    pre_steps=pre,
                    progress=progress,
                    block_timeout_ms=5000,
                )
            lines.append(tr(f"Запись завершена: метод {method}, адрес {base:#010x}"))

            if not do_verify:
                lines.append(tr("Проверка после записи отключена."))
                return "\n".join(lines)
            self.q.put(("progress_reset", tr("Проверка…")))
            vprog = self._progress_cb(tr("Проверка"))
            vres = read_flash(session.client, size=img.size, base=base, method="auto", progress=vprog)
            read_img = FirmwareImage(data=vres.data)
            diffs = img.compare(read_img)
            if not diffs and img.size == read_img.size:
                lines.append(tr("ПРОВЕРКА ПРОЙДЕНА: записанное совпадает с файлом побайтно."))
            else:
                total = sum(e - s for s, e, _a, _b in diffs)
                lines.append(tr(f"ПРОВЕРКА НЕ ПРОЙДЕНА: {len(diffs)} диапазон(ов), {total} байт различий"))
                for start, end, va, vb in diffs[:10]:
                    lines.append(tr(f"  {start:#08x}..{end - 1:#08x}: файл {va:#04x}, ЭБУ {vb:#04x}"))
            return "\n".join(lines)

        self._spawn("write", work)

    def _on_ask_force(self) -> None:
        # The worker has finished with an error-like condition; ask the user.
        if messagebox.askyesno(
            tr("ЭБУ не опознан"),
            tr("ЭБУ не опознан как MT35E/Delphi по идентификаторам 1A 80/81/82/90.\n"
            "Всё равно продолжить экспериментальную запись на свой риск?"),
            icon="warning",
        ):
            self._force_write_ecu = True
            session = self.session
            path = self.write_path_var.get().strip()
            if session is None or not path:
                return
            try:
                img = load_firmware(path)
                address = int(self.write_addr_var.get().strip(), 0) if self.write_addr_var.get().strip() else None
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror(tr("Ошибка"), str(exc))
                return
            # The previous worker is about to report _NeedForce as a task error;
            # wait briefly so busy is cleared before restarting.
            self.root.after(250, lambda: self._restart_write_after_force(session, img, path, address))

    def _restart_write_after_force(
        self, session: EcuSession, img: FirmwareImage, path: str, address: int | None
    ) -> None:
        if self.busy:
            self.root.after(200, lambda: self._restart_write_after_force(session, img, path, address))
            return
        pre = [s.strip() for s in self.write_pre_var.get().split(";") if s.strip()]
        self._start_write_worker(
            session,
            img,
            path,
            address,
            self.write_backup_var.get().strip(),
            True,
            pre,
        )

    # ------------------------------------------------------------------
    # Task completion
    # ------------------------------------------------------------------
    def _on_task_ok(self, name: str, result: object) -> None:
        if name == "connect":
            self.session = result  # type: ignore[assignment]
            s = self.session
            assert s is not None
            self.ecu_progress.stop()
            summary = s.device.summary()
            mv, warn = check_battery(s.device)
            self.voltage_var.set(tr(f"Питание: {mv / 1000.0:.2f} В") if mv else tr("Питание: —"))
            self.conn_status_var.set(
                tr(f"Подключено: {summary}") + (tr("  [СИМУЛЯТОР]") if s.simulated else f"  ({s.port_name})")
            )
            self.ecu_status_var.set(tr("ЭБУ: K-line инициализирован"))
            if warn:
                self._append_log(f"WARNING: {warn}")
                self.conn_status_var.set(self.conn_status_var.get() + f"  |  {warn}")
            self._append_log(
                tr(f"K-line ISO 14230 запущен. Key bytes: {format_hex(s.client.last_key_bytes or b'') or '—'}")
            )
            self._append_log(
                tr("Сессия удерживается автоматически (TesterPresent 3E в простое); "
                "если ЭБУ всё же сбросил связь по S2, безопасный запрос сам переоткроет её (81).")
            )
            self.progress_text_var.set(tr("Подключено"))
            self.live_status_var.set(tr("Подключено; нажмите «Запустить Live данные» (21 01, только чтение)."))
            self._preflight_report = None
            self._preflight_image_path = ""
            self.prog_preflight_var.set(tr("Подключено — выполните «Проверить готовность» (только чтение)."))
            self.busy = False
            self.busy_name = ""
            self._update_actions()
        elif name == "ident":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self._on_ident_result(str(result))
        elif name.startswith("dtc_"):
            self.ecu_progress.stop()
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self._append_ecu("\n" + str(result))
        elif name == "unlock":
            self.ecu_progress.stop()
            self.busy = False
            self.busy_name = ""
            key_hex = format_hex(result) if isinstance(result, (bytes, bytearray)) else str(result)  # type: ignore[arg-type]
            tail = "" if self._unlock_reset_requested else tr(" (сброс 11 01 отключён пользователем)")
            self.progress_text_var.set(tr("SecurityAccess подтверждён"))
            self._update_actions()
            self._append_text(
                self.unlock_text,
                tr(f"[OK] Проверка SecurityAccess завершена успешно: ключ {key_hex} принят{tail}."),
            )
            self._append_log(tr(f"unlock: SecurityAccess подтверждён, ключ {key_hex}{tail}."))
        elif name == "read_shopcode":
            self.ecu_progress.stop()
            self.busy = False
            self.busy_name = ""
            info = result
            shopcode = getattr(info, "shopcode", None)
            if shopcode:
                self._apply_ecu_shopcode(shopcode)
                vin = getattr(info, "vin", None)
                if vin and not self.prog_vin_var.get().strip():
                    self.prog_vin_var.set(vin)
                pdate = getattr(info, "programming_date", None)
                extra = tr(f"; дата программирования: {pdate}") if pdate else ""
                self.progress_text_var.set(tr(f"Shopcode из ЭБУ: {shopcode}{extra}"))
            else:
                messagebox.showwarning(
                    tr("Shopcode не найден"),
                    tr("В ответе 1A 80 не найден shopcode (10 ASCII по смещению 17..26)."),
                )
                self._append_log(tr("Shopcode из ЭБУ: не найден в ответе 1A 80."))
            self._update_actions()
        elif name == "preflight":
            self.ecu_progress.stop()
            self.busy = False
            self.busy_name = ""
            rep = result if isinstance(result, PreflightReport) else None
            if rep is not None:
                self._preflight_report = rep
                self._preflight_image_path = self._preflight_pending_path or self.image_path_var.get().strip()
                self._set_text(self.preflight_text, "\n".join(rep.lines))
                if rep.vin and not self.prog_vin_var.get().strip():
                    self.prog_vin_var.set(rep.vin)
                if rep.shopcode:
                    if (
                        self._recovery_backup is not None
                        and rep.shopcode == self._recovery_backup.shopcode
                    ):
                        self.prog_shopcode_var.set(rep.shopcode)
                    else:
                        self._apply_ecu_shopcode(rep.shopcode)
                if rep.ok:
                    details: list[str] = []
                    if rep.voltage_mv:
                        details.append(tr(f"{rep.voltage_mv / 1000:.2f} В"))
                    if rep.vin:
                        details.append(f"VIN {rep.vin}")
                    if rep.ecu_is_mt35e:
                        details.append(tr("ЭБУ MT35E"))
                    if rep.shopcode:
                        details.append(f"shopcode {rep.shopcode}")
                    tail = (": " + " · ".join(details)) if details else ""
                    self.prog_preflight_var.set(tr("✓ Проверка пройдена") + tail)
                else:
                    self.prog_preflight_var.set(
                        tr("✗ Проверка не пройдена — подробности на вкладке «Проверки».")
                    )
                self.progress_text_var.set(
                    tr("Pre-flight пройден (образ/питание/ЭБУ)") if rep.ok else tr("Pre-flight: есть замечания — см. вкладку")
                )
                self._append_log(
                    f"Pre-flight: {tr('безопасные проверки пройдены') if rep.ok else tr('не всё готово (см. вкладку «Прошивка MT35E»)')}."
                )
            self._update_actions()
        elif name == "mt35e_read":
            self.busy = False
            self.busy_name = ""
            self.progress_var.set(100.0)
            self.progress_text_var.set(tr("Чтение MT35E завершено"))
            self._update_actions()
            saved, report, matches = result  # type: ignore[misc]
            saved_path = Path(saved)
            self.mt35e_read_progress.set(100.0)
            self.mt35e_read_status_var.set(
                tr(f"Готово: {saved_path.name} — {format_size(report.size)}, SHA-256 {report.sha256[:16]}…")
            )
            match_txt = (
                tr("✓ совпадает со стоковым образом SPS")
                if report.is_stock
                else tr("✗ отличается от стокового образа SPS")
            )
            lines = [tr(f"[OK] Прочитано: {saved_path} — {format_size(report.size)}"), ""]
            lines.extend(report.lines())
            lines.append(tr(f"Сверка SHA-256 (сток): {match_txt}"))
            if matches:
                names = ", ".join(Path(m).name for m in matches)
                lines.append(tr(f"Совпадение с локальными образами: {names}"))
            else:
                lines.append(tr("Совпадение с локальными образами: не найдено"))
            text = "\n".join(lines)
            self._set_text(self.mt35e_read_text, text)
            self._append_log(
                tr(f"[OK] Чтение MT35E: {saved_path} — {format_size(report.size)}, "
                f"SHA-256 {report.sha256[:16]}…, {match_txt} — выполнено")
            )
            if not report.is_prog_size:
                messagebox.showwarning(
                    tr("Чтение MT35E: неожиданный размер"),
                    tr(f"Прочитано {report.size} байт вместо {MT35E_PROG_SIZE}."),
                )
        elif name in ("read", "verify"):
            self.busy = False
            self.busy_name = ""
            self.progress_var.set(100.0)
            self.progress_text_var.set(tr("Готово"))
            self._update_actions()
            self._append_log(str(result))
            title = tr("Чтение завершено") if name == "read" else tr("Сверка завершена")
            ok = True if name == "read" else str(result).startswith(tr("СВЕРКА ПРОЙДЕНА"))
            (messagebox.showinfo if ok else messagebox.showwarning)(title, str(result))
        elif name == "program":
            self.busy = False
            self.busy_name = ""
            res = result if isinstance(result, MT35EProgrammingResult) else None
            self.prog_progress_pct.set(100.0)
            if res is None:
                self._set_text(self.prog_result_text, str(result))
                self._update_actions()
                return
            self.prog_progress_var.set(tr(f"100.0% · завершено за {res.elapsed_s:.1f} с"))
            summary = (
                tr(f"[OK] Прошивка MT35E завершена: {res.bytes_written} байт ({res.blocks} блоков), "
                f"КС {res.checksum:04X} (ЭБУ подтвердил {res.ecu_checksum:04X}), "
                f"время {res.elapsed_s:.1f} с, VIN {res.vin}, shopcode {res.shopcode}, дата {res.prog_date}")
            )
            self._last_program_result = res
            self._postcheck_result = None
            if self._recovery_backup is not None:
                self._append_log(
                    tr("[OK] Прошивка в режиме восстановления завершена "
                    f"(бэкап {self._recovery_backup.backup_path.name}) — выполнено")
                )
                self._clear_recovery_mode()
            if self.mode_var.get() == "real":
                post = (
                    tr("Дальше: нажмите «Проверить после записи (1A 80/90 + DTC)» — блок должен "
                    "выйти на связь в штатном режиме, VIN/Shopcode/дата — совпасть, DTC — быть пустым. "
                    "Затем выключите зажигание на 30–60 с, включите, проверьте DTC "
                    "(не должно быть P0400/P1405/P0136/P0141/P0420) и снимите Live-лог "
                    "(ECT, raw[19], байт 58).")
                )
            else:
                post = (
                    tr("Симулятор: реальный ЭБУ не изменялся. Можно нажать «Проверить после записи "
                    "(1A 80/90 + DTC)» для проверки сценария пост-проверки.")
                )
            self._set_text(self.prog_result_text, summary + "\n\n" + post)
            self._append_text(self.prog_steps_text, summary)
            self._append_log(summary)
            self.progress_var.set(100.0)
            self.progress_text_var.set(tr("Прошивка MT35E завершена"))
            self._preflight_report = None
            self._preflight_image_path = ""
            self.prog_preflight_var.set(
                tr("Прошивка выполнена — для повторной записи выполните проверку готовности заново.")
            )
            self.prog_check_vars["risk"].set(False)
            self.skip_backup_var.set(False)
            self._refresh_skip_backup_note()
            self._update_actions()
            self._scroll_wizard_to_bottom()
            op_log = self._op_log_path
            self._close_program_log()
            messagebox.showinfo(
                tr("Прошивка MT35E завершена"),
                summary + "\n\n" + post + (tr(f"\n\nЛог операции: {op_log}") if op_log else ""),
            )
            return
        elif name == "postcheck":
            self.busy = False
            self.busy_name = ""
            rep = result if isinstance(result, PostProgramCheckResult) else None
            self._update_actions()
            if rep is None:
                self._append_log(tr(f"Пост-проверка: неожиданный результат: {result!r}"))
                return
            self._postcheck_result = rep
            report = rep.report()
            self._append_text(
                self.prog_result_text,
                tr("\n\nПост-проверка после прошивки (1A 80/90 + DTC):\n") + report,
            )
            self._append_text(
                self.prog_steps_text,
                "\n" + "\n".join("  " + line for line in rep.lines()),
            )
            if rep.ok:
                self._append_log(
                    tr("[OK] Пост-проверка после прошивки: пройдена — ЭБУ на связи, "
                    "VIN/Shopcode/дата совпадают, DTC нет — выполнено")
                )
                self.progress_text_var.set(tr("Пост-проверка пройдена"))
                self._scroll_wizard_to_bottom()
                messagebox.showinfo(tr("Пост-проверка пройдена"), report)
            else:
                self._append_log(
                    tr("WARNING: Пост-проверка после прошивки требует внимания: ")
                    + " | ".join(rep.lines())
                )
                self.progress_text_var.set(tr("Пост-проверка: есть замечания"))
                self._scroll_wizard_to_bottom()
                messagebox.showwarning(tr("Пост-проверка: есть замечания"), report)
            return
        elif name == "write":
            self.busy = False
            self.busy_name = ""
            self.progress_var.set(100.0)
            self.progress_text_var.set(tr("Готово"))
            self._update_actions()
            text = str(result)
            self._append_log(text)
            self.progress_text_var.set(tr("Запись завершена — см. журнал"))
            if tr("ПРОВЕРКА НЕ ПРОЙДЕНА") in text:
                messagebox.showwarning(tr("Запись: проверка не пройдена"), text)
            else:
                messagebox.showinfo(tr("Запись завершена"), text)
        elif name == "raw":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            if result is not None:
                self._append_log(tr(f"Ответ: {format_hex(result)}"))  # type: ignore[arg-type]
        elif name == "tp":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self._append_log(f"TesterPresent -> {result}")
        elif name == "live":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            info = result if isinstance(result, dict) else {}
            samples = int(info.get("samples", 0) or 0)
            errors = int(info.get("errors", 0) or 0)
            csv_str = str(info.get("csv", "") or "")
            self.live_status_var.set(tr(f"Остановлено · сэмплов: {samples} · ошибок: {errors}"))
            self.progress_text_var.set(tr(f"Live данные: остановлено ({samples} сэмплов)"))
            extra = f", CSV: {csv_str}" if csv_str else ""
            self._append_log(tr(f"[OK] Live данные: {samples} сэмплов, ошибок: {errors}{extra} — выполнено"))
        else:
            self.busy = False
            self.busy_name = ""
            self._update_actions()

    def _on_task_error(self, name: str, message: str) -> None:
        if name == "connect":
            self._on_connect_failed(message)
            return
        if name == "write" and message == _NEED_FORCE_MSG:
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            return
        if name == "program":
            self.busy = False
            self.busy_name = ""
            self.prog_progress_var.set(tr("Ошибка — запись не завершена"))
            self._set_text(self.prog_result_text, tr(f"[ОШИБКА] {message}"))
            self._append_text(self.prog_steps_text, tr(f"[ОШИБКА] {message}"))
            self._append_log(tr(f"ОШИБКА (program): {message}"))
            self._preflight_report = None
            self._preflight_image_path = ""
            self.prog_preflight_var.set(
                tr("Ошибка прошивки — проверьте ЭБУ/питание и выполните проверку готовности заново.")
            )
            self.prog_check_vars["risk"].set(False)
            self.progress_text_var.set(tr("Ошибка прошивки MT35E — подробности в журнале"))
            self._update_actions()
            self._scroll_wizard_to_bottom()
            self._close_program_log()
            messagebox.showerror(tr("Ошибка прошивки MT35E"), message)
            return
        if name == "live":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self.live_status_var.set(tr(f"Ошибка Live данных: {message}"))
            self.progress_text_var.set(tr("Live данные: ошибка"))
            self._append_log(tr(f"ОШИБКА (live): {message}"))
            messagebox.showerror(tr("Ошибка Live данных"), message)
            return
        if name == "mt35e_read":
            self.busy = False
            self.busy_name = ""
            self.mt35e_read_status_var.set(tr(f"Ошибка чтения FLASH: {message}"))
            self.progress_text_var.set(tr("Ошибка чтения MT35E — подробности в журнале"))
            self._update_actions()
            self._append_log(tr(f"ОШИБКА (mt35e_read): {message}"))
            messagebox.showerror(tr("Ошибка чтения FLASH MT35E"), message)
            return
        if name == "postcheck":
            self.busy = False
            self.busy_name = ""
            self.progress_text_var.set(tr("Ошибка пост-проверки — подробности в журнале"))
            self._update_actions()
            self._append_log(tr(f"ОШИБКА (postcheck): {message}"))
            messagebox.showerror(tr("Ошибка пост-проверки"), message)
            return
        if name == "read_shopcode":
            try:
                self.ecu_progress.stop()
            except Exception:  # noqa: BLE001
                pass
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self._append_log(tr(f"ОШИБКА (read_shopcode): {message}"))
            self.progress_text_var.set(tr("Ошибка чтения Shopcode — подробности в журнале"))
            messagebox.showerror(tr("Ошибка чтения Shopcode из ЭБУ"), message)
            return
        if name in ("unlock", "preflight"):
            try:
                self.ecu_progress.stop()
            except Exception:
                pass
            self.busy = False
            self.busy_name = ""
            if name == "preflight":
                self._preflight_report = None
                self._preflight_image_path = ""
                self.prog_preflight_var.set(tr("✗ Ошибка проверки готовности — подробности в журнале."))
            self._update_actions()
            self._append_log(tr(f"ОШИБКА ({name}): {message}"))
            self.progress_text_var.set(tr("Ошибка — подробности в журнале"))
            if name == "unlock":
                self._append_text(self.unlock_text, tr(f"[ОШИБКА] {message}"))
                title = tr("Ошибка SecurityAccess")
            else:
                self._append_text(self.preflight_text, tr(f"[ОШИБКА] {message}"))
                title = tr("Ошибка pre-flight")
            messagebox.showerror(title, message)
            return
        # Stop all progress indicators
        try:
            self.ecu_progress.stop()
        except Exception:
            pass
        self.busy = False
        self.busy_name = ""
        self._update_actions()
        self._append_log(tr(f"ОШИБКА ({name}): {message}"))
        self.progress_text_var.set(tr("Ошибка — подробности в журнале"))
        self.notebook.select(self.tab_log)
        messagebox.showerror(tr("Ошибка"), message)

    # ------------------------------------------------------------------
    # Raw terminal
    # ------------------------------------------------------------------
    def _do_raw(self) -> None:
        session = self._require_session()
        if session is None:
            return
        text = self.raw_var.get().strip()
        if not text:
            return
        try:
            req = bytes.fromhex(text.replace(" ", "").replace(",", "").replace("0x", ""))
        except ValueError as exc:
            messagebox.showerror(tr("Неверный hex"), str(exc))
            return
        if not req:
            return
        guard = terminal_guard(req)
        if guard is not None and not self.expert_var.get():
            if not messagebox.askyesno(guard.title, guard.message, icon="warning"):
                self._append_log(tr(f"Терминал: запрос {format_hex(req)} отменён (не подтверждён)."))
                return
        self.raw_var.set("")

        def work() -> object:
            return session.client.send_raw(req)

        self._spawn("raw", work)

    def _do_tp(self) -> None:
        session = self._require_session()
        if session is None:
            return

        def work() -> object:
            return format_hex(session.client.tester_present())

        self._spawn("tp", work)

    # ------------------------------------------------------------------
    # Donation dialog ("автору на кофе")
    # ------------------------------------------------------------------
    def _open_donation(self) -> None:
        win = self._donation_window
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
                    return
            except Exception:  # noqa: BLE001
                pass
            self._donation_window = None
        url = get_donation_url()
        self._donation_link = url
        win = tk.Toplevel(self.root)
        self._donation_window = win
        win.title(tr("Поддержать автора"))
        win.transient(self.root)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self._donation_close)
        try:
            bg = ttk.Style().lookup("TFrame", "background") or self.root.cget("background")
        except Exception:  # noqa: BLE001
            bg = self.root.cget("background")
        ttk.Style()
        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="☕", font=("Helvetica", 40)).pack(pady=(0, 4))
        ttk.Label(
            frame,
            text=tr(DONATION_TEXT),
            font=("Helvetica", 15, "bold"),
            wraplength=440,
            justify="center",
        ).pack()
        ttk.Label(
            frame,
            text=tr("Проект развивается на энтузиазме. Спасибо за любую поддержку!"),
            style="Subtitle.TLabel",
            wraplength=440,
            justify="center",
        ).pack(pady=(6, 12))
        if url:
            link_color = "#79c0ff" if self._is_dark_theme() else "#0969da"
            link = tk.Label(
                frame,
                text=url,
                fg=link_color,
                bg=bg,
                cursor="hand2",
                font=("Helvetica", 12, "underline"),
            )
            link.pack(pady=(0, 12))
            link.bind("<Button-1>", lambda _e: self._donation_open_url())
            self._donation_link_label = link
        else:
            ttk.Label(
                frame, text=tr("Ссылка на донаты пока не настроена."), style="Danger.TLabel"
            ).pack(pady=(0, 12))
            self._donation_link_label = None
        row = ttk.Frame(frame)
        row.pack()
        self.btn_donation_open = ttk.Button(
            row,
            text=tr(f"Открыть {DONATION_PLATFORM}"),
            style="Action.TButton",
            command=self._donation_open_url,
            state="normal" if url else "disabled",
        )
        self.btn_donation_open.pack(side="left")
        self.btn_donation_copy = ttk.Button(
            row,
            text=tr("Скопировать ссылку"),
            command=self._donation_copy_link,
            state="normal" if url else "disabled",
        )
        self.btn_donation_copy.pack(side="left", padx=(8, 0))
        ttk.Button(row, text=tr("Закрыть"), command=self._donation_close).pack(side="left", padx=(8, 0))
        self.donation_status_var.set("")
        ttk.Label(frame, textvariable=self.donation_status_var, style="Subtitle.TLabel").pack(
            pady=(10, 0)
        )
        win.update_idletasks()
        try:
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - win.winfo_width()) // 2)
            y = self.root.winfo_rooty() + max(
                0, (self.root.winfo_height() - win.winfo_height()) // 3
            )
            win.geometry(f"+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass
        win.lift()
        win.focus_force()

    def _donation_open_url(self) -> None:
        url = self._donation_link or get_donation_url()
        if not url:
            self.donation_status_var.set(tr("Ссылка на донаты пока не настроена."))
            return
        try:
            webbrowser.open(url, new=2)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Не удалось открыть ссылку"), f"{url}: {exc}")
            return
        self.donation_status_var.set(tr(f"Открыто в браузере: {url}"))
        self._append_log(tr(f"Донат: открыта ссылка {url}"))

    def _donation_copy_link(self) -> None:
        url = self._donation_link or get_donation_url()
        if not url:
            self.donation_status_var.set(tr("Ссылка на донаты пока не настроена."))
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.root.update_idletasks()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(tr("Не удалось скопировать ссылку"), str(exc))
            return
        self.donation_status_var.set(tr("Ссылка скопирована в буфер обмена"))
        self._append_log(tr("Донат: ссылка скопирована в буфер обмена"))

    def _donation_close(self) -> None:
        win, self._donation_window = self._donation_window, None
        self._donation_link_label = None
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _on_cancel(self) -> None:
        if self.busy_name in ("read", "verify", "mt35e_read"):
            self.cancel_event.set()
            self.progress_text_var.set(tr("Отмена…"))
            self._append_log(tr("Запрошена отмена операции."))

    # ------------------------------------------------------------------
    # Window close
    # ------------------------------------------------------------------
    def _on_close(self) -> None:
        self._donation_close()
        self._close_program_log()
        if self.busy and self.busy_name == "program":
            messagebox.showwarning(
                tr("Идёт прошивка MT35E"),
                tr("Дождитесь завершения записи. Закрывать программу во время прошивки нельзя."),
            )
            return
        if self.busy:
            if not messagebox.askyesno(tr("Идёт операция"), tr("Операция ещё выполняется. Всё равно закрыть программу?")):
                return
            self.cancel_event.set()
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
            self.session = None
        try:
            self.root.destroy()
        except Exception:
            pass

    def mainloop(self) -> None:
        self.root.mainloop()


_NEED_FORCE_MSG = "__NEED_FORCE__"
