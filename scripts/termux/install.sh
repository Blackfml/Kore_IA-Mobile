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
for cmd in python3 bun; do
  if ! command -v "$cmd" >/dev/null 2>&1 && [ ! -x "$prefix/bin/$cmd" ]; then
    echo "Aviso: $cmd não encontrado no PATH. Consulte docs/TERMUX.md." >&2
    missing=1
  fi
done

# OpenCode v2 é obrigatório: instala automaticamente se ausente ou em versão errada.
opencode_ok=0
if command -v opencode >/dev/null 2>&1 || [ -x "$prefix/bin/opencode" ]; then
  oc_ver="$(opencode --version 2>/dev/null || true)"
  oc_num="$(printf '%s' "$oc_ver" | sed -n 's/.*\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)"
  case "$oc_num" in
    2.*) opencode_ok=1 ;;
    *) echo "Aviso: OpenCode encontrado, mas versão '$oc_ver' não é a v2 esperada." >&2 ;;
  esac
fi
if [ "$opencode_ok" -ne 1 ]; then
  if [ "${KORE_SKIP_OPENCODE_INSTALL:-0}" = "1" ]; then
    echo "OpenCode v2 ausente. Instale manualmente (veja README_TERMUX.md)." >&2
    missing=1
  else
    echo "OpenCode v2 não encontrado. Instalando via Hope2333/opencode-termux..." >&2
    if command -v curl >/dev/null 2>&1; then
      curl -fsSL https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode || true
    elif command -v wget >/dev/null 2>&1; then
      wget -qO- https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode || true
    else
      echo "curl/wget não encontrados; instale o OpenCode manualmente." >&2
    fi
    if command -v opencode >/dev/null 2>&1; then
      oc_ver="$(opencode --version 2>/dev/null || true)"
      oc_num="$(printf '%s' "$oc_ver" | sed -n 's/.*\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)"
      case "$oc_num" in
        2.*) opencode_ok=1; echo "OpenCode v$oc_num instalado." ;;
      esac
    fi
    if [ "$opencode_ok" -ne 1 ]; then
      echo "Falha ao instalar o OpenCode automaticamente. Instale manualmente (README_TERMUX.md)." >&2
      missing=1
    fi
  fi
fi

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
