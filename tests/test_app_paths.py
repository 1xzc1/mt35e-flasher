"""Tests for choosing a writable data root (portable Windows build)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mt35e_flasher import app_paths


class AppPathsTests(unittest.TestCase):
    def test_env_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "custom-data"
            with mock.patch.dict(os.environ, {app_paths.DATA_DIR_ENV: str(target)}):
                self.assertEqual(app_paths.resolve_data_root(), target)
            self.assertTrue(target.is_dir())

    def test_source_run_uses_cwd(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(app_paths.DATA_DIR_ENV, None)
                    with mock.patch.object(app_paths.sys, "frozen", False, create=True):
                        self.assertEqual(app_paths.resolve_data_root().resolve(), Path(tmp).resolve())
            finally:
                os.chdir(old)

    def test_frozen_uses_package_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "MT35E-Flasher-Windows"
            exe = pkg / "GUI" / "MT35E-Flasher.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(app_paths.DATA_DIR_ENV, None)
                with mock.patch.object(app_paths.sys, "frozen", True, create=True), mock.patch.object(
                    app_paths.sys, "executable", str(exe)
                ):
                    self.assertEqual(app_paths.resolve_data_root().resolve(), pkg.resolve())

    def test_frozen_falls_back_when_candidates_unwritable(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            exe = pkg / "CLI" / "MT35E-CLI.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            fallback = Path(tmp) / "fallback"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(app_paths.DATA_DIR_ENV, None)
                with mock.patch.object(app_paths.sys, "frozen", True, create=True), mock.patch.object(
                    app_paths.sys, "executable", str(exe)
                ), mock.patch.object(app_paths, "is_writable_dir", return_value=False), mock.patch.object(
                    app_paths, "_fallback_root", return_value=fallback
                ):
                    self.assertEqual(app_paths.resolve_data_root().resolve(), fallback.resolve())
            self.assertTrue(fallback.is_dir())

    def test_data_subdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = app_paths.data_subdir("backups", root=tmp)
            self.assertEqual(target.resolve(), (Path(tmp) / "backups").resolve())
            self.assertTrue(target.is_dir())


if __name__ == "__main__":
    unittest.main()
