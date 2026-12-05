from __future__ import annotations
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent
WIN = sys.platform == 'win32'
NO_WINDOW = 134217728 if WIN else 0
GAME = 'com.supercell.clashroyale'
SCREEN = (900, 2000)
TOOLS = ('memexec', 'fast_tap')
DEVICE_KILL = 'for n in mumu-live-reader-v2 queue_probe turn_clock; do p=$(pidof $n); [ -n "$p" ] && kill $p; done'
MAC_MUMU = (Path('/Applications/MuMuPlayer Pro.app/Contents/MacOS'), Path('/Applications/MuMuPlayer.app/Contents/MacOS'), Path.home() / 'mumu' / 'MuMuPlayer Pro.app' / 'Contents' / 'MacOS')

def run(args: list, timeout: float=30, data: bytes | None=None) -> tuple[str, int]:
    import tempfile
    try:
        with tempfile.TemporaryFile() as out:
            try:
                done = subprocess.run([str(a) for a in args], stdout=out, stderr=subprocess.STDOUT, timeout=timeout, creationflags=NO_WINDOW, input=data, stdin=None if data is not None else subprocess.DEVNULL)
                code = done.returncode
            except subprocess.TimeoutExpired:
                code = 1
            out.seek(0)
            text = out.read().decode('utf-8', 'replace')
            return (text if code == 0 or text else f'(timed out after {timeout:g} s)', code)
    except (OSError, subprocess.SubprocessError) as error:
        return (f'(failed: {error})', 1)

def run_quiet(args: list, timeout: float=30) -> int:
    try:
        return subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW).returncode
    except (OSError, subprocess.SubprocessError):
        return 1
CANCEL = threading.Event()
STEP: dict = {'text': '', 'since': 0.0}
FIXES: list = []
SPAWNED: dict = {}
SPAWN_ENV: dict = {}

class Cancelled(Exception):
    pass

def step(text: str) -> None:
    STEP.update(text=text, since=time.time())
    if CANCEL.is_set():
        raise Cancelled(text)

def pause(seconds: float) -> None:
    if CANCEL.is_set():
        raise Cancelled(STEP.get('text', ''))
    time.sleep(seconds)

def fixed(detail, what: str, result: str, text: str='') -> None:
    line = f'auto-fix: {what}, {result}'
    FIXES.append(line)
    detail(line, text or line)
HELP = {'155': "This isn't the official Clash AI. Get the official app at clashais.com.", '221': 'Install MuMu Player (Windows: MuMu Player 12 or newer; Mac: MuMu Player Pro), then press Start consoles.', '222': 'Open MuMu, start this device (or choose the right one under MuMu device), then press Start consoles.', '223': "In MuMu, open this device's settings, turn Root permission on, restart the device, then press Start consoles.", '224': 'Close Clash Royale on this device and press Start consoles (Clash AI then sets the 900 x 2000 screen itself), or set it in MuMu: Display, Custom 900 x 2000, DPI 300.', '225': 'Install Clash Royale on this MuMu device (Google Play) and log in, then press Start consoles.', '226': 'Restart this MuMu device, then press Start consoles.', '227': 'Press Start consoles again; if it repeats, restart the computer.', '228': 'No MuMu device is ready: fix the error above, or choose a device under MuMu device.', '229': 'Another program reads this MuMu device: close it, or choose another device under MuMu device.', '230': 'No free port for the console: restart the computer, then press Start consoles.', '231': 'Set it by hand in MuMu: Display, Custom 900 x 2000, DPI 300, then restart the device.', '236': 'Starting took too long twice: restart MuMu, then press Start consoles.', '237': 'The console cannot reach the Clash AI server: check the internet, allow Clash AI in your firewall or antivirus, then press Stop consoles and Start consoles.'}
RUNNING_NO_ANSWER = "MuMu shows this device as running, but it does not answer Clash AI. Close the device in MuMu (its window, or Stop in MuMu's device list), start it again, wait for Android to finish starting, then press Start consoles."

def error_line(code: str, name: str | None=None, seen: dict | None=None) -> str:
    help_ = HELP.get(code)
    if code == '222' and (seen or {}).get('running'):
        help_ = RUNNING_NO_ANSWER
    text = f'Error {code}' + (f' - {help_}' if help_ else '')
    return f'{name}: {text}' if name else text
MUMU_SEEN: dict = {}
_MUMU_DIRS: list = []

def _mumu_root(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if (candidate / 'shell').is_dir() or (candidate / 'nx_main').is_dir():
            return candidate
    return None

def win_running_mumu() -> list[str]:
    out, _ = run(['powershell', '-NoProfile', '-NonInteractive', '-Command', "Get-Process | Where-Object { $_.Path -match 'mumu|nemu|NxDevice|NxMain' } | ForEach-Object { $_.Path } | Sort-Object -Unique"], 15)
    return [line.strip() for line in out.splitlines() if line.strip().lower().endswith('.exe')]

def win_mumu_dirs() -> list[Path]:
    if _MUMU_DIRS and all((d.is_dir() for d in _MUMU_DIRS)):
        return list(_MUMU_DIRS)
    if not _MUMU_DIRS and time.time() - MUMU_SEEN.get('at', 0) < 20:
        return []
    found: list[Path] = []
    listed: list[str] = []
    import winreg
    for hive, base in ((winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall'), (winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall'), (winreg.HKEY_CURRENT_USER, 'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall')):
        try:
            with winreg.OpenKey(hive, base) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as app:
                            shown = str(winreg.QueryValueEx(app, 'DisplayName')[0])
                            if 'mumu' not in shown.lower():
                                continue
                            for value in ('InstallLocation', 'DisplayIcon', 'UninstallString'):
                                try:
                                    raw = str(winreg.QueryValueEx(app, value)[0]).strip().strip('"').split('",')[0]
                                except OSError:
                                    continue
                                listed.append(f'{shown}: {value} = {raw[:200]}')
                                home = _mumu_root(Path(raw.split(',')[0].strip('"')))
                                if home is not None:
                                    found.append(home)
                    except OSError:
                        continue
        except OSError:
            continue
    running = win_running_mumu()
    for exe in running:
        home = _mumu_root(Path(exe))
        if home is not None:
            found.append(home)
    names = ('MuMuPlayer-12.0', 'MuMuPlayerGlobal-12.0', 'MuMu Player 12', 'MuMuPlayer', 'MuMu', 'MuMuPlayerGlobal')
    drives = [f'{c}:' for c in 'CDEFGHIJKLMNOPQRSTUVWXYZ' if os.path.isdir(f'{c}:\\')]
    for drive in drives:
        for top in ('\\Program Files\\Netease', '\\Program Files (x86)\\Netease', '\\Netease', '\\Program Files', ''):
            for name in names:
                found.append(Path(f'{drive}{top}\\{name}'))
    unique = []
    for d in found:
        if d.is_dir() and d not in unique:
            unique.append(d)
    MUMU_SEEN.clear()
    MUMU_SEEN.update(listed=listed, running=running, drives=drives, found=[str(d) for d in unique], at=time.time())
    _MUMU_DIRS[:] = unique
    return unique

def win_tool(name: str) -> str | None:
    for d in win_mumu_dirs():
        for sub in ('shell', 'nx_main', '.'):
            if (d / sub / name).is_file():
                return str(d / sub / name)
    return None

class MuMu:

    def __init__(self):
        self.manager = self.adb = None
        if WIN:
            self.installed = bool(win_mumu_dirs())
            self.manager = win_tool('mumu-cli.exe') or win_tool('MuMuManager.exe')
            self.adb = os.environ.get('CR_MUMU_ADB') or win_tool('adb.exe')
        else:
            mac = next((m for m in MAC_MUMU if m.is_dir()), None)
            self.installed = mac is not None
            if mac is not None:
                cli = mac / 'mumu-cli'
                self.manager = str(cli) if cli.exists() else None
                for adb in (mac / 'MuMu Android Device.app/Contents/MacOS/tools/adb', mac / 'MuMuEmulator.app/Contents/MacOS/tools/adb'):
                    if adb.exists():
                        self.adb = str(adb)
                        break
        self.adb = self.adb or 'adb'

    def info(self, index: int) -> dict:
        if not self.manager:
            return {}
        out, _ = run([self.manager, 'info', '-v', str(index)] if WIN else [self.manager, 'info', str(index)], 20)
        try:
            data = json.loads(out[out.index('{'):out.rindex('}') + 1])
        except ValueError:
            return {}
        if isinstance(data.get('return'), dict):
            data = data['return']
        return data

    def running(self, index: int) -> bool:
        info = self.info(index)
        return bool(info.get('is_android_started')) or info.get('player_state') == 'start_finished' or info.get('state') == 'running'

    def start(self, index: int) -> None:
        if self.manager:
            run([self.manager, 'control', '-v', str(index), 'launch'] if WIN else [self.manager, 'open', str(index)], 30)

    def all(self) -> list[dict]:
        if not self.manager:
            return []
        out, _ = run([self.manager, 'info', '-v', 'all'] if WIN else [self.manager, 'info', 'all'], 20)
        try:
            data = json.loads(out[out.index('{'):out.rindex('}') + 1])
        except ValueError:
            return []
        if isinstance(data.get('return'), dict):
            items = data['return'].get('results') or []
        elif 'index' in data:
            items = [data]
        else:
            items = [v for v in data.values() if isinstance(v, dict)]
        found = []
        for item in items:
            try:
                index = int(item.get('index'))
            except (TypeError, ValueError):
                continue
            running = item.get('state') == 'running' or bool(item.get('is_android_started')) or item.get('player_state') == 'start_finished'
            found.append({'index': index, 'name': str(item.get('name') or f'Device {index}'), 'running': running})
        return sorted(found, key=lambda d: d['index'])
    SCREEN_SETTING = {'resolutionType': 2, 'framebufferWidth': 2000, 'framebufferHeight': 900, 'framebufferDPI': 300}
    WIN_SCREEN = {'resolution_width.custom': 900, 'resolution_height.custom': 2000, 'resolution_dpi.custom': 300, 'resolution_width': 900, 'resolution_height': 2000, 'resolution_dpi': 300}
    last_screen_log = ''

    @property
    def can_set_screen(self) -> bool:
        return bool(self.manager)

    def set_screen(self, index: int) -> bool:
        if not self.can_set_screen:
            return False
        if WIN:
            return self._set_screen_windows(index)
        out, code = run([self.manager, 'config', str(index), '--setting', json.dumps(self.SCREEN_SETTING)], 30)
        if code != 0:
            return False
        bundle = next((d.get('bundle_path') for d in self._all_raw() if str(d.get('index')) == str(index)), None)
        if bundle:
            try:
                with open(Path(bundle) / 'setting' / 'vm.json', encoding='utf-8') as f:
                    saved = json.load(f)
                if any((saved.get(k) != v for k, v in self.SCREEN_SETTING.items())):
                    return False
            except (OSError, ValueError):
                pass
        run([self.manager, 'restart', str(index)], 60)
        return True

    def _settings(self, index: int) -> dict:
        out, _ = run([self.manager, 'setting', '-v', str(index), '-a'], 20)
        try:
            return json.loads(out[out.index('{'):out.rindex('}') + 1])
        except ValueError:
            return {}

    def _set_screen_windows(self, index: int) -> bool:
        log = []
        out, code = run([self.manager, 'control', '-v', str(index), 'shutdown'], 60)
        log.append(f'shutdown: exit {code} {out.strip()[:200]!r}')
        for _ in range(30):
            if not self.running(index):
                break
            time.sleep(1)
        tries = [('resolution_mode', 'custom')] + list(self.WIN_SCREEN.items())
        for key, value in tries:
            out, code = run([self.manager, 'setting', '-v', str(index), '-k', key, '-val', str(value)], 20)
            log.append(f'{key}={value}: exit {code} {out.strip()[:200]!r}')
        saved = self._settings(index)
        log.append('read back: ' + json.dumps({k: saved.get(k) for k in ['resolution_mode', *self.WIN_SCREEN]}))

        def same(k, v):
            try:
                return float(saved.get(k)) == float(v)
            except (TypeError, ValueError):
                return False
        ok = all((same(k, v) for k, v in self.WIN_SCREEN.items()))
        out, code = run([self.manager, 'control', '-v', str(index), 'launch'], 60)
        log.append(f'launch: exit {code} {out.strip()[:200]!r}')
        MuMu.last_screen_log = '\n'.join(log)
        return ok

    def _all_raw(self) -> list:
        out, _ = run([self.manager, 'info', 'all'], 20)
        try:
            data = json.loads(out[out.index('{'):out.rindex('}') + 1])
            return list((data.get('return') or {}).get('results') or [])
        except (ValueError, AttributeError):
            return []

    def adb_port(self, index: int) -> int:
        info = self.info(index)
        try:
            port = int(info.get('adb_port') or 0)
        except (TypeError, ValueError):
            port = 0
        host = str(info.get('adb_host_ip') or '').strip()
        if port and host and (host not in LOCAL_HOSTS):
            if not isinstance(getattr(self, 'hosts', None), dict):
                self.hosts = {}
            self.hosts[port] = host
        if not port and (not WIN):
            pids, _ = run(['pgrep', '-f', f'(MuMu Android Device|MuMuEmulator) --index {index}( |$)'], 10)
            pid = (pids.split() or [''])[0]
            if pid.isdigit():
                out, _ = run(['lsof', '-nP', '-a', '-p', pid, '-iTCP', '-sTCP:LISTEN'], 10)
                ports = [int(p) for p in re.findall(':(\\d+) \\(LISTEN\\)', out) if 16384 <= int(p) <= 26999]
                port = ports[0] if ports else 0
        return port or 16384 + 32 * index

def mumu_settings(mumu: MuMu, index: int) -> str:
    if not mumu.manager:
        return 'no manager'
    if not WIN:
        return 'Mac: mumu-cli config (keys known)'
    out, code = run([mumu.manager, 'setting', '-v', str(index), '-a'], 20)
    try:
        values = json.loads(out[out.index('{'):out.rindex('}') + 1])
        return json.dumps({k: v for k, v in values.items() if any((w in k.lower() for w in ('resolution', 'dpi', 'screen', 'orient')))})
    except ValueError:
        return f'exit {code}: {out[:1500]!r}'

def shell(adb: str, serial: str, command: str, timeout: float=20) -> str:
    return run([adb, '-s', serial, 'shell', command], timeout)[0].replace('\r', '')

def root_prefix(adb: str, serial: str) -> str | None:
    if 'uid=0' in shell(adb, serial, 'id'):
        return ''
    if 'uid=0' in shell(adb, serial, 'su -c id'):
        return 'su -c'
    run([adb, '-s', serial, 'root'], 20)
    time.sleep(2)
    run([adb, 'connect', serial], 15)
    return '' if 'uid=0' in shell(adb, serial, 'id') else None

def screen(adb: str, serial: str) -> tuple[int, int] | None:
    sizes = {}
    for line in shell(adb, serial, 'wm size').splitlines():
        kind, _, value = line.partition(':')
        try:
            w, h = (int(x) for x in value.strip().split('x'))
            sizes[kind.strip().split()[0].lower()] = (w, h)
        except ValueError:
            continue
    return sizes.get('override') or sizes.get('physical')

def push_tools(adb: str, serial: str, prefix: str='', folder: Path | None=None) -> bool:
    import base64
    import hashlib
    folder = folder or ROOT / 'build' / ('winport/x86_64' if WIN else '')
    for tool in TOOLS:
        try:
            with open(folder / tool, 'rb') as f:
                data = f.read()
        except OSError:
            return False
        target, staging = (f'/data/local/tmp/{tool}', f'/data/local/tmp/.{tool}.b64')
        remove = f'rm -f {target} {staging}'
        shell(adb, serial, f"{prefix} '{remove}'" if prefix else remove)
        text = base64.b64encode(data).decode()
        for i in range(0, len(text), 3000):
            out, code = run([adb, '-s', serial, 'shell', f"echo -n '{text[i:i + 3000]}' >> {staging}"], 30)
            if code != 0:
                return False
        shell(adb, serial, f'base64 -d {staging} > {target} && chmod 755 {target}; rm -f {staging}')
        check = shell(adb, serial, f'wc -c < {target}; sha256sum {target} 2>/dev/null').split()
        if not check or check[0] != str(len(data)):
            return False
        if len(check) > 1 and check[1] != hashlib.sha256(data).hexdigest():
            return False
    return True

def taken(serials: list[str]) -> set[str]:
    try:
        import other_consoles
        used = other_consoles.serials_in_use()
    except Exception:
        return set()
    return {s for s in serials if s in used}

def answers(port: int) -> bool:
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/state', timeout=1.5) as reply:
            return reply.status == 200
    except Exception:
        return False

def _state(port: int) -> dict | None:
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/state', timeout=3) as reply:
            data = json.loads(reply.read() or b'null') or {}
    except Exception:
        return None
    bot = data.get('bot') if isinstance(data.get('bot'), dict) else {}
    servers = data.get('model_servers') or bot.get('model_servers') or {}
    return {**servers, 'in_battle': bool(data.get('ok')), 'warnings': data.get('warnings') or bot.get('warnings'), 'reader_error': data.get('reader_error')}

def checked_in(state: dict | None) -> bool:
    return bool(state) and bool(state.get('checked_in') or state.get('confirmed') or state.get('refusal'))

def port_free(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(('127.0.0.1', port)) != 0

def bindable(port: int) -> bool:
    import socket
    with socket.socket() as s:
        try:
            s.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False

def free_port(after: int, avoid: set) -> int | None:
    for port in range(after + 1, min(after + 100, 65535)):
        if port not in avoid and port_free(port) and bindable(port):
            return port
    return None

def start(devices: list[dict], loader, say, detail=None, wrong_screen: list | None=None, remember=None) -> dict:
    FIXES.clear()
    return _start_mumu(devices, loader, say, detail, wrong_screen, remember)
START_WAIT = 180
CHECKIN_WAIT = 90
ADB_PORTS = (7555, 5555)
ADB_ENV: dict = {}
LOCAL_HOSTS = ('127.0.0.1', 'localhost', '0.0.0.0', '::1')

def serials_of(mumu, port: int) -> list:
    host = (getattr(mumu, 'hosts', None) or {}).get(port) if isinstance(getattr(mumu, 'hosts', None), dict) else None
    if not host:
        return [f'127.0.0.1:{port}']
    return [f'127.0.0.1:{port}', f'{host}:{port}'] + ([f'{host}:5555'] if port != 5555 else [])

def _connect(mumu, port: int, seen: dict, quick: bool=False) -> str | None:
    for serial in serials_of(mumu, port):
        seen['connect'] = run([mumu.adb, 'connect', serial], 8 if quick else 15)[0].strip()[:300]
        seen['state'] = run([mumu.adb, '-s', serial, 'get-state'], 10)[0].strip()[:300]
        if seen['state'].splitlines()[-1:] == ['device']:
            if not serial.startswith('127.0.0.1:'):
                seen['address'] = f'the device answered at its own address {serial} (Hyper-V MuMu)'
            return serial
        if adb_hangs(seen):
            break
    return None

def adb_hangs(seen: dict) -> bool:
    return str(seen.get('connect', '')).startswith('(timed out') or str(seen.get('state', '')).startswith('(timed out')

def _is_mumu(adb: str, serial: str) -> bool:
    out = shell(adb, serial, 'getprop | grep -i -c -E "nemu|mumu|netease"', 10).strip()
    return out.isdigit() and int(out) > 0

def _booted(mumu, serial: str, seen: dict) -> bool:
    seen['boot'] = shell(mumu.adb, serial, 'getprop sys.boot_completed', 10).strip()[:40]
    return seen['boot'] == '1'

def _who_listens(port: int) -> str:
    if WIN:
        out, _ = run(['powershell', '-NoProfile', '-NonInteractive', '-Command', f'Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | ForEach-Object {{ $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; "$($_.OwningProcess) $($p.Path)" }}'], 15)
    else:
        out, _ = run(['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN'], 10)
    return out.strip()[:500] or 'nothing'
OWN_SERVER: dict = {}

def _adb_answers(mumu) -> tuple[str, int]:
    return run([mumu.adb, 'devices'], 10)

def _excluded_ports() -> str:
    if not WIN:
        return '-'
    out, _ = run(['netsh', 'int', 'ipv4', 'show', 'excludedportrange', 'protocol=tcp'], 10)
    ranges = re.findall('^\\s*(\\d+)\\s+(\\d+)', out, re.M)
    hit = [f'{a}-{b}' for a, b in ranges if int(a) <= 5037 <= int(b)]
    return (f"5037 IS RESERVED by Windows ({', '.join(hit)})" if hit else 'free') + f'; {len(ranges)} ranges'

def adb_reset(mumu, detail, why: str) -> bool:
    step('resetting adb')
    try:
        import other_consoles
        busy = other_consoles.serials_in_use()
    except Exception:
        busy = set()
    if busy:
        fixed(detail, 'adb reset', 'skipped: another console on this computer uses adb', f'{why}\nin use: {sorted(busy)}')
        return False
    began = time.time()
    t0 = time.time()
    version, vcode = run([mumu.adb, 'version'], 10)
    version_s = time.time() - t0
    blocked = version.startswith('(timed out') or version.startswith('(failed')
    holder = _who_listens(int(os.environ.get('ANDROID_ADB_SERVER_PORT') or 5037))
    facts = [why, f'adb: {mumu.adb}', f"adb version ({version_s:.1f} s, exit {vcode}): {version.strip().replace(chr(13), '')[:200]!r}" + ('  <- adb.exe ITSELF does not run: antivirus / Windows blocks it' if blocked else ''), f'on adb port before: {holder}', f'Windows reserved ports: {_excluded_ports()}']
    killed = run_quiet([mumu.adb, 'kill-server'], 20)
    started = run_quiet([mumu.adb, 'start-server'], 30)
    listed, code = _adb_answers(mumu)
    facts.append(f'kill-server exit {killed}, start-server exit {started}, adb devices exit {code}: {listed[:300]!r}')
    if started == 0 and code == 0:
        fixed(detail, 'adb reset', f'done in {time.time() - began:.0f} s', '\n'.join(facts))
        return True
    own = next((port for port in (5137, 5237, 6037, 7037, 15037, 25037) if bindable(port)), None)
    if own is None:
        fixed(detail, 'adb reset', 'failed, no free port for an own adb server', '\n'.join(facts))
        return False
    os.environ['ANDROID_ADB_SERVER_PORT'] = str(own)
    ADB_ENV['ANDROID_ADB_SERVER_PORT'] = str(own)
    started = run_quiet([mumu.adb, 'start-server'], 30)
    listed, code = _adb_answers(mumu)
    facts.append(f'own port {own}, started the usual way: start-server exit {started}, adb devices exit {code}: {listed[:200]!r}')
    how = 'own adb server'
    if not (started == 0 and code == 0):
        run_quiet([mumu.adb, 'kill-server'], 10)
        try:
            process = subprocess.Popen([str(mumu.adb), 'nodaemon', 'server'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW | (512 if WIN else 0))
            OWN_SERVER.update(process=process, port=own)
            for _ in range(10):
                pause(1)
                if process.poll() is not None:
                    break
                listed, code = _adb_answers(mumu)
                if code == 0:
                    break
            facts.append(f"own port {own}, run by Clash AI (nodaemon): {('running' if process.poll() is None else f'ended, exit {process.poll()}')}, adb devices exit {code}: {listed[:200]!r}")
            how = 'adb server run by Clash AI'
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            facts.append(f'nodaemon server could not start: {error}')
            code = 1
    ok = code == 0
    fixed(detail, 'adb reset', f"{how} on port {own}: {('works' if ok else 'failed too')}", '\n'.join(facts))
    if not ok:
        stop_own_adb()
        os.environ.pop('ANDROID_ADB_SERVER_PORT', None)
        ADB_ENV.clear()
    return ok

def stop_own_adb() -> None:
    process = OWN_SERVER.pop('process', None)
    OWN_SERVER.clear()
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()

def _scan_ports(mumu, d: dict, seen: dict, detail, others: set) -> str | None:
    i, first = (d['mumu'], seen.get('port'))
    tried, answers_ = ([], {})
    for port in (first, 16384 + 32 * int(i), *ADB_PORTS):
        if port is None or port in tried or (port != first and port in others):
            continue
        tried.append(port)
        step(f'device {i}: trying adb port {port}')
        probe: dict = {}
        serial = _connect(mumu, port, probe, quick=True)
        answers_[port] = probe
        if serial and (port not in ADB_PORTS or _is_mumu(mumu.adb, serial)):
            if port != first:
                fixed(detail, f'adb port of MuMu device {i}', f'reached on {port} (MuMu said {first})', json.dumps(answers_, default=str)[:1500])
            return serial
    fixed(detail, f'adb port of MuMu device {i}', f'no port answered (tried {tried})', json.dumps(answers_, default=str)[:1500])
    return None

def _reach(mumu, devices: list[dict], detail, launched: set, budget: float | None=None) -> list:
    budget = START_WAIT if budget is None else budget
    started = time.time()
    pending, found = (list(devices), [])
    seen = {id(d): {} for d in devices}
    scanned, relaunched, told, reset = (set(), set(), False, False)
    others = set()
    for m in mumu.all():
        if m['running'] and m['index'] not in {d['mumu'] for d in devices}:
            try:
                others.add(mumu.adb_port(m['index']))
            except Exception:
                pass
    while pending and time.time() - started < budget:
        hang = False
        for d in list(pending):
            i, s = (d['mumu'], seen[id(d)])
            step(f'device {i}: waiting for adb')
            s['running'] = mumu.running(i)
            if not s['running'] and mumu.manager:
                if i in launched and i not in relaunched and (time.time() - started > 60):
                    relaunched.add(i)
                    mumu.start(i)
                    fixed(detail, f'MuMu device {i} still not running after 60 s', 'launched it again', f'info: {str(mumu.info(i))[:800]}')
                continue
            s['port'] = mumu.adb_port(i)
            serial = _connect(mumu, s['port'], s)
            if serial is None and adb_hangs(s):
                hang = True
                continue
            if serial is None and time.time() - started > 15 and (i not in scanned):
                scanned.add(i)
                serial = _scan_ports(mumu, d, s, detail, others)
            if serial is None:
                continue
            step(f'device {i}: waiting for Android to start')
            if not _booted(mumu, serial, s):
                continue
            found.append((d, serial))
            pending.remove(d)
            if i in launched:
                fixed(detail, f'MuMu device {i} was not running', f'launched it, Android up after {time.time() - started:.0f} s')
        if not pending:
            break
        if hang and (not reset):
            reset = True
            if adb_reset(mumu, detail, f'adb does not answer: {json.dumps(seen[id(pending[0])], default=str)[:600]}'):
                scanned.clear()
            continue
        if not told and time.time() - started > 45:
            told = True
            d = pending[0]
            detail('start: device slow', f"after {time.time() - started:.0f} s\nmanager: {mumu.manager}\nadb: {mumu.adb}\nseen: {seen[id(d)]}\ninfo: {str(mumu.info(d['mumu']))[:800]}\nadb devices: {run([mumu.adb, 'devices'], 10)[0][:600]!r}\nfixes: {FIXES}")
        pause(2)
    for d in pending:
        d['_seen'] = seen[id(d)]
        if d['mumu'] in launched:
            fixed(detail, f"MuMu device {d['mumu']} was not running", f'launched it, but Android did not come up in {time.time() - started:.0f} s', f"info: {str(mumu.info(d['mumu']))[:800]}")
    return found

def game_installed(adb: str, serial: str) -> bool:
    return bool(shell(adb, serial, f'pm path {GAME}').strip())

def game_open(adb: str, serial: str) -> bool:
    out = shell(adb, serial, f'pidof {GAME}; echo rc=$?')
    last = (out.strip().splitlines() or [''])[-1].strip()
    return last != 'rc=1'

def _game_elsewhere(mumu, d: dict, devices: list[dict]):
    mine = {x['mumu'] for x in devices}
    for m in mumu.all():
        if m['index'] in mine or not m['running']:
            continue
        step(f"device {m['index']}: does it have Clash Royale?")
        serial = _connect(mumu, mumu.adb_port(m['index']), {}, quick=True)
        if serial and (not taken([serial])) and game_installed(mumu.adb, serial):
            return (m['index'], m['name'], serial)
    return None

def _fix_missing(mumu, devices: list[dict], detail, remember) -> None:
    listed = mumu.all()
    if not listed:
        return
    for d in devices:
        if d['mumu'] in {m['index'] for m in listed}:
            continue
        free = [m for m in listed if m['index'] not in {x['mumu'] for x in devices}]
        pick = None
        for m in free:
            if m['running']:
                serial = _connect(mumu, mumu.adb_port(m['index']), {}, quick=True)
                if serial and (not taken([serial])) and game_installed(mumu.adb, serial):
                    pick = m
                    break
        if pick is None and len(free) == 1:
            pick = free[0]
        old = d['mumu']
        if pick is None:
            fixed(detail, f'MuMu device {old} is not in MuMu', 'no other device to use', str(listed)[:800])
            continue
        d.update(mumu=pick['index'], name=pick['name'])
        remember(d.get('slot'), {'mumu': pick['index'], 'name': pick['name']})
        fixed(detail, f'MuMu device {old} is not in MuMu', f"switched to MuMu device {pick['index']} (saved)", str(listed)[:800])

def _fix_screen(mumu, d: dict, serial: str, detail) -> str | None:
    i = d['mumu']
    size = shell(mumu.adb, serial, 'wm size').strip()[:200]
    if not mumu.can_set_screen:
        fixed(detail, f'screen of MuMu device {i}', 'skipped: no MuMu manager found to set it', size)
        return serial
    if game_open(mumu.adb, serial):
        fixed(detail, f'screen of MuMu device {i}', 'skipped: Clash Royale is open (a battle may be under way)', size)
        return serial
    step(f'device {i}: setting the screen to 900 x 2000 and restarting it')
    MuMu.last_screen_log = ''
    ok = mumu.set_screen(i)
    log = f'before: {size}\n{MuMu.last_screen_log}'
    if not ok:
        fixed(detail, f'screen of MuMu device {i}', 'MuMu did not take it', log)
        return serial
    back = _reach(mumu, [d], detail, set())
    fixed(detail, f'screen of MuMu device {i}', 'set to 900 x 2000, device restarted' if back else 'set, but the device did not come back', log + f"\nafter: {(shell(mumu.adb, back[0][1], 'wm size') if back else '-')}")
    return back[0][1] if back else None

def _prepare(mumu, d: dict, serial: str, devices: list[dict], say, detail, wrong_screen, remember, switched: bool=False):
    name = d['name']
    step(f"device {d['mumu']}: checking it")
    if serial in taken([serial]):
        say(error_line('229', name))
        return None
    if not game_installed(mumu.adb, serial):
        other = None if switched else _game_elsewhere(mumu, d, devices)
        if other:
            index, mname, oserial = other
            old = d['mumu']
            d.update(mumu=index, name=mname)
            remember(d.get('slot'), {'mumu': index, 'name': mname})
            fixed(detail, f'no Clash Royale on MuMu device {old}', f'switched to MuMu device {index} (saved)', f'{name} -> {mname}')
            return _prepare(mumu, d, oserial, devices, say, detail, wrong_screen, remember, switched=True)
        say(error_line('225', name))
        detail('start: 225 game', f"""clash/supercell packages: {shell(mumu.adb, serial, 'pm list packages | grep -i -E "supercell|clash|royale"')[:600]!r}\npackage count: {shell(mumu.adb, serial, 'pm list packages | wc -l').strip()!r}\nmanager: {mumu.manager}\ninfo: {str(mumu.info(d['mumu']))[:600]}\nMuMu's list: {str(mumu.all())[:400]}""")
        return None
    if not port_free(int(d['console'])):
        old = int(d['console'])
        new = free_port(old, {int(x['console']) for x in devices})
        if new is None:
            say(error_line('230', name))
            detail('start: 230 port', f'port {old}: a console of ours answers there: {answers(old)}')
            return None
        d['console'] = new
        remember(d.get('slot'), {'console': new})
        fixed(detail, f'console port {old} in use', f'moved to {new} (saved)', f'a console of ours answers on {old}: {answers(old)}')
    prefix = root_prefix(mumu.adb, serial)
    if prefix is None:
        say(error_line('223', name))
        detail('start: 223 root', f"id: {shell(mumu.adb, serial, 'id')!r}")
        return None
    if screen(mumu.adb, serial) != SCREEN and 'Physical size: 900x2000' in shell(mumu.adb, serial, 'wm size'):
        if game_open(mumu.adb, serial):
            fixed(detail, f"screen override on MuMu device {d['mumu']}", 'skipped: Clash Royale is open', shell(mumu.adb, serial, 'wm size').strip()[:200])
        else:
            shell(mumu.adb, serial, 'wm size reset; wm density reset')
            fixed(detail, f"screen override on MuMu device {d['mumu']}", 'removed', f"wm size now: {shell(mumu.adb, serial, 'wm size')!r}")
    if screen(mumu.adb, serial) != SCREEN:
        fresh = _fix_screen(mumu, d, serial, detail)
        if fresh is None:
            say(error_line('222', name))
            return None
        if fresh != serial or not prefix:
            prefix = root_prefix(mumu.adb, fresh)
            if prefix is None:
                say(error_line('223', name))
                return None
        serial = fresh
    if screen(mumu.adb, serial) != SCREEN:
        say(error_line('224', name))
        if wrong_screen is not None and mumu.can_set_screen:
            wrong_screen.append({'index': d['mumu'], 'name': name})
        detail('start: 224 screen', f"wm size: {shell(mumu.adb, serial, 'wm size')!r}\nwm density: {shell(mumu.adb, serial, 'wm density')!r}\nmanager: {mumu.manager}\nsettings: {mumu_settings(mumu, d['mumu'])}\nfixes: {FIXES}")
        return None
    step(f"device {d['mumu']}: copying the tools")
    if not push_tools(mumu.adb, serial, prefix):
        say(error_line('226', name))
        detail('start: 226 tools', f"ls: {shell(mumu.adb, serial, 'ls -l /data/local/tmp/')[:1500]!r}\nabi: {shell(mumu.adb, serial, 'getprop ro.product.cpu.abi')!r}")
        return None
    shell(mumu.adb, serial, f"{prefix} '{DEVICE_KILL}'" if prefix else DEVICE_KILL)
    return (serial, prefix)

def console_log(port: int) -> Path:
    return ROOT / 'build' / f'console_{port}_errors.txt'

def console_said(port: int, process=None) -> str:
    try:
        text = console_log(port).read_text(encoding='utf-8', errors='replace').strip()[-3000:]
    except OSError as error:
        text = f'(no error file: {type(error).__name__})'
    code = process.poll() if process is not None else None
    return f"exit code: {code}\nconsole's last words:\n{text or '(nothing)'}"

def free_env() -> dict:
    try:
        import local_play
        if local_play.free_status():
            return {name: '25' for name in ('CR_READER_MS', 'CR_QUEUE_MS') if name not in os.environ}
    except Exception:
        pass
    return {}

NOT_OFFICIAL = 155      # (12-01) a console that ends with this code refused to run (not the official build): Error 155,
                        # shown once; never Error 227, never restarted, never retried (155 is not in the hub's RETRYABLE)


def _not_official(process) -> bool:
    try:
        return process is not None and process.poll() == NOT_OFFICIAL
    except Exception:  # noqa: BLE001
        return False


def _spawn(loader, port: int, env: dict):
    env = {**env, **free_env()}
    try:
        console_log(port).parent.mkdir(parents=True, exist_ok=True)
        env = {**env, 'CLASHAI_CONSOLE_LOG': str(console_log(port))}
    except OSError:
        pass
    env = {**env, **ADB_ENV}
    SPAWN_ENV[port] = env
    SPAWNED[port] = loader.spawn('mac012/console.py', [], env)
    return SPAWNED[port]

def _start_mumu(devices: list[dict], loader, say, detail=None, wrong_screen: list | None=None, remember=None) -> dict:
    detail = detail or (lambda where, text: None)
    remember = remember or (lambda slot, changes: None)
    step('looking for MuMu')
    mumu = MuMu()
    if not mumu.installed:
        say(error_line('221'))
        if WIN:
            detail('Error 221: MuMu not found', json.dumps(MUMU_SEEN, indent=1))
        return {}
    _fix_missing(mumu, devices, detail, remember)
    left = []
    for d in devices:
        step(f"device {d['mumu']}: is another console on it?")
        if mumu.running(d['mumu']):
            serials = serials_of(mumu, mumu.adb_port(d['mumu']))
            if taken(serials):
                say(error_line('229', d['name']))
                continue
        left.append(d)
    devices = left
    launched = set()
    for d in devices:
        if mumu.manager and (not mumu.running(d['mumu'])):
            step(f"device {d['mumu']}: launching it")
            say(f"Starting MuMu device {d['mumu']}...")
            mumu.start(d['mumu'])
            launched.add(d['mumu'])
    ready = _reach(mumu, devices, detail, launched)
    for d in devices:
        if any((d is r for r, _ in ready)):
            continue
        seen = d.pop('_seen', {})
        say(error_line('222', d['name'], seen))
        detail('start: 222 no device', f"after {START_WAIT} s\nmanager: {mumu.manager}\nadb: {mumu.adb}\nseen: {seen}\ninfo: {str(mumu.info(d['mumu']))[:800]}\nfixes: {FIXES}")
    prepared = []
    for d, serial in ready:
        got = _prepare(mumu, d, serial, devices, say, detail, wrong_screen, remember)
        if got:
            prepared.append((d, got[0]))
    consoles = {}
    for d, serial in prepared:
        step(f"console {d['console']}: starting")
        env = {'CR_MUMU_SERIAL': serial, 'CR_CONSOLE_PORT': str(d['console']), 'CR_MUMU_ADB': mumu.adb, 'PYTHONIOENCODING': 'utf-8', 'CLASHAI_PLAY_ONLY': '1'}
        consoles[int(d['console'])] = _spawn(loader, int(d['console']), env)
    for d, _ in prepared:
        step(f"console {d['console']}: waiting for it to answer")
        for _ in range(60):
            if answers(d['console']) or consoles[int(d['console'])].poll() is not None:
                break
            pause(1)
        if _not_official(consoles[int(d['console'])]):
            say(error_line('155', d['name']))           # not the official build: shown once, nothing retried
        elif not answers(d['console']):
            say(error_line('227', d['name']))
            detail('start: 227 console', console_said(int(d['console']), consoles[int(d['console'])]))
    if not prepared:
        say(error_line('228'))
        detail('start: 228 none ready', f"devices asked: {[d.get('mumu') for d in devices]}\nMuMu's list: {str(mumu.all())[:800]}\nfixes: {FIXES}")
    return consoles

def check_in(consoles: dict, loader, say, detail, names: dict | None=None) -> None:
    names = names or {}
    for port in list(consoles):
        name = names.get(port) or f'Console {port}'
        if _not_official(consoles[port]):               # Error 155 was shown at the start: no restart, no 237
            continue
        for attempt in (1, 2):
            step(f'console {port}: waiting for its check-in with the server')
            state = None
            for _ in range(int(CHECKIN_WAIT / 2)):
                state = _state(port)
                if checked_in(state) or consoles[port].poll() is not None:
                    break
                pause(2)
            if checked_in(state):
                break
            summary = json.dumps({'answers': state is not None, 'exit': consoles[port].poll(), 'subscription': {k: v for k, v in ((state or {}).get('subscription') or {}).items() if k != 'license'}, 'checkin_error': (state or {}).get('checkin_error'), 'warnings': (state or {}).get('warnings'), 'reader_error': (state or {}).get('reader_error')}, default=str)[:1500]
            if attempt == 2:
                say(error_line('237', name))
                detail('start: 237 no check-in after a restart', summary)
                break
            if (state or {}).get('in_battle'):
                fixed(detail, f'console {port} did not check in', 'not restarted: a battle is under way', summary)
                break
            if port not in SPAWN_ENV:
                detail(f'start: no check-in after {CHECKIN_WAIT} s', summary)
                break
            process = consoles[port]
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
            consoles[port] = _spawn(loader, port, SPAWN_ENV[port])
            up = False
            for _ in range(60):
                if answers(port) or consoles[port].poll() is not None:
                    up = answers(port)
                    break
                pause(1)
            fixed(detail, f'console {port} did not check in ({CHECKIN_WAIT} s)', 'restarted it' if up else 'restarted it, but it did not answer', summary)
            if not up:
                say(error_line('227', name))
                detail('start: 227 console (after a restart)', console_said(port, consoles[port]))
                break
    STEP.update(text='', since=time.time())

def stop(consoles: dict) -> None:
    for process in consoles.values():
        if process.poll() is None:
            process.terminate()
    for process in consoles.values():
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
