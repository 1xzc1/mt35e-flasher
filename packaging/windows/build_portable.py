# -*- coding: utf-8 -*-
"""Build the standalone Windows portable package of MT35E Flasher (run on Windows).

Expected layout before running (this script is copied to C:\\mt35e_work\\build by the
deployment helper):
  C:\\mt35e_work\\build\\gui_entry.py, cli_entry.py, README_WINDOWS_RU.txt,
  README_WINDOWS_EN.txt, build_portable.py
  C:\\mt35e_work\\build\\files\\... (stock + candidates + reports)
  C:\\mt35e-flasher\\mt35e_flasher\\... (source)
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import sys
import zipfile

PY = sys.executable
BITS = struct.calcsize("P") * 8
print(f"Build Python: {sys.version.split()[0]} ({BITS}-bit)", flush=True)
if BITS == 32:
    print(
        "[!] 32-bit build: it can load only 32-bit J2534 DLLs. For 64-bit J2534 DLL support "
        "run this script with 64-bit Python 3.10 (x64 PyInstaller).",
        flush=True,
    )
SRC = r"C:\mt35e-flasher"
BUILD = r"C:\mt35e_work\build"
DIST = os.path.join(BUILD, "dist")
WORK = os.path.join(BUILD, "pyi")
SPEC = os.path.join(BUILD, "spec")
OUT = os.path.join(BUILD, "MT35E-Flasher-Windows")
ZIP = os.path.join(BUILD, "MT35E-Flasher-Windows-Portable.zip")


def run(args: list[str]) -> None:
    print(">", " ".join(args), flush=True)
    r = subprocess.run(args)
    if r.returncode:
        raise SystemExit(f"command failed: {r.returncode}")


def build(name: str, entry: str, windowed: bool) -> None:
    args = [
        PY,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        name,
        "--distpath",
        DIST,
        "--workpath",
        os.path.join(WORK, name),
        "--specpath",
        SPEC,
        "--paths",
        SRC,
        "--collect-submodules",
        "serial",
        "--hidden-import",
        "serial.tools.list_ports",
        "--hidden-import",
        "mt35e_flasher.i18n_en",
        "--exclude-module",
        "pytest",
        # Local build-time shopcode/donation override must never be embedded
        # into the public portable package.
        "--exclude-module",
        "mt35e_flasher.local_config",
    ]
    if windowed:
        args.append("--windowed")
    args.append(entry)
    run(args)


def verify_no_local_config() -> None:
    """Fail the build if the private local_config module got into GUI/CLI PYZ."""
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    for rel in ("GUI/MT35E-Flasher.exe", "CLI/MT35E-CLI.exe"):
        path = os.path.join(OUT, rel)
        arch = CArchiveReader(path)
        pyz_names = [n for n in arch.toc if n.endswith(".pyz") or "PYZ" in n]
        forbidden: list[str] = []
        for name in pyz_names:
            data = arch.extract(name)
            tmp = os.path.join(BUILD, "_verify_pyz.pyz")
            with open(tmp, "wb") as f:
                f.write(data)
            try:
                z = ZlibArchiveReader(tmp)
                forbidden.extend(m for m in z.toc if "local_config" in m.lower())
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        if forbidden:
            raise SystemExit(
                f"[!] forbidden local_config module in {rel}: {sorted(set(forbidden))}"
            )
    print("[OK] PYZ check: mt35e_flasher.local_config отсутствует в GUI/CLI")


def main() -> None:
    for p in (DIST, WORK, SPEC, OUT):
        if os.path.isdir(p):
            shutil.rmtree(p)
    os.makedirs(BUILD, exist_ok=True)

    build("MT35E-Flasher", os.path.join(BUILD, "gui_entry.py"), True)
    build("MT35E-CLI", os.path.join(BUILD, "cli_entry.py"), False)

    os.makedirs(OUT)
    shutil.copytree(os.path.join(DIST, "MT35E-Flasher"), os.path.join(OUT, "GUI"))
    shutil.copytree(os.path.join(DIST, "MT35E-CLI"), os.path.join(OUT, "CLI"))

    files_src = os.path.join(BUILD, "files")
    if os.path.isdir(files_src):
        shutil.copytree(files_src, os.path.join(OUT, "FILES"))

    for fn in ("README_WINDOWS_RU.txt", "README_WINDOWS_EN.txt"):
        shutil.copy2(os.path.join(BUILD, fn), os.path.join(OUT, fn))
    lic = os.path.join(SRC, "LICENSE")
    if os.path.isfile(lic):
        shutil.copy2(lic, os.path.join(OUT, "LICENSE"))

    # ASCII-only .bat files (codepage-independent)
    bats = {
        "MT35E-GUI.bat": '@echo off\r\nstart "" "%~dp0GUI\\MT35E-Flasher.exe" %*\r\n',
        "MT35E-Live.bat": '@echo off\r\nstart "" "%~dp0GUI\\MT35E-Flasher.exe" --tab live %*\r\n',
        "MT35E-CLI.bat": '@echo off\r\n"%~dp0CLI\\MT35E-CLI.exe" %*\r\n',
    }
    for fn, txt in bats.items():
        with open(os.path.join(OUT, fn), "w", encoding="ascii", newline="") as f:
            f.write(txt)

    verify_no_local_config()

    lines: list[str] = []
    for dp, _, fs in os.walk(OUT):
        for f in sorted(fs):
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, OUT).replace("\\", "/")
            if rel == "SHA256SUMS.txt":
                continue
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            lines.append(f"{h}  {rel}")
    with open(os.path.join(OUT, "SHA256SUMS.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(sorted(lines)) + "\n")

    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dp, _, fs in os.walk(OUT):
            for f in sorted(fs):
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, OUT)
                z.write(p, os.path.join("MT35E-Flasher-Windows", rel))

    print(f"[OK] built {OUT}")
    print(f"[OK] zip   {ZIP}  ({os.path.getsize(ZIP)} bytes)")


if __name__ == "__main__":
    main()
