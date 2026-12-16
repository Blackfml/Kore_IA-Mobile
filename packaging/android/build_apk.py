#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
PROJECT = PACKAGING.parents[1]
BUILD = PACKAGING / "build"
RES = PACKAGING / "res"
SRC_JAVA = PACKAGING / "src"
MANIFEST = PACKAGING / "AndroidManifest.xml"
DIST = PROJECT / "dist"
OUTPUT = DIST / "Kore.apk"
VERSION_CODE = 11
VERSION_NAME = "1.0.10"
TERMUX_PREFIX = Path(os.environ.get("PREFIX") or sys.prefix)
HOME = Path.home()

PYTHON_LIBS = (
    "libpython3.14.so",
    "libandroid-support.so",
    "libandroid-posix-semaphore.so",
    "libssl.so.3",
    "libcrypto.so.3",
    "libsqlite3.so",
    "libbz2.so.1.0",
    "libexpat.so.1",
    "libffi.so",
    "libgdbm.so",
    "libgdbm_compat.so",
    "liblzma.so.5",
    "libncursesw.so.6",
    "libpanelw.so.6",
    "libreadline.so.8",
    "libz.so.1",
    "libzstd.so.1",
    "libc++_shared.so",
    "libicuuc.so.79",
    "libicui18n.so.79",
    "libicudata.so.79",
)

STDLIB_EXCLUDE = {
    "__pycache__",
    "site-packages",
    "test",
    "tests",
    "idlelib",
    "tkinter",
    "turtledemo",
    "ensurepip",
    "pydoc_data",
}

GATEWAY_MODELS = (
    "hy4-flash-free",
    "big-pickle",
    "deepseek-v4.1-flash-free",
    "flint-v1.1-free",
    "iceman-free",
    "mimo-v2.6-flash-free",
    "muse-ember-1.1-free",
    "nemotron-3.5-lightning-free",
    "nemotron-3.5-super-vl-free",
    "subq-savant-1.4-free",
    "tidepool-alpha-free",
    "minimax-m2.5-free",
    "glm-4.5-air-free",
)

DEFAULT_CONFIG = {
    "$schema": "https://opencode.ai/config.json",
    "provider": {
        "opennexus": {
            "npm": "@ai-sdk/openai-compatible",
            "name": "OpenNexus Local Gateway",
            "options": {
                "baseURL": "http://127.0.0.1:4299/v1",
                "apiKey": "kore-local-gateway",
            },
            "models": {model: {"name": model} for model in GATEWAY_MODELS},
        }
    },
    "model": "opennexus/deepseek-v4.1-flash-free",
    "default_agent": "ayron",
}


def run(argv: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(str(a) for a in argv))
    subprocess.run([str(a) for a in argv], cwd=str(cwd) if cwd else None, check=True)


def which_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"Ferramenta ausente: {name}")
    return found


def find_android_jar() -> Path:
    candidates = []
    for env_name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(env_name)
        if value:
            candidates.append(Path(value) / "platforms/android-35/android.jar")
    candidates.extend(
        [
            HOME / "android-toolchain/android-sdk/platforms/android-35/android.jar",
            TERMUX_PREFIX
            / "var/lib/proot-distro/containers/ubuntu/rootfs/root/android-sdk/platforms/android-35/android.jar",
            TERMUX_PREFIX
            / "var/lib/proot-distro/containers/ubuntu/rootfs/root/toolchain/p35/android-35/android.jar",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise SystemExit("android.jar (API 35) não encontrado")


def add_file(zf: zipfile.ZipFile, seen: set[str], src: Path, arcname: str) -> None:
    if arcname in seen:
        return
    if not src.exists():
        raise SystemExit(f"Arquivo ausente: {src}")
    if src.is_symlink():
        src = src.resolve()
    if not src.is_file():
        raise SystemExit(f"Não é arquivo: {src}")
    zf.write(src, arcname)
    seen.add(arcname)


def add_tree(zf: zipfile.ZipFile, seen: set[str], root: Path, arcprefix: str,
             exclude_dirs: set[str] | None = None, exclude_files: set[str] | None = None) -> None:
    exclude_dirs = exclude_dirs or set()
    exclude_files = exclude_files or set()
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in exclude_dirs)
        current_path = Path(current)
        rel = current_path.relative_to(root)
        for name in sorted(files):
            if name in exclude_files or name.endswith(".pyc"):
                continue
            src = current_path / name
            if src.is_symlink():
                src = src.resolve()
            arc = str(Path(arcprefix) / rel / name) if str(rel) != "." else str(Path(arcprefix) / name)
            add_file(zf, seen, src, arc.replace(os.sep, "/"))


def build_runtime_zip(destination: Path) -> None:
    seen: set[str] = set()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        add_file(zf, seen, TERMUX_PREFIX / "bin/python3.14", "usr/bin/python3.14")
        for lib in PYTHON_LIBS:
            add_file(zf, seen, TERMUX_PREFIX / "lib" / lib, f"usr/lib/{lib}")
        add_tree(
            zf,
            seen,
            TERMUX_PREFIX / "lib/python3.14",
            "usr/lib/python3.14",
            exclude_dirs=STDLIB_EXCLUDE,
        )
        psutil_src = TERMUX_PREFIX / "lib/python3.14/site-packages/psutil"
        if psutil_src.is_dir():
            add_tree(
                zf,
                seen,
                psutil_src,
                "usr/lib/python3.14/site-packages/psutil",
                exclude_dirs={"__pycache__"},
            )
        cert = TERMUX_PREFIX / "etc/tls/cert.pem"
        if cert.is_file():
            add_file(zf, seen, cert, "usr/etc/tls/cert.pem")
        pty = TERMUX_PREFIX / "lib/opencode1/pty"
        if pty.is_dir():
            add_tree(zf, seen, pty, "usr/lib/opencode1/pty")

        add_file(zf, seen, TERMUX_PREFIX / "bin/bun", "usr/bin/bun")
        add_tree(zf, seen, TERMUX_PREFIX / "lib/opencode", "usr/lib/opencode", exclude_dirs={"__pycache__"})

        version = "2.5.1"
        package_json = TERMUX_PREFIX / "lib/opencode/package.json"
        if package_json.is_file():
            try:
                version = json.loads(package_json.read_text(encoding="utf-8")).get("version") or version
            except Exception:
                pass
        wrapper = (
            "#!/system/bin/sh\n"
            'case "$0" in */*) BIN="${0%/*}" ;; *) BIN="." ;; esac\n'
            'ROOT="${BIN%/*}"\n'
            'export LD_LIBRARY_PATH="$ROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"\n'
            f'exec "$ROOT/bin/bun" --smol --no-install --no-env-file --no-warnings '
            f'--config="$ROOT/lib/opencode/bunfig.toml" '
            f'--user-agent="opencode/latest/{version}/cli" '
            '"$ROOT/lib/opencode/index.js" "$@"\n'
        )
        zf.writestr("usr/bin/opencode", wrapper)
        seen.add("usr/bin/opencode")

        add_tree(
            zf,
            seen,
            PROJECT / "src",
            "Kore/src",
            exclude_dirs={"__pycache__"},
        )
        for name in ("mobile", "pt", "branding"):
            folder = PROJECT / "assets" / name
            if folder.is_dir():
                add_tree(zf, seen, folder, f"Kore/assets/{name}")
        for name in (
            "aether-android-arm64",
            "aether-android.sha256",
            "usque-android-arm64",
            "usque-android.sha256",
        ):
            add_file(zf, seen, PROJECT / "assets" / name, f"Kore/assets/{name}")

        agents_dir = HOME / ".config/opencode1/opencode/agents"
        if agents_dir.is_dir():
            for agent in sorted(agents_dir.glob("*.md")):
                add_file(zf, seen, agent, f"defaults/agents/{agent.name}")
        zf.writestr("defaults/opencode.json", json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
        seen.add("defaults/opencode.json")


def build_apk() -> Path:
    aapt2 = which_tool("aapt2")
    javac = which_tool("javac")
    d8 = which_tool("d8")
    apksigner = which_tool("apksigner")
    zipalign = which_tool("zipalign")
    keytool = which_tool("keytool")
    android_jar = find_android_jar()

    shutil.rmtree(BUILD, ignore_errors=True)
    (BUILD / "gen").mkdir(parents=True)
    (BUILD / "classes").mkdir(parents=True)
    (BUILD / "dex").mkdir(parents=True)
    (BUILD / "assets").mkdir(parents=True)
    DIST.mkdir(parents=True, exist_ok=True)

    icon = RES / "mipmap-xxxhdpi/ic_launcher.png"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROJECT / "assets/mobile/icon-192.png", icon)

    runtime_zip = BUILD / "assets/runtime.zip"
    print("Preparando runtime.zip...")
    build_runtime_zip(runtime_zip)
    print(f"runtime.zip: {runtime_zip.stat().st_size / (1024 * 1024):.1f} MiB")

    res_zip = BUILD / "res.zip"
    run([aapt2, "compile", "--dir", RES, "-o", res_zip])
    base_apk = BUILD / "base.apk"
    run(
        [
            aapt2,
            "link",
            "-o",
            base_apk,
            "-I",
            android_jar,
            "--manifest",
            MANIFEST,
            "-A",
            BUILD / "assets",
            "--java",
            BUILD / "gen",
            "--min-sdk-version",
            "26",
            "--target-sdk-version",
            "28",
            "--version-code",
            str(VERSION_CODE),
            "--version-name",
            VERSION_NAME,
            "-0",
            "zip",
            res_zip,
        ]
    )

    java_files = sorted(str(p) for p in (BUILD / "gen").rglob("*.java"))
    java_files += sorted(str(p) for p in SRC_JAVA.rglob("*.java"))
    run(
        [
            javac,
            "-encoding",
            "UTF-8",
            "-source",
            "8",
            "-target",
            "8",
            "-cp",
            android_jar,
            "-d",
            BUILD / "classes",
            *java_files,
        ]
    )
    class_files = sorted(str(p) for p in (BUILD / "classes").rglob("*.class"))
    run([d8, "--lib", android_jar, "--output", BUILD / "dex", *class_files])

    with zipfile.ZipFile(base_apk, "a") as zf:
        zf.write(BUILD / "dex/classes.dex", "classes.dex")

    aligned = BUILD / "aligned.apk"
    run([zipalign, "-f", "-p", "4", base_apk, aligned])

    keystore = PACKAGING / "debug.keystore"
    if not keystore.is_file():
        run(
            [
                keytool,
                "-genkeypair",
                "-alias",
                "androiddebugkey",
                "-keyalg",
                "RSA",
                "-keysize",
                "2048",
                "-validity",
                "10000",
                "-keystore",
                keystore,
                "-storepass",
                "android",
                "-keypass",
                "android",
                "-dname",
                "CN=Android Debug,O=Android,C=US",
            ]
        )
    OUTPUT.unlink(missing_ok=True)
    run(
        [
            apksigner,
            "sign",
            "--ks",
            keystore,
            "--ks-pass",
            "pass:android",
            "--key-pass",
            "pass:android",
            "--out",
            OUTPUT,
            aligned,
        ]
    )
    run([apksigner, "verify", "--verbose", "--print-certs", OUTPUT])
    return OUTPUT


def main() -> int:
    output = build_apk()
    print(f"APK: {output} ({output.stat().st_size / (1024 * 1024):.1f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
