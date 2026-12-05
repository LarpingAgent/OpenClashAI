from __future__ import annotations
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
FOLDER = 'local-model'
LEASE_EVERY_S = 10.0
SLOW_MS, SLOW_OVER = (150.0, 20)
THINKING_MS = 8.0
FAILS = 3
FREE_NAME = 'Standard Free Version'
FREE_SLOW_MS = 200.0
FREE_LOAD_S = 120.0
DIAGNOSE_S = 150.0
CODE_ENTRY = 'console/sf.py'
FREE_FILE = 'free.json'
GUEST = 'g1.'

def package_root() -> Path:
    return Path(__file__).resolve().parents[1]
ENDED_MARK = 'key-ended'
FREE_SERVER = 'free-server.json'
FREE_SERVER_S = 900.0

def free_server() -> dict:
    try:
        said = json.loads((package_root() / FREE_SERVER).read_text())
        fresh = isinstance(said, dict) and time.time() - float(said.get('at') or 0) < FREE_SERVER_S
    except (OSError, ValueError, TypeError):
        return {}
    if not fresh:
        return {}
    model = said.get('model')
    out = {'reports': said.get('reports') is True}
    if isinstance(model, str) and re.fullmatch('[A-Za-z0-9 ._+():-]{1,60}', model):
        out.update(model=model, info=said.get('info') if isinstance(said.get('info'), dict) else {})
    return out

def ended_mark(token: str) -> str:
    return hashlib.sha256(('ended:' + str(token)).encode()).hexdigest()[:24]

def guest() -> bool:
    try:
        token = str(json.loads((package_root() / 'license.json').read_text()).get('token') or '')
    except (OSError, ValueError, AttributeError):
        return False
    if token.startswith(GUEST):
        return True
    try:
        return bool(token) and (package_root() / ENDED_MARK).read_text().strip() == ended_mark(token)
    except OSError:
        return False

def _baked() -> dict:
    try:
        said = json.loads((package_root() / FREE_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}

def baked() -> list:
    rows = _baked().get('local')
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
TOOLS_MAX = 60 << 20

def baked_tools() -> dict:
    tools = _baked().get('tools')
    good = lambda p: isinstance(p, dict) and is_sum(p.get('sha256')) and isinstance(p.get('size'), int) and (not isinstance(p.get('size'), bool)) and (0 < p['size'] <= TOOLS_MAX) and str(p.get('url', '')).startswith('https://')
    out = {}
    for cpu in ('arm64', 'x86_64'):
        if isinstance(tools, dict) and good(tools.get(cpu)):
            out[cpu] = {k: tools[cpu][k] for k in ('url', 'sha256', 'size')}
            programs = tools[cpu].get('programs')
            if isinstance(programs, dict):
                out[cpu]['programs'] = {str(n): s for n, s in programs.items() if is_sum(s)}
    return out

def free_status() -> dict:
    rows = baked() if guest() else []
    return {'free': True, 'local': rows, 'tools': baked_tools()} if rows else {}

def tools_for(cpu: str, spec: dict, fetch=None) -> dict:
    import io
    size = int(spec['size'])
    if fetch is None:

        def fetch(url, size):
            try:
                import trust_roots
                context = trust_roots.context()
            except Exception:
                context = None
            asked = urllib.request.Request(url, headers={'User-Agent': 'ClashAI/free'})
            with urllib.request.urlopen(asked, timeout=60, context=context) as answer:
                return answer.read(size + 1)
    data = fetch(spec['url'], size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != spec['sha256']:
        raise ValueError('the reader package is not the one this app names')
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for member in z.infolist():
            name = member.filename
            if member.is_dir() or not re.fullmatch('[a-z0-9_]{1,40}', name) or member.file_size > TOOLS_MAX:
                continue
            out[name] = z.read(member)
    named = spec.get('programs')
    if isinstance(named, dict) and named:
        for name in list(out):
            if hashlib.sha256(out[name]).hexdigest() != named.get(name):
                del out[name]
    return out

class PlainFile:
    lease_secret = b''

    def __init__(self, row: dict, cache: Path, fetch=None):
        if not (isinstance(row, dict) and is_sum(row.get('sha256')) and isinstance(row.get('size'), int) and (not isinstance(row.get('size'), bool)) and (0 < row['size'] <= 2000000000) and str(row.get('url', '')).startswith('https://')):
            raise ValueError('not a model row this app accepts')
        self.row, self.cache, self.fetch = (row, Path(cache), fetch)
        self.path = self.cache / f"{row['sha256'][:24]}.bin"
        self.good = False

    def have_file(self) -> bool:
        try:
            if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_size != self.row['size']:
                self.good = False
            elif not self.good:
                self.good = Assets._sum(self.path) == self.row['sha256']
        except OSError:
            self.good = False
        return self.good

    def ensure_file(self) -> Path:
        if not self.have_file():
            if self.fetch is None:
                raise RuntimeError('the model file is not on this computer')
            self.cache.mkdir(parents=True, exist_ok=True)
            part = self.path.with_suffix('.part')
            try:
                self.fetch(self.row['url'], part)
                if part.stat().st_size != self.row['size'] or Assets._sum(part) != self.row['sha256']:
                    raise ValueError('the downloaded model file is not the one this app names')
                part.replace(self.path)
            finally:
                part.unlink(missing_ok=True)
            self.good = True
        for other in self.cache.glob('*.bin'):
            if other != self.path:
                other.unlink(missing_ok=True)
        return self.path

    def start_battle(self, model: str, tamper: str | None=None):
        import io
        if tamper or not self.have_file():
            raise RuntimeError('the model file is not on this computer')
        return io.BytesIO(self.path.read_bytes())

    def end_battle(self) -> None:
        pass
    finish = end_battle

def home() -> Path:
    if sys.platform == 'win32':
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'Clash AI'
    else:
        base = Path.home() / 'Library/Application Support/Clash AI'
    return base / FOLDER

def platform() -> str:
    import platform as P
    if sys.platform == 'win32':
        return 'win'
    return 'mac' if P.machine() == 'arm64' else 'mac-intel'

def is_sum(value) -> bool:
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None

def row_for(status: dict, model: str, plat: str | None=None, dev: dict | None=None, verify=None, any_model: bool=False) -> dict | None:
    name = str(model).split('@', 1)[0].split(':', 1)[-1]
    for row in (status or {}).get('local') or ():
        if not isinstance(row, dict) or (row.get('model') != name and (not any_model)):
            continue
        name = row.get('model') if any_model and isinstance(row.get('model'), str) else name
        runtime = (row.get('runtime') or {}).get(plat or platform())
        good = lambda p: isinstance(p, dict) and is_sum(p.get('sha256')) and isinstance(p.get('size'), int) and str(p.get('url', '')).startswith('https://')
        if not good(row):
            continue
        if verify is not None and (not verify(row)):
            continue
        base = {'model': name, 'file': {k: row[k] for k in ('sha256', 'size', 'url')}, 'version': str(row.get('version') or ''), 'raw': row, 'enforce': row.get('enforce') is True}
        if good(runtime) and good(row.get('code')):
            return {**base, 'runtime': runtime, 'code': row['code']}
        if dev and row.get('dev') is True and (not row.get('runtime')) and (not row.get('code')):
            return {**base, 'dev': dict(dev)}
    return None

def wipe_marked(status: int, body) -> bool:
    if status != 403:
        return False
    try:
        answer = json.loads(body)
    except Exception:
        return False
    return isinstance(answer, dict) and answer.get('wipe') is True

def wipe(root: Path | None=None) -> int:
    root = Path(root) if root is not None else home()
    if root.name != FOLDER or root.is_symlink() or (not root.is_dir()):
        return 0
    gone = 0
    for folder, folders, files in os.walk(root, topdown=False, followlinks=False):
        for name in files:
            f = Path(folder) / name
            try:
                if not f.is_symlink() and f.suffix == '.sealed':
                    with open(f, 'r+b') as h:
                        h.write(b'\x00' * min(f.stat().st_size, 1 << 20))
                f.unlink()
                gone += 1
            except OSError:
                pass
        for name in folders:
            f = Path(folder) / name
            try:
                if f.is_symlink():
                    f.unlink()
                    gone += 1
                else:
                    f.rmdir()
            except OSError:
                pass
    try:
        root.rmdir()
    except OSError:
        pass
    return gone

class Cancelled(Exception):
    pass

class Assets:

    def __init__(self, root: Path, fetch=None, busy=None):
        self.root, self.fetch = (Path(root), fetch or (lambda url, to, size: self._download(url, to, size, self.busy)))
        self.busy = busy
        self.state = ''

    @staticmethod
    def _sum(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for part in iter(lambda: f.read(1 << 20), b''):
                h.update(part)
        return h.hexdigest()

    @staticmethod
    def _download(url: str, to: Path, size: int, busy=None, progress=None, cancel=None) -> None:
        try:
            import trust_roots
            context = trust_roots.context()
        except Exception:
            context = None
        asked = urllib.request.Request(url, headers={'User-Agent': 'ClashAI/free'})
        with urllib.request.urlopen(asked, timeout=60, context=context) as answer, open(to, 'wb') as f:
            left = size + 1
            while left > 0:
                while busy is not None and busy():
                    time.sleep(1.0)
                part = answer.read(min(1 << 20, left))
                if not part:
                    break
                f.write(part)
                left -= len(part)
                if progress is not None:
                    progress(len(part))
                if cancel is not None and cancel():
                    raise Cancelled()

    def folder(self, kind: str, spec: dict) -> Path:
        if kind not in ('runtime', 'code') or not is_sum(spec.get('sha256')):
            raise ValueError('not a checksum')
        return self.root / f"{kind}-{spec['sha256'][:16]}"

    def ready(self, kind: str, spec: dict) -> bool:
        return (self.folder(kind, spec) / '.complete').is_file()

    def ensure(self, kind: str, spec: dict) -> Path:
        out = self.folder(kind, spec)
        if self.ready(kind, spec):
            return out
        self.root.mkdir(parents=True, exist_ok=True)
        part = self.root / f'{kind}.part'
        self.state = f"downloading ({kind}, {int(spec['size']) // (1 << 20)} MB)"
        try:
            self.fetch(spec['url'], part, int(spec['size']))
            if part.stat().st_size != int(spec['size']) or self._sum(part) != spec['sha256']:
                raise ValueError(f'the downloaded {kind} is not the one the server named')
            shutil.rmtree(out, ignore_errors=True)
            with zipfile.ZipFile(part) as z:
                base = out.resolve()
                for member in z.infolist():
                    target = (out / member.filename).resolve()
                    if base != target and base not in target.parents:
                        raise ValueError(f'the {kind} archive names a path outside its folder')
                z.extractall(out)
                if sys.platform != 'win32':
                    for member in z.infolist():
                        mode = member.external_attr >> 16
                        if mode & 73 and (not member.is_dir()):
                            os.chmod(out / member.filename, mode & 511)
            (out / '.complete').write_text(spec['sha256'])
        except Exception:
            shutil.rmtree(out, ignore_errors=True)
            raise
        finally:
            part.unlink(missing_ok=True)
            self.state = ''
        for other in self.root.glob(f'{kind}-*'):
            if other != out:
                shutil.rmtree(other, ignore_errors=True)
        return out

def tree_sum(folder: Path) -> str:
    total = hashlib.sha256()
    folder = Path(folder)
    for base, folders, files in os.walk(folder, followlinks=False):
        folders.sort()
        for name in sorted(files):
            path = Path(base) / name
            rel = path.relative_to(folder).as_posix()
            if rel == '.complete':
                continue
            total.update(rel.encode() + b'\x00')
            if path.is_symlink():
                total.update(b'link:' + os.readlink(path).encode() + b'\x00')
                continue
            with open(path, 'rb') as f:
                for part in iter(lambda: f.read(1 << 20), b''):
                    total.update(part)
            total.update(b'\x00')
    return total.hexdigest()

def python_of(runtime: Path) -> Path:
    return runtime / ('python.exe' if sys.platform == 'win32' else 'bin/python3')

def start_words(problem: str) -> str:
    text = str(problem or '')
    low = text.lower()
    if 'dll load failed' in low or 'winerror 126' in low or 'winerror 193' in low or ('vcruntime' in low) or ('msvcp' in low):
        return 'a Windows library it needs is missing on this computer: install "Microsoft Visual C++ Redistributable (x64)" from Microsoft, then start Clash AI again'
    if 'winerror 5' in low or 'access is denied' in low or 'winerror 225' in low or ('virus' in low) or ('blocked' in low):
        return 'Windows or an antivirus blocked it: allow the Clash AI folder there, then start Clash AI again'
    if 'memoryerror' in low or 'not enough memory' in low or 'winerror 1455' in low or ('winerror 8' in low):
        return 'this computer has too little free memory for it: close other programs, then start Clash AI again'
    if 'did not answer in' in low or 'did not load within' in low:
        return 'this computer took too long to start it (an antivirus may be reading its files): leave Clash AI open and it is tried again; allowing the Clash AI folder in the antivirus helps'
    return text[:200]

class Local:

    def __init__(self, root: Path | None=None, status=None, key_client=None, load_code=None, threads: int | None=None, dev: dict | None=None, verify=None):
        self.root = Path(root) if root is not None else home()
        self.status = status or (lambda: {})
        self.key_client = key_client
        self.load_code = load_code or self._import_code
        self.threads = threads if threads else 1 if (os.cpu_count() or 4) <= 4 else 2
        self.dev = dev
        self.verify = verify
        self.assets = Assets(self.root)
        self.lock = threading.Lock()
        self.preparing = False
        self.problem = ''
        self.slow = False
        self.changed = ''
        self.starts_failed = 0
        self.runner = None
        self.client = None
        self.row_seen = None
        self.said_slow = False
        self.keeps = False
        self.step, self.step_at = ('', 0.0)
        self.diagnosis = ''

    @property
    def free(self) -> bool:
        return (self.status() or {}).get('free') is True

    def row(self, model: str) -> dict | None:
        row = row_for(self.status(), model, dev=self.dev, verify=self.verify)
        if row is None and self.free:
            row = row_for(self.status(), model, dev=self.dev, verify=self.verify, any_model=True)
        return row

    def downloaded(self, row: dict, client=None) -> bool:
        if 'dev' in row:
            return True
        if not (self.assets.ready('runtime', row['runtime']) and self.assets.ready('code', row['code'])):
            return False
        try:
            return bool((client or self.key_client(row)).have_file())
        except Exception:
            return False

    def parts(self, row: dict) -> tuple:
        if 'dev' in row:
            return (Path(row['dev']['python']), Path(row['dev']['code']))
        return (python_of(self.assets.folder('runtime', row['runtime'])), self.assets.folder('code', row['code']))

    @staticmethod
    def _import_code(code: Path):
        spec = importlib.util.spec_from_file_location('clashai_local_code', code / CODE_ENTRY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def prepare(self, row: dict) -> None:
        with self.lock:
            if self.preparing or self.changed or self.starts_failed >= 3:
                return
            self.preparing, self.problem = (True, '')
        try:
            if self.free and (not self.downloaded(row)):
                self.problem = 'not downloaded'
                return
            if 'dev' not in row:
                for kind in ('runtime', 'code'):
                    self._step(f'checking its files ({kind})')
                    folder = self.assets.ensure(kind, row[kind])
                    if not self.free and is_sum(row[kind].get('tree')) and (tree_sum(folder) != row[kind]['tree']):
                        self.changed = kind
                        self._flag(row, kind)
                        raise ValueError(f'the {kind} on this computer is not the one the server signed')
            self._step('checking the model file')
            client = self.key_client(row)
            client.ensure_file()
            if self.runner is None and isinstance(client, PlainFile):
                self._start_plain(row, client)
            if self.runner is None:
                python, folder = self.parts(row)
                runner = self.load_code(folder).local_runner(python, folder, None, self.threads)
                try:
                    runner.ready()
                except Exception:
                    try:
                        runner.close()
                    except Exception:
                        pass
                    raise
                self.runner = runner
            with self.lock:
                self.client, self.row_seen = (client, row)
        except Exception as error:
            self.problem = f'{type(error).__name__}: {str(error)[:300]}'
            self.starts_failed += 1
        finally:
            self.preparing = False
            self.step = ''

    def _step(self, what: str) -> None:
        self.step, self.step_at = (what, time.time())

    def starting(self) -> str:
        return f'{self.step}, {max(0, int(time.time() - self.step_at))} s so far' if self.preparing and self.step else ''

    def _start_plain(self, row: dict, client) -> None:
        python, folder = self.parts(row)
        code = self.load_code(folder)
        self._step('starting its Python and torch (slowest the first time)')
        runner = code.local_runner(python, folder, None, self.threads)
        process = getattr(runner, 'process', None)
        try:
            runner.ready()
            try:
                code.LOAD_WARM_S = max(float(getattr(code, 'LOAD_WARM_S', 0.0)), FREE_LOAD_S)
            except Exception:
                pass
            self._step('loading the model')
            weights = client.start_battle(row['model'])
            view = weights.getbuffer()
            try:
                runner.reload(view)
            finally:
                view.release()
                del weights
        except Exception as error:
            ended = None
            try:
                ended = process.poll() if process is not None else None
            except Exception:
                pass
            try:
                runner.close()
            except Exception:
                pass
            self._step('looking why it did not start')
            found = self.diagnose(python)
            raise RuntimeError(str(error)[:120] + (f'; its process ended with code {ended}' if ended not in (None, 0) else '') + (f'; {found}' if found else '')) from None
        self.runner, self.keeps = (runner, True)

    def diagnose(self, python) -> str:
        if not self.diagnosis:
            more = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if sys.platform == 'win32' else {}
            try:
                done = subprocess.run([str(python), '-I', '-B', '-c', 'import numpy, torch; print("loads", torch.__version__)'], capture_output=True, text=True, timeout=DIAGNOSE_S, stdin=subprocess.DEVNULL, **more)
                lines = [line.strip() for line in (done.stderr or '').splitlines() if line.strip()]
                self.diagnosis = 'alone, its Python and torch load' if done.returncode == 0 else f"alone, its Python ends with code {done.returncode}: {(lines[-1] if lines else 'no error text')[:160]}"
            except subprocess.TimeoutExpired:
                self.diagnosis = f'alone, its Python and torch did not load within {DIAGNOSE_S:.0f} s'
            except Exception as error:
                self.diagnosis = f'its Python could not be run at all ({type(error).__name__}: {str(error)[:120]})'
        return self.diagnosis

    def _flag(self, row: dict, what: str) -> None:
        try:
            client = self.key_client(row)
            try:
                client.start_battle(row['model'], tamper=what)
            finally:
                (getattr(client, 'finish', None) or client.end_battle)()
        except Exception:
            pass

    def here(self, row: dict) -> bool:
        return self.client is not None and self.row_seen == row and (self.runner is not None) and ('dev' in row or (self.assets.ready('runtime', row['runtime']) and self.assets.ready('code', row['code'])))

    def open_battle(self, row: dict):
        if self.keeps:
            process = getattr(self.runner, 'process', self)
            if process is None or (process is not self and getattr(process, 'poll', lambda: None)() is not None):
                self.stop()
                raise RuntimeError('the model process has stopped')
            return self.runner
        weights = self.client.start_battle(row['model'])
        view = None
        try:
            secret = getattr(self.client, 'lease_secret', b'') or b''
            lease = {'lease_secret': base64.b64encode(secret).decode(), 'enforce': bool(row.get('enforce'))} if secret else {}
            view = weights.getbuffer()
            self.runner.reload(view, **lease)
            return self.runner
        except Exception:
            self._finish()
            process = getattr(self.runner, 'process', self)
            if process is None or (process is not self and getattr(process, 'poll', lambda: None)() is not None):
                self.stop()
            raise
        finally:
            if view is not None:
                view.release()
            del weights
            try:
                self.client.end_battle()
            except Exception:
                pass

    def _finish(self) -> None:
        client = self.client
        if client is not None:
            try:
                (getattr(client, 'finish', None) or client.end_battle)()
            except Exception:
                pass

    def close_battle(self) -> None:
        if self.runner is not None and (not self.keeps):
            try:
                self.runner.unload()
            except Exception:
                self.stop()
        self._finish()

    def stop(self) -> None:
        runner, self.runner = (self.runner, None)
        self.keeps = False
        if runner is not None:
            try:
                runner.close()
            except Exception:
                pass

    def key_off(self, wipe_marked: bool=False) -> int:
        self.stop()
        with self.lock:
            self.client = self.row_seen = None
        return wipe(self.root) if wipe_marked else 0
OWN = {'server', 'local', 'model', 'where', 'why', 'active', 'battle_args', 'times', 'fails', 'told', 'outbox', 'lease', 'playing', 'asked_at', 'last_seen'}

class LocalFirstRunner:
    SAY_HERE = 'this battle is played by the Standard model on this computer'
    SAY_ELSEWHERE = 'this battle is played on our server'
    SAY_REST = 'the rest of this battle is played on our server'
    ELSE = 'server'
    BANNED_WHY = ''
    SAY_STOPPED = 'the local model stopped answering'
    SAY_NO_LEASE = 'the local model needs our server and could not reach it'

    def __init__(self, server_runner, local: Local, model: str):
        object.__setattr__(self, 'server', server_runner)
        object.__setattr__(self, 'local', local)
        object.__setattr__(self, 'model', model)
        object.__setattr__(self, 'where', 'server')
        object.__setattr__(self, 'why', '')
        object.__setattr__(self, 'active', None)
        object.__setattr__(self, 'battle_args', None)
        object.__setattr__(self, 'times', [])
        object.__setattr__(self, 'fails', 0)
        object.__setattr__(self, 'told', [])
        object.__setattr__(self, 'outbox', [])
        object.__setattr__(self, 'lease', {'at': None, 'pending': None})
        object.__setattr__(self, 'playing', False)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, 'server'), name)

    def __setattr__(self, name, value):
        if name in OWN:
            object.__setattr__(self, name, value)
        else:
            setattr(self.server, name, value)
            if self.active is not None and name in ('sample', 'fast_reaction'):
                setattr(self.active, name, value)

    @property
    def agent(self):
        return self

    @property
    def playing_as(self) -> str:
        if self.where == 'local':
            return 'Standard model, on this computer'
        said = str(getattr(self.server, 'playing_as', '') or '')
        return (said + ' ' if said else '') + (f'on our server ({self.why})' if self.why else '')

    @property
    def round_trips(self):
        return [] if self.where == 'local' else self.server.round_trips

    @property
    def messages(self):
        out = self.outbox
        for source in (self.told, getattr(self.server, 'messages', None), getattr(self.active, 'messages', None)):
            if source:
                out.extend(source)
                del source[:]
        return out

    def _in_battle(self) -> bool:
        return self.playing

    def _choose(self) -> str:
        local = self.local
        row = local.row(self.model)
        if row is None:
            return 'x'
        if local.slow:
            return 'this computer is too slow for the local model'
        if local.changed:
            return "the local model's files on this computer were changed"
        if not local.here(row):
            if local.starts_failed >= 3:
                return 'the local model could not be set up'
            threading.Thread(target=local.prepare, args=(row,), daemon=True).start()
            return 'the local model is still being set up'
        try:
            self.active = local.open_battle(row)
            return ''
        except Exception as error:
            kind = type(error).__name__
            if kind == 'Banned':
                local.key_off(getattr(error, 'wipe', False) is True)
                return 'x'
            self.told.append(f'local model: not opened for this battle ({kind}: {str(error)[:100]})')
            return 'the local model could not be opened' if kind != 'Refused' else 'x'

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **more):
        self.battle_args = (our_deck, opponent_deck, actor_owner, observation, initial_elixir, more)
        self.times, self.fails, self.active = ([], 0, None)
        self.lease = {'at': None, 'pending': None}
        self.local.assets.busy = self._in_battle
        self.playing = True
        try:
            why = self._choose()
        except Exception as error:
            self.told.append(f'local model: not used for this battle ({type(error).__name__}: {str(error)[:100]})')
            self.active, why = (None, 'the local model could not be opened')
        if not why:
            try:
                self.active.sample = getattr(self.server, 'sample', True)
                self.active.start_battle(our_deck, opponent_deck, actor_owner, observation, initial_elixir, **more)
                self.where, self.why = ('local', '')
                self.told.append(self.SAY_HERE)
                return
            except Exception as error:
                self.told.append(f'local model: not started for this battle ({type(error).__name__}: {str(error)[:100]})')
                self.local.close_battle()
                self.active, why = (None, 'the local model could not be opened')
        self.where, self.why = (self.ELSE, '' if why == 'x' else why)
        if self.why:
            self.told.append(f'{self.SAY_ELSEWHERE}: {self.why}')
        self.server.start_battle(our_deck, opponent_deck, actor_owner, observation, initial_elixir, **more)

    def see(self, frame: dict, plays: list, queue: list | None=None) -> None:
        self.server.see(frame, plays, queue)
        if self.where == 'local':
            self.active.see(frame, plays, queue)

    def _to_server(self, why: str) -> None:
        self.where, self.why = (self.ELSE, why)
        self.told.append(f'{self.SAY_REST}: {why}')
        try:
            self.active.end_battle()
        except Exception:
            pass
        self.local.close_battle()
        self.active = None
        deck, opponent, side, observation, elixir, more = self.battle_args
        self.server.start_battle(deck, opponent, side, observation, elixir, **more)

    def _lease(self) -> None:
        active, client, state = (self.active, self.local.client, self.lease)
        if client is None or not hasattr(active, 'lease_nonce') or (not hasattr(client, 'lease')) or (not getattr(client, 'lease_secret', b'')):
            return
        pending = state['pending']
        if pending is not None and 'answer' in pending:
            state['pending'] = None
            answer = pending['answer']
            if pending.get('banned') is not None:
                self.local.key_off(pending['banned'] is True)
                self.active = None
                self.where, self.why = (self.ELSE, self.BANNED_WHY)
                deck, opponent, side, observation, elixir, more = self.battle_args
                self.server.start_battle(deck, opponent, side, observation, elixir, **more)
                return
            if isinstance(answer, dict):
                active.lease(answer['nonce'], answer['ttl'], answer['mac'])
            return
        now = time.perf_counter()
        if pending is None and (state['at'] is None or now - state['at'] >= LEASE_EVERY_S):
            state['at'] = now
            pending = state['pending'] = {'nonce': active.lease_nonce()}

            def ask(pending=pending, client=client):
                try:
                    pending['answer'] = client.lease(pending['nonce'])
                except Exception as error:
                    if type(error).__name__ == 'Banned':
                        pending['banned'] = getattr(error, 'wipe', False) is True
                    pending['answer'] = None
            threading.Thread(target=ask, daemon=True).start()

    def decide(self, observation):
        if self.where != 'local':
            return self.server.decide(observation)
        try:
            self._lease()
        except Exception as error:
            self.told.append(f'local model: the lease step failed ({type(error).__name__}: {str(error)[:80]})')
        if self.where != 'local':
            return self.server.decide(observation)
        started = time.perf_counter()
        before = len(getattr(self.active, 'messages', ()) or ())
        try:
            moves = self.active.decide(observation)
        except Exception as error:
            moves, self.fails = ([], self.fails + 1)
            self.told.append(f'local model: a decision failed ({type(error).__name__}: {str(error)[:100]})')
        else:
            said = list(getattr(self.active, 'messages', ()) or ())[before:]
            failed = any((' failed (' in m for m in said))
            self.fails = self.fails + 1 if failed else 0
            if any((' failed (lease)' in m for m in said)):
                self._to_server(self.SAY_NO_LEASE)
                return self.server.decide(observation)
        took = (time.perf_counter() - started) * 1000
        if took >= THINKING_MS:
            self.times = (self.times + [took])[-SLOW_OVER:]
        if self.fails >= FAILS:
            self._to_server(self.SAY_STOPPED)
            return self.server.decide(observation)
        if len(self.times) >= SLOW_OVER:
            self._slow(statistics.median(self.times))
        return moves

    def _slow(self, median: float) -> None:
        if median > SLOW_MS:
            self.local.slow = True
            self._to_server('this computer is too slow for the local model')

    def end_battle(self) -> None:
        self.playing = False
        if self.where == 'local' and self.active is not None:
            try:
                self.active.end_battle()
            except Exception as error:
                self.told.append(f'local model: its end of the battle failed ({type(error).__name__}: {str(error)[:80]})')
            finally:
                self.local.close_battle()
                self.active = None
            self.where = self.ELSE
            result, self.server.last_result = (getattr(self.server, 'last_result', None), None)
            missed = getattr(self.local.runner, 'lease_missed', None)
            if result and isinstance(missed, int):
                result = {**result, 'lease_missed': missed}
            if result and self.times:
                result = {**result, 'local_ms': round(statistics.median(self.times)), 'local_ms_max': round(max(self.times))}
            self._result(result)
            return
        self.server.end_battle()

    def _result(self, result) -> None:
        send = getattr(self.server, 'local_result', None)
        if result and callable(send):
            threading.Thread(target=lambda: send(result), daemon=True).start()

class LocalOnlyRunner(LocalFirstRunner):
    SAY_HERE = f'this battle is played by {FREE_NAME} on this computer'
    SAY_ELSEWHERE = 'this battle is NOT played'
    SAY_REST = 'the rest of this battle is NOT played'
    ELSE = 'none'
    NOT_FOR_SERVER = 'the free version is not downloaded yet'
    SERVER_FIRST = sys.platform == 'win32'
    WINDOWS_WHY = 'on Windows the free version plays through our server'
    SERVER_BUSY = 'our server has no free place for this battle right now: it is asked again every 20 seconds'
    ASK_AGAIN_S = 20.0
    BANNED_WHY = 'our server does not allow the free version on this computer'
    SAY_STOPPED = 'the free version stopped answering: it is starting again for the next battle'
    SAY_NO_LEASE = 'the free version needs our server and could not reach it: is this computer online?'
    WAIT_S = 5.0

    def __init__(self, shell, local: Local, model: str):
        super().__init__(shell, local, model)
        object.__setattr__(self, 'where', 'none')
        object.__setattr__(self, 'asked_at', 0.0)
        object.__setattr__(self, 'last_seen', None)
        if local.runner is None and (not local.preparing):
            local.starts_failed, local.problem = (0, '')
        threading.Thread(target=self._warm, daemon=True).start()

    def _warm(self) -> None:
        local = self.local
        while local.runner is None and (not local.changed) and (local.starts_failed < 3):
            try:
                row = local.row(self.model)
                if self._server_plays():
                    pass
                elif row is not None and platform() != 'mac-intel' and (not self.playing) and (not local.here(row)):
                    local.prepare(row)
            except Exception:
                pass
            if local.runner is None:
                time.sleep(self.WAIT_S)

    @property
    def playing_as(self) -> str:
        if self.where == 'local':
            return f'{FREE_NAME}, on this computer'
        if self.where == 'server':
            return f'{FREE_NAME}, through our server' + ('' if self.why == self.WINDOWS_WHY else f' ({self.why})')[:240]
        if not self.playing:
            local = self.local
            if local.runner is not None or self._server_plays():
                return ''
            doing = local.starting()
            if doing:
                return f'starting ({doing})'
            if local.starts_failed and local.problem and (local.problem != 'not downloaded'):
                return f'cannot start ({start_words(local.problem)})'[:240]
            return ''
        return f'not played ({self.why})' if self.why else ''

    @property
    def round_trips(self):
        return self.server.round_trips if self.where == 'server' else []

    def _choose(self) -> str:
        local = self.local
        if platform() == 'mac-intel':
            return 'the free version needs a Mac with Apple silicon'
        row = local.row(self.model)
        if row is None:
            return 'our server offers this computer no free version right now'
        if local.changed:
            return 'the free version\'s files on this computer were changed: press "Download again" on the Account page'
        if not local.here(row):
            if not local.downloaded(row):
                return 'the free version is not downloaded yet: press "Download and play" in the Clash AI window'
            failed = local.problem if local.starts_failed and local.problem != 'not downloaded' else ''
            if local.starts_failed >= 3:
                return f'the free version could not start on this computer: {start_words(failed)}'[:260]
            if not local.preparing:
                threading.Thread(target=local.prepare, args=(row,), daemon=True).start()
            if failed:
                return f'the free version did not start ({start_words(failed)}); it is being tried again'[:260]
            doing = local.starting()
            return f'the free version is still starting ({doing}): the next battle is played' if doing else 'the free version is still starting: the next battle is played'
        try:
            self.active = local.open_battle(row)
            return ''
        except Exception as error:
            kind = type(error).__name__
            if kind == 'Banned':
                local.key_off(getattr(error, 'wipe', False) is True)
                return self.BANNED_WHY
            self.told.append(f'free version: not opened for this battle ({kind}: {str(error)[:100]})')
            if kind == 'Refused':
                return 'our server did not allow this battle'
            if local.runner is None:
                threading.Thread(target=local.prepare, args=(row,), daemon=True).start()
                return 'the free version is starting again: the next battle is played'
            return 'the free version could not be opened: stop and start the consoles'

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **more):
        self._shell_back()
        self.last_seen = None
        self.server.start_battle(our_deck, opponent_deck, actor_owner, observation, initial_elixir, **more)
        if self._server_plays():
            self.battle_args = (our_deck, opponent_deck, actor_owner, observation, initial_elixir, more)
            self.times, self.fails, self.active = ([], 0, None)
            self.lease = {'at': None, 'pending': None}
            self.playing = True
            self.where = 'none'
            self._ask_server()
            return
        super().start_battle(our_deck, opponent_deck, actor_owner, observation, initial_elixir, **more)
        if self.where != 'local':
            self._through_server(self.why)

    def _server_plays(self) -> bool:
        return bool(self.SERVER_FIRST and free_server().get('model'))

    def _ask_server(self) -> bool:
        self.asked_at = time.time()
        if self._through_server(self.WINDOWS_WHY):
            return True
        self.where, self.why = ('none', self.SERVER_BUSY)
        return False

    def see(self, frame: dict, plays: list, queue: list | None=None) -> None:
        self.last_seen = (frame, plays, queue)
        super().see(frame, plays, queue)

    def decide(self, observation):
        if self.where == 'none' and self.playing and (self.battle_args is not None) and self._server_plays() and (time.time() - self.asked_at >= self.ASK_AGAIN_S):
            self._ask_server()
        return super().decide(observation)

    def _shell_back(self) -> None:
        shell = self.__dict__.get('shell')
        if shell is not None and self.server is not shell:
            object.__setattr__(self, 'server', shell)

    def _through_server(self, why: str) -> bool:
        if not why or why.startswith(self.NOT_FOR_SERVER) or self.battle_args is None:
            return False
        offer = free_server()
        if not offer.get('model'):
            return False
        shell = self.__dict__.setdefault('shell', self.server)
        try:
            import remote_play
            head = self.model.split(':', 1)[0] + ':' if ':' in str(self.model) else ''
            backup = remote_play.RemotePlayRunner(f"{head}{offer['model']}{remote_play.MS.REMOTE}", info=offer.get('info') or {})
            for name in ('sample', 'fast_reaction'):
                if hasattr(shell, name):
                    setattr(backup, name, getattr(shell, name))
            deck, opponent, side, observation, elixir, more = self.battle_args
            backup.start_battle(deck, opponent, side, observation, elixir, **more)
            if self.last_seen is not None:
                backup.see(*self.last_seen)
        except Exception as error:
            self.told.append(f'free version: our server did not take this battle ({type(error).__name__}: {str(error)[:100]})')
            self.why = f'{why}; and our server could not take it right now'
            return False
        object.__setattr__(self, 'server', backup)
        self.where, self.why = ('server', why)
        self.told.append(f'this battle is played by {FREE_NAME} through our server: {why}')
        return True

    def _to_server(self, why: str) -> None:
        super()._to_server(why)
        self._through_server(why)
        if why == self.SAY_STOPPED:
            local = self.local
            local.stop()
            try:
                row = local.row(self.model)
                if row is not None:
                    threading.Thread(target=local.prepare, args=(row,), daemon=True).start()
            except Exception:
                pass

    def _slow(self, median: float) -> None:
        if median > FREE_SLOW_MS and (not self.local.said_slow):
            self.local.said_slow = True
            self.told.append(f'this computer is slow for the free version ({median:.0f} ms a decision): plays may land late')

    def end_battle(self) -> None:
        if self.where == 'local' and self.active is not None:
            super().end_battle()
        elif self.where == 'server':
            try:
                self.server.end_battle()
            except Exception as error:
                self.told.append(f"free version: the battle's end did not reach our server ({type(error).__name__})")
        self.playing = False
        self.where = 'none'
        self.last_seen = None
        self._shell_back()

class Fetch:
    ROOM = 1.6

    def __init__(self, root: Path | None=None, file_client=None):
        self.root = Path(root) if root is not None else home()
        self.file_client = file_client
        self.state, self.problem = ('idle', '')
        self.done = self.total = 0
        self.stop = False
        self.thread = None
        self.checked = {'at': 0.0, 'sha': '', 'here': False}

    def _assets(self, fetch=None) -> Assets:
        return Assets(self.root, fetch=fetch)

    def missing(self, row: dict) -> list:
        out, assets = ([], self._assets())
        for kind in ('runtime', 'code'):
            if not assets.ready(kind, row[kind]):
                out.append((kind, int(row[kind]['size'])))
        try:
            have = self.file_client(row, None).have_file()
        except Exception:
            have = False
        if not have:
            out.append(('file', int(row['file']['size'])))
        return out

    def here(self, row: dict) -> bool:
        seen, now = (self.checked, time.time())
        if seen['sha'] == row['file']['sha256'] and (seen['here'] or now - seen['at'] < 5.0):
            return seen['here'] and all((self._assets().ready(k, row[k]) for k in ('runtime', 'code')))
        here = not self.missing(row)
        self.checked = {'at': now, 'sha': row['file']['sha256'], 'here': here}
        return here

    def percent(self) -> int:
        return min(99, int(100 * self.done / self.total)) if self.total else 0

    def megabytes(self, row: dict) -> int:
        return sum((size for _, size in self.missing(row))) // (1 << 20)

    def start(self, row: dict, again: bool=False) -> bool:
        if self.thread is not None and self.thread.is_alive():
            return False
        self.state, self.problem, self.stop, self.done = ('running', '', False, 0)
        self.checked = {'at': 0.0, 'sha': '', 'here': False}
        self.thread = threading.Thread(target=self._run, args=(row, again), daemon=True)
        self.thread.start()
        return True

    def cancel(self) -> None:
        self.stop = True

    def _run(self, row: dict, again: bool) -> None:

        def tick(n: int) -> None:
            self.done += n
        try:
            if again and self.root.name == FOLDER and (not self.root.is_symlink()):
                for kind in ('runtime', 'code'):
                    shutil.rmtree(self._assets().folder(kind, row[kind]), ignore_errors=True)
            todo = self.missing(row)
            self.total = sum((size for _, size in todo))
            self.root.mkdir(parents=True, exist_ok=True)
            room = shutil.disk_usage(self.root).free
            if room < self.total * self.ROOM + (500 << 20):
                raise OSError(f'not enough free disk space ({room // (1 << 20)} MB free)')
            fetch = lambda url, to, size: Assets._download(url, to, size, None, tick, lambda: self.stop)
            assets = self._assets(fetch)
            for kind, _ in todo:
                if kind == 'file':
                    self.file_client(row, lambda url, to: fetch(url, to, int(row['file']['size']))).ensure_file()
                else:
                    assets.ensure(kind, row[kind])
            self.state = 'done'
        except Cancelled:
            self.state = 'idle'
        except Exception as error:
            if self.stop:
                self.state = 'idle'
            else:
                self.state, self.problem = ('failed', f'{type(error).__name__}: {str(error)[:120]}')
        finally:
            for part in (*self.root.glob('*.part'), *self.root.glob('*/*.part')):
                part.unlink(missing_ok=True)

def free_shell(model: str, info: dict | None=None):
    import remote_play

    class Shell(remote_play.RemotePlayRunner):
        update = 'on this computer'

        def _post(self, request: dict, timeout: float) -> dict:
            return {}

        def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **_):
            self.side = int(actor_owner)
            self.opponent_seen = set()
            self.playing_as = ''
            self.own_deck, self.game_mode = ([], None)
            self.battle_id = self._battle_now()

        def end_battle(self) -> None:
            self.last_result = None

        def decide(self, observation):
            return []
    info = info if isinstance(info, dict) else {}
    numbers = {k: int(info[k]) for k in ('target_delay', 'first_decision_tick', 'decision_ticks') if isinstance(info.get(k), int) and (not isinstance(info.get(k), bool)) and (0 <= info[k] <= 200)}
    return Shell(model, info=numbers)

def free_runner(MS, model: str):
    status = getattr(MS.HELLO, 'subscription', None) or {}
    if status.get('free') is not True:
        return None
    local = for_console(MS)
    row = local.row(model) if local is not None else None
    return LocalOnlyRunner(free_shell(model, ((row or {}).get('raw') or {}).get('info')), local, model)

def wrap(server_runner, model: str, local: Local | None):
    if local is None or platform() == 'mac-intel':
        return server_runner
    return LocalFirstRunner(server_runner, local, model)

def as_json(local: Local, model: str) -> str:
    row = local.row(model)
    return json.dumps({'offered': row is not None, 'here': bool(row and local.here(row)), 'preparing': local.preparing, 'problem': local.problem, 'slow': local.slow, 'runner': local.runner is not None})
CURRENT: Local | None = None

def dev_paths() -> dict | None:
    python, code = (os.environ.get('CLASHAI_LOCAL_PYTHON'), os.environ.get('CLASHAI_LOCAL_CODE'))
    if python and code and Path(python).is_file() and (Path(code) / CODE_ENTRY).is_file():
        return {'python': python, 'code': code}
    return None

def release_key() -> str:
    for module in list(sys.modules.values()):
        config = getattr(module, 'CONFIG', None)
        if isinstance(config, dict) and isinstance(config.get('release_key'), str) and config['release_key']:
            return config['release_key']
    try:
        return (Path(__file__).resolve().parents[1] / 'update-key.pub').read_text().strip()
    except Exception:
        return ''

def for_console(MS) -> Local | None:
    global CURRENT
    if CURRENT is not None:
        return CURRENT
    status = lambda: getattr(MS.HELLO, 'subscription', None) or {}
    if not status().get('local') and status().get('free') is not True:
        return None
    if guest():
        CURRENT = Local(status=status, key_client=lambda row: PlainFile(row['raw'], home() / 'model'))
        return CURRENT

    def key_client(row: dict):
        import local_client
        server = MS.SERVERS.configured()[0]

        def post(url, headers, body, timeout=8.0):
            path = '/' + str(url).split('://', 1)[-1].split('/', 1)[-1]
            try:
                reply, _ = MS._call(server, path, body, {**headers, 'Content-Type': 'application/json'}, timeout)
                return (200, reply)
            except MS.HTTPError as refused:
                return (refused.code, refused.body)
        return local_client.LocalModel(server['url'], server.get('key', ''), MS.device_id(), row['raw'], home() / 'model', post=post, fetch=lambda url, to: Assets._download(url, to, int(row['file']['size'])), release_key=release_key() or 'none')

    def verify(raw: dict) -> bool:
        try:
            import local_client
            key = release_key()
            return bool(key) and local_client.verify_row(raw, key) is True
        except Exception:
            return False
    CURRENT = Local(status=status, key_client=key_client, dev=dev_paths(), verify=verify)
    return CURRENT

def key_off(wipe_marked: bool=False) -> int:
    local = CURRENT
    if local is not None:
        return local.key_off(wipe_marked)
    return wipe() if wipe_marked else 0
