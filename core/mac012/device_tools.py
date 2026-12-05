from __future__ import annotations
import io
import subprocess
import threading
import time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
LOADER = '/data/local/tmp/memexec'
SERVED = ('live_sampler_tbi', 'queue_probe', 'turn_clock', 'deck_vector_scan', 'popup_probe', 'ui_dump', 'player_id')
NAMES = {'live_sampler_tbi': 'mumu-live-reader-v2'}
NO_WINDOW = 134217728 if __import__('sys').platform == 'win32' else 0
_blobs: dict[tuple[str, str], bytes] = {}
_arch: dict[str, str] = {}
_lock = threading.Lock()

def active() -> bool:
    return (ROOT / 'play-only').exists()

def device_name(name: str) -> str:
    return NAMES.get(name, name)

def arch(adb, serial: str) -> str:
    if serial not in _arch:

        def ask(command):
            try:
                return subprocess.run([str(adb), '-s', serial, 'shell', command], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout.strip().lower()
            except (OSError, subprocess.SubprocessError):
                return ''
        first = ask('getprop ro.product.cpu.abilist').split(',')[0].strip()
        machine = first or ask('uname -m')
        if 'x86_64' in machine:
            _arch[serial] = 'x86_64'
        elif 'arm64' in machine or 'aarch64' in machine:
            _arch[serial] = 'arm64'
        else:
            raise RuntimeError(f'the device CPU could not be read ({machine!r})')
    return _arch[serial]

def _key(token: str, name: str, cpu: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(hashes.SHA256(), 32, b'clash-ai-tools/1', f'{name}:{cpu}'.encode()).derive(token.encode())
_CHECKIN: dict = {'at': 0.0}
_FREE_TRIED: dict = {}

def blob(name: str, cpu: str) -> bytes:
    import model_server as MS
    with _lock:
        if (name, cpu) in _blobs:
            return _blobs[name, cpu]
    if MS.free_mode():
        if name not in SERVED or cpu not in ('arm64', 'x86_64'):
            raise RuntimeError(f'no such program ({name}, {cpu})')
        spec = (MS.free_mode().get('tools') or {}).get(cpu)
        if not spec:
            raise RuntimeError('this version of Clash AI carries no reader for the free version')
        if _FREE_TRIED.get(cpu) == 'here':
            raise RuntimeError(f'the reader package holds no {name}')
        if time.time() - _FREE_TRIED.get(cpu, 0.0) < 20.0:
            raise RuntimeError('the reader for the free version could not be fetched: trying again in a moment')
        _FREE_TRIED[cpu] = time.time()
        import local_play
        try:
            programs = local_play.tools_for(cpu, spec)
        except Exception as error:
            raise RuntimeError(f'the reader for the free version could not be fetched ({type(error).__name__}): is this computer online?') from None
        with _lock:
            for other, data in programs.items():
                if other in SERVED:
                    _blobs[other, cpu] = data
            _FREE_TRIED[cpu] = 'here'
            if (name, cpu) not in _blobs:
                raise RuntimeError(f'the reader package holds no {name}')
            return _blobs[name, cpu]
    if not MS.HELLO.ok_at:
        if time.time() - _CHECKIN.get('at', 0.0) > 20.0:
            _CHECKIN['at'] = time.time()
            try:
                MS.HELLO.check_now()
            except Exception:
                pass
        if not MS.HELLO.ok_at:
            raise RuntimeError('waiting for the server to accept this console')
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    last = None
    for attempt in (1, 2):
        unknown = False
        for server in MS.SERVERS.order():
            try:
                body, _ = MS._call(server, f'/tool?name={name}&arch={cpu}', None, {}, 20)
            except Exception as error:
                last = error
                unknown = unknown or MS.error_code((getattr(error, 'body', b'') or b'').decode('utf-8', 'replace')) == '107'
                continue
            data = AESGCM(_key(server.get('key', ''), name, cpu)).decrypt(body[:12], body[12:], f'{name}:{cpu}'.encode())
            with _lock:
                _blobs[name, cpu] = data
            return data
        if not unknown or attempt == 2:
            break
        try:
            MS.HELLO.check_now()
        except Exception:
            break
    raise RuntimeError(f'the server did not give {name}: {last}')

def forget() -> None:
    with _lock:
        _blobs.clear()
        _FREE_TRIED.clear()

def _command(adb, serial: str, name: str, args: str, root, env: str='') -> tuple[str, bytes]:
    import base64
    data = blob(name, arch(adb, serial))
    inner = f"base64 -d | {(env + ' ' if env else '')}{LOADER} {device_name(name)} {len(data)} {args}".strip()
    command = "sh -c '" + inner.replace("'", "'\\''") + "'"
    return (root(command) if root else command, base64.b64encode(data))

def _feed(process, data: bytes) -> None:
    try:
        process.stdin.write(data)
        process.stdin.flush()
        process.stdin.close()
    except (OSError, ValueError):
        pass

def popen(adb, serial: str, name: str, args: str, root=None, text: bool=True):
    command, data = _command(adb, serial, name, args, root)
    process = subprocess.Popen([str(adb), '-s', serial, 'shell', command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    threading.Thread(target=_feed, args=(process, data), daemon=True).start()
    if text:
        process.stdout = io.TextIOWrapper(process.stdout, encoding='utf-8', errors='replace', line_buffering=True)
        process.stderr = io.TextIOWrapper(process.stderr, encoding='utf-8', errors='replace')
    return process

def run(adb, serial: str, name: str, args: str, timeout: float=30, root=None, pipe: str='', exec_out: bool=False, env: str='') -> bytes:
    command, data = _command(adb, serial, name, args, root, env)
    done = subprocess.run([str(adb), '-s', serial, 'exec-out' if exec_out else 'shell', command + pipe], input=data, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    return done.stdout
