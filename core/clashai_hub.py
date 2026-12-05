from __future__ import annotations
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'mac012'))
import win_stdin
import clashai_devices as D
SETTINGS = ROOT / 'build' / 'app_settings.json'
OFFICIAL_LINE = 'Official Clash AI: discord.gg/clashai · clashais.com · 1 week $30 · 1 month $70 · Official reseller: gengerxxo (channel #reseller-shop there).'
TARGETS = (1, 2, 3, 5, 10, 20, 50, 100, 200, 500)
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))
GEMS = (('off', 'Stop and tell me (a restart costs gems)'), ('all', 'Restart it with my gems, until I stop Play again'), ('total', 'Restart it with my gems, up to a total'))
GEM_MODES = [m for m, _ in GEMS]
GEM_TOTALS = (100, 200, 300, 500, 1000, 2000, 5000, 10000)
AUTO = (('off', 'Off: I start each battle'), ('games', 'Play a number of games, then stop'), ('wins', 'Win a number of games, then stop'), ('nonstop', 'Keep playing without stopping'), ('clan', 'Clan friendly battles (mirror)'))
CAN = 'pay'
STATUS_ONLY = ('early', 'offers', 'notices', 'moves', 'switches', 'renew', 'player_places', 'any_mode')

def any_mode(sub) -> bool:
    sub = sub if isinstance(sub, dict) else {}
    switches = sub.get('switches')
    return sub.get('any_mode') is True or (isinstance(switches, dict) and switches.get('any_mode') is True)


def console_get(port: int, path: str, query: dict | None=None, timeout: float=0.8):
    url = f'http://127.0.0.1:{port}{path}' + (f'?{urllib.parse.urlencode(query)}' if query else '')
    try:
        with LOCAL.open(url, timeout=timeout) as reply:
            return json.loads(reply.read() or b'null')
    except Exception:
        return None

def same_folder(folder) -> bool:
    try:
        return bool(folder) and Path(folder).resolve() == ROOT
    except OSError:
        return False

def load_devices() -> list[dict]:
    try:
        devices = json.loads((ROOT / 'devices.json').read_text())['devices']
    except (OSError, ValueError, KeyError):
        devices = [{'mumu': 0, 'name': 'Device 1', 'console': 8851}]
    return [{**d, 'reachable': False, 'mode': 'off', 'model': None, 'models': [], 'in_battle': False, 'warnings': []} for d in devices]
MAINT_TEXT = 'Clash AI is being updated. A battle that is running now is played to the end. Please do not start a new battle: the bot cannot play it during the break. Everything goes on by itself afterwards.'

def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f'{seconds // 60}:{seconds % 60:02d}'

def connection_words(trips: list, kept: bool=True) -> str:
    got = sorted((t for t in trips if t is not None))
    lost = len(trips) - len(got)
    if not got:
        return 'Connection check: our server did not answer at all. Check your internet; if other sites work, it is on our side and we know.'
    if len(got) > 2:
        got_core = got[1:]
    else:
        got_core = got
    mid, worst = (got_core[len(got_core) // 2], got_core[-1])
    if not kept:
        verdict = f'our server answers ({mid:.0f} ms to connect and ask each time; a move in a battle is quicker than that)'
    elif mid < 110:
        verdict = f'good ({mid:.0f} ms to our server and back)'
    elif mid < 150:
        verdict = f'fine ({mid:.0f} ms to our server and back): a little far from our server, the odd move may come late'
    else:
        verdict = f'slow ({mid:.0f} ms to our server and back): some moves will come late. Most of it is the distance to our server, which nothing on your computer changes; a VPN turned off and a cable in place of Wi-Fi are what can help'
    extra = []
    if lost:
        extra.append(f'{lost} of {len(trips)} tries got no answer: your connection drops')
    if worst > max(3 * mid, 300):
        extra.append(f'it is uneven (the slowest try took {worst:.0f} ms): a cable in place of Wi-Fi and no downloads help')
    told = 'Connection check: ' + verdict + ('. ' + '; '.join(extra) if extra else '') + '.'
    if kept:
        told += ' This is the bare trip; a whole move in a battle takes a little longer, and the Speed line there shows it.'
    return told

def ping_trips(loader, tries: int=20, gap: float=0.15, timeout: float=4.0, sleep=time.sleep) -> tuple:
    from urllib.parse import urlsplit
    try:
        server = str(loader.CONFIG.get('server', '')).rstrip('/')
        url = urlsplit(server)
        sent = {'X-Device': loader.device_id(), 'X-Platform': loader.CONFIG.get('platform', 'win' if sys.platform == 'win32' else 'mac'), 'Connection': 'keep-alive'}

        def opened():
            return loader.connection(url, timeout, loader.ROUTE['via'], loader._context() if url.scheme == 'https' else None)
        conn = opened()
    except Exception:
        conn = None
    trips, reopened = ([], False)
    if conn is None:
        for _ in range(tries):
            started = time.perf_counter()
            try:
                loader.call('/ping', timeout=timeout)
                trips.append((time.perf_counter() - started) * 1000)
            except Exception:
                trips.append(None)
            sleep(gap)
        return (trips, False)
    for _ in range(tries):
        started = time.perf_counter()
        try:
            if conn is None:
                conn = opened()
                started = time.perf_counter()
            conn.request('GET', '/ping', headers=sent)
            reply = conn.getresponse()
            reply.read()
            trips.append((time.perf_counter() - started) * 1000 if reply.status < 500 else None)
        except Exception:
            trips.append(None)
            try:
                conn.close()
            except Exception:
                pass
            conn = None
            if reopened:
                trips += [None] * (tries - len(trips))
                break
            reopened = True
        sleep(gap)
    try:
        if conn is not None:
            conn.close()
    except Exception:
        pass
    return (trips, True)
ARM_WINDOW = 120.0

def fresh_refusal(servers: dict) -> bool:
    return bool((servers or {}).get('refusal'))
STATUS_STUCK_TOLD = 3
STATUS_SLOW = 'The check with our server is slow right now (your internet, or a VPN?). Clash AI tries again by itself.'
REPAIR_GRACE = 90.0
REPAIRING = {'201': 'the emulator is not answering: reconnecting by itself...', '203': 'Clash Royale is not open on the emulator: opening it...', '204': 'the game cannot be read right now: reconnecting by itself...'}
SLOW = 'Running a little slow right now.'
SHOWN_NAMES = {'Normal Model': 'Advanced', 'Top Model': 'Pro'}

def FREE_WINDOWS() -> bool:
    return sys.platform == 'win32'

def short(model: str | None) -> str:
    name = (model or '').removeprefix('policy:').removesuffix('@remote')
    if name.startswith('Top ') and name not in SHOWN_NAMES:
        return 'Pro ' + name[4:]
    return SHOWN_NAMES.get(name, name)

class Reporter:
    PER_HOUR = 15
    RETRY = 30.0

    def __init__(self, send):
        self.send = send
        self.cond = threading.Condition()
        self.queue: list = []
        self.sent: list = []
        self.hold_until = 0.0
        self.thread = None

    def add(self, where: str, text: str) -> None:
        with self.cond:
            self.queue.append((where, text))
            del self.queue[:-40]
            self.cond.notify_all()
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, daemon=True, name='reports')
                self.thread.start()

    def left(self) -> int:
        now = time.time()
        self.sent = [t for t in self.sent if now - t < 3600]
        return 0 if now < self.hold_until else self.PER_HOUR - len(self.sent)

    @staticmethod
    def merge(items: list) -> tuple:
        share = max(300, 5600 // max(1, len(items)))
        text = '\n'.join((f'== {where}\n{body[-share:]}' for where, body in items))
        return (f"{len(items)} reports in one (the hour's limit): " + '; '.join((w for w, _ in items))[:60], text)

    def flush(self) -> bool:
        with self.cond:
            items, self.queue = (self.queue, [])
        if not items:
            return True
        budget = self.left()
        if budget <= 0:
            items = [self.merge(items)] if len(items) > 1 else items
            with self.cond:
                self.queue[:0] = items
            return False
        if len(items) > budget:
            items = items[:budget - 1] + [self.merge(items[budget - 1:])]
        for n, (where, text) in enumerate(items):
            code = self.send(where, text)
            if code == '':
                self.sent.append(time.time())
                continue
            if code in ('131', '119'):
                if code == '119':
                    self.hold_until = time.time() + 600
                with self.cond:
                    self.queue[:0] = items[n:]
                return False
        return True

    def _loop(self) -> None:
        while True:
            with self.cond:
                while not self.queue:
                    self.cond.wait()
            time.sleep(0.5)
            if not self.flush():
                time.sleep(self.RETRY)

    def now(self, where: str, text: str, timeout: float=8.0) -> None:
        with self.cond:
            items, self.queue = (self.queue + [(where, text)], [])
        item = self.merge(items) if len(items) > 1 else items[0]
        worker = threading.Thread(target=lambda: self.send(*item), daemon=True)
        worker.start()
        worker.join(timeout)

def render(items: list) -> str:
    lines = []
    for it in items:
        kind, ident, enabled, value, text, *rest = (*it, '')[:6] if len(it) < 6 else it
        if kind == 'gap':
            continue
        line = f'[{kind}] {text}'
        if kind == 'choice' and rest and isinstance(rest[0], (list, tuple)):
            options = list(rest[0])
            chosen = options[int(value)] if str(value).isdigit() and int(value) < len(options) else value
            line += f" = {chosen}  (of: {' | '.join(map(str, options))[:300]})"
        elif kind == 'check':
            line += ' = ' + ('on' if value == '1' else 'off')
        if kind in ('button', 'choice', 'check', 'input') and (not enabled):
            line += '  (greyed out)'
        lines.append(line)
    return '\n'.join(lines)

class Hub:

    def __init__(self, loader):
        self.loader = loader
        self.lock = threading.Lock()
        self.devices = load_devices()
        self.consoles: dict = {}
        self.task, self.task_lines = ('', [])
        self.sub: dict = {}
        self.checking = True
        self.link_error = ''
        self.switch_error = ''
        self.status_error = ''
        self.mumu_devices: list[dict] = []
        self.wrong_screen: list[dict] = []
        self.mumu_at = 0.0
        self.warnings: list[str] = []
        self.messages: list[str] = []
        self.dismissed: set = set()
        self.restart = False
        self.window = None
        self.redeeming, self.redeem_note, self.redeem_error = (False, '', '')
        self.reporter = Reporter(self._send_report)
        self.task_since = 0.0
        self.screen_sent: dict = {}
        self.errors_since: dict = {}
        self.worker = None
        self.notes: list[str] = []
        self.start_failed, self.retries = (False, 0)
        self.fix_lock = threading.Lock()
        self.net_checking = False
        try:
            saved = json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            saved = {}
        self.fast_reaction = bool(saved.get('fast_reaction', True))
        self.auto_mode = saved.get('auto_mode', 'off')
        self.auto_target = int(saved.get('auto_target', 10))
        was = saved.get('gem_restart', 'off')
        self.gem_restart = was if was in ('off', 'all', 'total') else 'all' if was is True else 'off'
        self.gem_total = int(saved.get('gem_total', 500))
        self.gem_spent = max(0, int(saved.get('gem_spent', 0) or 0))
        self.gem_seen: dict = {}
        self.chosen = {int(k): v for k, v in (saved.get('chosen') or {}).items()}
        self.claimed = {str(x) for x in saved.get('claimed') or []}
        self.days_seen = saved.get('days_seen') if isinstance(saved.get('days_seen'), dict) else None
        self.inbox = [dict(x) for x in saved.get('inbox') or [] if isinstance(x, dict)][-10:]
        self.read_notices: set = {str(x.get('id')) for x in self.inbox}
        self.page = None
        import alerts as AL
        self.alerts = AL.Alerts(saved.get('alert_webhook') or '')
        self.alert_note = ''
        self.user_reports: dict = {}
        self.report_note, self.report_note_at, self.reporting = ('', 0.0, False)
        self.ended_seen: set = set()

    def save(self) -> None:
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps({'fast_reaction': self.fast_reaction, 'auto_mode': self.auto_mode, 'auto_target': self.auto_target, 'chosen': self.chosen, 'gem_restart': self.gem_restart, 'gem_total': self.gem_total, 'gem_spent': self.gem_spent, 'claimed': sorted(getattr(self, 'claimed', ()))[-50:], 'inbox': list(getattr(self, 'inbox', ()))[-10:], 'days_seen': getattr(self, 'days_seen', None), 'alert_webhook': getattr(getattr(self, 'alerts', None), 'url', '')}))
        except OSError:
            pass

    @property
    def any_running(self) -> bool:
        return any((p.poll() is None for p in self.consoles.values()))

    @property
    def needs_binding(self) -> bool:
        return bool(self.sub.get('needs_binding')) and (not self.sub.get('code'))

    def background(self, work) -> None:
        threading.Thread(target=work, daemon=True).start()

    def check_status(self) -> None:
        try:
            token = self.loader._license().get('token') or ''
            if token and token == getattr(self, 'free_dead', '') and (not self.free_again()):
                return
            token = self.loader._license().get('token') or ''
            body, _ = self.loader.call('/status', headers={'X-Key': token, 'X-Version': self.version(), 'X-Can': CAN}, timeout=15)
            value = json.loads(body)
        except self.loader.Refused as refused:
            if self.maint_kept(refused.code):
                return
            if refused.code in ('101', '102', '103', '110', '142') and str(token).startswith('g1.'):
                if self.free_again():
                    return self.check_status()
                return
            if refused.code == '131':
                self.check_net()
            value = {'code': refused.code, 'refusal': self.explain(refused.code)}
            if refused.code == '110':
                value = self.free_ended(True, (self.sub or {}).get('license')) or value
        except Exception:
            if self.maint_kept('199'):
                return
            self.report('status')
            with self.lock:
                self.status_error = '199'
            return
        home = value.get('home') if isinstance(value, dict) else None
        if home and getattr(self.loader, 'set_home', None):
            self.loader.set_home(home)
        if not (getattr(self.loader, 'HOME', None) or {}).get('url'):
            self.write_servers(value.get('backup_servers') if isinstance(value, dict) else None)
        fixes = value.pop('fixes', None) if isinstance(value, dict) else None
        if fixes:
            self.background(lambda: self.remote_fixes(fixes))
        if isinstance(value, dict) and (not value.get('code')) and (value.get('ended') is not True):
            self.free_ended(False)
        if isinstance(value, dict) and value.get('guest') is True:
            self.free_keep()
        self.free_server_note(value if isinstance(value, dict) else {})
        with self.lock:
            if isinstance(value, dict) and (not value.get('code')):
                self.status_maint = (value.get('maintenance') or None, time.time())
                if value.get('maintenance'):
                    self.maint_ok_at = time.time()
            self.sub, self.checking, self.status_error = (value, False, '')
            self.status_stuck, self.status_soft = (0, '')

    def write_servers(self, backups) -> None:
        main = str(self.loader.CONFIG.get('server', '')).rstrip('/')
        if not main or backups is None:
            return
        want = {'servers': [{'url': main, 'cert': 'server-cert.pem'}] + [{'url': str(u).rstrip('/'), 'cert': 'server-cert.pem', 'backup': True} for u in backups if u != main]}
        path = ROOT / 'servers.json'
        try:
            if json.loads(path.read_text()) == want:
                return
        except (OSError, ValueError):
            pass
        try:
            path.write_text(json.dumps(want, indent=2))
        except OSError:
            pass

    def explain(self, code) -> str:
        if str(code) == '115':
            places = (self.sub or {}).get('max_consoles')
            return 'Error 115: ' + (f'all {places} console places' if places else 'every console place') + ' of your subscription are in use right now. A console you just closed or restarted keeps its place for up to a minute: Clash AI tries again by itself. If you really run more consoles than your subscription has places, close one.'
        said = getattr(self.loader, 'explain', None)
        return said(str(code)) if said else self.loader.words(str(code))

    def say(self, text: str) -> str:
        if str(text or '').endswith(SLOW):
            return str(text)[:-len(SLOW)] + self.explain('207')
        found115 = re.match('(.*?)Error 115\\b', str(text or ''), re.S)
        if found115:
            return found115.group(1) + self.explain('115')
        found = re.fullmatch('(.*?)Error (\\d{3})', str(text or '').strip(), re.S)
        if not found:
            return text
        answer = self.explain(found.group(2))
        return found.group(1) + answer if answer != f'Error {found.group(2)}' else text

    def check_net(self) -> None:
        why = getattr(self.loader, 'why_131', None)
        if why is None or self.net_checking:
            return
        self.net_checking = True

        def work():
            try:
                kind = why()
                if kind == 'switched':
                    self.last_status = 0.0
                elif kind == 'down':
                    with self.reporter.cond:
                        self.reporter.queue[:] = [(w, t) for w, t in self.reporter.queue if not w.startswith(self.OUTAGE_REPORTS) and (not (w.startswith('screen:') and self.outage_text(w)))]
            except Exception:
                self.report('server check')
            finally:
                self.net_checking = False
        self.background(work)

    def server_down(self) -> bool:
        down = getattr(self.loader, 'server_down', None)
        try:
            return bool(down and down())
        except Exception:
            return False
    OUTAGE_REPORTS = ('start: 237', 'start: no check-in', 'status check stuck', 'check-in')

    @staticmethod
    def outage_text(text: str) -> bool:
        return 'Error 131' in text

    @staticmethod
    def version() -> str:
        try:
            return (ROOT / 'VERSION').read_text().strip()
        except OSError:
            return '0'

    def console_probes(self) -> None:
        self.console_probe()
        self.console_probe(late=True)

    def console_probe(self, late: bool=False) -> None:
        import subprocess
        loader = self.loader
        config = json.dumps({**loader.CONFIG, 'mode': 'run', 'target': 'clashai_probe.py', 'argv': ['thread'] if late else [], 'numpy_first': not late}).encode()
        python = sys.executable
        started = time.time()
        process = subprocess.Popen([python, '-I', '-c', loader.BOOT], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd=str(ROOT), creationflags=D.NO_WINDOW)
        for part in (loader.SOURCE, config, loader.ARCHIVE[0]):
            process.stdin.write(b'%d\n' % len(part) + part)
        process.stdin.flush()
        err: list = []
        reader = threading.Thread(target=lambda: err.append(process.stderr.read()), daemon=True)
        reader.start()
        try:
            process.wait(timeout=120)
            head = f'exit {process.returncode} in {time.time() - started:.1f} s'
        except subprocess.TimeoutExpired:
            process.kill()
            head = 'STILL LOADING after 120 s'
        reader.join(10)
        try:
            process.stdin.close()
        except OSError:
            pass
        where = 'console probe' + (' (numpy late, in a thread)' if late else '')
        if process.returncode == 0 and time.time() - started < 30:
            self.notes.append(f'{where}: {head}')
            return
        self.report(where, head + '\n' + (err[0] if err else b'').decode(errors='replace')[-5000:])

    def numpy_check(self) -> None:
        import subprocess
        python = sys.executable
        if python.lower().endswith('pythonw.exe'):
            python = python[:-11] + 'python.exe'
        tests = {'plain': 'import numpy', 'stdin-read': 'import sys,threading,time;threading.Thread(target=sys.stdin.buffer.read,daemon=True).start();time.sleep(0.5);import numpy', 'thread': 'import threading;t=threading.Thread(target=lambda: __import__("numpy"));t.start();t.join()'}
        lines = []
        for name, code in tests.items():
            started = time.time()
            try:
                done = subprocess.run([python, '-I', '-c', code], stdin=subprocess.PIPE if name == 'stdin-read' else subprocess.DEVNULL, capture_output=False, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60, creationflags=D.NO_WINDOW)
                lines.append(f"{name}: exit {done.returncode} in {time.time() - started:.1f} s {done.stderr.decode(errors='replace')[-300:]}")
            except subprocess.TimeoutExpired:
                lines.append(f'{name}: STILL LOADING after 60 s')
            except Exception as error:
                lines.append(f'{name}: {type(error).__name__}: {error}')
        try:
            av = subprocess.run(['powershell', '-NoProfile', '-Command', 'Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | ForEach-Object displayName'], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=D.NO_WINDOW).stdout.strip()
        except Exception:
            av = '?'
        import platform
        self.report('numpy check', '\n'.join(lines) + f"\nantivirus: {av or 'none listed'}\nwindows: {platform.platform()}\ncpus: {os.cpu_count()}")

    def report(self, where: str, text: str='') -> None:
        import traceback
        if self.server_down() and where.startswith(self.OUTAGE_REPORTS):
            return
        self.reporter.add(where, text or traceback.format_exc())

    def _send_report(self, where: str, text: str) -> str:
        if self.free_guest() and (self.sub or {}).get('reports') is not True:
            return ''
        try:
            token = self.loader._license().get('token') or ''
            from privacy import private_paths
            body = json.dumps({'where': private_paths(where), 'error': private_paths(text)[-6000:], 'version': self.version()}).encode()
            answer, _ = self.loader.call('/report', body, {'X-Key': token, 'Content-Type': 'application/json'}, timeout=10)
            try:
                self.report_number = json.loads(answer or b'{}').get('report')
            except (ValueError, AttributeError):
                self.report_number = None
            return ''
        except self.loader.Refused as refused:
            return str(refused.code)
        except Exception:
            return '131'
    STUCK = 60.0

    def screen_text(self, items: list) -> str:
        step = D.STEP.get('text') or ''
        lines = ['What the window shows:', render(items), '', f"Task: {self.task or '-'}" + (f' (for {time.time() - self.task_since:.0f} s)' if self.task else ''), f"Step: {step or '-'}" + (f" (for {time.time() - D.STEP.get('since', 0):.0f} s)" if step else '')]
        if D.FIXES:
            lines += ['Repairs tried:'] + [f'  {f}' for f in D.FIXES[-12:]]
        if self.notes:
            lines += ['Notes:'] + [f'  {n}' for n in self.notes[-6:]]
            self.notes.clear()
        worker = self.worker
        if self.task and worker is not None and worker.is_alive():
            import traceback
            frame = sys._current_frames().get(worker.ident)
            if frame is not None:
                lines += ['Start thread at:', ''.join(traceback.format_stack(frame)[-8:])]
        return '\n'.join(lines)

    def screen_watch(self) -> None:
        now = time.time()
        with self.lock:
            items = self.view()
            task = self.task
            down = self.server_down()
            shown = {it[4] for it in items if it[0] in ('error', 'warn') and it[4] and (it[1] != 'maint') and (not self.outage_text(it[4])) and (not (down and 'Error 237' in it[4]))}
            for text in list(self.errors_since):
                if text not in shown:
                    del self.errors_since[text]
            for text in shown:
                self.errors_since.setdefault(text, now)
            kinds = {it[4]: it[0] for it in items}
            steady = tuple(sorted((t for t, since in self.errors_since.items() if now - since >= (20 if kinds.get(t) == 'warn' else 2))))
            state = where = None
            if task and now - self.task_since > self.STUCK:
                state = ('stuck', task, D.STEP.get('text'))
                where = f'screen: "{task}" for {now - self.task_since:.0f} s'
            elif steady:
                state = ('error', steady)
                where = 'screen: ' + ' / '.join(steady)[:70]
            if state is None or now - self.screen_sent.get(state, -1000000000.0) < 1800:
                return
            if state[0] == 'stuck' and sum((1 for k in self.screen_sent if k[:2] == state[:2])) >= 3:
                return
            self.screen_sent[state] = now
            text = self.screen_text(items)
        self.report(where, text)

    def set_task(self, task: str) -> None:
        if task != self.task:
            self.task, self.task_since = (task, time.time())
    IDLE_TOLD = (180.0, 900.0)

    def idle_watch(self) -> None:
        with self.lock:
            if self.any_running or self.task:
                self.ever_started = True
            told = getattr(self, 'idle_told', 0)
            if getattr(self, 'ever_started', False) or told >= len(self.IDLE_TOLD):
                return
            opened = getattr(self, 'opened_at', None)
            if opened is None:
                self.opened_at = opened = time.time()
            if time.time() - opened < self.IDLE_TOLD[told]:
                return
            self.idle_told = told + 1
            items = self.view()
            text = self.screen_text(items)
            mumu = len(self.mumu_devices)
            linked = not self.needs_binding
        self.report(f"window: open {int(self.IDLE_TOLD[told] // 60)} min, no console started [{('no emulator found' if not mumu else 'emulators found')}; {('linked' if linked else 'no player linked')}]", text)

    def early_items(self) -> list:
        if 'early' not in (self.sub or {}):
            return []
        on = bool(self.sub.get('early'))
        items = [('check', 'early', not getattr(self, 'early_busy', False), '1' if on else '0', 'Early access: get new versions first')]
        if on:
            items.append(('muted', 'earlyh', 1, '', 'You get each new version a few days before everyone else. If something is off, press "Something wrong?" and tell us: that is what early access is for. You can switch it off any time.'))
        if getattr(self, 'early_note', ''):
            items.append(('text', 'earlyn', 1, '', self.early_note))
        return items

    def set_early(self, on: bool) -> None:
        self.early_busy, self.early_note = (True, '')
        try:
            token = self.loader._license().get('token') or ''
            self.loader.call('/early', json.dumps({'on': bool(on)}).encode(), {'X-Key': token, 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=15)
            with self.lock:
                self.sub = {**self.sub, 'early': bool(on)}
            self.early_note = 'Early access is on: the next new version reaches you first, at an app start.' if on else 'Early access is off: you get new versions with everyone else.'
        except Exception:
            self.early_note = 'That could not be changed right now. Try again in a minute.'
        finally:
            self.early_busy = False

    def maintenance(self) -> dict | None:
        notice = (self.sub or {}).get('maintenance')
        if not notice:
            self.maint_heard = self.maint_first = None
            return None
        if getattr(self, 'maint_first', None) is None:
            self.maint_first = time.time()
        heard = getattr(self, 'maint_heard', None)
        key = (notice.get('since'), notice.get('starts_in_s'), notice.get('left_s'))
        if heard is None or heard[0] != key:
            self.maint_heard = heard = (key, time.time())
        return {**notice, 'heard_at': heard[1]}

    def maintenance_items(self) -> list:
        notice = self.maintenance()
        if not notice:
            return []
        passed = time.time() - notice['heard_at']
        starts, left = (notice.get('starts_in_s'), notice.get('left_s'))
        items = [('head', 'mainth', 1, '', 'Maintenance break'), ('warn', 'maint', 1, '', notice.get('message') or MAINT_TEXT)]
        if isinstance(starts, (int, float)) and starts - passed > 0:
            items.append(('text', 'maintt', 1, '', f'The break starts in {clock(starts - passed)}.'))
        elif isinstance(left, (int, float)) and left - passed > 0:
            items.append(('text', 'maintt', 1, '', f'Back in about {clock(left - passed)}.'))
        elif isinstance(left, (int, float)):
            items.append(('text', 'maintt', 1, '', 'Almost done: back any moment.'))
        else:
            items.append(('text', 'maintt', 1, '', 'Usually back within 10 minutes.'))
        return items + [('gap', 'maintg', 1, '', '')]

    MAINT_LINES = ('Your current battle finishes normally.', 'Please do not start a new battle until this screen is gone.', 'Clash AI comes back by itself in a few minutes. Nothing is wrong with your key or your account.')
    MAINT_KEEP_S = 1800.0

    def maintenance_screen(self, notice: dict) -> list:
        passed = time.time() - notice['heard_at']
        starts, left = (notice.get('starts_in_s'), notice.get('left_s'))
        items = [('head', 'mainth', 1, '', 'Short maintenance break')]
        items += [('text', f'maintl{i}', 1, '', line) for i, line in enumerate(self.MAINT_LINES)]
        if str(notice.get('message') or '').strip():
            items.append(('text', 'maintmsg', 1, '', str(notice['message']).strip()[:400]))
        if isinstance(starts, (int, float)) and starts - passed > 0:
            items.append(('text', 'maintt', 1, '', f'The break starts in {clock(starts - passed)}.'))
        elif isinstance(left, (int, float)) and left - passed > 0:
            items.append(('text', 'maintt', 1, '', f'Back in about {clock(left - passed)}.'))
        elif isinstance(left, (int, float)):
            items.append(('text', 'maintt', 1, '', 'Almost done: back any moment.'))
        else:
            items.append(('text', 'maintt', 1, '', 'Usually back within 10 minutes.'))
        running = [d for d in self.devices if d.get('reachable')]
        if running:
            items.append(('gap', 'maintg', 1, '', ''))
            items += [('muted', f"maintd{d.get('console')}", 1, '', f"{d.get('name') or 'Emulator'} · " + ('Playing: this battle is finished first' if d.get('in_battle') else 'Paused for the maintenance break')) for d in running]
        first = getattr(self, 'maint_first', None) or time.time()
        items += [('gap', 'maintg2', 1, '', ''), ('muted', 'maintsince', 1, '', 'Since ' + time.strftime('%H:%M', time.localtime(first)) + '.')]
        return items + ([('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', OFFICIAL_LINE)] if OFFICIAL_LINE else [])

    def maint_kept(self, code) -> bool:
        kept = getattr(self, 'status_maint', None)
        notice = (kept[0] if kept else None) or (self.sub or {}).get('maintenance')
        if not notice or str(code) not in ('131', '199', '151', '147', '118', '119') or time.time() - getattr(self, 'maint_ok_at', 0.0) > self.MAINT_KEEP_S:
            return False
        with self.lock:
            self.status_maint = (notice, time.time())
        return True
    STATUS_FRESH_S = 90.0

    def hold_consoles(self) -> None:
        on = bool(self.maintenance())
        for d in self.devices:
            if not d.get('reachable'):
                continue
            if on and time.time() - d.get('hold_at', 0.0) > 30:
                d['hold_at'] = time.time()
                self.background(lambda port=d['console']: console_get(port, '/api/hold', {'on': '1'}))
            elif not on and d.get('hold_at'):
                d['hold_at'] = 0.0
                self.background(lambda port=d['console']: console_get(port, '/api/hold', {'on': '0'}))

    def watch_status(self) -> None:
        worker = threading.Thread(target=self.check_status, daemon=True)
        worker.start()
        worker.join(30)
        if worker.is_alive():
            import traceback
            frame = sys._current_frames().get(worker.ident)
            self.report('status check stuck 30 s', ''.join(traceback.format_stack(frame)) if frame else 'no frame')
            with self.lock:
                self.status_stuck = getattr(self, 'status_stuck', 0) + 1
                if self.status_stuck < STATUS_STUCK_TOLD:
                    self.status_soft, self.status_error = (STATUS_SLOW, '')
                else:
                    self.status_soft, self.status_error = ('', '151')
            worker.join()

    def poll(self) -> None:
        while True:
            results = [(d, console_get(d['console'], '/state', {'log': '6'})) for d in self.devices]
            self.apply(results)
            try:
                self.screen_watch()
            except Exception:
                self.report('screen watch')
            try:
                self.check_alerts()
            except Exception:
                self.report('alerts')
            try:
                self.idle_watch()
            except Exception:
                self.report('idle watch')
            try:
                with self.lock:
                    self.hold_consoles()
            except Exception:
                self.report('maintenance hold')
            if not self.any_running and time.time() - self.mumu_at > 10:
                self.mumu_at = time.time()
                try:
                    found = D.MuMu().all()
                except Exception:
                    found = []
                with self.lock:
                    self.mumu_devices = found
            wait = 10 if time.time() < getattr(self, 'buy_watch_until', 0.0) else 15 if self.status_error or not self.sub or self.task_lines or self.task or (self.sub.get('code') == '131') or self.sub.get('maintenance') else 60
            try:
                self.retry_start()
            except Exception:
                self.report('start retry')
            if time.time() - getattr(self, 'last_status', 0) > wait:
                self.last_status = time.time()
                self.watch_status()
            time.sleep(1.0)

    def check_alerts(self) -> None:
        if not self.alerts.url:
            return
        names = {d['console']: d.get('name') or f"Console {d['console']}" for d in self.devices}
        ended = []
        for port, p in list(self.consoles.items()) if not self.task else []:
            if p.poll() is not None and id(p) not in self.ended_seen:
                self.ended_seen.add(id(p))
                ended.append(names.get(port, f'Console {port}'))
        with self.lock:
            devices = [dict(d) for d in self.devices]
        down = self.server_down() or any((d.get('server_wait') for d in devices))
        self.alerts.check(down, devices, ended, auto_mode=self.auto_mode, running=self.any_running and (not self.task))

    def apply(self, results: list) -> None:
        warnings, soft = ([], [])
        with self.lock:
            for d, state in results:
                bot = (state or {}).get('bot') if isinstance(state, dict) else None
                if bot and (not (bot.get('play_only') and same_folder(bot.get('folder')))):
                    bot = None
                if not bot:
                    d['reachable'] = False
                    continue
                d.update(reachable=True, mode=bot.get('mode') or 'off', model=bot.get('model'), models=[m for m in bot.get('models') or [] if m.endswith('@remote')], in_battle=bool(state.get('ok')), warnings=list(bot.get('warnings') or []), play_note=str(bot.get('play_note') or ''), speed=dict(bot.get('speed') or {}), playing_as=str(bot.get('playing_as') or '')[:200], server_wait=bool((bot.get('autoplay') or {}).get('server_wait')), autoplay=dict(bot.get('autoplay') or {}))
                if self.gem_account(d['console'], (bot.get('autoplay') or {}).get('gems_spent')):
                    self.save()
                    for other in self.devices:
                        if other is not d and other.get('reachable'):
                            self.background(lambda port=other['console'], n=self.gem_spent: console_get(port, '/api/autoplay', {'gemsonly': str(n)}))
                seen = set()
                for w in bot.get('warnings') or []:
                    code = str(w.get('code') or '')
                    if code == '117' and w.get('text'):            # (12-01) a new game version: a calm line, never a warning
                        soft.append(f"{d['name']}: {w['text']}")
                        continue
                    if code in REPAIRING:
                        seen.add(code)
                        since = d.setdefault('repairing', {}).setdefault(code, time.time())
                        if time.time() - since < REPAIR_GRACE:
                            soft.append(f"{d['name']}: {REPAIRING[code]}")
                            continue
                    if w.get('text'):
                        warnings.append(self.say(f"{d['name']}: {w['text']}"))
                for code in [c for c in d.get('repairing') or {} if c not in seen]:
                    del d['repairing'][code]
                if bot.get('fast_reaction') is not None and bool(bot['fast_reaction']) != self.fast_reaction:
                    self.background(lambda port=d['console']: console_get(port, '/api/fast_reaction', {'on': '1' if self.fast_reaction else '0'}))
                servers = bot.get('model_servers') or {}
                sub = servers.get('subscription') or {}
                if sub.get('license'):
                    fresh = dict(sub)
                    for k in STATUS_ONLY:
                        if k not in fresh and k in (self.sub or {}):
                            fresh[k] = self.sub[k]
                    kept = getattr(self, 'status_maint', None)
                    if kept and time.time() - kept[1] < self.STATUS_FRESH_S:
                        if kept[0]:
                            fresh['maintenance'] = kept[0]
                        else:
                            fresh.pop('maintenance', None)
                    if servers.get('refusal'):
                        fresh['refusal'], fresh['code'] = (servers['refusal'], servers.get('refusal_number') or '')
                    if str(fresh.get('code') or '') == '110':
                        fresh = self.free_ended(True, fresh.get('license')) or fresh
                    self.sub, self.checking = (fresh, False)
                self.link_error = servers.get('link_error') or ''
                d['link_ask'] = str(servers.get('link_ask') or '')[:16]
                d['switch_ask'] = str(servers.get('switch_ask') or '')[:16]
                d['switch_wanted'], d['switch_done'] = (bool(servers.get('switch_wanted')), bool(servers.get('switch_done')))
                self.switch_error = str(servers.get('switch_error') or '')[:200]
                for m in servers.get('messages') or []:
                    if m.get('text') and m['text'] not in self.messages:
                        self.messages.append(m['text'])
                if self.chosen.get(d['console']) not in d['models']:
                    self.chosen[d['console']] = d['model'] if d['model'] in d['models'] else (d['models'] or [None])[0]
                if d['mode'] == 'play' and d['models'] and d.get('model') and (d['model'] not in d['models']) and (not d['in_battle']) and self.chosen.get(d['console']) and (time.time() - d.get('model_moved_at', 0.0) > 60.0):
                    d['model_moved_at'] = time.time()
                    said = f"{d['name']}: {short(d['model'])} is no longer on your key. It now plays with {short(self.chosen[d['console']])}."
                    if said not in self.messages:
                        self.messages.append(said)
                    self.set_mode(d, 'play')
                started = getattr(self, 'arm_after_start', 0.0)
                if started and time.time() - started < ARM_WINDOW and (d.get('armed_at') != started) and (d['mode'] == 'off') and d['models'] and (not state.get('ok')) and (not (self.sub or {}).get('code')) and (not fresh_refusal(servers)):
                    d['armed_at'] = started
                    self.set_mode(d, 'play')
            self.warnings, self.soft = (warnings, soft)
    START_LIMIT = 240.0
    CANCEL_WAIT = 90.0

    def remember(self, slot, changes: dict) -> None:
        with self.lock:
            if slot is None or not 0 <= slot < len(self.devices):
                return
            d = self.devices[slot]
            if 'console' in changes and changes['console'] != d['console'] and (d['console'] in self.chosen):
                self.chosen[changes['console']] = self.chosen.pop(d['console'])
            d.update(changes)
            self.save_devices()

    def save_devices(self) -> None:
        saved = []
        for d in self.devices:
            entry = {'mumu': d['mumu'], 'name': d['name'], 'console': d['console']}
            saved.append(entry)
        try:
            (ROOT / 'devices.json').write_text(json.dumps({'devices': saved}, indent=2))
        except OSError:
            pass

    def start_consoles(self) -> None:

        def work():
            lines = []

            def say(line: str) -> None:
                if 'Error ' in line:
                    lines.append(line)
                    with self.lock:
                        self.task_lines = list(lines)
            with self.lock:
                self.set_task('Starting...')
                self.task_lines = []
            wrong: list = []
            consoles: dict = {}
            for attempt in (1, 2):
                lines.clear()
                with self.lock:
                    self.task_lines, wrong[:] = ([], [])
                    devices = [{**{k: d[k] for k in ('mumu', 'name', 'console') if d.get(k) is not None}, 'slot': i} for i, d in enumerate(self.devices)]
                box: dict = {}

                def go(devices=devices, box=box):
                    try:
                        box['consoles'] = D.start(devices, self.loader, say, self.report, wrong, self.remember)
                    except D.Cancelled:
                        box['cancelled'] = True
                    except Exception:
                        self.report('start failed')
                        say(D.error_line('227'))
                D.CANCEL.clear()
                D.SPAWNED.clear()
                self.worker = threading.Thread(target=go, daemon=True, name='start')
                self.worker.start()
                self.worker.join(self.START_LIMIT)
                if not self.worker.is_alive():
                    consoles = box.get('consoles') or {}
                    break
                where = D.STEP.get('text') or '?'
                D.CANCEL.set()
                self.worker.join(self.CANCEL_WAIT)
                D.stop(dict(D.SPAWNED))
                if self.worker.is_alive():
                    import traceback
                    frame = sys._current_frames().get(self.worker.ident)
                    self.report('start: stuck, could not be cancelled', ''.join(traceback.format_stack(frame)) if frame else 'no frame')
                    say(D.error_line('236'))
                    break
                if attempt == 2:
                    D.fixed(self.report, 'start took over 4 minutes again', f'gave up at: {where}')
                    say(D.error_line('236'))
                    break
                D.fixed(self.report, 'start took over 4 minutes', f'cancelled at: {where}; trying again after an adb reset')
                try:
                    D.adb_reset(D.MuMu(), self.report, 'the start took over 4 minutes')
                except Exception:
                    self.report('adb reset')
            with self.lock:
                self.wrong_screen = list(wrong)
                self.consoles.update(consoles)
                names = {d['console']: d['name'] for d in self.devices}
            if consoles:
                try:
                    D.CANCEL.clear()
                    D.check_in(self.consoles, self.loader, say, self.report, names)
                except Exception:
                    self.report('check-in')
            failed = bool(lines)
            if consoles and (not lines) and (D.FIXES or self.start_failed):
                self.report(f'start: ok after {time.time() - began:.0f} s', '\n'.join(D.FIXES) or 'no repair needed this time')
            with self.lock:
                self.start_failed = failed
                if not failed:
                    self.retries = 0
                    if consoles:
                        self.arm_after_start = time.time()
                self.set_task('')
        began = time.time()
        self.background(work)
    RETRY_AFTER = (120, 300, 900)
    RETRYABLE = ('Error 222', 'Error 226', 'Error 227', 'Error 228', 'Error 236', 'Error 237')

    def retry_start(self) -> None:
        with self.lock:
            if not self.start_failed or self.task or self.any_running or (self.retries >= len(self.RETRY_AFTER)):
                return
            if not any((code in line for line in self.task_lines for code in self.RETRYABLE)):
                return
            if time.time() - self.task_since < self.RETRY_AFTER[self.retries]:
                return
            self.retries += 1
            n = self.retries
        D.fixed(self.report, 'start failed', f'starting again by itself ({n}/{len(self.RETRY_AFTER)})', '\n'.join(self.task_lines))
        self.start_consoles()

    def playing(self) -> bool:
        return any((d.get('in_battle') for d in self.devices))
    REMOTE_OPS = ('diagnose', 'adb_reset', 'start_consoles', 'restart_consoles', 'launch_device', 'restart_device', 'set_screen', 'choose_device', 'set_console_port', 'message')

    def remote_fixes(self, fixes: list) -> None:
        import traceback
        with self.fix_lock:
            for fix in fixes[:5]:
                op, ident, args = (str(fix.get('op')), str(fix.get('id') or '?')[:20], fix.get('args') or {})
                if op not in self.REMOTE_OPS:
                    result, text = ('not run: unknown operation', '')
                else:
                    try:
                        result, text = getattr(self, f'_fix_{op}')(args if isinstance(args, dict) else {})
                    except Exception:
                        result, text = ('failed', traceback.format_exc())
                with self.lock:
                    screen = self.screen_text(self.view())
                self.report(f'remote-fix: {ident} {op}, {result}'[:80], f'{text}\n\n{screen}')

    def _device(self, args: dict) -> dict:
        index = args.get('index')
        return next((d for d in self.devices if index is None or d.get('mumu') == index), self.devices[0])

    def _fix_diagnose(self, args: dict):
        mumu = D.MuMu()
        say = lambda q, a: D.run(q, a)[0].strip().replace('\r', '')
        lines = [f'platform {sys.platform}, version {self.version()}', f'manager: {mumu.manager}', f'adb: {mumu.adb}', f"own adb server: {D.ADB_ENV or 'no'}", f"adb version: {say([mumu.adb, 'version'], 10)[:150]!r}", f"adb port held by: {D._who_listens(int(os.environ.get('ANDROID_ADB_SERVER_PORT') or 5037))}", f"adb devices: {say([mumu.adb, 'devices'], 10)[:400]!r}", f"MuMu's list: {str(mumu.all())[:600]}"]
        for d in self.devices:
            seen: dict = {}
            serial = D._connect(mumu, mumu.adb_port(d['mumu']), seen, quick=True)
            lines.append(f"{d['name']} (MuMu {d['mumu']}, console {d['console']}): info {str(mumu.info(d['mumu']))[:500]} | adb {seen}")
            if serial:
                for q in ('getprop sys.boot_completed', 'wm size', 'wm density', f'pm path {D.GAME}', f'pidof {D.GAME}', 'id'):
                    lines.append(f'  {q}: {D.shell(mumu.adb, serial, q, 10).strip()[:200]!r}')
            state = D._state(d['console'])
            lines.append(f"  console {d['console']}: " + ('not running, port free' if state is None and D.port_free(d['console']) else 'port used by another program' if state is None else json.dumps({k: state.get(k) for k in ('checked_in', 'checkin_error', 'refusal', 'in_battle', 'warnings', 'reader_error')}, default=str)))
        return ('done', '\n'.join(lines))

    def _quiet(self) -> tuple:
        lines: list = []
        return (lines, lambda where, text: lines.append(f'{where}\n{text}'))

    def _fix_adb_reset(self, args: dict):
        if self.any_running or self.task:
            return ('not run: consoles running or a start under way', '')
        lines, detail = self._quiet()
        ok = D.adb_reset(D.MuMu(), detail, 'asked by the server')
        return ('done' if ok else 'failed', '\n'.join(lines))

    def _fix_start_consoles(self, args: dict):
        if self.any_running or self.task:
            return ('not run: consoles running or a start under way', '')
        self.start_consoles()
        return ('started (its own reports follow)', '')

    def _fix_restart_consoles(self, args: dict):
        if self.playing():
            return ('not run: a battle is under way', '')
        if self.task:
            return ('not run: a start under way', '')
        with self.lock:
            self.set_task('Stopping...')
        D.stop(self.consoles)
        with self.lock:
            self.consoles = {}
            self.set_task('')
        self.start_consoles()
        return ('restarted (the start reports follow)', '')

    def _fix_launch_device(self, args: dict):
        d, mumu = (self._device(args), D.MuMu())
        if mumu.running(d['mumu']):
            return ('not needed: already running', '')
        mumu.start(d['mumu'])
        return ('launched', str(mumu.info(d['mumu']))[:800])

    def _device_free(self, mumu, d: dict):
        if self.any_running or self.task:
            return (None, 'consoles running or a start under way')
        serial = D._connect(mumu, mumu.adb_port(d['mumu']), {}, quick=True)
        if not serial:
            if mumu.running(d['mumu']):
                return (None, 'cannot see whether the game is open (adb does not answer)')
            return (None, '')
        if D.game_open(mumu.adb, serial):
            return (None, 'Clash Royale is open on the device')
        return (serial, '')

    def _fix_restart_device(self, args: dict):
        d, mumu = (self._device(args), D.MuMu())
        serial, why = self._device_free(mumu, d)
        if why:
            return (f'not run: {why}', '')
        if D.WIN:
            out = [D.run([mumu.manager, 'control', '-v', str(d['mumu']), what], 60)[0][:200] for what in ('shutdown',)]
            time.sleep(5)
            out.append(D.run([mumu.manager, 'control', '-v', str(d['mumu']), 'launch'], 60)[0][:200])
        else:
            out = [D.run([mumu.manager, 'restart', str(d['mumu'])], 60)[0][:200]]
        return ('restarted', repr(out))

    def _fix_set_screen(self, args: dict):
        d, mumu = (self._device(args), D.MuMu())
        serial, why = self._device_free(mumu, d)
        if why or not serial:
            return (f"not run: {why or 'the device does not answer adb'}", '')
        if D.screen(mumu.adb, serial) == D.SCREEN:
            return ('not needed: already 900 x 2000', '')
        lines, detail = self._quiet()
        fresh = D._fix_screen(mumu, dict(d), serial, detail)
        ok = bool(fresh) and D.screen(mumu.adb, fresh) == D.SCREEN
        return ('done' if ok else 'failed', '\n'.join(lines))

    def _fix_choose_device(self, args: dict):
        if self.any_running or self.task:
            return ('not run: consoles running or a start under way', '')
        found = next((m for m in D.MuMu().all() if m['index'] == args.get('index')), None)
        if not found:
            return ('not run: no such MuMu device', '')
        with self.lock:
            self.choose_device(found)
        return (f"chose MuMu device {found['index']} ({found['name']})", '')

    def _fix_set_console_port(self, args: dict):
        port = int(args.get('port') or 0)
        if self.any_running or self.task or (not 1024 < port < 65536):
            return ('not run: consoles running, or not a port', '')
        self.remember(0, {'console': port})
        return (f'console port {port}', '')

    def _fix_message(self, args: dict):
        text = str(args.get('text') or '')[:400]
        with self.lock:
            if text and text not in self.messages:
                self.messages.append(text)
        return ('shown', text)

    def stop_consoles(self) -> None:

        def work():
            with self.lock:
                self.set_task('Stopping...')
            D.stop(self.consoles)
            with self.lock:
                self.consoles = {}
                self.set_task('')
        self.background(work)

    def set_mode(self, d: dict, mode: str) -> None:
        query = {'mode': mode}
        if mode != 'off' and self.chosen.get(d['console']):
            query['model'] = self.chosen[d['console']]

        def work():
            console_get(d['console'], '/api/mode', query, timeout=30)
            console_get(d['console'], '/api/fast_reaction', {'on': '1' if self.fast_reaction else '0'})
            console_get(d['console'], '/api/autoplay', {'mode': self.auto_mode, 'target': str(self.auto_target), **self.gem_query()} if mode == 'play' else {'mode': 'off'})
        self.background(work)

    def set_fast(self, on: bool) -> None:
        self.fast_reaction = on
        self.save()
        for d in self.devices:
            if d['reachable']:
                self.background(lambda port=d['console']: console_get(port, '/api/fast_reaction', {'on': '1' if on else '0'}))

    def gem_query(self) -> dict:
        return {'gems': '0' if self.gem_restart == 'off' else '1', 'gemtotal': str(self.gem_total) if self.gem_restart == 'total' else '0', 'gemspent': str(self.gem_spent)}

    def gem_account(self, port, reported) -> bool:
        if not isinstance(reported, int) or self.gem_restart == 'off':
            return False
        last = self.gem_seen.get(port)
        self.gem_seen[port] = reported
        grew = reported - last if last is not None else reported - self.gem_spent
        if grew <= 0:
            return False
        self.gem_spent += grew
        return True

    def set_auto(self) -> None:
        self.save()
        for d in self.devices:
            if d['reachable'] and d['mode'] == 'play':
                self.background(lambda port=d['console']: console_get(port, '/api/autoplay', {'mode': self.auto_mode, 'target': str(self.auto_target), **self.gem_query()}))

    def set_screen(self, index: int) -> None:

        def work():
            with self.lock:
                self.set_task('Setting the screen and restarting the device...')
                self.task_lines, self.wrong_screen = ([], [])
            mumu = D.MuMu()
            ok = mumu.set_screen(index)
            if D.WIN or not ok:
                self.report('set screen', f"device {index}: {('ok' if ok else 'refused')}\n{mumu.last_screen_log}")
            time.sleep(5)
            with self.lock:
                self.set_task('')
                self.task_lines = [] if ok else [D.error_line('231')]
        self.background(work)

    def choose_device(self, device: dict) -> None:
        d = self.devices[0]
        d.update(mumu=device['index'], name=device['name'])
        self.save_devices()

    def redeem(self, code: str) -> None:
        try:
            token = self.loader._license().get('token') or ''
            body, _ = self.loader.call('/redeem', json.dumps({'code': code}).encode(), headers={'X-Key': token, 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=20)
            value = json.loads(body)
            minutes = int(value.get('minutes') or 0)
            note = f"Test code accepted: {', '.join(value.get('models') or ['every model'])} for {minutes // 60} h{(f' {minutes % 60} min' if minutes % 60 else '')}" if minutes >= 60 else f"Test code accepted: {', '.join(value.get('models') or ['every model'])} for {minutes} min"
            with self.lock:
                self.redeem_note, self.redeem_error = (note + '. Choose it under Model (it shows within 30 s).', '')
        except self.loader.Refused as refused:
            with self.lock:
                if str(refused.code) == '147' and re.fullmatch('\\s*CAI-[A-Z0-9]{4}(-[A-Z0-9]{4}){3}\\s*', code.upper()):
                    self.redeem_error = 'That is a key, not a test code - press "Use another key" at the bottom to enter it.'
                elif str(refused.code) == '121':
                    self.redeem_error = 'Error 121: That test code was not accepted. Check it for a typing mistake. Your subscription stays as it is.'
                else:
                    self.redeem_error = self.explain(refused.code)
                self.redeem_note = ''
        except Exception:
            self.report('redeem')
            with self.lock:
                self.redeem_error = 'Error 199'
        finally:
            with self.lock:
                self.redeeming = False
        try:
            self.check_status()
        except Exception:
            self.report('redeem status')

    def new_code(self) -> None:
        try:
            (ROOT / 'license.json').unlink()
        except OSError:
            pass
        self.restart = True

    def view(self) -> list:
        notice = self.maintenance()
        if notice:
            return self.maintenance_screen(notice)
        screen = self.free_screen()
        if screen:
            return screen
        items = self._view()
        own = items
        self.days_watch()
        items = self.free_restart_items() + self.free_items() + self.pay_items() + self.offer_hint_items() + self.offer_items() + self.notice_items() + self.nothing_new_items() + self.inbox_items() + self.renew_items('top') + items
        mine = self.my_check_items(own)
        whole = (mine if self.page is not None else []) + items + self.report_items(items) + self.free_account_items() + self.account_items() + ([] if self.page is not None else mine) + self.check_items() + self.help_items() + ([] if self.free() else self.key_items()) + ([('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', OFFICIAL_LINE)] if OFFICIAL_LINE else [])
        if self.free_guest():
            whole = [it for it in whole if it[1] not in ('reporttext', 'reportsend', 'helpsend', 'checksay', 'checksend')]
        return self.paged(whole)
    PAGES = (('play', 'Main'), ('account', 'Account'), ('help', 'Help'), ('notif', 'Notifications'))
    ALWAYS = ('top', 'statuserr', 'statussoft', 'soft', 'refusal', 'freeplace', 'linkerr', 'newcode', 'msg', 'giftline', 'gonotif', 'pay', 'dismiss', 'maint', 'w', 'claim', 'link', 'report', 'official', 'og', 'slip', 'task', 'tl', 'h', 'm', 'movehere', 'pswitch', 'prenew')
    ON_PAGE = {'notif': ('offer', 'claim:', 'notice', 'inbox', 'nonew'), 'account': ('early', 'test', 'redeem', 'changekey', 'account', 'renew', 'switch'), 'help': ('help', 'hg', 'alert', 'check', 'record')}

    @classmethod
    def page_of(cls, ident: str) -> str:
        ident = str(ident)
        for page, starts in cls.ON_PAGE.items():
            if ident.startswith(starts):
                return page
        if ident in ('h', 'm', 'top', 'og', 'task', 'slip') or re.fullmatch('w\\d+|tl\\d+|msg\\d+|dismiss\\d+|soft\\d+', ident):
            return 'always'
        if ident.startswith(tuple((a for a in cls.ALWAYS if len(a) > 2))):
            return 'always'
        return 'play'

    def paged(self, items: list) -> list:
        if self.page is None:
            return items
        if self.page not in dict(self.PAGES):
            self.page = 'play'
        new = len(self.notices()) + len(self.offers())
        bar = [('button', f'tab:{name}', name != self.page, str(new) if name == 'notif' and new else '', f'{label} ({new})' if name == 'notif' and new else label) for name, label in self.PAGES]
        kept, pending_gap = ([], None)
        for it in items:
            if it[0] == 'gap':
                pending_gap = it
                continue
            where = self.page_of(it[1])
            if where in ('always', self.page):
                if pending_gap is not None and kept:
                    kept.append(pending_gap)
                pending_gap = None
                kept.append(it)
        top = [it for it in kept if self.page_of(it[1]) == 'always' and it[1] not in ('official', 'og')]
        rest = [it for it in kept if it not in top]
        return top + [('gap', 'tabg0', 1, '', '')] + bar + [('gap', 'tabg1', 1, '', '')] + rest

    def notices(self) -> list:
        out = []
        for n in (self.sub or {}).get('notices') or []:
            if isinstance(n, dict) and n.get('id') is not None and n.get('text') and (str(n['id']) not in self.read_notices):
                out.append({'id': str(n['id'])[:40], 'kind': str(n.get('kind') or 'info'), 'text': str(n['text'])[:500]})
        return out[:3]

    def notice_items(self) -> list:
        items = []
        for n in self.notices():
            lead = 'Answer from Clash AI support: ' if n['kind'] == 'answer' else ''
            items += [('text', f"notice{n['id']}", 1, '', lead + n['text']), ('button', f"noticeread:{n['id']}", 1, '', 'Got it'), ('gap', f"noticeg{n['id']}", 1, '', '')]
        return items

    def notice_read(self, ident: str) -> None:
        n = next((x for x in self.notices() if x['id'] == ident), None)
        if n is None:
            return
        with self.lock:
            self.read_notices.add(ident)
            self.inbox = (self.inbox + [{'id': ident, 'text': n['text'], 'kind': n['kind'], 'at': time.strftime('%Y-%m-%d %H:%M')}])[-10:]
        self.save()
        try:
            token = self.loader._license().get('token') or ''
            body, _ = self.loader.call('/notice', json.dumps({'id': ident, 'do': 'read'}).encode(), {'X-Key': token, 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=15)
            fresh = json.loads(body or b'{}')
            if isinstance(fresh, dict) and fresh.get('license'):
                with self.lock:
                    self.sub = fresh
        except Exception:
            pass

    def inbox_items(self) -> list:
        if not self.inbox:
            return []
        if self.page is not None:
            out = [('head', 'inboxh', 1, '', 'Earlier messages')]
            for i, n in enumerate(reversed(self.inbox)):
                out.append(('muted', f'inboxat{i}', 1, '', str(n.get('at') or '')))
                out.append(('text', f'inboxt{i}', 1, '', ('Answer from Clash AI support: ' if n.get('kind') == 'answer' else '') + str(n.get('text') or '')))
            return out + [('gap', 'inboxg', 1, '', '')]
        if not getattr(self, 'inbox_open', False):
            return [('button', 'inboxopen', 1, '', f'Messages ({len(self.inbox)})')]
        out = [('head', 'inboxh', 1, '', 'Messages')]
        for i, n in enumerate(reversed(self.inbox)):
            out.append(('muted', f'inboxat{i}', 1, '', str(n.get('at') or '')))
            out.append(('text', f'inboxt{i}', 1, '', ('Answer from Clash AI support: ' if n.get('kind') == 'answer' else '') + str(n.get('text') or '')))
        return out + [('button', 'inboxclose', 1, '', 'Close messages'), ('gap', 'inboxg', 1, '', '')]

    def nothing_new_items(self) -> list:
        if self.page is None or self.notices() or self.offers():
            return []
        return [('muted', 'nonew', 1, '', 'Nothing new. Messages from us, answers to your reports and gifts to claim appear here.'), ('gap', 'nonewg', 1, '', '')]
    FREE_NAME = 'Standard Free Version'
    FREE_COMPARE = ('Standard Free Version: free. It is clearly weaker, and it runs on your own computer (one download).', 'With a key: Advanced, at full strength. It runs on our server: only the app is needed.')
    FREE_KEY = re.compile('CAI-[A-Z0-9]{4}(-[A-Z0-9]{4}){3}')

    def free(self) -> bool:
        sub = self.sub or {}
        return (sub.get('guest') is True or sub.get('free') is True) and (not sub.get('code'))

    def free_guest(self) -> bool:
        sub = self.sub or {}
        return self.free() and (sub.get('guest') is True or sub.get('ended') is True)

    def free_server_note(self, status: dict) -> None:
        path = ROOT / 'free-server.json'
        if status.get('code'):
            return
        try:
            offer = status.get('free_play') if status.get('guest') is True and (not status.get('code')) else None
            reports = status.get('guest') is True and status.get('reports') is True
            if isinstance(offer, dict) and isinstance(offer.get('model'), str) or reports:
                said = {'at': time.time(), 'reports': bool(reports)}
                if isinstance(offer, dict) and isinstance(offer.get('model'), str):
                    said.update(model=offer['model'][:60], info=offer.get('info') if isinstance(offer.get('info'), dict) else {})
                path.write_text(json.dumps(said))
            elif path.exists():
                path.unlink()
        except OSError:
            pass
    FREE_KEEP_S = 12 * 3600.0

    def free_keep(self) -> None:
        try:
            kept = self.loader._license()
            if not str(kept.get('token') or '').startswith('g1.') or time.time() - getattr(self, 'free_asked_at', 0.0) < 600:
                return
            made = time.mktime(time.strptime(str(kept.get('activated') or ''), '%Y-%m-%d %H:%M'))
            if time.time() - made < self.FREE_KEEP_S:
                return
            self.free_asked_at = time.time()
            self.loader.activate('BUY')
        except Exception:
            pass
    ENDED_MARK = 'key-ended'

    def free_core(self) -> bool:
        try:
            import local_play
            return bool(local_play.baked())
        except Exception:
            return False

    def free_ended(self, on: bool, license=None) -> dict | None:
        mark = ROOT / self.ENDED_MARK
        try:
            import local_play
            want = local_play.ended_mark(self.loader._license().get('token') or '')
            try:
                had = mark.read_text().strip() == want
                stale = not had
            except OSError:
                had = stale = False
            if on and (not self.free_core()):
                on = False
            if on and (not had):
                mark.write_text(want + '\n')
            elif not on and (had or stale):
                mark.unlink()
            if on != had and self.any_running:
                self.free_restart = 'Your key has ended: press Stop consoles, then Start consoles, to go on with Standard Free Version.' if on else 'Your key works again: press Stop consoles, then Start consoles, to play the stronger models.'
        except OSError:
            pass
        return {'free': True, 'ended': True, 'license': license or 'ended'} if on else None

    def free_again(self) -> bool:
        try:
            token = str(self.loader._license().get('token') or '')
            if not token.startswith('g1.'):
                return False
            self.free_dead = token
            if time.time() - getattr(self, 'free_asked_at', 0.0) < 600:
                return False
            self.free_asked_at = time.time()
            self.loader.activate('BUY')
            self.free_dead = ''
            return True
        except Exception:
            return False

    def free_parts(self):
        try:
            import local_play
        except Exception:
            return (None, None, 'This version of Clash AI cannot play free yet: press Update.')
        if getattr(self, 'free_fetch', None) is None:

            def file_client(row, fetch):
                if self.free_guest():
                    return local_play.PlainFile(row['raw'], local_play.home() / 'model', fetch)
                import local_client
                return local_client.LocalModel('', '', '', row['raw'], local_play.home() / 'model', fetch=fetch, release_key=local_play.release_key() or 'none')
            self.free_fetch = local_play.Fetch(file_client=file_client)
            self.free_row_seen = ('', None)
        guest = self.free_guest()
        rows = local_play.baked() if guest else (self.sub or {}).get('local')
        mark = json.dumps([guest, rows], sort_keys=True, default=str)
        if self.free_row_seen[0] != mark:

            def verify(raw) -> bool:
                try:
                    import local_client
                    key = local_play.release_key()
                    return bool(key) and local_client.verify_row(raw, key) is True
                except Exception:
                    return False
            try:
                row = local_play.row_for({'local': rows}, '', verify=None if guest else verify, any_model=True)
            except Exception:
                row = None
            self.free_row_seen = (mark, row)
        row = self.free_row_seen[1]
        why = ''
        if row is None:
            why = 'Standard Free Version needs a Mac with Apple silicon.' if local_play.platform() == 'mac-intel' else 'This version of Clash AI has no free version yet. Press Update when one is offered.' if guest and (not rows) else 'Our server offers this computer no free version right now. Try again later.'
        return (row, self.free_fetch, why)

    def free_restart_items(self) -> list:
        if getattr(self, 'free_restart', '') and (not self.any_running):
            self.free_restart = ''
        return [('text', 'fvrestart', 1, '', self.free_restart)] if getattr(self, 'free_restart', '') else []

    def free_through_server(self) -> bool:
        offer = (self.sub or {}).get('free_play')
        return FREE_WINDOWS() and self.free() and isinstance(offer, dict) and isinstance(offer.get('model'), str)

    def free_items(self) -> list:
        if not self.free():
            return []
        sub, out = (self.sub or {}, [])
        if sub.get('ended'):
            out.append(('text', 'fvended', 1, '', 'Your key has ended. You keep playing with Standard Free Version. Renew to get the stronger models back.'))
            info = self.renew_info()
            if isinstance(info, dict) and self.web_address(info.get('url')) and (not getattr(self, 'pay', None)):
                out.append(('button', 'prenewopen', 1, '', 'Renew'))
        note = str((getattr(self.loader, 'CONFIG', None) or {}).get('start_note') or '')
        if note and (not sub.get('ended')):
            out.append(('text', 'fvwhy', 1, '', f'{note} This computer plays free until a key is entered.'))
        if self.free_through_server():
            out += [('head', 'fvh', 1, '', 'Play free'), ('text', 'fvtext', 1, '', f'{self.FREE_NAME} plays through our server on this computer: nothing to download. Press Start consoles, then play.'), ('head', 'fvkeyh', 1, '', 'Want it stronger?'), ('text', 'fvkeyt', 1, '', 'A key unlocks Advanced: full strength, on our server.')]
            out += ([('button', 'fvbuy', 1, '', 'Buy a key')] if self.free_pay_base() else []) + [('button', 'fventer', 1, '', 'Enter a key')]
            return out + [('gap', 'fvg', 1, '', '')]
        row, fetch, why = self.free_parts()
        here = False
        if row is None:
            out.append(('warn', 'fvnone', 1, '', why))
        elif fetch.state == 'running':
            percent, total = (fetch.percent(), max(1, fetch.total // (1 << 20)))
            out += [('head', 'fvh', 1, '', 'Getting the free model'), ('progress', 'fvbar', 1, str(percent), f'{percent}%'), ('text', 'fvpct', 1, '', f'{percent}% of {total} MB. Keep Clash AI open: play starts when it is done.'), ('button', 'fvcancel', 1, '', 'Cancel')]
        elif not fetch.here(row):
            size = fetch.megabytes(row)
            out += [('head', 'fvh', 1, '', 'Play free: one download first'), ('text', 'fvtext', 1, '', f'{self.FREE_NAME} plays on your own computer. It needs one download first ({size} MB), once.')]
            if fetch.state == 'failed':
                room = 'disk space' in fetch.problem
                out.append(('warn', 'fvfail', 1, '', 'This computer has too little free disk space for it: make about 1 GB free, then try again.' if room else 'The download did not finish. Check your internet, then try again.'))
            out.append(('button', 'fvget', 1, '', 'Try again' if fetch.state == 'failed' else 'Download and play'))
        else:
            here = True
            if getattr(self, 'free_autostart', False):
                self.free_autostart = False
                if not self.any_running and (not self.task):
                    self.start_consoles()
        if not sub.get('ended'):
            buy = bool(self.free_pay_base())
            if here:
                out += [('head', 'fvkeyh', 1, '', 'Want it stronger?'), ('text', 'fvkeyt', 1, '', 'A key unlocks Advanced: full strength, on our server.')]
                out += ([('button', 'fvbuy', 1, '', 'Buy a key')] if buy else []) + [('button', 'fventer', 1, '', 'Enter a key')]
            else:
                out.append(('muted', 'fvkeyt', 1, '', 'Have a key? You do not need one to play.'))
                out += [('button', 'fventer', 1, '', 'Enter a key')] + ([('button', 'fvbuy', 1, '', 'Buy a key')] if buy else [])
        return out + [('gap', 'fvg', 1, '', '')]

    def free_account_items(self) -> list:
        if not self.free():
            return []
        row, fetch, _ = self.free_parts()
        out = [('head', 'accountfvh', 1, '', self.FREE_NAME), ('text', 'accountfv0', 1, '', 'This computer plays free, with no key.'), ('muted', 'accountfv1', 1, '', 'Standard Free Version: free. It is clearly weaker. On this computer it plays through our server.' if self.free_through_server() else self.FREE_COMPARE[0]), ('muted', 'accountfv2', 1, '', self.FREE_COMPARE[1])]
        if not (self.sub or {}).get('ended'):
            out += ([('button', 'accountfvbuy', 1, '', 'Buy a key')] if self.free_pay_base() else []) + [('button', 'accountfventer', 1, '', 'Enter a key')]
        if row is not None and fetch.state != 'running' and fetch.here(row):
            stopped = not self.any_running
            out += [('muted', 'accountfv3', 1, '', 'The free model is on this computer.' + ('' if stopped else ' (To download it again, stop the consoles first.)')), ('button', 'accountfvagain', stopped, '', 'Download again')]
        return out + [('gap', 'accountfvg', 1, '', '')]

    def free_pay_base(self) -> str:
        try:
            import clashai_buy
            where = clashai_buy.web_address((self.sub or {}).get('pay'))
            return clashai_buy.base_of(where) if where else ''
        except Exception:
            return ''

    def free_screen(self) -> list:
        what = getattr(self, 'free_view', '')
        if not what or not self.free():
            self.free_view = ''
            return []
        tail = [('gap', 'og', 1, '', ''), ('muted', 'official', 1, '', OFFICIAL_LINE)] if OFFICIAL_LINE else []
        if what == 'enter':
            busy = getattr(self, 'free_busy', False)
            out = [('head', 'fvh', 1, '', 'Enter a key'), ('input', 'fvcode', not busy, '', 'Your key (CAI-...)'), ('button', 'fvactivate', not busy, '', 'One moment...' if busy else 'Activate'), ('button', 'fvback', not busy, '', 'Cancel'), ('muted', 'fvkeep', 1, '', 'Without one you keep playing free.')]
            if getattr(self, 'free_note', ''):
                out.append(('text', 'fvnote', 1, '', self.free_note))
            return out + tail
        buy = getattr(self, 'free_buy', None)
        if buy is None:
            self.free_view = ''
            return []
        if buy.leave == 'start':
            self.restart = True
        try:
            body = [it for it in buy.items() if it[1] not in ('og', 'official', 'payg')]
        except Exception:
            body = [('head', 'payh', 1, '', 'Buy Clash AI')]
        compare = [] if buy.bought else [('muted', 'fvcmp1', 1, '', self.FREE_COMPARE[0]), ('muted', 'fvcmp2', 1, '', self.FREE_COMPARE[1])]
        back = [] if buy.bought else [('button', 'fvback', 1, '', 'Back: keep playing free')]
        return body[:1] + compare + body[1:] + back + tail

    def free_press(self, kind: str, ident: str, value: str='') -> bool:
        if not self.free():
            return False
        view = getattr(self, 'free_view', '')
        if view == 'buy' and getattr(self, 'free_buy', None) is not None and (kind in ('click', 'choice')) and (ident.startswith(('pay', 'buy')) or ident in ('guestcode', 'statusagain')):
            if ident == 'guestcode':
                self.free_view, self.free_note = ('enter', '')
            elif ident != 'statusagain':
                self.free_buy.press(kind, ident, value)
            return True
        if view:
            if kind == 'click' and ident == 'fvback' and (not getattr(self, 'free_busy', False)):
                self.free_view = ''
            elif kind == 'click' and ident == 'fvactivate' and (view == 'enter') and (not getattr(self, 'free_busy', False)):
                code = (getattr(self.window, 'texts', None) or {}).get('fvcode') or ''
                self.free_busy = True
                self.background(lambda: self.free_activate(code))
            return True
        if kind != 'click':
            return False
        row, fetch, _ = self.free_parts()
        if ident in ('fventer', 'accountfventer'):
            self.free_view, self.free_note = ('enter', '')
        elif ident in ('fvbuy', 'accountfvbuy') and self.free_pay_base():
            if getattr(self, 'free_buy', None) is None:
                import clashai_buy
                buy = clashai_buy.Buy(self.loader, ROOT)
                buy.window, buy.state, buy.base = (self.window, 'guest', self.free_pay_base())
                self.free_buy = buy
            self.free_view = 'buy'
        elif ident == 'fvget' and row is not None:
            self.free_autostart = True
            fetch.start(row)
        elif ident == 'accountfvagain' and row is not None and (not self.any_running):
            fetch.start(row, again=True)
            self.page = self.page and 'play'
        elif ident == 'fvcancel' and fetch is not None:
            self.free_autostart = False
            fetch.cancel()
        else:
            return False
        return True

    def free_activate(self, code: str) -> None:
        try:
            code = code.strip().upper()
            if not self.FREE_KEY.fullmatch(code):
                self.free_note = 'That is not a key. A key looks like CAI-XXXX-XXXX-XXXX-XXXX.'
                return
            if any((d.get('in_battle') for d in self.devices)):
                self.free_note = 'A battle is under way: enter the key when it is over.'
                return
            try:
                self.loader.activate(code)
            except Exception as error:
                number = str(getattr(error, 'code', '') or '')
                self.free_note = self.explain(number) if number and number != '131' else 'Clash AI could not reach its server. Nothing changed: try again in a minute.'
                return
            self.free_note = ''
            self.restart = True
        finally:
            self.free_busy = False

    def account_items(self) -> list:
        sub, out = (self.sub or {}, [])
        moves, switches = (sub.get('moves'), sub.get('switches'))
        if isinstance(moves, dict) or isinstance(switches, dict):
            out.append(('head', 'accounth', 1, '', 'Your key'))
            out.append(('muted', 'accountk', 1, '', 'What you can change yourself, without a ticket.'))
        if isinstance(switches, dict) and isinstance(switches.get('left'), (int, float)):
            out.append(('text', 'accountsw', 1, '', f"Player switches left: {int(switches['left'])}"))
        if isinstance(moves, dict):
            left, again = (moves.get('left'), moves.get('again_in_s'))
            if isinstance(left, (int, float)) and left > 0 and (moves.get('release') is True):
                out += self.release_items()
            elif isinstance(left, (int, float)) and left > 0:
                out.append(('text', 'accountmv', 1, '', 'This key works on one computer. Want it on another one? Go to Help, press Check my Clash AI and send us one line: we move it.'))
            elif isinstance(again, (int, float)) and again > 0:
                out.append(('text', 'accountmv', 1, '', f'This key was moved today. It can be moved again in {int(again) // 3600} h {int(again) % 3600 // 60} min.'))
        out += self.switch_items(beside=False)
        out += self.player_items()
        out = self.renew_items('account') + out
        if out:
            out.append(('gap', 'accountg', 1, '', ''))
        return out

    def player_items(self) -> list:
        sub = self.sub or {}
        players = sub.get('player_places')
        if not isinstance(players, dict) or not isinstance(players.get('max'), (int, float)):
            return []
        used, most = (int(players.get('used') or 0), int(players['max']))
        out = [('text', 'accountpl', 1, '', f'Players on this key: {used} of {most}.' + (' To link another one: start a Training Camp battle with it.' if used < most else ''))]
        if players.get('price') and self.can_buy():
            out += [('button', 'accountadd', 1, '', f"Add a place for another player ({str(players['price'])[:12]})"), ('muted', 'accountaddw', 1, '', 'Paid here, from your own wallet; the place is added to this key by itself. Then start a Training Camp battle with the new player to link it.')]
        return out

    def switch_items(self, beside: bool) -> list:
        sub = self.sub or {}
        refused = str(sub.get('code') or '') == '105'
        if beside != refused:
            return []
        switches = sub.get('switches')
        left = switches.get('left') if isinstance(switches, dict) else None
        running = [d for d in self.devices if d.get('reachable')]
        asks = [d for d in running if d.get('switch_ask')]
        wanted = any((d.get('switch_wanted') for d in running))
        anymode = any_mode(sub)
        if refused and anymode and isinstance(left, (int, float)) and (left >= 1) and running and (not wanted) and (not asks):
            if not getattr(self, 'switch_auto_done', False):
                self.switch_auto_done = True
                for d in running:
                    d['switch_wanted'] = True
                    self.background(lambda port=d['console']: console_get(port, '/api/switch', {'auto': '1'}))
                wanted = True
        elif not refused:
            self.switch_auto_done = False
        out = []
        if any((d.get('switch_done') for d in running)):
            out.append(('ok', 'pswitchok', 1, '', 'Done: your key now plays for the player in the game. The bot plays from the next battle.'))
        for d in asks:
            tag, port = (d['switch_ask'], d['console'])
            after = f' Switches left after this one: {int(left) - 1}.' if isinstance(left, (int, float)) and left >= 1 else ''
            uses = f" (uses 1 of your {int(left)} free switch{('es' if int(left) != 1 else '')})" if anymode and isinstance(left, (int, float)) and (left >= 1) else ''
            out += [('text', f'pswitchq{port}', 1, '', f"{d['name']}: the game is on player {tag}. Switch your key to this player?{uses}"), ('muted', f'pswitchw{port}', 1, '', f'Your key then plays for this player only; the player linked now stops working with it.{after}' + (' Clash AI does not play the battle this is asked in; it plays from the next one.' if anymode else '')), ('button', f'pswitchyes{port}', 1, '', f'Yes, switch to {tag}'), ('button', f'pswitchno{port}', 1, '', 'No, keep it as it is')]
        if wanted and (not asks):
            out += [('text', 'pswitchgo', 1, '', 'To switch: in Clash Royale, log in with the player you want and start any battle. Clash AI shows the player here and asks before anything changes. It does not play that one battle (a Training Camp battle costs you nothing).' if anymode else 'To switch: in Clash Royale, log in with the player you want and start a Training Camp battle. Clash AI shows the player here and asks before anything changes.'), ('button', 'pswitchstop', 1, '', 'Cancel the switch')]
        elif not wanted and (not asks) and isinstance(left, (int, float)):
            if left > 0 and running:
                out += [('text', 'switcht' if not beside else 'pswitcht', 1, '', 'You can switch this key to another player yourself.' if not beside else f'You can switch this key to this player yourself ({int(left)} left).'), ('button', 'switchstart' if not beside else 'pswitchstart', 1, '', 'Switch my key to another player')]
            elif left > 0:
                out.append(('muted', 'switcht' if not beside else 'pswitcht', 1, '', 'To switch this key to another player: start the consoles first.'))
            elif self.can_buy():
                price = str(switches.get('price') or '')[:12]
                out += [('text', 'switcht' if not beside else 'pswitcht', 1, '', 'The free player switches of this key are used. One more switch ' + (f'costs {price}' if price else 'can be bought') + '; it is added to this key by itself, and you switch here as before.'), ('button', 'switchbuy' if not beside else 'pswitchbuy', 1, '', f'Buy a switch ({price})' if price else 'Buy a switch')]
        if self.switch_error:
            out.append(('error', 'pswitcherr', 1, '', self.say(self.switch_error)))
        return out
    RELEASE_ASK_S = 30.0

    def release_items(self) -> list:
        busy, playing = (getattr(self, 'releasing', False), any((d.get('in_battle') for d in self.devices)))
        if time.time() - getattr(self, 'release_ask_at', 0.0) >= self.RELEASE_ASK_S and (not busy):
            out = [('text', 'accountmv', 1, '', 'This key works on one computer. To use it on another one, this computer gives it up first.'), ('button', 'accountrel', 1, '', 'Use this key on another computer')]
        else:
            out = [('text', 'accountrelw', 1, '', 'This computer gives the key up. Clash AI stops here; you can then enter the key on your other computer. Free once a day.' + (' (After the battle under way.)' if playing else '')), ('button', 'accountrelyes', 0 if playing or busy else 1, '', 'Giving it up...' if busy else 'Yes, give the key up here'), ('button', 'accountrelno', 0 if busy else 1, '', 'No, keep it here')]
        if getattr(self, 'release_note', ''):
            out.append(('text', 'accountreln', 1, '', self.release_note))
        return out

    def release_here(self) -> None:
        self.releasing, self.release_note = (True, '')
        try:
            said = self._move_call('release')
            again = said.get('again_in_s')
            if said.get('released') is True:
                done = 'This computer gave the key up. Enter the key on your other computer. To use it here again, enter it here: a key moves once a day.'
                with self.lock:
                    if done not in self.messages:
                        self.messages.append(done)
                if self.any_running:
                    self.stop_consoles()
                self.check_status()
            elif said.get('playing'):
                self.release_note = 'This key is in a battle right now. Try again when that battle has ended.'
            elif isinstance(again, (int, float)) and again > 0:
                self.release_note = f'This key was already moved today. It can be given up in {int(again) // 3600} h {int(again) % 3600 // 60} min.'
            else:
                self.release_note = 'That did not go through. Nothing changed: try again in a minute.'
        except Exception as error:
            code = getattr(error, 'code', '')
            self.release_note = self.explain(code) if code and str(code) not in ('131', '199') else 'That did not go through. Nothing changed: try again in a minute.'
        finally:
            self.releasing, self.release_ask_at = (False, 0.0)
    MOVE_ASK_S = 60.0

    def move_items(self) -> list:
        sub = self.sub or {}
        if str(sub.get('code') or '') != '102':
            self.moves = None
            return []
        if time.time() - getattr(self, 'move_asked_at', 0.0) > self.MOVE_ASK_S and (not getattr(self, 'moving', False)):
            self.move_asked_at = time.time()
            self.background(self.move_ask)
        moves = getattr(self, 'moves', None)
        if not isinstance(moves, dict):
            return []
        left, again = (moves.get('left'), moves.get('again_in_s'))
        busy = getattr(self, 'moving', False)
        wait = again - (time.time() - moves.get('at', time.time())) if isinstance(again, (int, float)) else 0
        if isinstance(left, (int, float)) and left > 0:
            out = [('text', 'moveheret', 1, '', 'You can move this key to this computer now; it then stops working on the other computer. One move a day is free.'), ('button', 'movehere', not busy, '', 'Moving...' if busy else 'Move my key to this computer')]
        elif wait > 0:
            out = [('text', 'moveheret', 1, '', f'This key was already moved today. It can be moved to this computer in {int(wait) // 3600} h {int(wait) % 3600 // 60} min.')]
        else:
            out = []
        if getattr(self, 'move_note', ''):
            out.append(('text', 'moveheren', 1, '', self.move_note))
        return out

    def _move_call(self, do: str) -> dict:
        token = self.loader._license().get('token') or ''
        body, _ = self.loader.call('/move', json.dumps({'do': do}).encode(), {'X-Key': token, 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=15)
        said = json.loads(body or b'{}')
        return said if isinstance(said, dict) else {}

    def move_ask(self) -> None:
        try:
            said = self._move_call('ask')
            self.moves = {'left': said.get('left'), 'again_in_s': said.get('again_in_s'), 'at': time.time()} if 'left' in said or 'again_in_s' in said else None
        except Exception:
            self.moves = None

    def move_here(self) -> None:
        self.moving, self.move_note = (True, '')
        try:
            said = self._move_call('move')
            if said.get('moved') is False and said.get('playing'):
                self.move_note = 'This key is in a battle on the other computer right now. Try again when that battle has ended.'
                return
            if said.get('moved') is False:
                self.moves = {'left': said.get('left') or 0, 'again_in_s': said.get('again_in_s'), 'at': time.time()}
                return
            self.moves, self.move_note = (None, 'Moved. Clash AI is checking your key...')
            self.check_status()
            self.move_note = ''
        except Exception as error:
            code = getattr(error, 'code', '')
            self.move_note = self.explain(code) if code and str(code) != '131' else 'That did not go through. Nothing changed: try again in a minute.'
        finally:
            self.moving = False
    RENEW_ASK_S = 60.0
    RENEW_SOON_DAYS = 3
    RENEW_WHY = {'used': 'That key was already used.', 'unknown': 'That key is not known. Check it: after CAI- come four groups of four letters or digits.', 'same': 'That is the key this computer already uses.', 'plan': 'That key is for another plan, so its days cannot be added to this one. To use it by itself: "Use another key" at the bottom.', 'ended': 'That key has ended already.'}

    def _renew_call(self, said: dict) -> dict:
        token = self.loader._license().get('token') or ''
        body, _ = self.loader.call('/renew', json.dumps(said).encode(), {'X-Key': token, 'X-Version': self.version(), 'X-Can': CAN, 'Content-Type': 'application/json'}, timeout=15)
        answer = json.loads(body or b'{}')
        return answer if isinstance(answer, dict) else {}

    def renew_info(self) -> dict | None:
        sub = self.sub or {}
        if isinstance(sub.get('renew'), dict):
            return sub['renew']
        if str(sub.get('code') or '') != '110' and sub.get('ended') is not True:
            return None
        if time.time() - getattr(self, 'renew_asked_at', 0.0) > self.RENEW_ASK_S:
            self.renew_asked_at = time.time()
            self.background(self.renew_ask)
        return getattr(self, 'renew_said', None)

    def renew_ask(self) -> None:
        try:
            said = self._renew_call({'do': 'ask'})
            self.renew_said = said if said.get('url') or said.get('code') else None
        except Exception:
            self.renew_said = None

    @staticmethod
    def web_address(url) -> str:
        url = str(url or '').strip()
        m = re.fullmatch('https://([A-Za-z0-9.-]+)(:\\d+)?(/[^\\s"<>]*)?', url)
        if not m or len(url) > 400 or re.fullmatch('[\\d.]+', m.group(1)) or ('.' not in m.group(1)):
            return ''
        return url

    def renew_items(self, where: str) -> list:
        sub = self.sub or {}
        info = self.renew_info()
        if not isinstance(info, dict):
            return []
        ended = str(sub.get('code') or '') == '110'
        days = sub.get('days_left')
        soon = not sub.get('code') and (not sub.get('trial')) and isinstance(days, (int, float)) and (days <= self.RENEW_SOON_DAYS)
        if where != ('beside' if ended else 'top' if soon else 'account'):
            return []
        if getattr(self, 'pay', None) and where != 'account':
            return []
        top = where != 'account'
        p = 'prenew' if top else 'renew'
        busy = getattr(self, 'renewing', False)
        out = [('head', p + 'h', 1, '', 'Renew')] if not top else []
        if soon:
            out.append(('text', p + 't', 1, '', 'Your subscription ends today.' if days <= 1 else f'Your subscription ends in {int(days)} days.'))
        url = self.web_address(info.get('url'))
        if url:
            out.append(('button', p + 'open', 1, '', 'Renew'))
            out.append(('muted', p + 'w', 1, '', 'You pay from your own wallet; the days are added to this key by themselves: nothing to enter, your player and this computer stay as they are.' if info.get('direct') else 'You get a key there. Enter it below: its days are added to this subscription, and your player and this computer stay as they are.'))
        if info.get('code'):
            out += [('input', p + 'code', not busy, '', 'A key you bought (CAI-...)'), ('button', p + 'use', not busy, '', 'Adding...' if busy else 'Add its days to my subscription')]
        if getattr(self, 'renew_note', ''):
            out.append(('text', p + 'n', 1, '', self.renew_note))
        return out + [('gap', p + 'g', 1, '', '')] if out and where != 'beside' else out
    BUY_WATCH_S = 900.0

    def can_buy(self) -> bool:
        info = (self.sub or {}).get('renew')
        return isinstance(info, dict) and bool(self.web_address(info.get('url')))

    PAY_WHAT = {'renew': 'Renew your subscription', 'switch': 'One more player switch', 'player': 'A place for another player'}
    PAY_COINS = ('USDC', 'USDT', 'PYUSD', 'SOL')
    PAY_PLANS = (('week', '1 week'), ('month', '1 month'))
    PAY_POLL_S = 4.0
    PAY_WHY = {'158': 'This key cannot take another player place. Tell us under Help.', '160': 'This payment was already started once. Press Try again for a new one.', '161': 'This payment waited too long before it was started. Press Try again for a new one.', '162': 'This plan is renewed by us, not here. Tell us under Help and we renew it for you.', '163': 'This key already has a payment open. Finish that one or let it end, then start again.', '164': 'Too many payments are open right now. Try again in a few minutes.', '165': 'The price of SOL cannot be read right now. Pay with USDC, or try again in a minute.', '166': 'Too many tries from this computer. Wait a few minutes, then try again.', '167': 'Payments are paused right now. Nothing was taken: try again later.', '168': 'The server did not answer. Nothing was taken: try again in a minute.', '169': 'This payment could not be found. Press Try again for a new one.'}
    PAY_DOWN = 'Payments cannot be reached right now. Nothing was taken: try again in a minute.'

    @staticmethod
    def pay_base(url: str) -> str:
        from urllib.parse import urlsplit
        parts = urlsplit(url)
        return f'{parts.scheme}://{parts.netloc}'

    def _pay_call(self, path: str, said: dict | None=None, base: str='') -> dict:
        base = base or (getattr(self, 'pay', None) or {}).get('base') or ''
        if not base:
            raise ValueError('no pay service')
        body, _ = self.loader.call(path, json.dumps(said).encode() if said is not None else None, {'User-Agent': 'ClashAI/' + str(self.version())[:40], 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=15, server=base)
        answer = json.loads(body or b'{}')
        if not isinstance(answer, dict):
            raise ValueError('not an object')
        return answer

    @staticmethod
    def _pay_money(value) -> str:
        if isinstance(value, bool) or value is None:
            return ''
        if isinstance(value, (int, float)):
            return f'${value:g}'
        text = str(value).strip()[:16]
        if re.fullmatch('\\d+(\\.\\d+)?', text):
            return '$' + (text[:-3] if text.endswith('.00') else text)
        return text
    PAY_LINK_S = 600.0

    def pay_link(self, what: str, pay: dict) -> str:
        kept = getattr(self, 'pay_links', {}).get(what)
        if kept and time.time() - kept[1] < self.PAY_LINK_S:
            return kept[0]
        try:
            url = self.web_address(self._renew_call({'do': 'link', 'what': what}).get('url'))
        except Exception as error:
            if str(getattr(error, 'code', '')) == '119':
                pay['note'] = 'Too many tries in the last hour. Nothing was taken: wait a while, then try again.'
            return ''
        from urllib.parse import parse_qs, urlsplit
        if not url or not re.fullmatch('[A-Za-z0-9_-]{8,200}', (parse_qs(urlsplit(url).query).get('k') or [''])[0]):
            return ''
        self.pay_links = {**getattr(self, 'pay_links', {}), what: (url, time.time())}
        return url

    def pay_open(self, what: str='renew') -> None:
        if getattr(self, 'pay_opening', False):
            return
        self.pay_opening = True
        pay = {'what': what, 'k': '', 'base': '', 'tier': '', 'prices': {}, 'plan': 'week', 'coins': self.PAY_COINS[:1], 'coin': self.PAY_COINS[0], 'order': None, 'state': 'down', 'note': '', 'busy': False}
        try:
            from urllib.parse import parse_qs, urlsplit
            for attempt in (1, 2):
                url = self.pay_link(what, pay)
                token = (parse_qs(urlsplit(url).query).get('k') or [''])[0] if url else ''
                if not re.fullmatch('[A-Za-z0-9_-]{8,200}', token):
                    return
                pay.update(k=token, base=self.pay_base(url))
                try:
                    link = self._pay_call('/pay/link?k=' + token, base=pay['base'])
                    stale = '160' if link.get('used') else '161' if link.get('expired') else ''
                except Exception as error:
                    stale = str(getattr(error, 'code', ''))
                    if stale not in ('160', '161', '169'):
                        pay['note'] = self.PAY_WHY.get(stale, '')
                        return
                if not stale:
                    break
                self.pay_links = {k: v for k, v in getattr(self, 'pay_links', {}).items() if k != what}
                pay['note'] = self.PAY_WHY[stale]
                if attempt == 2:
                    return
            pay['note'] = ''
            prices = link.get('prices') if isinstance(link.get('prices'), dict) else {}
            coins = tuple((c for c in self.PAY_COINS if c in (link.get('coins') or ()))) or self.PAY_COINS[:1]
            pay.update(what=str(link.get('what') or what), tier=str(link.get('tier') or '')[:40], prices=prices, plan='month' if 'month' in prices and 'week' not in prices else 'week', coins=coins, coin=coins[0], state='choose')
            had = link.get('open_order')
            if not prices:
                pay.update(state='contact', contact=str(link.get('contact') or '')[:300])
            elif isinstance(had, dict) and had.get('order') and had.get('address') and (had.get('state') in ('waiting', 'seen')):
                self._pay_ends(had)
                self._pay_claim_seen(pay, had)
                pay.update(order=had, state=had['state'], coin=str(had.get('coin') or coins[0]))
        finally:
            with self.lock:
                self.pay = pay
                self.renew_note = ''
            self.pay_opening = False
            if pay.get('order'):
                self.buy_watch_until = time.time() + self.BUY_WATCH_S
                self.background(self.pay_watch)

    def pay_plans(self) -> list:
        pay = getattr(self, 'pay', None) or {}
        prices = pay.get('prices') or {}
        return [(plan, f'{words}: {self._pay_money(prices[plan])}') for plan, words in self.PAY_PLANS if plan in prices]

    @staticmethod
    def _pay_ends(order: dict) -> None:
        left, until = (order.get('seconds_left'), order.get('until'))
        if isinstance(left, (int, float)) and (not isinstance(left, bool)):
            order['ends_at'] = time.time() + float(left)
        elif isinstance(until, (int, float)) and (not isinstance(until, bool)):
            order['ends_at'] = time.time() + float(until) if until < 10 ** 7 else float(until)
        else:
            order['ends_at'] = time.time() + 3600
    TXID = re.compile('[1-9A-HJ-NP-Za-km-z]{60,100}|0x[0-9a-fA-F]{64}')
    CLAIM_LATER = 'This cannot be checked here right now. Nothing is lost: try again in a minute.'

    @staticmethod
    def _pay_claim_seen(pay: dict, said: dict) -> None:
        told = said.get('claim')
        if isinstance(told, dict) and told.get('state') == 'proof' and told.get('amount') and told.get('to'):
            left = told.get('seconds_left')
            pay['claim'] = {'state': 'proof', 'amount': str(told['amount'])[:24], 'from': str(told.get('from') or '')[:24], 'to': str(told['to'])[:120], 'missing': bool(told.get('missing')), 'ends_at': time.time() + (float(left) if isinstance(left, (int, float)) and (not isinstance(left, bool)) else 1800.0)}
        elif isinstance(told, dict) and told.get('state') == 'by_hand':
            pay['claim'] = {'state': 'by_hand'}
        elif told == 'open':
            if not isinstance(pay.get('claim'), dict):
                pay['claim'] = 'open'
        elif not isinstance(pay.get('claim'), dict) or pay['claim'].get('state') == 'proof':
            pay['claim'] = None

    @staticmethod
    def _pay_proof_open(pay: dict) -> bool:
        claim = pay.get('claim')
        return isinstance(claim, dict) and claim.get('state') == 'proof' and (time.time() < float(claim.get('ends_at') or 0) + 120)

    def pay_claim(self) -> None:
        pay = getattr(self, 'pay', None)
        order = (pay or {}).get('order') or {}
        if not pay or not order.get('order') or pay.get('claim_busy') or (pay.get('claim') != 'open'):
            return
        txid = ''.join(str((getattr(self.window, 'texts', None) or {}).get('payclaimtx') or '').split())
        if not self.TXID.fullmatch(txid):
            pay['claim_note'] = 'That does not look like a transaction ID. Copy it whole from your wallet or exchange.'
            return
        pay['claim_busy'], pay['claim_note'] = (True, '')
        try:
            secret = {'receipt': pay['receipt']} if pay.get('receipt') else {'k': pay.get('k') or ''}
            said = self._pay_call('/pay/claim', {'order': str(order['order']), **secret, 'txid': txid})
            proof = said.get('proof')
            if isinstance(proof, dict) and proof.get('amount') and proof.get('to'):
                minutes = proof.get('minutes')
                pay['claim'] = {'state': 'proof', 'amount': str(proof['amount'])[:24], 'from': str(proof.get('from') or '')[:24], 'to': str(proof['to'])[:120], 'missing': 'missing part' in str(said.get('note') or '').lower(), 'ends_at': time.time() + 60.0 * (float(minutes) if isinstance(minutes, (int, float)) else 30.0)}
                self.background(self.pay_watch)
            elif said.get('by_hand'):
                pay['claim'] = {'state': 'by_hand'}
            elif said.get('wait'):
                pay['claim_note'] = 'We do not see that payment yet. Try again in a minute.'
            else:
                pay['claim_note'] = self.CLAIM_LATER
        except Exception as error:
            code = str(getattr(error, 'code', '') or '')
            if code == '172':
                pay['claim'] = {'state': 'by_hand'}
            elif code in ('170', '171'):
                pay['claim'], pay['claimbox'] = (None, False)
                pay['note'] = 'This payment cannot be checked here. If you paid, it is not lost: tell us under Help.'
            else:
                pay['claim_note'] = self.PAY_WHY.get(code) if code in ('166', '167', '168') else self.CLAIM_LATER
        finally:
            pay['claim_busy'] = False

    def pay_claim_items(self, pay: dict, where: str) -> list:
        claim = pay.get('claim')
        if isinstance(claim, dict) and claim.get('state') == 'by_hand':
            return [('ok', 'payclaimhand', 1, '', 'We will check this payment by hand. Nothing is lost. To follow it up, send us a line under Help.')]
        if self._pay_proof_open(pay):
            left = max(0, int(float(claim['ends_at']) - time.time()))
            return [('text', 'payclaimp', 1, '', f"We found that payment. To show it is yours, send exactly {claim['amount']} (the same coin, on the same network) from the SAME wallet" + (f" ({claim['from']})" if claim['from'] else '') + f' to this address within {max(1, round(left / 60))} minutes. That amount is received and not returned.' + (' It is the missing part of your payment.' if claim.get('missing') else '')), ('text', 'payclaimto', 1, '', claim['to']), ('button', 'payclaimcopyamount', 1, '', 'Copy that amount'), ('button', 'payclaimcopyaddress', 1, '', 'Copy that address'), ('text', 'payclaimwait', 1, '', f'Waiting for it: {left // 60}:{left % 60:02d} left.')]
        if claim != 'open':
            return []
        if where == 'waiting' and (not pay.get('claimbox')):
            return [('button', 'payclaimopen', 1, '', 'I paid, and it does not show')]
        busy = pay.get('claim_busy')
        return [('text', 'payclaimh', 1, '', 'Paid, but it does not show here? Paste the transaction ID of your payment (your wallet or exchange shows it).'), ('input', 'payclaimtx', not busy, '', 'Transaction ID'), ('button', 'payclaimgo', not busy, '', 'Checking...' if busy else 'Check my payment')] + ([('text', 'payclaimn', 1, '', pay['claim_note'])] if pay.get('claim_note') else [])

    def pay_order(self) -> None:
        pay = getattr(self, 'pay', None)
        if not pay or pay.get('busy') or pay.get('order'):
            return
        pay['busy'], pay['note'] = (True, '')
        try:
            said = {'k': pay['k'], 'coin': pay['coin']}
            if pay['what'] == 'renew':
                said['plan'] = pay['plan']
            order = self._pay_call('/pay/order', said)
            if not (order.get('order') and order.get('address') and (order.get('amount_exact') is not None)):
                raise ValueError('no order')
            self._pay_ends(order)
            self._pay_claim_seen(pay, order)
            pay.update(order=order, state='waiting')
            self.buy_watch_until = time.time() + self.BUY_WATCH_S
            self.background(self.pay_watch)
        except Exception as error:
            code = str(getattr(error, 'code', '') or '')
            if code in ('160', '161', '169'):
                pay.update(state='down', note=self.PAY_WHY[code])
                self.pay_links = {k: v for k, v in getattr(self, 'pay_links', {}).items() if k != pay['what']}
            else:
                pay['note'] = self.PAY_WHY.get(code) or 'The order could not be made right now. Nothing was taken: press Continue again in a minute.'
        finally:
            pay['busy'] = False

    def pay_watch(self) -> None:
        pay = getattr(self, 'pay', None)
        order = (pay or {}).get('order') or {}
        ident = str(order.get('order') or '')
        if pay is None or pay.get('watching'):
            return
        pay['watching'] = True
        while pay is getattr(self, 'pay', None) and (pay.get('state') in ('waiting', 'seen') or (pay.get('state') == 'expired' and self._pay_proof_open(pay))):
            try:
                said = self._pay_call('/pay/order/' + ident)
                state = str(said.get('state') or '')
                if state in ('waiting', 'seen', 'applied', 'expired', 'held'):
                    pay['state'] = state
                    self._pay_claim_seen(pay, said)
                    if state == 'applied':
                        pay['applied'] = said.get('applied') if isinstance(said.get('applied'), dict) else {}
                        code = str(said.get('supporter_code') or pay['applied'].get('supporter_code') or '')
                        pay['supporter'] = code if re.fullmatch('SUP-[A-Z0-9]{4,12}(-[A-Z0-9]{4,12}){0,3}', code) else ''
                    if state == 'held':
                        pay['held'] = str(said.get('held') or '')[:300]
            except Exception:
                pass
            if pay.get('state') == 'waiting' and time.time() > float(order.get('ends_at') or 0) + 120:
                pay['state'] = 'expired'
            if pay.get('state') in ('waiting', 'seen') or (pay.get('state') == 'expired' and self._pay_proof_open(pay)):
                time.sleep(self.PAY_POLL_S)
        pay['watching'] = False
        if pay and pay.get('state') in ('applied', 'expired', 'held'):
            self.pay_links = {k: v for k, v in getattr(self, 'pay_links', {}).items() if k != pay.get('what')}
        if pay and pay.get('state') == 'applied':
            try:
                self.check_status()
            except Exception:
                pass

    @staticmethod
    def copy_text(text: str) -> bool:
        import subprocess
        try:
            if sys.platform == 'win32':
                data = str(text)
                data = data.encode('ascii') if data.isascii() else b'\xff\xfe' + data.encode('utf-16-le')
                done = subprocess.run(['clip'], input=data, timeout=5, creationflags=134217728)
            else:
                done = subprocess.run(['pbcopy'], input=str(text).encode(), timeout=5)
            return done.returncode == 0
        except Exception:
            return False

    def pay_press(self, ident: str, value: str='') -> None:
        pay = getattr(self, 'pay', None)
        if not pay:
            return
        order = pay.get('order') or {}
        if ident == 'payplan' and (not order):
            plans = self.pay_plans()
            if value.isdigit() and int(value) < len(plans):
                pay['plan'] = plans[int(value)][0]
        elif ident == 'paycoin' and (not order):
            coins = pay.get('coins') or self.PAY_COINS
            if value.isdigit() and int(value) < len(coins):
                pay['coin'] = coins[int(value)]
        elif ident == 'paygo':
            self.background(self.pay_order)
        elif ident == 'paycopysupporter' and pay.get('supporter'):
            pay['note'] = 'The command is copied.' if self.copy_text('/supporter ' + pay['supporter']) else 'It could not be copied: type it as shown.'
        elif ident == 'payclaimopen':
            pay['claimbox'] = True
        elif ident == 'payclaimgo':
            self.background(self.pay_claim)
        elif ident in ('payclaimcopyamount', 'payclaimcopyaddress') and isinstance(pay.get('claim'), dict):
            what = ('amount', 'That amount') if ident == 'payclaimcopyamount' else ('to', 'That address')
            pay['note'] = f'{what[1]} is copied.' if self.copy_text(str(pay['claim'].get(what[0]) or '')) else f'{what[1]} could not be copied: type it as shown.'
        elif ident in ('paycopyamount', 'paycopyaddress', 'paycopymemo'):
            what = {'paycopyamount': ('amount_exact', 'The amount'), 'paycopyaddress': ('address', 'The address'), 'paycopymemo': ('memo', 'The memo')}[ident]
            pay['note'] = f'{what[1]} is copied.' if self.copy_text(str(order.get(what[0]) or '')) else f'{what[1]} could not be copied: select it by hand.'
        elif ident in ('payclose', 'paydone'):
            self.pay = None
        elif ident == 'payagain':
            what, self.pay = (pay['what'], None)
            self.background(lambda: self.pay_open(what))

    def pay_items(self) -> list:
        pay = getattr(self, 'pay', None)
        if not pay:
            return []
        what = pay['what']
        out = [('head', 'payh', 1, '', self.PAY_WHAT.get(what, 'Pay'))]
        order, state = (pay.get('order') or {}, pay.get('state'))
        if state == 'choose':
            if what == 'renew':
                plans = self.pay_plans()
                if pay.get('tier'):
                    out.append(('muted', 'paytier', 1, '', f"Your plan: {pay['tier']}. A renewal adds days to the same plan."))
                if plans:
                    current = next((i for i, (plan, _) in enumerate(plans) if plan == pay['plan']), 0)
                    out.append(('choice', 'payplan', 1, str(current), 'How long', [words for _, words in plans]))
            else:
                price = self._pay_money((pay.get('prices') or {}).get(what))
                out.append(('text', 'payprice', 1, '', (f'Price: {price}. ' if price else '') + ('It is added to this key by itself; then you switch here as before.' if what == 'switch' else 'The place is added to this key by itself; then link the new player in a battle.')))
            coins = list(pay.get('coins') or self.PAY_COINS)
            out += [('choice', 'paycoin', 1, str(coins.index(pay['coin']) if pay['coin'] in coins else 0), 'Pay with', coins), ('muted', 'paynet', 1, '', 'On the Solana network, from your own wallet or exchange.'), ('muted', 'paycard', 1, '', 'Today this takes crypto only. To pay by card, use an official reseller: they are listed at discord.gg/clashai.'), ('muted', 'payrisk', 1, '', 'Game accounts can be banned for using tools like this. We recommend Training Camp and friendly battles, not ranked play.'), ('button', 'paygo', not pay.get('busy'), '', 'One moment...' if pay.get('busy') else 'Continue'), ('button', 'payclose', 1, '', 'Cancel')]
        elif state in ('waiting', 'seen'):
            left = max(0, int(float(order.get('ends_at') or 0) - time.time()))
            amount, coin = (str(order.get('amount_exact')), str(order.get('coin') or pay['coin']))
            out += [('text', 'payamount', 1, '', f'Send exactly {amount} {coin} (Solana network) to this address:'), ('text', 'payaddress', 1, '', str(order.get('address'))), ('button', 'paycopyamount', 1, '', 'Copy the amount'), ('button', 'paycopyaddress', 1, '', 'Copy the address')]
            if order.get('memo'):
                out += [('text', 'paymemo', 1, '', f"Memo (must be included): {order['memo']}"), ('button', 'paycopymemo', 1, '', 'Copy the memo')]
            if order.get('qr'):
                out.append(('qr', 'payqr', 1, str(order['qr'])[:600], ''))
            out.append(('muted', 'payexact', 1, '', 'Send exactly this amount, in one payment. A wallet that scans the code (where one is shown) is the fastest: seen in under a minute. Typed by hand, for example from an exchange, the exact amount is the only thing that shows the payment is yours (the amount that arrives must be this one, so any fee goes on top); it can take a few minutes to be found, and it is never lost.'))
            out.append(('ok' if state == 'seen' else 'text', 'paystate', 1, '', 'Payment seen. Waiting for the network to confirm it: a moment more.' if state == 'seen' else f'Waiting for your payment. This order is open for {left // 60}:{left % 60:02d}.'))
            if state == 'waiting':
                out += self.pay_claim_items(pay, 'waiting')
            out.append(('button', 'payclose', 1, '', 'Close'))
            if state == 'waiting':
                out.append(('muted', 'paylater', 1, '', 'You can close this and pay later within that time: what you paid for is added to your key by itself.'))
        elif state == 'applied':
            added = pay.get('applied') or {}
            days = added.get('days')
            done = f'Paid. +{days:g} days are on your key.' if isinstance(days, (int, float)) and days else 'Paid. One more player switch is on your key.' if what == 'switch' else 'Paid. A place for another player is on your key.' if what == 'player' else 'Paid. It is on your key.'
            if what == 'renew' and added.get('expires'):
                done += f" It now runs until {str(added['expires'])[:20]}."
            out.append(('ok', 'paydoneline', 1, '', done))
            if pay.get('supporter'):
                out += [('text', 'paysupporter', 1, '', f"Get the Supporter role at discord.gg/clashai: type /supporter {pay['supporter']} there."), ('button', 'paycopysupporter', 1, '', 'Copy that command')]
            out.append(('button', 'paydone', 1, '', 'Done'))
        elif state == 'held':
            out += [('ok', 'payheld', 1, '', 'Your payment arrived. It is being added to your key by hand: nothing is lost and there is nothing to send again.'), ('button', 'paydone', 1, '', 'Close')]
        elif state == 'down':
            out += [('warn', 'paydown', 1, '', pay.get('note') or self.PAY_DOWN), ('button', 'payagain', not getattr(self, 'pay_opening', False), '', 'Try again'), ('button', 'payclose', 1, '', 'Close')]
            return out + [('gap', 'payg', 1, '', '')]
        elif state == 'contact':
            out += [('text', 'paycontact', 1, '', pay.get('contact') or 'This plan is renewed by us, not here. Tell us under Help and we renew it for you.'), ('button', 'payclose', 1, '', 'Close')]
        else:
            out += [('warn', 'payended', 1, '', 'This order has ended and nothing was added. If you did send the money, it is not lost: tell us under Help, with the time you sent it.'), *self.pay_claim_items(pay, 'expired'), ('button', 'payagain', 1, '', 'Start again'), ('button', 'payclose', 1, '', 'Close')]
        if pay.get('note'):
            out.append(('text', 'paynote', 1, '', pay['note']))
        return out + [('gap', 'payg', 1, '', '')]

    def renew_use(self, code: str) -> None:
        if getattr(self, 'renewing', False):
            return
        code = code.strip().upper()
        if not re.fullmatch('CAI-[A-Z0-9]{4}(-[A-Z0-9]{4}){3}', code):
            self.renew_note = self.RENEW_WHY['unknown']
            return
        self.renewing, self.renew_note = (True, '')
        before = self.sub.get('days_left')
        try:
            answer = self._renew_call({'code': code})
            if not answer.get('renewed'):
                self.renew_note = self.RENEW_WHY.get(str(answer.get('why') or ''), 'That key could not be added. Nothing was used up: try again, or send it to support under Help.')
                return
            days = answer.get('days') if isinstance(answer.get('days'), (int, float)) else None
            after = answer.get('days_left')
            until = f" It now runs until {answer['expires']}." if answer.get('expires') else ''
            ended = str(self.sub.get('code') or '') == '110'
            with self.lock:
                if isinstance(after, (int, float)) and (not ended):
                    self.sub = {**self.sub, 'days_left': after, **({'expires': answer['expires']} if answer.get('expires') else {})}
                self.claim_shown = {'at': time.time(), 'from': before if isinstance(before, (int, float)) and (not ended) else None, 'to': after, 'line': (f'+{days:g} days added to your subscription.' if days else 'Renewed.') + until}
                self.days_seen = None
            self.save()
            if ended:
                self.check_status()
        except Exception as error:
            number = getattr(error, 'code', '')
            self.renew_note = self.explain(number) if number and str(number) != '131' else 'That did not go through. Nothing was used up: try again in a minute.'
        finally:
            self.renewing = False

    def days_watch(self) -> None:
        sub = self.sub or {}
        days, key = (sub.get('days_left'), sub.get('license'))
        if sub.get('code') or sub.get('trial') or (not key) or (not isinstance(days, (int, float))):
            return
        key = hashlib.sha256(str(key).encode()).hexdigest()[:12]
        seen = getattr(self, 'days_seen', None)
        if isinstance(seen, dict) and seen.get('key') == key and isinstance(seen.get('days'), (int, float)):
            if days == seen['days']:
                return
            shown = getattr(self, 'claim_shown', None)
            if days - seen['days'] >= 2 and (not (shown and time.time() - shown['at'] < self.OFFER_SHOW_S)):
                until = f" It now runs until {sub['expires']}." if sub.get('expires') else ''
                self.claim_shown = {'at': time.time(), 'from': seen['days'], 'to': days, 'line': f"+{days - seen['days']:g} days added to your subscription." + until}
        self.days_seen = {'key': key, 'days': days}
        self.save()
    OFFER_SHOW_S = 12.0

    def offers(self) -> list:
        out = []
        for o in (self.sub or {}).get('offers') or []:
            if isinstance(o, dict) and o.get('id') is not None and (str(o['id']) not in self.claimed):
                out.append({'id': str(o['id'])[:40], 'title': str(o.get('title') or 'A gift for you')[:80], 'text': str(o.get('text') or '')[:300], 'days': o.get('days')})
        return out[:3]

    def offer_hint_items(self) -> list:
        offers = self.offers()
        if not offers or self.page in (None, 'notif'):
            return []
        more = f' (and {len(offers) - 1} more)' if len(offers) > 1 else ''
        return [('ok', 'giftline', 1, '', f"{offers[0]['title']}{more}: open Notifications to claim it."), ('button', 'gonotif', 1, '', 'Open Notifications'), ('gap', 'giftg', 1, '', '')]


    def offer_items(self) -> list:
        items = []
        shown = getattr(self, 'claim_shown', None)
        if shown and time.time() - shown['at'] < self.OFFER_SHOW_S:
            items += [('ok', 'claimed', 1, '', shown['line']), ('gap', 'claimg', 1, '', '')]
        busy = getattr(self, 'claiming', '')
        for o in self.offers():
            days = o['days']
            what = f'Claim {days} days' if isinstance(days, (int, float)) and days else 'Claim'
            items += [('head', f"offerh{o['id']}", 1, '', o['title'])]
            if o['text']:
                items.append(('text', f"offert{o['id']}", 1, '', o['text']))
            items.append(('button', f"claim:{o['id']}", busy != o['id'], '', 'Claiming...' if busy == o['id'] else what))
            if getattr(self, 'claim_note', '') and getattr(self, 'claim_note_for', '') == o['id']:
                items.append(('text', f"offern{o['id']}", 1, '', self.claim_note))
            items.append(('gap', f"offerg{o['id']}", 1, '', ''))
        return items

    def claim(self, ident: str) -> None:
        if getattr(self, 'claiming', '') or ident in self.claimed:
            return
        offer = next((o for o in self.offers() if o['id'] == ident), None)
        if offer is None:
            return
        self.claiming, self.claim_note = (ident, '')
        before = self.sub.get('days_left')
        try:
            token = self.loader._license().get('token') or ''
            body, _ = self.loader.call('/claim', json.dumps({'id': ident}).encode(), {'X-Key': token, 'X-Version': self.version(), 'Content-Type': 'application/json'}, timeout=15)
            answer = json.loads(body or b'{}')
            already = bool(answer.get('already'))
            if not answer.get('claimed', True) and (not already):
                raise RuntimeError('not claimed')
            with self.lock:
                self.claimed.add(ident)
                days = answer.get('days') if isinstance(answer.get('days'), (int, float)) else offer['days']
                days = days if isinstance(days, (int, float)) and (not already) else None
                after = answer.get('days_left')
                if not isinstance(after, (int, float)):
                    after = before + days if isinstance(before, (int, float)) and days else before
                fresh = {k: answer[k] for k in ('expires', 'seconds_left') if k in answer}
                self.sub = {**self.sub, **fresh, 'days_left': after, 'offers': [o for o in self.sub.get('offers') or [] if str(o.get('id')) != ident]}
                until = f" It now runs until {answer['expires']}." if answer.get('expires') else ''
                self.claim_shown = {'at': time.time(), 'from': before if days else None, 'to': after, 'line': 'You had claimed this already.' + until.replace(' It now runs', ' Your subscription runs') if already else (f'+{days:g} days added to your subscription.' if days else 'Claimed.') + until}
                if not any((n.get('id') == 'claim:' + ident for n in self.inbox)):
                    self.inbox = (self.inbox + [{'id': 'claim:' + ident, 'kind': 'claim', 'at': time.strftime('%Y-%m-%d %H:%M'), 'text': f"{offer['title']}: " + self.claim_shown['line'][:1].lower() + self.claim_shown['line'][1:]}])[-10:]
            self.save()
        except Exception as error:
            code = getattr(error, 'code', '')
            self.claim_note_for = ident
            self.claim_note = self.explain(code) if code and str(code) not in ('131', '199') else 'That could not be claimed right now. Nothing was lost: press it again in a minute.'
        finally:
            self.claiming = ''

    def days_shown(self, days):
        shown = getattr(self, 'claim_shown', None)
        if not shown or not isinstance(shown.get('from'), (int, float)) or (not isinstance(shown.get('to'), (int, float))):
            return days
        part = (time.time() - shown['at']) / 1.8
        if part >= 1:
            return days
        return int(shown['from'] + (shown['to'] - shown['from']) * max(0.0, part))

    def check_items(self) -> list:
        busy = getattr(self, 'checking_net', False)
        out = [('button', 'checknet', not busy, '', 'Checking...' if busy else 'Check my connection')]
        if getattr(self, 'check_result', ''):
            out.append(('text', 'checkresult', 1, '', self.check_result))
        return out

    def check_connection(self) -> None:
        self.checking_net, self.check_result = (True, '')
        try:
            trips, kept = ping_trips(self.loader)
            self.check_result = connection_words(trips, kept)
        finally:
            self.checking_net = False
    def my_check(self) -> None:
        self.my_checking = True
        try:
            self.check_status()
        except Exception:
            pass
        finally:
            self.my_checked_at, self.my_checking = (time.time(), False)

    def my_findings(self, items: list) -> list:
        sub = self.sub or {}
        code = str(sub.get('code') or '')
        running = [d for d in self.devices if d.get('reachable')]
        renew = 'prenewopen' if isinstance(self.renew_info(), dict) else ''
        out = []
        if self.status_error:
            out.append(('Clash AI cannot reach its server from this computer right now, so it cannot check your key. Check your internet, then try the connection check below.', '', ''))
        elif self.free():
            row, fetch, why = self.free_parts()
            if sub.get('ended'):
                out.append(('Your key has ended. This computer plays with Standard Free Version until you renew.', renew, 'Renew'))
            if self.free_through_server():
                pass
            elif row is None:
                out.append((why, '', ''))
            elif fetch.state == 'running':
                out.append(('Standard Free Version is still downloading: its percent is on the Main page.', '', ''))
            elif not fetch.here(row) and (not self.free_through_server()):
                out.append(('Standard Free Version is not on this computer yet: it needs one download.', 'fvget', 'Download and play'))
        elif not code and (not sub.get('license')):
            out.append(('Clash AI is still checking your key. Press the button again in a moment.', '', ''))
        elif code == '102':
            moves = getattr(self, 'moves', None) or {}
            can = isinstance(moves.get('left'), (int, float)) and moves['left'] > 0
            out.append(('Your key is on another computer now. One key works on one computer.' + ('' if can else ' The line at the top of this window says when it can be moved here.'), 'movehere' if can else '', 'Move my key to this computer'))
        elif code == '105':
            switches = sub.get('switches')
            left = switches.get('left') if isinstance(switches, dict) else None
            words = 'The game is on a player that is not linked to your key.'
            if any((d.get('switch_ask') for d in running)):
                out.append((words + ' Answer the question at the top of this window: Yes switches your key to that player.', '', ''))
            elif isinstance(left, (int, float)) and left > 0:
                out.append((words + f' You can switch your key to it yourself ({int(left)} free left).' + ('' if running else ' Start the consoles first.'), 'pswitchstart' if running else '', 'Switch my key to this player'))
            elif isinstance(left, (int, float)) and self.can_buy():
                out.append((words + ' The free switches of this key are used; one more can be bought.', 'pswitchbuy', 'Buy a switch'))
            else:
                out.append((words + ' Log in to the game with the linked player.', '', ''))
        elif code == '110':
            out.append(('Your subscription has ended.' + ('' if renew else ' Enter a new code with the button at the top.'), renew, 'Renew'))
        elif code:
            out.append((self.explain(code), '', ''))
        else:
            days = sub.get('days_left')
            if sub.get('license') and (not sub.get('trial')) and isinstance(days, (int, float)) and (days <= self.RENEW_SOON_DAYS):
                out.append(('Your subscription ends today.' if days <= 1 else f'Your subscription ends in {int(days)} days.', renew, 'Renew'))
        if self.needs_binding:
            out.append(('No player is linked to your key yet. Start the consoles and a battle: Clash AI shows the player and asks before it links.', '', ''))
        for o in self.offers():
            out.append((f"A gift is waiting for this key: {o['title']}.", 'gonotif', 'Open Notifications'))
        if self.notices():
            out.append(('There is a new message from us.', 'gonotif', 'Open Notifications'))
        if sub.get('update_available') or getattr(self, 'window_ready', False):
            out.append(('A newer Clash AI is ready. Press Update between battles.', 'update', 'Update'))
        said = set()
        for it in items:
            line = str(it[4] or '')
            if it[1] == 'maint' or (it[0] in ('error', 'warn') and it[1] not in ('refusal', 'statuserr')) or (it[0] == 'text' and self.explain('207') in line):
                if line and line not in said:
                    said.add(line)
                    out.append((line, '', ''))
        if not out and (not running) and sub.get('license'):
            out.append(('The consoles are not started. Clash AI plays only while they run.', 'tab:play', 'Open Main'))
        return out

    def my_check_items(self, items: list) -> list:
        busy = getattr(self, 'my_checking', False)
        out = [('button', 'checkme', not busy, '', 'Checking...' if busy else 'Check my Clash AI')]
        if not getattr(self, 'my_checked_at', 0.0):
            return out + [('muted', 'checkmeh', 1, '', 'Looks at your key, this computer and the game, and shows what to do.'), ('gap', 'checkg', 1, '', '')]
        found = self.my_findings(items)
        if not found:
            sub = self.sub or {}
            days = sub.get('days_left')
            out.append(('ok', 'checkme0', 1, '', 'Clash AI sees nothing wrong: Standard Free Version is on this computer and the consoles are running.') if self.free() else ('ok', 'checkme0', 1, '', 'Clash AI sees nothing wrong: your key is valid' + (f' ({int(days)} days left)' if isinstance(days, (int, float)) and (not sub.get('trial')) else '') + ', the server answers and the consoles are running.'))
        playing = any((d.get('in_battle') for d in self.devices))
        for i, (words, ident, label) in enumerate(found):
            out.append(('ok' if ident == 'gonotif' else 'text', f'checkme{i}', 1, '', words))
            if ident:
                out.append(('button', f'checkdo{i}:{ident}', 0 if ident == 'update' and playing else 1, '', label))
        out += [('muted', 'checksayh', 1, '', 'Not solved? Say what is wrong in one line and send it. What this check found goes with it, and the answer comes to Notifications.'), ('input', 'checksay', 1, '', 'What is wrong?'), ('button', 'checksend', not self.reporting, '', 'Sending...' if self.reporting else 'Send to support')]
        return out + [('gap', 'checkg', 1, '', '')]
    CHANGE_KEY_S = 30.0

    def key_items(self) -> list:
        armed = time.time() - getattr(self, 'change_key_at', 0.0) < self.CHANGE_KEY_S
        if not armed:
            return [('button', 'changekey', 1, '', 'Use another key')]
        playing = any((d.get('in_battle') for d in self.devices))
        return [('muted', 'changekeynote', 1, '', 'This computer forgets its key and asks for one. Your key and its time are kept - you can enter it again.' + (' (After the battle under way.)' if playing else '')), ('button', 'changekeyyes', 0 if playing else 1, '', 'Yes, enter another key')]
    REPORT_EVERY = 600.0

    @staticmethod
    def shown_codes(items: list) -> list[str]:
        codes = []
        for it in items:
            if it[0] in ('error', 'warn'):
                for code in re.findall('Error (\\d{3})', str(it[4] or '')):
                    if code not in codes:
                        codes.append(code)
        return codes

    def help_items(self) -> list:
        if not getattr(self, 'help_open', False):
            return [('gap', 'hg', 1, '', ''), ('button', 'helpopen', 1, '', 'Something wrong?')]
        out = [('gap', 'hg', 1, '', ''), ('muted', 'helph', 1, '', 'Say what is wrong in a few words, or type the error number.'), ('input', 'helptext', 1, '', 'What is wrong?'), ('button', 'helpfind', 1, '', 'Find an answer')]
        for i, (title, steps) in enumerate(getattr(self, 'help_found', ())):
            out.append(('text', f'helpt{i}', 1, '', title))
            out += [('text', f'helps{i}_{n}', 1, '', f'{n}. {step}') for n, step in enumerate(steps, 1)]
        if getattr(self, 'help_asked', ''):
            if not self.help_found:
                out.append(('text', 'helpnone', 1, '', 'No ready answer for that.'))
            out.append(('button', 'helpsend', not self.reporting, '', 'Sending...' if self.reporting else 'This did not help: send it to support'))
        out.append(('button', 'helpclose', 1, '', 'Close'))
        return out

    def help_find(self, text: str) -> None:
        import clashai_answers as A
        text = ' '.join(str(text or '').split())[:200]
        found = []
        for code in dict.fromkeys(re.findall('(?<!\\d)([12]\\d\\d)(?!\\d)', text)):
            line = self.explain(code)
            if line != f'Error {code}':
                found.append((line, []))
        found += [(e['title'], list(e['steps'])) for e in A.find(text)]
        self.help_asked, self.help_found = (text, found[:3])

    def report_items(self, items: list) -> list:
        out = []
        if self.report_note and time.time() - self.report_note_at < 180:
            out.append(('ok' if self.report_note.startswith('Sent') else 'error', 'reportnote', 1, '', self.report_note))
        if any((it[0] in ('error', 'warn') and it[1] != 'maint' for it in items)):
            out += [('input', 'reporttext', 1, '', 'What happened? (optional, one line)'), ('button', 'reportsend', not self.reporting, '', 'Sending...' if self.reporting else 'Report a problem')]
        return out

    def console_lines(self) -> str:
        parts = []
        for d in self.devices:
            port = d.get('console')
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/api/report_log', timeout=3) as reply:
                    got = json.loads(reply.read() or b'{}')
            except Exception as error:
                parts.append(f"{d.get('name')} (console {port}): no answer ({type(error).__name__})")
                continue
            parts.append(f"{d.get('name')} (console {port}): mode {got.get('mode')}, status {got.get('status')}, health {got.get('health')}, reader error {got.get('reader_error') or '-'}, play again {got.get('autoplay')}")
            parts += [f'  {line}' for line in (got.get('lines') or [])[-30:]]
        return '\n'.join(parts) or '(no console running)'

    def send_user_report(self, note: str, checked: bool=False) -> None:
        with self.lock:
            items = self._view()
            found = [words for words, _, _ in self.my_findings(items)] if checked else None
        codes = self.shown_codes(items)
        code = codes[0] if codes else 'other'
        now = time.time()
        if now - self.user_reports.get(code, 0.0) < self.REPORT_EVERY:
            left = int(self.REPORT_EVERY - (now - self.user_reports[code])) // 60 + 1
            self.report_note = f'Already sent for this error. You can send it again in {left} min.' if code != 'other' else f'Already sent. You can send another report in {left} min.'
            self.report_note_at = now
            return
        self.reporting = True
        try:
            text = '\n'.join([f'Error: {code}' + (f" (also shown: {', '.join(codes[1:])})" if codes[1:] else ''), f"Customer note: {note[:200] or '-'}", '', *(['Check my Clash AI found:'] + [f'  {w}' for w in found or ['  nothing wrong']] + [''] if found is not None else []), self.screen_text(items), '', 'Consoles:', self.console_lines()])
            failed = self._send_report(f'user report: {code}', text)
            if failed:
                self.report_note = f'Could not send it right now (Error {failed}). Check your internet, then press Report a problem again.'
            else:
                self.user_reports[code] = now
                meaning = self.explain(code) if code != 'other' else ''
                number = getattr(self, 'report_number', None)
                self.report_note = (f'Sent to support: report number {number}. The answer will appear in this window, under Notifications.' if number else 'Sent to support.') + (f' What this means: {meaning}' if meaning else '' if number else ' Support looks at it and answers you.')
        finally:
            self.reporting = False
            self.report_note_at = time.time()

    def _view(self) -> list:
        sub = self.sub
        items = []
        top = []
        if self.free():
            top.append(self.FREE_NAME)
        elif sub.get('license') and (not sub.get('code')) and sub.get('trial'):
            left = max(0, int(sub.get('seconds_left') or 0))
            top.append(f'Test time left: {left // 3600} h {left % 3600 // 60} min' if left >= 3600 else f'Test time left: {left // 60} min')
        elif sub.get('license') and (not sub.get('code')):
            days = sub.get('days_left')
            days = self.days_shown(days)
            top.append('No end date' if days is None else 'Ended' if days <= 0 else 'Last day' if days == 1 else f'{days} days left')
            if sub.get('daily_minutes'):
                top.append(f"Today {sub.get('minutes_today', 0):.0f} / {sub['daily_minutes']:.0f} min")
            if sub.get('top_trial_left'):
                left = max(0, int(sub['top_trial_left']))
                top.append(f'Test code: {left // 3600} h {left % 3600 // 60} min left' if left >= 3600 else f'Test code: {left // 60} min left')
        elif self.checking:
            top.append('Checking your subscription...')
        if sub.get('support_id') and (not sub.get('code')):
            top.append(f"Support ID: {sub['support_id']}")
        items.append(('muted', 'top', 1, '', '   ·   '.join(top)))
        if self.status_error:
            items.append(('error', 'statuserr', 1, '', self.explain(self.status_error)))
        elif getattr(self, 'status_soft', ''):
            items.append(('text', 'statussoft', 1, '', self.status_soft))
        for line in getattr(self, 'soft', ()):
            items.append(('text', f'soft{len(items)}', 1, '', line))
        for w in self.warnings:
            items.append(('text' if self.explain('207') in w else 'warn', f'w{len(items)}', 1, '', w))
        items += self.maintenance_items()
        if sub.get('update_available') or getattr(self, 'window_ready', False):
            playing = any((d.get('in_battle') for d in self.devices))
            items.append(('text', 'updtext', 1, '', 'A Clash AI update is available. Press Update between battles (it takes a few seconds; then press Start consoles again).' if sub.get('update_available') else 'A new version of the Clash AI window is ready. Press Update between battles: Clash AI closes and opens again by itself in a few seconds. Nothing to download.'))
            items.append(('button', 'update', 0 if playing else 1, '', 'Update'))
        if getattr(self, 'window_failed', ''):
            moved = 'Applications' in self.window_failed
            items.append(('text', 'updfail', 1, '', 'The window could not be updated; Clash AI works as before and offers it again tomorrow.' + (' On a Mac it helps to move Clash AI into the Applications folder and open it from there.' if moved else '')))
        if sub.get('code') and sub.get('code') not in ('bind', '106'):
            line = self.explain(sub['code'])
            if line == f"Error {sub['code']}" and sub.get('refusal'):
                line = self.say(sub['refusal'])
            own = self.move_items() + self.switch_items(beside=True) + self.renew_items('beside')
            if any((it[0] == 'button' for it in own)):
                for old, new in (('; ask us to move it\\.$', '.'), (', or ask us to change it\\.$', '.'), (' Buy a new week or month in the shop\\.$', '')):
                    line = re.sub(old, new, line)
            switches = sub.get('switches')
            if sub.get('code') == '105' and (not (isinstance(switches, dict) and (isinstance(switches.get('left'), (int, float)) and switches['left'] > 0 or self.can_buy()))):
                line = re.sub(', or switch (your|the) key to the player in the game\\.$', '.', line)
            if sub.get('code') == '110' and (not isinstance(self.renew_info(), dict)):
                line = re.sub(' Renew it \\(.*?\\), or enter a new code\\.$', ' Enter a new code to go on.', line)
            items.append(('error', 'refusal', 1, '', line))
            items += own
            if sub.get('code') == '105' and sub.get('max_accounts') is not None and (int(sub.get('accounts') or 0) < int(sub['max_accounts'])):
                items.append(('text', 'freeplace', 1, '', 'Your subscription has a free player ID place. To link this player ID: press Stop consoles, Start consoles, then start a Training Camp battle with it.'))
            if self.link_error and self.link_error != sub.get('refusal'):
                items.append(('error', 'linkerr2', 1, '', self.say(self.link_error)))
            if sub.get('code') in ('101', '102', '103', '110', '142'):
                items.append(('button', 'newcode', 1, '', 'Enter a new code'))
        for i, m in enumerate(self.messages):
            if m not in self.dismissed:
                items += [('text', f'msg{i}', 1, '', m), ('button', f'dismiss{i}', 1, '', 'Dismiss')]
        items.append(('gap', 'g1', 1, '', ''))
        if self.checking and (not sub):
            return items
        if self.needs_binding:
            items += [('head', 'linkh', 1, '', 'Link your player ID'), ('text', 'link1', 1, '', '1. Start the consoles below.'), ('text', 'link2', 1, '', '2. In Clash Royale, start a battle with the player you want (any mode; Clash AI does not play this one battle, so a Training Camp battle costs you nothing).' if any_mode(self.sub) else '2. In Clash Royale, start a Training Camp battle.'), ('text', 'link3', 1, '', '3. Clash AI reads your player ID in its first seconds and asks you here whether to link it to your key.'), ('muted', 'link4', 1, '', 'The bot stays off until a player ID is linked. Only that player ID can be used with your key.')]
            for d in self.devices:
                tag, port = (d.get('link_ask'), d['console'])
                if d.get('reachable') and tag:
                    items += [('text', f'linkq{port}', 1, '', f"{d['name']}: the game is on player {tag}. Link your key to this player?"), ('muted', f'linkw{port}', 1, '', 'Your key then plays for this player only, and changing it later is limited: check that it is the account you want. The bot plays from the next battle after your yes.'), ('button', f'linkyes{port}', 1, '', f'Yes, link {tag}'), ('button', f'linkno{port}', 1, '', 'No, this is another account')]
                elif d.get('reachable') and d.get('link_declined'):
                    items.append(('text', f'linkd{port}', 1, '', f"{d['name']}: not linked. Open Clash Royale on the account you want, then start a Training Camp battle."))
            if self.link_error:
                items.append(('error', 'linkerr', 1, '', self.say(self.link_error)))
        else:
            allowed = sub.get('fast_reaction', True) is not False
            items.append(('check', 'fast', allowed, '1' if self.fast_reaction else '0', 'Fast reaction'))
            items += self.early_items()
            modes = [label for _, label in AUTO]
            current = next((i for i, (m, _) in enumerate(AUTO) if m == self.auto_mode), 0)
            items.append(('choice', 'auto', 1, str(current), 'Play again', modes))
            if self.auto_mode in ('games', 'wins'):
                target = TARGETS.index(self.auto_target) if self.auto_target in TARGETS else 0
                items.append(('text', 'targetq', 1, '', 'Play how many games, then stop?' if self.auto_mode == 'games' else 'Win how many games, then stop?'))
                items.append(('choice', 'target', 1, str(target), 'How many', [str(t) for t in TARGETS]))
            if self.auto_mode != 'off':
                items.append(('choice', 'gemrestart', 1, str(GEM_MODES.index(self.gem_restart)), 'When a challenge ends', [label for _, label in GEMS]))
                if self.gem_restart == 'total':
                    index = GEM_TOTALS.index(self.gem_total) if self.gem_total in GEM_TOTALS else 0
                    items.append(('choice', 'gemtotal', 1, str(index), 'Gem total', [f'{t} gems' for t in GEM_TOTALS]))
                if self.gem_restart != 'off':
                    items.append(('text', 'gemspent', 1, '', f'Gems spent on restarts: {self.gem_spent}' + (f' of {self.gem_total}' if self.gem_restart == 'total' else '')))
                    items.append(('muted', 'gemnote', 1, '', 'A restart costs gems (100 for a Grand Challenge, 10 for a Classic one). Play again never pays more than 100 at once and never real money.'))
            if self.alerts.url:
                result = f' (last: {self.alerts.last_result})' if self.alerts.last_result else ''
                items.append(('ok', 'alerton', 1, '', f'Alerts to your Discord webhook: on{result}'))
                items += [('button', 'alerttest', 1, '', 'Send a test alert'), ('button', 'alertoff', 1, '', 'Turn alerts off')]
            elif not getattr(self, 'alerts_open', False):
                items.append(('button', 'alertopen', 1, '', 'Set up Discord webhook alerts (optional)'))
            else:
                items.append(('muted', 'alerth', 1, '', 'Get pinged when the bot stops or our server is down: paste a Discord webhook link of your own server. This box is not for your key or a code.'))
                items.append(('input', 'alerthook', 1, '', 'Discord webhook link'))
                items.append(('button', 'alertsave', 1, '', 'Turn alerts on'))
                items.append(('button', 'alertclose', 1, '', 'Not now'))
            if self.alert_note:
                items.append(('text', 'alertnote', 1, '', self.alert_note))
            items.append(('gap', 'g2', 1, '', ''))
            refused = bool(sub.get('code'))
            for d in self.devices:
                port = d['console']
                playing = d['mode'] == 'play'
                items.append(('head', f'dev{port}', 1, '', d['name']))
                if not d['reachable']:
                    state = 'Not running: press Start.'
                elif playing:
                    state = d.get('play_note') or 'Playing' if d['in_battle'] else 'Ready: plays your next battle by itself'
                    if sub.get('maintenance'):
                        state = 'Playing: this battle is finished first' if d['in_battle'] else 'Paused for the maintenance break'
                else:
                    state = 'Stopped'
                noted = playing and d['reachable'] and d['in_battle'] and bool(d.get('play_note'))
                items.append(('text' if noted else 'ok' if playing else 'muted', f'state{port}', 1, '', state))
                unplayed = re.fullmatch('not played \\((.*)\\)', str(d.get('playing_as') or ''), re.S)
                if playing and d['reachable'] and d['in_battle'] and unplayed and (not noted):
                    items.append(('warn', f'as{port}', 1, '', 'This battle is not played: ' + unplayed.group(1) + ('' if unplayed.group(1)[-1:] in '.?!' else '.')))
                elif self.free() and playing and d['reachable'] and (not d['in_battle']) and str(d.get('playing_as') or '').startswith(('starting (', 'cannot start (')):
                    said = str(d['playing_as'])
                    if said.startswith('starting ('):
                        items.append(('text', f'fvs{port}', 1, '', f'{self.FREE_NAME} is {said}. Battles are played once it is ready.'))
                    else:
                        why = said[len('cannot start ('):].rstrip(')')
                        if not self.free_through_server():
                            items.append(('warn', f'fvs{port}', 1, '', f'{self.FREE_NAME} cannot start on this computer: {why}.'))
                        if why not in getattr(self, 'free_told', ()):
                            self.free_told = (*getattr(self, 'free_told', ()), why)[-5:]
                            self.report('free: cannot start', why)
                elif playing and d['reachable'] and d['in_battle'] and d.get('playing_as') and (not noted):
                    said = str(d['playing_as'])
                    for old, new in SHOWN_NAMES.items():
                        said = said.replace(old, new)
                    items.append(('muted', f'as{port}', 1, '', f'This battle: {said}'))
                sp = d.get('speed') or {}
                if playing and d['reachable'] and d['in_battle'] and sp.get('line') and (not noted):
                    items.append(('muted' if sp.get('level') == 'good' else 'text', f'speed{port}', 1, '', sp['line']))
                ap = d.get('autoplay') or {}
                if d['reachable'] and ap.get('line'):
                    waits = str(ap.get('state') or '').startswith(('challenge over', 'not pressed', 'Battle pressed', 'Grand Challenge: Restart needs', 'Restart not', 'Clash Royale is not in front', 'Play again cannot', 'cannot read', 'a pop-up stays', 'auto play-again'))
                    items.append(('text' if waits else 'muted', f'pa{port}', 1, '', 'Play again: ' + ap['line']))
                names = [short(m) for m in d['models']]
                if self.free() and names:
                    names = [self.FREE_NAME]
                chosen = self.chosen.get(port)
                index = d['models'].index(chosen) if chosen in d['models'] else 0
                if names:
                    items.append(('choice', f'model{port}', d['reachable'] and d['mode'] == 'off', str(index), 'Model', names))
                can_play = d['reachable'] and (d['mode'] != 'off' or (names and (not refused) and (not sub.get('maintenance'))))
                items.append(('button', f'play{port}', bool(can_play), '', 'Stop' if d['mode'] != 'off' else 'Play'))
        items.append(('gap', 'g3', 1, '', ''))
        if self.mumu_devices and len(self.devices) == 1 and (not self.any_running) and (not self.task):
            options = [f"{m['index']}: {m['name']}" + (' (running)' if m['running'] else '') for m in self.mumu_devices]
            chosen = next((i for i, m in enumerate(self.mumu_devices) if m['index'] == self.devices[0]['mumu']), -1)
            if chosen < 0:
                options.append(f"{self.devices[0]['mumu']}: (not in MuMu)")
                chosen = len(options) - 1
            items.append(('choice', 'mumu', 1, str(chosen), 'MuMu device', options))
        if self.task:
            items.append(('muted', 'task', 1, '', self.task))
        else:
            items.append(('button', 'consoles', not ((sub.get('code') or sub.get('maintenance')) and (not self.any_running)), '', 'Stop consoles' if self.any_running else 'Start consoles'))
        for i, line in enumerate(self.task_lines[-6:]):
            items.append(('error', f'tl{i}', 1, '', line))
        if sub.get('license') and (not sub.get('trial')) and (not sub.get('top_trial_left')) and ('top_trial_left' in sub) and (sub.get('code') not in ('101', '102', '103', '109', '110')):
            items.append(('gap', 'g4', 1, '', ''))
            items.append(('muted', 'testh', 1, '', 'Have a test code? It adds its model for its time; your subscription stays as it is.'))
            items.append(('input', 'testcode', not self.redeeming, '', 'Test code'))
            items.append(('button', 'redeem', not self.redeeming, '', 'Checking...' if self.redeeming else 'Use test code'))
        if self.redeem_note:
            items.append(('ok', 'redeemok', 1, '', self.redeem_note))
        if self.redeem_error:
            items.append(('error', 'redeemerr', 1, '', self.redeem_error))
        if not self.task and (not self.any_running):
            for w in self.wrong_screen:
                items.append(('button', f"screen{w['index']}", 1, '', f"Set {w['name']} to 900 x 2000 (it restarts)"))
        return items

    def handle(self, event: list) -> None:
        kind, ident = (event[0], event[1] if len(event) > 1 else '')
        value = event[2] if len(event) > 2 else ''
        if self.maintenance():
            return
        if self.free_press(kind, ident, value):
            return
        if kind == 'click':
            if ident == 'consoles':
                self.stop_consoles() if self.any_running else self.start_consoles()
            elif ident == 'update' and (not any((d.get('in_battle') for d in self.devices))):
                updater = getattr(self, 'window_updater', None)
                if updater is not None and hasattr(updater, 'press'):
                    updater.press()
                self.restart = 'update'
            elif ident == 'newcode':
                self.new_code()
            elif ident == 'accountrel':
                self.release_ask_at, self.release_note = (time.time(), '')
            elif ident == 'accountrelno':
                self.release_ask_at = 0.0
            elif ident == 'accountrelyes' and time.time() - getattr(self, 'release_ask_at', 0.0) < self.RELEASE_ASK_S and (not getattr(self, 'releasing', False)) and (not any((d.get('in_battle') for d in self.devices))):
                self.releasing = True
                self.background(self.release_here)
            elif ident == 'changekey':
                self.change_key_at = time.time()
            elif ident == 'changekeyyes' and time.time() - getattr(self, 'change_key_at', 0.0) < self.CHANGE_KEY_S and (not any((d.get('in_battle') for d in self.devices))):
                self.change_key_at = 0.0
                self.new_code()
            elif ident == 'alertsave':
                import alerts as AL
                url = ((getattr(self.window, 'texts', None) or {}).get('alerthook') or '').strip()
                if AL.valid(url):
                    self.alerts.url, self.alert_note = (url, '')
                    self.save()
                    self.alerts.post('✅ Clash AI alerts are on for this computer.')
                elif re.fullmatch('CAI-[A-Z0-9]{4}(-[A-Z0-9]{4}){3}', url.upper()):
                    self.alert_note = 'That is a key or a code, not a webhook link. A key goes under "Use another key" at the bottom of the window; this box is only for alerts.'
                else:
                    self.alert_note = 'That is not a Discord webhook link: it starts with https://discord.com/api/webhooks/ (Server Settings, Integrations, Webhooks).'
            elif ident.startswith(('linkyes', 'linkno')):
                yes = ident.startswith('linkyes')
                port = int(ident[len('linkyes' if yes else 'linkno'):])
                d = next((x for x in self.devices if x['console'] == port), None)
                if d and d.get('link_ask'):
                    tag = d['link_ask']
                    d['link_declined'], d['link_ask'] = (not yes, '')
                    self.background(lambda: console_get(port, '/api/link', {'tag': tag, 'yes': '1' if yes else '0'}))
            elif ident in ('renewopen', 'prenewopen'):
                self.background(lambda: self.pay_open('renew'))
            elif ident in ('switchbuy', 'pswitchbuy'):
                self.background(lambda: self.pay_open('switch'))
            elif ident == 'accountadd':
                self.background(lambda: self.pay_open('player'))
            elif ident.startswith('pay'):
                self.pay_press(ident)
            elif ident in ('renewuse', 'prenewuse'):
                code = (getattr(self.window, 'texts', None) or {}).get(ident[:-3] + 'code') or ''
                if code.strip():
                    self.background(lambda: self.renew_use(code))
            elif ident in ('switchstart', 'pswitchstart', 'pswitchstop'):
                on = ident != 'pswitchstop'
                for d in self.devices:
                    if d.get('reachable'):
                        d['switch_wanted'] = on
                        self.background(lambda port=d['console']: console_get(port, '/api/switch', {'on': '1' if on else '0'}))
                if on:
                    self.page = self.page and 'play'
            elif ident.startswith(('pswitchyes', 'pswitchno')):
                yes = ident.startswith('pswitchyes')
                port = int(ident[len('pswitchyes' if yes else 'pswitchno'):])
                d = next((x for x in self.devices if x['console'] == port), None)
                if d and d.get('switch_ask'):
                    tag, d['switch_ask'] = (d['switch_ask'], '')
                    self.background(lambda: console_get(port, '/api/switch', {'tag': tag, 'yes': '1' if yes else '0'}))
            elif ident.startswith('tab:'):
                self.page = ident[4:]
            elif ident == 'gonotif':
                self.page = 'notif'
            elif ident.startswith('noticeread:'):
                self.background(lambda i=ident[11:]: self.notice_read(i))
            elif ident in ('inboxopen', 'inboxclose'):
                self.inbox_open = ident == 'inboxopen'
            elif ident == 'movehere' and (not getattr(self, 'moving', False)):
                self.background(self.move_here)
            elif ident.startswith('claim:'):
                self.background(lambda i=ident[6:]: self.claim(i))
            elif ident == 'checknet' and (not getattr(self, 'checking_net', False)):
                self.background(self.check_connection)
            elif ident == 'checkme' and (not getattr(self, 'my_checking', False)):
                self.background(self.my_check)
            elif ident == 'checksend' and (not self.reporting):
                note = ' '.join(((getattr(self.window, 'texts', None) or {}).get('checksay') or '').split())[:200]
                self.background(lambda: self.send_user_report(note, checked=True))
            elif ident.startswith('checkdo') and ':' in ident:
                self.handle(['click', ident.split(':', 1)[1]])
            elif ident == 'helpopen':
                self.help_open, self.help_asked, self.help_found = (True, '', [])
            elif ident == 'helpclose':
                self.help_open, self.help_asked, self.help_found = (False, '', [])
            elif ident == 'helpfind':
                self.help_find((getattr(self.window, 'texts', None) or {}).get('helptext') or '')
            elif ident == 'helpsend' and (not self.reporting):
                note = ('asked: ' + getattr(self, 'help_asked', ''))[:200]
                self.background(lambda: self.send_user_report(note))
            elif ident == 'alertopen':
                self.alerts_open, self.alert_note = (True, '')
            elif ident == 'alertclose':
                self.alerts_open, self.alert_note = (False, '')
            elif ident == 'reportsend' and (not self.reporting):
                note = ((getattr(self.window, 'texts', None) or {}).get('reporttext') or '').strip()
                note = ' '.join(note.split())[:200]
                self.background(lambda: self.send_user_report(note))
            elif ident == 'alerttest':
                self.alerts.post('🔔 Test alert from Clash AI: alerts work.')
            elif ident == 'alertoff':
                self.alerts.url, self.alerts.last_result, self.alert_note = ('', '', '')
                self.save()
            elif ident == 'redeem' and (not self.redeeming):
                code = ((getattr(self.window, 'texts', None) or {}).get('testcode') or '').strip()
                if code:
                    self.redeeming, self.redeem_error, self.redeem_note = (True, '', '')
                    self.background(lambda: self.redeem(code))
            elif ident.startswith('screen') and ident[6:].isdigit():
                self.set_screen(int(ident[6:]))
            elif ident.startswith('dismiss'):
                i = int(ident[7:])
                if i < len(self.messages):
                    self.dismissed.add(self.messages[i])
            elif ident.startswith('play'):
                d = next((x for x in self.devices if f"play{x['console']}" == ident), None)
                if d:
                    self.set_mode(d, 'play' if d['mode'] == 'off' else 'off')
        elif kind == 'check' and ident == 'early':
            self.background(lambda on=value == '1': self.set_early(on))
        elif kind == 'check' and ident == 'fast':
            self.set_fast(value == '1')
        elif kind == 'choice' and value.isdigit():
            n = int(value)
            if ident in ('payplan', 'paycoin'):
                self.pay_press(ident, value)
            elif ident == 'gemrestart' and n < len(GEMS):
                if self.gem_restart == 'off' and GEMS[n][0] != 'off':
                    self.gem_spent, self.gem_seen = (0, {})
                self.gem_restart = GEMS[n][0]
                self.set_auto()
            elif ident == 'gemtotal' and n < len(GEM_TOTALS):
                self.gem_total = GEM_TOTALS[n]
                self.set_auto()
            elif ident == 'auto' and n < len(AUTO):
                self.auto_mode = AUTO[n][0]
                self.set_auto()
            elif ident == 'target' and n < len(TARGETS):
                self.auto_target = TARGETS[n]
                self.set_auto()
            elif ident == 'mumu' and n < len(self.mumu_devices) and (not self.any_running):
                self.choose_device(self.mumu_devices[n])
            elif ident.startswith('model'):
                d = next((x for x in self.devices if f"model{x['console']}" == ident), None)
                if d and n < len(d['models']):
                    self.chosen[d['console']] = d['models'][n]
                    self.save()

    def must_restart(self) -> str:
        if self.restart == 'update':
            return 'update'
        if self.restart:
            return 'newcode'
        if self.sub.get('code') == '116':
            first = self.__dict__.setdefault('update_seen', time.time())
            playing = any((d.get('in_battle') for d in self.devices))
            if not playing or time.time() - first > 600:
                return 'update'
        if not (ROOT / 'license.json').exists():
            return 'logout'
        return ''
MOVED = {'9a9e50fb8d96e48c': 'https://api.clashais.com', '5eb607cfef00ef66': 'https://api.clashais.com'}

def moved_to(url: str):
    import hashlib
    return MOVED.get(hashlib.sha256(str(url or '').rstrip('/').encode()).hexdigest()[:16])

def follow_move(loader) -> None:
    new = moved_to(loader.CONFIG.get('server', ''))
    if new:
        loader.CONFIG['server'] = new
        loader.ROUTE['via'] = None
        try:
            loader.prepare_folder()
        except Exception:
            pass
CRASH_FILE = ROOT / 'build' / 'window_crash.txt'
RUNNING_FILE = ROOT / 'build' / 'window_running.txt'
RUN_LOCK, RUN_ENDED = (threading.Lock(), threading.Event())

def boot_time() -> float | None:
    try:
        if sys.platform == 'win32':
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            return time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000.0
        import subprocess
        out = subprocess.run(['sysctl', '-n', 'kern.boottime'], capture_output=True, text=True, timeout=5).stdout
        return float(re.search('sec = (\\d+)', out).group(1))
    except Exception:
        return None

def ended_why(ran: str, booted: float | None, now: float) -> str:
    found = re.search('alive (\\d+(?:\\.\\d+)?)', ran or '')
    if not found:
        return ''
    alive = float(found.group(1))
    if booted is not None and booted > alive + 5:
        return 'computer restarted'
    return f'ended from outside, last alive {max(0, now - alive) / 60:.0f} min before this start'

def heartbeat(hub, started: str) -> None:
    while True:
        time.sleep(30)
        try:
            with hub.lock:
                playing = sum((1 for d in hub.devices if d.get('in_battle')))
                running = sum((1 for d in hub.devices if d.get('reachable')))
                task = hub.task or '-'
            with RUN_LOCK:
                if RUN_ENDED.is_set():
                    return
                RUNNING_FILE.write_text(f"{started}\nalive {time.time():.0f} ({time.strftime('%H:%M:%S')}), consoles {running}, in a battle {playing}, task {task}")
        except Exception:
            pass

def crash_watch(hub) -> None:
    try:
        CRASH_FILE.parent.mkdir(parents=True, exist_ok=True)
        last = CRASH_FILE.read_text(errors='replace').strip() if CRASH_FILE.exists() else ''
        ran = RUNNING_FILE.read_text(errors='replace').strip() if RUNNING_FILE.exists() else ''
        if last:
            hub.report('window crash (last run): Python stopped hard', f'{ran}\n{last}'[-6000:])
        elif ran:
            why = ended_why(ran, boot_time(), time.time())
            hub.report('window ended (last run) without a word' + (f" [{why.split(',')[0]}]" if why else ''), f"{ran}\n{why or 'no heartbeat in the note (an older build)'}\nNo Python error: the process was ended from outside (antivirus, Task Manager, power off) or Windows stopped it.")
        import faulthandler
        hub.crash_out = open(CRASH_FILE, 'w', encoding='utf-8')
        faulthandler.enable(file=hub.crash_out, all_threads=True)
        started = f"started {time.strftime('%Y-%m-%d %H:%M:%S')}, version {hub.version()}, pid {os.getpid()}"
        RUNNING_FILE.write_text(started)
        threading.Thread(target=heartbeat, args=(hub, started), daemon=True).start()
    except Exception:
        pass

def crash_clear(hub, crash: str='') -> None:
    try:
        import faulthandler
        faulthandler.disable()
        out = getattr(hub, 'crash_out', None)
        if out:
            out.close()
        CRASH_FILE.write_text(f'(also sent at the time)\n{crash}' if crash else '')
        with RUN_LOCK:
            RUN_ENDED.set()
            if not crash:
                RUNNING_FILE.write_text('')
    except Exception:
        pass

def window_slip(hub, said: set, where: str) -> None:
    import traceback
    text = traceback.format_exc()
    key = (where.split(' [')[0], text.strip().splitlines()[-1] if text.strip() else '')
    if key not in said and len(said) < 20:
        said.add(key)
        hub.report(where, text[-6000:])
BAKED_SERVER = ['']

def window_update(hub, window, loader) -> bool:
    try:
        import window_update as WU
        if getattr(D, 'ON_PHONE', False):
            return False
        page = [('head', 'h', 1, '', 'Updating Clash AI...'), ('muted', 'm', 1, '', 'A few seconds: Clash AI opens again by itself.')]
        updater = WU.Updater(ROOT, loader, lambda where, text: hub.reporter.now(where, text), say=lambda text: window.show('Clash AI', page), baked=BAKED_SERVER[0])
        updater.after_start()
        hub.window_updater = updater
        why = updater.run()
        if why != 'swapped':
            hub.window_ready = why == getattr(WU, 'WAITS', None)
            if why not in ('already this window', 'already the new window', 'no window in this release', 'not in this rollout', 'a newer window already', 'not a Mac or Windows window') and (not hub.window_ready) and (updater.state().get('state') == 'failed') and (time.time() - float(updater.state().get('at') or 0) < 60):
                hub.window_failed = str(updater.state().get('why') or why)[:200]
            elif why.startswith('unknown window'):
                st = updater.state()
                if st.get('state') not in ('failed', 'swapping') and time.time() - float(st.get('unknown_at') or 0) > 86400:
                    updater.save(unknown_at=time.time())
                    hub.report('window update: ' + why)
            return False
        updater.close_old()
        until = time.time() + 30
        while time.time() < until:
            event = window.next(1.0)
            if event and event[0] == 'close':
                break
        return True
    except Exception:
        hub.report('window update')
        return False

def utf8_window() -> None:
    try:
        if (getattr(sys.stdout, 'encoding', '') or '').lower().replace('-', '') != 'utf8':
            sys.stdout.flush()
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

def main(window, loader) -> int:
    utf8_window()
    BAKED_SERVER[0] = str(loader.CONFIG.get('server') or '')
    follow_move(loader)
    hub = Hub(loader)
    hub.window = window
    hub.page = 'play'
    crash_watch(hub)
    core_loader = ROOT / 'clashai_loader.py'
    if core_loader.exists():
        loader.SOURCE = core_loader.read_bytes()
        try:
            import clashai_loader as fresh
            fresh.CONFIG.update(loader.CONFIG)
            fresh.ROOT = loader.ROOT
            loader.call, loader.Refused, loader.words = (fresh.call, fresh.Refused, fresh.words)
            for name in ('explain', 'why_131', 'server_down'):
                if hasattr(fresh, name):
                    setattr(loader, name, getattr(fresh, name))
        except Exception:
            hub.report('release loader')
    if window_update(hub, window, loader):
        return 0
    if sys.platform == 'win32':
        threading.Thread(target=hub.console_probes, daemon=True).start()
    threading.excepthook = lambda args: hub.report(f"thread {getattr(args.thread, 'name', '?')}", ''.join(__import__('traceback').format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
    threading.Thread(target=hub.poll, daemon=True).start()
    said, items, crash = (set(), [], '')
    try:
        while True:
            event = window.next(0.3)
            if event and event[0] == 'close':
                if hub.task:
                    with hub.lock:
                        text = hub.screen_text(hub.view())
                    hub.reporter.now(f'screen: window closed during "{hub.task}" ({time.time() - hub.task_since:.0f} s)', text)
                return 0
            if event:
                try:
                    with hub.lock:
                        hub.handle(event)
                except Exception:
                    window_slip(hub, said, f'window: pressing {event[:2]}')
            why = hub.must_restart()
            if why:
                window.show('Clash AI', [('muted', 'm', 1, '', 'Updating Clash AI...' if why == 'update' else 'Clash AI is starting again...')])
                D.stop(hub.consoles)
                D.stop_own_adb()
                sys.stdout.flush()
                crash_clear(hub)
                os._exit(loader.RESTART)
            try:
                with hub.lock:
                    items = hub.view()
            except Exception:
                window_slip(hub, said, 'window: drawing')
                items = [it for it in items if it[1] != 'slip'][:60] + [('error', 'slip', 1, '', 'Clash AI hit a problem drawing this window; it was reported. If buttons stop working, close Clash AI and open it again.')]
            window.show('Clash AI', items)
    except BaseException as e:
        if not isinstance(e, (SystemExit, KeyboardInterrupt)):
            crash = __import__('traceback').format_exc()[-6000:]
            hub.reporter.now('window crash: Python stopped', crash)
        raise
    finally:
        crash_clear(hub, crash)
        D.stop(hub.consoles)
        D.stop_own_adb()
