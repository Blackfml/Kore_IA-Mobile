"""Ponte genérica entre o Kore e os providers do OpenCode.

O único contrato que o Kore conhece é o formato de `providers` do próprio
OpenCode (`packages/schema/src/config/provider.ts:113-122`): um objeto por ID com
`name`, `package`, `settings`, `headers` e `models`. O Kore apenas mescla esses
blocos em `~/.config/opencode/opencode.json`, sem reimplementar autenticação,
seleção de modelo ou runtime de provider.

Para adicionar/trocar providers, edite `KORE_DIR/providers.json` (criado na
primeira execução a partir de `kore_providers_defaults.json`). Vários providers
são suportados; cada um é identificado pela sua chave no JSON.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.request

from kore_platform import opencode_config_path as _platform_opencode_config_path
import kore_common

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    class _UrllibResponse:
        def __init__(self, status_code: int, text: str):
            self.status_code = status_code
            self.text = text

        def json(self) -> Any:
            return json.loads(self.text)

    class _FallbackRequests:
        """Minimal curl_cffi.requests replacement when the wheel is unavailable (Termux)."""

        @staticmethod
        def get(url: str, *, headers: dict[str, str] | None = None,
                proxies: dict[str, str] | None = None, timeout: float = 12.0) -> _UrllibResponse:
            req = urllib.request.Request(url, headers=headers or {}, method="GET")
            handlers = [urllib.request.ProxyHandler(proxies)] if proxies else []
            opener = urllib.request.build_opener(*handlers)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    return _UrllibResponse(
                        int(resp.status), resp.read().decode("utf-8", errors="replace")
                    )
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                return _UrllibResponse(int(exc.code), body)

    cffi_requests = _FallbackRequests  # type: ignore[assignment]

ENV_KEY_PREFIX = "KORE_PROVIDER_API_KEY_"
MODELS_PATH = "/models"


def registry_path() -> Path:
    """Arquivo editável pelo usuário com um bloco por provider."""
    return kore_common.KORE_DIR / "providers.json"


def config_path() -> Path:
    """Config do OpenCode do ambiente atual (Termux usa ~/.config/opencode1)."""
    return _platform_opencode_config_path()


def _defaults_path() -> Path:
    beside = Path(__file__).resolve().parent / "kore_providers_defaults.json"
    if beside.is_file():
        return beside
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        return Path(frozen) / "kore_providers_defaults.json"
    return beside


def _atomic_write(path: Path, data: dict[str, Any]) -> bool:
    tmp = path.with_name(path.name + ".kore.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        kore_common.append_log(f"providers: falha ao gravar {path.name}: {exc}", level="warn")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _read_json(path: Path, invalid: Any = None) -> Any:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return invalid
    return value


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments plus trailing commas, preserving string contents."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    stripped = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", stripped)


def _read_jsonc(path: Path, invalid: Any = None) -> Any:
    """Read a JSON/JSONC file (OpenCode configs may contain comments)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if not raw.strip():
        return {}
    try:
        return json.loads(_strip_jsonc(raw))
    except (ValueError, TypeError):
        return invalid


def _is_id(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value or ""))


def load_registry() -> dict[str, dict[str, Any]]:
    """Lê o registro; na primeira execução semeia com os dados padrão do official."""
    path = registry_path()
    if not path.is_file():
        defaults = _read_json(_defaults_path(), {})
        if not isinstance(defaults, dict):
            kore_common.append_log("providers: dados padrão inválidos", level="warn")
            return {}
        _atomic_write(path, defaults)
        return copy.deepcopy(defaults)
    data = _read_json(path, None)
    if not isinstance(data, dict):
        kore_common.append_log("providers.json inválido; nada alterado", level="warn")
        return {}
    return {
        str(k): copy.deepcopy(v)
        for k, v in data.items()
        if _is_id(str(k)) and isinstance(v, dict)
    }


def save_registry(providers: dict[str, dict[str, Any]]) -> bool:
    return _atomic_write(registry_path(), providers)


def _config_layout(data: dict[str, Any]) -> tuple[str, str]:
    """Root/sub-key of the installed OpenCode config (v2 ``providers`` or legacy ``provider``)."""
    if isinstance(data.get("providers"), dict):
        return "providers", "settings"
    if isinstance(data.get("provider"), dict):
        return "provider", "options"
    return "providers", "settings"


def _config_data() -> dict[str, Any]:
    data = _read_jsonc(config_path(), {})
    return data if isinstance(data, dict) else {}


def _providers_in_config() -> dict[str, Any]:
    data = _config_data()
    if not isinstance(data, dict):
        return {}
    root, sub = _config_layout(data)
    block = data.get(root)
    if not isinstance(block, dict):
        return {}
    out: dict[str, Any] = {}
    for provider_id, value in block.items():
        if not isinstance(value, dict):
            continue
        item = copy.deepcopy(value)
        if sub != "settings":
            legacy = item.pop(sub, None)
            if "settings" not in item and isinstance(legacy, dict):
                item["settings"] = legacy
        out[str(provider_id)] = item
    return out


def config_upstreams() -> list[dict[str, Any]]:
    """Providers do config do OpenCode com API key real, para uso como upstream.

    Ignora o gateway local (loopback), chaves-placeholder e providers sem baseURL/API key.
    Não expõe o valor da chave fora deste dict (uso interno do gateway).
    """
    placeholder = {"public", "kore-local-gateway", "opennexus-local", "kore-local"}
    out: list[dict[str, Any]] = []
    for provider_id, block in _providers_in_config().items():
        settings = _settings(block)
        base = str(settings.get("baseURL") or "").strip()
        key = str(settings.get("apiKey") or "").strip()
        if not base or not key or key.lower() in placeholder:
            continue
        lowered = base.lower()
        if "127.0.0.1" in lowered or "localhost" in lowered or "::1" in lowered:
            continue
        models = block.get("models")
        model_ids = sorted(str(k) for k in models.keys()) if isinstance(models, dict) else []
        out.append({
            "id": str(provider_id),
            "base_url": base.rstrip("/"),
            "api_key": key,
            "models": model_ids,
        })
    return out


def _write_providers(providers: dict[str, dict[str, Any]]) -> bool:
    data = _config_data()
    if not isinstance(data, dict):
        data = {}
    root, sub = _config_layout(data)
    merged: dict[str, Any] = {}
    for provider_id, value in providers.items():
        if not isinstance(value, dict):
            continue
        item = copy.deepcopy(value)
        if sub != "settings":
            settings = item.pop("settings", None)
            if isinstance(settings, dict):
                item[sub] = settings
        merged[provider_id] = item
    data[root] = merged
    return _atomic_write(config_path(), data)


def _settings(block: dict[str, Any]) -> dict[str, Any]:
    value = block.get("settings")
    return value if isinstance(value, dict) else {}


def _key_mode(block: dict[str, Any], default_key: str) -> str:
    key = str(_settings(block).get("apiKey") or "")
    if not key:
        return "empty"
    if default_key and key == default_key:
        return "default"
    return "custom"


def _env_key(provider_id: str) -> str:
    name = ENV_KEY_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", provider_id).upper()
    return os.environ.get(name, "")


def _summary(provider_id: str, block: dict[str, Any], present: bool, default_key: str = "") -> dict[str, Any]:
    settings = _settings(block)
    models = block.get("models")
    return {
        "id": provider_id,
        "name": str(block.get("name") or provider_id),
        "package": str(block.get("package") or ""),
        "present": present,
        "key_mode": _key_mode(block, default_key),
        "models": sorted(models.keys()) if isinstance(models, dict) else [],
        "base_url": str(settings.get("baseURL") or ""),
    }


def status() -> dict[str, Any]:
    """Lista todos os providers do registro, sem expor valores de chave."""
    registry = load_registry()
    configured = _providers_in_config()
    items: list[dict[str, Any]] = []
    for provider_id, block in registry.items():
        in_config = configured.get(provider_id)
        effective = in_config if isinstance(in_config, dict) else block
        default_key = str(_settings(block).get("apiKey") or "")
        items.append(_summary(provider_id, effective, isinstance(in_config, dict), default_key))
    return {"ok": True, "providers": items}


def ensure_all() -> dict[str, Any]:
    """Mescla no config do OpenCode todo provider do registro ainda ausente."""
    registry = load_registry()
    configured = _providers_in_config()
    changed = False
    for provider_id, block in registry.items():
        if provider_id in configured:
            continue
        new_block = copy.deepcopy(block)
        env_key = _env_key(provider_id)
        if env_key:
            settings = _settings(new_block)
            settings["apiKey"] = env_key
            new_block["settings"] = settings
        configured[provider_id] = new_block
        changed = True
        kore_common.append_log(f"provider {provider_id} registrado em opencode.json", level="info")
    if changed:
        _write_providers(configured)
    return status()


def _resolve(provider_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not _is_id(provider_id):
        return None, None
    registry = load_registry()
    configured = _providers_in_config()
    block = configured.get(provider_id) or registry.get(provider_id)
    if not isinstance(block, dict):
        return None, None
    default_key = str(_settings(registry.get(provider_id) or {}).get("apiKey") or "")
    return copy.deepcopy(block), {"default_key": default_key}


def _upsert(provider_id: str, block: dict[str, Any]) -> dict[str, Any]:
    configured = _providers_in_config()
    configured[provider_id] = block
    _write_providers(configured)
    registry = load_registry()
    default_key = str(_settings(registry.get(provider_id) or {}).get("apiKey") or "")
    return _summary(provider_id, block, True, default_key) | {"ok": True}


def clear_key(provider_id: str) -> dict[str, Any]:
    """Esvazia a chave do provider, mantendo o bloco para o usuário editar."""
    block, meta = _resolve(provider_id)
    if block is None:
        return {"ok": False, "error": f"Provider desconhecido: {provider_id}"}
    settings = _settings(block)
    settings["apiKey"] = ""
    block["settings"] = settings
    result = _upsert(provider_id, block)
    result.pop("default_key", None)
    kore_common.append_log(f"provider {provider_id}: chave removida pelo usuário", level="info")
    return result


def set_key(provider_id: str, key: str) -> dict[str, Any]:
    """Define uma chave própria para qualquer provider do registro."""
    block, _meta = _resolve(provider_id)
    if block is None:
        return {"ok": False, "error": f"Provider desconhecido: {provider_id}"}
    settings = _settings(block)
    settings["apiKey"] = str(key or "")
    block["settings"] = settings
    result = _upsert(provider_id, block)
    result.pop("default_key", None)
    kore_common.append_log(f"provider {provider_id}: chave atualizada", level="info")
    return result


def test_provider(provider_id: str, timeout: float = 12.0) -> dict[str, Any]:
    """Chama GET <baseURL>/models com a chave do provider (endpoint OpenAI-compat)."""
    block, _meta = _resolve(provider_id)
    if block is None:
        return {"ok": False, "error": f"Provider desconhecido: {provider_id}"}
    settings = _settings(block)
    base = str(settings.get("baseURL") or "").strip()
    key = str(settings.get("apiKey") or "").strip()
    if not base or not key:
        return {"ok": False, "error": f"Provider {provider_id} sem baseURL ou apiKey"}
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    extra = block.get("headers")
    if isinstance(extra, dict):
        headers.update({str(k): str(v) for k, v in extra.items()})
    proxies = None
    if kore_common.is_port_open("127.0.0.1", kore_common.PROXY_PORT):
        proxy_url = f"http://127.0.0.1:{kore_common.PROXY_PORT}"
        proxies = {"http": proxy_url, "https": proxy_url}
    try:
        response = cffi_requests.get(
            base.rstrip("/") + MODELS_PATH,
            headers=headers,
            proxies=proxies,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - erro de rede é dado para a UI
        return {"ok": False, "provider": provider_id, "error": f"{type(exc).__name__}: {exc}"}
    models: list[str] = []
    try:
        payload = response.json()
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            models = [
                str(item.get("id"))
                for item in payload["data"]
                if isinstance(item, dict) and item.get("id")
            ]
    except (ValueError, TypeError):
        pass
    ok = 200 <= response.status_code < 400
    return {
        "ok": ok,
        "provider": provider_id,
        "status": response.status_code,
        "models": models[:100],
        "error": "" if ok else (response.text or "")[:300],
    }
