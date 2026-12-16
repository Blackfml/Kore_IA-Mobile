#!/data/data/com.termux/files/usr/bin/sh
set -eu

here="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
root="$(CDPATH= cd -- "$here/../.." && pwd)"
prefix="${PREFIX:-/data/data/com.termux/files/usr}"

if [ ! -d "$prefix/bin" ]; then
  echo "Este instalador é para Termux (PREFIX=$prefix não encontrado)." >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1 && [ ! -x "$prefix/bin/python3" ]; then
  echo "python3 não encontrado. Instale com: pkg install python" >&2
  exit 1
fi
py="$(command -v python3 2>/dev/null || printf '%s' "$prefix/bin/python3")"

chmod +x "$root/scripts/termux/kore-mobile" "$root/scripts/termux/"*.sh 2>/dev/null || true
for asset in aether-android-arm64 usque-android-arm64; do
  if [ -f "$root/assets/$asset" ]; then
    chmod +x "$root/assets/$asset"
  fi
done

if [ -f "$root/assets/aether-android.sha256" ] && [ -f "$root/assets/usque-android.sha256" ]; then
  "$py" "$root/scripts/release/verify.py" android
fi

rm -f "$prefix/bin/kore-mobile"
ln -s "$root/scripts/termux/kore-mobile" "$prefix/bin/kore-mobile"

missing=0
for cmd in python3 bun opencode; do
  if ! command -v "$cmd" >/dev/null 2>&1 && [ ! -x "$prefix/bin/$cmd" ]; then
    echo "Aviso: $cmd não encontrado no PATH. Consulte docs/TERMUX.md." >&2
    missing=1
  fi
done
if ! command -v termux-open-url >/dev/null 2>&1; then
  echo "Dica: instale termux-api para abrir a PWA automaticamente (pkg install termux-api)." >&2
fi
if [ "$missing" -ne 0 ]; then
  echo "Instalação concluída com dependências pendentes." >&2
fi

echo "Instalado: $prefix/bin/kore-mobile -> $root/scripts/termux/kore-mobile"
echo "Próximos passos:"
echo "  kore-mobile start"
echo "  kore-mobile open"
echo "  kore-mobile autostart on   # opcional (Termux:Boot)"
