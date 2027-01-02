"""Tests for the runtime localization layer (RU source -> EN catalog)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mt35e_flasher import i18n
from mt35e_flasher.cli import main


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = main(list(argv))
        except SystemExit as exc:  # argparse --help
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


class I18nCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.set_language("ru")

    def tearDown(self) -> None:
        i18n.set_language("ru")

    def test_russian_is_default_and_returns_source(self):
        self.assertEqual(i18n.get_language(), "ru")
        self.assertEqual(i18n.tr("Подключиться"), "Подключиться")
        self.assertEqual(i18n.tr("10 85 — выполнено"), "10 85 — выполнено")

    def test_english_exact_translation(self):
        i18n.set_language("en")
        self.assertEqual(i18n.get_language(), "en")
        self.assertEqual(i18n.tr("Подключиться"), "Connect")
        self.assertEqual(i18n.tr("Отключиться"), "Disconnect")
        self.assertEqual(i18n.tr("Сессия 10 85 — выполнено"), "Session 10 85 — done")
        self.assertEqual(
            i18n.tr("Понимаю: стирание FLASH и перепрошивка ЭБУ"),
            "I understand: FLASH erase and ECU reprogramming",
        )

    def test_english_template_translation(self):
        i18n.set_language("en")
        self.assertEqual(
            i18n.tr("Tkinter недоступен: no display"),
            "Tkinter unavailable: no display",
        )
        self.assertEqual(
            i18n.tr("Файл не найден: C:/tmp/x.bin"),
            "File not found: C:/tmp/x.bin",
        )
        self.assertEqual(
            i18n.tr("Шаг 3: отметьте «Charger connected»"),
            "Step 3: check “Charger connected”",
        )

    def test_unknown_string_falls_back_to_russian(self):
        i18n.set_language("en")
        src = "Совершенно неизвестная строка 123"
        self.assertEqual(i18n.tr(src), src)
        self.assertEqual(i18n.tr(""), "")

    def test_ascii_strings_are_not_modified(self):
        i18n.set_language("en")
        for s in ("10 85", "backups/file.bin", "ECU", "P0170"):
            self.assertEqual(i18n.tr(s), s)

    def test_invalid_language_rejected(self):
        with self.assertRaises(i18n.LanguageError):
            i18n.set_language("de")
        self.assertEqual(i18n.get_language(), "ru")

    def test_normalize_language_aliases(self):
        self.assertEqual(i18n.normalize_language("EN"), "en")
        self.assertEqual(i18n.normalize_language("english"), "en")
        self.assertEqual(i18n.normalize_language("ru"), "ru")
        self.assertIsNone(i18n.normalize_language("xx"))
        self.assertIsNone(i18n.normalize_language(None))

    def test_catalog_is_non_trivial(self):
        exact, templates = i18n.catalog_sizes()
        self.assertGreater(exact, 700)
        self.assertGreater(templates, 400)


class I18nSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.set_language("ru")
        self._env = os.environ.pop("MT35E_LANG", None)
        self._env2 = os.environ.pop("MT35E_LANGUAGE", None)

    def tearDown(self) -> None:
        i18n.set_language("ru")
        os.environ.pop("MT35E_LANG", None)
        os.environ.pop("MT35E_LANGUAGE", None)
        if self._env is not None:
            os.environ["MT35E_LANG"] = self._env
        if self._env2 is not None:
            os.environ["MT35E_LANGUAGE"] = self._env2

    def test_save_and_read_saved_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(i18n.read_saved_language(root))
            self.assertEqual(i18n.resolve_initial_language(root), "ru")
            i18n.save_language("en", data_root=root)
            self.assertEqual(i18n.read_saved_language(root), "en")
            self.assertEqual(i18n.resolve_initial_language(root), "en")
            data = json.loads((root / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(data["language"], "en")
            i18n.save_language("ru", data_root=root)
            self.assertEqual(i18n.resolve_initial_language(root), "ru")

    def test_env_overrides_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            i18n.save_language("ru", data_root=root)
            with mock.patch.dict(os.environ, {"MT35E_LANG": "en"}):
                self.assertEqual(i18n.resolve_initial_language(root), "en")
            with mock.patch.dict(os.environ, {"MT35E_LANG": "ru"}):
                i18n.save_language("en", data_root=root)
                self.assertEqual(i18n.resolve_initial_language(root), "ru")

    def test_invalid_env_falls_back_to_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            i18n.save_language("en", data_root=root)
            with mock.patch.dict(os.environ, {"MT35E_LANG": "de"}):
                self.assertEqual(i18n.resolve_initial_language(root), "en")


class CliLanguageTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.set_language("ru")
        self._env = os.environ.pop("MT35E_LANG", None)
        self._env2 = os.environ.pop("MT35E_LANGUAGE", None)

    def tearDown(self) -> None:
        i18n.set_language("ru")
        os.environ.pop("MT35E_LANG", None)
        os.environ.pop("MT35E_LANGUAGE", None)
        if self._env is not None:
            os.environ["MT35E_LANG"] = self._env
        if self._env2 is not None:
            os.environ["MT35E_LANGUAGE"] = self._env2

    def test_cli_postcheck_sim_english(self):
        rc, out, err = run_cli(
            "--lang", "en",
            "postcheck", "--sim",
            "--vin", "W0L0TEST000000001",
            "--shopcode", "T123456789",
            "--prog-date", "2026-12-31",
            "--baseline-dtc", "P0171,P0300,P0420",
        )
        self.assertEqual(rc, 0, err + out)
        self.assertIn("Result: post-check passed", out)
        self.assertIn("[OK] Verification passed — done", out)
        self.assertIn("no new codes", out)
        self.assertNotIn("Пост-проверка", out)
        self.assertNotRegex(out, r"[А-Яа-яЁё]")

    def test_cli_postcheck_sim_russian(self):
        rc, out, err = run_cli(
            "--lang", "ru",
            "postcheck", "--sim",
            "--vin", "W0L0TEST000000001",
            "--shopcode", "T123456789",
            "--prog-date", "2026-12-31",
            "--baseline-dtc", "P0171,P0300,P0420",
        )
        self.assertEqual(rc, 0, err + out)
        self.assertIn("Пост-проверка пройдена", out)

    def test_cli_lang_equals_form_and_finish_sim(self):
        rc, out, err = run_cli(
            "finish", "--lang=en", "--sim",
            "--vin", "W0L0TEST000000001",
            "--shopcode", "T000000000",
            "--prog-date", "2026-12-31",
            "--post-check",
            "--baseline-dtc", "P0171,P0300,P0420",
        )
        self.assertEqual(rc, 0, err + out)
        self.assertIn("MT35E programming completion", out)
        self.assertIn("Result: post-check passed", out)
        self.assertNotRegex(out, r"[А-Яа-яЁё]")

    def test_cli_lang_env_english_help(self):
        with mock.patch.dict(os.environ, {"MT35E_LANG": "en"}):
            rc, out, err = run_cli("--help")
        self.assertEqual(rc, 0, err)
        self.assertIn("launch the graphical interface", out)
        self.assertIn("interface and message language", out)
        self.assertNotRegex(out, r"[А-Яа-яЁё]")

    def test_cli_invalid_lang(self):
        rc, out, err = run_cli("--lang", "de", "info", "--sim")
        self.assertEqual(rc, 2)
        self.assertIn("неподдерживаемый язык", err)
        self.assertEqual(i18n.get_language(), "ru")


if __name__ == "__main__":
    unittest.main()
