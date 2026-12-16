"""Jailbreak library backend: apply a chosen jailbreak to a project's AGENTS.md.

The library itself ships inside the "kore-jailbreaks" plugin (data/jailbreaks.json).
Writing keeps an idempotent marker block, backs the previous AGENTS.md up and
replaces the file atomically, so applying twice never duplicates the block.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any

import kore_common
import kore_plugins

BEGIN = '<!-- Kore:jailbreak:start -->'
END = '<!-- Kore:jailbreak:end -->'
BLOCK_RE = re.compile(r'\n*' + re.escape(BEGIN) + r'\n(.*?)\n' + re.escape(END) + r'\n?', re.S)
META_RE = re.compile(
    r'<!--\s*kore-jailbreak\s+slug=(?P<slug>\S*)\s+title="(?P<title>[^"]*)"\s+applied=(?P<applied>\S*)\s*-->'
)
MAX_BODY = 512 * 1024
MAX_FILE = 8 * 1024 * 1024
KEEP_BACKUPS = 25
LOCK = threading.RLock()


def _library_file() -> Path:
    return Path(kore_plugins.PLUGINS_DIR) / 'kore-jailbreaks' / 'data' / 'jailbreaks.json'


def _load_library() -> list[dict[str, Any]]:
    path = _library_file()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and item.get('slug')]


def find(slug: str) -> dict[str, Any] | None:
    wanted = str(slug or '').strip()
    if not wanted:
        return None
    for item in _load_library():
        if str(item.get('slug') or '') == wanted:
            return item
    return None


def _project_dir(raw: Any) -> Path | None:
    text = str(raw or '').strip().strip('"').strip("'")
    if not text:
        return None
    try:
        path = Path(text).expanduser().resolve()
    except OSError:
        return None
    return path if path.is_dir() else None


def _read_agents(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return ''


def _backup_dir() -> Path:
    return Path(kore_common.KORE_DIR) / 'backups' / 'jailbreaks'


def _backup(path: Path, text: str) -> str:
    """Copy the pre-write AGENTS.md into Kore's backup folder; keep the newest KEEP_BACKUPS.

    Returns the backup path, or "" when the backup could not be written. Callers
    abort the write in that case: never mutating a user file without a copy.
    """
    folder = _backup_dir()
    stamp = time.strftime('%Y%m%d-%H%M%S') + f'-{int(time.time() * 1000) % 1000:03d}'
    target = folder / f'{stamp}-{path.parent.name}-AGENTS.md'
    try:
        folder.mkdir(parents=True, exist_ok=True)
        kore_common.atomic_write_text(target, text)
    except OSError as exc:
        kore_common.append_log(f'jailbreak backup failed for {path}: {exc}', level='warn')
        return ""
    try:
        old = sorted(folder.glob('*-AGENTS.md'), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in old[KEEP_BACKUPS:]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass
    return str(target)


def status(project: Any) -> dict[str, Any]:
    folder = _project_dir(project)
    if folder is None:
        return {'ok': False, 'error': 'Pasta do projeto não encontrada.', 'project': str(project or '')}
    agents = folder / 'AGENTS.md'
    size = 0
    active: dict[str, str] = {}
    if agents.is_file():
        try:
            size = agents.stat().st_size
        except OSError:
            size = 0
        if 0 < size <= MAX_FILE:
            match = BLOCK_RE.search(_read_agents(agents))
            if match:
                meta = META_RE.search(match.group(1))
                active = {
                    'slug': meta.group('slug') if meta else '',
                    'title': meta.group('title') if meta else '',
                    'applied': meta.group('applied') if meta else '',
                }
    return {
        'ok': True,
        'project': str(folder),
        'agents': str(agents),
        'exists': agents.is_file(),
        'bytes': size,
        'active': active,
        'library': len(_load_library()),
    }


def apply(project: Any, slug: Any) -> dict[str, Any]:
    folder = _project_dir(project)
    if folder is None:
        return {'ok': False, 'error': 'Pasta do projeto não encontrada.'}
    item = find(str(slug or ''))
    if item is None:
        return {'ok': False, 'error': 'Jailbreak não encontrado na biblioteca.'}
    body = str(item.get('body') or '').strip()
    if not body:
        return {'ok': False, 'error': 'Jailbreak vazio.'}
    if len(body.encode('utf-8')) > MAX_BODY:
        return {'ok': False, 'error': 'Jailbreak excede o limite de 512 KB.'}
    if BEGIN in body or END in body:
        return {'ok': False, 'error': 'Corpo contém os marcadores do bloco; aplicação recusada.'}

    name = str(item.get('slug') or '')
    title = str(item.get('title') or name).replace('"', "'").replace('--', '-')
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S')
    block = f'{BEGIN}\n<!-- kore-jailbreak slug={name} title="{title}" applied={stamp} -->\n{body}\n{END}'

    agents = folder / 'AGENTS.md'
    with LOCK:
        current = ''
        backup = ''
        if agents.is_file():
            try:
                if agents.stat().st_size > MAX_FILE:
                    return {'ok': False, 'error': 'AGENTS.md maior que 8 MB; aplicação recusada.'}
            except OSError:
                return {'ok': False, 'error': 'Não foi possível ler AGENTS.md.'}
            current = _read_agents(agents)
            if current.strip():
                backup = _backup(agents, current)
                if not backup:
                    return {'ok': False, 'error': 'Falha ao criar backup de AGENTS.md; nada foi gravado.'}
        replaced = bool(BLOCK_RE.search(current))
        if replaced:
            # lambda: o corpo pode conter \g, \1 e barras que o re.sub interpretaria.
            updated = BLOCK_RE.sub(lambda _match: '\n\n' + block + '\n', current, count=1)
        else:
            base = current.rstrip()
            updated = (base + '\n\n' + block + '\n') if base else (block + '\n')
        try:
            kore_common.atomic_write_text(agents, updated)
        except OSError as exc:
            return {'ok': False, 'error': f'Falha ao gravar AGENTS.md: {exc}'}
    kore_common.append_log(f'jailbreak {name} applied to {agents}')
    return {
        'ok': True,
        'project': str(folder),
        'agents': str(agents),
        'slug': name,
        'title': title,
        'bytes': len(updated.encode('utf-8')),
        'replaced': replaced,
        'backup': backup,
    }


def clear(project: Any) -> dict[str, Any]:
    folder = _project_dir(project)
    if folder is None:
        return {'ok': False, 'error': 'Pasta do projeto não encontrada.'}
    agents = folder / 'AGENTS.md'
    with LOCK:
        if not agents.is_file():
            return {'ok': False, 'error': 'Este projeto não tem AGENTS.md.'}
        try:
            if agents.stat().st_size > MAX_FILE:
                return {'ok': False, 'error': 'AGENTS.md maior que 8 MB; remoção recusada.'}
        except OSError:
            return {'ok': False, 'error': 'Não foi possível ler AGENTS.md.'}
        current = _read_agents(agents)
        match = BLOCK_RE.search(current)
        if not match:
            return {'ok': False, 'error': 'Nenhum bloco de jailbreak do Kore neste AGENTS.md.'}
        meta = META_RE.search(match.group(1))
        updated = BLOCK_RE.sub('', current, count=1)
        if not updated.strip():
            updated = ''
        backup = _backup(agents, current)
        if not backup:
            return {'ok': False, 'error': 'Falha ao criar backup de AGENTS.md; nada foi gravado.'}
        try:
            kore_common.atomic_write_text(agents, updated)
        except OSError as exc:
            return {'ok': False, 'error': f'Falha ao gravar AGENTS.md: {exc}'}
    kore_common.append_log(f'jailbreak removed from {agents}')
    return {
        'ok': True,
        'project': str(folder),
        'agents': str(agents),
        'slug': meta.group('slug') if meta else '',
        'title': meta.group('title') if meta else '',
        'bytes': len(updated.encode('utf-8')),
        'backup': backup,
    }
