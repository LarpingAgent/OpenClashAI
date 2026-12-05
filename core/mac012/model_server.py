from __future__ import annotations
import argparse
import io
import json
import socket
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import numpy as np
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REMOTE = '@remote'

def _flatten(state):
    import torch
    if state is None:
        return ('none', [])
    if torch.is_tensor(state):
        return ('tensor', [state.detach().cpu().numpy()])
    if isinstance(state, (tuple, list)):
        return ('tuple', [s.detach().cpu().numpy() for s in state])
    raise TypeError(f'memory of type {type(state).__name__} is not supported')

def _unflatten(kind, arrays, device='cpu'):
    import torch
    if kind == 'none':
        return None
    tensors = [torch.from_numpy(np.ascontiguousarray(a)).to(device) for a in arrays]
    return tensors[0] if kind == 'tensor' else tuple(tensors)

def _npz(arrays: dict) -> bytes:
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()
NPZ_LIMIT = 8 << 20

def _read_npz(data: bytes) -> dict:
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if sum((i.file_size for i in zf.infolist())) > NPZ_LIMIT:
            raise ValueError('request too large when unpacked')
    with np.load(io.BytesIO(data), allow_pickle=False) as z:
        return {k: z[k] for k in z.files}
MEMORY_IDLE = 600.0
_memory: dict[str, tuple[float, str, list]] = {}
_memory_lock = threading.Lock()

def memory_get(key: str) -> tuple[str, list]:
    with _memory_lock:
        now = time.time()
        for k in [k for k, (t, _, _) in _memory.items() if now - t > MEMORY_IDLE]:
            _memory.pop(k)
        _, kind, arrays = _memory.get(key, (0.0, 'none', []))
        return (kind, arrays)

def memory_put(key: str, kind: str, arrays: list) -> None:
    with _memory_lock:
        _memory[key] = (time.time(), kind, arrays)
CUSTOMER_TEMPERATURE = float(os.environ.get('CR_CUSTOMER_TEMPERATURE', '0'))

def customer_temperature(real: str) -> float:
    own = getattr(_request_priority, 'temperature', None) if '_request_priority' in globals() else None
    if own is not None:
        return float(own)
    licenses = getattr(Handler, 'licenses', None) if 'Handler' in globals() else None
    value = licenses.temperature_for(real) if licenses is not None else None
    return CUSTOMER_TEMPERATURE if value is None else value
TEST_SEED = os.environ.get('CR_SERVER_TEST_SEED')

class Served:

    def __init__(self, name: str):
        import policy_adapter as JA
        import policy_v2
        path = JA.checkpoint(f'policy:{name}')
        self.name = name
        if not path.is_file():
            raise SystemExit(f'no checkpoint {path}')
        if not policy_v2.is_v2(path):
            raise SystemExit(f'{name}: only his obs-v2 / token checkpoints are served (policy_v2.PolicyV2Runner)')
        self.J = policy_v2.mods()
        self.model, self.vocab, saved = self.J.policy.load(str(path), 'cpu')
        self.config, self.update = (saved.get('config') or {}, saved.get('version') or saved.get('update'))
        copies = max(1, int(os.environ.get('CR_MODEL_COPIES') or (os.cpu_count() or 1)))
        self.gpu = None
        gpu_workers = int(os.environ.get('CR_GPU_WORKERS') or 0)
        for item in (os.environ.get('CR_GPU_WORKERS_FOR') or '').split(','):
            if item.partition('=')[0].strip() == name and item.partition('=')[2].strip().isdigit():
                gpu_workers = int(item.partition('=')[2])
        if gpu_workers > 0:
            self.gpu, copies = (GpuPool(name, path, gpu_workers), 1)
        self.copies = [(self.model, threading.Lock())] + [(self.J.policy.load(str(path), 'cpu')[0], threading.Lock()) for _ in range(copies - 1)]
        self.turn = 0

    def timing(self, name: str) -> dict:
        return {'model': name, 'target_delay': int(self.J.C.DEPLOY_DELAY), 'first_decision_tick': int(self.J.play.FIRST_DECISION), 'decision_ticks': 5}

    def info(self, name: str, full: bool=False) -> dict:
        config = self.config if full else {k: self.config[k] for k in ('arch', 'inputs') if k in self.config}
        return {'model': name, 'vocab': [int(i) for i in self.vocab.index], 'config': config, 'update': self.update if full else None}

    def act(self, arrays: dict, params: dict, raw: bool=False) -> tuple[dict, dict]:
        if not raw:
            params = {**params, 'customer_temperature': customer_temperature(self.name)}
        if self.gpu is not None:
            return self.gpu.act(arrays, params, raw)
        model, lock = next(((m, l) for m, l in self.copies if l.acquire(blocking=False)), (None, None))
        if model is None:
            self.turn = (self.turn + 1) % len(self.copies)
            model, lock = self.copies[self.turn]
            lock.acquire()
        try:
            return act_on(self.J, model, 'cpu', arrays, params, raw)
        finally:
            lock.release()

def act_on(J, model, device: str, arrays: dict, params: dict, raw: bool=False) -> tuple[dict, dict]:
    import torch
    inputs = {k[3:]: v for k, v in arrays.items() if k.startswith('in.')}
    state_arrays = [arrays[f'state.{i}'] for i in range(int(params.get('state_n', 0)))]
    if TEST_SEED:
        import zlib
        digest = 0
        for k in sorted(inputs):
            digest = zlib.crc32(np.ascontiguousarray(inputs[k]).tobytes(), digest)
        torch.manual_seed(int(TEST_SEED) + digest)
    if raw:
        model.temperature = float(params.get('temperature', 1.0))
        model.overlap = bool(params.get('overlap', True))
        if params.get('seed') is not None:
            torch.manual_seed(int(params['seed']))
    else:
        model.temperature, model.overlap = (float(params.get('customer_temperature', CUSTOMER_TEMPERATURE)), True)
    agent = J.policy.Agent(model, int(params['owner']), device)
    agent.lstm = _unflatten(params.get('state_kind', 'none'), state_arrays, device)
    action = agent.act(inputs, live_playable=params.get('live_playable'), live_abilities=params.get('live_abilities'))
    kind, out_state = _flatten(agent.lstm)
    result = {'action': [a.item() if hasattr(a, 'item') else a for a in action], 'state_kind': kind, 'state_n': len(out_state)}
    if raw:
        result.update(value=agent.value, p_what=agent.p_what)
    return (result, {f'state.{i}': a for i, a in enumerate(out_state)})
PRIORITY = {n.strip() for n in os.environ.get('CR_PRIORITY', '').split(',') if n.strip()}
_request_priority = threading.local()

def priority_now() -> bool:
    return bool(getattr(_request_priority, 'on', False))

class GpuPool:

    def __init__(self, name: str, path: Path, workers: int):
        import subprocess
        self.name, self.path, self._subprocess = (name, path, subprocess)
        reserved = min(int(os.environ.get('CR_PRIORITY_WORKERS') or 0), workers - 1) if PRIORITY else 0
        self.workers = [[None, threading.Lock()] for _ in range(workers)]
        self.reserved, self.shared = (self.workers[:reserved], self.workers[reserved:])
        self.turn = 0
        for w in self.workers:
            w[0] = self._start()

    def _start(self):
        process = self._subprocess.Popen([sys.executable, str(HERE / 'gpu_worker.py'), str(self.path)], stdin=self._subprocess.PIPE, stdout=self._subprocess.PIPE)
        ready = self._read(process)
        if not (isinstance(ready, dict) and ready.get('ok')):
            raise SystemExit(f'{self.name}: a GPU worker did not start ({ready!r})')
        return process

    @staticmethod
    def _read(process):
        import pickle
        head = process.stdout.read(8)
        if len(head) < 8:
            raise RuntimeError('the GPU worker closed')
        return pickle.loads(process.stdout.read(int.from_bytes(head, 'little')))

    def act(self, arrays: dict, params: dict, raw: bool) -> tuple[dict, dict]:
        import pickle
        mine = self.reserved + self.shared if priority_now() else self.shared
        w = next((w for w in mine if w[1].acquire(blocking=False)), None)
        if w is None:
            self.turn = (self.turn + 1) % len(mine)
            w = mine[self.turn]
            w[1].acquire()
        try:
            for attempt in (0, 1):
                try:
                    if w[0] is None or w[0].poll() is not None:
                        w[0] = self._start()
                    data = pickle.dumps((arrays, params, raw), protocol=5)
                    w[0].stdin.write(len(data).to_bytes(8, 'little') + data)
                    w[0].stdin.flush()
                    reply = self._read(w[0])
                    if isinstance(reply, dict) and 'error' in reply:
                        raise ValueError(reply['error'])
                    return reply
                except (OSError, RuntimeError, EOFError) as error:
                    w[0] = None
                    if attempt:
                        raise RuntimeError(f'GPU worker: {error}') from None
        finally:
            w[1].release()
        raise RuntimeError('GPU worker: no answer')

class FlatServed:
    flat = True
    target_delay, first_decision_tick, decision_ticks = (22, 90, 5)

    def __init__(self, name: str):
        import subprocess
        import policy_adapter as JA
        self.name, self.path = (name, JA.checkpoint(f'policy:{name}'))
        if not self.path.is_file():
            raise SystemExit(f'no checkpoint {self.path}')
        self._subprocess = subprocess
        self.workers = [[None, threading.Lock()] for _ in range(max(1, int(os.environ.get('CR_FLAT_WORKERS') or 1)))]
        for w in self.workers:
            w[0] = self._start()

    def _start(self):
        env = {**os.environ, 'PYTHONUNBUFFERED': '1'}
        process = self._subprocess.Popen([sys.executable, str(HERE / 'flat_worker.py'), self.name, str(self.path)], stdin=self._subprocess.PIPE, stdout=self._subprocess.PIPE, text=True, bufsize=1, env=env)
        ready = json.loads(process.stdout.readline() or '{}')
        if not ready.get('ok'):
            raise SystemExit(f'{self.name}: the flat worker did not start')
        return process

    def call(self, request: dict) -> dict:
        import zlib
        pool = self.workers[1:] if PRIORITY and len(self.workers) > 1 else self.workers
        w = self.workers[0] if PRIORITY and len(self.workers) > 1 and priority_now() else pool[zlib.crc32(str(request.get('key', '')).encode()) % len(pool)]
        with w[1]:
            for attempt in (0, 1):
                try:
                    if w[0] is None or w[0].poll() is not None:
                        w[0] = self._start()
                    w[0].stdin.write(json.dumps(request) + '\n')
                    w[0].stdin.flush()
                    reply = json.loads(w[0].stdout.readline() or '{}')
                    if not reply:
                        raise RuntimeError('the flat worker closed')
                    if not reply.get('ok'):
                        raise RuntimeError(reply.get('error') or 'flat worker error')
                    return reply
                except (OSError, ValueError, BrokenPipeError) as error:
                    w[0] = None
                    if attempt:
                        raise RuntimeError(f'flat worker: {error}') from None
        return {}

    def timing(self, name: str) -> dict:
        return {'model': name, 'target_delay': self.target_delay, 'first_decision_tick': self.first_decision_tick, 'decision_ticks': self.decision_ticks}

    def info(self, name: str, full: bool=False) -> dict:
        return {'model': name, 'kind': 'flat', **self.timing(name)}

    def act(self, arrays: dict, params: dict, raw: bool=False):
        raise RuntimeError('a flat model is served through /play only')

def served_model(name: str):
    import policy_adapter as JA
    import policy_v2
    path = JA.checkpoint(f'policy:{name}')
    if path.is_file() and (not policy_v2.is_v2(path)):
        import policy_flat
        if policy_flat.is_flat(path):
            return FlatServed(name)
    return Served(name)
VERSION = '2026.11.12'
INSTALL_SH = '#!/bin/bash\nset -e\nCODE="${1:-}"\n[ -z "$CODE" ] && read -r -p "Activation code: " CODE < /dev/tty\n[ -z "$CODE" ] && { echo "No activation code given."; exit 1; }\nSERVER="${CLASHAI_SERVER:?}"\nPIN="${CLASHAI_PIN:?}"\nDIR="$HOME/Clash AI"\nTMP="$(mktemp -d)"\ntrap \'rm -rf "$TMP"\' EXIT\necho "Downloading Clash AI..."\numask 077\nprintf \'X-Code: %s\\n\' "$CODE" > "$TMP/code"          # the code from a file, never in a process list\ncurl -fsSk --pinnedpubkey "$PIN" -H @"$TMP/code" -H "X-Platform: mac" "$SERVER/download" -o "$TMP/app.tar.gz" ||\n  { echo "Download refused: check the activation code (or try again in a minute)."; exit 1; }\nmkdir -p "$DIR"\ntar xzf "$TMP/app.tar.gz" -C "$DIR"\ncd "$DIR"\n[ -f devices.json ] || cp devices.default.json devices.json\nCLASHAI_CODE="$CODE" bash install.command\nopen "$DIR/Clash AI.app"\n'

def capture_account(frame, side) -> str | None:
    try:
        player = next((p for p in frame.get('players') or () if int(p.get('side', -1)) == int(side)))
        hi, lo = (int(x) for x in player.get('account') or ())
    except (StopIteration, TypeError, ValueError, AttributeError):
        return None
    return f'{hi}:{lo}' if lo > 0 else None

def _model_name(asked: str) -> str:
    asked = asked.removesuffix(REMOTE)
    return asked.split(':', 1)[1] if ':' in asked else asked

class Handler(BaseHTTPRequestHandler):
    timeout = 30
    protocol_version = 'HTTP/1.1'
    served: dict[str, Served] = {}
    licenses = None
    updates: Path | None = None

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, kind='application/json', headers=None):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, value) -> None:
        self._send(code, json.dumps(value).encode())

    def _body(self, limit: int=16 << 20) -> bytes:
        body = getattr(self, '_read', b'')
        if len(body) > limit:
            raise ValueError(f'request of {len(body)} bytes')
        return body

    def _model(self, query, record: dict | None=None):
        name = _model_name((query.get('model') or [''])[0])
        real = self.licenses.resolve(name, admin=bool(record and record.get('raw')))
        return (name, self.served.get(real) if real else None)
    DOWNLOADS: dict = {}
    DOWNLOAD_LIMIT = 10

    def _download_ok(self) -> bool:
        now, address = (time.time(), self.client_address[0])
        times = [t for t in Handler.DOWNLOADS.get(address, ()) if now - t < 3600]
        Handler.DOWNLOADS[address] = times + [now]
        if len(Handler.DOWNLOADS) > 10000:
            Handler.DOWNLOADS.clear()
        return len(times) < self.DOWNLOAD_LIMIT

    def _send_file(self, path: Path, info: dict, kind: str='application/gzip') -> None:
        size = path.stat().st_size
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(size))
        self.send_header('X-Manifest', info.get('manifest', ''))
        self.send_header('X-Signature', info.get('signature', ''))
        self.end_headers()
        with open(path, 'rb') as handle:
            while True:
                chunk = handle.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _refuse(self, status: int, why: str) -> None:
        code, _, text = why.partition(': ')
        if code != '101' or urlparse(self.path).path in ('/core', '/status'):
            print(f"refused {urlparse(self.path).path} {why[:160]} ({self._platform()}, device {(self.headers.get('X-Device') or '-')[:8]}) {urlparse(self.path).query[:60]}", flush=True)
        self._json(status, {'code': code if code.isdigit() else '199'})

    def _fail(self, status: int, code: str) -> None:
        path = urlparse(self.path).path
        if path in ('/play', '/link', '/tool', '/hello', '/core', '/info', '/models'):
            print(f"failed {path} {status} code {code} ({self._platform()}, device {(self.headers.get('X-Device') or '-')[:8]}) {urlparse(self.path).query[:80]}", flush=True)
        self._json(status, {'code': code})

    def _platform(self) -> str:
        asked = self.headers.get('X-Platform') or (parse_qs(urlparse(self.path).query).get('platform') or ['mac'])[0]
        return asked if asked in PLATFORMS else 'mac'

    def _private_dir(self, record: dict | None) -> Path | None:
        if not self.updates or not record or record.get('raw') or (not record.get('name')):
            return None
        import hashlib
        folder = self.updates / 'private' / hashlib.sha256(str(record['name']).encode()).hexdigest()[:32]
        return folder if folder.is_dir() else None

    def _fixes(self, record: dict | None) -> list:
        if not self.updates or not record or (not record.get('name')):
            return []
        import hashlib
        folder = self.updates.parent / 'fixes' / hashlib.sha256(str(record['name']).encode()).hexdigest()[:32]
        out = []
        try:
            files = sorted(folder.glob('*.json'))[:5]
        except OSError:
            return []
        for path in files:
            try:
                fix = json.loads(path.read_text())
                path.rename(path.with_suffix('.sent'))
            except (OSError, ValueError):
                continue
            if isinstance(fix, dict) and fix.get('op'):
                out.append({k: fix.get(k) for k in ('id', 'op', 'args')})
        return out

    def _latest_file(self, platform: str | None=None, record: dict | None=None) -> Path | None:
        platform = platform or self._platform()
        name = 'latest.json' if platform == 'mac' else f'latest-{platform}.json'
        private = self._private_dir(record)
        if private is not None and (private / name).exists():
            return private / name
        return self.updates / name if self.updates else None

    def _latest(self, record: dict | None=None) -> dict:
        latest = self._latest_file(record=record)
        try:
            info = json.loads(latest.read_text()) if latest else {}
        except (OSError, ValueError):
            return {}
        if info.get('manifest'):
            import base64
            try:
                info.update(json.loads(base64.b64decode(info['manifest'])))
            except ValueError:
                pass
        return info

    def _allowed(self, account: str | None=None, model: str | None=None, console: str | None=None, count: bool=True, close: bool=False) -> dict | None:
        if self.licenses.blocked(self.client_address[0]):
            self.close_connection = True
            self._json(429, {'code': '120'})
            return None
        path = urlparse(self.path).path
        updating = path in ('/update', '/core', '/report')
        record, code, why = self.licenses.check(self.headers.get('X-Key'), count=count, account=account, model=model, console=console, address=self.client_address[0], device_uuid=self.headers.get('X-Device'))
        if record is not None and (not record.get('raw')) and (not updating):
            info = self._latest(record)
            latest = info.get('version')
            mine = self.headers.get('X-Version') or '0'
            if latest and _version_tuple(mine) < _version_tuple(latest) and info.get('required') and (not self.licenses.in_battle(record, self.headers.get('X-Console'))) and (not (record.get('name') in PRIORITY or record.get('priority'))):
                record, code, why = (None, 403, f'116: Clash AI {latest} is required (this is {mine})')
        if record is None:
            if close:
                self.close_connection = True
            self._refuse(code, why)
        return record

    def do_GET(self):
        route = urlparse(self.path)
        if route.path == '/ping':
            return self._send(200, b'{"ok": true}')
        if route.path == '/runtime':
            return self._runtime(parse_qs(route.query))
        if route.path in ('/install.sh', '/download'):
            return self._fail(410, '125')
        record = self._allowed()
        if not record:
            return
        if route.path == '/tool':
            return self._tool(record, parse_qs(route.query))
        if route.path == '/core':
            return self._core(record)
        if route.path == '/status':
            reply = self.licenses.status(record['name']) if not record.get('raw') else {'license': record['name']}
            latest = self._latest(record).get('version')
            if latest and _version_tuple(self.headers.get('X-Version') or '0') < _version_tuple(latest):
                reply['update_available'] = latest
            maintenance = self.licenses.maintenance()
            if maintenance:
                reply['maintenance'] = maintenance
            fixes = self._fixes(record)
            if fixes:
                reply['fixes'] = fixes
            return self._json(200, reply)
        if route.path == '/models':
            return self._json(200, self.licenses.visible_models(record.get('models')))
        if route.path == '/info':
            name, model = self._model(parse_qs(route.query), record)
            if model is not None and record.get('models') is not None and (name not in record['models']):
                model = None
            if model is None:
                return self._fail(404, '111') if not record.get('raw') else self._json(404, {'error': f'model {name} not served'})
            if not record.get('raw'):
                return self._json(200, model.timing(name))
            return self._json(200, model.info(name, full=True))
        if route.path == '/update':
            latest = self._latest_file(record=record)
            if latest is None or not latest.exists():
                return self._fail(404, '125')
            info = json.loads(latest.read_text())
            return self._json(200, {k: info.get(k) for k in ('version', 'notes', 'published', 'platform')})
        self._fail(404, '199')

    def do_POST(self):
        route = urlparse(self.path)
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = -1
        limit = 400 << 20 if route.path in ('/admin/update', '/admin/runtime') else 16 << 20
        if size < 0 or size > limit:
            self.close_connection = True
            return self._fail(413, '199')
        name = _model_name((parse_qs(route.query).get('model') or [''])[0])
        record = None
        if route.path != '/activate':
            if route.path in ('/act', '/play'):
                record = self._allowed(account=self.headers.get('X-Account'), model=name, console=self.headers.get('X-Console'), close=True)
            elif route.path == '/hello':
                record = self._allowed(account=self.headers.get('X-Account') or None, count=False, close=True)
            else:
                record = self._allowed(close=True)
            if not record:
                return
        self._read = self.rfile.read(size) if size else b''
        if route.path == '/activate':
            try:
                request = json.loads(self._body(4096))
                reply, code, why = self.licenses.activate(str(request['code']), str(request['device_id']), str(request.get('device_name', '')), self.client_address[0])
            except Exception as error:
                return self._fail(400, '199')
            return self._json(code, reply) if reply else self._refuse(code, why)
        if route.path == '/hello':
            try:
                report = json.loads(self._body(65536) or b'{}')
            except ValueError:
                report = {}
            builds = self._latest(record).get('game_builds')
            game = report.get('game_build')
            if not record.get('raw') and builds and (game is not None) and (int(game) not in builds):
                if int(game) < max((int(b) for b in builds)):
                    return self._refuse(403, f'146: Clash Royale is out of date (build {game}): update the game')
                self.licenses.unsupported_game(int(game), record)
                return self._refuse(403, f'117: Clash Royale was updated (build {game}); Clash AI is catching up')
            return self._json(200, self.licenses.hello(record, report, self.client_address[0]))
        if route.path == '/admin/update':
            if not record.get('admin') or self.updates is None:
                return self._json(403, {'error': 'admin only (and the server needs --licenses)'})
            try:
                return self._json(200, self._publish(parse_qs(route.query)))
            except Exception as error:
                return self._json(400, {'error': f'{type(error).__name__}: {error}'})
        if route.path == '/admin/runtime':
            if not record.get('admin') or self.updates is None:
                return self._json(403, {'error': 'admin only (and the server needs --licenses)'})
            try:
                return self._json(200, self._store_runtime(parse_qs(route.query)))
            except Exception as error:
                return self._json(400, {'error': f'{type(error).__name__}: {error}'})
        if route.path == '/admin':
            if not record.get('admin'):
                return self._json(403, {'error': 'admin only'})
            try:
                published = {}
                for platform in PLATFORMS:
                    latest = self._latest_file(platform)
                    published[platform] = json.loads(latest.read_text()) if latest and latest.exists() else None
                reply, code = self.licenses.admin(json.loads(self._body(65536)), {'models': sorted(self.served), 'version': VERSION, 'pin': PIN, 'update': published['mac'], 'updates': published})
            except Exception as error:
                reply, code = ({'error': f'{type(error).__name__}: {error}'}, 400)
            return self._json(code, reply)
        if route.path == '/report':
            return self._report(record)
        if route.path == '/play':
            return self._play(record, route)
        if route.path == '/link':
            return self._link(record)
        if route.path == '/redeem':
            if record.get('raw'):
                return self._fail(400, '199')
            try:
                code = str(json.loads(self._body(4096)).get('code') or '')
            except (ValueError, AttributeError):
                return self._fail(400, '199')
            reply, status, why = self.licenses.redeem(record['name'], code, self.headers.get('X-Device'))
            return self._json(status, reply) if reply else self._refuse(status, why)
        if route.path != '/act':
            return self._fail(404, '199')
        if not record.get('raw'):
            return self._refuse(403, '116: this Clash AI is out of date: an update is required')
        name, model = self._model(parse_qs(route.query), record)
        if model is None:
            return self._json(404, {'error': f'model {name} not served'})
        try:
            arrays = _read_npz(self._body())
            params = json.loads(self.headers.get('X-Params') or '{}')
            customer = not record.get('raw')
            if customer and params.get('new_battle'):
                self.licenses.count_game(record, self.headers.get('X-Account'))
            if customer:
                key = f"{record['device']}:{self.headers.get('X-Console') or ''}:{name}"
                kind, memory = ('none', []) if params.get('new_battle') else memory_get(key)
                arrays = {k: v for k, v in arrays.items() if k.startswith('in.')}
                arrays.update({f'state.{i}': a for i, a in enumerate(memory)})
                params.update(state_kind=kind, state_n=len(memory))
            result, state = model.act(arrays, params, raw=bool(record.get('raw')))
            if customer:
                memory_put(key, result['state_kind'], [state[f'state.{i}'] for i in range(result['state_n'])])
                result, state = ({'action': result['action']}, {})
        except Exception as error:
            print(f'act failed: {type(error).__name__}: {error}', flush=True)
            return self._json(500, {'error': f'{type(error).__name__}: {error}'})
        console = self.headers.get('X-Console')
        if console and (not record.get('raw')):
            result['commands'] = self.licenses.take_commands(console)
        self._send(200, _npz(state), 'application/octet-stream', {'X-Result': json.dumps(result)})
    TOOLS: dict = {}
    PRIVATE_TOOLS: dict = {}

    def _tool(self, record: dict, query) -> None:
        name, cpu = ((query.get('name') or [''])[0], (query.get('arch') or [''])[0])
        program = self.TOOLS.get((cpu, name))
        private = self._private_dir(record)
        if private is not None and name.replace('_', '').isalnum() and (cpu in ('arm64', 'x86_64')):
            own = private / 'device-tools' / cpu / name
            if own.is_file():
                if str(own) not in Handler.PRIVATE_TOOLS:
                    Handler.PRIVATE_TOOLS[str(own)] = own.read_bytes()
                program = Handler.PRIVATE_TOOLS[str(own)]
        if program is None:
            return self._fail(404, '199')
        if not self.licenses.handshake_ok(record):
            return self._refuse(403, '107: the console has not checked in yet')
        import os as _os
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        key = HKDF(hashes.SHA256(), 32, b'clash-ai-tools/1', f'{name}:{cpu}'.encode()).derive((self.headers.get('X-Key') or '').encode())
        nonce = _os.urandom(12)
        self._send(200, nonce + AESGCM(key).encrypt(nonce, program, f'{name}:{cpu}'.encode()), 'application/octet-stream')
    CORES: dict = {}
    CORE_FETCHES: dict = {}
    CORE_LIMIT = 30

    def _core(self, record: dict) -> None:
        if record.get('raw'):
            return self._fail(403, '199')
        latest = self._latest_file(record=record)
        if latest is None or not latest.exists():
            return self._fail(404, '125')
        now, who = (time.time(), f"{record.get('name')}:{self.headers.get('X-Device', '')}")
        times = [t for t in Handler.CORE_FETCHES.get(who, ()) if now - t < 3600]
        if len(times) >= self.CORE_LIMIT:
            return self._fail(429, '124')
        Handler.CORE_FETCHES[who] = times + [now]
        if len(Handler.CORE_FETCHES) > 10000:
            Handler.CORE_FETCHES.clear()
        import base64
        info = json.loads(latest.read_text())
        path = latest.parent / info['file']
        archive = self.CORES.get(str(path))
        if archive is None:
            archive = path.read_bytes()
            Handler.CORES = {k: v for k, v in Handler.CORES.items() if k != str(path)}
            if len(Handler.CORES) > 4:
                Handler.CORES = {}
            Handler.CORES[str(path)] = archive
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        manifest = base64.b64decode(info['manifest'])
        key = HKDF(hashes.SHA256(), 32, b'clash-ai-core/1', manifest).derive((self.headers.get('X-Key') or '').encode())
        nonce = os.urandom(12)
        print(f"core: {record.get('name')} ({self._platform()} {info['version']})", flush=True)
        self._send(200, nonce + AESGCM(key).encrypt(nonce, archive, manifest), 'application/octet-stream', {'X-Manifest': info['manifest'], 'X-Signature': info['signature']})
    RUNTIME_PARTS = ('python', 'libs')

    def _runtime(self, query) -> None:
        platform, part = ((query.get('platform') or [''])[0], (query.get('part') or [''])[0])
        if platform not in PLATFORMS or part not in self.RUNTIME_PARTS or self.updates is None:
            return self._fail(404, '199')
        path = self.updates / 'runtime' / f'{platform}-{part}.zip'
        if not path.exists():
            return self._fail(404, '125')
        if not self._download_ok():
            return self._fail(429, '124')
        self._send_file(path, {}, 'application/zip')

    def _store_runtime(self, query) -> dict:
        import hashlib
        platform, part = ((query.get('platform') or [''])[0], (query.get('part') or [''])[0])
        if platform not in PLATFORMS or part not in self.RUNTIME_PARTS:
            raise ValueError('platform mac|win and part python|libs')
        data = self._body(400 << 20)
        folder = self.updates / 'runtime'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{platform}-{part}.zip').write_bytes(data)
        print(f'runtime {platform} {part} stored ({len(data) / 1000000.0:.1f} MB)', flush=True)
        return {'platform': platform, 'part': part, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    REPORTS: dict = {}

    def _report(self, record: dict) -> None:
        now, name = (time.time(), str(record.get('name')))
        times = [t for t in Handler.REPORTS.get(name, ()) if now - t < 3600]
        if len(times) >= 20:
            return self._fail(429, '119')
        Handler.REPORTS[name] = times + [now]
        try:
            report = json.loads(self._body(16384) or b'{}')
        except ValueError:
            report = {}
        text = str(report.get('error', ''))[-6000:].replace('\n', '\n    ')
        print(f"report: {name} ({self._platform()} {str(report.get('version', ''))[:20]}) {str(report.get('where', ''))[:80]}\n    {text}", flush=True)
        self._json(200, {'ok': True})

    def _link(self, record: dict) -> None:
        import play_server
        try:
            request = play_server.read_body(self._body())
            frame, side = (request.get('frame'), int(request.get('side')))
        except Exception:
            return self._fail(400, '199')
        mine, theirs = (capture_account(frame, side), capture_account(frame, 1 - side))
        if not isinstance(frame, dict) or not frame.get('battle_active') or mine is None:
            return self._refuse(403, '107: no battle with a player in the capture')
        if theirs is not None:
            return self._refuse(403, '108: a player is linked only in a Training Camp battle')
        why = self.licenses.link(record, mine) if not record.get('raw') else ''
        if why:
            print(f"link refused ({record.get('name')}): {why}", flush=True)
            return self._refuse(403, why)
        self._json(200, {'linked': True})

    def _play(self, record: dict, route) -> None:
        import play_server
        name, model = self._model(parse_qs(route.query), record)
        if model is None:
            return self._fail(404, '111')
        console = self.headers.get('X-Console') or ''
        key = f"{record.get('device', 'admin')}:{console}:{name}"
        try:
            request = play_server.read_body(self._body())
            if request.get('op') == 'decide' and (not record.get('raw')):
                mine = capture_account(request.get('frame'), request.get('side'))
                if mine is None:
                    return self._refuse(403, '107: the player is not in the capture')
                why = self.licenses.capture_check(record, mine)
                if why:
                    print(f"capture refused ({record.get('name')}): {why}", flush=True)
                    return self._refuse(403, why)
            if request.get('op') == 'start' and (not record.get('raw')):
                if self.licenses.maintenance():
                    return self._refuse(503, '147: Clash AI maintenance: back in a few minutes')
                self.licenses.count_game(record, self.headers.get('X-Account'))
            _request_priority.on = record.get('name') in PRIORITY or bool(record.get('priority'))
            _request_priority.temperature = record.get('temperature')
            try:
                result = play_server.handle(request, key, model, name, record.get('fast_reaction', True) is not False)
            finally:
                _request_priority.on, _request_priority.temperature = (False, None)
        except Exception as error:
            print(f"play failed ({record.get('name')}): {type(error).__name__}: {error}", flush=True)
            return self._fail(500, '199')
        if console and request.get('op') == 'decide':
            try:
                last = float(self.headers.get('X-Last-Ms') or 'nan')
            except ValueError:
                last = None
            self.licenses.note_speed(console, result.pop('ms', None), last if last == last else None)
        else:
            result.pop('ms', None)
        if console and (not record.get('raw')):
            result['commands'] = self.licenses.take_commands(console)
        self._json(200, result)

    def _publish(self, query) -> dict:
        import base64
        import hashlib
        import re
        manifest_b64, signature = (self.headers.get('X-Manifest', ''), self.headers.get('X-Signature', ''))
        manifest = json.loads(base64.b64decode(manifest_b64))
        version = str(manifest.get('version', ''))
        if not re.fullmatch('\\d{4}\\.\\d{2}\\.\\d{2}\\.\\d{1,4}', version) or not signature:
            raise ValueError('a signed manifest with version YYYY.MM.DD.N is needed')
        platform = manifest.get('platform', 'mac')
        if platform not in PLATFORMS:
            raise ValueError(f'unknown platform {platform!r}')
        data = self._body(400 << 20)
        if len(data) != manifest.get('size') or hashlib.sha256(data).hexdigest() != manifest.get('sha256'):
            raise ValueError('the archive does not match its manifest')
        self.updates.mkdir(parents=True, exist_ok=True)
        name = f'clash-ai-{version}.tar.gz' if platform == 'mac' else f'clash-ai-{platform}-{version}.tar.gz'
        (self.updates / name).write_bytes(data)
        mine = [p for p in self.updates.glob('clash-ai-*.tar.gz') if (p.name.startswith(f'clash-ai-{platform}-') if platform != 'mac' else not any((p.name.startswith(f'clash-ai-{o}-') for o in PLATFORMS if o != 'mac')))]
        for old in sorted(mine, key=lambda p: p.stat().st_mtime)[:-3]:
            old.unlink()
        info = {'version': version, 'file': name, 'size': len(data), 'sha256': manifest['sha256'], 'manifest': manifest_b64, 'signature': signature, 'notes': (query.get('notes') or [''])[0][:500], 'published': time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}
        info['platform'] = platform
        info['required'] = (query.get('required') or ['0'])[0] == '1'
        self._latest_file(platform).write_text(json.dumps(info))
        print(f'update {platform} {version} published ({len(data) / 1000000.0:.1f} MB)', flush=True)
        return info
KINDS = {'140': 'device', '141': 'warning', '142': 'ended', '143': 'device', '144': 'account', '145': 'code', '101': 'key', '102': 'device', '103': 'device', '104': 'device', '105': 'account', '106': 'bind', '107': 'wait', '108': 'link', '109': 'subscription', '110': 'ended', '111': 'subscription', '112': 'subscription', '113': 'subscription', '114': 'subscription', '115': 'subscription', '116': 'update', '117': 'game', '146': 'game', '118': 'busy', '119': 'busy', '120': 'blocked', '121': 'code', '122': 'busy', '123': 'subscription', '124': 'busy', '125': 'busy', '147': 'code', '148': 'code', '149': 'code', '199': 'error'}
SOFT = ('bind', 'wait', 'link', 'busy', 'error')
SOFT_CODES = ('115',)

def error_code(text: str) -> str:
    try:
        return str(json.loads(text[text.index('{'):]).get('code') or '')
    except (ValueError, AttributeError):
        return ''
PLATFORMS = ('mac', 'win')
PLATFORM = 'win' if sys.platform == 'win32' else 'mac'
PIN = ''

def key_pin(cert: Path) -> str:
    import base64
    import hashlib
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    key = x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return 'sha256//' + base64.b64encode(hashlib.sha256(der).digest()).decode()

def tls_context(folder: Path):
    import ssl
    import subprocess
    folder.mkdir(parents=True, exist_ok=True)
    cert, key = (folder / 'cert.pem', folder / 'key.pem')
    if not cert.exists() or not key.exists():
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-days', '3650', '-subj', '/CN=clash-ai-server', '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
        key.chmod(384)
        print(f'made the server certificate {cert} (give this file to the consoles)', flush=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert), str(key))
    return context

def _proxy_header(sock) -> tuple[str, int] | None:
    line = b''
    while not line.endswith(b'\r\n') and len(line) < 108:
        byte = sock.recv(1)
        if not byte:
            return None
        line += byte
    parts = line.decode('ascii', 'replace').split()
    if len(parts) >= 6 and parts[0] == 'PROXY':
        try:
            return (parts[2], int(parts[4]))
        except ValueError:
            return None
    return None

class TLSServer(ThreadingHTTPServer):
    daemon_threads = True
    HANDSHAKE_S, REQUEST_S = (10.0, 30.0)

    def __init__(self, address, handler, context):
        super().__init__(address, handler)
        self.context = context

    def finish_request(self, request, client_address):
        conn = request
        try:
            request.settimeout(self.HANDSHAKE_S)
            if os.environ.get('CR_BEHIND_FRONT_DOOR') and client_address[0] == '127.0.0.1':
                client_address = _proxy_header(request) or client_address
            if self.context is not None:
                conn = self.context.wrap_socket(request, server_side=True)
            conn.settimeout(self.REQUEST_S)
            self.RequestHandlerClass(conn, client_address, self)
        except OSError:
            pass
        finally:
            if conn is not request:
                try:
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass

def serve(host: str, port: int, models: list[str], admin_key: str, licenses: Path | None=None, rate: float=20, tls: Path | None=None, names: Path | None=None) -> None:
    import torch
    torch.set_num_threads(1)
    from license_server import Licenses
    Handler.licenses = Licenses(licenses, admin_key, rate)
    tools = HERE.parent / 'device-tools'
    if tools.is_dir():
        Handler.TOOLS = {(cpu.name, f.name): f.read_bytes() for cpu in tools.iterdir() if cpu.is_dir() for f in cpu.iterdir() if f.is_file()}
        print(f"{len(Handler.TOOLS)} device tools ({', '.join(sorted({c for c, _ in Handler.TOOLS}))})", flush=True)
    Handler.updates = licenses.parent / 'updates' if licenses else None
    for name in models:
        started = time.time()
        Handler.served[name] = served_model(name)
        print(f'serving {name} (loaded in {time.time() - started:.1f} s)', flush=True)
    Handler.licenses.served = list(Handler.served)
    if names and names.exists():
        Handler.licenses.default_names = json.loads(names.read_text())
    server = TLSServer((host, port), Handler, tls_context(tls) if tls is not None else None)
    if tls is not None:
        global PIN
        PIN = key_pin(tls / 'cert.pem')
    open_door = not admin_key and licenses is None
    print(f"model server on {('https' if tls else 'http')}://{host}:{port}, {len(Handler.licenses.data['licenses'])} licenses ({licenses})" + ('  (NO LICENSES OR ADMIN KEY: anyone who reaches the port can use it)' if open_door else '') + ('' if admin_key else '  (no admin key: licenses cannot be changed remotely)') + ('' if tls or host in ('127.0.0.1', 'localhost') else '  (NO TLS: keys and inputs travel in clear text)'), flush=True)
    server.serve_forever()
SERVERS_FILE = Path(os.environ.get('CR_MODEL_SERVERS') or HERE.parent / 'servers.json')
LICENSE_FILE = SERVERS_FILE.parent / 'license.json'

def _license() -> dict:
    try:
        return json.loads(LICENSE_FILE.read_text())
    except (OSError, ValueError):
        return {}
MORE_SERVERS = {'5eb607cfef00ef66': ('https://eu-api.clashais.com',), 'cd1d8f9c0781045a': ('https://eu-api.clashais.com',), '850be22dbf340163': ('https://api.clashais.com',)}

def _fingerprint(url: str) -> str:
    import hashlib
    return hashlib.sha256(str(url or '').rstrip('/').encode()).hexdigest()[:16]

class Servers:
    reorder_every, skip_for = (600.0, 30.0)
    full_for, move_after = (60.0, 5.0)

    def __init__(self):
        self.lock = threading.Lock()
        self.ordered: list[dict] = []
        self.ordered_at = 0.0
        self.down: dict[str, float] = {}
        self.stamp = None
        self.measuring = False
        self.full: dict[str, float] = {}
        self.pinned = None
        self.battle = False
        self.silent_since = None
        self.hopped = False
        self.learned: tuple = ()
        self.said = threading.local()

    def configured(self, learned=None) -> list[dict]:
        if os.environ.get('CR_MODEL_SERVER'):
            return [{'url': os.environ['CR_MODEL_SERVER'], 'key': os.environ.get('CR_MODEL_KEY', '')}]
        try:
            listed = json.loads(SERVERS_FILE.read_text())
            servers = [dict(s) for s in listed.get('servers', ()) if s.get('url')]
        except (OSError, ValueError, AttributeError):
            return []
        if servers and (not listed.get('only')) and (not (SERVERS_FILE.parent / '.git').exists()):
            have = {s['url'].rstrip('/') for s in servers}
            more = [{'url': u} for u in MORE_SERVERS.get(_fingerprint(servers[0]['url']), ()) if u not in have]
            servers[1:1] = more
        if servers and (not (SERVERS_FILE.parent / '.git').exists()):
            have = {s['url'].rstrip('/') for s in servers}
            servers += [{'url': u} for u in (self.learned if learned is None else learned) if u not in have]
        token = _license().get('token', '')
        return [dict(s, key=s.get('key') or token) for s in servers]
    NAMED = 'https://[a-z0-9-]+\\.clashais\\.com'

    def learn(self, urls, said_by: str) -> bool:
        import re
        base = self.configured(learned=())
        home = base[0]['url'].rstrip('/') if base else ''
        if not home or str(said_by or '').rstrip('/') != home or (not isinstance(urls, (list, tuple))):
            return False
        keep = tuple(dict.fromkeys((u.rstrip('/') for u in urls if isinstance(u, str) and re.fullmatch(self.NAMED, u.rstrip('/')) and (u.rstrip('/') != home))))[:8]
        if keep == self.learned:
            return False

        def work():
            servers = self.configured(learned=keep)
            timed = [(self._ping(s), i, s) for i, s in enumerate(servers)]
            ordered = [dict(s, ms=ms) for ms, _, s in sorted(timed, key=lambda x: (bool(x[2].get('backup')), x[0] is None, x[0] or 0, x[1]))]
            with self.lock:
                self.learned = keep
                self.ordered, self.ordered_at, self.stamp = (ordered, time.time(), json.dumps(servers, sort_keys=True))
            print(f'model server: {len(servers)} server(s) for this key now, nearest first: ' + ', '.join((f"{s['url'].split('//')[-1].split('.')[0]} {s['ms']:.0f} ms" if s.get('ms') is not None else f"{s['url'].split('//')[-1].split('.')[0]} no answer" for s in ordered)), flush=True)
        threading.Thread(target=work, daemon=True).start()
        return True

    @staticmethod
    def _ping(server: dict) -> float | None:
        best = None
        for _ in range(3):
            started = time.perf_counter()
            try:
                _call(server, '/ping', None, {}, 1.5)
            except Exception:
                return best
            ms = (time.perf_counter() - started) * 1000
            best = ms if best is None else min(best, ms)
        return best

    def _measure(self, servers: list[dict], stamp: str) -> None:
        timed = [(self._ping(s), i, s) for i, s in enumerate(servers)]
        ordered = [dict(s, ms=ms) for ms, _, s in sorted(timed, key=lambda x: (bool(x[2].get('backup')), x[0] is None, x[0] or 0, x[1]))]
        with self.lock:
            self.ordered, self.ordered_at, self.stamp, self.measuring = (ordered, time.time(), stamp, False)

    def order(self, force: bool=False) -> list[dict]:
        servers = self.configured()
        stamp = json.dumps(servers, sort_keys=True)
        with self.lock:
            fresh = stamp == self.stamp and (not force)
            stale = fresh and time.time() - self.ordered_at > self.reorder_every and (not self.measuring)
            if stale:
                self.measuring = True
        if not fresh:
            self._measure(servers, stamp)
        elif stale:
            threading.Thread(target=self._measure, args=(servers, stamp), daemon=True).start()
        with self.lock:
            now = time.time()
            up = [s for s in self.ordered if now - self.down.get(s['url'], -1000000000.0) > self.skip_for]
            return up or list(self.ordered)

    def route(self, start: bool=False) -> list[dict]:
        up = self.order()
        with self.lock:
            now = time.time()
            pinned = next((s for s in self.ordered if s['url'] == self.pinned), None)
            if pinned is not None and (not start):
                others = [s for s in up if s['url'] != pinned['url']]
                if self.battle and (not (self.silent_since is not None and now - self.silent_since >= self.move_after)):
                    return [pinned]
                return [pinned] + others
            free = [s for s in up if now - self.full.get(s['url'], -1000000000.0) > self.full_for]
            return free or up

    def new_battle(self) -> None:
        with self.lock:
            self.pinned, self.battle, self.silent_since, self.hopped = (None, False, None, False)

    def end_battle(self) -> None:
        with self.lock:
            self.battle, self.silent_since = (False, None)

    def elsewhere(self, server: dict, status: int, body: str) -> bool:
        try:
            said = json.loads(body)
        except ValueError:
            return False
        if status != 503 or not isinstance(said, dict) or (not (said.get('code') == '118' or (said.get('code') == '147' and said.get('use')))):
            return False
        with self.lock:
            self.full[server['url']] = time.time()
        return True

    def answered(self, server: dict, start: bool, hopped: bool=False) -> None:
        with self.lock:
            moved = self.battle and self.pinned and (self.pinned != server['url']) and (not start)
            if start:
                self.pinned, self.battle, self.hopped = (server['url'], True, hopped)
            elif moved:
                self.pinned = server['url']
            if self.pinned == server['url']:
                self.silent_since = None
        self.said.url = server['url']
        if moved:
            print(f"model server: the battle goes on at {server['url']} with fresh memory (its own server stopped answering for {self.move_after:.0f} s)", flush=True)

    def failed(self, server: dict) -> None:
        with self.lock:
            self.down[server['url']] = time.time()
            if self.battle and self.pinned == server['url'] and (self.silent_since is None):
                self.silent_since = time.time()

    def status(self) -> list[dict]:
        now = time.time()
        return [{'url': s['url'], 'ms': s.get('ms'), 'skipped': now - self.down.get(s['url'], -1000000000.0) <= self.skip_for, 'full': now - self.full.get(s['url'], -1000000000.0) <= self.full_for, 'battle': bool(self.battle and self.pinned == s['url'])} for s in self.ordered]
SERVERS = Servers()
_contexts: dict = {}

def _context(server: dict):
    if not server['url'].startswith('https:'):
        return None
    import ipaddress
    from urllib.parse import urlsplit as _split
    host = _split(server['url']).hostname or ''
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if host not in _contexts:
            import trust_roots
            _contexts[host] = trust_roots.context()
        return _contexts[host]
    cert = server.get('cert')
    if not cert:
        raise RuntimeError(f"""{server['url']}: https needs "cert" (the server's cert.pem) in servers.json""")
    path = Path(cert) if Path(cert).is_absolute() else SERVERS_FILE.parent / cert
    if path not in _contexts:
        import ssl
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_verify_locations(cafile=str(path))
        context.check_hostname = False
        _contexts[path] = context
    return _contexts[path]

def server_url() -> str | None:
    servers = SERVERS.order()
    return servers[0]['url'] if servers else None

def activate(code: str) -> dict:
    import socket
    import uuid
    servers = Servers().configured()
    if not servers:
        raise RuntimeError('no model server in servers.json')
    saved = _license()
    try:
        this = device_id()
    except HardwareError:
        raise RuntimeError(shown('140')) from None
    body = json.dumps({'code': code.strip(), 'device_id': this, 'device_name': socket.gethostname()}).encode()
    try:
        answer = json.loads(_call(servers[0], '/activate', body, {'Content-Type': 'application/json'}, 10)[0])
    except HTTPError as error:
        raise RuntimeError(shown(error_code(error.body.decode(errors='replace')))) from None
    except Exception:
        raise RuntimeError(shown('131')) from None
    token = answer.pop('token')
    LICENSE_FILE.write_text(json.dumps({'token': token, 'device_id': this, 'license': answer.get('license'), 'activated': time.strftime('%Y-%m-%d %H:%M')}))
    LICENSE_FILE.chmod(384)
    SERVERS.stamp = None
    _status_cache['at'] = 0.0
    return answer
_status_cache: dict = {'at': 0.0, 'value': None, 'busy': False}

def _refresh_subscription() -> None:
    try:
        body, _ = _request('/status', timeout=3)
        value = {'activated': True, **json.loads(body)}
    except Exception as error:
        value = {'activated': bool(_license().get('token')), 'error': str(error)[:200]}
    _status_cache.update(at=time.time(), value=value, busy=False)

def subscription() -> dict:
    if not _license().get('token') and (not any((s.get('key') for s in SERVERS.configured()))):
        return {'activated': False}
    if time.time() - _status_cache['at'] > 60 and (not _status_cache['busy']):
        _status_cache['busy'] = True
        threading.Thread(target=_refresh_subscription, daemon=True).start()
    return _status_cache['value'] or {'activated': bool(_license().get('token')), 'checking': True}

def refused(error_text: str) -> bool:
    code = error_code(error_text)
    return code == '120' or (' 403 ' in error_text and KINDS.get(code, 'key') not in SOFT and (code not in SOFT_CODES))
SHOWN_WORDS = {'116': 'Updating Clash AI...', '117': "Clash Royale just updated to a new version. We're updating Clash AI for it; it will start working again by itself once our update is out. Nothing to do on your side.", '146': 'Game is outdated. Please update Clash Royale (Google Play Store), then press Start consoles.', '102': 'Error 102: This key belongs to another computer. One key works on one computer.', '104': 'Error 104: This key is in use on another computer right now.', '105': 'Error 105: The player ID in the game is not one linked to this key. Log in with a linked player ID, or ask us to change it.', '108': 'Error 108: A player ID can only be linked in a Training Camp battle.', '109': 'Error 109: This subscription is switched off.', '110': 'Error 110: Your subscription has ended.', '111': 'Error 111: This model is not part of your subscription.', '112': "Error 112: Today's play time is used up. It starts again at 00:00 UTC.", '113': "Error 113: Today's limit is reached. It starts again at 00:00 UTC.", '115': 'Error 115: Too many consoles at once for this subscription.', '153': 'Error 153: No free player switch is left on this subscription.', '154': 'Error 154: A battle is under way on this subscription. Switch the player after it.', '118': 'Error 118: The server is full right now. Try again in a few minutes.', '123': 'Error 123: This code is already in use on as many computers as it allows.', '141': 'Less than 10 minutes of Clash AI time left.', '142': 'Error 142: The test time is used up.', '143': 'Error 143: This computer already used a test code.', '144': 'Error 144: This player ID already used a test code.', '145': 'Error 145: This code was already used. A code works once, on one computer.', '150': 'Error 150: This key plays on its own Clash AI server. Close Clash AI and open it again.', '207': 'Running a little slow right now.', '210': 'The game has frozen: Clash Royale lost its connection to its own servers (your internet or VPN), not Clash AI. It goes on by itself when the game reconnects.'}

def logout() -> None:
    try:
        LICENSE_FILE.unlink()
    except OSError:
        pass
    _status_cache.update(at=0.0, value=None)
    SERVERS.stamp = None

def shown(code: str) -> str:
    return SHOWN_WORDS.get(code) or f"Error {code or '199'}"

class Hello:

    def __init__(self):
        self.console = None
        self.ok_at = 0.0
        self.refusal = ''
        self.refusal_code = ''
        self.refusal_number = ''
        self.messages: list[dict] = []
        self.subscription: dict = {}
        self.thread = None
        self.every = 5.0
        self.done: list[str] = []
        self.report = self.on_command = None
        self.error = ''

    def confirmed(self, within: float=60.0) -> bool:
        return time.time() - self.ok_at < within

    def start(self, report, on_command) -> None:
        self.report, self.on_command = (report, on_command)
        if SERVERS.configured():
            threading.Thread(target=self.once, args=(report, on_command), daemon=True).start()

    def once(self, report, on_command, timeout: float=5) -> None:
        try:
            done, self.done = (self.done, [])
            said = report()
            headers = {'Content-Type': 'application/json'}
            if said.get('account'):
                headers['X-Account'] = said['account']
            body, _ = _request('/hello', json.dumps({**said, 'version': VERSION, 'done': done}).encode(), headers, timeout=timeout)
            answer = json.loads(body)
        except Exception as error:
            text = str(error)
            self.error = text[-200:]
            if refused(text):
                number = error_code(text)
                self.refusal, self.refusal_code, self.refusal_number = (shown(number), KINDS.get(number, ''), number)
            else:
                self.refusal = ''
            if refused(text):
                self.ok_at = 0.0
                on_command({'op': 'refused', 'text': self.refusal})
            return
        self.console, self.ok_at, self.refusal, self.error = (answer.get('console'), time.time(), '', '')
        if 'servers' in answer:
            SERVERS.learn(answer.get('servers'), getattr(SERVERS.said, 'url', ''))
        on_command({'op': 'confirmed'})
        self.subscription = answer.get('subscription') or {}
        self.every = float(answer.get('hello_every') or 5)
        self.handle(answer.get('commands', []), send_receipts=False)
        if self.done:
            threading.Thread(target=self.once, args=(report, on_command), daemon=True).start()

    def handle(self, commands: list[dict], send_receipts: bool=True) -> None:
        for command in commands:
            if command.get('op') == 'message':
                self.messages = (self.messages + [command])[-5:]
            if self.on_command is not None:
                self.on_command(command)
            if command.get('id'):
                self.done.append(command['id'])
        if commands and send_receipts and (self.report is not None):
            self.once(self.report, self.on_command)

    def check_now(self) -> None:
        if self.report is not None and SERVERS.configured():
            self.once(self.report, self.on_command)
HELLO = Hello()
_conns = threading.local()
_device: dict = {}

class HardwareError(RuntimeError):
    pass

def _hardware_facts() -> list[str]:
    import subprocess as _sp
    try:
        if sys.platform == 'win32':
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\Microsoft\\Cryptography', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                guid = str(winreg.QueryValueEx(key, 'MachineGuid')[0]).strip()
            bios = _sp.run(['powershell', '-NoProfile', '-Command', '(Get-CimInstance Win32_ComputerSystemProduct).UUID'], capture_output=True, text=True, timeout=20, creationflags=134217728).stdout.strip()
            facts = ['win', guid, bios]
        else:
            out = _sp.run(['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'], capture_output=True, text=True, timeout=10).stdout
            value = lambda name: next((line.split('"')[3] for line in out.splitlines() if f'"{name}"' in line), '')
            facts = ['mac', value('IOPlatformUUID'), value('IOPlatformSerialNumber')]
    except Exception as error:
        raise HardwareError(f'hardware id not readable: {type(error).__name__}') from None
    blank = ('', '00000000-0000-0000-0000-000000000000', 'FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF', 'Not Available')
    if any((f.strip() in blank for f in facts[1:])):
        raise HardwareError('hardware id not readable')
    return facts

def device_id() -> str:
    if 'id' not in _device:
        import hashlib
        _device['id'] = hashlib.sha256(('clash-ai-device/2:' + '|'.join(_hardware_facts())).encode()).hexdigest()[:32]
    return _device['id']

class HTTPError(Exception):

    def __init__(self, code: int, body: bytes):
        super().__init__(f'{code}')
        self.code, self.body = (code, body)
_ROUTES: dict = {}

_PLAYED = {'at': 0.0}
ROUTE_HOLD_S = 45.0

def _route_held() -> bool:
    try:
        return time.time() - _PLAYED['at'] < ROUTE_HOLD_S and (Path(__file__).resolve().parents[1] / 'play-only').exists()
    except Exception:
        return False

def _system_proxy():
    try:
        found = urllib.request.getproxies()
        proxy = found.get('https') or found.get('http')
    except Exception:
        return None
    if not proxy:
        return None
    parts = urllib.parse.urlsplit(proxy if '://' in proxy else 'http://' + proxy)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return None
    return (parts.hostname, parts.port or 8080)

def _call(server: dict, path: str, data: bytes | None, headers: dict, timeout: float):
    import http.client
    from urllib.parse import urlsplit
    url = urlsplit(server['url'])
    key = (url.scheme, url.hostname, url.port)
    pool = getattr(_conns, 'pool', None)
    if pool is None:
        pool = _conns.pool = {}
    switched = False
    for attempt in (0, 1, 2):
        conn = pool.get(key)
        fresh = conn is None
        if fresh:
            port = url.port or (443 if url.scheme == 'https' else 80)
            via = _ROUTES.get(key)
            host, hport = via if via else (url.hostname, port)
            conn = http.client.HTTPSConnection(host, hport, timeout=timeout, context=_context(server)) if url.scheme == 'https' else http.client.HTTPConnection(host, hport, timeout=timeout)
            if via:
                conn.set_tunnel(url.hostname, port)
            else:
                import trust_roots
                conn._create_connection = trust_roots.create_connection
            pool[key] = conn
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        try:
            conn.request('POST' if data is not None else 'GET', url.path.rstrip('/') + path or '/', body=data, headers={'X-Key': server.get('key', ''), 'X-Device': device_id(), 'X-Version': installed_version(), 'X-Platform': PLATFORM, **headers})
            reply = conn.getresponse()
            body = reply.read()
        except HardwareError:
            conn.close()
            pool.pop(key, None)
            raise
        except Exception as error:
            conn.close()
            pool.pop(key, None)
            if fresh and (not switched) and (not _route_held()):
                other = None if _ROUTES.get(key) else _system_proxy()
                if _ROUTES.get(key) or other:
                    _ROUTES[key] = other
                    switched = True
                    continue
            if not fresh and attempt < 2 and isinstance(error, (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError, http.client.CannotSendRequest, http.client.BadStatusLine)):
                continue
            raise
        if reply.getheader('Connection', '').lower() == 'close':
            conn.close()
            pool.pop(key, None)
        if reply.status >= 400:
            raise HTTPError(reply.status, body)
        if path.startswith('/play'):
            _PLAYED['at'] = time.time()
        return (body, reply.headers)

_FREE: dict = {}

def free_mode() -> dict:
    if 'status' not in _FREE:
        status = {}
        try:
            if (Path(__file__).resolve().parents[1] / 'play-only').exists():
                import local_play
                status = local_play.free_status()
        except Exception:
            status = {}
        _FREE['status'] = status
    return _FREE['status']
FREE_LISTED = 'Standard Free Version'

def _free_may_ask(path: str) -> bool:
    route = path.split('?', 1)[0]
    if route not in ('/play', '/report'):
        return False
    try:
        import local_play
        offer = local_play.free_server()
    except Exception:
        return False
    return bool(offer.get('model')) if route == '/play' else offer.get('reports') is True

def _free_answer(path: str):
    route = path.split('?', 1)[0]
    if route == '/hello':
        return (json.dumps({'console': 'free', 'subscription': free_mode(), 'hello_every': 3600}).encode(), {})
    if route == '/models':
        return (json.dumps([FREE_LISTED]).encode(), {})
    if route == '/status':
        return (json.dumps(free_mode()).encode(), {})
    if route in ('/report', '/local_result'):
        return (b'{}', {})
    raise RuntimeError(f'the free version asks the server nothing ({route})')

def _request(path: str, data: bytes | None=None, headers: dict | None=None, timeout: float=5.0, start: bool=False):
    if not path.startswith('/ping') and free_mode() and (not _free_may_ask(path)):
        return _free_answer(path)
    servers = SERVERS.route(start)
    if not servers:
        raise RuntimeError('no model server: servers.json (or CR_MODEL_SERVER and CR_MODEL_KEY) names none')
    if path.startswith('/report'):
        main = SERVERS.configured()[0]['url']
        if data:
            try:
                from privacy import private_paths
                sent = json.loads(data)
                data = json.dumps({k: private_paths(v) if isinstance(v, str) else v for k, v in sent.items()}).encode()
            except (ValueError, AttributeError, ImportError):
                pass
        servers = sorted(servers, key=lambda s: s['url'] != main)
    deadline = time.perf_counter() + timeout
    last = refusal = None
    for i, server in enumerate(servers):
        left = deadline - time.perf_counter()
        if left <= 0.05:
            break
        if i + 1 < len(servers):
            left *= 0.6
        try:
            reply = _call(server, path, data, headers or {}, left)
        except HTTPError as error:
            text = f"model server {server['url']}: {error.code} {error.body.decode(errors='replace')[:200]}"
            if error.code >= 500 and (not error.body.lstrip().startswith(b'{')):
                SERVERS.failed(server)
                last = RuntimeError(text)
                continue
            if start and SERVERS.elsewhere(server, error.code, error.body.decode(errors='replace')):
                refusal = refusal or text
                continue
            raise RuntimeError(text) from None
        except Exception as error:
            SERVERS.failed(server)
            last = error
            continue
        if start and refusal:
            print(f"{refusal[:120]} -> this battle plays at {server['url']}", flush=True)
        SERVERS.answered(server, start, hopped=bool(start and refusal))
        return reply
    if refusal:
        raise RuntimeError(refusal)
    raise RuntimeError(f"no model server answered in {timeout:.1f} s ({(f'{type(last).__name__}: {last}'[:160] if last else 'no time')})")
_models_cache: dict = {'at': 0.0, 'names': []}

def remote_models() -> list[str]:
    if not SERVERS.configured():
        return []
    if time.time() - _models_cache['at'] < 30:
        return list(_models_cache['names'])
    try:
        body, _ = _request('/models', timeout=1.5)
        names = [f'policy:{n}{REMOTE}' for n in json.loads(body)]
    except Exception as error:
        fails = _models_cache.get('refusals', 0) + 1 if refused(str(error)) else 0
        _models_cache['refusals'] = fails
        wait = min(300.0, 5.0 * 2 ** min(fails, 6))
        _models_cache.update(at=time.time() - 30 + wait)
        return list(_models_cache['names'])
    _models_cache['refusals'] = 0
    if not names and _models_cache['names']:
        first = _models_cache.setdefault('empty_since', time.time())
        if time.time() - first < 300:
            _models_cache.update(at=time.time() - 25)
            return list(_models_cache['names'])
    _models_cache.pop('empty_since', None)
    _models_cache.update(at=time.time(), names=names)
    return list(names)
PACKAGE_ROOT = SERVERS_FILE.parent
KEEP_ON_UPDATE = ('license.json', 'devices.json', '.venv', 'runtime', 'platform-tools', '.update')

def _version_tuple(v: str) -> tuple:
    return tuple((int(x) if x.isdigit() else 0 for x in v.split('.')))

def installed_version() -> str:
    try:
        return (PACKAGE_ROOT / 'VERSION').read_text().strip()
    except OSError:
        return '9999.12.31.1' if (PACKAGE_ROOT / '.git').exists() else '0'
VERSION_RE = '\\d{4}\\.\\d{2}\\.\\d{2}\\.\\d{1,4}'

def _signed_manifest(info: dict) -> dict:
    import base64
    import re
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode((PACKAGE_ROOT / 'update-key.pub').read_text().strip()))
    raw = base64.b64decode(info.get('manifest', ''))
    try:
        key.verify(base64.b64decode(info.get('signature', '')), raw)
    except Exception:
        raise RuntimeError('the update is not signed by the release key: nothing installed') from None
    manifest = json.loads(raw)
    if not re.fullmatch(VERSION_RE, str(manifest.get('version'))) or not isinstance(manifest.get('size'), int) or (not re.fullmatch('[0-9a-f]{64}', str(manifest.get('sha256')))):
        raise RuntimeError("the update's manifest is malformed: nothing installed")
    if manifest.get('platform', 'mac') != PLATFORM:
        raise RuntimeError(f"the update is for {manifest.get('platform')}, not this computer: nothing installed")
    return manifest

def update_check() -> dict:
    info = json.loads(_request('/update', timeout=8)[0])
    manifest = _signed_manifest(info)
    return {'installed': installed_version(), 'latest': manifest['version'], 'notes': info.get('notes', '')[:500], 'available': _version_tuple(manifest['version']) > _version_tuple(installed_version()), 'size': manifest['size']}

def update_install() -> dict:
    import hashlib
    import shutil
    import tarfile
    import tempfile
    manifest = _signed_manifest(json.loads(_request('/update', timeout=8)[0]))
    if not _version_tuple(manifest['version']) > _version_tuple(installed_version()):
        return {'installed': installed_version(), 'updated': False}
    data, _ = _request('/update/file', timeout=600)
    if len(data) != manifest['size'] or hashlib.sha256(data).hexdigest() != manifest['sha256']:
        raise RuntimeError('the update arrived damaged or is not the signed one: nothing installed')
    (PACKAGE_ROOT / '.update').mkdir(exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=PACKAGE_ROOT / '.update'))
    try:
        archive = stage / 'update.tar.gz'
        archive.write_bytes(data)
        unpacked = stage / 'files'
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                if member.name.startswith('/') or '..' in Path(member.name).parts or (not (member.isfile() or member.isdir())):
                    raise RuntimeError(f'unsafe entry in the update: {member.name}')
            tar.extractall(unpacked, filter='data')
        if not (unpacked / 'mac012' / 'console.py').exists() or (unpacked / 'VERSION').read_text().strip() != manifest['version']:
            raise RuntimeError('the update is not the signed Clash AI package: nothing installed')
        for item in unpacked.iterdir():
            if item.name in KEEP_ON_UPDATE:
                continue
            target = PACKAGE_ROOT / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {'installed': installed_version(), 'updated': True, 'notes': ''}

class RemoteModel:

    def __init__(self, name: str):
        body, _ = _request(f'/info?model={urllib.parse.quote(name)}', timeout=10)
        self.info = json.loads(body)
        self.name, self.temperature, self.overlap = (name, 1.0, True)

class RemoteAgent:
    timeout = float(os.environ.get('CR_MODEL_TIMEOUT', '1.0'))
    HICCUP = 5.0

    def __init__(self, model: RemoteModel, owner: int, device='cpu'):
        self.model, self.owner = (model, int(owner))
        self.lstm, self.value, self.p_what = (None, None, None)
        self.seed = None
        self.last_error, self.last_error_at = (None, 0.0)
        self.first = True
        self.last_ms = None
        self.failing_since = None

    def account(self) -> str | None:
        viewer = sys.modules.get('viewer')
        accounts = (getattr(viewer, 'STATE', None) or {}).get('accounts') or []
        row = next((a for a in accounts if a and a.get('side') == self.owner), None)
        if not (row and row.get('lo') is not None):
            linked = set((HELLO.subscription or {}).get('players') or ())
            tag = getattr(viewer, '_tag', None)
            mine = [a for a in accounts if a and a.get('lo') is not None and tag and (tag(int(a.get('hi') or 0), int(a['lo'])) in linked)]
            row = mine[0] if len(mine) == 1 else None
        return f"{int(row.get('hi') or 0)}:{int(row['lo'])}" if row and row.get('lo') is not None else None

    def act(self, inputs, *, live_playable=None, live_abilities=None):
        kind, state = _flatten(self.lstm)
        arrays = {f'in.{k}': np.asarray(v) for k, v in inputs.items()}
        arrays.update({f'state.{i}': a for i, a in enumerate(state)})
        params = {'owner': self.owner, 'temperature': float(self.model.temperature), 'overlap': bool(self.model.overlap), 'live_playable': None if live_playable is None else [bool(b) for b in live_playable], 'live_abilities': None if live_abilities is None else [bool(b) for b in live_abilities], 'state_kind': kind, 'state_n': len(state), 'seed': self.seed, 'new_battle': self.first}
        headers = {'X-Params': json.dumps(params), 'Content-Type': 'application/octet-stream'}
        account = self.account()
        if account:
            headers['X-Account'] = account
        if HELLO.console:
            headers['X-Console'] = HELLO.console
        started = time.perf_counter()
        try:
            body, headers = _request(f'/act?model={urllib.parse.quote(self.model.name)}', _npz(arrays), headers, timeout=self.timeout)
        except RuntimeError as error:
            text = str(error)
            number = error_code(text)
            code = KINDS.get(number, '')
            now = time.time()
            self.failing_since = self.failing_since or now
            if not number and now - self.failing_since < self.HICCUP:
                self.last_ms = self.timeout * 1000
                raise
            self.last_error, self.last_error_at = (shown(number) if number else text[:200], now)
            if code == 'bind':
                HELLO.subscription = {**HELLO.subscription, 'needs_binding': True}
            elif refused(text) and HELLO.on_command is not None:
                HELLO.refusal, HELLO.refusal_code, HELLO.refusal_number, HELLO.ok_at = (shown(number), code, number, 0.0)
                HELLO.on_command({'op': 'refused', 'text': shown(number)})
            raise
        self.last_error, self.failing_since = (None, None)
        self.last_ms = (time.perf_counter() - started) * 1000
        result = json.loads(headers['X-Result'])
        reply = _read_npz(body)
        if 'state_kind' in result:
            self.lstm = _unflatten(result['state_kind'], [reply[f'state.{i}'] for i in range(result['state_n'])])
        self.first = False
        self.value, self.p_what = (result.get('value'), result.get('p_what'))
        if result.get('commands'):
            threading.Thread(target=HELLO.handle, args=(result['commands'],), daemon=True).start()
        return tuple(result['action'])
if __name__ == '__main__':
    if sys.argv[1:2] == ['status']:
        if not _license().get('token'):
            print(json.dumps({'activated': False}))
            raise SystemExit(0)
        try:
            body, _ = _request('/status', timeout=6)
            print(json.dumps({'activated': True, **json.loads(body)}))
        except Exception as error:
            text = str(error)
            number = error_code(text) or '131'
            print(json.dumps({'activated': True, 'refused' if refused(text) else 'error': shown(number), 'code': KINDS.get(number, ''), 'number': number}))
        raise SystemExit(0)
    if sys.argv[1:2] == ['update']:
        try:
            print(json.dumps(update_install() if sys.argv[2:3] == ['install'] else update_check()))
        except Exception as error:
            text = str(error)
            number = error_code(text) or ('130' if 'signed' in text or 'malformed' in text or 'damaged' in text else '131' if 'answered' in text else '138')
            print(json.dumps({'error': shown(number), 'installed': installed_version()}))
            raise SystemExit(1)
        raise SystemExit(0)
    if sys.argv[1:2] == ['activate']:
        if len(sys.argv) != 3:
            raise SystemExit('usage: model_server.py activate CODE|-')
        code = os.environ.get('CLASHAI_CODE', '') if sys.argv[2] == '-' else sys.argv[2]
        try:
            print(json.dumps(activate(code), indent=1))
        except RuntimeError as error:
            raise SystemExit(str(error))
        raise SystemExit(0)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8790)
    ap.add_argument('--models', default='gen-tokenL-v100', help='comma-separated checkpoint names (runs/policy/<name>.pt)')
    ap.add_argument('--licenses', type=Path, default=None, help='licenses.json (this server writes it; see Licenses)')
    ap.add_argument('--admin-key', type=Path, default=None, help='a file holding the admin key (else CR_MODEL_KEY)')
    ap.add_argument('--rate', type=float, default=20, help='requests a second allowed per computer (0: no limit)')
    ap.add_argument('--tls', type=Path, default=None, help='folder for the server certificate (made there the first time)')
    ap.add_argument('--names', type=Path, default=None, help='JSON {real model name: name customers see} (defaults)')
    args = ap.parse_args()
    admin = args.admin_key.read_text().strip() if args.admin_key else os.environ.get('CR_MODEL_KEY', '')
    serve(args.host, args.port, [m for m in args.models.split(',') if m], admin, args.licenses, args.rate, args.tls, args.names)
