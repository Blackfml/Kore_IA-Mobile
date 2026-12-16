# Kore_IA-Mobile

AUTOR ORIGINAL Ryanzaaada

Pacote do **Kore Mobile + OpenCode v2 + gateway + daemon** para rodar no **Termux** (Android arm64), com interface PWA local em `http://127.0.0.1:41991/`.

- Não precisa de root.
- Não depende do APK.
- Usa o OpenCode v2 instalado no Termux (`pkg install opencode`).

## Instalação em um comando (recomendado)

Atualiza o Termux, instala as dependências, o **OpenCode v2** e o **Kore**:

```bash
pkg install -y curl && curl -fsSL https://raw.githubusercontent.com/Blackfml/Kore_IA-Mobile/main/scripts/termux/bootstrap.sh | sh
```

Ao final:

```bash
kore-mobile start --timeout 90
kore-mobile open
```

Opções: `--no-update` (pula `pkg update/upgrade`), `--no-opencode`, `--no-termux-api`,
`--start` (inicia ao final), `--dir ~/Kore`, `--dry-run` (só mostra o plano).
Ajuda: `bash scripts/termux/bootstrap.sh --help`.

## Instalação manual (passo a passo)

> **O OpenCode v2 é obrigatório.** O Kore não o inclui no Termux; instale pelo projeto
> [Hope2333/opencode-termux](https://github.com/Hope2333/opencode-termux) antes de continuar.

```bash
pkg update && pkg upgrade -y
pkg install -y python python-psutil python-pillow bun git termux-api
python3 -m pip install curl_cffi

# 1) Instalar o OpenCode v2 (obrigatório) - builds nativos para Termux
curl -fsSL https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
opencode --version   # precisa ser v2.x

# 2) Instalar o Kore
git clone https://github.com/Blackfml/Kore_IA-Mobile.git ~/Kore
cd ~/Kore
bash scripts/termux/install.sh

kore-mobile start --timeout 90
kore-mobile open
```

Se preferir instalar o OpenCode manualmente, baixe o `.deb` `opencode_*_aarch64.deb` da
[página de releases](https://github.com/Hope2333/opencode-termux/releases): `pkg install -y ./opencode_<VER>_aarch64.deb`.

Dentro do repo clonado, o mesmo instalador roda como `bash scripts/termux/bootstrap.sh`.

## Documentação

O guia completo (requisitos, comandos, portas, configuração, autostart e solução de problemas) está em [`README_TERMUX.md`](README_TERMUX.md).

## Estrutura

```text
src/                 código do Kore/Mobile (Python)
scripts/termux/      instalador e atalhos do Termux
scripts/release/     verificação de checksums e metadados
assets/              ícones PWA, branding, licenças, Aether/usque Android arm64
docs/TERMUX.md       documentação técnica do port mobile
packaging/android/   fonte do APK standalone (Java + build_apk.py)
requirements.txt     dependências Python de referência
README_TERMUX.md     guia de instalação e uso
```

## Aviso

Não inclua segredos neste repositório: tokens, `settings.json` com chaves, `opencode.jsonc`, `opencode.db` ou dados de `~/.local/share/Kore/mobile/`. O pacote já vem sem chaves (o provider XingChi está como `COLOQUE_SUA_CHAVE_AQUI`).

Créditos ao autor original **Ryanzaaada**.
