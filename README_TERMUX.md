# Kore Mobile para Android/Termux

Este pacote permite rodar o **Kore + OpenCode v2 + gateway + daemon** no próprio Termux, com a interface PWA local autenticada em `http://127.0.0.1:41991/`. Não precisa de root e não depende do APK.

> Não coloque em repositórios públicos: arquivos de `~/.local/share/Kore/mobile/`, `opencode.jsonc`, `opencode.db` ou qualquer `settings.json` com chaves de API. Este pacote já vem sem segredos.

## 1. O que é necessário

- Celular Android **arm64** (aarch64).
- **Termux** instalado pelo F-Droid ou GitHub (a versão da Play Store é antiga).
- **OpenCode v2 (`opencode`) instalado** — é obrigatório, o Kore não o inclui no Termux.
- Internet para baixar pacotes e para os modelos free.
- Opcional: **Termux:API** (abrir o navegador automaticamente pelo comando `kore-mobile open`).
- Opcional: **Termux:Boot** (iniciar o Kore automaticamente ao ligar o aparelho).

## 2. Preparar o Termux

**Atalho:** a [Opção C](#opção-c-instalação-em-um-comando-recomendado) instala tudo
(Termux + dependências + OpenCode v2 + Kore) com um único comando. Se quiser fazer
passo a passo, abra o Termux e rode:

```bash
pkg update && pkg upgrade -y
pkg install -y python python-psutil python-pillow bun git curl ca-certificates termux-api

python3 -m pip install --upgrade pip
python3 -m pip install curl_cffi
```

### 2.1 Instalar o OpenCode (obrigatório)

O Kore usa o OpenCode como motor de modelos/agentes, mas **não o inclui no Termux**: você precisa instalar o binário `opencode` v2.

Recomendado: os builds nativos para Termux do projeto **[Hope2333/opencode-termux](https://github.com/Hope2333/opencode-termux)**.

**Opção A — instalador do projeto (mais fácil):**

```bash
curl -fsSL https://hope2333.github.io/repo/install.sh | sh -s -- --install opencode
```

**Opção B — baixar o `.deb` da release e instalar:**

Olhe a release mais recente em <https://github.com/Hope2333/opencode-termux/releases> e instale o pacote `opencode_*_aarch64.deb`:

```bash
pkg install -y wget
cd "$TMPDIR"
# troque a URL pela release/arquivo mais recentes exibidos na página de releases
wget https://github.com/Hope2333/opencode-termux/releases/download/<TAG>/opencode_<VER>_aarch64.deb
pkg install -y ./opencode_<VER>_aarch64.deb
```

**Confirmar a instalação:**

```bash
opencode --version   # precisa ser v2.x (linha mainline)
```

Observações:

- Use a linha **v2** (`opencode`). Os pacotes v1 antigos (`opencode1*`) **não** substituem o v2 no Kore Mobile.
- Para atualizar depois: `pkg upgrade opencode`.
- Alternativa: se o seu Termux tiver o pacote no TUR, `pkg install opencode -y` também funciona.
- O Android precisa ser 9.0+ (API 28+) e o Termux deve ser o do F-Droid/GitHub.

Conferindo as versões principais:

```bash
python3 --version       # Python 3.14 (ou 3.11+)
bun --version           # 1.4.x
opencode --version      # precisa ser OpenCode v2.x (testado com v2.5.1)
```

- `curl_cffi` é recomendado para TLS/impersonation; se não instalar, o Kore usa o fallback `http.client`.
- `opencode` precisa ser a versão **v2** (o wrapper `opencode` que executa `bun .../usr/lib/opencode/index.js`). O `opencode1` antigo/TUI não substitui o v2 no Kore Mobile.
- `termux-api`, `python-pillow`, `git` são opcionais para o funcionamento básico (pillow é usado por temas/recursos visuais; sem ele alguns recursos degradam).

## 3. Colocar os arquivos no Termux

### Opção A: via GitHub (recomendado para outras pessoas)

Envie para o seu repositório GitHub **o conteúdo desta pasta preservando a estrutura**:

```text
src/
scripts/
assets/
docs/
requirements.txt
README_TERMUX.md
```

Depois cada pessoa clona:

```bash
git clone https://github.com/SEU_USUARIO/SEU_REPOSITORIO.git ~/Kore
cd ~/Kore
bash scripts/termux/install.sh
```

### Opção B: copiando do armazenamento interno

Com a pasta `Kore-Termux` em `Download`, rode:

```bash
termux-setup-storage
cp -r /storage/emulated/0/Download/Kore-Termux ~/Kore
cd ~/Kore
bash scripts/termux/install.sh
```

### Opção C: instalação em um comando (recomendado)

Um único comando **atualiza o Termux** (`pkg update && pkg upgrade`), instala as
dependências, o **OpenCode v2** (se estiver faltando) e o Kore:

```bash
# direto da internet (clona em ~/Kore e instala)
pkg install -y curl && curl -fsSL https://raw.githubusercontent.com/Blackfml/Kore_IA-Mobile/main/scripts/termux/bootstrap.sh | sh

# ou dentro do repositório já clonado
bash scripts/termux/bootstrap.sh
```

Opções úteis: `--no-update` (pula a atualização do Termux), `--dir ~/Kore`,
`--no-opencode`, `--no-termux-api`, `--start` (inicia ao final), `--dry-run`
(só mostra o que será feito). Ajuda: `bash scripts/termux/bootstrap.sh --help`.

Se o `curl` não existir no Termux, instale antes com `pkg install -y curl` (ou use
`wget -qO- <url> | sh`).

O `install.sh` valida os checksums dos binários Android arm64 (`aether-android-arm64` e `usque-android-arm64`), dá permissão de execução e cria o link `$PREFIX/bin/kore-mobile`. Ele também tenta instalar o OpenCode v2 automaticamente se o comando `opencode` não existir (use `KORE_SKIP_OPENCODE_INSTALL=1` para pular).

## 4. Usar

```bash
kore-mobile start --timeout 90   # sobe proxy :41991, OpenCode :41989 e daemon :41990
kore-mobile open                 # autentica e abre a PWA no navegador
```

Na primeira vez pode levar dezenas de segundos (o daemon descobre os modelos free e inicia os workers). Se o Termux for lento, use `--timeout 120`.

No Chrome Android, use o menu **Instalar app** ou **Adicionar à tela inicial** para fixar a PWA. O link de login é local e contém um token secreto; não compartilhe.

### Comandos principais

| Comando | O que faz |
| --- | --- |
| `kore-mobile start [--open] [--timeout N]` | Inicia o Kore em segundo plano |
| `kore-mobile open` | Abre a PWA já autenticada |
| `kore-mobile status` | Mostra proxy, OpenCode e daemon |
| `kore-mobile stop` | Para o supervisor e os processos que ele iniciou |
| `kore-mobile url --login` | Mostra a URL de login (sensível) |
| `kore-mobile autostart on\|off\|status` | Configura/remove o boot pelo Termux:Boot |
| `kore-mobile run` | Roda em primeiro plano para depurar |
| `kore-mobile start --port 42991 --opencode-port 42989 --daemon-port 42990` | Usa portas alternativas se as padrão estiverem ocupadas |

Atalhos sem instalar o link: `bash scripts/termux/start.sh`, `open.sh`, `status.sh`, `stop.sh`, `autostart.sh`.

### Portas padrão

- PWA/proxy: `127.0.0.1:41991`
- OpenCode v2: `127.0.0.1:41989`
- Daemon Kore: `127.0.0.1:41990`
- Gateway OpenNexus: `127.0.0.1:4199`
- Proxy/keeper: `127.0.0.1:41987`
- Relays/bridge: `41992`–`41996`

O proxy escuta só em `127.0.0.1`. Para acesso remoto use SSH ou `adb forward` com cautela.

## 5. Configuração, modelos e agentes

- Dados do Kore: `~/.local/share/Kore/`
- Configuração do OpenCode: `~/.config/opencode1/opencode/` (fallback `~/.config/opencode/opencode/`)
- Agentes personalizados: `~/.config/opencode1/opencode/agents/*.md` (ou equivalente em `opencode/agents/`)
- Logs: `~/.local/share/Kore/mobile/mobile.log`, `opencode.log`, `daemon.log` e `~/.local/share/Kore/logs/`
- Segredos locais (criados com permissão 600): `mobile/opencode_password` e `mobile/access.token`

Para trocar o modelo/provider, edite `~/.config/opencode1/opencode/opencode.json(c)` ou configure pela interface. O provider nativo `opencode` é o principal (ex.: `opencode/deepseek-v4.1-flash-free`). O gateway local **não mexe mais** no seu config do OpenCode no Termux: ele só registra o provider `opennexus` (do Kore) quando roda dentro do APK (`KORE_APP=1`) ou com `KORE_GATEWAY_REGISTER=1` explícito. Também não sobrescreve `OPENAI_BASE_URL`/`OPENAI_API_KEY` do ambiente. O arquivo `src/kore_providers_defaults.json` deste pacote veio com a chave do provider XingChi substituída por `COLOQUE_SUA_CHAVE_AQUI`; coloque sua própria chave se quiser usar esse provider.

## 6. Autostart (opcional)

Instale o **Termux:Boot** (F-Droid), abra-o uma vez e rode:

```bash
kore-mobile autostart on
kore-mobile autostart status
```

Em aparelhos com economia de bateria agressiva, permita execução em segundo plano para Termux/Termux:Boot.

## 7. Problemas comuns

### “Egress tunnel unavailable” ou timeout do Aether/WARP

O modo padrão do Aether pode variar conforme a operadora. Se aparecer `aether_tunnel_timeout` ou o envio ficar bloqueado, teste o modo `mim` com HTTP/2 e, se necessário, permita o modo direto no gateway. Crie/edite `~/.local/share/Kore/settings.json` com:

```json
{
  "aether_mode": "mim",
  "aether_h2": true,
  "gateway_allow_direct": true
}
```

Depois reinicie:

```bash
kore-mobile stop
kore-mobile start --timeout 90
```

Se o problema for no Termux, confira também se `python-psutil` está instalado (`python3 -c "import psutil"`), pois ele é necessário para o Kore rastrear o processo do Aether.

### Aparece `{"ok": false, "error": "upstream_unavailable"}`

Era o proxy respondendo antes de o OpenCode terminar de subir. Agora o app só abre a página quando o OpenCode está pronto (`/__kore/health` → `opencode_ready`) e, se a página for aberta antes disso, o proxy mostra uma tela "Iniciando o OpenCode..." com auto-reload em vez de JSON. Se persistir, veja `~/.local/share/Kore/mobile/opencode.log`.

### O daemon não sobe

```bash
kore-mobile status
tail -50 ~/.local/share/Kore/mobile/daemon.log
tail -50 ~/.local/share/Kore/logs/kore.log
```

Verifique as dependências:

```bash
command -v python3 bun opencode
opencode --version
python3 -c "import psutil; print(psutil.__version__)"
```

### Logs de crash/erro

```bash
tail -80 ~/.local/share/Kore/mobile/mobile.log
tail -80 ~/.local/share/Kore/mobile/opencode.log
tail -80 ~/.local/share/Kore/logs/gateway.log
```

### Porta ocupada

Use portas alternativas:

```bash
kore-mobile stop
kore-mobile start --port 42991 --opencode-port 42989 --daemon-port 42990 --timeout 90
```

### Resetar autenticação da PWA

```bash
kore-mobile stop
rm -f ~/.local/share/Kore/mobile/access.token ~/.local/share/Kore/mobile/opencode_password
kore-mobile start --timeout 90
kore-mobile open
```

## 8. O que foi incluído neste pacote

- `src/`: código do Kore/Mobile (Python).
- `scripts/termux/`: instalador e atalhos do Termux.
- `scripts/release/`: verificação de checksums e metadados.
- `assets/`: ícones PWA, branding, licenças, Aether e usque **Android arm64** com `.sha256`, e helpers `pt/`.
- `docs/TERMUX.md`: documentação técnica original do port mobile.
- `requirements.txt`: dependências Python de referência.

Não foram incluídos: APK, builds, caches, banco/config do OpenCode, tokens, chaves de API ou agentes pessoais.
