"""Validate authored release metadata and prepare versions in a build checkout."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
CHANGELOG_PATH = Path("scripts/release/CHANGELOGS.json")


@dataclass(frozen=True)
class Release:
    version: str
    markdown: str

    @property
    def tag(self) -> str:
        return f"v{self.version}"


def load_release(path: Path) -> Release:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"version", "markdown"}:
        raise ValueError("CHANGELOGS.json deve conter apenas version e markdown")
    version, markdown = data["version"], data["markdown"]
    if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError("version deve usar MAJOR.MINOR.PATCH, sem prefixo v")
    if any(int(part) > 65535 for part in version.split(".")):
        raise ValueError("version excede o limite dos recursos Windows (65535 por componente)")
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError("markdown deve conter as notas escritas e revisadas da release")
    return Release(version, markdown)


def replace_once(text: str, pattern: str, value: str) -> str:
    result, count = re.subn(pattern, lambda _match: value, text, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"Metadado de versão ausente ou duplicado: {pattern}")
    return result


def prepare_build(root: Path, release: Release) -> None:
    common = root / "src/kore_common.py"
    resource = root / "packaging/windows/version_info.txt"
    source = replace_once(common.read_text(encoding="utf-8"), r'^VERSION = "[^"\r\n]+"$',
                          f'VERSION = "{release.version}"')
    windows = resource.read_text(encoding="utf-8")
    numeric = ", ".join((*release.version.split("."), "0"))
    for field in ("filevers", "prodvers"):
        windows = replace_once(windows, rf"{field}=\([0-9, ]+\)", f"{field}=({numeric})")
    for field in ("FileVersion", "ProductVersion"):
        windows = replace_once(windows, rf"u'{field}', u'[0-9.]+'", f"u'{field}', u'{release.version}.0'")
    # Validate every replacement before writing either file. No application imports.
    common.write_text(source, encoding="utf-8", newline="\n")
    resource.write_text(windows, encoding="utf-8", newline="\n")


def write_metadata(release: Release, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "notes.md").write_text(release.markdown, encoding="utf-8", newline="\n")
    (output / "CHANGELOGS.json").write_text(
        json.dumps({"version": release.version, "markdown": release.markdown}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--prepare-build", action="store_true", help="sincroniza versões no checkout de build")
    args = parser.parse_args()
    release = load_release(args.source / CHANGELOG_PATH)
    output = args.output_dir or args.source / "build/release"
    if args.prepare_build:
        prepare_build(args.source, release)
    write_metadata(release, output)
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"version={release.version}\ntag={release.tag}\n")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"# Kore {release.version}\n\nNotas de `{CHANGELOG_PATH.as_posix()}`:\n\n{release.markdown}\n")
    print(f"Versão: {release.version} | Tag: {release.tag} | Notas: {output / 'notes.md'}")


if __name__ == "__main__":
    main()
