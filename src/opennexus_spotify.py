"""Local Spotify, Spicetify, and SoundCloud controls.

Windows: media sessions (WinRT) and per-app audio sessions.
Linux: MPRIS2 players over the session D-Bus and PulseAudio sink inputs.
"""
from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from opennexus_spotify_audio import media_audio, process_names_for_app
from ouc_common import DEST_DIR, append_log

_LOCK = threading.Lock()
_cached: dict[str, dict] = {}
_checked: dict[str, float] = {}
_VALID_SOURCES = ('auto', 'spotify', 'soundcloud')


def _has_spicetify() -> bool:
    home = Path.home()
    if (home / '.config' / 'spicetify' / 'config-xpui.ini').is_file():
        return True
    if os.name != 'nt' and (home / '.spicetify').is_dir():
        return True
    appdata = Path(os.environ.get('APPDATA', home / 'AppData' / 'Roaming'))
    local = Path(os.environ.get('LOCALAPPDATA', home / 'AppData' / 'Local'))
    if (appdata / 'spicetify' / 'config-xpui.ini').is_file():
        return True
    if (local / 'spicetify' / 'spicetify.exe').is_file():
        return True
    return bool(shutil.which('spicetify'))


def _clean_source(value: object) -> str:
    val = str(value or 'auto').strip().lower()
    return val if val in _VALID_SOURCES else 'auto'


def _open_player(source: str) -> None:
    if os.name != 'nt':
        import shutil as _sh
        import subprocess as _sp
        if source == 'soundcloud':
            for exe in ('soundcloud-desktop', 'soundcloud', 'auryo', 'soundnode'):
                found = _sh.which(exe)
                if found:
                    _sp.Popen([found], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
                    return
            _sp.Popen(['xdg-open', 'https://soundcloud.com'], stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        for exe in ('spotify', 'spotify-adblock', 'spotify-launcher'):
            found = _sh.which(exe)
            if found:
                _sp.Popen([found], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True)
                return
        _sp.Popen(['xdg-open', 'https://open.spotify.com'], stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    if source == 'soundcloud':
        local = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))
        for candidate in (
            local / 'Programs' / 'soundcloud' / 'SoundCloud.exe',
            local / 'Programs' / 'SoundCloud' / 'SoundCloud.exe',
            local / 'SoundCloud' / 'SoundCloud.exe',
        ):
            if candidate.is_file():
                os.startfile(str(candidate))
                return
        os.startfile('https://soundcloud.com')
        return
    os.startfile('spotify:')

_MEDIA_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
  $propertiesType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType=WindowsRuntime]
  $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
  } | Select-Object -First 1
  function Await-Media($operation, [Type]$resultType) {
    $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
    if (-not $task.Wait(4500)) { throw 'O Spotify demorou para responder.' }
    return $task.Result
  }
  function Close-MediaObject($value) {
    if ($null -eq $value) { return }
    try {
      if ($value -is [System.IDisposable]) { ([System.IDisposable]$value).Dispose() }
      elseif ([System.Runtime.InteropServices.Marshal]::IsComObject($value)) {
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($value)
      }
    } catch {} # Album art cleanup must not invalidate the playback state.
  }
  $manager = Await-Media ($managerType::RequestAsync()) $managerType
  $wantedSource = '__SOURCE__'
  $scWindow = $false
  try {
    $scWindow = [bool](Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -match '(?i)soundcloud' } | Select-Object -First 1)
  } catch {}
  $allSessions = @($manager.GetSessions())
  $candidates = @()
  foreach ($s in $allSessions) {
    $aumid = [string]$s.SourceAppUserModelId
    $kind = ''
    $priority = 99
    if ($aumid -match '(?i)(spotify|spicetify)') {
      $kind = 'spotify'
      $priority = 1
    } elseif ($aumid -match '(?i)(soundcloud|auryo|soundnode)') {
      $kind = 'soundcloud'
      $priority = 1
    } elseif ($aumid -match '(?i)(chrome|msedge|brave|firefox|opera|vivaldi|arc|zen|chromium)') {
      if ($wantedSource -eq 'soundcloud' -or $scWindow) {
        $kind = 'soundcloud'
        $priority = 2
      }
    }
    if (-not $kind) { continue }
    if ($wantedSource -ne 'auto' -and $kind -ne $wantedSource) { continue }
    $isPlaying = ($s.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Playing')
    $candidates += [pscustomobject]@{
      Session = $s
      Kind = $kind
      AppId = $aumid
      PlayingRank = $(if ($isPlaying) { 0 } else { 1 })
      Priority = $priority
    }
  }
  $picked = $candidates | Sort-Object PlayingRank, Priority | Select-Object -First 1
  if (-not $picked) {
    $emptyTitle = if ($wantedSource -eq 'soundcloud') { 'Abra o SoundCloud' } else { 'Abra o Spotify ou SoundCloud' }
    $emptyArtist = if ($wantedSource -eq 'soundcloud') { 'Inicie uma faixa no SoundCloud (app ou navegador) para controlar por aqui.' } else { 'Inicie uma música no Spotify, Spicetify ou SoundCloud.' }
    @{ok=$true;available=$false;playing=$false;source=$(if($wantedSource -eq 'auto'){'spotify'}else{$wantedSource});app_id='';title=$emptyTitle;artist=$emptyArtist;cover='';position=0;duration=0;can_seek=$false;can_next=$false;can_previous=$false;can_toggle=$false} | ConvertTo-Json -Compress
    exit 0
  }
  $session = $picked.Session
  $activeSource = $picked.Kind
  $activeAppId = $picked.AppId
  $action = '__ACTION__'
  if ($action -ne 'status') {
    $operation = switch ($action) {
      'play_pause' { $session.TryTogglePlayPauseAsync() }
      'next' { $session.TrySkipNextAsync() }
      'previous' { $session.TrySkipPreviousAsync() }
      'seek' {
        $timeline = $session.GetTimelineProperties()
        if (-not $session.GetPlaybackInfo().Controls.IsPlaybackPositionEnabled -or $timeline.EndTime.Ticks -le 0) {
          throw 'Esta música não permite escolher o trecho no player do Windows.'
        }
        $first = [Math]::Max($timeline.StartTime.Ticks,$timeline.MinSeekTime.Ticks)
        $last = $timeline.EndTime.Ticks
        if ($timeline.MaxSeekTime.Ticks -gt $first) { $last = [Math]::Min($last,$timeline.MaxSeekTime.Ticks) }
        $target = [long][Math]::Max($first,[Math]::Min($last,[long]__POSITION_TICKS__))
        $session.TryChangePlaybackPositionAsync($target)
      }
    }
    if (-not (Await-Media $operation ([bool]))) { throw 'O Spotify não aceitou este comando agora.' }
  }
  $properties = Await-Media ($session.TryGetMediaPropertiesAsync()) $propertiesType
  $playback = $session.GetPlaybackInfo()
  $timeline = $session.GetTimelineProperties()
  $position = [Math]::Max(0,$timeline.Position.TotalSeconds)
  if ($playback.PlaybackStatus.ToString() -eq 'Playing') { $position += [Math]::Max(0,([DateTimeOffset]::Now - $timeline.LastUpdatedTime).TotalSeconds) }
  if ($timeline.EndTime.TotalSeconds -gt 0) { $position = [Math]::Min($position,$timeline.EndTime.TotalSeconds) }
  $cover = ''
  if ($properties.Thumbnail) {
    $stream=$null;$reader=$null
    try {
      $streamType = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType=WindowsRuntime]
      $stream = Await-Media ($properties.Thumbnail.OpenReadAsync()) $streamType
      # PowerShell exposes the raw WinRT stream as __ComObject. Adapt it before reading inherited members.
      $adapter = [System.IO.WindowsRuntimeStreamExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsStream' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.FullName -eq 'Windows.Storage.Streams.IRandomAccessStream'
      } | Select-Object -First 1
      $reader = $adapter.Invoke($null, @($stream))
      if ($reader.Length -gt 0 -and $reader.Length -le 262144) {
        $bytes = New-Object byte[] ([int]$reader.Length)
        $offset = 0
        while ($offset -lt $bytes.Length) {
          $read = $reader.Read($bytes, $offset, $bytes.Length - $offset)
          if ($read -le 0) { break }
          $offset += $read
        }
        $mime = ''
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 255 -and $bytes[1] -eq 216 -and $bytes[2] -eq 255) { $mime = 'image/jpeg' }
        elseif ($bytes.Length -ge 8 -and [BitConverter]::ToString($bytes,0,8) -eq '89-50-4E-47-0D-0A-1A-0A') { $mime = 'image/png' }
        elseif ($bytes.Length -ge 12 -and [Text.Encoding]::ASCII.GetString($bytes,0,4) -eq 'RIFF' -and [Text.Encoding]::ASCII.GetString($bytes,8,4) -eq 'WEBP') { $mime = 'image/webp' }
        if ($mime -and $offset -eq $bytes.Length) { $cover = 'data:' + $mime + ';base64,' + [Convert]::ToBase64String($bytes) }
      }
    } catch {} finally { Close-MediaObject $reader; Close-MediaObject $stream }
  }
  $controls=$playback.Controls
  @{ok=$true;available=$true;playing=($playback.PlaybackStatus.ToString() -eq 'Playing');source=$activeSource;app_id=$activeAppId;title=[string]$properties.Title;
    artist=[string]$properties.Artist;album=[string]$properties.AlbumTitle;cover=$cover;
    position=$position;duration=[Math]::Max(0,$timeline.EndTime.TotalSeconds);
    can_seek=([bool]$controls.IsPlaybackPositionEnabled -and $timeline.EndTime.Ticks -gt 0);
    can_next=[bool]$controls.IsNextEnabled;can_previous=[bool]$controls.IsPreviousEnabled;
    can_toggle=([bool]$controls.IsPlayPauseToggleEnabled -or [bool]$controls.IsPlayEnabled -or [bool]$controls.IsPauseEnabled)} | ConvertTo-Json -Compress
} catch { @{ok=$false;error='Não foi possível acessar o player de mídia no Windows.';diagnostic=($_.Exception.Message + ' [line ' + $_.InvocationInfo.ScriptLineNumber + ']')} | ConvertTo-Json -Compress }
'''


_MPRIS_BROWSER_RE = re.compile(r'(?i)(chrome|msedge|brave|firefox|opera|vivaldi|arc|zen|chromium)')
_MPRIS_SOUNDCLOUD_RE = re.compile(r'(?i)(soundcloud|auryo|soundnode|nuclear)')
_MPRIS_SPOTIFY_RE = re.compile(r'(?i)(spotify|spicetify)')


def _dbus_send(*args: str, timeout: float = 5.0) -> str:
    exe = shutil.which('dbus-send')
    if not exe:
        raise OSError('dbus-send não encontrado.')
    res = subprocess.run([exe, '--session', '--print-reply', *args],
                         capture_output=True, text=True, errors='replace', timeout=timeout)
    if res.returncode != 0:
        raise OSError((res.stderr or 'dbus-send falhou').strip()[:200])
    return res.stdout


def _dbus_send_dest(dest: str, path: str, member: str, *extra: str, timeout: float = 5.0) -> str:
    return _dbus_send(f'--dest={dest}', path, member, *extra, timeout=timeout)


def _mpris_players() -> list[str]:
    out = _dbus_send('--dest=org.freedesktop.DBus', '/', 'org.freedesktop.DBus.ListNames')
    return [ln.split('"')[1] for ln in out.splitlines() if 'org.mpris.MediaPlayer2.' in ln and '"' in ln]


def _pick_player(players: list[str], wanted_source: str, sc_window: bool) -> str:
    """Pick an MPRIS bus name: playing Spotify/Spicetify first, then SoundCloud-ish, then browsers."""
    scored: list[tuple[int, int, str]] = []
    for bus in players:
        low = bus.lower()
        kind = ''
        priority = 99
        if _MPRIS_SPOTIFY_RE.search(low):
            kind, priority = 'spotify', 1
        elif _MPRIS_SOUNDCLOUD_RE.search(low):
            kind, priority = 'soundcloud', 1
        elif _MPRIS_BROWSER_RE.search(low):
            if wanted_source == 'soundcloud' or sc_window:
                kind, priority = 'soundcloud', 2
        if not kind:
            continue
        if wanted_source != 'auto' and kind != wanted_source:
            continue
        playing_rank = 1
        try:
            res = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                                  'string:org.mpris.MediaPlayer2.Player', 'string:PlaybackStatus', timeout=3.0)
            playing_rank = 0 if 'Playing' in res else 1
        except Exception:
            pass
        scored.append((playing_rank, priority, bus))
    scored.sort()
    return scored[0][2] if scored else ''


def _fetch_art_data_url(art_url: str) -> str:
    if not art_url or not art_url.startswith(('http://', 'https://')):
        return ''
    try:
        req = urllib.request.Request(art_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = resp.read(262145)
        if not data or len(data) > 262144:
            return ''
        if data[:3] == b'\xff\xd8\xff':
            mime = 'image/jpeg'
        elif data[:8] == b'\x89PNG\r\n\x1a\n':
            mime = 'image/png'
        elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
            mime = 'image/webp'
        else:
            return ''
        return 'data:' + mime + ';base64,' + base64.b64encode(data).decode('ascii')
    except Exception:
        return ''


def _media_linux(action: str = 'status', position: float | None = None, source: str = 'auto') -> dict:
    """MPRIS2 implementation of the Windows media-session query/control."""
    empty_title = 'Abra o SoundCloud' if source == 'soundcloud' else 'Abra o Spotify ou SoundCloud'
    empty_artist = ('Inicie uma faixa no SoundCloud (app ou navegador) para controlar por aqui.'
                    if source == 'soundcloud' else 'Inicie uma música no Spotify, Spicetify ou SoundCloud.')
    players = _mpris_players()
    sc_window = any(_MPRIS_SOUNDCLOUD_RE.search(p.lower()) for p in players)
    bus = _pick_player(players, source, sc_window)
    if not bus:
        return {'ok': True, 'available': False, 'playing': False,
                'source': ('spotify' if source == 'auto' else source), 'app_id': '',
                'title': empty_title, 'artist': empty_artist, 'cover': '',
                'position': 0, 'duration': 0, 'can_seek': False,
                'can_next': False, 'can_previous': False, 'can_toggle': False}

    if action in ('play_pause', 'next', 'previous'):
        member = {'play_pause': 'PlayPause', 'next': 'Next', 'previous': 'Previous'}[action]
        _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.mpris.MediaPlayer2.Player.' + member)
    elif action == 'seek' and position is not None:
        meta_probe = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                                     'string:org.mpris.MediaPlayer2.Player', 'string:Metadata')
        trackid_m = re.search(r'object path "([^"]+)"', meta_probe)
        trackid = trackid_m.group(1) if trackid_m else '/org/mpris/MediaPlayer2/TrackList/NoTrack'
        target_us = int(max(0, position) * 1_000_000)
        _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.mpris.MediaPlayer2.Player.SetPosition',
                        f'objpath:{trackid}', f'int64:{target_us}')

    status_out = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                                 'string:org.mpris.MediaPlayer2.Player', 'string:PlaybackStatus')
    playing = 'Playing' in status_out
    meta_out = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                               'string:org.mpris.MediaPlayer2.Player', 'string:Metadata')

    def _meta_str(key: str) -> str:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*(?:variant\s+)?string\s+"([^"]*)"', meta_out, re.S)
        return m.group(1) if m else ''

    art_url = ''
    m = re.search(r'"mpris:artUrl"\s*:\s*(?:variant\s+)?string\s+"([^"]*)"', meta_out, re.S)
    if m:
        art_url = m.group(1)
    length_us = 0.0
    m = re.search(r'"mpris:length"\s*:\s*(?:variant\s+)?(?:uint64|int64)\s+(\d+)', meta_out)
    if m:
        length_us = float(m.group(1))
    position_us = 0.0
    try:
        pos_out = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                                  'string:org.mpris.MediaPlayer2.Player', 'string:Position')
        m = re.search(r'(?:variant\s+)?(?:uint64|int64)\s+(\d+)', pos_out)
        if m:
            position_us = float(m.group(1))
    except Exception:
        pass

    can_seek = can_next = can_previous = False
    for prop, target in (('CanSeek', 'can_seek'), ('CanGoNext', 'can_next'), ('CanGoPrevious', 'can_previous')):
        try:
            out = _dbus_send_dest(bus, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties.Get',
                                  'string:org.mpris.MediaPlayer2.Player', f'string:{prop}')
            val = 'true' in out.lower()
            if target == 'can_seek':
                can_seek = val
            elif target == 'can_next':
                can_next = val
            else:
                can_previous = val
        except Exception:
            pass

    app_id = bus.replace('org.mpris.MediaPlayer2.', '')
    low_id = app_id.lower()
    if _MPRIS_SPOTIFY_RE.search(low_id):
        active_source = 'spotify'
    elif _MPRIS_SOUNDCLOUD_RE.search(low_id) or _MPRIS_BROWSER_RE.search(low_id):
        active_source = 'soundcloud'
    else:
        active_source = 'spotify'
    artist = _meta_str('xesam:artist').strip("[]'")
    return {
        'ok': True, 'available': True, 'playing': playing, 'source': active_source, 'app_id': app_id,
        'title': _meta_str('xesam:title'), 'artist': artist,
        'album': _meta_str('xesam:album'), 'cover': _fetch_art_data_url(art_url),
        'position': max(0.0, position_us / 1_000_000), 'duration': max(0.0, length_us / 1_000_000),
        'can_seek': bool(can_seek), 'can_next': bool(can_next), 'can_previous': bool(can_previous),
        'can_toggle': True,  # every MPRIS player implements PlayPause
    }


def _media(action='status', position=None, source='auto') -> dict:
    if os.name != 'nt':
        return _media_linux(action, position, _clean_source(source))
    system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    shell = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    src = _clean_source(source)
    cmd = (
        _MEDIA_SCRIPT
        .replace('__ACTION__', action)
        .replace('__SOURCE__', src)
        .replace('__POSITION_TICKS__', str(round(position * 10000000)) if position is not None else '0')
    )
    result = subprocess.run([str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', cmd], capture_output=True,
                            text=True, encoding='utf-8-sig', errors='replace', timeout=12,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode or len(result.stdout) > 524288:
        raise ValueError('O player de mídia não respondeu. Abra o Spotify ou SoundCloud e tente novamente.')
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or not isinstance(data.get('ok'), bool):
        raise ValueError('O Windows retornou um estado de mídia inválido.')
    diagnostic = data.pop('diagnostic', None)
    if diagnostic:
        append_log(DEST_DIR / 'logs' / 'spotify.log', str(diagnostic)[:2000])
    return data


def dispatch(action='state', payload=None) -> dict:
    payload = payload if isinstance(payload, dict) else {}
    if action not in ('state', 'play_pause', 'next', 'previous', 'seek', 'volume', 'mute', 'open'):
        return {'ok': False, 'error': 'Comando do player inválido.'}
    requested_source = _clean_source(payload.get('source'))
    try:
        with _LOCK:
            if action == 'state' and requested_source in _cached and not payload.get('refresh') and time.monotonic() - _checked.get(requested_source, 0.0) < 2:
                return dict(_cached[requested_source])
            prev = _cached.get(requested_source) or {}
            prev_app_id = str(prev.get('app_id') or '')
            prev_source = str(prev.get('source') or ('soundcloud' if requested_source == 'soundcloud' else 'spotify'))
            audio = None
            if action == 'seek':
                value = payload.get('position')
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 604800 or not math.isfinite(value):
                    raise ValueError('Escolha um tempo válido para a faixa.')
            elif action == 'volume':
                value = payload.get('value')
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
                    raise ValueError('Escolha um volume entre 0 e 100.')
                app_names = process_names_for_app(prev_app_id, prev_source)
                audio = media_audio(volume=float(value), app_names=app_names)
                if not audio['can_volume']:
                    raise ValueError('Inicie uma faixa no player deste computador para ajustar o volume.')
            elif action == 'mute':
                if not isinstance(payload.get('value'), bool):
                    raise ValueError('Estado de volume inválido.')
                app_names = process_names_for_app(prev_app_id, prev_source)
                audio = media_audio(muted=payload['value'], app_names=app_names)
                if not audio['can_volume']:
                    raise ValueError('O player ainda não abriu uma saída de áudio neste computador.')
            elif action == 'open':
                _open_player('soundcloud' if requested_source == 'soundcloud' or (requested_source == 'auto' and prev_source == 'soundcloud') else 'spotify')
            data = (_media('seek', position=float(value), source=requested_source) if action == 'seek' else
                    _media(action if action in ('play_pause', 'next', 'previous') else 'status', source=requested_source))
            if not data.get('ok'):
                return data
            if action in ('play_pause', 'next', 'previous', 'seek') and not data.get('available'):
                raise ValueError('Abra o Spotify/Spicetify ou SoundCloud e inicie uma faixa primeiro.')
            active_source = str(data.get('source') or ('soundcloud' if requested_source == 'soundcloud' else 'spotify'))
            active_app_id = str(data.get('app_id') or '')
            data['requested_source'] = requested_source
            data['spicetify'] = _has_spicetify() if active_source == 'spotify' else False
            try:
                if audio is not None and action in ('volume', 'mute'):
                    data.update(audio)
                else:
                    data.update(media_audio(app_names=process_names_for_app(active_app_id, active_source)))
            except OSError:
                data.update(can_volume=False, volume=0, muted=False)
            _cached[requested_source] = dict(data)
            _checked[requested_source] = time.monotonic()
            return data
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        _cached.pop(requested_source, None)
        return {'ok': False, 'error': str(exc) if isinstance(exc, ValueError) else 'Não foi possível controlar o player. Verifique se ele está aberto.'}
