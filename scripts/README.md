# Scripts de manutenção

Execute os comandos a partir da raiz do repositório. Os scripts de build também
resolvem os caminhos pelo local do próprio arquivo, sem depender do diretório
atual. `build_kore.sh` e `build_kore.ps1` são atalhos para as implementações abaixo.

| Finalidade | Comando |
| --- | --- |
| Backend + desktop + AppImage Linux | `bash build_kore.sh` |
| Apenas backend Linux | `bash build_kore.sh --backend-only` |
| Build Windows | `./build_kore.ps1` |
| Validar versão e notas de release | `python3 scripts/release/metadata.py` |
| Preparar versões para build de release | `python3 scripts/release/metadata.py --prepare-build` |
| Obter usque Windows verificado | `python3 scripts/release/prepare_usque.py` |
| Verificar binários Android (ELF + SHA-256) | `python3 scripts/release/verify.py android` |
| Instalar/gerenciar Kore Mobile no Termux | `bash scripts/termux/install.sh`; depois `kore-mobile start` |
| Regenerar ícones PWA | `python3 scripts/build_mobile_icons.py` |
| Preparar ZIP e manifesto Windows | `./scripts/release/windows.ps1 -Version 1.0.15` |
| Verificar instalador Windows | `./scripts/verify/windows.ps1` |
| Analisar trace | `python3 scripts/performance/trace_report.py Trace.json --out report.json` |

Os scripts em `scripts/termux/` são específicos do Termux/Android (`#!/data/data/com.termux/files/usr/bin/sh`). `install.sh` cria o link `$PREFIX/bin/kore-mobile`, valida os binários arm64 de `assets/` e imprime os próximos passos; `kore-mobile` delega para `src/kore_mobile.py`. Os atalhos `start.sh`, `stop.sh`, `status.sh`, `open.sh`, `run.sh` e `autostart.sh` chamam o mesmo CLI sem depender do link instalado. Consulte [Kore Mobile no Termux](../docs/TERMUX.md).

Os builds Linux executam `tests/common` e `tests/linux`; `--skip-tests` omite
essa etapa. No Windows, o Actions executa `tests/common` e `tests/windows` antes
do build. Consulte [a organização dos testes](../tests/README.md).
`--appimage` mantém a seleção
explícita do modo padrão. O analisador ainda aceita o caminho antigo
`scripts/perf_trace_report.py`, por meio de um pequeno atalho de compatibilidade.

`build/backend.py` concentra a chamada PyInstaller dos dois modos Linux;
`build/appimage.py` monta o desktop ao redor desse backend. Receitas e recursos
de empacotamento ficam em `packaging/`; artefatos ficam em `dist/` e intermediários
em `build/`.

Os scripts não ativam Flox nem instalam pacotes. Usam ferramentas do `PATH` e o
Python de `PYTHON` (quando definido). As particularidades Flox estão somente em
`.flox/env/manifest.toml`. Pode-se usar esse ambiente com
`flox activate -- bash build_kore.sh` ou fornecer as dependências por outro meio.
Veja [dependências e limites do AppImage](../docs/build/appimage.md).

O workflow de [releases automáticas](../docs/build/releases.md) usa
[release/CHANGELOGS.json](release/CHANGELOGS.json) para a versão e o Markdown,
chama os builds existentes e publica os dois artefatos juntos. Para escrever as
notas, use a skill [kore-changelog](../.agents/skills/kore-changelog/SKILL.md).
