"""Build the native Linux backend and official desktop into a type-2 AppImage.

Dependencies are supplied by the caller's environment.
The desktop is the pinned official binary (same composition used by flake.nix).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

from backend import build_backend, check_dependencies

def run(*args: str, **kwargs) -> None:
    subprocess.run(args, check=True, **kwargs)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(item: dict[str, str], cache: Path) -> Path:
    target = cache / item["sha256"]
    if not target.is_file() or sha256(target) != item["sha256"]:
        temporary = target.with_suffix(".download")
        run("curl", "--fail", "--location", "--retry", "3", "--output", str(temporary), item["url"])
        if sha256(temporary) != item["sha256"]:
            raise RuntimeError(f"Checksum incorreto: {item['url']}")
        temporary.replace(target)
    return target


def write_script(path: Path, text: str) -> None:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + text, encoding="utf-8")
    path.chmod(0o755)


def elf_paths(directory: Path):
    for path in directory.rglob("*"):
        if path.is_file():
            with path.open("rb") as stream:
                if stream.read(4) == b"\x7fELF":
                    yield path


def audit_elf(appdir: Path) -> dict:
    maximum = (0, 0)
    binaries = 0
    nix_links = []
    for path in elf_paths(appdir):
        binaries += 1
        info = subprocess.check_output(["readelf", "--debug-dump=no-follow-links", "-lWdV", str(path)], text=True)
        if "/nix/store/" in info:
            nix_links.append(str(path.relative_to(appdir)))
        versions = [tuple(map(int, version.split("."))) for version in re.findall(r"GLIBC_(\d+\.\d+)", info)]
        maximum = max(maximum, max(versions, default=(0, 0)))
    return {"elf_count": binaries, "max_glibc": ".".join(map(str, maximum)),
            "nix_linked_paths": nix_links, "cross_distro_verified": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("Only x86_64 is supported by the bundled usque binary")
    source = args.source.resolve()
    for tool in ("patchelf", "readelf", "dpkg-deb", "desktop-file-validate", "mksquashfs", "unsquashfs", "flock",
                 "curl", "tor", "bwrap", "xdotool", "dbus-send", "pactl"):
        if not shutil.which(tool):
            parser.error(f"Dependência ausente no PATH: {tool}; veja docs/build/appimage.md")
    try:
        check_dependencies()
    except RuntimeError as exc:
        parser.error(str(exc))
    work = source / "build/appimage"
    work.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)
    cache = work / "downloads"
    cache.mkdir(exist_ok=True)
    packaging = source / "packaging/appimage"
    inputs = json.loads((packaging / "inputs.json").read_text())
    sys.path.insert(0, str(source / "src"))
    from kore_common import VERSION

    if not args.skip_tests:
        run(sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            str(source / "tests/common"), str(source / "tests/linux"), cwd=source)
    # Fresh per-build workspace: never remove an existing caller-selected path.
    with tempfile.TemporaryDirectory(prefix="assembly-", dir=work) as temporary:
        assemble(source, args.output.resolve(), cache, inputs, Path(temporary), VERSION)


def assemble(source: Path, output_dir: Path, cache: Path, inputs: dict, build: Path, version: str) -> None:
    packaging = source / "packaging/appimage"
    library_path = os.environ.get("KORE_LIBRARY_PATH", "")
    loader = os.environ.get("KORE_ELF_INTERPRETER", "")
    if loader and not Path(loader).is_file():
        raise RuntimeError(f"KORE_ELF_INTERPRETER não existe: {loader}")
    appdir = build / "Kore.AppDir"
    appdir.mkdir()
    for rel in ["usr/bin", "usr/lib", "usr/share/licenses"]:
        (appdir / rel).mkdir(parents=True, exist_ok=True)
    desktop_deb = download(inputs["desktop"], cache)
    unpack = build / "desktop"
    run("dpkg-deb", "-x", str(desktop_deb), str(unpack))
    desktop = next(unpack.glob("opt/*/resources/app.asar")).parent.parent
    electron = appdir / "usr/lib/electron"
    shutil.copytree(desktop, electron, symlinks=True)
    runtime = electron / "ai.opencode"
    runtime.rename(electron / "kore-desktop")
    # A user-owned AppImage cannot provide a root-owned setuid helper. Chromium
    # uses the host's unprivileged user namespaces instead; do not disable its sandbox.
    (electron / "chrome-sandbox").unlink(missing_ok=True)
    resources = appdir / "usr/lib/opencode/resources"
    resources.parent.mkdir()
    (electron / "resources").rename(resources)
    # Keep this bundle's updater from selecting the upstream desktop packages.
    (resources / "app-update.yml").unlink(missing_ok=True)
    shim = electron / "resources/app"
    shim.mkdir(parents=True)
    # Upstream also resolves sidecars relative to the actual Electron executable.
    # Mirror the Nix composition using relative links that survive relocation.
    for resource in resources.iterdir():
        if resource.name != "app.asar":
            (electron / "resources" / resource.name).symlink_to(
                os.path.relpath(resource, electron / "resources"), target_is_directory=resource.is_dir())
    shutil.copy2(source / "kore_shim/main.js", shim / "main.js")
    shutil.copy2(source / "src/kore_loader.js", shim / "loader.js")
    (shim / "package.json").write_text((source / "kore_shim/package.json").read_text().replace("@version@", inputs["desktop_version"]))
    for path in elf_paths(electron):
        info = subprocess.check_output(["readelf", "-lWd", str(path)], text=True)
        if "INTERP" in info and loader:
            run("patchelf", "--set-interpreter", loader, str(path))
        if "DYNAMIC" in info or "Dynamic section" in info:
            run("patchelf", "--set-rpath", "$ORIGIN" + (":" + library_path if library_path else ""), str(path))
    build_backend(source, output_dir)
    shutil.copytree(output_dir / "KoreSetup", appdir / "usr/lib/kore", symlinks=True)
    write_script(appdir / "usr/bin/kore-setup", 'exec "$KORE_BUNDLE_ROOT/usr/lib/kore/KoreSetup" "$@"\n')
    for name, flag in [("kore-daemon", "--daemon"), ("kore-lane", "--lane"), ("kore-doctor", "--doctor")]:
        write_script(appdir / "usr/bin" / name,
                     'root="$(cd "$(dirname "$0")/../.." && pwd)"\n' + f'exec "$root/AppRun" {flag} "$@"\n')
    write_script(appdir / "usr/bin/opencode-desktop-kore",
                 'exec "$KORE_DESKTOP_RUNTIME" "$KORE_BUNDLE_ROOT/usr/lib/electron/resources/app" "$@"\n')
    for name in ["tor", "bwrap", "curl", "xdotool", "dbus-send", "pactl"]:
        binary = Path(shutil.which(name) or "")
        if not binary.is_file():
            raise RuntimeError(f"Ferramenta ausente no builder: {name}")
        target = binary.resolve()
        write_script(appdir / "usr/bin" / name,
                     f'exec "{target}" "$@"\n')
    shutil.copy2(packaging / "AppRun", appdir / "AppRun")
    (appdir / "AppRun").chmod(0o755)
    shutil.copy2(packaging / "kore.desktop", appdir / "kore.desktop")
    from PIL import Image
    Image.open(source / "assets/branding/app.ico").convert("RGBA").resize((256, 256)).save(appdir / "kore.png")
    shutil.copy2(appdir / "kore.png", appdir / ".DirIcon")
    # The upstream desktop already includes its Electron licenses.
    for license_file in source.glob("LICENSE*"):
        shutil.copy2(license_file, appdir / "usr/share/licenses" / license_file.name)
    manifest = {"version": version, "arch": "x86_64", "runtime": "native", "inputs": inputs,
                 "elf_audit": audit_elf(appdir),
                 "python": sys.version.split()[0]}
    (appdir / "bundle.json").write_text(json.dumps(manifest, indent=2) + "\n")
    digest = hashlib.sha256()
    for path in sorted(appdir.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(appdir)).encode())
            digest.update(sha256(path).encode())
    (appdir / "bundle.id").write_text(digest.hexdigest() + "\n")
    run("desktop-file-validate", str(appdir / "kore.desktop"))
    check_env = os.environ | {"XDG_DATA_HOME": str(build / "check-data")}
    run(str(appdir / "AppRun"), "--check-bundle", env=check_env)
    runtime_file = download(inputs["runtime"], cache)
    output = output_dir / f"Kore-{version}-x86_64.AppImage"
    staging = build / output.name
    filesystem = build / "payload.squashfs"
    run("mksquashfs", str(appdir), str(filesystem), "-noappend", "-all-root",
        "-comp", "zstd", "-no-progress", "-processors", "4")
    with staging.open("wb") as stream:
        for part in (runtime_file, filesystem):
            with part.open("rb") as contents:
                shutil.copyfileobj(contents, stream)
    staging.chmod(0o755)
    embedded_id = subprocess.check_output(["unsquashfs", "-cat", "-o", str(runtime_file.stat().st_size),
                                           str(staging), "bundle.id"], text=True).strip()
    if embedded_id != digest.hexdigest():
        raise RuntimeError("O bundle.id no AppImage não corresponde ao conteúdo montado")
    staging.replace(output)
    (output.with_suffix(".AppImage.sha256")).write_text(f"{sha256(output)}  {output.name}\n")
    manifest["bundle_id"] = digest.hexdigest()
    output.with_suffix(".AppImage.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"AppImage gerado: {output}", flush=True)


if __name__ == "__main__":
    main()
