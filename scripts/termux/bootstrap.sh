#!/data/data/com.termux/files/usr/bin/sh
# Kore Mobile - instalador de UM COMANDO para Termux.
# Atualiza o Termux, instala dependencias + OpenCode v2 e instala o Kore.
#
# Local:  bash scripts/termux/bootstrap.sh [opcoes]
# Remoto: curl -fsSL https://raw.githubusercontent.com/Blackfml/Kore_IA-Mobile/main/scripts/termux/bootstrap.sh | sh
set -eu

REPO_URL="${KORE_REPO_URL:-https://github.com/Blackfml/Kore_IA-Mobile.git}"
TARGET="${KORE_DIR:-$HOME/Kore}"
INSTALL_OPENCODE=1
INSTALL_TERMUX_API=1
UPDATE_TERMUX="${KORE_TERMUX_UPDATE:-1}"
RUN_START=0
DRY=0

usage() {
  cat <<'EOF'
Kore Mobile - instalador completo (Termux arm64)

Uso:
  bash scripts/termux/bootstrap.sh [opcoes]
  curl -fsSL .../scripts/termux/bootstrap.sh | sh

Opcoes:
  --dir PATH         Onde instalar o Kore (padrao: ~/Kore)
  --no-update        Nao atualizar o Termux (pkg update/upgrade)
  --no-opencode      Nao instalar o OpenCode v2 automaticamente
  --no-termux-api    Nao instalar termux-api
  --start            Iniciar o Kore ao final (kore-mobile start)
  --dry-run          Mostra o que seria feito, sem alterar nada
  -h, --help         Mostra esta ajuda

Variaveis:
  KORE_DIR             Mesmo que --dir
  KORE_REPO_URL        URL do repositorio git (padrao: Blackfml/Kore_IA-Mobile)
  KORE_TERMUX_UPDATE   0 para pular a atualizacao do Termux

O OpenCode v2 e OBRIGATORIO e sera instalado via Hope2333/opencode-termux
se nao estiver presente. Use --no-opencode para pular.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir) TARGET="$2"; shift 2 ;;
    --no-update) UPDATE_TERMUX=0; shift ;;
    --no-opencode) INSTALL_OPENCODE=0; shift ;;
    --no-termux-api) INSTALL_TERMUX_API=0; shift ;;
    --start) RUN_START=1; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Opcao desconhecida: $1" >&2; usage >&2; exit 2 ;;
  esac
done

say() { printf '==> %s\n' "$*"; }
warn() { printf 'Aviso: %s\n' "$*" >&2; }

# Quando rodando via `curl | sh`, o stdin e o proprio script. Nunca deixe
# subprocessos (pkg/git/python) consumirem o restante do script.
run() {
  if [ "$DRY" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
    return 0
  fi
  if [ -t 0 ]; then
    "$@"
  else
    "$@" </dev/null
  fi
}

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

if [ "$UPDATE_TERMUX" -eq 1 ]; then
  say "Atualizando o Termux (pkg update && pkg upgrade)"
  run env DEBIAN_FRONTEND=noninteractive pkg update -y || \
    warn "pkg update falhou; continuando com os indices atuais."
  run env DEBIAN_FRONTEND=noninteractive pkg upgrade -y -o Dpkg::Options::=--force-confnew || \
    run env DEBIAN_FRONTEND=noninteractive pkg upgrade -y || \
    warn "pkg upgrade falhou; continuando."
else
  say "Pulando atualizacao do Termux (--no-update)"
fi

pkgs="python python-psutil python-pillow bun git curl ca-certificates"
if [ "$INSTALL_TERMUX_API" -eq 1 ]; then
  pkgs="$pkgs termux-api"
fi
say "Instalando dependencias: $pkgs"
# shellcheck disable=SC2086
run env DEBIAN_FRONTEND=noninteractive pkg install -y $pkgs

say "Instalando dependencias Python (curl_cffi)"
run python3 -m pip install --upgrade pip || true
run python3 -m pip install curl_cffi || \
  warn "curl_cffi nao instalado; o Kore usara o fallback http.client."

install_opencode() {
  if command -v opencode >/dev/null 2>&1; then
    ver="$(opencode --version 2>/dev/null || true)"
    ver_num="$(printf '%s' "$ver" | sed -n 's/.*\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)"
    case "$ver_num" in
      2.*) say "OpenCode v$ver_num ja instalado"; return 0 ;;
      *) warn "OpenCode encontrado mas versao '$ver' nao e v2; instalando v2..." ;;
    esac
  else
    say "Instalando OpenCode v2 (Hope2333/opencode-termux)"
  fi
  if [ "$DRY" -eq 1 ]; then
    echo "[dry-run] instalar OpenCode v2 via Hope2333"
    return 0
  fi
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
  else
    warn "curl/wget nao encontrados; instale o OpenCode manualmente (README_TERMUX.md)."
    return 1
  fi
}

if [ "$INSTALL_OPENCODE" -eq 1 ]; then
  install_opencode || true
fi
if ! command -v opencode >/dev/null 2>&1; then
  warn "OpenCode v2 continua ausente. O Kore nao inicia sem ele."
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
    say "Atualizando repositorio em $TARGET"
    run git -C "$TARGET" pull --ff-only || warn "git pull falhou; usando a copia local."
  elif [ -d "$TARGET" ] && [ -f "$TARGET/src/kore_mobile.py" ]; then
    say "Usando pasta existente em $TARGET"
  else
    say "Clonando $REPO_URL em $TARGET"
    run mkdir -p "$(dirname -- "$TARGET")"
    run git clone --depth 1 "$REPO_URL" "$TARGET"
  fi
  repo_root="$TARGET"
fi

say "Instalando o Kore"
if [ "$INSTALL_OPENCODE" -eq 0 ]; then
  run env KORE_SKIP_OPENCODE_INSTALL=1 sh "$repo_root/scripts/termux/install.sh"
else
  run sh "$repo_root/scripts/termux/install.sh"
fi

if [ "$RUN_START" -eq 1 ]; then
  say "Iniciando o Kore"
  run kore-mobile start --timeout 90 || \
    warn "Falha ao iniciar; rode 'kore-mobile run' para depurar."
fi

echo
say "Instalacao concluida."
echo "Proximos passos:"
echo "  kore-mobile start --timeout 90"
echo "  kore-mobile open"
echo "  kore-mobile autostart on   # opcional (Termux:Boot)"
