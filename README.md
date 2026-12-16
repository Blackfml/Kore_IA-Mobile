# Kore_IA-Mobile

AUTOR ORIGINAL Ryanzaaada

Pacote do **Kore Mobile + OpenCode v2 + gateway + daemon** para rodar no **Termux** (Android arm64), com interface PWA local em `http://127.0.0.1:41991/`.

- Não precisa de root.
- Não depende do APK.
- Usa o OpenCode v2 instalado no Termux (`pkg install opencode`).

## Instalação rápida

```bash
pkg update && pkg upgrade -y
pkg install -y python python-psutil python-pillow bun opencode git termux-api
python3 -m pip install curl_cffi

git clone https://github.com/Blackfml/Kore_IA-Mobile.git ~/Kore
cd ~/Kore
bash scripts/termux/install.sh

kore-mobile start --timeout 90
kore-mobile open
```

## Documentação

O guia completo (requisitos, comandos, portas, configuração, autostart e solução de problemas) está em [`README_TERMUX.md`](README_TERMUX.md).

## Estrutura

```text
src/                 código do Kore/Mobile (Python)
scripts/termux/      instalador e atalhos do Termux
scripts/release/     verificação de checksums e metadados
assets/              ícones PWA, branding, licenças, Aether/usque Android arm64
docs/TERMUX.md       documentação técnica do port mobile
requirements.txt     dependências Python de referência
README_TERMUX.md     guia de instalação e uso
```

## Aviso

Não inclua segredos neste repositório: tokens, `settings.json` com chaves, `opencode.jsonc`, `opencode.db` ou dados de `~/.local/share/Kore/mobile/`. O pacote já vem sem chaves (o provider XingChi está como `COLOQUE_SUA_CHAVE_AQUI`).

Créditos ao autor original **Ryanzaaada**.
