"""One-time local state migration to the independent OpenNexus data directory.

Legacy names below are used only to retire old tasks and recognize installed
markup. This module makes no network requests and never deletes source data.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import time

from ouc_common import DEST_DIR, OLD_DEST_DIR, OLD_TASK_KEEPER, OLD_TASK_GUARD, append_log, run_hidden

MARKER = DEST_DIR / 'opennexus_migration.json'
LOG = DEST_DIR / 'logs/migration.log'
SKIP = {'scripts', 'bin', 'logs', 'webview_cache', 'update', 'rank', 'reports', 'report',
        'notices.json', 'notices_state.json', 'turbo.json', 'extras_token', 'run',
        'worker_version.txt', 'keeper.pause', 'skip_maintenance.flag'}


def normalize_renderer(html: str) -> str:
    """Remove previous branding and helper scripts before installing Kore's own."""
    html = re.sub(r'<style id="(?:openhop|opennexus)-wordmark">.*?</style>\s*', '', html, flags=re.S)
    return re.sub(r'<script id="(?:openhop|opennexus)-extras"[^>]*>.*?</script>\s*', '', html, flags=re.S)


def has_legacy_renderer(html: str) -> bool:
    return any(m in html for m in (
        'id="openhop-wordmark"', 'id="openhop-extras"',
        'id="opennexus-wordmark"', 'id="opennexus-extras"',
    ))


def has_legacy_banner(text: str) -> bool:
    return '/*openhop-nobanner*/!1&&' in text or '/*opennexus-nobanner*/!1&&' in text


def normalize_banner(text: str) -> str:
    return text.replace('/*openhop-nobanner*/!1&&', '').replace('/*opennexus-nobanner*/!1&&', '')


def needs_migration() -> bool:
    return OLD_DEST_DIR.is_dir() and not MARKER.is_file()


def _copy_state() -> int:
    count = 0
    for item in OLD_DEST_DIR.iterdir():
        if item.name.lower() in SKIP or item.is_symlink():
            continue
        if item.suffix.lower() in {'.exe', '.cmd', '.bat', '.ps1', '.log', '.py'}:
            continue
        target = DEST_DIR / item.name
        if item.is_dir():
            for source in item.rglob('*'):
                rel = source.relative_to(item)
                if source.is_symlink() or any(x.lower() in SKIP for x in rel.parts):
                    continue
                dest = target / rel
                if source.is_file() and not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, dest)
                    count += 1
        elif not target.exists():
            shutil.copy2(item, target)
            count += 1
    return count


def _retire_tasks() -> bool:
    found = False
    for task in (OLD_TASK_KEEPER, OLD_TASK_GUARD):
        if run_hidden(['schtasks', '/Query', '/TN', task], timeout=6).returncode == 0:
            found = True
            run_hidden(['schtasks', '/End', '/TN', task], timeout=8)
            if run_hidden(['schtasks', '/Delete', '/TN', task, '/F'], timeout=8).returncode != 0:
                raise OSError('Não foi possível retirar a tarefa antiga: ' + task)
    return found


def _stop_workers() -> None:
    import psutil
    old = str(OLD_DEST_DIR.resolve()).lower()
    workers = {'warp_keeper.py', 'zen_guard.py', 'zen_proxy.py', 'opencode_extras.py'}
    pending = []
    for process in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            if process.pid == os.getpid():
                continue
            command = ' '.join(process.info.get('cmdline') or []).lower()
            is_script = old in command and any(name in command for name in workers)
            is_worker = '--worker' in command and (process.info.get('name') or '').lower() in {'openhop.exe', 'opennexus.exe'}
            if is_script or is_worker:
                process.terminate()
                pending.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    _, alive = psutil.wait_procs(pending, timeout=3)
    for process in alive:
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def _retire_user_entries() -> bool:
    import winreg
    target = str(OLD_DEST_DIR / 'bin').rstrip('\\').lower()
    had_path = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment', 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            current, kind = winreg.QueryValueEx(key, 'Path')
            parts = str(current).split(';')
            filtered = [p for p in parts if p.rstrip('\\').lower() != target]
            had_path = filtered != parts
            if had_path:
                winreg.SetValueEx(key, 'Path', 0, kind, ';'.join(filtered))
    except FileNotFoundError:
        pass
    os.environ['PATH'] = ';'.join(p for p in os.environ.get('PATH', '').split(';') if p.rstrip('\\').lower() != target)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run', 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, 'openhop')
    except FileNotFoundError:
        pass
    return had_path


def migrate() -> dict:
    result = {'migrated': False, 'had_tasks': False, 'had_path': False}
    if not needs_migration():
        return result
    DEST_DIR.mkdir(parents=True, exist_ok=True)
    try:
        result['had_tasks'] = _retire_tasks() if os.name == 'nt' else False
        _stop_workers()
        copied = _copy_state()
        result['had_path'] = _retire_user_entries() if os.name == 'nt' else False
        settings = DEST_DIR / 'app_settings.json'
        if settings.is_file():
            data = json.loads(settings.read_text(encoding='utf-8'))
            for key in ('auto_update', 'notify_updates', 'turbo'):
                data.pop(key, None)
            data['autostart_configured'] = False
            settings.write_text(json.dumps(data, indent=2), encoding='utf-8')
        MARKER.write_text(json.dumps({'at': int(time.time()), 'copied': copied}), encoding='utf-8')
        result['migrated'] = True
        append_log(LOG, f'Migrated {copied} local files. Source data retained; remote caches excluded.')
    except Exception as exc:
        append_log(LOG, 'Migration incomplete; will retry: ' + str(exc))
        result['error'] = str(exc)
    return result


def migrate_legacy_egress_from_settings() -> bool:
    """One-time migration of legacy egress_mode/warp_scope from Kore/settings.json to lane/egress_mode.json."""
    try:
        from kore_common import SETTINGS_FILE
        import proxy_chain
        if proxy_chain.EGRESS_CONFIG_FILE.is_file() or not SETTINGS_FILE.is_file():
            return False
        raw = json.loads(SETTINGS_FILE.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return False
        legacy_mode = str(raw.get('egress_mode') or '').strip().lower()
        legacy_scope = str(raw.get('warp_scope') or '').strip().lower()
        if legacy_mode in ('warp', 'clean', 'tor', 'custom', 'vpn'):
            scope = 'system' if legacy_scope == 'system' else 'isolated'
            proxy_chain.set_egress_config(legacy_mode, '127.0.0.1:10808', 'socks5', scope)
            return True
    except Exception:
        pass
    return False
