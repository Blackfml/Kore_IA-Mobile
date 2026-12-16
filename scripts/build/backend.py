"""Shared backend packaging, independent of the environment manager."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys


def check_dependencies() -> None:
    try:
        import PyInstaller, psutil, PIL, curl_cffi  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            f"Dependência Python ausente: {exc}. Instale requirements.txt no Python selecionado."
        ) from exc


def build_backend(source: Path, output: Path) -> None:
    check_dependencies()
    prepare_aether = source / "scripts/release/prepare_aether.py"
    if prepare_aether.is_file():
        subprocess.run([sys.executable, str(prepare_aether), "--platform", "auto"], cwd=source, check=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", str(output), "--workpath", str(source / "build/pyinstaller"),
        str(source / "packaging/pyinstaller/Kore.spec"),
    ], cwd=source, check=True)
