#!/data/data/com.termux/files/usr/bin/sh
# Kore Mobile - instalador completo para Termux.
# Uso local:   bash scripts/termux/bootstrap.sh [opcoes]
# Uso remoto:  curl -fsSL https://raw.githubusercontent.com/Blackfml/Kore_IA-Mobile/main/scripts/termux/bootstrap.sh | sh
set -eu

REPO_URL="${KORE_REPO_URL:-https://github.com/Blackfml/Kore_IA-Mobile.git}"
TARGET="${KORE_DIR:-$HOME/Kore}"
INSTALL_OPENCODE=1
INSTALL_TERMUX_API=1
RUN_START=0

usage() {
  cat <<'EOF'
Kore Mobile - instalador completo (Termux arm64)

Uso:
  bash scripts/termux/bootstrap.sh [opcoes]

Opcoes:
  --dir PATH         Onde instalar o Kore (padrao: ~/Kore)
  --no-opencode      Nao instalar o OpenCode v2 automaticamente
  --no-termux-api    Nao instalar termux-api
  --start            Iniciar o Kore ao final (kore-mobile start)
  -h, --help         Mostra esta ajuda

Variaveis:
  KORE_DIR           Mesmo que --dir
  KORE_REPO_URL      URL do repositorio git (padrao: Blackfml/Kore_IA-Mobile)

O OpenCode v2 e OBRIGATORIO e sera instalado via Hope2333/opencode-termux
se nao estiver presente. Use --no-opencode para pular.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir) TARGET="$2"; shift 2 ;;
    --no-opencode) INSTALL_OPENCODE=0; shift ;;
    --no-termux-api) INSTALL_TERMUX_API=0; shift ;;
    --start) RUN_START=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Opcao desconhecida: $1" >&2; usage >&2; exit 2 ;;
  esac
done

prefix="${PREFIX:-/data/data/com.termux/files/usr}"
if [ ! -d "$prefix/bin" ]; then
  echo "Este instalador e para Termux (PREFIX=$prefix nao encontrado)." >&2
  exit 1
fi

arch="$(uname -m 2>/dev/null || echo desconhecido)"
case "$arch" in
  aarch64|arm64) : ;;
  *)
    echo "Arquitetura '$arch' nao suportada: os binarios (aether/usque) sao arm64." >&2
    exit 1
    ;;
esac

if ! command -v pkg >/dev/null 2>&1; then
  echo "Comando 'pkg' nao encontrado. Use o Termux (F-Droid/GitHub)." >&2
  exit 1
fi

echo "==> Atualizando indices de pacotes"
pkg update -y >/dev/null 2>&1 || true

pkgs="python python-psutil python-pillow bun git"
if [ "$INSTALL_TERMUX_API" -eq 1 ]; then
  pkgs="$pkgs termux-api"
fi
echo "==> Instalando dependencias: $pkgs"
# shellcheck disable=SC2086
pkg install -y $pkgs

echo "==> Instalando dependencias Python (curl_cffi)"
python3 -m pip install --upgrade pip >/dev/null 2>&1 || true
python3 -m pip install curl_cffi >/dev/null 2>&1 || \
  echo "Aviso: curl_cffi nao instalado; o Kore usara o fallback http.client." >&2

install_opencode() {
  if command -v opencode >/dev/null 2>&1; then
    ver="$(opencode --version 2>/dev/null || true)"
    case "$ver" in
      2.*) echo "==> OpenCode v$ver ja instalado"; return 0 ;;
      *) echo "==> OpenCode encontrado mas versao '$ver' nao e v2; instalando v2..." ;;
    esac
  else
    echo "==> Instalando OpenCode v2 (Hope2333/opencode-termux)"
  fi
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
  else
    echo "curl/wget nao encontrados; instale o OpenCode manualmente (README_TERMUX.md)." >&2
    return 1
  fi
}

if [ "$INSTALL_OPENCODE" -eq 1 ]; then
  install_opencode || true
fi
if ! command -v opencode >/dev/null 2>&1; then
  echo "Aviso: OpenCode v2 continua ausente. O Kore nao inicia sem ele." >&2
fi

repo_root=""
self="$0"
if [ -f "$self" ]; then
  here="$(CDPATH= cd -- "$(dirname -- "$self")" && pwd)"
  if [ -f "$here/install.sh" ] && [ -d "$here/../../src" ]; then
    repo_root="$(CDPATH= cd -- "$here/../.." && pwd)"
  fi
fi

if [ -z "$repo_root" ]; then
  if [ -d "$TARGET/.git" ]; then
    echo "==> Atualizando repositorio em $TARGET"
    git -C "$TARGET" pull --ff-only >/dev/null 2>&1 || true
  elif [ -d "$TARGET" ] && [ -f "$TARGET/src/kore_mobile.py" ]; then
    echo "==> Usando pasta existente em $TARGET"
  else
    echo "==> Clonando $REPO_URL em $TARGET"
    mkdir -p "$(dirname -- "$TARGET")"
    git clone --depth 1 "$REPO_URL" "$TARGET"
  fi
  repo_root="$TARGET"
fi

echo "==> Instalando o Kore"
sh "$repo_root/scripts/termux/install.sh"

echo
echo "Pronto. Proximos passos:"
echo "  kore-mobile start --timeout 90"
echo "  kore-mobile open"
echo "  kore-mobile autostart on   # opcional (Termux:Boot)"

if [ "$RUN_START" -eq 1 ]; then
  echo "==> Iniciando o Kore"
  kore-mobile start --timeout 90 || true
fi
