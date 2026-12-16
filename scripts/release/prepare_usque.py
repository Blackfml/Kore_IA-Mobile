"""Fetch the pinned Windows WARP binary missing from a clean Git checkout."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[2]
URL = "https://github.com/Diniboy1123/usque/releases/download/v4.2.1/usque_4.2.1_windows_amd64.zip"
ARCHIVE_SHA256 = "f6f7f0a1a2bc9bcc15cf563ec1f892d00690a92c086b23ed3211b802209099e7"


def main() -> None:
    target = ROOT / "assets/usque.exe"
    expected = (ROOT / "assets/usque.sha256").read_text(encoding="utf-8").split()[0]
    if target.is_file():
        data = target.read_bytes()
    else:
        with urlopen(URL, timeout=120) as response:
            archive = response.read()
        if hashlib.sha256(archive).hexdigest() != ARCHIVE_SHA256:
            raise ValueError("SHA-256 incorreto para o ZIP oficial do usque Windows")
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = [name for name in bundle.namelist() if name.rsplit("/", 1)[-1] == "usque.exe"]
            if len(members) != 1:
                raise ValueError("ZIP oficial sem um único usque.exe")
            data = bundle.read(members[0])
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("SHA-256 incorreto para assets/usque.exe")
    if not target.exists():
        target.write_bytes(data)
    print(f"usque.exe v4.2.1 verificado: {expected}")


if __name__ == "__main__":
    main()
