# Kore Mobile no Android/Termux

O port mobile executa o Kore e o OpenCode no próprio Termux e publica a interface web em uma PWA local, autenticada, em `http://127.0.0.1:41991/`.

## Arquitetura

| Componente | Endereço padrão | Papel |
| --- | --- | --- |
| Proxy/PWA mobile | `127.0.0.1:41991` | Serve HTML/ícones/manifest/service worker, autentica e faz proxy HTTP/SSE/WebSocket |
| OpenCode v2 | `127.0.0.1:41989` | `opencode serve` com senha própria (`OPENCODE_PASSWORD`) |
| Daemon Kore | `127.0.0.1:41990` | Gateway, providers, rede e workers já usados pelo desktop |
| Gateway OpenNexus | `127.0.0.1:4199` | Gateway local de providers/modelos |
| Workers/ponte | `41987`, `41992`–`41996` | Keeper/guard, relays WARP e bridge Bun |

O comando `kore-mobile` usa `src/kore_mobile.py`. Ele:

- inicia/gerencia `opencode serve` (wrapper v2.5.1) e o daemon Kore;
- injeta no HTML o título `Kore`, o manifest, os ícones e `/__kore/mobile.js` (que carrega `/kore.js` do daemon);
- protege o proxy com cookie `HttpOnly` `kore_mobile`, header `X-Kore-Mobile-Token` ou Basic Auth do OpenCode;
- reescreve `Host`/`Origin` e injeta as credenciais do OpenCode no upstream;
- faz streaming de SSE e túnel de WebSocket;
- serve manifest, service worker e ícones em `assets/mobile/`.

## Pré-requisitos

No Termux (preferencialmente F-Droid ou GitHub; a versão da Play Store é antiga):

```bash
pkg update
pkg install python python-psutil python-pillow bun opencode termux-api
python -m pip install curl_cffi   # ou: python -m pip install -r requirements.txt
```

- O `opencode` usado pelo mobile é o wrapper v2 (`/usr/bin/opencode`, versão 2.5.1 neste ambiente). O alias `opencode=opencode1` do `.bashrc` continua sendo a TUI legada.
- `termux-api` é opcional: sem ele o `kore-mobile open` apenas imprime a URL em vez de abrir o navegador.
- Os binários Android arm64 de Aether/usque estão em `assets/` e são validados pelo instalador.

## Instalação

```bash
cd ~/Kore
bash scripts/termux/install.sh
```

O instalador valida os checksums Android, garante permissão de execução dos binários e cria o link `$PREFIX/bin/kore-mobile` para `scripts/termux/kore-mobile`.

## Início rápido

```bash
kore-mobile start
kore-mobile open
```

`start` sobe o supervisor em segundo plano e aguarda o proxy, o OpenCode e o daemon responderem (padrão de 60 segundos). A primeira inicialização do daemon pode levar dezenas de segundos porque o gateway descobre os modelos livres executando `opencode models --standalone`; em seguida o cache do processo é usado. Se o aparelho estiver lento:

```bash
kore-mobile start --timeout 90
```

`open` abre `http://127.0.0.1:41991/__kore/login?t=<token>`; o proxy define o cookie de sessão e redireciona para `/`. No Chrome Android, use o menu **Instalar app** ou **Adicionar à tela inicial** para fixar a PWA. Se o navegador não abrir automaticamente:

```bash
kore-mobile url --login   # imprime o link de login completo (sensível; não compartilhe)
```

Para parar sem encerrar processos que já existiam antes do mobile:

```bash
kore-mobile stop
kore-mobile status
```

## Comandos

| Comando | Descrição |
| --- | --- |
| `kore-mobile run` | Executa o supervisor em primeiro plano (útil para depurar) |
| `kore-mobile start [--open] [--timeout N] [--no-daemon] [--port N] [--opencode-port N] [--daemon-port N]` | Inicia em segundo plano |
| `kore-mobile stop` | Encerra o supervisor e os filhos que ele iniciou |
| `kore-mobile status [--json]` | Mostra estado do supervisor, proxy, OpenCode e daemon |
| `kore-mobile open` | Autentica e abre a PWA |
| `kore-mobile url [--login]` | Mostra a URL local (ou o link com token de acesso) |
| `kore-mobile autostart on\|off\|status` | Configura o hook do Termux:Boot |
| `kore-mobile autostart on` | Cria `~/.termux/boot/kore-mobile` com wake-lock e `start` |

Os atalhos `scripts/termux/{start,stop,status,open,run,autostart}.sh` chamam o mesmo CLI sem depender do link instalado. O `install.sh` instala o atalho; `uninstall.sh` remove o link e o hook de boot, sem apagar dados.

## Autostart no boot

Instale o app **Termux:Boot** (F-Droid), abra-o uma vez e depois rode:

```bash
kore-mobile autostart on
kore-mobile autostart status
```

O hook usa `termux-wake-lock` e registra a saída em `~/.local/share/Kore/logs/mobile-boot.log`. Em aparelhos com otimização agressiva de bateria, desative a otimização para Termux/Termux:Boot ou configurar o Android para permitir execução em segundo plano. Para remover: `kore-mobile autostart off`.

## Dados, segredos e OpenCode

- Estado estável do Kore no Android: `~/.local/share/Kore` (`KORE_DIR`). O port ignora `XDG_DATA_HOME` para não mudar de pasta quando o shell está dentro do `opencode1`.
- Segredos do mobile:
  - `~/.local/share/Kore/mobile/opencode_password` — senha Basic do OpenCode interno;
  - `~/.local/share/Kore/mobile/access.token` — token de login da PWA.
  - Ambos são criados com permissão `600`. Para gerar novos, pare o mobile e apague os arquivos antes de iniciar de novo; cookies antigos deixam de valer.
- Logs: `~/.local/share/Kore/mobile/mobile.log`, `opencode.log`, `daemon.log`; logs do daemon/gateway em `~/.local/share/Kore/logs/`.
- Configuração/dados do OpenCode no Android: quando existem, são usados `~/.config/opencode1/opencode` e `~/.local/share/opencode1/opencode` (o mesmo conjunto do wrapper `opencode1`), com fallback para `~/.config/opencode/opencode` e `~/.local/share/opencode/opencode`. O `opencode_spawn_env()` propaga `XDG_*_HOME` coerentes para o wrapper v2. Overrides explícitos: `KORE_OPENCODE_CONFIG_DIR` e `KORE_OPENCODE_DATA_DIR`.
- O v2 abre o mesmo banco/config do `opencode1`; feche a TUI v1 durante o primeiro uso e faça backup de `opencode.db` se for importante. O daemon Kore registra os providers no `opencode.json(c)` ativo.
- Para isolar totalmente um teste, defina `KORE_DATA_HOME` e `KORE_OPENCODE_CONFIG_DIR`/`KORE_OPENCODE_DATA_DIR` apontando para um diretório temporário (os dois últimos devem terminar em `/opencode`).

## Portas e variáveis

| Variável | Padrão | Uso |
| --- | --- | --- |
| `KORE_MOBILE_PORT` | `41991` | Porta do proxy/PWA |
| `KORE_MOBILE_OPENCODE_PORT` | `41989` | Porta interna do `opencode serve` |
| `KORE_DAEMON_PORT` | `41990` | Porta HTTP do daemon Kore |
| `KORE_MOBILE_NO_DAEMON=1` | desligado | Opera só o proxy + OpenCode (`--no-daemon`) |
| `KORE_MOBILE_ACCESS_TOKEN` | arquivo `access.token` | Define token de acesso sem gravar no arquivo |
| `KORE_MOBILE_OPENCODE_PASSWORD` | arquivo `opencode_password` | Define senha do OpenCode interno |
| `KORE_OPENCODE_CLI` | descoberto no PATH | Caminho explícito do CLI OpenCode |
| `KORE_LOG_LEVEL` | `info` | Nível de log do Kore (`debug`, `info`, `warn`, `error`) |

O proxy escuta apenas em `127.0.0.1`; não exponha a porta diretamente em redes públicas. Para acesso remoto, use um túnel SSH ou `adb forward` com cautela.

## Verificação e diagnóstico

```bash
python3 scripts/release/verify.py android
python3 scripts/build_mobile_icons.py   # regenera assets/mobile a partir de assets/branding/app.ico
PYTHONPATH="$HOME/Kore/src" python3 -m pytest tests/common -q
```

Se `kore-mobile start` falhar:

1. `kore-mobile status` mostra qual componente não respondeu;
2. veja as últimas linhas de `~/.local/share/Kore/mobile/mobile.log` e `~/.local/share/Kore/logs/kore.log`;
3. confirme `command -v python3 bun opencode` e `opencode --version`;
4. verifique portas ocupadas (`ss -ltn` ou `netstat -ltn`, se disponíveis) e use `--port/--opencode-port/--daemon-port` para outra combinação;
5. se o OpenCode interno subiu mas a PWA não autentica, pare o mobile, remova os dois arquivos de segredo em `mobile/` e inicie novamente;
6. se o daemon ficar sem workers após `stop`, confira se há processos filhos antigos e encerre apenas os que usam o diretório isolado do teste.

## Limitações atuais

- O mobile serve a PWA via HTTP em loopback; não há TLS nem exposição em `0.0.0.0`.
- O pacote Android é executado no Termux; não há APK assinado nesta etapa.
- `wg_manager.find_exe()` retorna `None` até o primeiro download em runtime do wireproxy; os backends WARP usam os binários arm64 de `assets/`.
- A primeira descoberta de modelos no daemon pode deixar o `start` mais lento; o cache é mantido apenas na memória do processo do daemon.
