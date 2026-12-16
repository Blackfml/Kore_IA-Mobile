"""Build the Linux backend and desktop AppImage (the default)."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

from backend import build_backend


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--appimage", action="store_true", help="gera o AppImage (padrão)")
    mode.add_argument("--backend-only", action="store_true", help="gera somente o backend")
    parser.add_argument("--skip-tests", action="store_true", help="omite os testes Python")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Este build requer Linux. No Windows use build_kore.ps1.")
    source = Path(__file__).resolve().parents[2]
    output = source / "dist"
    if args.backend_only:
        if not args.skip_tests:
            subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            str(source / "tests/common"), str(source / "tests/linux")], cwd=source, check=True)
        build_backend(source, output)
        print(f"Bundle gerado em {output / 'KoreSetup'} (mantenha o diretório completo)")
    else:
        command = [sys.executable, str(source / "scripts/build/appimage.py"),
                   "--source", str(source), "--output", str(output)]
        if args.skip_tests:
            command.append("--skip-tests")
        subprocess.run(command, cwd=source, check=True)


if __name__ == "__main__":
    main()
