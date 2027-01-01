"""Tkinter GUI for MT35E Flasher."""

from __future__ import annotations

import csv
import logging
import queue
import sys
import threading
import time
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
    ImageReport,
    PreflightReport,
    build_preflight_report,
    inspect_image_file,
    terminal_guard,
)
from .kwp import format_hex
from .live import (
    LIVE_CHANNELS,
    LIVE_CSV_HEADER,
    LIVE_FRAME_LEN,
    LIVE_LOCAL_ID,
    LiveSample,
    changed_offsets,
    format_changed_bytes,
    format_frame_hex,
    read_live_frame,
    write_live_csv,
)
from .mt35e import (
    MT35E_FLASH_SIZE,
    FlashError,
    decode_ident_value,
    identify_ecu,
    mt35e_unlock,
    read_dtc_auto,
    read_flash,
    write_flash_download,
    write_flash_wma,
)
from .session import EcuSession, check_battery, open_j2534, open_native, open_sim, resolve_transport
from .transport import TransportError, discover_ports

try:  # pragma: no cover - import guard
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except Exception as exc:  # pragma: no cover
    tk = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = exc
else:
    _TK_IMPORT_ERROR = None

MONO_FONT = ("Menlo" if sys.platform == "darwin" else "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono", 11)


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


def run_gui(sim: bool = False, port: str | None = None, initial_tab: str | None = None) -> int:
    if _TK_IMPORT_ERROR is not None or tk is None:
        print(f"Tkinter недоступен: {_TK_IMPORT_ERROR}", file=sys.stderr)
        print("Установите Tk (например, python3-tk) или пользуйтесь CLI.", file=sys.stderr)
        return 2
    app = MT35EApp(sim=sim, port=port, initial_tab=initial_tab)
    app.mainloop()
    return 0


class MT35EApp:
    def __init__(self, *, sim: bool = False, port: str | None = None, initial_tab: str | None = None) -> None:
        self.root = tk.Tk()
        self._initial_tab = initial_tab
        self.root.title("MT35E Flasher — CHIPSOFT J2534 Pro / K-line")
        self.root.geometry("1080x820")
        self.root.minsize(940, 700)
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.session: EcuSession | None = None
        self.busy = False
        self.busy_name = ""
        self.cancel_event = threading.Event()
        self._force_write_ecu = False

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
        self.conn_status_var = tk.StringVar(value="Адаптер не подключён")
        self.ecu_status_var = tk.StringVar(value="ЭБУ: нет связи")
        self.voltage_var = tk.StringVar(value="Питание: —")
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
        self.progress_text_var = tk.StringVar(value="Готово")
        self.raw_var = tk.StringVar()
        self.bottom_status_var = tk.StringVar(value="")
        # MT35E tab (safe checks; program wizard is the next stage)
        self.unlock_reset_var = tk.BooleanVar(value=True)
        self._unlock_reset_requested = True
        default_image = Path(MT35E_STOCK_PATH)
        self.image_path_var = tk.StringVar(value=str(default_image) if default_image.exists() else "")
        # Expert mode: show legacy KWP2000 tab on real adapter and skip terminal confirmations
        self.expert_var = tk.BooleanVar(value=False)
        self._experimental_tab_visible = False
        # Live data tab (read-only KWP 21 01)
        self.live_ect_var = tk.StringVar(value="— °C")
        self.live_status_var = tk.StringVar(value="Не подключено")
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
        self._refresh_ports()
        self._update_mode_widgets()
        self._update_experimental_tab_visibility()
        self._update_actions()
        self._select_initial_tab()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_queue)
        self._append_log("MT35E Flasher готов. Подключите адаптер CHIPSOFT J2534 Pro и нажмите «Подключиться».")
        if self.log_path:
            self._append_log(f"Лог-файл: {self.log_path}")
        self._append_log(
            "Симулятор: поддерживает реальную последовательность MT35E (10 85, 27 01/02, 31 FD/01/02/08, "
            "83, 34/36/37 с 3-байтным адресом, 11 01, 3B, 82) и стандартные сервисы 23/35/36/3D."
        )

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _open_log_file(self) -> Path | None:
        try:
            log_dir = Path("logs")
            log_dir.mkdir(exist_ok=True)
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

    def _build_ui(self) -> None:
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # Header
        header = ttk.Frame(root, padding=(16, 12, 16, 4))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="MT35E Flasher", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Opel Meriva A · Delphi/ACDelco MT35E 2.1 · K-line ISO 14230 · адаптер CHIPSOFT J2534 Pro",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Label(header, text="v0.1 · экспериментальный инструмент", style="Subtitle.TLabel").grid(
            row=0, column=1, sticky="e"
        )

        # Connection bar
        conn = ttk.LabelFrame(root, text=" Адаптер ", padding=(10, 8))
        conn.grid(row=1, column=0, sticky="ew", padx=16, pady=(6, 6))
        conn.columnconfigure(5, weight=1)

        self.rb_real = ttk.Radiobutton(
            conn, text="Реальный CHIPSOFT", value="real", variable=self.mode_var, command=self._on_mode_change
        )
        self.rb_real.grid(row=0, column=0, padx=(0, 10), sticky="w")
        self.rb_sim = ttk.Radiobutton(
            conn, text="Симулятор", value="sim", variable=self.mode_var, command=self._on_mode_change
        )
        self.rb_sim.grid(row=0, column=1, padx=(0, 14), sticky="w")
        ttk.Label(conn, text="Порт:").grid(row=0, column=2, padx=(0, 4), sticky="e")
        self.port_combo = ttk.Combobox(conn, textvariable=self.port_var, width=26, state="readonly")
        self.port_combo.grid(row=0, column=3, padx=(0, 4), sticky="ew")
        self.refresh_btn = ttk.Button(conn, text="⟳", width=3, command=self._refresh_ports)
        self.refresh_btn.grid(row=0, column=4, padx=(0, 10))
        self.connect_btn = ttk.Button(conn, text="Подключиться", style="Action.TButton", command=self._on_connect)
        self.connect_btn.grid(row=0, column=6, padx=(0, 6))
        self.disconnect_btn = ttk.Button(conn, text="Отключиться", command=self._on_disconnect)
        self.disconnect_btn.grid(row=0, column=7)

        ttk.Label(conn, textvariable=self.conn_status_var).grid(
            row=1, column=0, columnspan=6, sticky="w", pady=(7, 0)
        )
        ttk.Label(conn, textvariable=self.ecu_status_var).grid(
            row=1, column=6, columnspan=2, sticky="e", pady=(7, 0)
        )

        # Notebook
        nb = ttk.Notebook(root)
        nb.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 6))
        self.notebook = nb
        self.tab_ecu = ttk.Frame(nb, padding=12)
        self.tab_live = ttk.Frame(nb, padding=12)
        self.tab_mt35e = ttk.Frame(nb, padding=12)
        self.tab_flash = ttk.Frame(nb, padding=12)
        self.tab_log = ttk.Frame(nb, padding=12)
        nb.add(self.tab_ecu, text="  ЭБУ: идентификация и ошибки  ")
        nb.add(self.tab_live, text="  Live данные  ")
        nb.add(self.tab_mt35e, text="  Прошивка MT35E  ")
        nb.add(self.tab_flash, text="  KWP2000 (эксперим.)  ")
        nb.add(self.tab_log, text="  Терминал и журнал  ")
        self._build_ecu_tab()
        self._build_live_tab()
        self._build_mt35e_tab()
        self._build_flash_tab()
        self._build_log_tab()

        # Bottom status
        bottom = ttk.Frame(root, padding=(16, 2, 16, 8))
        bottom.grid(row=3, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        ttk.Label(bottom, textvariable=self.voltage_var).grid(row=0, column=0, sticky="w")
        ttk.Label(bottom, textvariable=self.progress_text_var).grid(row=0, column=2, sticky="e")

    def _build_ecu_tab(self) -> None:
        f = self.tab_ecu
        f.columnconfigure(0, weight=1)
        f.rowconfigure(2, weight=1)
        bar = ttk.Frame(f)
        bar.grid(row=0, column=0, sticky="ew")
        self.btn_ident = ttk.Button(bar, text="Идентифицировать ЭБУ", style="Action.TButton", command=self._do_ident)
        self.btn_ident.pack(side="left")
        self.btn_dtc = ttk.Button(bar, text="Прочитать ошибки", command=lambda: self._do_dtc("read"))
        self.btn_dtc.pack(side="left", padx=(8, 0))
        self.btn_dtc_clear = ttk.Button(bar, text="Очистить ошибки", command=lambda: self._do_dtc("clear"))
        self.btn_dtc_clear.pack(side="left", padx=(8, 0))
        ttk.Label(bar, text="  Только чтение — безопасно для ЭБУ.", style="Subtitle.TLabel").pack(side="left", padx=(12, 0))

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
            bar, text="▶ Запустить Live данные", style="Action.TButton", command=self._do_live_start
        )
        self.btn_live_start.pack(side="left")
        self.btn_live_stop = ttk.Button(bar, text="■ Стоп", command=self._do_live_stop)
        self.btn_live_stop.pack(side="left", padx=(8, 0))
        ttk.Label(bar, text="  Интервал, с:").pack(side="left")
        self.live_interval_combo = ttk.Combobox(
            bar, textvariable=self.live_interval_var, values=("0.2", "0.5", "1.0"), width=5, state="readonly"
        )
        self.live_interval_combo.pack(side="left", padx=(4, 10))
        self.live_csv_check = ttk.Checkbutton(bar, text="Авто-CSV:", variable=self.live_csv_var)
        self.live_csv_check.pack(side="left")
        self.live_csv_entry = ttk.Entry(bar, textvariable=self.live_csv_path_var, width=22)
        self.live_csv_entry.pack(side="left", padx=(4, 2))
        self.btn_live_browse = ttk.Button(bar, text="…", width=3, command=self._browse_live_csv)
        self.btn_live_browse.pack(side="left")
        self.btn_live_save = ttk.Button(
            bar, text="Сохранить лог…", command=self._save_live_log
        )
        self.btn_live_save.pack(side="left", padx=(8, 0))

        ttk.Label(
            f,
            text=(
                f"Только чтение: KWP 21 {LIVE_LOCAL_ID:02X} (ReadDataByLocalIdentifier). "
                "Никаких записей и изменения настроек ЭБУ не выполняется. "
                "ECT (PID 0x05) — для проверки включения вентилятора; при изменении байтов смотрите «Изменения». "
                "«Авто-CSV» пишет поток сразу, «Сохранить лог…» сохраняет накопленный буфер после опроса."
            ),
            style="Subtitle.TLabel",
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 8))

        card = ttk.Frame(f)
        card.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=2)
        ect_box = ttk.LabelFrame(card, text=" Охлаждающая жидкость (ECT) ", padding=(10, 6))
        ect_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ttk.Label(ect_box, textvariable=self.live_ect_var, font=("Helvetica", 26, "bold"), style="Ok.TLabel").pack(
            anchor="w"
        )
        ttk.Label(ect_box, text="PID 0x05 · сырьё A − 40 °C", style="Subtitle.TLabel").pack(anchor="w")
        info_box = ttk.LabelFrame(card, text=" Состояние опроса ", padding=(10, 6))
        info_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ttk.Label(info_box, textvariable=self.live_status_var, justify="left").pack(anchor="w")
        ttk.Label(
            info_box, textvariable=self.live_changed_var, style="Subtitle.TLabel", justify="left", wraplength=560
        ).pack(anchor="w", pady=(4, 0))

        self.live_tree = ttk.Treeview(
            f, columns=("param", "value", "unit", "pid"), show="headings", height=10, selectmode="none"
        )
        self.live_tree.heading("param", text="Параметр")
        self.live_tree.heading("value", text="Значение")
        self.live_tree.heading("unit", text="Ед.")
        self.live_tree.heading("pid", text="Источник")
        self.live_tree.column("param", width=250, anchor="w", stretch=True)
        self.live_tree.column("value", width=80, anchor="e", stretch=False)
        self.live_tree.column("unit", width=64, anchor="w", stretch=False)
        self.live_tree.column("pid", width=90, anchor="w", stretch=False)
        self.live_tree.grid(row=3, column=0, sticky="nsew", padx=(0, 6))
        for ch in LIVE_CHANNELS:
            self.live_tree.insert("", "end", iid=ch.key, values=(ch.title, "—", ch.unit, ch.pid))

        raw_box = ttk.LabelFrame(
            f, text=f" Сырой кадр 21 {LIVE_LOCAL_ID:02X} ({LIVE_FRAME_LEN} байт) ", padding=(8, 6)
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
            "Нажмите «Запустить Live данные» — кадры 21 01 будут опрашиваться только на чтение.",
        )

    def _build_mt35e_tab(self) -> None:
        f = self.tab_mt35e
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(1, weight=1)

        # --- unlock -----------------------------------------------------
        uf = ttk.LabelFrame(f, text=" Безопасная проверка доступа (unlock) ", padding=(10, 8))
        uf.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        uf.columnconfigure(0, weight=1)
        uf.rowconfigure(2, weight=1)
        ttk.Label(
            uf,
            text="10 85 → 27 01 (seed) → 27 02 (ключ алгоритма 0x0C) → 11 01.\n"
            "Ничего не стирает и не пишет FLASH.",
            style="Subtitle.TLabel",
            justify="left",
        ).grid(row=0, column=0, sticky="w")
        urow = ttk.Frame(uf)
        urow.grid(row=1, column=0, sticky="ew", pady=(8, 6))
        self.btn_unlock = ttk.Button(
            urow, text="Проверить доступ (unlock)", style="Action.TButton", command=self._do_unlock
        )
        self.btn_unlock.pack(side="left")
        ttk.Checkbutton(urow, text="Сбросить ЭБУ (11 01)", variable=self.unlock_reset_var).pack(
            side="left", padx=(10, 0)
        )
        self.unlock_text = tk.Text(uf, wrap="word", height=7, font=MONO_FONT, relief="solid", borderwidth=1)
        self.unlock_text.grid(row=2, column=0, sticky="nsew")
        self.unlock_text.configure(state="disabled")

        # --- local image / dump check ----------------------------------
        imf = ttk.LabelFrame(f, text=" Образ / дамп — локальная проверка (без ЭБУ) ", padding=(10, 8))
        imf.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        imf.columnconfigure(1, weight=1)
        imf.rowconfigure(2, weight=1)
        ttk.Label(imf, text="Файл:").grid(row=0, column=0, sticky="w")
        ttk.Entry(imf, textvariable=self.image_path_var).grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(imf, text="…", width=3, command=self._browse_image_path).grid(row=0, column=2, pady=2)
        self.btn_image_check = ttk.Button(
            imf, text="Проверить локально", style="Action.TButton", command=self._do_image_check
        )
        self.btn_image_check.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 6))
        self.image_text = tk.Text(imf, wrap="word", height=7, font=MONO_FONT, relief="solid", borderwidth=1)
        self.image_text.grid(row=2, column=0, columnspan=3, sticky="nsew")
        self.image_text.configure(state="disabled")

        # --- pre-flight -------------------------------------------------
        pf = ttk.LabelFrame(f, text=" Pre-flight: готовность к прошивке (только чтение) ", padding=(10, 8))
        pf.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(10, 0))
        pf.columnconfigure(0, weight=1)
        pf.rowconfigure(1, weight=1)
        prow = ttk.Frame(pf)
        prow.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.btn_preflight = ttk.Button(
            prow, text="Проверить готовность", style="Action.TButton", command=self._do_preflight
        )
        self.btn_preflight.pack(side="left")
        ttk.Label(
            prow,
            text="  Образ + напряжение + идентификация ЭБУ (1A 80/81/82/90). Запись не выполняется.",
            style="Subtitle.TLabel",
        ).pack(side="left")
        self.preflight_text = tk.Text(pf, wrap="word", height=8, font=MONO_FONT, relief="solid", borderwidth=1)
        self.preflight_text.grid(row=1, column=0, sticky="nsew")
        self.preflight_text.configure(state="disabled")

        ttk.Label(
            f,
            text="ℹ Мастер прошивки (стирание + запись 491 520 байт) появится на следующем этапе; "
            "пока запись доступна только через CLI: python -m mt35e_flasher program …",
            style="Subtitle.TLabel",
            wraplength=960,
            justify="left",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self._set_text(self.unlock_text, "Нажмите «Проверить доступ (unlock)» — безопасная проверка SecurityAccess.")
        self._set_text(
            self.image_text,
            "Выберите образ (.bin/.hex) или gzip-кэш SPS (.bin1) и нажмите «Проверить локально».",
        )
        self._set_text(
            self.preflight_text,
            "Нажмите «Проверить готовность» — только чтение: образ, питание, идентификация ЭБУ.",
        )

    def _build_flash_tab(self) -> None:
        f = self.tab_flash
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(4, weight=1)

        self.progress = ttk.Progressbar(f, variable=self.progress_var, maximum=100.0)
        self.progress.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        # Read frame
        rf = ttk.LabelFrame(f, text=" Чтение FLASH (эксперим., для MT35E 2.1 не работает) ", padding=(10, 6))
        rf.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        rf.columnconfigure(1, weight=1)
        ttk.Label(rf, text="Файл:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(rf, textvariable=self.read_path_var, width=16).grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(rf, text="…", width=3, command=self._browse_read_path).grid(row=0, column=2, pady=2)

        ttk.Label(rf, text="Размер:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Combobox(
            rf, textvariable=self.read_size_var, values=("512K", "1M"), width=8, state="readonly"
        ).grid(row=1, column=1, sticky="w", padx=(6, 0), pady=2)

        ttk.Label(rf, text="Адрес:").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(rf, textvariable=self.read_addr_var, width=12).grid(row=2, column=1, sticky="w", padx=(6, 0), pady=2)
        ttk.Label(rf, text="пусто = автоперебор", style="Subtitle.TLabel").grid(row=2, column=2, sticky="w", pady=2)

        ttk.Label(rf, text="Метод:").grid(row=3, column=0, sticky="w", pady=2)
        ttk.Combobox(
            rf, textvariable=self.read_method_var, values=("auto", "upload", "rba"), width=8, state="readonly"
        ).grid(row=3, column=1, sticky="w", padx=(6, 0), pady=2)

        rbtns = ttk.Frame(rf)
        rbtns.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        self.btn_read = ttk.Button(rbtns, text="Прочитать FLASH в файл", style="Action.TButton", command=self._do_read)
        self.btn_read.pack(side="left")
        self.btn_verify = ttk.Button(rbtns, text="Сверить с ЭБУ", command=self._do_verify)
        self.btn_verify.pack(side="left", padx=(6, 0))

        # Write frame
        wf = ttk.LabelFrame(f, text=" Запись FLASH (ЭКСПЕРИМЕНТАЛЬНО) ", padding=(10, 6))
        wf.grid(row=1, column=1, sticky="nsew", padx=(6, 0))
        wf.columnconfigure(1, weight=1)
        ttk.Label(wf, text="Прошивка:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_path_var, width=16).grid(row=0, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(wf, text="…", width=3, command=self._browse_write_path).grid(row=0, column=2, pady=2)

        ttk.Label(wf, text="Бэкап:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_backup_var, width=16).grid(row=1, column=1, sticky="ew", padx=(6, 4), pady=2)
        ttk.Button(wf, text="…", width=3, command=self._browse_backup_path).grid(row=1, column=2, pady=2)

        ttk.Label(wf, text="Адрес:").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_addr_var, width=12).grid(row=2, column=1, sticky="w", padx=(6, 0), pady=2)
        ttk.Label(wf, text="пусто = из бэкапа", style="Subtitle.TLabel").grid(row=2, column=2, sticky="w", pady=2)

        ttk.Label(wf, text="Метод:").grid(row=3, column=0, sticky="w", pady=2)
        ttk.Combobox(
            wf, textvariable=self.write_method_var, values=("download", "wma"), width=10, state="readonly"
        ).grid(row=3, column=1, sticky="w", padx=(6, 0), pady=2)

        ttk.Label(wf, text="Pre-steps:").grid(row=4, column=0, sticky="w", pady=2)
        ttk.Entry(wf, textvariable=self.write_pre_var, width=16).grid(row=4, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=2)

        opts = ttk.Frame(wf)
        opts.grid(row=5, column=0, columnspan=3, sticky="w", pady=(5, 0))
        ttk.Checkbutton(opts, text="Проверять после записи", variable=self.write_verify_var).pack(side="left")
        self.risk_check = ttk.Checkbutton(
            opts,
            text="Понимаю риск",
            variable=self.write_risk_var,
            command=self._update_actions,
        )
        self.risk_check.pack(side="left", padx=(10, 0))

        wbtns = ttk.Frame(wf)
        wbtns.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(7, 2))
        self.btn_write = ttk.Button(wbtns, text="Записать FLASH…", style="Action.TButton", command=self._do_write)
        self.btn_write.pack(side="left")
        self.btn_cancel = ttk.Button(wbtns, text="Отмена", command=self._on_cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=(6, 0))

        hint = ttk.Label(
            f,
            text=(
                "Подсказка: чтение перебирает базы 0x80000000 / 0xA0000000 / 0x00000000 и сервисы "
                "upload (0x35+0x36) → rba (0x23). Для записи нужны бэкап, метод download (0x34/0x36/0x37) "
                "или wma (0x3D), а в Pre-steps через ';' можно задать шаги: 10 85 ; sleep:500 ; 31 01 ..."
            ),
            style="Subtitle.TLabel",
            wraplength=900,
            justify="left",
        )
        hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 8))

        warn = ttk.Label(
            f,
            text=(
                "⚠ Для MT35E 2.1 чтение FLASH стандартными сервисами недоступно, а эта запись использует "
                "НЕПОДТВЕРЖДЁННУЮ последовательность KWP2000 — блок может стереться и не записаться. "
                "Используйте вкладку «Прошивка MT35E» (unlock, проверка образа, pre-flight). "
                "Экспериментальная запись требует бэкапа (читается до записи); при неудачном чтении она отменяется."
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
        ttk.Label(send, text="KWP2000 запрос (hex):").grid(row=0, column=0, padx=(0, 6))
        self.raw_entry = ttk.Entry(send, textvariable=self.raw_var)
        self.raw_entry.grid(row=0, column=1, sticky="ew")
        self.raw_entry.bind("<Return>", lambda _e: self._do_raw())
        self.btn_send = ttk.Button(send, text="Отправить", command=self._do_raw)
        self.btn_send.grid(row=0, column=2, padx=(8, 0))
        self.btn_tp = ttk.Button(send, text="TesterPresent", command=self._do_tp)
        self.btn_tp.grid(row=0, column=3, padx=(6, 0))
        self.btn_clear_log = ttk.Button(send, text="Очистить журнал", command=self._clear_log)
        self.btn_clear_log.grid(row=0, column=4, padx=(6, 0))

        guard = ttk.Frame(f)
        guard.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.expert_check = ttk.Checkbutton(
            guard,
            text="Экспертный режим: показывать вкладку «KWP2000 (эксперим.)» на реальном адаптере "
            "и не запрашивать подтверждения в терминале",
            variable=self.expert_var,
            command=self._on_expert_change,
        )
        self.expert_check.pack(side="left")
        ttk.Label(
            guard,
            text="  (по умолчанию опасно: 27/31/34–37/3B/11/82/83 требуют подтверждения)",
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
        self.refresh_btn.configure(state="normal" if (idle and not connected and not sim) else "disabled")
        rb_state = "normal" if (idle and not connected) else "disabled"
        self.rb_real.configure(state=rb_state)
        self.rb_sim.configure(state=rb_state)
        self.expert_check.configure(state=rb_state)
        self.btn_cancel.configure(state="normal" if (self.busy and self.busy_name in ("read", "verify")) else "disabled")
        self.btn_live_stop.configure(state="normal" if (self.busy and self.busy_name == "live") else "disabled")
        self.btn_live_save.configure(state="normal" if (idle and self._live_log_samples) else "disabled")
        live_idle = "normal" if idle else "disabled"
        self.live_interval_combo.configure(state="readonly" if idle else "disabled")
        self.live_csv_check.configure(state=live_idle)
        self.live_csv_entry.configure(state=live_idle)
        self.btn_live_browse.configure(state=live_idle)
        if connected and idle and self.mode_var.get() == "real" and not self.write_risk_var.get():
            self.btn_write.configure(state="disabled")

    def _select_initial_tab(self) -> None:
        """Select the tab requested by ``gui --tab`` (if it exists)."""
        key = (self._initial_tab or "").strip().lower()
        mapping = {
            "ecu": self.tab_ecu,
            "live": self.tab_live,
            "mt35e": self.tab_mt35e,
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
        """Show legacy KWP2000 tab in simulator or expert mode; hide otherwise."""
        show = self.mode_var.get() == "sim" or bool(self.expert_var.get())
        tab_id = str(self.tab_flash)
        tabs = tuple(str(t) for t in self.notebook.tabs())
        if show == (tab_id in tabs):
            self._experimental_tab_visible = tab_id in tabs
            return
        if show:
            if tab_id not in tabs:
                # Keep the experimental tab right before "Терминал и журнал".
                pos = self.notebook.index(self.tab_log) if str(self.tab_log) in tabs else len(tabs)
                self.notebook.insert(pos, self.tab_flash, text="  KWP2000 (эксперим.)  ")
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
                "Экспертный режим включён: вкладка KWP2000 (эксперим.) видна на реальном адаптере, "
                "подтверждения опасных запросов в терминале отключены."
            )
        else:
            self._append_log(
                "Экспертный режим выключен: вкладка KWP2000 (эксперим.) скрыта на реальном адаптере, "
                "подтверждения опасных запросов в терминале включены."
            )

    def _set_busy(self, name: str, busy: bool) -> None:
        self.busy_name = name if busy else ""
        self.busy = busy
        self.cancel_event.clear()
        self._update_actions()

    def _require_session(self) -> EcuSession | None:
        if self.session is None:
            messagebox.showwarning("Нет подключения", "Сначала подключитесь к адаптеру или запустите симулятор.")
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
        self._update_actions()

    def _on_mode_change(self) -> None:
        self._update_mode_widgets()
        self._update_experimental_tab_visibility()
        self._update_actions()

    def _update_mode_widgets(self) -> None:
        sim = self.mode_var.get() == "sim"
        if sim:
            self.conn_status_var.set("Режим симулятора: адаптер не требуется")
            self.voltage_var.set("Питание: 13.80 В (симулятор)")
        elif self.session is None:
            self.conn_status_var.set("Адаптер не подключён")
            self.voltage_var.set("Питание: —")

    def _browse_read_path(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Куда сохранить прочитанный FLASH",
            defaultextension=".bin",
            filetypes=[("Бинарный образ", "*.bin"), ("Все файлы", "*.*")],
            initialfile="mt35e_stock.bin",
        )
        if path:
            self.read_path_var.set(path)

    def _browse_write_path(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите файл прошивки",
            filetypes=[("Прошивка", "*.bin *.hex"), ("Все файлы", "*.*")],
        )
        if path:
            self.write_path_var.set(path)
            if not self.write_backup_var.get():
                p = Path(path)
                self.write_backup_var.set(str(p.with_name(p.stem + "_backup.bin")))

    def _browse_backup_path(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Куда сохранить резервную копию FLASH",
            defaultextension=".bin",
            filetypes=[("Бинарный образ", "*.bin"), ("Все файлы", "*.*")],
            initialfile="mt35e_backup.bin",
        )
        if path:
            self.write_backup_var.set(path)

    # ------------------------------------------------------------------
    # MT35E tab: unlock, local image check, pre-flight (safe, read-only)
    # ------------------------------------------------------------------
    def _browse_image_path(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите образ MT35E или дамп",
            filetypes=[
                ("Образы и дампы", "*.bin *.hex *.bin1"),
                ("Все файлы", "*.*"),
            ],
        )
        if path:
            self.image_path_var.set(path)

    def _do_image_check(self) -> None:
        path = self.image_path_var.get().strip()
        if not path:
            self._browse_image_path()
            path = self.image_path_var.get().strip()
        if not path:
            return
        try:
            report = inspect_image_file(path)
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.image_text, f"ОШИБКА: {exc}")
            self._append_log(f"Проверка образа: ошибка — {exc}")
            messagebox.showerror("Ошибка проверки образа", str(exc))
            return
        self._set_text(self.image_text, "\n".join(report.lines()))
        verdict = "совпадает со стоковым SPS" if report.is_stock else "отличается от стокового SPS"
        if not report.is_prog_size:
            verdict += f"; размер {report.size} не равен 491 520 байтам"
        elif report.internal_checksum_valid:
            verdict += "; внутренняя КС и маркер OK"
        elif report.cal_marker_ok is False:
            verdict += f"; маркер 0x{report.cal_marker:02X} вместо 0xDC — не MT35E 2.1"
        else:
            verdict += (
                f"; внутренняя КС НЕ СОВПАДАЕТ: в файле {report.cal_checksum_stored:04X}, "
                f"расчёт {report.cal_checksum_calc:04X}"
            )
        self._append_log(
            f"Локальная проверка образа: {path} — {report.size} байт, "
            f"SHA-256 {report.sha256[:16]}…, sum16 {report.sum16:04X}, {verdict}."
        )

    def _do_unlock(self) -> None:
        session = self._require_session()
        if session is None:
            return
        reset = bool(self.unlock_reset_var.get())
        self._unlock_reset_requested = reset
        plan = "10 85 → 27 01 → 27 02" + (" → 11 01" if reset else " (без сброса)")
        self._set_text(self.unlock_text, f"Выполняется безопасная проверка: {plan} …")
        self.ecu_progress.start(12)
        self.progress_text_var.set("SecurityAccess: проверка доступа…")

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
                        "SecurityAccess подтверждён, но связь после сброса 11 01 не восстановлена: "
                        f"{exc}. Выключите/включите зажигание и переподключитесь."
                    ) from exc
                self.q.put(("unlock_step", "Fast init после сброса 11 01 — выполнено"))
            return key

        self._spawn("unlock", work)

    def _do_preflight(self) -> None:
        session = self._require_session()
        if session is None:
            return
        image_path = self.image_path_var.get().strip()
        image: ImageReport | None = None
        image_error: str | None = None
        if not image_path:
            image_error = "файл образа не выбран (укажите .bin/.hex или gzip .bin1)"
        else:
            try:
                image = inspect_image_file(image_path)
            except Exception as exc:  # noqa: BLE001
                image_error = str(exc)

        self._set_text(self.preflight_text, "Выполняется pre-flight (только чтение): образ, питание, ЭБУ …")
        self.ecu_progress.start(12)
        self.progress_text_var.set("Pre-flight: проверка готовности…")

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
            if ident is not None:
                parts = [
                    f"{i:02X}={decode_ident_value(v)}"
                    for i, v in sorted(ident.values.items())
                ]
                ecu_summary = "; ".join(parts)
                if len(ecu_summary) > 160:
                    ecu_summary = ecu_summary[:157] + "…"
                vin = ident.vin
            return build_preflight_report(
                image=image,
                image_error=image_error,
                voltage_mv=voltage_mv,
                voltage_warning=vwarn,
                ecu_is_mt35e=bool(ident and ident.looks_like_mt35e),
                ecu_summary=ecu_summary,
                vin=vin,
                ecu_error=ident_error,
            )

        self._spawn("preflight", work)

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
        elif kind == "progress":
            _kind, done, total, label = ev
            pct = 0.0 if total <= 0 else min(100.0, done * 100.0 / total)
            self.progress_var.set(pct)
            self.progress_text_var.set(f"{label}: {pct:5.1f}%  ({format_size(done)} / {format_size(total)})")
        elif kind == "progress_reset":
            self.progress_var.set(0.0)
            self.progress_text_var.set(ev[1] if len(ev) > 1 else "Готово")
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
    def _on_connect(self) -> None:
        if self.session is not None or self.busy:
            return
        sim = self.mode_var.get() == "sim"
        use_j2534 = (not sim) and resolve_transport("auto") == "j2534"
        port = self.port_var.get().strip() or None
        if not sim and not use_j2534 and not port:
            messagebox.showwarning("Порт не выбран", "Выберите порт CHIPSOFT адаптера (кнопка ⟳ обновляет список).")
            return
        self.conn_status_var.set("Подключение…")
        self.ecu_status_var.set("ЭБУ: инициализация K-line…")
        self.progress_text_var.set("Инициализация K-line…")
        self.ecu_progress.start(12)

        def work() -> EcuSession:
            if sim:
                return open_sim()
            if use_j2534:
                try:
                    return open_j2534()
                except Exception as exc:  # noqa: BLE001
                    if not port:
                        raise
                    logging.getLogger("mt35e.gui").warning(
                        "J2534 DLL не сработала (%s) — пробую нативный USB-порт %s", exc, port
                    )
            return open_native(port)

        self._spawn("connect", work)

    def _on_connected(self) -> None:
        self.ecu_progress.stop()
        self.busy = False
        self.busy_name = ""
        self.live_status_var.set("Подключено; нажмите «Запустить Live данные» (21 01, только чтение).")
        self._update_actions()

    def _on_connect_failed(self, message: str) -> None:
        self.ecu_progress.stop()
        self.busy = False
        self.busy_name = ""
        self.session = None
        self.conn_status_var.set("Ошибка подключения")
        self.ecu_status_var.set("ЭБУ: нет связи")
        self.progress_text_var.set("Ошибка подключения")
        self._update_actions()
        messagebox.showerror("Не удалось подключиться", message)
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
        self.ecu_status_var.set("ЭБУ: нет связи")
        self.conn_status_var.set("Адаптер отключён")
        self.voltage_var.set("Питание: —")
        self.progress_var.set(0.0)
        self.progress_text_var.set("Готово")
        self.live_ect_var.set("— °C")
        self.live_status_var.set("Не подключено")
        self.live_changed_var.set("")
        self._live_prev_raw = None
        for ch in LIVE_CHANNELS:
            self.live_tree.set(ch.key, "value", "—")
        self._append_log("Отключено.")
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
                dtc_lines = [f"Коды неисправностей (вариант {variant[0]:#04x}/{variant[1]:#06x}):"]
                if dtcs:
                    dtc_lines += [f"  {d.code_text}  status={d.status:#04x}" for d in dtcs]
                else:
                    dtc_lines.append("  кодов нет")
            except Exception as exc:  # noqa: BLE001
                dtc_lines = [f"Коды неисправностей: не прочитаны ({exc})"]
            lines = ["Идентификация ЭБУ (ReadEcuIdentification 0x1A):", *ident.lines()]
            if ident.vin:
                lines.append(f"  VIN: {ident.vin}")
            if ident.values:
                lines.append(
                    "  Похоже на MT35E/Delphi: " + ("да" if ident.looks_like_mt35e else "не подтверждено")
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
                    self.ecu_status_var.set(f"ЭБУ: {val}")
                    break

    def _do_dtc(self, action: str) -> None:
        session = self._require_session()
        if session is None:
            return
        self.ecu_progress.start(12)

        def work() -> str:
            if action == "read":
                dtcs, variant = read_dtc_auto(session.client)
                lines = [f"Коды неисправностей (вариант {variant[0]:#04x}/{variant[1]:#06x}):"]
                if not dtcs:
                    lines.append("  кодов нет")
                else:
                    lines += [f"  {d.code_text}  status={d.status:#04x}" for d in dtcs]
                return "\n".join(lines) + "\n"
            # clear
            lines = []
            try:
                before, _ = read_dtc_auto(session.client)
                lines.append("До очистки: " + (", ".join(d.code_text for d in before) if before else "кодов нет"))
            except Exception:
                pass
            resp = session.client.clear_dtc()
            lines.append(f"ClearDiagnosticInformation: {format_hex(resp)}")
            try:
                after, _ = read_dtc_auto(session.client)
                lines.append("После очистки: " + (", ".join(d.code_text for d in after) if after else "кодов нет"))
            except Exception as exc:  # noqa: BLE001
                lines.append(f"Повторное чтение не удалось: {exc}")
            return "\n".join(lines) + "\n"

        self._spawn(f"dtc_{action}", work)

    # ------------------------------------------------------------------
    # Live data (read-only KWP 21 01)
    # ------------------------------------------------------------------
    def _browse_live_csv(self) -> None:
        path = filedialog.asksaveasfilename(
            title="CSV-файл для Live данных",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("Все файлы", "*.*")],
            initialfile=f"live_{time.strftime('%Y%m%d-%H%M%S')}.csv",
        )
        if path:
            self.live_csv_path_var.set(path)
            self.live_csv_var.set(True)

    def _save_live_log(self) -> None:
        """Save buffered live samples to a CSV chosen by the user."""
        if not self._live_log_samples:
            messagebox.showinfo(
                "Нет данных Live",
                "Сначала снимите несколько кадров на вкладке «Live данные», затем сохраните лог.",
            )
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить лог Live данных",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("Все файлы", "*.*")],
            initialfile=f"live_log_{time.strftime('%Y%m%d-%H%M%S')}.csv",
        )
        if not path:
            return
        try:
            count = write_live_csv(path, self._live_log_samples)
        except OSError as exc:
            messagebox.showerror("Не удалось сохранить лог", f"{path}: {exc}")
            self._append_log(f"Live данные: ошибка сохранения лога {path}: {exc}")
            return
        self._append_log(f"[OK] Лог Live данных сохранён: {count} сэмплов → {path}")
        self.progress_text_var.set(f"Live лог сохранён: {count} сэмплов")
        messagebox.showinfo("Лог сохранён", f"Сохранено {count} сэмплов:\n{path}")

    def _do_live_start(self) -> None:
        session = self._require_session()
        if session is None or self.busy:
            return
        try:
            interval = float(self.live_interval_var.get().replace(",", "."))
            if interval < 0.1:
                raise ValueError("интервал меньше 0.1 с")
        except ValueError:
            messagebox.showerror("Неверный интервал", "Интервал опроса должен быть числом не меньше 0.1 с.")
            return
        csv_path: Path | None = None
        if self.live_csv_var.get():
            text = self.live_csv_path_var.get().strip()
            if not text:
                text = str(Path("logs") / f"live_{time.strftime('%Y%m%d-%H%M%S')}.csv")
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
        self.live_changed_var.set("")
        self.live_status_var.set("Запуск опроса 21 01…")
        self.progress_text_var.set("Live данные: опрос…")
        self._append_log(
            f"Live данные: запуск опроса 21 {LIVE_LOCAL_ID:02X} (только чтение), интервал {interval:.2f} с"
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
                            self.q.put(("live_error", f"остановлено после 10 ошибок подряд: {exc}"))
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
            self.live_status_var.set("Остановка опроса…")
            self.progress_text_var.set("Live данные: остановка…")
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
        prev = self._live_prev_raw
        changed = changed_offsets(prev, frame.raw)
        if self._live_samples == 1:
            self.live_changed_var.set("Первый кадр — изменения байтов появятся со второго кадра.")
        else:
            self.live_changed_var.set(format_changed_bytes(prev, frame.raw))
        self._live_prev_raw = frame.raw

        stamp = time.strftime("%H:%M:%S", time.localtime(wall)) + f".{int((wall % 1) * 1000):03d}"
        text = (
            f"Кадр #{self._live_samples} · {stamp} · {frame.length} байт · изменено байт: {len(changed)}\n"
            + format_frame_hex(frame.raw)
        )
        self._set_text(self.live_raw_text, text)
        ect_range = ""
        if self._live_ect_min is not None and self._live_ect_max is not None:
            ect_range = f" · ECT мин/макс: {self._live_ect_min:.0f}…{self._live_ect_max:.0f} °C"
        self.live_status_var.set(
            f"Опрос 21 {LIVE_LOCAL_ID:02X} · сэмплов: {self._live_samples} · прошло: {elapsed:.1f} с · "
            f"интервал: {self.live_interval_var.get()} с{ect_range} · в буфере: {len(self._live_log_samples)}\n"
            "Только чтение; запись в ЭБУ не выполняется."
        )

    def _on_live_error(self, message: str) -> None:
        if message == self._live_last_error:
            return
        self._live_last_error = message
        self.live_status_var.set(f"Ошибка опроса: {message}")
        self._append_log(f"Live данные: ошибка опроса: {message}")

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
            if not messagebox.askyesno("Файл существует", f"Перезаписать {out}?"):
                return
        try:
            size = parse_size(self.read_size_var.get())
            addr_txt = self.read_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError as exc:
            messagebox.showerror("Неверные параметры", str(exc))
            return
        method = self.read_method_var.get()
        self.progress_var.set(0.0)
        self.progress_text_var.set("Чтение FLASH…")
        cancel = self.cancel_event
        progress = self._progress_cb("Чтение FLASH")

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
                f"Прочитано {format_size(len(res.data))} за {res.elapsed_s:.1f} с",
                f"Метод: {res.method}, база: {res.base:#010x}",
                f"SHA-256: {img.sha256}",
                f"Сохранено: {out}",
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
            messagebox.showwarning("Не выбран файл", "Укажите файл прошивки (в блоке записи) для сверки.")
            return
        try:
            img = load_firmware(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Ошибка файла", str(exc))
            return
        try:
            addr_txt = self.read_addr_var.get().strip() or self.write_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError:
            address = None
        self.progress_var.set(0.0)
        self.progress_text_var.set("Чтение для сверки…")
        cancel = self.cancel_event
        progress = self._progress_cb("Сверка")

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
                    f"СВЕРКА ПРОЙДЕНА: {path}\n"
                    f"Прочитано {format_size(len(res.data))} (метод {res.method}, база {res.base:#010x}); "
                    f"содержимое совпадает побайтно.\nSHA-256: {img.sha256}"
                )
            total = sum(e - s for s, e, _a, _b in diffs)
            lines = [f"СВЕРКА НЕ ПРОЙДЕНА: {len(diffs)} диапазон(ов), {total} байт различий"]
            if img.size != read_img.size:
                lines.append(f"Размер файла {format_size(img.size)}, прочитано {format_size(read_img.size)}")
            for start, end, va, vb in diffs[:10]:
                lines.append(f"  {start:#08x}..{end - 1:#08x}: файл {va:#04x}, ЭБУ {vb:#04x}")
            if len(diffs) > 10:
                lines.append(f"  ... и ещё {len(diffs) - 10} диапазон(ов)")
            return "\n".join(lines)

        self._spawn("verify", work, cancellable=True)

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
            messagebox.showerror("Ошибка файла", str(exc))
            return
        real = self.mode_var.get() == "real"
        backup = self.write_backup_var.get().strip()
        if real:
            if not self.write_risk_var.get():
                messagebox.showwarning("Подтвердите риск", "Отметьте «Понимаю риск и сделал бэкап».")
                return
            if not backup:
                messagebox.showwarning("Нужна резервная копия", "Укажите файл для резервной копии FLASH.")
                return
            if img.size != MT35E_FLASH_SIZE:
                if not messagebox.askyesno(
                    "Нестандартный размер",
                    f"Размер прошивки {format_size(img.size)} не равен 512 КиБ.\nПродолжить на свой риск?",
                ):
                    return
        try:
            addr_txt = self.write_addr_var.get().strip()
            address = int(addr_txt, 0) if addr_txt else None
        except ValueError as exc:
            messagebox.showerror("Неверный адрес", str(exc))
            return
        warns = firmware_warnings(img)
        pre = [s.strip() for s in self.write_pre_var.get().split(";") if s.strip()]
        plan = (
            f"Файл: {path}\nРазмер: {format_size(img.size)}\nSHA-256: {img.sha256}\n"
            f"Метод: {self.write_method_var.get()}\nАдрес: "
            + (f"{address:#010x}" if address is not None else "из резервной копии")
            + f"\nРезервная копия: {backup or '—'}\n"
            f"Проверка после записи: {'да' if self.write_verify_var.get() else 'НЕТ'}"
        )
        if warns:
            plan += "\n\nПредупреждения:\n" + "\n".join("• " + w for w in warns)
        if real:
            plan += (
                "\n\n!!! ВНИМАНИЕ !!!\n"
                "Запись идёт по неподтверждённой для MT35E 2.1 последовательности стандартных сервисов KWP2000.\n"
                "Реальный ЭБУ может стереться и не записаться. Сначала программа прочитает резервную копию;\n"
                "если чтение не удастся, запись будет отменена.\n\nПродолжить?"
            )
        if not messagebox.askyesno("Подтверждение записи" if not real else "ЭКСПЕРИМЕНТАЛЬНАЯ ЗАПИСЬ", plan, icon="warning"):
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
        self.progress_text_var.set("Запись FLASH…")
        progress = self._progress_cb("Запись FLASH")

        def work() -> str:
            lines: list[str] = []
            ident = identify_ecu(session.client, ids=(0x80, 0x81, 0x82, 0x87, 0x88, 0x89, 0x90))
            if ident.values:
                lines.append(
                    "Идентификация: " + "; ".join(f"{i:02X}={decode_ident_value(v)}" for i, v in sorted(ident.values.items()))
                )
            if real and not ident.looks_like_mt35e and not force_ecu:
                self.q.put(("ask_force", None))
                raise RuntimeError(_NEED_FORCE_MSG)
            if real:
                mv, warn = check_battery(session.device)
                if mv and mv < 10_500:
                    raise FlashError(f"напряжение {mv / 1000:.2f} В ниже 10.5 В — запись отменена")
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
                self.q.put(("progress_reset", "Резервная копия…"))
                bprog = self._progress_cb("Резервная копия")
                bres = read_flash(session.client, size=MT35E_FLASH_SIZE, method="auto", progress=bprog)
                bimg = FirmwareImage(data=bres.data)
                bimg.write_atomic(bp)
                lines.append(
                    f"Резервная копия: {bp} ({format_size(len(bres.data))}, база {bres.base:#010x}, метод {bres.method})"
                )
                if base is None:
                    base = bres.base
            if base is None:
                if real:
                    raise FlashError("адрес записи неизвестен: укажите его вручную (поле «Адрес»)")
                base = 0x80000000

            self.q.put(("progress_reset", "Запись FLASH…"))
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
            lines.append(f"Запись завершена: метод {method}, адрес {base:#010x}")

            if not do_verify:
                lines.append("Проверка после записи отключена.")
                return "\n".join(lines)
            self.q.put(("progress_reset", "Проверка…"))
            vprog = self._progress_cb("Проверка")
            vres = read_flash(session.client, size=img.size, base=base, method="auto", progress=vprog)
            read_img = FirmwareImage(data=vres.data)
            diffs = img.compare(read_img)
            if not diffs and img.size == read_img.size:
                lines.append("ПРОВЕРКА ПРОЙДЕНА: записанное совпадает с файлом побайтно.")
            else:
                total = sum(e - s for s, e, _a, _b in diffs)
                lines.append(f"ПРОВЕРКА НЕ ПРОЙДЕНА: {len(diffs)} диапазон(ов), {total} байт различий")
                for start, end, va, vb in diffs[:10]:
                    lines.append(f"  {start:#08x}..{end - 1:#08x}: файл {va:#04x}, ЭБУ {vb:#04x}")
            return "\n".join(lines)

        self._spawn("write", work)

    def _on_ask_force(self) -> None:
        # The worker has finished with an error-like condition; ask the user.
        if messagebox.askyesno(
            "ЭБУ не опознан",
            "ЭБУ не опознан как MT35E/Delphi по идентификаторам 1A 80/81/82/90.\n"
            "Всё равно продолжить экспериментальную запись на свой риск?",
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
                messagebox.showerror("Ошибка", str(exc))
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
            self.voltage_var.set(f"Питание: {mv / 1000.0:.2f} В" if mv else "Питание: —")
            self.conn_status_var.set(
                f"Подключено: {summary}" + ("  [СИМУЛЯТОР]" if s.simulated else f"  ({s.port_name})")
            )
            self.ecu_status_var.set("ЭБУ: K-line инициализирован")
            if warn:
                self._append_log(f"WARNING: {warn}")
                self.conn_status_var.set(self.conn_status_var.get() + f"  |  {warn}")
            self._append_log(
                f"K-line ISO 14230 запущен. Key bytes: {format_hex(s.client.last_key_bytes or b'') or '—'}"
            )
            self._append_log(
                "Сессия удерживается автоматически (TesterPresent 3E в простое); "
                "если ЭБУ всё же сбросил связь по S2, безопасный запрос сам переоткроет её (81)."
            )
            self.progress_text_var.set("Подключено")
            self.live_status_var.set("Подключено; нажмите «Запустить Live данные» (21 01, только чтение).")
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
            tail = "" if self._unlock_reset_requested else " (сброс 11 01 отключён пользователем)"
            self.progress_text_var.set("SecurityAccess подтверждён")
            self._update_actions()
            self._append_text(
                self.unlock_text,
                f"[OK] Проверка SecurityAccess завершена успешно: ключ {key_hex} принят{tail}.",
            )
            self._append_log(f"unlock: SecurityAccess подтверждён, ключ {key_hex}{tail}.")
        elif name == "preflight":
            self.ecu_progress.stop()
            self.busy = False
            self.busy_name = ""
            rep = result if isinstance(result, PreflightReport) else None
            if rep is not None:
                self._set_text(self.preflight_text, "\n".join(rep.lines))
                self.progress_text_var.set(
                    "Pre-flight пройден (образ/питание/ЭБУ)" if rep.ok else "Pre-flight: есть замечания — см. вкладку"
                )
                self._append_log(
                    f"Pre-flight: {'безопасные проверки пройдены' if rep.ok else 'не всё готово (см. вкладку «Прошивка MT35E»)'}."
                )
            self._update_actions()
        elif name in ("read", "verify"):
            self.busy = False
            self.busy_name = ""
            self.progress_var.set(100.0)
            self.progress_text_var.set("Готово")
            self._update_actions()
            self._append_log(str(result))
            title = "Чтение завершено" if name == "read" else "Сверка завершена"
            ok = True if name == "read" else str(result).startswith("СВЕРКА ПРОЙДЕНА")
            (messagebox.showinfo if ok else messagebox.showwarning)(title, str(result))
        elif name == "write":
            self.busy = False
            self.busy_name = ""
            self.progress_var.set(100.0)
            self.progress_text_var.set("Готово")
            self._update_actions()
            text = str(result)
            self._append_log(text)
            self.progress_text_var.set("Запись завершена — см. журнал")
            if "ПРОВЕРКА НЕ ПРОЙДЕНА" in text:
                messagebox.showwarning("Запись: проверка не пройдена", text)
            else:
                messagebox.showinfo("Запись завершена", text)
        elif name == "raw":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            if result is not None:
                self._append_log(f"Ответ: {format_hex(result)}")  # type: ignore[arg-type]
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
            self.live_status_var.set(f"Остановлено · сэмплов: {samples} · ошибок: {errors}")
            self.progress_text_var.set(f"Live данные: остановлено ({samples} сэмплов)")
            extra = f", CSV: {csv_str}" if csv_str else ""
            self._append_log(f"[OK] Live данные: {samples} сэмплов, ошибок: {errors}{extra} — выполнено")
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
        if name == "live":
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self.live_status_var.set(f"Ошибка Live данных: {message}")
            self.progress_text_var.set("Live данные: ошибка")
            self._append_log(f"ОШИБКА (live): {message}")
            messagebox.showerror("Ошибка Live данных", message)
            return
        if name in ("unlock", "preflight"):
            try:
                self.ecu_progress.stop()
            except Exception:
                pass
            self.busy = False
            self.busy_name = ""
            self._update_actions()
            self._append_log(f"ОШИБКА ({name}): {message}")
            self.progress_text_var.set("Ошибка — подробности в журнале")
            if name == "unlock":
                self._append_text(self.unlock_text, f"[ОШИБКА] {message}")
                title = "Ошибка SecurityAccess"
            else:
                self._append_text(self.preflight_text, f"[ОШИБКА] {message}")
                title = "Ошибка pre-flight"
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
        self._append_log(f"ОШИБКА ({name}): {message}")
        self.progress_text_var.set("Ошибка — подробности в журнале")
        self.notebook.select(self.tab_log)
        messagebox.showerror("Ошибка", message)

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
            messagebox.showerror("Неверный hex", str(exc))
            return
        if not req:
            return
        guard = terminal_guard(req)
        if guard is not None and not self.expert_var.get():
            if not messagebox.askyesno(guard.title, guard.message, icon="warning"):
                self._append_log(f"Терминал: запрос {format_hex(req)} отменён (не подтверждён).")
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

    def _on_cancel(self) -> None:
        if self.busy_name in ("read", "verify"):
            self.cancel_event.set()
            self.progress_text_var.set("Отмена…")
            self._append_log("Запрошена отмена операции.")

    # ------------------------------------------------------------------
    # Window close
    # ------------------------------------------------------------------
    def _on_close(self) -> None:
        if self.busy:
            if not messagebox.askyesno("Идёт операция", "Операция ещё выполняется. Всё равно закрыть программу?"):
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
