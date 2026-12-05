from __future__ import annotations
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
NAMES = ('api.clashais.com', 'eu-api.clashais.com')
START_WAIT = 150
RETRY_AFTER = 24 * 3600
PERCENT = 20
PRESS_S = 600
WAITS = "waits for the customer's Update"

class Updater:

    def __init__(self, root: Path, loader, report, say=lambda text: None, baked: str | None=None):
        self.root, self.loader, self.report, self.say = (Path(root), loader, report, say)
        self.baked = baked
        self.state_file = self.root / 'build' / 'window_update.json'
        self.backup = self.root / 'build' / 'window-backup'
        self.press_file = self.root / 'build' / 'update_pressed.json'
        self.platform = str(loader.CONFIG.get('platform') or ('win' if sys.platform == 'win32' else 'mac'))

    def state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def save(self, **changes) -> None:
        data = {**self.state(), **changes, 'at': time.time()}
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(data))
        except OSError:
            pass

    def server(self) -> str:
        return str(self.baked if self.baked is not None else self.loader.CONFIG.get('server') or '')

    def window_is_new(self) -> bool:
        host = self.server().split('://', 1)[-1].split('/', 1)[0].split(':', 1)[0]
        return host in NAMES

    def bundled(self):
        try:
            manifest = json.loads(open(self.root / 'window' / 'window.json', encoding='utf-8').read())
            entry = manifest.get(self.platform) or {}
            data = open(self.root / 'window' / entry['file'], 'rb').read()
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if hashlib.sha256(data).hexdigest() != entry.get('sha256'):
            return None
        return (entry['file'], data, entry)

    def program(self, window: Path) -> Path:
        return window / 'Contents' / 'MacOS' / 'ClashAI' if self.platform == 'mac' else window

    def installed_sha(self) -> str:
        try:
            return hashlib.sha256(self.program(self.window_path()).read_bytes()).hexdigest()
        except Exception:
            return ''

    def window_build(self):
        try:
            return int(self.loader.CONFIG.get('window'))
        except (TypeError, ValueError):
            return None

    def press(self) -> None:
        try:
            self.press_file.parent.mkdir(parents=True, exist_ok=True)
            self.press_file.write_text(json.dumps({'at': time.time()}))
        except OSError:
            pass

    def pressed(self) -> bool:
        try:
            return 0 <= time.time() - float(json.loads(self.press_file.read_text()).get('at') or 0) < PRESS_S
        except (OSError, ValueError, TypeError, AttributeError):
            return False

    def by_program(self, entry: dict) -> str:
        have = self.installed_sha()
        if not have:
            return 'this window cannot be read'
        if have == entry['program_sha256']:
            return 'already this window'
        try:
            build = int(entry.get('build') or 0)
        except (TypeError, ValueError):
            build = 0
        mine = self.window_build()
        if mine is not None:
            return '' if mine < build else 'a newer window already'
        if have in (entry.get('replaces') or []):
            return ''
        return f'unknown window {have[:12]}: left alone'

    def chosen(self) -> bool:
        if os.environ.get('CLASHAI_WINDOW_UPDATE') == '1':
            return True
        try:
            who = str(self.loader.device_id())
        except Exception:
            who = str(self.root)
        return int(hashlib.sha256(who.encode()).hexdigest()[:8], 16) % 100 < PERCENT

    def after_start(self) -> None:
        st = self.state()
        if st.get('state') == 'swapping' and self.is_the_new_one(st):
            self.save(state='started', new_pid=os.getpid())
            self.report('window update: the new window started', json.dumps({k: st.get(k) for k in ('from_server', 'to_server', 'path', 'platform')}))
        elif st.get('state') in ('done', 'started') and self.platform == 'win':
            old = st.get('old_exe')
            if old and Path(old).exists():
                try:
                    self.backup.mkdir(parents=True, exist_ok=True)
                    shutil.move(old, str(self.backup / Path(old).name))
                except OSError:
                    pass

    def is_the_new_one(self, st: dict) -> bool:
        if st.get('to_program'):
            return self.installed_sha() == st['to_program']
        return self.window_is_new()

    def due(self) -> str:
        st = self.state()
        if self.platform not in ('mac', 'win'):
            return 'not a Mac or Windows window'
        found = self.bundled()
        if found is not None and found[2].get('program_sha256'):
            why = self.by_program(found[2])
            if why:
                return why
            if st.get('state') == 'failed' and time.time() - float(st.get('at') or 0) < RETRY_AFTER:
                return 'failed lately: not again today'
            return '' if self.pressed() else WAITS
        if self.window_is_new():
            return 'already the new window'
        if st.get('state') == 'failed' and time.time() - float(st.get('at') or 0) < RETRY_AFTER:
            return 'failed lately: not again today'
        if not self.chosen():
            return 'not in this rollout'
        if found is None:
            return 'no window in this release'
        return ''

    def run(self) -> str:
        why = self.due()
        if why:
            return why
        name, data, entry = self.bundled()
        try:
            window = self.window_path()
        except Exception as e:
            return self.fail(f'cannot find this window: {e}', report=True)
        self.say('Updating Clash AI...')
        self.save(state='swapping', path=str(window), platform=self.platform, from_server=self.server(), to_server=entry.get('server'), to_program=entry.get('program_sha256') or '', started=time.time())
        try:
            if self.platform == 'mac':
                restore = self.swap_mac(window, data)
            else:
                restore = self.swap_win(window, data)
        except Exception as e:
            return self.fail(f'swap: {type(e).__name__}: {e}', report=True)
        try:
            self.press_file.unlink()
        except OSError:
            pass
        try:
            self.launch(window)
        except Exception as e:
            restore()
            return self.fail(f'start of the new window: {type(e).__name__}: {e}', report=True)
        until = time.time() + START_WAIT
        while time.time() < until:
            if self.state().get('state') == 'started':
                self.save(state='done')
                self.report('window update: swapped', json.dumps({'path': str(window), 'platform': self.platform, 'took_s': round(time.time() - until + START_WAIT)}))
                return 'swapped'
            time.sleep(1)
        self.stop_new(window)
        restore()
        return self.fail(f'the new window did not start within {START_WAIT} s: the old one is back', report=True)

    def fail(self, why: str, report: bool=False) -> str:
        self.save(state='failed', why=why)
        if report:
            self.report('window update: failed, rolled back', why)
        return why

    def window_path(self) -> Path:
        ppid = os.getppid()
        if self.platform == 'win':
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL('kernel32')
            h = k.OpenProcess(4096, False, ppid)
            if not h:
                raise OSError('parent process not readable')
            try:
                buf = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(len(buf))
                if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    raise OSError('parent path not readable')
                path = Path(buf.value)
            finally:
                k.CloseHandle(h)
            if path.suffix.lower() != '.exe' or path.name.lower().startswith('python'):
                raise OSError(f'parent is not the window: {path.name}')
            return path
        exe = subprocess.run(['ps', '-o', 'comm=', '-p', str(ppid)], capture_output=True, text=True, timeout=10).stdout.strip()
        if '.app/' not in exe:
            raise OSError(f'parent is not an app: {exe[-80:]}')
        bundle = Path(exe.split('.app/', 1)[0] + '.app')
        if 'AppTranslocation' in str(bundle):
            raise OSError('the app runs from a read-only copy macOS made (moved out of Downloads?): move Clash AI to Applications')
        plist = (bundle / 'Contents' / 'Info.plist').read_text(errors='replace')
        if 'app.clashai.player' not in plist:
            raise OSError('parent is not the Clash AI window')
        return bundle

    def swap_mac(self, bundle: Path, zipped: bytes):
        parent = bundle.parent
        if not os.access(parent, os.W_OK) or not os.access(bundle, os.W_OK):
            raise OSError(f'{parent} is not writable for this user')
        work = parent / f'.clashai-update-{os.getpid()}'
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        try:
            (work / 'window.zip').write_bytes(zipped)
            subprocess.run(['ditto', '-x', '-k', str(work / 'window.zip'), str(work)], check=True, timeout=120, capture_output=True)
            new = work / 'Clash AI.app'
            if not (new / 'Contents' / 'MacOS' / 'ClashAI').is_file():
                raise OSError('the new window is incomplete')
            subprocess.run(['xattr', '-dr', 'com.apple.quarantine', str(new)], capture_output=True, timeout=60)
            self.backup.mkdir(parents=True, exist_ok=True)
            kept = self.backup / 'Clash AI.app'
            shutil.rmtree(kept, ignore_errors=True)
            shutil.move(str(bundle), str(kept))
            try:
                os.replace(new, bundle)
            except OSError:
                shutil.move(str(kept), str(bundle))
                raise
        finally:
            shutil.rmtree(work, ignore_errors=True)

        def restore():
            failed = self.backup / 'Clash AI (failed).app'
            shutil.rmtree(failed, ignore_errors=True)
            if bundle.exists():
                shutil.move(str(bundle), str(failed))
            shutil.move(str(self.backup / 'Clash AI.app'), str(bundle))
        return restore

    def swap_win(self, exe: Path, data: bytes):
        old = exe.with_name(exe.stem + f'.old-{int(time.time())}.exe')
        os.replace(exe, old)
        try:
            tmp = exe.with_name(exe.name + '.new')
            tmp.write_bytes(data)
            os.replace(tmp, exe)
        except OSError:
            os.replace(old, exe)
            raise
        self.save(old_exe=str(old))

        def restore():
            failed = exe.with_name(exe.stem + '.failed.exe')
            try:
                if failed.exists():
                    failed.unlink()
            except OSError:
                pass
            if exe.exists():
                os.replace(exe, failed)
            os.replace(old, exe)
        return restore

    def launch(self, window: Path) -> None:
        if self.platform == 'mac':
            extra = []
            for var in ('CFFIXED_USER_HOME', 'CLASHAI_WINDOW_UPDATE'):
                if os.environ.get(var):
                    extra += ['--env', f'{var}={os.environ[var]}']
            subprocess.run(['open', '-n', *extra, str(window)], check=True, timeout=30, capture_output=True)
        else:
            subprocess.Popen(['explorer.exe', str(window)], close_fds=True)

    def stop_new(self, window: Path) -> None:
        mine = {os.getpid(), os.getppid()}
        try:
            if self.platform == 'mac':
                out = subprocess.run(['pgrep', '-f', str(window / 'Contents' / 'MacOS' / 'ClashAI')], capture_output=True, text=True, timeout=10).stdout.split()
                for pid in (int(p) for p in out if p.isdigit()):
                    if pid not in mine:
                        os.kill(pid, 15)
            else:
                script = f"Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -eq '{window}' -and $_.ProcessId -ne {os.getppid()} }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"
                subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, timeout=30)
        except Exception:
            pass

    def close_old(self) -> None:
        ppid = os.getppid()
        if self.platform == 'mac':
            os.kill(ppid, 15)
            return
        import ctypes
        user32 = ctypes.WinDLL('user32')
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def each(hwnd, _):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
            if pid.value == ppid:
                found.append(hwnd)
            return True
        user32.EnumWindows(each, None)
        for hwnd in found:
            user32.PostMessageW(ctypes.c_void_p(hwnd), 16, 0, 0)
