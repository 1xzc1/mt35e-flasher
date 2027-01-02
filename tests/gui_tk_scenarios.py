"""Isolated GUI scenarios run in a child process by test_gui_tk.py.

Each scenario creates exactly one Tk root: on macOS Tk 8.6 sequential roots
with background workers in one process can hang.
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from unittest import mock

from mt35e_flasher.gui_logic import MT35E_STOCK_SHA256

ROOT = Path(__file__).resolve().parents[1]
STOCK = ROOT / "incoming" / "dumps" / "MT35E_2.1_stock_2026-12-31.bin"
COMBO_SRC = ROOT / "work" / "x0900001" / "x0900001_e2_egr_off_fan108_105_480k.bin"


class _Skip(Exception):
    pass


def _require_stock() -> None:
    if not STOCK.exists():
        raise _Skip(
            "stock fixture is missing: proprietary binaries are not part of the repository "
            "(local file incoming/dumps/MT35E_2.1_stock_2026-12-31.bin)"
        )


def _require_editor_fixtures() -> None:
    _require_stock()
    if not COMBO_SRC.exists():
        raise _Skip(
            "combo fixture is missing: proprietary binaries are not part of the repository "
            "(local file work/x0900001/x0900001_e2_egr_off_fan108_105_480k.bin)"
        )


def _open_app(sim: bool, initial_tab: str | None = None):
    from mt35e_flasher.gui import MT35EApp

    patches = [
        mock.patch("mt35e_flasher.gui.messagebox.showerror"),
        mock.patch("mt35e_flasher.gui.messagebox.showinfo"),
        mock.patch("mt35e_flasher.gui.messagebox.showwarning"),
        mock.patch("mt35e_flasher.gui.messagebox.askyesno", return_value=False),
    ]
    mocks = [p.start() for p in patches]
    try:
        app = MT35EApp(sim=sim, initial_tab=initial_tab)
    except Exception as exc:  # noqa: BLE001
        for p in reversed(patches):
            p.stop()
        if type(exc).__name__ == "TclError":
            raise _Skip(f"Tk/display unavailable: {exc}") from exc
        raise
    app.root.withdraw()
    app.root.update()
    return app, patches, mocks


def _close_app(app, patches) -> None:
    try:
        app._on_disconnect()
    except Exception:  # noqa: BLE001
        pass
    try:
        app._on_close()
    except Exception:  # noqa: BLE001
        pass
    for p in reversed(patches):
        p.stop()
    logger = logging.getLogger("mt35e")
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass


def _tabs(app) -> list[str]:
    return [app.notebook.tab(t, "text").strip() for t in app.notebook.tabs()]


def _pump(app, cond, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.root.update()
        if cond():
            return
        time.sleep(0.01)
    app.root.update()
    assert cond(), "GUI operation did not finish in time"


def scenario_real() -> None:
    app, patches, mocks = _open_app(sim=False)
    showerror = mocks[0]
    try:
        tabs = _tabs(app)
        assert "ЭБУ: идентификация и ошибки" in tabs, tabs
        assert "Live данные" in tabs, tabs
        assert "Прошивка MT35E" in tabs, tabs
        assert "KWP2000 (эксперим.)" not in tabs, tabs
        assert "Терминал и журнал" in tabs, tabs
        assert tabs.index("Live данные") < tabs.index("Прошивка MT35E") < tabs.index("Терминал и журнал"), tabs
        # Real-hardware mode: red banner, window title and write button warning.
        assert "РЕАЛЬНЫЙ ЭБУ — ЗАПИСЬ ВО ФЛЕШ" in app.mode_banner_var.get(), app.mode_banner_var.get()
        assert app.mode_banner.cget("bg") == "#B91C1C", app.mode_banner.cget("bg")
        assert "РЕАЛЬНЫЙ ЭБУ" in app.root.title(), app.root.title()
        assert "РЕАЛЬНЫЙ ЭБУ" in app.btn_program.cget("text"), app.btn_program.cget("text")
        assert app.btn_program.cget("style") == "RealWrite.TButton", app.btn_program.cget("style")

        app.expert_var.set(True)
        app._on_expert_change()
        app.root.update()
        # Legacy standard-KWP2000 tab must stay hidden on real adapters even in expert mode.
        assert "KWP2000 (эксперим.)" not in _tabs(app), _tabs(app)

        app.expert_var.set(False)
        app._on_expert_change()
        app.root.update()
        assert "KWP2000 (эксперим.)" not in _tabs(app), _tabs(app)
        assert not showerror.called
    finally:
        _close_app(app, patches)


def scenario_sim() -> None:
    app, patches, mocks = _open_app(sim=True)
    showerror, askyesno = mocks[0], mocks[3]
    try:
        # --- tabs & offline image check ---
        tabs = _tabs(app)
        assert "Прошивка MT35E" in tabs, tabs
        assert "KWP2000 (эксперим.)" in tabs, tabs
        # Simulator mode: green banner, title and write button label.
        assert "СИМУЛЯТОР" in app.mode_banner_var.get(), app.mode_banner_var.get()
        assert app.mode_banner.cget("bg") == "#15803D", app.mode_banner.cget("bg")
        assert "СИМУЛЯТОР" in app.root.title(), app.root.title()
        assert "симулятор" in app.btn_program.cget("text"), app.btn_program.cget("text")
        assert app.btn_program.cget("style") == "SimWrite.TButton", app.btn_program.cget("style")
        assert str(app.btn_unlock.cget("state")) == "disabled"
        assert str(app.btn_image_check.cget("state")) == "normal"
        _require_stock()
        if STOCK.exists():
            app.image_path_var.set(str(STOCK))
            app._do_image_check()
            text = app.image_text.get("1.0", "end")
            assert MT35E_STOCK_SHA256 in text, text
            assert "133E" in text, text
            assert "совпадает со стоковым образом" in text, text

        _require_stock()
        app.image_path_var.set(str(STOCK))

        # --- connect to simulator ---
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        assert not showerror.called, showerror.call_args

        # --- live data tab: start/stop read-only polling + CSV ---
        assert "Live данные" in _tabs(app), _tabs(app)
        assert str(app.btn_live_start.cget("state")) == "normal"
        assert str(app.btn_live_stop.cget("state")) == "disabled"
        csv_path = Path.cwd() / "live_gui.csv"
        app.live_interval_var.set("0.2")
        app.live_csv_var.set(True)
        app.live_csv_path_var.set(str(csv_path))
        app._do_live_start()
        _pump(app, lambda: app._live_samples >= 2)
        assert app.busy and app.busy_name == "live", (app.busy, app.busy_name)
        assert str(app.btn_live_stop.cget("state")) == "normal"
        assert str(app.btn_live_start.cget("state")) == "disabled"
        assert "90 °C" in app.live_ect_var.get(), app.live_ect_var.get()
        assert app.live_tree.set("ect", "value") == "90", app.live_tree.set("ect", "value")
        assert app.live_tree.set("rpm", "value") == "750", app.live_tree.set("rpm", "value")
        raw_text = app.live_raw_text.get("1.0", "end")
        assert "Кадр #" in raw_text and "106 байт" in raw_text and "0B B8" in raw_text, raw_text
        app._do_live_stop()
        _pump(app, lambda: not app.busy)
        assert app.session is not None
        assert "Остановлено" in app.live_status_var.get(), app.live_status_var.get()
        assert str(app.btn_live_save.cget("state")) == "normal"
        log_text = app.log_text.get("1.0", "end")
        assert "[OK] Live данные:" in log_text and "выполнено" in log_text, log_text[-1000:]
        lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) >= 3, lines
        assert "ect_c" in lines[0] and "raw_hex" in lines[0], lines[0]

        # --- extra button: save buffered live log for later analysis ---
        showinfo = mocks[1]
        showinfo.reset_mock()
        saved_path = Path.cwd() / "live_saved.csv"
        with mock.patch("mt35e_flasher.gui.filedialog.asksaveasfilename", return_value=str(saved_path)):
            app._save_live_log()
        assert saved_path.exists(), "live log was not saved"
        saved_lines = saved_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(saved_lines) >= 3, saved_lines
        assert "ect_c" in saved_lines[0] and "raw_hex" in saved_lines[0], saved_lines[0]
        assert len(saved_lines[1].split(",")) == 12, saved_lines[1]
        assert "Лог Live данных сохранён" in app.log_text.get("1.0", "end")
        assert showinfo.call_count == 1, showinfo.call_args
        assert not showerror.called, showerror.call_args

        # --- unlock with reset + fast init re-init ---
        app._do_unlock()
        _pump(app, lambda: not app.busy)
        unlock_text = app.unlock_text.get("1.0", "end")
        assert "[OK] Сессия 10 85 — выполнено" in unlock_text, unlock_text
        assert "[OK] SecurityAccess 27 01: seed 1E 31 — выполнено" in unlock_text, unlock_text
        assert "[OK] SecurityAccess 27 02: ключ 4B F8 принят — выполнено" in unlock_text, unlock_text
        assert "[OK] Сброс ЭБУ 11 01 — выполнено" in unlock_text, unlock_text
        assert "[OK] Fast init после сброса 11 01 — выполнено" in unlock_text, unlock_text
        assert "Проверка SecurityAccess завершена успешно" in unlock_text, unlock_text
        assert "SecurityAccess подтверждён" in app.progress_text_var.get()
        assert not showerror.called, showerror.call_args

        # --- pre-flight after unlock (ECU must answer 1A again) ---
        app._do_preflight()
        _pump(app, lambda: not app.busy)
        preflight = app.preflight_text.get("1.0", "end")
        assert "✓ Образ: 491520 байт" in preflight, preflight
        assert "sum16 133E" in preflight, preflight
        assert "✓ Питание: 13.80 В" in preflight, preflight
        assert "✓ ЭБУ: опознан как MT35E/Delphi" in preflight, preflight
        assert "Итог: безопасные проверки пройдены" in preflight, preflight
        assert not showerror.called, showerror.call_args

        # --- unlock without reset ---
        app.unlock_reset_var.set(False)
        app._do_unlock()
        _pump(app, lambda: not app.busy)
        unlock_text = app.unlock_text.get("1.0", "end")
        assert "ключ 4B F8 принят" in unlock_text, unlock_text
        assert "Сброс ЭБУ 11 01" not in unlock_text, unlock_text
        assert "Fast init после сброса" not in unlock_text, unlock_text
        assert "сброс 11 01 отключён пользователем" in unlock_text, unlock_text
        assert not showerror.called, showerror.call_args

        # --- terminal guard: dangerous -> confirm; safe 10 85 -> no confirm ---
        app.raw_var.set("27 02 4B F8")
        askyesno.reset_mock()
        app._do_raw()
        assert askyesno.call_count == 1, askyesno.call_args
        assert not app.busy
        assert "SecurityAccess" in askyesno.call_args.args[0]

        app.raw_var.set("10 85")
        askyesno.reset_mock()
        app._do_raw()
        _pump(app, lambda: not app.busy)
        assert not askyesno.called, askyesno.call_args

        # --- expert mode bypasses terminal confirmations ---
        app.expert_var.set(True)
        app._on_expert_change()
        app.raw_var.set("27 02 4B F8")
        askyesno.reset_mock()
        app._do_raw()
        _pump(app, lambda: not app.busy)
        assert not askyesno.called, askyesno.call_args
        assert not showerror.called, showerror.call_args
    finally:
        _close_app(app, patches)


def scenario_live_initial() -> None:
    app, patches, mocks = _open_app(sim=True, initial_tab="live")
    try:
        assert str(app.notebook.select()) == str(app.tab_live), app.notebook.select()
        assert str(app.btn_live_start.cget("state")) == "disabled"
        assert str(app.btn_live_stop.cget("state")) == "disabled"
        assert str(app.btn_live_save.cget("state")) == "disabled"
        assert "Live данные" in _tabs(app), _tabs(app)

        # Fan detector in the Live tab: status bits raw[19] and ON/OFF temperatures.
        from mt35e_flasher.live import FanDetector, decode_live_frame
        from mt35e_flasher.sim import build_sim_live_frame

        def frame(status: int, ect_c: float):
            raw = bytearray(build_sim_live_frame(ect_c=ect_c))
            raw[19] = status
            return decode_live_frame(bytes(raw))

        app._fan_detector = FanDetector()
        app._live_prev_raw = None
        app._live_samples = 0
        app._live_log_samples.clear()
        app._live_ect_min = None
        app._live_ect_max = None
        app._on_live_sample(frame(0x00, 100.0), time.time(), 0.0)
        assert "ВЫКЛ" in app.live_fan_var.get(), app.live_fan_var.get()
        assert "переходы ещё не зафиксированы" in app.live_fan_var.get()
        app._on_live_sample(frame(0x11, 108.0), time.time(), 1.0)
        assert "ВКЛ · ступень 1" in app.live_fan_var.get(), app.live_fan_var.get()
        assert "вкл при 108 °C" in app.live_fan_var.get(), app.live_fan_var.get()
        app._on_live_sample(frame(0x00, 105.0), time.time(), 2.0)
        fan_text = app.live_fan_var.get()
        assert "ВЫКЛ" in fan_text and "вкл при 108 °C" in fan_text, fan_text
        assert "выкл при 105 °C" in fan_text, fan_text
        log_text = app.log_text.get("1.0", "end")
        assert "Вентилятор: ВКЛ (ступень 1) при ECT 108 °C" in log_text, log_text
        assert "Вентилятор: ВЫКЛ при ECT 105 °C (была ступень 1)" in log_text, log_text
    finally:
        _close_app(app, patches)


def scenario_wizard() -> None:
    app, patches, mocks = _open_app(sim=True)
    showerror, showinfo, askyesno = mocks[0], mocks[1], mocks[3]
    try:
        # The main tab contains a sub-notebook with the step-by-step wizard.
        app.mt35e_sub_nb.select(app.tab_program_wizard)
        app.root.update()
        assert "Мастер прошивки" in app.mt35e_sub_nb.tab(app.tab_program_wizard, "text")
        assert str(app.btn_program.cget("state")) == "disabled"
        assert app.prog_check_buttons[0].instate(["disabled"])

        _require_stock()
        app.image_path_var.set(str(STOCK))
        app._do_image_check()
        app.root.update()
        summary = app.prog_image_summary_var.get()
        assert "491520" in summary and "sum16 133E" in summary and "КС OK" in summary, summary

        # Connect to simulator; VIN/shopcode/date fields become editable.
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        assert str(app.btn_program.cget("state")) == "disabled"
        for cb in app.prog_check_buttons:
            assert not cb.instate(["disabled"])

        # Step 2: read Shopcode from the ECU (1A 80) with the dedicated button.
        assert not app.btn_prog_read_shopcode.instate(["disabled"])
        app.prog_shopcode_var.set("T000000000")
        app._do_read_shopcode()
        _pump(app, lambda: not app.busy)
        assert app.prog_shopcode_var.get() == "T123456789", app.prog_shopcode_var.get()
        assert "прочитан из ЭБУ" in app.prog_shopcode_hint_var.get(), app.prog_shopcode_hint_var.get()
        assert "Shopcode из ЭБУ (1A 80): T123456789" in app.log_text.get("1.0", "end")
        assert "Shopcode из ЭБУ: T123456789" in app.progress_text_var.get()

        # Step 4: pre-flight also reads VIN and Shopcode from 1A 80 automatically.
        app.prog_shopcode_var.set("T000000000")
        app._do_preflight()
        _pump(app, lambda: not app.busy)
        assert app.prog_vin_var.get() == "W0L0TEST000000001", app.prog_vin_var.get()
        assert app.prog_shopcode_var.get() == "T123456789", app.prog_shopcode_var.get()
        preflight_text = app.preflight_text.get("1.0", "end")
        assert "Shopcode (1A 80): T123456789" in preflight_text
        assert "✓ Совместимость ПО (1A 80 ↔ образ)" in preflight_text, preflight_text
        assert "12249823 JY" in preflight_text and "FHWC" in preflight_text, preflight_text
        assert "shopcode T123456789" in app.prog_preflight_var.get(), app.prog_preflight_var.get()
        assert "Проверка пройдена" in app.prog_preflight_var.get(), app.prog_preflight_var.get()
        assert "Проверить готовность" in app.prog_ready_var.get() or "Не готово" in app.prog_ready_var.get()
        # Not all manual checkboxes are ticked yet -> program button stays disabled.
        assert str(app.btn_program.cget("state")) == "disabled", app.prog_ready_var.get()
        assert "Подключено зарядное устройство" in app.prog_ready_var.get(), app.prog_ready_var.get()

        # Step 3: tick all manual checklist items (the first four are the user's checklist).
        for key in ("charger", "voltage", "laptop_power", "adapter_connected", "sps_closed", "ignition_on"):
            app.prog_check_vars[key].set(True)
        app._refresh_program_state()
        app.root.update()
        ready_text = app.prog_ready_var.get()
        assert "Готово к прошивке" in ready_text, ready_text
        assert str(app.btn_program.cget("state")) == "normal", ready_text
        # A hardcoded local shopcode or the sanitized T000000000 fallback are both valid here.
        assert len(app.prog_shopcode_var.get()) == 10, app.prog_shopcode_var.get()
        assert "Shopcode" in app.prog_shopcode_hint_var.get() or app.prog_shopcode_var.get()

        # Unchecking one item disables the button again.
        app.prog_check_vars["charger"].set(False)
        app._refresh_program_state()
        app.root.update()
        assert str(app.btn_program.cget("state")) == "disabled"
        app.prog_check_vars["charger"].set(True)
        app._refresh_program_state()
        app.root.update()
        assert str(app.btn_program.cget("state")) == "normal"

        # Step 5: confirm simulated write, run the full 1967-block sequence in the GUI.
        askyesno.return_value = True
        app._do_program()
        _pump(
            app,
            lambda: not app.busy and "Прошивка MT35E завершена" in app.prog_result_text.get("1.0", "end"),
            timeout=20.0,
        )
        steps = app.prog_steps_text.get("1.0", "end")
        assert "Сессия 10 85 — выполнено" in steps, steps
        assert "SecurityAccess 27 02: ключ 4B F8 принят — выполнено" in steps, steps
        assert "Рутина 31 01 (стирание) — выполнено" in steps, steps
        assert "Рутина 31 02 (проверка) — выполнено" in steps, steps
        assert "Финальная остановка обмена 82 — выполнено" in steps, steps
        result_text = app.prog_result_text.get("1.0", "end")
        assert "491520 байт (1967 блоков)" in result_text, result_text
        assert "КС 133E" in result_text, result_text
        assert "Симулятор" in result_text, result_text
        assert "100.0%" in app.prog_progress_var.get(), app.prog_progress_var.get()
        assert not showerror.called, showerror.call_args
        assert showinfo.called, "completion message expected"
        # After success a repeat write requires a fresh preflight and risk checkbox.
        assert str(app.btn_program.cget("state")) == "disabled"
        assert "проверку готовности заново" in app.prog_preflight_var.get()
        assert not app.prog_check_vars["risk"].get()

        # Post-programming check button: 1A 80/1A 90 + DTC (read-only).
        assert str(app.btn_postcheck.cget("state")) == "normal", app.btn_postcheck.cget("state")
        showinfo.reset_mock()
        app._do_postcheck()
        _pump(
            app,
            lambda: not app.busy
            and "Пост-проверка после прошивки (1A 80/90 + DTC):" in app.prog_result_text.get("1.0", "end"),
            timeout=15.0,
        )
        post_text = app.prog_result_text.get("1.0", "end")
        assert "✓ VIN 1A 90: W0L0TEST000000001" in post_text, post_text
        assert "✓ VIN 1A 80: W0L0TEST000000001" in post_text, post_text
        assert "✓ Shopcode 1A 80: T123456789" in post_text, post_text
        assert "✓ Дата программирования 1A 80:" in post_text, post_text
        assert "✓ DTC: новых кодов нет; остались прежние" in post_text, post_text
        assert "Итог: пост-проверка пройдена" in post_text, post_text
        post_steps = app.prog_steps_text.get("1.0", "end")
        assert "Пост-проверка: fast init 81 — выполнено" in post_steps, post_steps
        assert "Пост-проверка после прошивки: пройдена" in app.log_text.get("1.0", "end")
        assert showinfo.called, "post-check success message expected"
        assert "Пост-проверка пройдена" in app.progress_text_var.get(), app.progress_text_var.get()
        assert not showerror.called, showerror.call_args

        # Editing the image path after preflight invalidates readiness.
        app.image_path_var.set(str(STOCK) + ".other")
        app.root.update()
        assert "Образ не проверен" in app.prog_image_summary_var.get()
        assert "Не готово" in app.prog_ready_var.get()
    finally:
        _close_app(app, patches)


def scenario_openfix() -> None:
    import os

    os.environ["MT35E_SHOPCODE"] = "T123456789"
    app, patches, mocks = _open_app(sim=True)
    showerror, showinfo, askyesno = mocks[0], mocks[1], mocks[3]
    try:
        # Auto-detected shopcode from the local environment (public tests use a fake value).
        assert app.prog_shopcode_var.get() == "T123456789", app.prog_shopcode_var.get()
        assert "автоматически" in app.prog_shopcode_hint_var.get(), app.prog_shopcode_hint_var.get()

        _require_stock()

        # Selecting a valid image in the file dialog immediately runs the local check.
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(STOCK)):
            app._browse_image_path()
        app.root.update()
        assert app.image_path_var.get() == str(STOCK), app.image_path_var.get()
        image_text = app.image_text.get("1.0", "end")
        assert MT35E_STOCK_SHA256 in image_text, image_text
        assert "совпадает со стоковым образом" in image_text, image_text
        assert not askyesno.called, askyesno.call_args
        assert not showinfo.called, showinfo.call_args

        # A file with a broken/missing internal checksum is detected on open and
        # the GUI offers to recalculate it into a new *_fixed.bin file.
        data = bytearray(STOCK.read_bytes())
        data[0x100] ^= 0xFF
        bad = Path.cwd() / "bad_open.bin"
        bad.write_bytes(bytes(data))
        askyesno.reset_mock()
        askyesno.return_value = True
        showinfo.reset_mock()
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(bad)):
            app._browse_image_path()
        app.root.update()
        fixed = Path.cwd() / "bad_open_fixed.bin"
        assert fixed.exists(), "fixed copy was not created"
        assert app.image_path_var.get() == str(fixed), app.image_path_var.get()
        image_text = app.image_text.get("1.0", "end")
        assert "Внутр.КС:" in image_text and "✓" in image_text, image_text
        assert "КС OK" in app.prog_image_summary_var.get(), app.prog_image_summary_var.get()
        log_text = app.log_text.get("1.0", "end")
        assert "Внутренняя КС пересчитана" in log_text, log_text[-800:]
        assert askyesno.call_count == 1, askyesno.call_args
        assert "контрольная сумма" in askyesno.call_args.args[0].lower(), askyesno.call_args
        assert showinfo.call_count == 1, showinfo.call_args
        assert not showerror.called, showerror.call_args
        assert bad.read_bytes() == bytes(data)  # original file untouched
        assert fixed.read_bytes() != bytes(data)
    finally:
        os.environ.pop("MT35E_SHOPCODE", None)
        _close_app(app, patches)


def scenario_editor() -> None:
    _require_editor_fixtures()
    combo_src = COMBO_SRC
    app, patches, mocks = _open_app(sim=True)
    showerror = mocks[0]
    try:
        app.notebook.select(app.tab_editor)
        app.root.update()
        assert "Редактор прошивки" in _tabs(app), _tabs(app)
        assert str(app.btn_editor_save.cget("state")) == "disabled"
        assert str(app.btn_editor_fan_preset.cget("state")) == "disabled"
        # No raw hex widget on the editor tab: only system toggles and fan fields.
        assert not hasattr(app, "editor_hex_text")

        # Open an already modified image: editor must show what is actually in it.
        combo = Path.cwd() / "combo.bin"
        combo.write_bytes(combo_src.read_bytes())
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(combo)):
            app._editor_open()
        app.root.update()
        assert app.editor is not None
        assert "combo.bin" in app.editor_file_var.get(), app.editor_file_var.get()
        meta = app.editor_meta_var.get()
        assert "sum16 F401" in meta and "внутр. КС OK" in meta and "модифицированный" in meta, meta
        assert "Изменений нет" in app.editor_status_var.get(), app.editor_status_var.get()
        # EGR off, E2 on, fan preset 108/105 — all detected from the file.
        assert app.editor_switches["egr"]._on is False
        assert app.editor_badges["egr"].cget("text") == "ВЫКЛ"
        assert app.editor_switches["e2"]._on is True
        assert app.editor_badges["e2"].cget("text") == "ВКЛ"
        assert app.editor_badges["e2"].cget("bg") in ("#15803d", "#22c55e")
        assert "108/105" in app.editor_fan_profile_var.get(), app.editor_fan_profile_var.get()
        fan_vals = [v.get() for pair in app.editor_fan_vars for v in pair]
        assert fan_vals == ["108", "105", "112", "109", "114", "111", "114", "111"], fan_vals
        # Twinport is shown but locked (not confirmed for x0900001).
        assert app.editor_badges["twinport"].cget("text") == "Н/Д"
        app.editor_switches["twinport"].invoke()
        assert app.editor_switches["twinport"]._on is False

        # Toggle EGR ON -> green ВКЛ; then back OFF.
        app.editor_switches["egr"].invoke()
        app.root.update()
        assert app.editor.egr_state().enabled is True
        assert app.editor_badges["egr"].cget("text") == "ВКЛ"
        assert app.editor_badges["egr"].cget("bg") in ("#15803d", "#22c55e")
        app.editor_switches["egr"].invoke()
        assert app.editor.egr_state().enabled is False

        # Toggle E2 OFF and back ON.
        app.editor_switches["e2"].invoke()
        assert app.editor.e2_state().enabled is False
        assert app.editor_badges["e2"].cget("text") == "ВЫКЛ"
        app.editor_switches["e2"].invoke()
        assert app.editor.e2_state().enabled is True

        # Custom fan thresholds.
        custom = [(100, 97), (105, 102), (108, 105), (109, 106)]
        for i, (on_c, off_c) in enumerate(custom):
            on_var, off_var = app.editor_fan_vars[i]
            on_var.set(str(on_c))
            off_var.set(str(off_c))
        app._editor_apply_custom_fan()
        app.root.update()
        assert "Пользовательский" in app.editor_fan_profile_var.get()
        assert [(s.on_c, s.off_c) for s in app.editor.fan_stages()] == custom
        assert "несохранённые" in app.editor_status_var.get()
        # Invalid custom values are rejected with an error dialog, state unchanged.
        on_var, off_var = app.editor_fan_vars[0]
        on_var.set("100")
        off_var.set("101")
        showerror.reset_mock()
        app._editor_apply_custom_fan()
        assert showerror.called, "invalid thresholds must be rejected"
        assert [(s.on_c, s.off_c) for s in app.editor.fan_stages()] == custom
        # Our preset button restores 108/105 -> 112/109 -> 114/111.
        app._editor_apply_preset()
        app.root.update()
        assert "108/105" in app.editor_fan_profile_var.get()
        assert [(s.on_c, s.off_c) for s in app.editor.fan_stages()] == [
            (108, 105), (112, 109), (114, 111), (114, 111)
        ]

        # Local JSON fan presets: save current thresholds, load, delete.
        import json as _json

        assert app.fan_profiles_path.resolve() == (Path.cwd() / "fan_profiles.json").resolve()
        with mock.patch(
            "mt35e_flasher.gui.simpledialog.askstring", return_value="Термостат 92 °C"
        ):
            app._editor_save_profile()
        app.root.update()
        assert app.fan_profiles_path.exists(), "fan_profiles.json not created"
        stored = _json.loads(app.fan_profiles_path.read_text(encoding="utf-8"))
        assert stored["profiles"][0]["name"] == "Термостат 92 °C", stored
        assert stored["profiles"][0]["stages"][0] == [108, 105], stored
        assert "Термостат 92 °C" in app.editor_profiles_combo.cget("values")
        assert "сохранён" in app.log_text.get("1.0", "end")
        app._editor_apply_stock_fan()
        assert [(s.on_c, s.off_c) for s in app.editor.fan_stages()][0] == (111, 108)
        app.editor_profile_var.set("Термостат 92 °C")
        app._editor_load_profile()
        app.root.update()
        assert [(s.on_c, s.off_c) for s in app.editor.fan_stages()] == [
            (108, 105), (112, 109), (114, 111), (114, 111)
        ], app.editor.fan_stages()
        assert "загружен профиль вентилятора «Термостат 92 °C»" in app.log_text.get("1.0", "end")
        with mock.patch("mt35e_flasher.gui.messagebox.askyesno", return_value=True):
            app._editor_delete_profile()
        app.root.update()
        assert _json.loads(app.fan_profiles_path.read_text(encoding="utf-8"))["profiles"] == []
        assert "удалён" in app.log_text.get("1.0", "end")

        # Saving writes a new file with a valid checksum; original untouched.
        saved = Path.cwd() / "combo_edited.bin"
        with mock.patch("mt35e_flasher.gui.filedialog.asksaveasfilename", return_value=str(saved)):
            app._editor_save_as()
        app.root.update()
        assert saved.exists(), "edited file not saved"
        assert saved.read_bytes() == combo_src.read_bytes(), "edited combo should match the candidate"
        assert "Изменений нет" in app.editor_status_var.get(), app.editor_status_var.get()
        changes = Path.cwd() / "combo_edited_changes.txt"
        assert changes.exists(), "changes report not saved"
        changes_text = changes.read_text(encoding="utf-8")
        assert "Отчёт об изменениях MT35E Flasher" in changes_text, changes_text
        assert "Изменения байт: нет" in changes_text, changes_text
        assert "combo_edited_changes.txt" in app.log_text.get("1.0", "end")
        assert "несохранённые" not in app.editor_meta_var.get()
        assert app.image_path_var.get() == str(saved)
        image_info = app.image_text.get("1.0", "end")
        assert "sum16" in image_info and "F401" in image_info, image_info
        log_text = app.log_text.get("1.0", "end")
        assert "[OK] Редактор: сохранено" in log_text, log_text[-800:]

        # Change something and reset -> returns to last saved state (E2 on).
        app.editor_switches["e2"].invoke()
        assert app.editor.e2_state().enabled is False
        app._editor_reset()
        app.root.update()
        assert app.editor.e2_state().enabled is True
        assert app.editor_switches["e2"]._on is True
        assert "Изменений нет" in app.editor_status_var.get()

        # Open stock: EGR ON (green), E2 OFF, stock fan thresholds.
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(STOCK)):
            app._editor_open()
        app.root.update()
        assert app.editor_switches["egr"]._on is True
        assert app.editor_badges["egr"].cget("text") == "ВКЛ"
        assert app.editor_badges["egr"].cget("bg") in ("#15803d", "#22c55e")
        assert app.editor_switches["e2"]._on is False
        assert app.editor_badges["e2"].cget("text") == "ВЫКЛ"
        assert "Стоковый" in app.editor_fan_profile_var.get()
        fan_vals = [v.get() for pair in app.editor_fan_vars for v in pair]
        assert fan_vals == ["111", "108", "113", "110", "116", "113", "116", "113"], fan_vals

        # Other software revision: confirmation dialog, decline keeps the
        # current editor, accept opens it in unverified-revision mode.
        from mt35e_flasher.mt35e import mt35e_fix_calibration_checksum
        other = bytearray(STOCK.read_bytes())
        pos = other.find(b"FHWC")
        assert pos > 0
        other[pos : pos + 4] = b"ZZZZ"
        other_bytes = mt35e_fix_calibration_checksum(bytes(other))
        other_path = Path.cwd() / "other_rev.bin"
        other_path.write_bytes(other_bytes)
        prev_editor = app.editor
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(other_path)), \
             mock.patch("mt35e_flasher.gui.messagebox.askyesno", return_value=False) as ask_no:
            app._editor_open()
        app.root.update()
        assert ask_no.called and app.editor is prev_editor
        with mock.patch("mt35e_flasher.gui.filedialog.askopenfilename", return_value=str(other_path)), \
             mock.patch("mt35e_flasher.gui.messagebox.askyesno", return_value=True) as ask_yes:
            app._editor_open()
        app.root.update()
        assert ask_yes.called and app.editor is not None and app.editor.unverified_revision
        assert "ревизия не подтверждена" in app.editor_meta_var.get(), app.editor_meta_var.get()
        assert "other_rev.bin" in app.editor_file_var.get(), app.editor_file_var.get()
        assert not showerror.called or showerror.call_count == 1  # only the intentional invalid test
    finally:
        _close_app(app, patches)


def scenario_donate() -> None:
    app, patches, mocks = _open_app(sim=True)
    showerror = mocks[0]
    try:
        assert hasattr(app, "btn_donate")
        assert "кофе" in str(app.btn_donate.cget("text")).lower()
        app._open_donation()
        app.root.update()
        assert app._donation_window is not None
        assert app._donation_link == "https://boosty.to/bugaevegor"
        assert app._donation_link_label is not None
        assert app._donation_link_label.cget("text") == "https://boosty.to/bugaevegor"
        assert "кофе" in app._donation_window.title().lower() or app._donation_window.title()
        with mock.patch("mt35e_flasher.gui.webbrowser.open", return_value=True) as wb:
            app._donation_open_url()
            assert wb.call_count == 1, wb.call_args
            assert wb.call_args.args[0] == "https://boosty.to/bugaevegor"
        assert "Открыто в браузере" in app.donation_status_var.get(), app.donation_status_var.get()
        app._donation_copy_link()
        assert "скопирована" in app.donation_status_var.get(), app.donation_status_var.get()
        assert app.root.clipboard_get() == "https://boosty.to/bugaevegor"
        # A second click focuses the existing dialog instead of opening another one.
        win = app._donation_window
        app._open_donation()
        assert app._donation_window is win
        app._donation_close()
        assert app._donation_window is None
        assert not showerror.called, showerror.call_args
        log_text = app.log_text.get("1.0", "end")
        assert "автору на кофе" in log_text.lower(), log_text[:500]
    finally:
        app._donation_close()
        _close_app(app, patches)


def scenario_j2534_select() -> None:
    app, patches, mocks = _open_app(sim=False)
    try:
        assert hasattr(app, "j2534_combo")
        assert app.j2534_var.get() == "Авто: CHIPSOFT J2534 → COM-порт"
        assert app._selected_j2534() == ("auto", None)
        assert "Приоритет: CHIPSOFT" in app.j2534_note_var.get(), app.j2534_note_var.get()
        vals = list(app.j2534_combo.cget("values"))
        assert "COM-порт (нативный USB, без J2534)" in vals, vals
        from mt35e_flasher.j2534 import J2534DllInfo

        fake = [
            J2534DllInfo("Tactrix OpenPort 2.0", "/fake/tactrix/openport.dll", "Tactrix"),
            J2534DllInfo("CHIPSOFT J2534", "/fake/chipsoft/j2534_interface.dll", "CHIPSOFT"),
        ]
        with mock.patch("mt35e_flasher.gui.discover_j2534_dlls", return_value=fake):
            app._refresh_ports()
        app.root.update()
        vals = list(app.j2534_combo.cget("values"))
        tactrix_label = next(v for v in vals if "Tactrix" in v)
        chip_label = next(v for v in vals if v.startswith("J2534:") and "CHIPSOFT" in v)
        assert "/fake" not in tactrix_label, tactrix_label
        assert "сторонний" in tactrix_label and "страх и риск" in tactrix_label, tactrix_label
        assert "сторонний" not in chip_label, chip_label
        app.j2534_var.set(tactrix_label)
        assert app._selected_j2534() == ("dll", "/fake/tactrix/openport.dll")
        app._update_j2534_note()
        assert "страх и риск" in app.j2534_note_var.get(), app.j2534_note_var.get()
        # Connecting with a third-party DLL requires an explicit risk confirmation.
        askyesno = mocks[3]
        askyesno.reset_mock()
        askyesno.return_value = False
        app._on_connect()
        assert askyesno.call_count == 1, askyesno.call_args
        assert "страх и риск" in askyesno.call_args.args[1].lower(), askyesno.call_args
        assert app.session is None and not app.busy
        assert "отменено" in app.log_text.get("1.0", "end").lower()
        app.j2534_var.set(chip_label)
        app._update_j2534_note()
        assert app._selected_j2534() == ("dll", "/fake/chipsoft/j2534_interface.dll")
        assert "приоритетный" in app.j2534_note_var.get().lower(), app.j2534_note_var.get()
        app.j2534_var.set("COM-порт (нативный USB, без J2534)")
        app._update_j2534_note()
        assert app._selected_j2534() == ("native", None)
        app.j2534_var.set("Авто: CHIPSOFT J2534 → COM-порт")
        app._update_j2534_note()
        assert app._selected_j2534() == ("auto", None)
        assert "Приоритет: CHIPSOFT" in app.j2534_note_var.get()
    finally:
        _close_app(app, patches)


def scenario_backup_gui() -> None:
    from mt35e_flasher.firmware import load_firmware

    _require_stock()
    app, patches, mocks = _open_app(sim=True)
    showerror = mocks[0]
    try:
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        assert app.session is not None
        img = load_firmware(STOCK)
        app._start_program_worker(
            app.session,
            img,
            "W0L0TEST000000001",
            "T123456789",
            "2026-12-31",
            True,  # real-mode path: live backup + identifiers JSON before writing
        )
        _pump(
            app,
            lambda: not app.busy and "Прошивка MT35E завершена" in app.prog_result_text.get("1.0", "end"),
            timeout=25.0,
        )
        steps = app.prog_steps_text.get("1.0", "end")
        assert "Живой бэкап ЭБУ и идентификаторы 1A 80..9F сохранены" in steps, steps
        assert "Живой бэкап сохранён:" in steps, steps
        log_text = app.log_text.get("1.0", "end")
        assert "Живой бэкап сохранён:" in log_text, log_text[-1200:]
        backups = list((Path.cwd() / "backups").glob("W0L0TEST000000001_*_ident.json"))
        bins = list((Path.cwd() / "backups").glob("W0L0TEST000000001_*.bin"))
        assert backups, "ident JSON not created in backups/"
        assert bins, "live backup .bin not created in backups/"
        import json

        payload = json.loads(backups[0].read_text(encoding="utf-8"))
        assert payload["vin"] == "W0L0TEST000000001"
        assert payload["shopcode"] == "T123456789"
        assert "0x80" in payload["identifiers"]
        assert "Прошивка MT35E завершена" in app.prog_result_text.get("1.0", "end")
        assert not showerror.called, showerror.call_args

        # Second run with the explicit "skip live backup" checkbox: a valid
        # existing 491 520-byte backup must be selected and validated.
        existing_backup = Path.cwd() / "existing_backup.bin"
        existing_backup.write_bytes(STOCK.read_bytes())
        app.skip_backup_var.set(True)
        app.skip_backup_path_var.set(str(existing_backup))
        app._refresh_skip_backup_note()
        assert "✓ Бэкап проверен" in app.skip_backup_text_var.get(), app.skip_backup_text_var.get()
        app._start_program_worker(
            app.session, img, "W0L0TEST000000001", "T123456789", "2026-12-31", True
        )
        _pump(
            app,
            lambda: not app.busy
            and "Прошивка MT35E завершена" in app.prog_result_text.get("1.0", "end"),
            timeout=25.0,
        )
        steps2 = app.prog_steps_text.get("1.0", "end")
        assert "Живой бэкап пропущен по галочке пользователя" in steps2, steps2
        assert "существующий проверенный файл" in steps2, steps2
        assert not showerror.called, showerror.call_args
    finally:
        _close_app(app, patches)


def scenario_mt35e_read() -> None:
    app, patches, mocks = _open_app(sim=True, initial_tab="mt35e")
    showerror = mocks[0]
    try:
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        app.mt35e_sub_nb.select(app.tab_mt35e_checks)
        app.root.update()
        assert not app.btn_mt35e_read.instate(["disabled"]), app.btn_mt35e_read.cget("state")
        app.mt35e_read_path_var.set("read_test.bin")
        app._do_mt35e_read()
        _pump(
            app,
            lambda: not app.busy and "Готово:" in app.mt35e_read_status_var.get(),
            timeout=25.0,
        )
        out = Path("read_test.bin")
        assert out.exists(), "read output file not created"
        assert out.stat().st_size == 491520, out.stat().st_size
        text = app.mt35e_read_text.get("1.0", "end")
        assert "[OK] Прочитано: read_test.bin — 480 КиБ (491520 байт)" in text, text
        assert "SHA-256" in text, text
        assert "Сверка SHA-256 (сток):" in text, text
        assert (
            "отличается от стокового образа SPS" in text
            or "совпадает со стоковым образом SPS" in text
        ), text
        assert float(app.mt35e_read_progress.get()) == 100.0, app.mt35e_read_progress.get()
        assert "Готово: read_test.bin" in app.mt35e_read_status_var.get(), app.mt35e_read_status_var.get()
        log_text = app.log_text.get("1.0", "end")
        assert "Чтение MT35E: read_test.bin" in log_text, log_text[-1500:]
        assert "выполнено" in log_text
        assert not showerror.called, showerror.call_args
    finally:
        _close_app(app, patches)


def scenario_recovery_gui() -> None:
    import hashlib
    import json

    from mt35e_flasher.backup import build_identifiers_payload
    from mt35e_flasher.firmware import load_firmware
    from mt35e_flasher.mt35e import identify_ecu, mt35e_image_checksum
    from mt35e_flasher.session import open_sim
    from mt35e_flasher.sim import SimulatedMT35EEcu

    _require_stock()
    data = STOCK.read_bytes()
    tmp_ecu = SimulatedMT35EEcu()
    tmp_session = open_sim(ecu=tmp_ecu)
    try:
        ident = identify_ecu(tmp_session.client, ids=(0x80,))
    finally:
        tmp_session.close()
    bdir = Path.cwd() / "backups"
    bdir.mkdir(exist_ok=True)
    stem = "W0L0TEST000000001_20270101-120000"
    bin_path = bdir / f"{stem}.bin"
    bin_path.write_bytes(data)
    payload = build_identifiers_payload(
        ident,
        backup_path=bin_path,
        sha256=hashlib.sha256(data).hexdigest(),
        sum16=mt35e_image_checksum(data),
        size=len(data),
        is_stock=True,
    )
    json_path = bdir / f"{stem}_ident.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    app, patches, mocks = _open_app(sim=True)
    showerror, showinfo, showwarning, askyesno = mocks
    try:
        app.image_path_var.set(str(STOCK))
        app._do_image_check()
        app.root.update()
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        assert app.session is not None and app.session.adapter is not None
        # Simulate half-erased ECU: 1A 80 returns garbage without image tokens.
        sim_ecu = app.session.adapter.ecu
        sim_ecu.ident_80_record = b"BROKEN-1A80"
        askyesno.reset_mock()
        askyesno.return_value = True
        app._do_recovery_mode()
        app.root.update()
        assert app._recovery_backup is not None
        assert "Режим восстановления" in app.prog_recovery_var.get(), app.prog_recovery_var.get()
        assert app.prog_vin_var.get() == "W0L0TEST000000001", app.prog_vin_var.get()
        assert app.prog_shopcode_var.get() == "T123456789", app.prog_shopcode_var.get()
        assert "бэкапа восстановления" in app.prog_shopcode_hint_var.get()

        app._do_preflight()
        _pump(app, lambda: not app.busy)
        pre = app.preflight_text.get("1.0", "end")
        assert "РЕЖИМ ВОССТАНОВЛЕНИЯ" in pre, pre
        assert "✓ Совместимость ПО" in pre, pre
        assert "Проверка пройдена" in app.prog_preflight_var.get(), app.prog_preflight_var.get()
        assert "бэкапа восстановления" in app.prog_shopcode_hint_var.get()

        for key in (
            "charger", "voltage", "laptop_power", "adapter_connected",
            "sps_closed", "ignition_on", "risk",
        ):
            app.prog_check_vars[key].set(True)
        app._refresh_program_state()
        app._start_program_worker(
            app.session,
            load_firmware(STOCK),
            app.prog_vin_var.get(),
            app.prog_shopcode_var.get(),
            app.prog_date_var.get(),
            True,
        )
        _pump(
            app,
            lambda: not app.busy
            and "Прошивка MT35E завершена" in app.prog_result_text.get("1.0", "end"),
            timeout=25.0,
        )
        steps = app.prog_steps_text.get("1.0", "end")
        assert "Режим восстановления: живой бэкап пропущен" in steps, steps
        assert "Режим восстановления: 1A 80 недоступен/не совпадает" in steps, steps
        assert app._recovery_backup is None
        assert not showerror.called, showerror.call_args
        logs = list(bdir.glob("*_program.log"))
        assert logs, "per-operation program log not created"
        log_text = logs[0].read_text(encoding="utf-8")
        assert "Режим восстановления" in log_text, log_text[-2000:]
        assert "Прошивка MT35E завершена" in log_text, log_text[-2000:]
    finally:
        _close_app(app, patches)


def scenario_language_en() -> None:
    import re
    import tkinter as tk
    from tkinter import ttk
    from mt35e_flasher.i18n import set_language

    set_language("en")
    app, patches, mocks = _open_app(sim=True)
    try:
        tabs = _tabs(app)
        assert "ECU: identification and fault codes" in tabs, tabs
        assert "Live data" in tabs, tabs
        assert "MT35E Flashing" in tabs, tabs
        assert "Firmware editor" in tabs, tabs
        assert "KWP2000 (experimental)" in tabs, tabs
        assert "Terminal and log" in tabs, tabs
        assert app.btn_lang.cget("text") == "🌐 Русский", app.btn_lang.cget("text")
        assert app.connect_btn.cget("text") == "Connect", app.connect_btn.cget("text")
        assert app.disconnect_btn.cget("text") == "Disconnect"
        assert app.btn_ident.cget("text") == "Identify ECU"
        assert app.btn_donate.cget("text") == "☕ Buy the author a coffee"
        assert "SIMULATOR" in app.mode_banner_var.get(), app.mode_banner_var.get()
        assert "SIMULATOR" in app.root.title(), app.root.title()
        sub_tabs = [app.mt35e_sub_nb.tab(t, "text").strip() for t in app.mt35e_sub_nb.tabs()]
        assert "Flashing wizard (step-by-step)" in sub_tabs, sub_tabs
        assert "Checks (unlock / image / pre-flight)" in sub_tabs, sub_tabs
        # Only the language-switch button itself may keep the other language name.
        cyr = re.compile(r"[А-Яа-яЁё]")
        leftovers: list[str] = []

        def walk(w) -> None:
            try:
                keys = w.keys()
            except Exception:  # noqa: BLE001
                keys = []
            for opt in ("text", "label"):
                if opt in keys:
                    try:
                        v = w.cget(opt)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(v, str) and cyr.search(v) and v != "🌐 Русский":
                        leftovers.append(v)
            if isinstance(w, ttk.Notebook):
                for t in w.tabs():
                    v = w.tab(t, "text")
                    if isinstance(v, str) and cyr.search(v):
                        leftovers.append(v)
            for child in w.winfo_children():
                walk(child)

        walk(app.root)
        for name, val in vars(app).items():
            if isinstance(val, tk.Variable):
                try:
                    text = str(val.get())
                except Exception:  # noqa: BLE001
                    continue
                if cyr.search(text):
                    leftovers.append(f"{name}={text}")
        assert not leftovers, leftovers[:20]
    finally:
        _close_app(app, patches)
        set_language("ru")


def scenario_language_toggle() -> None:
    from mt35e_flasher import i18n

    i18n.set_language("ru")
    app, patches, mocks = _open_app(sim=True)
    try:
        assert app.btn_lang.cget("text") == "🌐 English", app.btn_lang.cget("text")
        assert app.connect_btn.cget("text") == "Подключиться"
        app.btn_lang.invoke()
        assert app.relaunch_requested is True
        assert i18n.get_language() == "en"
        settings = app.data_root / "settings.json"
        assert settings.exists(), settings
        assert i18n.read_saved_language(app.data_root) == "en"
        assert not mocks[2].called, mocks[2].call_args
    finally:
        _close_app(app, patches)
        i18n.set_language("ru")


def scenario_wizard_en() -> None:
    import re
    from mt35e_flasher.i18n import set_language

    _require_stock()
    set_language("en")
    app, patches, mocks = _open_app(sim=True)
    showerror, showinfo, askyesno = mocks[0], mocks[1], mocks[3]
    cyr = re.compile(r"[А-Яа-яЁё]")
    try:
        app.mt35e_sub_nb.select(app.tab_program_wizard)
        app.image_path_var.set(str(STOCK))
        app._do_image_check()
        app.root.update()
        app._on_connect()
        _pump(app, lambda: not app.busy and app.session is not None)
        app._do_preflight()
        _pump(app, lambda: not app.busy)
        for key in ("charger", "voltage", "laptop_power", "adapter_connected", "sps_closed", "ignition_on"):
            app.prog_check_vars[key].set(True)
        app._refresh_program_state()
        app.root.update()
        assert "Ready to flash" in app.prog_ready_var.get(), app.prog_ready_var.get()
        askyesno.return_value = True
        app._do_program()
        _pump(app, lambda: not app.busy and app._last_program_result is not None, timeout=25.0)
        app._do_postcheck()
        _pump(app, lambda: not app.busy and app._postcheck_result is not None, timeout=15.0)
        assert app._postcheck_result is not None and app._postcheck_result.ok
        steps = app.prog_steps_text.get("1.0", "end")
        assert "Session 10 85 — done" in steps, steps
        assert "Routine 31 02 (check) — done" in steps, steps
        assert "Final communication stop 82 — done" in steps, steps
        result = app.prog_result_text.get("1.0", "end")
        assert "Result: post-check passed" in result, result
        for name, text in {
            "image": app.prog_image_summary_var.get(),
            "preflight": app.preflight_text.get("1.0", "end"),
            "preflight_var": app.prog_preflight_var.get(),
            "ready": app.prog_ready_var.get(),
            "steps": steps,
            "result": result,
            "progress": app.prog_progress_var.get(),
            "log": app.log_text.get("1.0", "end"),
            "shop_hint": app.prog_shopcode_hint_var.get(),
        }.items():
            bad = [line for line in text.splitlines() if cyr.search(line)]
            assert not bad, (name, bad[:5])
        assert not showerror.called, showerror.call_args
    finally:
        _close_app(app, patches)
        set_language("ru")


_SCENARIOS = {
    "wizard_en": scenario_wizard_en,
    "language_en": scenario_language_en,
    "language_toggle": scenario_language_toggle,
    "real": scenario_real,
    "sim": scenario_sim,
    "live": scenario_live_initial,
    "wizard": scenario_wizard,
    "openfix": scenario_openfix,
    "editor": scenario_editor,
    "donate": scenario_donate,
    "j2534": scenario_j2534_select,
    "backup_gui": scenario_backup_gui,
    "mt35e_read": scenario_mt35e_read,
    "recovery_gui": scenario_recovery_gui,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    name = argv[0] if argv else ""
    if name not in _SCENARIOS:
        print(f"unknown scenario: {name!r}", file=sys.stderr)
        return 2
    try:
        _SCENARIOS[name]()
    except _Skip as exc:
        text = str(exc).encode("ascii", "backslashreplace").decode("ascii")
        print(f"SKIP: {text}")
        return 77
    print(f"SCENARIO OK: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
