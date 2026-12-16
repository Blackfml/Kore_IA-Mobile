"""Fetch and verify the pinned official Aether v2.4.0 WARP binaries (Windows & Linux)."""
from __future__ import annotations

import argparse
import hashlib
import io
import os
from pathlib import Path
import tarfile
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[2]
AETHER_VERSION = "v2.4.0"

TARGETS: dict[str, dict[str, str]] = {
    "windows": {
        "url": f"https://github.com/CluvexStudio/Aether/releases/download/{AETHER_VERSION}/aether-windows-x86_64.zip",
        "archive_sha256": "21b1444628d37121e873878e2eddd7932215418af1a2a12470caee5809026f1a",
        "archive_kind": "zip",
        "member": "aether.exe",
        "binary": "assets/aether.exe",
        "checksum": "assets/aether.sha256",
    },
    "linux": {
        "url": f"https://github.com/CluvexStudio/Aether/releases/download/{AETHER_VERSION}/aether-linux-x86_64.tar.gz",
        "archive_sha256": "975e4efd46613ad51b7c62b2f5a73fc34fd9661cc15ed273ab816341bfcc2fd1",
        "archive_kind": "tar.gz",
        "member": "aether",
        "binary": "assets/aether",
        "checksum": "assets/aether-linux.sha256",
    },
}


def _read_expected_sha(sha_path: Path) -> str | None:
    if not sha_path.is_file():
        return None
    for line in sha_path.read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if clean and not clean.startswith("#"):
            tok = clean.split()[0].strip().lower()
            if len(tok) == 64:
                return tok
    return None


def _extract_member(archive_bytes: bytes, kind: str, member_name: str) -> bytes:
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            matches = [
                n for n in zf.namelist()
                if n.replace("\\", "/").rsplit("/", 1)[-1] == member_name
            ]
            if len(matches) != 1:
                raise ValueError(f"ZIP oficial sem um único {member_name}: {matches}")
            return zf.read(matches[0])
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        matches_t = [
            m for m in tf.getmembers()
            if m.isfile() and m.name.rsplit("/", 1)[-1] == member_name
        ]
        if len(matches_t) != 1:
            raise ValueError(f"TAR oficial sem um único {member_name}: {[m.name for m in matches_t]}")
        extracted = tf.extractfile(matches_t[0])
        if extracted is None:
            raise ValueError(f"Falha ao extrair {member_name} do TAR oficial")
        return extracted.read()


def prepare_platform(platform_key: str, *, write_binary: bool = True) -> str:
    spec = TARGETS[platform_key]
    target = ROOT / spec["binary"]
    sha_file = ROOT / spec["checksum"]
    expected = _read_expected_sha(sha_file)

    if target.is_file() and expected:
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual == expected:
            print(f"{spec['member']} {AETHER_VERSION} já verificado ({platform_key}): {actual}")
            return actual

    req = Request(spec["url"], headers={"User-Agent": "Kore-Build/1.0"})
    with urlopen(req, timeout=180) as resp:
        archive = resp.read()
    arch_digest = hashlib.sha256(archive).hexdigest()
    if arch_digest != spec["archive_sha256"]:
        raise ValueError(
            f"SHA-256 incorreto para arquivo oficial Aether ({platform_key}): "
            f"esperado={spec['archive_sha256']} obtido={arch_digest}"
        )

    data = _extract_member(archive, spec["archive_kind"], spec["member"])
    bin_digest = hashlib.sha256(data).hexdigest()
    if expected and bin_digest != expected:
        raise ValueError(
            f"SHA-256 incorreto para {spec['binary']}: esperado={expected} obtido={bin_digest}"
        )
    if not expected:
        sha_file.parent.mkdir(parents=True, exist_ok=True)
        sha_file.write_text(f"{bin_digest}  {spec['member']}\n", encoding="utf-8", newline="\n")

    if write_binary:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if platform_key != "windows" and os.name != "nt":
            target.chmod(0o755)
    print(f"{spec['member']} {AETHER_VERSION} verificado ({platform_key}): {bin_digest}")
    return bin_digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform",
        choices=("auto", "windows", "linux", "all"),
        default="auto",
        help="plataforma alvo (default: auto)",
    )
    parser.add_argument(
        "--checksum-only-linux",
        action="store_true",
        help="no modo all em Windows, gera aether-linux.sha256 sem gravar binário ELF grande",
    )
    args = parser.parse_args()

    if args.platform == "all":
        prepare_platform("windows", write_binary=True)
        prepare_platform("linux", write_binary=not args.checksum_only_linux)
        return
    chosen = ("windows" if os.name == "nt" else "linux") if args.platform == "auto" else args.platform
    prepare_platform(chosen, write_binary=True)


if __name__ == "__main__":
    main()
