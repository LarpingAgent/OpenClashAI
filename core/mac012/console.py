from __future__ import annotations
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
if os.environ.get('CLASHAI_CONSOLE_LOG'):
    try:
        import faulthandler
        _ERR = open(os.environ['CLASHAI_CONSOLE_LOG'], 'w', encoding='utf-8', errors='replace', buffering=1)
        sys.stderr = _ERR
        faulthandler.enable(file=_ERR, all_threads=True)
    except Exception:
        pass
sys.path.insert(0, str(Path(__file__).resolve().parent))
import win_stdin
import viewer as V
import layout_fix
import model_adapter as MA
import scope_gate
import firstlight_bot as FLB
import policy_adapter as JA
import everlight as EV
import firstlight_obs as FLO
import tapper as TAP
import two_v_two as TV
import opponent_intel as INTEL
import landing as LANDING
from cycle_tracker import Tracker, opponent_deck
from mac_profile import ADB, SERIAL
from native_core.mumu_live_actions import ScreenLayout, send_card_taps
from native_core.mumu_live_protocol import adb_run
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from il.params import elixir_lead
from il.speed import install as _faster_contracts
_faster_contracts()
PORT = int(os.environ.get('CR_CONSOLE_PORT', '8777'))
LOG_FILE = Path(__file__).resolve().parents[1] / 'build' / f'bot_{PORT}.log'
TIMING_FILE = Path(__file__).resolve().parents[1] / 'build' / f'timing_{PORT}.jsonl'
X_TILES, Y_TILES = (18, 32)
COMMAND_AGE_TICKS = 21
IN_FLIGHT_SECONDS = 3.0
LOST_AFTER_TICKS = 20
DEFER_SECONDS = 1.5
POLICY_ELIXIR_WAIT_SECONDS = (22 + 60) * 0.05
DEALT_MS = 120
DEAL_WAIT_SECONDS = 2.5
FIRST_TAP_TICK = 95
DEAL_MASK = os.environ.get('CR_DEAL_MASK') == '1'
TARGET_DELAY = int(os.environ.get('CR_TARGET_DELAY', '26'))
TIMING_OVERRIDE = os.environ.get('CR_TIMING', '')
MIN_ACTION_TEMPERATURE = 0.01
OLD_DECODING_TEMPERATURE = {'sampled': 1.0, 'auto': 1.0, 'steady': 0.3, 'greedy': 0.0}
STARTED = time.time()
_CODE_CHECK = {'at': 0.0, 'changed': []}

def code_changed() -> list[str]:
    now = time.time()
    if now - _CODE_CHECK['at'] < 5:
        return _CODE_CHECK['changed']
    _CODE_CHECK['at'] = now
    roots = [Path(__file__).resolve().parents[1], Path(FLB.FIRSTLIGHT).resolve()]
    try:
        modules = list(sys.modules.values())
    except RuntimeError:
        return _CODE_CHECK['changed']
    changed = []
    for module in modules:
        name = getattr(module, '__file__', None)
        if not isinstance(name, str) or not name.endswith('.py'):
            continue
        path = Path(name).resolve()
        root = next((r for r in roots if path.is_relative_to(r)), None)
        try:
            if root is not None and path.stat().st_mtime > STARTED:
                changed.append(str(path.relative_to(root)))
        except OSError:
            continue
    _CODE_CHECK['changed'] = sorted(changed)
    return _CODE_CHECK['changed']
SETTINGS_FILE = Path(__file__).resolve().parents[1] / 'build' / f'console_settings_{PORT}.json'

def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        return {}

def latest_model() -> str | None:
    return JA.latest()

def model_menu() -> tuple[list[str], list[str]]:
    everything = list(MA.MODELS) + FLB.available() + EV.available() + JA.available() + ['test:clutch']
    if PLAY_ONLY:
        offered = [m for m in JA.available() if m.endswith('@remote')]
        return (offered, [m for m in everything if m not in offered])
    offered = [m for m in (latest_model(), EV.NAME) if m and m in everything]
    offered += [m for m in everything if m.endswith('@remote') and m not in offered]
    return (offered, [m for m in everything if m not in offered])
PLAY_ONLY = (Path(__file__).resolve().parents[1] / 'play-only').exists() or os.environ.get('CLASHAI_PLAY_ONLY') == '1'

def model_servers() -> dict:
    import model_server as MS
    agent = getattr(getattr(BOT, 'runner', None), 'agent', None)
    subscription = MS.subscription()
    if subscription.get('license') and MS.HELLO.confirmed():
        subscription = {**subscription, **{k: v for k, v in MS.HELLO.subscription.items() if k != 'license'}}
    return {'servers': MS.SERVERS.status(), 'last_ms': getattr(agent, 'last_ms', None), 'subscription': subscription, 'confirmed': MS.HELLO.confirmed(), 'refusal': MS.HELLO.refusal, 'checked_in': bool(MS.HELLO.ok_at), 'checkin_error': _checkin_error(MS.HELLO), 'refusal_code': MS.HELLO.refusal_code, 'refusal_number': getattr(MS.HELLO, 'refusal_number', ''), 'link_error': LINK['error'], 'link_ask': LINK.get('ask') or '', 'switch_ask': SWITCH.waiting(time.time()), 'switch_wanted': SWITCH.wanted(time.time()), 'switch_error': SWITCH.error, 'switch_done': SWITCH.done(time.time()), 'messages': [{'text': m.get('text', ''), 'at': m.get('at')} for m in MS.HELLO.messages]}

def _checkin_error(hello) -> str:
    import re
    text = getattr(hello, 'error', '') or ''
    if not text or hello.ok_at:
        return ''
    found = re.search(': (\\d{3}) ', text)
    if found:
        return f'refused {found.group(1)}'
    for word in ('timed out', 'timeout', 'certificate', 'SSL', 'refused', 'reset', 'getaddrinfo', 'unreachable', 'no model server'):
        if word.lower() in text.lower():
            return f'no answer ({word})'
    return 'no answer'

def checkin_retry() -> None:
    import model_server as MS
    for wait, timeout in ((10, 10), (20, 15), (40, 20)):
        time.sleep(wait)
        if MS.HELLO.ok_at or MS.HELLO.refusal or MS.HELLO.report is None:
            return
        MS.HELLO.once(MS.HELLO.report, MS.HELLO.on_command, timeout=timeout)
_CLOCK: dict = {'tick': None, 'since': 0.0}
REGULAR_TICKS = 3600

def clock_still_s() -> float:
    with V.LOCK:
        frame = V.STATE['frame'] or {}
    tick = frame.get('game_tick') if frame.get('battle_active') else None
    now = time.time()
    if tick is None or tick != _CLOCK['tick']:
        _CLOCK.update(tick=tick, since=now)
        return 0.0
    return now - _CLOCK['since']

def ours_in_battle():
    import play_health
    with V.LOCK:
        accounts, fresh = (V.STATE['accounts'], time.time() - (V.STATE.get('queue_updated') or 0) < 10)
    try:
        import model_server as MS
        linked = set((MS.HELLO.subscription or {}).get('players') or ())
    except Exception:
        return None
    return play_health.ours_in_battle(accounts, linked, V._tag) if fresh else None
_PLAY_NOTE = None

def unanswered_s() -> float:
    since = getattr(getattr(getattr(BOT, 'runner', None), 'agent', None), 'failing_since', None)
    return time.time() - since if since else 0.0


def play_note() -> str:
    global _PLAY_NOTE
    import play_health
    if _PLAY_NOTE is None:
        _PLAY_NOTE = play_health.Note()
    with V.LOCK:
        frame, health = (V.STATE['frame'] or {}, V.STATE['health'] or {})
    if not (BOT.armed and frame.get('battle_active')):
        return _PLAY_NOTE.line('', time.time())
    cause = play_health.no_play_cause(frame, health, clock_still_s(), str(BOT.status), ours_in_battle(), unanswered_s())
    return _PLAY_NOTE.line(cause, time.time())

def play_speed() -> dict:
    import play_health
    import model_server as MS
    agent = getattr(getattr(BOT, 'runner', None), 'agent', None)
    with V.LOCK:
        frame = V.STATE['frame'] or {}
    if not (BOT.armed and frame.get('battle_active') and (agent is not None)):
        return {}
    try:
        servers = MS.SERVERS.status()
        ping = next((s.get('ms') for s in servers if s.get('battle')), None) or next((s.get('ms') for s in servers), None)
    except Exception:
        ping = None
    return play_health.speed(getattr(agent, 'round_trips', None), ping)

def battle_over() -> bool:
    with V.LOCK:
        frame, health = (V.STATE['frame'] or {}, V.STATE['health'] or {})
    tick = int(frame.get('game_tick') or 0)
    return health.get('status') == 'terminal_or_unverified_towers' or (tick >= REGULAR_TICKS and clock_still_s() > 3.0)

def mid_battle_stall() -> bool:
    with V.LOCK:
        frame = V.STATE['frame'] or {}
    tick = int(frame.get('game_tick') or 0)
    return bool(frame.get('battle_active')) and 0 < tick < REGULAR_TICKS and (not battle_over()) and (clock_still_s() > 3.0)

INSPECTED_AFTER = 10
INSPECTED = "The last moves all came back with an error. If it stays like this: something on this computer that inspects secure connections (an antivirus scanning HTTPS, a VPN or a proxy) may be changing Clash AI's requests. Try turning that off for Clash AI, or adding Clash AI to its exceptions."

def play_warnings(reader_error, age) -> list[dict]:
    import model_server as MS
    out = []
    if reader_error and (BOT.running or AUTOPLAY.mode != 'off'):
        if ('未认证的游戏版本' in reader_error or 'is not one the reader knows' in reader_error            # (12-01) a new game version
                or 'game code is not mapped yet' in reader_error or 'manager address is not found yet' in reader_error):
            out.append({'kind': 'game', 'text': MS.shown('117'), 'code': '117'})    # calm: we are updating, nothing to do
            return out
        if '采样器' in reader_error or 'sampler' in reader_error.lower():
            code = '202'
        elif 'could not start on the device' in reader_error:
            code = '206'
        elif 'not running' in reader_error:
            code = '203'
        elif 'not found' in reader_error or 'offline' in reader_error:
            code = '201'
        else:
            code = '204'
        out.append({'kind': 'device', 'text': MS.shown(code), 'code': code})
    elif BOT.running and age is not None and (age > 5):
        out.append({'kind': 'device', 'text': MS.shown('205')})
    agent = getattr(getattr(BOT, 'runner', None), 'agent', None)
    ms = getattr(agent, 'last_ms', None)
    if BOT.running and ms is not None and (ms > 400):
        out.append({'kind': 'slow', 'text': MS.shown('207')})
    if BOT.running and MS.HELLO.refusal:
        out.append({'kind': 'server', 'text': MS.HELLO.refusal})
    elif BOT.running and getattr(agent, 'last_error', None) and (time.time() - agent.last_error_at < 30):
        out.append({'kind': 'server', 'text': agent.last_error})
    if BOT.running and getattr(agent, 'run199', 0) >= INSPECTED_AFTER:
        out.append({'kind': 'inspected', 'text': INSPECTED})
    if BOT.running and BOT.input_gaps:
        out.append({'kind': 'missing', 'text': MS.shown('208')})
    if (BOT.running or AUTOPLAY.mode != 'off') and (not reader_error) and mid_battle_stall():
        out.append({'kind': 'stall', 'text': MS.shown('210'), 'code': '210'})
    if (MS.HELLO.subscription or {}).get('limit_reached'):
        out.append({'kind': 'limit', 'text': MS.shown('112')})
    wrong = wrong_screen()
    if wrong:
        out.append({'kind': 'screen', 'text': MS.shown('209')})
    left = time_left()
    if left is not None and 0 < left <= 600:
        out.append({'kind': 'ending', 'text': MS.shown('141')})
    return out
SCREEN = (900, 2000)
_SCREEN: dict = {}

def wrong_screen() -> str:
    if not PLAY_ONLY:
        return ''
    if time.time() - _SCREEN.get('at', 0) > 30:
        _SCREEN['at'] = time.time()
        try:
            out = subprocess.run([str(V.ADB), '-s', SERIAL, 'shell', 'wm size'], capture_output=True, text=True, timeout=10).stdout
            sizes = {}
            for line in out.splitlines():
                kind, _, value = line.partition(':')
                w, _, h = value.strip().partition('x')
                if w.isdigit() and h.strip().isdigit():
                    sizes[kind.strip().split()[0].lower()] = (int(w), int(h))
            size = sizes.get('override') or sizes.get('physical')
            _SCREEN['why'] = '' if size in (None, SCREEN) else f'The MuMu screen is {size[0]} x {size[1]}: Clash AI plays on 900 x 2000 only. In MuMu: settings -> display -> custom resolution 900 x 2000, DPI 300, then restart the device.'
        except Exception:
            pass
    return _SCREEN.get('why', '')

def device_guard() -> None:
    last = 0.0
    while True:
        time.sleep(10)
        try:
            with V.LOCK:
                error = V.STATE['error'] or ''
            if 'not running' in error and (BOT.running or AUTOPLAY.mode != 'off') and (time.time() - last > 60):
                last = time.time()
                import play_health

                def shell(command: str) -> str:
                    return subprocess.run([str(V.ADB), '-s', SERIAL, 'shell', command], capture_output=True, text=True, timeout=20, creationflags=134217728 if sys.platform == 'win32' else 0).stdout
                BOT.note('the game is not running on the device: ' + play_health.open_game(shell, time.sleep))
        except Exception:
            pass
HOLD: dict = {'until': 0.0}
HOLD_KEEP_S = 180.0
HOLD_WORDS = 'Clash AI maintenance break'

def held() -> bool:
    return time.time() < HOLD['until']

def _autoplay_blocked() -> str:
    import model_server as MS
    if held():
        return HOLD_WORDS
    agent = getattr(getattr(BOT, 'runner', None), 'agent', None)
    if str(getattr(agent, 'last_error', None) or '').startswith('Error 115') and time.time() - getattr(agent, 'last_error_at', 0.0) < 20:
        return 'every console place of your subscription is in use'
    if not BOT.running or not BOT.armed:
        return 'the bot is not playing'
    if PLAY_ONLY and (not MS.HELLO.ok_at):
        return MS.HELLO.refusal or 'the server has not confirmed the subscription'
    if (MS.HELLO.subscription or {}).get('limit_reached'):
        return "today's play time is used up"
    if PLAY_ONLY and needs_binding():
        return 'no player linked yet'
    if PLAY_ONLY and (not server_answers()):
        return SERVER_WAIT
    return ''

def autoplay_health() -> dict:
    state = str(AUTOPLAY.state or '')
    waiting = state in ('battle under way', 'matchmaking', 'off') or state.startswith(('no new battle', 'waiting: Clash AI', 'finished'))
    since = getattr(AUTOPLAY, 'state_since', None) or time.time()
    waiting = waiting or state.startswith(getattr(AUTOPLAY, 'WAITS', ()))
    try:
        line = AUTOPLAY.line()
    except Exception:
        line = ''
    return {'stuck_s': 0 if AUTOPLAY.mode == 'off' or waiting else int(time.time() - since), 'state': state[:80], 'finished': state.startswith('finished'), 'line': line[:300], 'gems_spent': int(getattr(AUTOPLAY, 'gems_spent', 0) or 0), 'mode': AUTOPLAY.mode}
SERVER_WAIT = 'our server is not answering: no new battle until it is back'
_ANSWERS = {'at': 0.0, 'ok': True}

def server_answers() -> bool:
    now = time.time()
    if now - _ANSWERS['at'] < (15 if _ANSWERS['ok'] else 5):
        return _ANSWERS['ok']
    import model_server as MS
    try:
        MS._request('/ping', timeout=4)
        ok = True
    except Exception:
        ok = False
    _ANSWERS.update(at=now, ok=ok)
    return ok

def needs_binding() -> bool:
    import model_server as MS
    said = MS.HELLO.subscription or MS.subscription() or {}
    return bool(said.get('needs_binding'))

def current_account() -> str | None:
    global _LAST_ACCOUNT
    with V.LOCK:
        accounts, health = (V.STATE['accounts'], V.STATE['health'] or {})
        in_battle = bool((V.STATE['frame'] or {}).get('battle_active'))
    side = health.get('local_side')
    row = next((a for a in accounts or [] if a and a.get('side') == side), None)
    if in_battle and row and (row.get('lo') is not None):
        _LAST_ACCOUNT = f"{int(row.get('hi') or 0)}:{int(row['lo'])}"
    elif not in_battle:
        _LAST_ACCOUNT = home_account() or _LAST_ACCOUNT
    return _LAST_ACCOUNT
_HOME: dict = {'account': None, 'at': 0.0}
LINK: dict = {'error': '', 'ask': ''}
import play_health as _PH
LINK_ASK = _PH.LinkAsk()
SWITCH = _PH.Switch()

def home_account() -> str | None:
    import mac_profile
    import device_tools as DT
    chain = getattr(mac_profile, 'PLAYER_CHAIN', None)
    if not (PLAY_ONLY and chain and DT.active()):
        return None
    if time.time() - _HOME['at'] < 10:
        return _HOME['account']
    _HOME['at'] = time.time()
    try:
        import native_core.mumu_live_protocol as P
        pid = subprocess.run([str(V.ADB), '-s', SERIAL, 'shell', 'pidof com.supercell.clashroyale'], capture_output=True, text=True, timeout=10).stdout.strip()
        if not pid.isdigit():
            return _HOME['account']
        out = DT.run(V.ADB, SERIAL, 'player_id', f'{pid} ' + ' '.join((hex(int(x)) for x in chain)), timeout=15, root=lambda c: P.root_command(c)).decode('utf-8', 'replace').strip().splitlines()
        row = json.loads(out[-1]) if out else {}
        if row.get('lo'):
            _HOME['account'] = f"{int(row.get('hi') or 0)}:{int(row['lo'])}"
    except Exception:
        pass
    return _HOME['account']

def binding_watch() -> None:
    import zlib
    import model_server as MS
    sent, tried = (None, None)
    while True:
        time.sleep(1.0)
        try:
            if SWITCH.wanted(time.time()) and (not needs_binding()):
                switch_step()
                continue
            if needs_binding():
                with V.LOCK:
                    frame, health = (V.STATE['frame'], V.STATE['health'] or {})
                    accounts = V.STATE['accounts'] or []
                side = health.get('local_side')
                kept = LINK_ASK.confirmed()
                if kept is not None and MS.HELLO.confirmed() and (not tried) and (time.time() >= LINK.get('retry_at', 0.0)):
                    side, frame = kept
                elif not (frame and frame.get('battle_active')):
                    tried = None
                    continue
                elif side not in (0, 1) or tried or (not MS.HELLO.confirmed()):
                    continue
                else:
                    row = {a.get('side'): a for a in accounts if a and int(a.get('lo') or 0) > 0}
                    anymode = any_mode()
                    if anymode and 1 - side in row and (side not in row):
                        continue
                    tag = V._tag(int(row[side].get('hi') or 0), int(row[side]['lo'])) if side in row and (1 - side not in row or anymode) else ''
                    what = LINK_ASK.offer(tag, side, frame)
                    LINK['ask'] = LINK_ASK.waiting()
                    if what != 'send':
                        continue
                tried = True
                try:
                    MS._request('/link', zlib.compress(json.dumps({'side': side, 'frame': frame}).encode(), 1), {'Content-Type': 'application/octet-stream'}, timeout=10)
                    LINK['error'], LINK['ask'] = ('', '')
                    LINK_ASK.done()
                    BOT.note('player linked to this key')
                    MS.HELLO.check_now()
                except RuntimeError as error:
                    number = MS.error_code(str(error))
                    LINK['error'] = MS.shown(number) if number else 'Error 131'
                    BOT.note(f"player not linked: {LINK['error']}")
                    if number:
                        LINK_ASK.done()
                        LINK['ask'] = ''
                    else:
                        LINK['retry_at'] = time.time() + 10
                    if MS.refused(str(error)) and MS.HELLO.on_command is not None:
                        MS.HELLO.refusal, MS.HELLO.refusal_code = (MS.shown(number), MS.KINDS.get(number, ''))
                        MS.HELLO.refusal_number, MS.HELLO.ok_at = (number, 0.0)
                        MS.HELLO.on_command({'op': 'refused', 'text': MS.shown(number)})
                continue
            if not MS.HELLO.confirmed():
                continue
            account = current_account()
            if account and account != sent:
                sent = account
                BOT.note('player read: checking it')
                MS.HELLO.check_now()
        except Exception as error:
            BOT.note(f'player check failed: {error}')

def any_mode() -> bool:
    import model_server as MS
    sub = getattr(MS.HELLO, 'subscription', None) or {}
    switches = sub.get('switches')
    return sub.get('any_mode') is True or (isinstance(switches, dict) and switches.get('any_mode') is True)


def switch_step() -> None:
    import zlib
    import model_server as MS
    with V.LOCK:
        frame, health = (V.STATE['frame'], V.STATE['health'] or {})
        accounts = V.STATE['accounts'] or []
    tags = {a.get('side'): V._tag(int(a.get('hi') or 0), int(a['lo'])) for a in accounts if a and int(a.get('lo') or 0) > 0}
    send = SWITCH.look(frame, health.get('local_side'), tags, time.time(), any_mode())
    if send is None:
        return
    side, frame = send
    try:
        MS._request('/switch', zlib.compress(json.dumps({'side': side, 'frame': frame}).encode(), 1), {'Content-Type': 'application/octet-stream'}, timeout=10)
        SWITCH.sent('ok', time.time())
        BOT.note('this key now plays for the player in the game')
        V.SUSPENDED.clear()
        MS.HELLO.check_now()
    except RuntimeError as error:
        number = MS.error_code(str(error))
        result = 'later' if number == '154' else 'refused' if number else 'missing' if ' 404' in str(error) else 'unreached'
        SWITCH.sent(result, time.time(), MS.shown(number) if number else '')
        if result in ('refused', 'missing'):
            BOT.note(f'player not switched: {SWITCH.error}')
_LAST_ACCOUNT = None
_GAME_BUILD: dict = {}

def game_build() -> int | None:
    if time.time() - _GAME_BUILD.get('at', 0) > 60:
        import mac_profile
        try:
            _GAME_BUILD.update(at=time.time(), build=mac_profile.installed_version(V.ADB, SERIAL))
        except Exception:
            _GAME_BUILD.update(at=time.time(), build=None)
    return _GAME_BUILD.get('build')
_LINK_TRIED: dict = {'account': None}

def link_new_player() -> None:
    import zlib
    import model_server as MS
    said = MS.HELLO.subscription or {}
    with V.LOCK:
        frame, health = (V.STATE['frame'], V.STATE['health'] or {})
    if not (PLAY_ONLY and _LAST_ACCOUNT and (_LAST_ACCOUNT != _LINK_TRIED['account']) and frame and frame.get('battle_active') and (health.get('local_side') in (0, 1))):
        return
    limit, linked = (said.get('max_accounts'), said.get('accounts'))
    if 'max_accounts' in said and (limit is None or (linked is not None and int(linked) >= int(limit))):
        return
    _LINK_TRIED['account'] = _LAST_ACCOUNT
    try:
        MS._request('/link', zlib.compress(json.dumps({'side': health['local_side'], 'frame': frame}).encode(), 1), {'Content-Type': 'application/octet-stream'}, timeout=10)
        LINK['error'] = ''
    except RuntimeError as error:
        number = MS.error_code(str(error))
        LINK['error'] = MS.shown(number) if number else ''

def hello_report() -> dict:
    import socket
    with V.LOCK:
        in_battle = bool((V.STATE['frame'] or {}).get('battle_active'))
    current_account()
    try:
        link_new_player()
    except Exception:
        pass
    agent = getattr(getattr(BOT, 'runner', None), 'agent', None)
    return {'port': PORT, 'computer': socket.gethostname(), 'in_battle': in_battle, 'plays': BOT.plays, 'game_build': game_build(), 'mode': 'off' if not BOT.running else 'play' if BOT.armed else 'watch', 'model': BOT.model, 'status': (BOT.status or '')[:120], 'last_ms': getattr(agent, 'last_ms', None), 'account': _LAST_ACCOUNT}
AUTOPLAY = None

def MS_kind() -> str:
    import model_server as MS
    return MS.HELLO.refusal_code

def MS_number() -> str:
    import model_server as MS
    return getattr(MS.HELLO, 'refusal_number', '')

def hard_stop(number: str) -> None:
    import model_server as MS
    BOT.note(f'the end: {MS.shown(number)}')
    try:
        AUTOPLAY.set('off')
        if BOT.running:
            BOT.set_mode('off', None)
    finally:
        MS.HELLO.refusal, MS.HELLO.refusal_code, MS.HELLO.refusal_number = (MS.shown(number), 'ended', number)
        MS.HELLO.ok_at = 0.0
        V.SUSPENDED.set()
        V.remove_device_tools()
        if not _ended_plays_free(number):
            MS.logout()

def _ended_plays_free(number: str) -> bool:
    try:
        if str(number) != '110':
            return False
        import local_play
        return bool(local_play.baked())
    except Exception:
        return False
TIME_LEFT: dict = {'seconds': None, 'at': 0.0, 'trial': False, 'played': 0.0}

def MS_sub() -> dict:
    import model_server as MS
    return MS.HELLO.subscription or {}

def time_left() -> float | None:
    if TIME_LEFT['seconds'] is None:
        return None
    if TIME_LEFT['trial'] and (not MS_sub().get('trial_clock')):
        return TIME_LEFT['seconds'] - TIME_LEFT['played']
    return TIME_LEFT['seconds'] - (time.time() - TIME_LEFT['at'])

def deadline_watch() -> None:
    import model_server as MS
    last = None
    while True:
        time.sleep(1.0)
        try:
            said = MS.HELLO.subscription or {}
            if said.get('seconds_left') is not None and said is not last:
                last = said
                TIME_LEFT.update(seconds=float(said['seconds_left']), at=time.time(), trial=bool(said.get('trial')), played=0.0)
            if TIME_LEFT['trial'] and BOT.running and BOT.armed:
                with V.LOCK:
                    in_battle = bool((V.STATE['frame'] or {}).get('battle_active'))
                if in_battle:
                    TIME_LEFT['played'] += 1.0
            left = time_left()
            if left is not None and left <= 0 and (not V.SUSPENDED.is_set()):
                with V.LOCK:
                    in_battle = bool((V.STATE['frame'] or {}).get('battle_active'))
                if not in_battle or left < -600:
                    hard_stop('142' if TIME_LEFT['trial'] else '110')
        except Exception as error:
            BOT.note(f'deadline check failed: {error}')

def report_crash(args) -> None:
    import traceback
    import model_server as MS
    text = ''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    try:
        BOT.note(f"thread {getattr(args.thread, 'name', '?')} died: {args.exc_type.__name__}: {args.exc_value}")
        MS._request('/report', json.dumps({'where': f"console thread {getattr(args.thread, 'name', '?')} died", 'error': text[-6000:], 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
    except Exception:
        pass

def tools_selftest() -> None:
    import model_server as MS
    import device_tools as DT
    import native_core.mumu_live_protocol as P
    time.sleep(20.0)
    lines = []
    for name, args in (('live_sampler_tbi', ''), ('popup_probe', '1'), ('queue_probe', ''), ('turn_clock', '')):
        try:
            command, data = DT._command(V.ADB, SERIAL, name, args, lambda c: P.root_command(c))
            done = subprocess.run([str(V.ADB), '-s', SERIAL, 'shell', command + '; echo EXIT=$?'], input=data, capture_output=True, timeout=60)
            out = (done.stdout + done.stderr).decode('utf-8', 'replace').strip().replace('\n', ' | ')
            lines.append(f'{name} ({len(data)} b64 bytes): {out[-300:]}')
        except Exception as error:
            lines.append(f'{name}: {type(error).__name__}: {error}'[:300])
    try:
        cpu = DT.arch(V.ADB, SERIAL)
    except Exception as error:
        cpu = f'? {error}'
    try:
        MS._request('/report', json.dumps({'where': 'console: device tools self-test', 'error': f'cpu {cpu}\n' + '\n'.join(lines), 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
    except Exception:
        pass

def startup_report() -> None:
    import model_server as MS
    import mac_profile
    started, sent, last_error, changes = (time.time(), 0, None, 0)
    while sent < 3:
        time.sleep(2.0)
        with V.LOCK:
            frame, health, error = (V.STATE['frame'] or {}, V.STATE['health'] or {}, V.STATE['error'])
        if frame.get('battle_active'):
            try:
                MS._request('/report', json.dumps({'where': 'console: reader sees a battle', 'error': f"tick {frame.get('game_tick')} side {health.get('local_side')} players {len(frame.get('players') or [])} entities {len(frame.get('entities') or [])} | build {mac_profile.VERSION_CODE} {getattr(mac_profile, 'ABI', '?')}", 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
            except Exception:
                pass
            return
        if error and error != last_error and (changes < 10):
            last_error, changes = (error, changes + 1)
            try:
                MS._request('/report', json.dumps({'where': f'console: reader error ({changes})', 'error': f"{error}\nhealth: {json.dumps(health)[:300]}\nbuild {mac_profile.VERSION_CODE} {getattr(mac_profile, 'ABI', '?')} manager {hex(mac_profile.MANAGER_RVA)}", 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
            except Exception:
                pass
        if time.time() - started < 60 + 180 * sent:
            continue
        sent += 1
        try:
            ask = lambda command: subprocess.run([str(V.ADB), '-s', SERIAL, 'shell', command], capture_output=True, text=True, timeout=15).stdout.strip()
            text = '\n'.join([f'reader error: {error}', f'health: {json.dumps(health)[:400]}', f"frame: tick {frame.get('game_tick')} battle {frame.get('battle_active')} keys {sorted(frame)[:12]}", f'game build: {game_build()} | profile: build {mac_profile.VERSION_CODE} manager {hex(mac_profile.MANAGER_RVA)} shift {hex(mac_profile.LIBG_SHIFT)}', f"abi list: {ask('getprop ro.product.cpu.abilist')}", f"game package: {ask('pm path com.supercell.clashroyale')}", f"game pid: {ask('pidof com.supercell.clashroyale')}", f"""device processes: {ask('ps -A -o NAME | grep -iE "reader|probe|sampler|memexec|fast_tap|turn"')}""", *[str(x)[:300] for x in BOT.log[-10:]]])
            MS._request('/report', json.dumps({'where': f'console start: no battle seen yet ({sent}/3)', 'error': text, 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
        except Exception:
            continue

def stall_watch() -> None:
    import model_server as MS
    import play_health
    since, reported, plays = (None, False, 0)
    freeze = play_health.Freeze()
    while True:
        time.sleep(5.0)
        try:
            with V.LOCK:
                in_battle = bool((V.STATE['frame'] or {}).get('battle_active'))
                tick = (V.STATE['frame'] or {}).get('game_tick')
            ended = freeze.look(mid_battle_stall(), in_battle, tick, time.time())
            if ended and BOT.running:
                try:
                    MS._request('/report', json.dumps({'where': 'console: game freeze ended', 'error': ended, 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
                except Exception:
                    pass
            if not (in_battle and BOT.running and BOT.armed):
                since, reported = (None, False)
                continue
            still = clock_still_s()
            if since is None or BOT.plays != plays:
                since, plays = (time.time(), BOT.plays)
                continue
            if not reported and time.time() - since > 40:
                import play_health
                with V.LOCK:
                    frame, health = (V.STATE['frame'] or {}, V.STATE['health'] or {})
                    reader_error = V.STATE['error']
                cause = play_health.no_play_cause(frame, health, still, str(BOT.status), ours_in_battle(), unanswered_s())
                reported = True
                if cause in ('battle over', 'watching') or battle_over():
                    continue
                seen = [f"side {p.get('side')}: hand {p.get('hand_deck_indices')} deck {len(p.get('deck_card_ids') or [])} cards, elixir {p.get('elixir_raw')}" for p in frame.get('players') or []]
                towers = [f"tower side {e.get('side')} x {e.get('x')} y {e.get('y')} hp {e.get('hp')}/{e.get('max_hp')} card {e.get('card_id')} kind {e.get('kind')}" for e in frame.get('entities') or [] if e.get('card_id') == -1][:8]
                seen += [f"game mode {frame.get('game_mode')}", *towers]
                with V.LOCK:
                    rows = [x for x in V.STATE['accounts'] or [] if x and x.get('lo') is not None]
                    probe_age = time.time() - (V.STATE.get('queue_updated') or 0)
                seen.append(f"our player in this battle: {ours_in_battle()} (player ids read: {len(rows)}, {probe_age:.0f} s old; linked players: {len((MS.HELLO.subscription or {}).get('players') or ())})")
                text = '\n'.join([f"frame: tick {frame.get('game_tick')} battle {frame.get('battle_active')} local side {health.get('local_side')} can_control {health.get('can_control')} health {health.get('status')} reader error {reader_error}", *seen, f'status: {BOT.status}', f'model: {BOT.model}', f'plays: {BOT.plays}', f'gate: {BOT.gate} ok={BOT.gate_ok}', f'warnings: {BOT.model_warning()} {BOT.deck_warning}', *[str(x)[:300] for x in BOT.log[-25:]]])
                if mid_battle_stall():
                    text = f'GAME CLOCK STOPPED for {clock_still_s():.0f} s (Clash Royale waiting for Supercell)\n' + text
                MS._request('/report', json.dumps({'where': f'console: armed, no play for 40 s [{cause}]', 'error': text, 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
        except Exception:
            continue

def hello_command(command: dict) -> None:
    op = command.get('op')
    if op == 'stop' and BOT.running:
        BOT.note('stopped by the server admin')
        BOT.set_mode('off', None)
    elif op == 'message':
        BOT.note(f"message from the server admin: {command.get('text', '')}")
    elif op == 'refused' and PLAY_ONLY and (MS_kind() == 'ended'):
        hard_stop(MS_number() or '110')
    elif op == 'refused' and PLAY_ONLY and (MS_kind() == 'account') and SWITCH.wanted(time.time()):
        AUTOPLAY.set('off')
        if BOT.running:
            BOT.set_mode('off', None)
    elif op == 'refused' and PLAY_ONLY:
        BOT.note(f"the server refused this console: {command.get('text', '')}")
        AUTOPLAY.set('off')
        if BOT.running:
            BOT.set_mode('off', None)
        V.SUSPENDED.set()
        threading.Thread(target=V.remove_device_tools, daemon=True).start()
    elif op == 'confirmed' and PLAY_ONLY:
        V.SUSPENDED.clear()

def save_settings(**values) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(load_settings() | values))
    except OSError:
        pass
HOG26_DECK = {26000021: 0, 26000014: 2, 27000000: 1, 28000000: 0, 28000011: 0, 26000010: 1, 26000038: 0, 26000030: 0}
EVO_FILE = Path(__file__).resolve().parents[1] / 'build' / 'evo_cycles.json'
_evo_measured: dict = {'at': None, 'table': {}}

def evo_required_for(card_id: int) -> int | None:
    try:
        stamp = EVO_FILE.stat().st_mtime
        if _evo_measured['at'] != stamp:
            _evo_measured.update(at=stamp, table={int(k): int(v) for k, v in json.loads(EVO_FILE.read_text()).items()})
    except (OSError, ValueError):
        _evo_measured.update(at=None, table={})
    card = V.CARDS.get(int(card_id), {})
    return _evo_measured['table'].get(int(card_id)) or card.get('evolution_plays') or card.get('evolution_cycles') or None

def evo_state(progress: int, required: int | None) -> dict:
    done = max(0, int(progress))
    return {'progress': min(done, required) if required else done, 'required': required, 'ready': bool(required and done >= required)}
EXTRA_ABILITY_CARDS = {1741956296: (26000023, 2), 4047250230: (26000099, 0)}
_ability_cards_cache: dict | None = None
_ability_cards_failed_at = 0.0
_ability_cards_lock = threading.Lock()

def ability_cards() -> dict:
    global _ability_cards_cache, _ability_cards_failed_at
    if _ability_cards_cache is not None:
        return _ability_cards_cache
    if time.time() - _ability_cards_failed_at < 5 or not _ability_cards_lock.acquire(blocking=False):
        return dict(EXTRA_ABILITY_CARDS)
    try:
        _ability_cards_cache = {**FLO.ability_card_by_character(), **EXTRA_ABILITY_CARDS}
    except Exception:
        _ability_cards_failed_at = time.time()
        return dict(EXTRA_ABILITY_CARDS)
    finally:
        _ability_cards_lock.release()
    return _ability_cards_cache

def warm_ability_cards() -> None:

    def work():
        for _ in range(6):
            if ability_cards():
                return
            time.sleep(6)
    threading.Thread(target=work, daemon=True).start()

def choose_candidate(prior, revealed, controller_cards):
    if not prior or not prior.get('candidates'):
        return prior
    seen = {V.card_identity(int(card))[0] for card in revealed}
    heroes = {int(card) for card, form in controller_cards if form == 2}
    need = seen | {int(card) for card, _form in controller_cards}
    kept, dropped = ([], [])
    for cand in prior['candidates']:
        cards = [V.card_identity(int(c))[0] for c in cand['cards']]
        forms = dict(zip(cards, cand.get('forms') or [0] * len(cards)))
        why = [f"no {V.CARDS.get(c, {}).get('name', c)}" for c in sorted(need - set(cards))]
        why += [f"{V.CARDS.get(h, {}).get('name', h)} as an evolution" for h in sorted(heroes) if forms.get(h) == 1]
        if heroes and any((f == 2 and c not in heroes for c, f in forms.items())):
            why.append('another hero')
        (dropped if why else kept).append((cand, why))
    out = {**prior, 'fit': len(kept), 'dropped': [{'label': c['label'], 'why': w} for c, w in dropped]}
    if not kept:
        return {**out, 'cards': [], 'forms': [], 'source': f"guess: none of {len(prior['candidates'])} decks fits"}
    best = kept[0][0]
    return {**out, 'cards': best['cards'], 'forms': best['forms'], 'source': f"guess: {best['label']} ({len(kept)} of {len(prior['candidates'])} decks fit)"}

def opponent_view(frame: dict, health: dict, plays: list, queue: list, accounts, prior=None) -> dict | None:
    side = health.get('local_side')
    if side not in (0, 1):
        return None
    other = 1 - side
    tick = int(frame.get('game_tick') or 0)

    def info(card_id: int, form: int=0, **more) -> dict:
        card = V.CARDS.get(card_id, {})
        out = {'card_id': int(card_id), 'name': str(card.get('name', card_id)), 'form': int(form or 0), 'elixir': card.get('elixir'), **more}
        if card_id in evo_known:
            required = evo_required_for(card_id)
            out['evo'] = evo_state(plays_since.get(card_id, 0), required)
        if card_id in hero_known:
            out['hero'] = True
        if (card_id in evo_known or card_id in hero_known) and card_id not in confirmed and (not prior_exact):
            out['form_guess'] = True
        if card.get('rarity') == 'Champion':
            out['champion'] = True
        if card_id in ability_of:
            out['ability'] = ability_of[card_id]
        return out
    evo_known: set = set()
    hero_known: set = set()
    ability_of: dict = {}
    plays_since: dict = {}
    confirmed: set = set()
    prior_exact = (prior or {}).get('kind') in ('published', 'read')
    landed = sorted(((int(p.get('issue_tick') if isinstance(p.get('issue_tick'), int) else p['tick'] - COMMAND_AGE_TICKS), int(p['card_id']), int(p.get('form_code') or 0)) for p in plays if p.get('side') == other and p.get('kind', 'card') == 'card'))
    executed = {(p.get('issue_tick'), p.get('seq')) for p in plays if p.get('side') == other}
    coming = []
    for entry in queue or ():
        issue = entry.get('issue_tick')
        if not isinstance(issue, int) or (issue, entry.get('seq')) in executed or issue + COMMAND_AGE_TICKS <= tick or (V.entry_side(entry, accounts) != other):
            continue
        card_id, form, kind = V.card_identity(int(entry.get('card_id') or 0))
        if kind == 'card':
            coming.append((issue, card_id, form))
    coming.sort()
    sequence = landed + coming
    forms = {card: form for _issue, card, form in sequence}
    for _issue, card, form in sequence:
        form = V.real_form(card, form)
        if form == 1:
            evo_known.add(card)
            confirmed.add(card)
            plays_since[card] = 0
        else:
            plays_since[card] = plays_since.get(card, 0) + 1
            if form == 2:
                hero_known.add(card)
                confirmed.add(card)
    from_field: set = set()
    for entity in frame.get('entities') or ():
        if entity.get('side') == other and isinstance(entity.get('card_id'), int) and (entity['card_id'] in V.FORMS):
            base, form = V.FORMS[entity['card_id']]
            real = V.real_form(base, form)
            (evo_known if real == 1 else hero_known if real == 2 else set()).add(base)
            if real in (1, 2):
                confirmed.add(base)
            from_field.add(base)
    them_frame = next((p for p in frame.get('players') or () if p.get('side') == other), None) or {}
    controller_cards = []
    for ability in them_frame.get('abilities') or ():
        found = ability_cards().get(int(ability.get('character_id') or 0) & 4294967295)
        if found:
            card, form = found
            controller_cards.append((card, form))
            button = int(ability.get('button') or 0)
            ability_of[card] = {'phase': FLO._ABILITY_PHASE_BY_BUTTON.get(button, 'unknown'), 'remaining_ms': max(0, int(ability.get('cooldown_ms') or 0)), 'cooldown_ms': int(ability.get('configured_ms') or 0), 'charges': None if int(ability.get('charges', -1)) == -1 else int(ability['charges'])}
            if form == 2:
                hero_known.add(card)
                confirmed.add(card)
    revealed = list(dict.fromkeys((card for _issue, card, _form in sequence)))
    prior = choose_candidate(prior, revealed, controller_cards)
    held = [V.card_identity(int(card))[0] for card in (prior or {}).get('cards') or ()]
    exact = (prior or {}).get('kind') in ('published', 'read')
    deck_stands = bool(held) and all((card in held for card in revealed)) and (exact or len(revealed) < 8)
    for card, flag in zip(held, (prior or {}).get('forms') or ()):
        (evo_known if V.real_form(card, flag) == 1 else hero_known if V.real_form(card, flag) == 2 else set()).add(card)
    places, cycle = card_cycle([card for _issue, card, _form in landed])
    playing = [False] * 4
    for _issue, card, _form in coming:
        free = [i for i in range(4) if not playing[i]]
        at = next((i for i in free if places[i] == card), None)
        if at is None:
            at = next((i for i in free if places[i] is None), None)
        if at is not None:
            places[at], playing[at] = (card, True)
    hand = [None if card is None else info(card, forms.get(card, 0), playing=playing[i]) for i, card in enumerate(places)]
    guess = source = kind = None
    if deck_stands:
        guess = [info(card, form) for card, form in zip(held, prior.get('forms') or [0] * 8)]
        source, kind = (prior.get('source'), prior.get('kind'))
    them = next((p for p in frame.get('players') or () if p.get('side') == other), None)
    tracked_ids = list(dict.fromkeys([c for c in evo_known] + [c for c, f in controller_cards if f == 2] + [c for c in hero_known] + [c for c, f in controller_cards if f != 2]))
    played = set(revealed)
    known = [info(card, 2 if card in hero_known else 1 if card in evo_known else 0) for card in tracked_ids if not (card in hero_known and card in played and (card not in evo_known))]
    known.sort(key=lambda c: 0 if c.get('champion') else 1 if c.get('hero') else 2)
    return {'elixir': None if them is None else (them.get('elixir_raw') or 0) / 10000.0, 'known': known, 'guess': guess, 'guess_source': source, 'guess_kind': kind, 'guess_dropped': (prior or {}).get('dropped'), 'plays': len(sequence), 'revealed': [info(card, forms[card]) for card in revealed], 'hand': hand, 'cycle': [None if card is None else info(card, forms.get(card, 0)) for card in cycle], 'next': None if cycle[0] is None else info(cycle[0], forms.get(cycle[0], 0))}

def card_cycle(played: list[int]) -> tuple[list, list]:
    places, cycle = ([None] * 4, [None] * 4)
    for card in played:
        at = places.index(card) if card in places else places.index(None) if None in places else 0
        places[at] = cycle.pop(0)
        cycle.append(card)
    return (places, cycle)

def own_cycle(frame: dict, health: dict, plays: list) -> list | None:
    side = health.get('local_side')
    me = next((p for p in frame.get('players') or () if p.get('side') == side), None)
    deck = (me or {}).get('deck_card_ids') or []
    if me is None or len(deck) != 8 or (not 0 <= int(me.get('next_deck_index', -1)) < 8):
        return None
    mine = [int(p['card_id']) for p in sorted((p for p in plays if p.get('side') == side and p.get('kind', 'card') == 'card'), key=lambda p: p.get('tick') or 0)]
    queue = [deck[me['next_deck_index']], None, None, None]
    tail = mine[-3:]
    if queue[0] in tail:
        tail = tail[tail.index(queue[0]) + 1:]
        queue[1:1 + len(tail)] = tail
    else:
        queue[4 - len(tail):] = tail
    hand = [deck[i] for i in me.get('hand_deck_indices') or () if 0 <= i < 8]
    rest = [card for card in deck if card not in hand and card not in queue]
    if queue.count(None) == 1 and len(rest) == 1:
        queue[queue.index(None)] = rest[0]
    flags, progress = (me.get('deck_form_flags') or [], me.get('evo_progress') or [])

    def info(card_id):
        card = V.CARDS.get(card_id, {})
        out = {'card_id': int(card_id), 'name': str(card.get('name', card_id)), 'elixir': card.get('elixir'), 'type': card.get('type')}
        slot = deck.index(card_id) if card_id in deck else -1
        flag = int(flags[slot] or 0) if 0 <= slot < len(flags) else 0
        form = V.real_form(card_id, 2 if flag & 2 else 1 if flag & 1 else 0)
        if card.get('rarity') == 'Champion':
            out['champion'] = True
        if form == 2:
            out['hero'] = True
        elif form == 1:
            have = int(progress[slot]) if 0 <= slot < len(progress) else 0
            out['evo'] = evo_state(have, evo_required_for(card_id))
        return out
    return [None if card is None else info(card) for card in queue]

def pending_commands(queue: list, accounts, tick: int, local_side=None, layout=None) -> list[dict]:
    out = []
    for entry in queue or ():
        issue = entry.get('issue_tick')
        if not isinstance(issue, int) or int(entry.get('card_id') or 0) <= 0:
            continue
        card_id, form, kind = V.card_identity(entry['card_id'])
        side = V.entry_side(entry, accounts)
        remaining = issue + COMMAND_AGE_TICKS - int(tick)
        if side is None or remaining < 0:
            continue
        out.append({**(overlay_geometry(entry.get('x'), entry.get('y'), card_id, local_side, layout) if kind == 'card' else {}), 'x': entry.get('x'), 'y': entry.get('y'), 'side': int(side), 'card_id': card_id, 'form': form, 'kind': kind, 'name': 'ability' if kind == 'ability' else V.CARDS.get(card_id, {}).get('name', str(card_id)), 'remaining_ticks': remaining})
    return out

def native_to_screen(x: int, y: int, side: int, layout) -> tuple[float, float]:
    cx, cy = (18000 - x, 32000 - y) if side == 1 else (x, y)
    fx = 1 - cx / 18000
    return (layout.arena_left + fx * (layout.arena_right - layout.arena_left), layout.arena_bottom - cy / 32000 * (layout.arena_bottom - layout.arena_top))

def overlay_geometry(x, y, card_id: int, local_side, layout) -> dict:
    if layout is None or local_side not in (0, 1) or x is None or (y is None):
        return {}
    try:
        sx, sy = native_to_screen(int(x), int(y), local_side, layout)
    except (AttributeError, TypeError):
        return {}
    radius = LANDING.SPELL_RADIUS.get(int(card_id))
    return {'screen_x': round(sx), 'screen_y': round(sy), 'screen_w': layout.width, 'screen_h': layout.height, 'radius_x': round(radius * 1000 / 18000 * (layout.arena_right - layout.arena_left)) if radius else None, 'radius_y': round(radius * 1000 / 32000 * (layout.arena_bottom - layout.arena_top)) if radius else None}
_SCREEN = {'at': 0.0, 'layout': None}

def screen_layout():
    if BOT.layout is not None:
        return BOT.layout
    if time.time() - _SCREEN['at'] > 30:
        _SCREEN['at'] = time.time()
        import re
        try:
            sizes = re.findall('(\\d+)x(\\d+)', adb_run(ADB, SERIAL, 'shell', 'wm size'))
            _SCREEN['layout'] = ScreenLayout.from_size(*map(int, sizes[-1])) if sizes else None
        except Exception:
            _SCREEN['layout'] = None
    return _SCREEN['layout']

def vision_boxes(frame, local_side, layout) -> list[dict]:
    if layout is None or local_side not in (0, 1):
        return []
    tile_w = (layout.arena_right - layout.arena_left) / 18
    tile_h = (layout.arena_bottom - layout.arena_top) / 32
    out = []
    for e in frame.get('entities') or ():
        oid, cid = (e.get('category'), e.get('card_id'))
        if not isinstance(oid, int) or not isinstance(cid, int) or cid == -1 or (5000000 <= oid < 5000006):
            continue
        base = V.FORMS.get(cid, (cid, 0))[0]
        spell = base // 1000000 == 28
        us = e.get('us') or {}
        if oid < 5000000:
            if not spell:
                continue
            area = oid < 4000000
            r = LANDING.SPELL_RADIUS.get(base) if area else None
            w = h = (2 * r if r else 3.0) if area else 1.2
            centre_dy = 0.0
        else:
            if not (e.get('max_hp') or 0) > 0:
                continue
            if e.get('side') != local_side and (us.get('invisible') or us.get('hidden')):
                continue
            hp, air = (e['max_hp'], bool(us.get('airborne')))
            building = base // 1000000 == 27
            w, h = (2.2, 2.2) if building else (1.4, 1.6) if air else (0.9, 1.2) if hp < 400 else (1.3, 1.7) if hp < 1500 else (1.8, 2.3) if hp < 4000 else (2.4, 3.0)
            centre_dy = 0.25 - (1.0 if air else 0) - h / 2
        try:
            sx, sy = native_to_screen(int(e['x']), int(e['y']), local_side, layout)
        except (KeyError, TypeError, ValueError):
            continue
        out.append({'screen_x': round(sx), 'screen_y': round(sy + centre_dy * tile_h), 'box_w': round(w * tile_w), 'box_h': round(h * tile_h), 'screen_w': layout.width, 'screen_h': layout.height, 'side': int(e.get('side', 0)), 'name': V.CARDS.get(base, {}).get('name', str(cid)), 'air': bool(us.get('airborne'))})
    return out
LANDINGS = LANDING.LandingTracker()

def landings_for_overlay(frame, health, plays, layout) -> list[dict]:
    side = health.get('local_side')
    if side not in (0, 1):
        return []
    out = []
    for landing in LANDINGS.update((frame.get('chain') or {}).get('battle'), int(frame.get('game_tick') or 0), 1 - side, plays, frame.get('entities')):
        out.append({**overlay_geometry(landing['x'], landing['y'], landing['card_id'], side, layout), 'x': landing['x'], 'y': landing['y'], 'side': 1 - side, 'card_id': landing['card_id'], 'form': landing['form'], 'kind': 'card', 'name': V.CARDS.get(landing['card_id'], {}).get('name', str(landing['card_id'])), 'remaining_ticks': -1})
    return out

def screen_cell(column: int, row: int, side: int) -> int:
    if side == 1:
        column, row = (X_TILES - 1 - column, Y_TILES - 1 - row)
    return row * X_TILES + column

def opponent_deck_file(account, *, fresh_after: float):
    if account is None:
        return (None, None, '')
    path = V.DECKS / f'{account}.json'
    try:
        body = json.loads(path.read_text())
    except (OSError, ValueError):
        return (None, None, '')
    deck = body.get('deck') or []
    if len(deck) != 8 or body.get('written', 0) < fresh_after:
        return (None, None, '')
    names = ', '.join((str(V.CARDS.get(c, {}).get('name', c)) for c in deck))
    return (list(deck), body.get('forms'), f'opponent deck from their console: {names}')

class OutcomeLatch:
    HOLD_S = 0.5

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.result, self.since, self.over = (None, None, False)

    def update(self, result, now: float) -> str | None:
        if result is None:
            self.since = None
            if self.over:
                self.over, self.result = (False, None)
                return 'withdrawn'
            return None
        self.since = self.since if self.since is not None else now
        if not self.over and now - self.since >= self.HOLD_S:
            self.result, self.over = (result, True)
            return 'over'
        return None

class Bot:

    def __init__(self):
        self.model = None
        self.running = False
        self.armed = False
        self.status = 'off'
        self.plays = 0
        self.last_play = ''
        self.last_result = ''
        self._last_line, self._repeats, self._first_stamp = (None, 0, '')
        self.log: list[str] = []
        self.thread = None
        self.layout = None
        self.gate = 'unchecked'
        self.gate_ok = False
        saved = load_settings()
        self.temperature = float(saved.get('temperature', 0.0))
        self.human_touch = bool(saved.get('human_touch', PLAY_ONLY))
        self.fast_reaction = bool(saved.get('fast_reaction', True))
        self.input_gaps: list[str] = []
        self.decoding_used = None
        self.timing = 'live'
        self.runner = None
        self.deck_warning = ''
        self.tracker = None
        self.opp_deck = None
        self.seen_plays = 0
        self.deduced = ''
        self.rtt: list[int] = []
        self.overheads: list[int] = []
        self.told_delay: int | None = None
        self.target_delay = TARGET_DELAY
        self.late_plays = 0
        self.tapper = None
        self._timing = None
        self._battle_key = None
        self._resend: list[dict] = []
        self.opponent_prior: dict | None = None
        self._dealt: dict[int, tuple[int, int]] = {}
        self.opponent_intel = None

    def prior_deck(self, battle) -> dict | None:
        if not self.running or str(battle) != str(self._battle_key):
            return None
        with V.LOCK:
            read = dict(V.STATE.get('opp_read') or {})
        if read.get('battle') == str(battle):
            return {**read, 'source': 'their deck, read from the game', 'kind': 'read'}
        if self.opponent_prior and self.opponent_prior.get('battle') == str(battle):
            return self.opponent_prior
        intel = self.opponent_intel
        candidates = INTEL.candidates(intel) if intel else []
        if candidates:
            return {'cards': candidates[0]['cards'], 'forms': candidates[0]['forms'], 'candidates': candidates, 'source': f"guess: {candidates[0]['label']}", 'kind': 'api'}
        return None

    def fast_reaction_now(self) -> bool:
        import model_server as MS
        allowed = (MS.HELLO.subscription or {}).get('fast_reaction', True) if PLAY_ONLY else True
        return bool(self.fast_reaction and allowed)

    def set_fast_reaction(self, on: bool) -> str:
        self.fast_reaction = bool(on)
        save_settings(fast_reaction=self.fast_reaction)
        runner = self.runner
        if runner is not None and hasattr(runner, 'fast_reaction'):
            runner.fast_reaction = self.fast_reaction_now()
        self.note(f"fast reaction {('on' if self.fast_reaction_now() else 'off')}" + (' (not allowed on this subscription)' if self.fast_reaction and (not self.fast_reaction_now()) else ''))
        return 'ok'

    def model_warning(self) -> str:
        if self.running and self.armed and str(self.model).startswith('fl:'):
            return f"{self.model} was trained without the game's 1.3 s command delay: its plays land later than it expects (Cannon often too late to pull). The clashai models are trained for it."
        return ''

    def trace(self, kind: str, **row) -> None:
        if PLAY_ONLY:
            return
        try:
            if self._timing is None:
                self._timing = open(TIMING_FILE, 'a', encoding='utf-8', buffering=1)
            row = {k: round(v, 4) if isinstance(v, float) else v for k, v in row.items()}
            self._timing.write(json.dumps({'kind': kind, 't': round(time.time(), 4), 'port': PORT, 'battle': self._battle_key, **row}) + '\n')
        except OSError:
            pass

    def _tap_lag(self) -> int:
        recent = sorted(self.rtt[-9:])
        return min(6, recent[len(recent) // 2]) if recent else 2

    def note(self, line: str) -> None:
        stamp = time.strftime('%H:%M:%S')
        if self.log and self._last_line == line:
            self._repeats += 1
            self.log[-1] = f'{self._first_stamp}-{stamp}  {line}  (x{self._repeats + 1})'
        else:
            self._last_line, self._repeats, self._first_stamp = (line, 0, stamp)
            self.log.append(f'{stamp}  {line}')
            del self.log[:-200]
            if any((k in line for k in ('not shown to the model', 'unknown to', 'not given to the tracker', 'are unknown to'))) and 'same as in training' not in line:
                self.input_gaps = (self.input_gaps + [line])[-5:]
        if PLAY_ONLY:
            return
        try:
            with open(LOG_FILE, 'a', encoding='utf-8') as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {line}\n")
        except OSError:
            pass

    def start(self, model: str, armed: bool) -> str:
        if self.running:
            return 'already running'
        if PLAY_ONLY:
            import model_server as MS
            if not MS.HELLO.confirmed():
                MS.HELLO.once(hello_report, hello_command)
            if not MS.HELLO.confirmed():
                why = MS.HELLO.refusal or 'the model server cannot be reached'
                self.note(f'not started: {why}')
                return f'not started: {why}'
        if model not in MA.MODELS and model not in FLB.CHECKPOINTS and (model not in JA.available()) and (model != 'test:clutch') and (not EV.is_everlight(model)):
            return f'unknown model {model}'
        self.model, self.armed, self.plays = (model, armed, 0)
        self.running = True
        self.deck_warning = ''
        self.status = f'{model}: loading'
        self.log = []
        self._run_id = getattr(self, '_run_id', 0) + 1
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.bot_run = self._run_id
        self.thread.start()
        return 'started'

    @property
    def running(self) -> bool:
        mine = getattr(threading.current_thread(), 'bot_run', None)
        on = bool(getattr(self, '_running', False))
        return on if mine is None else on and mine == getattr(self, '_run_id', 0)

    @running.setter
    def running(self, value) -> None:
        self._running = bool(value)

    def replaced(self) -> bool:
        mine = getattr(threading.current_thread(), 'bot_run', None)
        return mine is not None and mine != getattr(self, '_run_id', 0)

    def stop(self) -> str:
        self.running = False
        self.status = 'off'
        thread = getattr(self, 'thread', None)
        if thread is not None and thread.is_alive() and (thread is not threading.current_thread()):
            thread.join(timeout=3.0)
        return 'stopped'
    EVO_FILE = Path(__file__).resolve().parents[1] / 'build' / 'evo_cycles.json'

    @property
    def evo_required(self) -> dict:
        if not hasattr(self, '_evo_required'):
            try:
                self._evo_required = {int(k): int(v) for k, v in json.loads(self.EVO_FILE.read_text()).items()}
            except (OSError, ValueError):
                self._evo_required = {}
        return self._evo_required

    def _measure_evolutions(self, deck: list, me: dict, battle, tick: int) -> None:
        progress = me.get('evo_progress') or []
        previous = getattr(self, '_last_progress', None)
        self._last_progress = (battle, int(tick), list(deck), list(progress))
        if not previous or previous[0] != battle or (not 0 <= int(tick) - previous[1] <= 100) or (previous[2] != list(deck)) or (len(progress) != len(deck)):
            return
        for slot, (before, now) in enumerate(zip(previous[3], progress)):
            if before > 0 and now == 0:
                card = int(deck[slot])
                known = self.evo_required.get(card)
                if known != before:
                    self.evo_required[card] = int(before)
                    self.EVO_FILE.parent.mkdir(parents=True, exist_ok=True)
                    self.EVO_FILE.write_text(json.dumps({str(k): v for k, v in sorted(self.evo_required.items())}))
                    self.note(f"evolution requirement measured: {V.CARDS.get(card, {}).get('name', card)} needs {before} plays" + (f' (was {known})' if known else ''))
    OTHER_CONSOLES = (8777, 8778)

    def _decide_sampling(self, accounts, side) -> bool:
        t = self.temperature
        self.decoding_used = f'temperature {t:.2f}'
        self.note(f'decoding: when to act sampled as trained; card and tile at temperature {t:.2f}' + (' (always its favourite)' if t <= 0 else ' (as trained)' if t >= 1 else ''))
        return True

    def _apply_human_touch(self) -> None:
        tapper = getattr(self, 'tapper', None)
        if tapper is None or not tapper.alive():
            return
        if bool(tapper.human) == self.human_touch:
            return
        why = tapper.set_human(self.human_touch)
        self.note('human touches ON: plays and presses as finger strokes (pressure, size, direction), the odd card touched while no play can come -- every play as fast as before' if self.human_touch and (not why) else f'human touches NOT on: {why}' if why else 'human touches off: plain taps')
    HOVER_MARGIN_MS = 80

    def _maybe_hover(self, moves, deferred, in_flight, abilities_in_flight, me, frame, frame_time, turn, decision_ticks, over, accounts=None, side=None) -> None:
        tapper = getattr(self, 'tapper', None)
        if tapper is None or tapper.human is None or (not self.armed) or over or deferred or abilities_in_flight or (int(frame['game_tick']) < FIRST_TAP_TICK) or any((f.get('issue_tick') is None for f in in_flight)) or any((str(getattr(m[0], 'value', m[0])) in ('play_card', 'activate_ability', 'press_ability') for m in moves or ())):
            return
        if any((int(a.get('button', 0)) in (2, 4) for a in me.get('abilities') or ())):
            return
        now = time.time()
        due = getattr(self, '_next_hover_at', None)
        if due is None or due - now > 120:
            self._next_hover_at = now + tapper.human.idle_gap_s()
            return
        if now < due:
            return
        left_ms = (turn + decision_ticks - int(frame['game_tick'])) * 50.0 - (now - frame_time) * 1000.0
        room_ms = left_ms - tapper.spacing - self.HOVER_MARGIN_MS
        if room_ms < 40:
            return
        now_us = int(frame.get('sample_monotonic_us') or 0)
        dealt = [pos for pos, index in enumerate(me.get('hand_deck_indices') or ()) if index >= 0 and self._dealt.get(pos, (index, 0))[0] == index and (not now_us or now_us - self._dealt.get(pos, (index, 0))[1] >= DEALT_MS * 1000)]
        if not dealt or not scope_gate.check(accounts, side)[0]:
            return
        if tapper.hover(self.layout.hand_point(tapper.human.rng.choice(dealt)), room_ms) is not None:
            self.hovers = getattr(self, 'hovers', 0) + 1
            self._next_hover_at = now + tapper.human.idle_gap_s()

    def action_temperature(self) -> float | None:
        return None if self.temperature >= 1 else max(0.0, self.temperature)

    def set_mode(self, mode: str, model: str | None) -> str:
        if mode not in ('off', 'watch', 'play'):
            return f'unknown mode {mode}'
        if mode == 'off':
            return self.stop()
        if PLAY_ONLY and needs_binding():
            return 'no player linked yet: start a Training Camp battle first'
        if wrong_screen():
            return wrong_screen()
        model = model or self.model
        if not model:
            return 'pick a model'
        if self.running and model == self.model:
            self.armed = mode == 'play'
            self.note(f'mode -> {mode.upper()}' + (' (taps on)' if self.armed else ' (decides, no taps)'))
            return 'ok'
        if self.running:
            self.stop()
        return self.start(model, mode == 'play')

    def _settle_in_flight(self, in_flight: list[dict], queue: list, executed: list, local_account, side: int, tick: int) -> list[dict]:
        claimed = {(f.get('issue_tick'), f.get('seq')) for f in in_flight}
        own_executed = [dict(p, account_lo=local_account) for p in executed if p.get('side') == side and p.get('kind', 'card') == 'card']
        for flight in in_flight:
            if flight.get('issue_tick') is not None:
                continue
            for entry in [*queue, *own_executed]:
                key = (entry.get('issue_tick'), entry.get('seq'))
                if key in claimed or entry.get('card_id') != flight['card'] or (not isinstance(entry.get('issue_tick'), int)) or (entry['issue_tick'] < flight['tap_tick'] - 2) or (local_account is not None and entry.get('account_lo') != local_account):
                    continue
                flight['issue_tick'], flight['seq'] = key
                claimed.add(key)
                self.rtt.append(max(0, entry['issue_tick'] - flight['tap_tick']))
                del self.rtt[:-50]
                if flight.get('turn') is not None and (not flight.get('elixir_wait')) and (not flight.get('deal_wait')):
                    overhead = max(0, entry['issue_tick'] - flight['turn'] - flight['offset'])
                    self.overheads.append(overhead)
                    del self.overheads[:-50]
                    late = overhead - (self.target_delay - COMMAND_AGE_TICKS + 1)
                    if late > 0:
                        self.late_plays += 1
                        self.note(f'late play: landed {late} tick(s) after its target ({self.late_plays} late so far)')
                self._report_latency(flight)
                self._report_placement(flight, entry)
                self._trace_play(flight, entry['issue_tick'])
                break
        now = time.time()

        def lost(flight: dict) -> bool:
            return flight.get('issue_tick') is None and (tick - flight['tap_tick'] > LOST_AFTER_TICKS or now - flight['tap_time'] > IN_FLIGHT_SECONDS)
        for flight in in_flight:
            if not lost(flight):
                continue
            name = V.CARDS.get(flight['card'], {}).get('name', flight['card'])
            again = not flight.get('resent') and flight.get('row') is not None
            self.note(f"tap for {name} never reached the game ({tick - flight['tap_tick']} ticks): " + ('sending it again' if again else 'the play was lost'))
            self._trace_play(flight, None)
            if again:
                self._resend.append({'card': flight['card'], 'row': flight['row'], 'column': flight['column'], 'since': now, 'turn': flight.get('turn'), 'offset': flight.get('offset', 0), 'not_before': 0, 'resend': True, 'timing': {k: v for k, v in (flight.get('timing') or {}).items() if k in ('decided', 'inference_ms', 'frame_age_ms', 'turn_wait_ms', 'frame_tick', 'frame_us', 'received', 'began', 'started')}})
        return [f for f in in_flight if f.get('issue_tick') is None and (not lost(f)) or (f.get('issue_tick') is not None and tick < f['issue_tick'] + COMMAND_AGE_TICKS)]

    def _trace_play(self, flight: dict, issue_tick: int | None) -> None:
        timing = dict(flight.get('timing') or {})
        target = flight['turn'] + flight['offset'] + self.target_delay - COMMAND_AGE_TICKS + 1 if flight.get('turn') is not None else None
        if flight.get('land') is not None:
            target = flight['land'] - COMMAND_AGE_TICKS
        ack = (self.tapper.timing_of(timing['tap_n']) if self.tapper is not None and timing.get('tap_n') else None) or {}
        self.trace('play' if issue_tick is not None else 'lost', card=V.CARDS.get(flight['card'], {}).get('name', flight['card']), turn=flight.get('turn'), offset=flight.get('offset'), target_issue=target, issue_tick=issue_tick, late=issue_tick - target if issue_tick is not None and target is not None else None, elixir_wait=bool(flight.get('elixir_wait')), deal_wait=bool(flight.get('deal_wait')), delay=self.target_delay, gesture_ms=ack.get('gesture_ms'), ack_ms=ack.get('ack_ms'), **timing)

    def _report_placement(self, flight: dict, entry: dict) -> None:
        target = flight.get('target')
        if not target or entry.get('x') is None or entry.get('y') is None:
            return
        dx, dy = ((entry['x'] - target[0]) / 1000.0, (entry['y'] - target[1]) / 1000.0)
        off = (dx * dx + dy * dy) ** 0.5
        name = V.CARDS.get(flight['card'], {}).get('name', flight['card'])
        self.note(f"placement {name}: asked native ({target[0]}, {target[1]}), game got ({entry['x']}, {entry['y']}), off {off:.1f} tiles" + ('  <-- MISPLACED' if off > 1.5 else ''))

    def _lookup_opponent(self, accounts, side: int, battle=None) -> None:
        opponent = next((a for a in accounts or [] if a and a.get('side') == 1 - side), None)
        if not opponent or int(opponent.get('lo') or 0) <= 0 or (not INTEL.available()):
            return

        def work():
            info = INTEL.lookup(int(opponent.get('hi') or 0), int(opponent['lo']))
            if info['error']:
                self.note(f"opponent {info['tag']}: deck lookup failed - {info['error'][:120]}")
                return
            cards = ', '.join((f"{c['name']}{(' (evo)' if c['evolution_level'] else '')}" for c in info['deck']))
            self.note(f"opponent {info['tag']} {info['name']} ({info['trophies']} trophies), equipped deck per API: {cards}")
            self.opponent_intel = info
            try:
                if PLAY_ONLY:
                    raise OSError('not kept')
                V.SESSION.mkdir(parents=True, exist_ok=True)
                with open(V.SESSION / 'opponent_intel.jsonl', 'a', encoding='utf-8') as handle:
                    handle.write(json.dumps({'battle': battle, 'side': 1 - side, 'looked_up': time.time(), **info}) + '\n')
            except OSError:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _report_queue_oddities(self, executed: list, handled: set) -> None:
        for play in executed:
            kind = play.get('kind', 'card')
            if kind == 'card':
                continue
            key = (play.get('issue_tick'), play.get('seq'), play.get('raw_card_id'))
            if key in handled:
                continue
            handled.add(key)
            raw = play.get('raw_card_id', play.get('card_id'))
            if kind == 'unknown':
                self.note(f"queue: card id {raw} is not in this build's catalog (game update?) - play not registered")
            elif kind == 'unattributed':
                self.note(f"queue: a play of {V.CARDS.get(play.get('card_id'), {}).get('name', raw)} could not be attributed to a side - not registered")
            elif kind == 'ability' and play.get('ability_card') is None:
                self.note(f"t={play['tick'] / 20:5.1f}s  side {play['side']} activated an ability")

    def _report_latency(self, flight: dict) -> None:
        timing = flight.get('timing') or {}
        gesture = ''
        if self.tapper is not None and self.tapper.timings:
            last = self.tapper.timings[-1]
            gesture = f", gesture {last['gesture_ms']:.0f} ms"
        ticks = flight['issue_tick'] - flight['tap_tick']
        self.note(f"latency {V.CARDS.get(flight['card'], {}).get('name', flight['card'])}: frame age {timing.get('frame_age_ms', 0):.0f} ms, turn wait {timing.get('turn_wait_ms', 0):.0f} ms, inference {timing.get('inference_ms', 0):.0f} ms, tap sent {timing.get('send_ms', 0):.0f} ms after decision{gesture}, tap -> issued {ticks} ticks ({ticks * 50} ms), then 21 ticks to land")

    @staticmethod
    def _input_view(runner, frame: dict, me: dict, in_flight: list[dict], holding=()):
        held = sum((float(V.CARDS.get(m['card'], {}).get('elixir') or 0) for m in holding))
        if not getattr(runner, 'clashai_inputs', False):
            return (frame, me, sum((f['cost'] for f in in_flight)) + held)
        try:
            view = FLO.screen_view(me, [f['card'] for f in in_flight], deal_rule=getattr(runner, 'deal_rule', False) or DEAL_MASK)
        except ValueError:
            return (frame, me, sum((f['cost'] for f in in_flight)) + held)
        if held:
            view = {**view, 'elixir_raw': max(0, int(view['elixir_raw']) - int(round(held * 10000)))}
        side = me.get('side')
        players = [view if p.get('side') == side else p for p in frame['players']]
        return ({**frame, 'players': players}, view, 0.0)

    @staticmethod
    def _holding(deferred: list[dict], apart_from: dict | None=None) -> list[dict]:
        return [d for d in deferred if d.get('deal_wait') and d is not apart_from and (apart_from is None or d['card'] != apart_from['card'])]

    def _feed_extras(self, runner, frame: dict, side: int, in_flight: list[dict], queue: list, accounts, hand_forms: dict, delay: int=COMMAND_AGE_TICKS - 1 + 5) -> None:
        from il.extras import AbilityClock, build_extras, install_session_hook
        from il.flight import flight_ticks
        tick = int(frame['game_tick'])
        pending = []
        for flight in in_flight:
            issue = flight.get('issue_tick', flight['tap_tick'])
            column, row = (flight['target'][0] // 1000, flight['target'][1] // 1000) if flight.get('target') else (None, None)
            form = flight['form'] if 'form' in flight else int(hand_forms.get(flight['card'], 0))
            tile = (column, row) if column is not None else None
            pending.append((flight['card'], int(form), 0, tile, issue + COMMAND_AGE_TICKS - tick, issue + COMMAND_AGE_TICKS - tick + flight_ticks(flight['card'], side, tile)))
        own_account = next((a['lo'] for a in accounts or [] if a and a.get('side') == side), None)
        for entry in queue or ():
            if entry.get('account_lo') == own_account or not isinstance(entry.get('issue_tick'), int):
                continue
            card_id, form_code, kind = V.card_identity(entry.get('card_id'))
            if kind != 'card' or entry.get('x') is None:
                continue
            if entry['issue_tick'] + COMMAND_AGE_TICKS - tick <= 0:
                continue
            tile = (int(entry['x']) // 1000, int(entry['y']) // 1000)
            pending.append((card_id, form_code, 1, tile, entry['issue_tick'] + COMMAND_AGE_TICKS - tick, entry['issue_tick'] + COMMAND_AGE_TICKS - tick + flight_ticks(card_id, 1 - side, tile)))
        opponent = next((p for p in frame['players'] if p.get('side') == 1 - side), {})
        clock = getattr(runner.session, '_ability_clock', None)
        if clock is None:
            clock = AbilityClock()
            runner.session._ability_clock = clock
        by_character = FLO.ability_card_by_character()
        abilities = []
        for player in sorted(frame['players'], key=lambda q: q.get('side') != side):
            for controller in player.get('abilities') or ():
                joined = by_character.get(int(controller.get('character_id') or 0) & 4294967295)
                if joined is None:
                    continue
                button, remaining = (int(controller.get('button', 0)), int(controller.get('cooldown_ms') or 0))
                charges = int(controller.get('charges', -1))
                since = clock.update((player.get('side'), int(controller.get('controller_slot', 0))), tick, button, remaining, charges)
                abilities.append((joined[0], joined[1], 0 if player.get('side') == side else 1, button, remaining, int(controller.get('configured_ms') or 0), charges, since))
        install_session_hook(runner.session)
        runner.session.next_extras = build_extras(runner.session.tensorizer, pending, opponent_elixir=(opponent.get('elixir_raw') or 0) / 10000.0, delay=delay, abilities=abilities)

    def _note_hand(self, hand, sample_us: int) -> None:
        first = not self._dealt
        for position, index in enumerate(hand):
            if self._dealt.get(position, (None, 0))[0] != index:
                self._dealt[position] = (index, -10 ** 15 if first else int(sample_us))

    @staticmethod
    def _wait_limit(move: dict) -> float:
        if move.get('wait') == 'its certain slot':
            return 3.0
        return DEAL_WAIT_SECONDS if move.get('wait') == 'not dealt yet' else move.get('elixir_wait_s', DEFER_SECONDS)
    SELECT_GAP_MS = (250.0, 700.0)
    SELECT_MIN_MS = 120.0

    def _preselect(self, move: dict, me: dict, deck: list, reserved: float, accounts, side: int, frame: dict, remaining_ms: float) -> None:
        import random
        if not os.environ.get('CR_PRESELECT'):
            return
        tapper = getattr(self, 'tapper', None)
        if tapper is None or not tapper.alive() or (not self.armed) or (getattr(tapper, 'version', 2) < 3):
            return
        card = move['card']
        chosen = getattr(self, '_selected', None)
        if chosen and chosen['card'] == card and (time.time() - chosen['at'] < 1.2):
            return
        gap = move.setdefault('select_gap_ms', random.uniform(*self.SELECT_GAP_MS))
        if remaining_ms > gap or remaining_ms < self.SELECT_MIN_MS:
            return
        own = next((p for p in frame['players'] if p.get('side') == side), None) or me
        position = next((pos for pos, index in enumerate(own['hand_deck_indices']) if 0 <= index < len(deck) and deck[index] == card and (self._dealt.get(pos, (index, 0))[0] == index)), None)
        now_us = int(frame.get('sample_monotonic_us') or 0)
        if position is None or not now_us or now_us < self._dealt[position][1] + (DEALT_MS + 60) * 1000:
            return
        cost = float(V.CARDS.get(card, {}).get('elixir') or 0)
        if me['elixir_raw'] / 10000.0 - reserved < cost - 1e-06:
            return
        if tapper.free_at > time.time() or time.time() < getattr(tapper, 'busy_hover_until', 0.0):
            return
        allowed, _ = scope_gate.check(accounts, side)
        if not allowed:
            return
        tapper.select(self.layout.hand_point(position))
        tapper.selected_until = time.time() + 1.2
        self._selected = {'card': card, 'position': position, 'index': own['hand_deck_indices'][position], 'at': time.time(), 'n': tapper.count}

    def _try_play(self, move: dict, me: dict, deck: list, reserved: float, in_flight: list[dict], accounts, side: int, frame: dict) -> bool:
        card = move['card']
        name = V.CARDS.get(card, {}).get('name', str(card))
        if any((f['card'] == card for f in in_flight)):
            return True
        if int(frame['game_tick']) < move.get('not_before', 0):
            move['wait'] = 'held for its moment'
            self._preselect(move, me, deck, reserved, accounts, side, frame, (move['not_before'] - int(frame['game_tick'])) * 50.0)
            return False
        positions = [pos for pos, index in enumerate(me['hand_deck_indices']) if 0 <= index < len(deck) and deck[index] == card]
        if not positions:
            move['wait'] = 'not in the hand'
            return False
        if int(frame['game_tick']) < FIRST_TAP_TICK:
            move['wait'] = 'the battle has not opened'
            return False
        own = next((p for p in frame['players'] if p.get('side') == side), None) or me
        position = next((pos for pos, index in enumerate(own['hand_deck_indices']) if 0 <= index < len(deck) and deck[index] == card and (self._dealt.get(pos, (index, 0))[0] == index)), None)
        if position is None:
            move['wait'] = 'not dealt yet'
            move['deal_wait'] = True
            return False
        ready_us = self._dealt[position][1] + DEALT_MS * 1000
        now_us = int(frame.get('sample_monotonic_us') or 0)
        timed = self.tapper is not None and self.tapper.alive() and (getattr(self.tapper, 'version', 2) >= 3)
        if now_us and now_us < ready_us - (80000 if timed else 0):
            move['wait'] = 'not dealt yet'
            move['deal_wait'] = True
            return False
        at_us = ready_us if now_us and now_us < ready_us else None
        cost = float(V.CARDS.get(card, {}).get('elixir') or 0)
        if me['elixir_raw'] / 10000.0 - reserved < cost - 1e-06:
            move['elixir_wait'] = True
            move['wait'] = 'waiting for elixir'
            return False
        if self.timing == 'certain' and move.get('land') is not None and (getattr(self, 'turn_clock', None) is not None):
            shift = V.duel_shift()
            state, start = self.turn_clock.touch_at(move['land'] + shift, now_us, ready_us)
            while state == 'missed':
                move['land'] += 10
                state, start = self.turn_clock.touch_at(move['land'] + shift, now_us, ready_us)
            if state == 'wait':
                move['wait'] = 'its certain slot'
                if start and now_us:
                    self._preselect(move, me, deck, reserved, accounts, side, frame, (start - now_us) / 1000.0)
                return False
            at_us = start
        cell = screen_cell(move['column'], move['row'], side)
        allowed, reason = scope_gate.check(accounts, side)
        if reason != self.gate:
            self.gate, self.gate_ok = (reason, allowed)
            self.note(('scope: ' if allowed else 'SCOPE BLOCK: ') + reason)
        if not self.armed or not allowed:
            why = ' [dry run]' if not self.armed else ' [BLOCKED by scope gate]'
            self.note(f"t={frame['game_tick'] / 20:5.1f}s  would play {name} slot {position} at row {move['row']} col {move['column']}{why}")
            return True
        try:
            chosen = getattr(self, '_selected', None)
            preselected = bool(chosen and self.tapper is not None and self.tapper.alive() and (chosen['card'] == card) and (chosen['position'] == position) and (chosen['index'] == own['hand_deck_indices'][position]) and (time.time() - chosen['at'] < 1.3) and (self.tapper.count == chosen['n']))
            self._selected = None
            if self.tapper is not None:
                self.tapper.selected_until = 0.0
            if preselected:
                sent = self.tapper.place(self.layout.deployment_point(cell, side), at_us=at_us, wait_ms=(at_us - now_us) / 1000.0 if at_us else 0.0)
            elif self.tapper is not None and self.tapper.alive():
                sent = self.tapper.play(self.layout.hand_point(position), self.layout.deployment_point(cell, side), at_us=at_us, wait_ms=(at_us - now_us) / 1000.0 if at_us else 0.0)
            else:
                send_card_taps(ADB, SERIAL, self.layout, position, cell, side=side)
                sent = time.time()
        except Exception as error:
            self.note(f'tap failed: {error}')
            return True
        timing = dict(move.get('timing') or {})
        if 'decided' in timing:
            timing['send_ms'] = (sent - timing['decided']) * 1000.0
        timing.update(preselected=bool(locals().get('preselected')), select_ms=round((sent - chosen['at']) * 1000) if locals().get('preselected') else None)
        timing.update(resend=bool(move.get('resend')), tap_sent=sent, tap_tick=int(frame['game_tick']), tap_us=frame.get('sample_monotonic_us'), not_before=move.get('not_before'), lag_used=self._tap_lag(), at_us=at_us, tap_n=self.tapper.count if self.tapper is not None and self.tapper.alive() else None)
        in_flight.append({'slot': own['hand_deck_indices'][position], 'card': card, 'form': int((getattr(self, '_hand_forms', None) or {}).get(card, 0)), 'cost': cost, 'tap_tick': int(frame['game_tick']), 'tap_time': sent, 'timing': timing, 'turn': move.get('turn'), 'offset': int(move.get('offset', 0)), 'elixir_wait': bool(move.get('elixir_wait')), 'deal_wait': bool(move.get('deal_wait')), 'row': move['row'], 'column': move['column'], 'resent': bool(move.get('resend')), 'land': move.get('land'), 'target': (move['column'] * 1000 + 500, move['row'] * 1000 + 500)})
        self.plays += 1
        self.last_play = f"{name} at row {move['row']} col {move['column']}"
        waited = time.time() - move['since']
        why = 'for the card to be dealt' if move.get('deal_wait') else 'for elixir' if move.get('elixir_wait') else ''
        self.note(f"t={frame['game_tick'] / 20:5.1f}s  {name:<14} row {move['row']:2} col {move['column']:2}" + (f'  (waited {waited:.1f}s {why})' if why and waited > 0.15 else ''))
        return True
    ABILITY_BUTTONS = {'left': (140, 1955), 'right': (1300, 1955)}
    ABILITY_DEFAULTS = {'single': 'right', 'dual_1': 'left', 'dual_2': 'right'}
    ABILITY_SIDES = Path(__file__).resolve().parents[1] / 'build' / 'ability_buttons.json'

    def _ability_sides(self) -> dict:
        try:
            return json.loads(self.ABILITY_SIDES.read_text())
        except (OSError, ValueError):
            return {}

    def _ability_side(self, controller_slot: int, me: dict, account) -> tuple[str, str]:
        bound = [a for a in me.get('abilities') or () if int(a.get('character_id') or 0)]
        key = 'single' if len(bound) < 2 else f'dual_{controller_slot}'
        learned = self._ability_sides().get(str(account), {})
        return (key, learned.get(key, self.ABILITY_DEFAULTS.get(key, 'right')))

    def _ability_point(self, side_name: str) -> tuple[int, int]:
        x, y = self.ABILITY_BUTTONS[side_name]
        return layout_fix.bar_point(self.layout.width, self.layout.height, x, y)

    def _ability_missed(self, flight: dict) -> None:
        other = 'left' if flight['side'] == 'right' else 'right'
        sides = self._ability_sides()
        sides.setdefault(str(flight['account']), {})[flight['side_key']] = other
        try:
            self.ABILITY_SIDES.write_text(json.dumps(sides, indent=1) + '\n')
        except OSError:
            pass
        self.note(f"ability tap on the {flight['side'].upper()} did nothing (button still Ready after 2.5 s) - this account has it on the {other.upper()}; using that now")

    def _try_ability(self, move, observation, me: dict, in_flight: list[dict], accounts, side: int, frame: dict) -> None:
        source = getattr(move, 'source_entity', None)
        player = next((p for p in observation.players if p.owner == side), None)
        state = next((a for a in (player.ability_runtime_states if player else ()) if a.source_entity == source), None)
        if state is None:
            self.note(f'ability for unit {source} has no controller in this frame - not tapped')
            return
        self._press_ability(int(state.attributes.get('controller_slot', 1)), state.ability_id, source, float(state.elixir_cost or 0), me, in_flight, accounts, side, frame)

    def _press_ability(self, slot: int, name, source, cost: float, me: dict, in_flight: list[dict], accounts, side: int, frame: dict) -> None:
        if any((a['slot'] == slot for a in in_flight)):
            return
        allowed, reason = scope_gate.check(accounts, side)
        if reason != self.gate:
            self.gate, self.gate_ok = (reason, allowed)
            self.note(('scope: ' if allowed else 'SCOPE BLOCK: ') + reason)
        if not self.armed or not allowed:
            why = ' [dry run]' if not self.armed else ' [BLOCKED by scope gate]'
            self.note(f"t={frame['game_tick'] / 20:5.1f}s  would use {name}{why}")
            return
        account = next((a['lo'] for a in accounts or [] if a and a.get('side') == side), None)
        side_key, side_name = self._ability_side(slot, me, account)
        point = self._ability_point(side_name)
        try:
            if self.tapper is not None and self.tapper.alive():
                self.tapper.tap(point)
            else:
                adb_run(ADB, SERIAL, 'shell', 'input', 'tap', str(point[0]), str(point[1]))
        except Exception as error:
            self.note(f'ability tap failed: {error}')
            return
        charges = next((int(a.get('charges', -1)) for a in me.get('abilities') or () if int(a.get('controller_slot', 0)) == slot), -1)
        in_flight.append({'slot': slot, 'source': source, 'cost': cost, 'time': time.time(), 'charges': charges, 'account': account, 'side': side_name, 'side_key': side_key})
        self.plays += 1
        self.last_play = name
        self.note(f"t={frame['game_tick'] / 20:5.1f}s  ABILITY {name} (controller {slot}, button at {point[0]},{point[1]})")
    RESULTS = Path(__file__).resolve().parents[1] / 'build' / 'results.jsonl'

    def _record_result(self, result, side: int, tick: int, runner, accounts) -> None:
        winner, reason = result
        verdict = 'no winner yet (tiebreak)' if winner is None else 'YOU WON' if winner == side else 'you lost'
        self.last_result = f'{verdict} - {reason}'
        AUTOPLAY.on_result(None if winner is None else winner == side)
        try:
            runner.last_result = {'result': 'draw' if winner is None else 'won' if winner == side else 'lost', 'reason': str(reason)[:80], 'tick': int(tick), 'plays': int(self.plays)}
        except Exception:
            pass
        self.note(f'battle over at t={tick / 20:.1f}s: {self.last_result}. {self.plays} plays; no more taps this battle')
        opponent = next((a['lo'] for a in accounts or [] if a and a.get('side') == 1 - side), None)
        entry = {'utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'port': PORT, 'serial': SERIAL, 'model': self.model, 'sampled': bool(runner.sample), 'side': side, 'won': None if winner is None else winner == side, 'reason': reason, 'tick': tick, 'plays': self.plays, 'opponent_account': opponent}
        try:
            if PLAY_ONLY:
                raise OSError('not kept')
            with self.RESULTS.open('a') as handle:
                handle.write(json.dumps(entry) + '\n')
        except OSError:
            pass

    def _check_deck_fit(self, deck, forms) -> None:
        self.deck_warning = ''
        if self.model not in ('fl:hog1', 'fl:hog2') and (not str(self.model).startswith('clashai:')):
            return
        flags = {int(c): int(f or 0) for c, f in zip(deck or [], forms or [0] * 8)}

        def name(card):
            return str(V.CARDS.get(card, {}).get('name', card))
        missing = [name(c) for c in HOG26_DECK if c not in flags]
        extra = [name(c) for c in flags if c not in HOG26_DECK]
        wrong_form = [name(c) for c, form in HOG26_DECK.items() if c in flags and form and (not flags[c] & form)]
        if missing:
            self.deck_warning = f"Not the deck {self.model} was trained on: {', '.join(extra) or '?'} in place of {', '.join(missing)}. Expect much weaker play."
            self.note('DECK MISMATCH - ' + self.deck_warning)
        if wrong_form:
            self.note(f"forms not equipped (trained mostly with them): {', '.join(wrong_form)}")
        if not missing and (not wrong_form):
            self.note(f'deck matches the deck {self.model} was trained on')

    def _hand_position(self, hand_indices: list[int], deck_slot: int) -> int | None:
        return hand_indices.index(deck_slot) if deck_slot in hand_indices else None

    def _run_firstlight(self) -> None:
        import re
        try:
            if self.model == 'test:clutch':
                import clutch_runner
                runner = clutch_runner.ClutchRunner(self.model)
            else:
                runner = JA.runner(self.model) if JA.is_policy(self.model) else EV.EverlightRunner(self.model) if EV.is_everlight(self.model) else FLB.FirstLightRunner(self.model)
        except Exception as error:
            self.status = f'load failed: {error}'
            self.running = False
            return
        self.runner = runner
        self.input_gaps = []
        if hasattr(runner, 'fast_reaction'):
            runner.fast_reaction = self.fast_reaction_now()
            self.note(f"fast reaction {('ON: opponent cards seen while on their way, as in training' if runner.fast_reaction else 'OFF: opponent cards seen only once they land (about 1 s later than in training)')}")
        self.timing = TIMING_OVERRIDE or getattr(runner, 'timing', 'live')
        self.note(f'timing: {self.timing}' + (' (forced by CR_TIMING)' if TIMING_OVERRIDE else ' (as this model was trained)') + (" -- every play on a server turn's R - 8 slot, landing on a tick ending in 2, the exact delay told" if self.timing == 'certain' else getattr(runner, 'timing_note', None) or f" -- plays held to land {getattr(runner, 'target_delay', TARGET_DELAY)} ticks after their moment"))
        sizes = self._screen_sizes()
        self.layout = ScreenLayout.from_size(*map(int, sizes[-1]))
        if self.armed:
            try:
                if self.tapper is None or not self.tapper.alive():
                    self.tapper = TAP.Tapper(ADB, SERIAL, *map(int, sizes[-1]))
                self._apply_human_touch()
                if self.timing == 'certain' and getattr(self, 'turn_clock', None) is None:
                    import turn_clock as TC
                    self.turn_clock = TC.TurnClock(ADB, SERIAL)
                    self.note("timing: certain (every play on a server turn's R - 8 slot, landing on a tick ending in 2)")
                self.note(f'taps: {self.tapper.describe()}')
            except Exception as error:
                self.tapper = None
                self.note(f'fast_tap unavailable ({error}); falling back to adb input tap')
            if self.timing == 'certain' and getattr(self, 'turn_clock', None) is None:
                self.note('WARNING: certain timing is unavailable (no turn clock) -- plays land as the pipeline sends them, NOT as this model was trained')
        self.target_delay = getattr(runner, 'target_delay', TARGET_DELAY)
        if JA.is_policy(self.model):
            self.note(f"{self.model} loaded (Policy's policy, PPO update {runner.update}, trained on the August build 150535029; {20.0 / runner.decision_ticks:.0f} Hz, taps at once); {('ARMED - will tap' if self.armed else 'dry run - no taps')}")
            if runner.unknown_cards:
                self.note(f'{len(runner.unknown_cards)} ladder card(s) of this game are unknown to it (newer than its build): ' + ', '.join((str(V.CARDS.get(c, {}).get('name', c)) for c in runner.unknown_cards[:20])))
        else:
            self.note(f"{self.model} loaded (FirstLight V4, FAIR tier, {20.0 / runner.decision_ticks:.0f} Hz); {('ARMED - will tap' if self.armed else 'dry run - no taps')}")
            for line in runner.load_notes() if hasattr(runner, 'load_notes') else ():
                self.note(line)
        try:
            warm_ms = runner.warm_up()
            import gc
            gc.collect()
            gc.freeze()
            self.note(f'model warmed up in {warm_ms:.0f} ms; long-lived objects frozen out of GC')
        except Exception as error:
            self.note(f'warm-up failed (first decision will be slow): {error}')
        battle = None
        fl_battle = None
        latch = OutcomeLatch()
        reported: set[int] = set()
        reported_untracked: set[tuple[int, int]] = set()
        pending_battle, pending_since = (None, 0.0)
        handled_queue: set = set()
        last_turn = -10 ** 9
        in_flight: list[dict] = []
        deferred: list[dict] = []
        reported_abilities: set[int] = set()
        abilities_in_flight: list[dict] = []
        while self.running:
            with V.LOCK:
                frame, health = (V.STATE['frame'], V.STATE['health'])
                frame_time = V.STATE['updated'] or time.time()
                reader_error = V.STATE['error']
                queue = list(V.STATE['queue'])
                accounts = V.STATE['accounts']
                revealed = V.STATE['revealed']
            if not frame or not health or (not frame.get('battle_active')):
                self.status = f'{self.model}: reader not attached - {reader_error}' if reader_error else f'{self.model}: waiting for a battle'
                time.sleep(0.3)
                continue
            side = health.get('local_side')
            if side not in (0, 1) or not health.get('can_control'):
                self.status = f"{self.model}: {health.get('status')}"
                time.sleep(0.2)
                continue
            me = next((p for p in frame['players'] if p['side'] == side), None)
            if not me or len(me['hand_deck_indices']) != 4 or (not any((h >= 0 for h in me['hand_deck_indices']))):
                time.sleep(0.05)
                continue
            our_deck = me.get('deck_card_ids') or []
            if len(our_deck) != 8:
                time.sleep(0.2)
                continue
            self._measure_evolutions(our_deck, me, frame['chain']['battle'], frame['game_tick'])
            if frame['chain']['battle'] != battle:
                if pending_battle != frame['chain']['battle']:
                    pending_battle, pending_since = (frame['chain']['battle'], time.time())
                opponent_account = next((a['lo'] for a in accounts or [] if a and a.get('side') == 1 - side), None)
                opponent, opponent_forms, deck_note = opponent_deck_file(opponent_account, fresh_after=pending_since - 5)
                if opponent is None and opponent_account is not None and (frame['game_tick'] < 60) and (time.time() - pending_since < 3.0):
                    self.status = f'{self.model}: waiting for the opponent deck'
                    time.sleep(0.05)
                    continue
                if opponent is None:
                    deck_note = 'opponent deck not published - learning it from their plays (Training Camp, or the other console is not running)'
                self.note(deck_note)
                self.opponent_intel = None
                self.opponent_prior = None if opponent is None else {'battle': str(frame['chain']['battle']), 'cards': [int(c) for c in opponent], 'forms': [2 if int(f) & 2 else 1 if int(f) & 1 else 0 for f in opponent_forms or [0] * 8], 'source': 'their deck, as their own console published it', 'kind': 'published'}
                self._lookup_opponent(accounts, side, frame['chain']['battle'])
                observation, fl_battle = FLO.build(frame, health, episode_id=str(frame['chain']['battle']))
                try:
                    runner.end_battle()
                    runner.sample = self._decide_sampling(accounts, side)
                    runner.set_action_temperature(self.action_temperature())
                    runner.start_battle(our_deck, opponent, side, observation, {p['side']: p['elixir_raw'] / 10000.0 for p in frame['players']}, our_forms=me.get('deck_form_flags'), opponent_forms=opponent_forms)
                except Exception as error:
                    self.note(f'episode start failed: {error}')
                    time.sleep(1.0)
                    continue
                battle = frame['chain']['battle']
                self._battle_key = str(battle)
                handled_queue: set = set()
                last_turn, in_flight, deferred = (-10 ** 9, [], [])
                self._resend = []
                self._dealt = {}
                self._selected = None
                self._next_hover_at = None
                abilities_in_flight.clear()
                latch.reset()
                self.plays = 0
                self._check_turns = 0
                two = frame.get('two_v_two') or {}
                self.note(f'new battle, you are side {side}; warm-up until tick {(max(runner.first_decision_tick, TV.HOLD_TICKS) if two else runner.first_decision_tick)}' + (f"; 2v2: seat {two.get('me')}, teammate {two.get('teammate')}, opponents {two.get('opponents')} ({two.get('how')}); the model sees our team as one side and both opponents as one" if two else ''))
                self._check_deck_fit(our_deck, me.get('deck_form_flags'))
            local_account = next((a['lo'] for a in accounts or [] if a and a.get('side') == side), None)
            deck = me['deck_card_ids']
            self._note_hand(me['hand_deck_indices'], int(frame.get('sample_monotonic_us') or 0))
            with V.LOCK:
                executed = list(V.STATE['plays'])
            in_flight = self._settle_in_flight(in_flight, queue, executed, local_account, side, frame['game_tick'])
            deferred += self._resend
            self._resend = []
            for d in deferred:
                if time.time() - d['since'] > self._wait_limit(d) and (not latch.over):
                    name = V.CARDS.get(d['card'], {}).get('name', d['card'])
                    self.note(f"{name} decided for tick {d['turn'] + d['offset']} was dropped: {d.get('wait', '?')} after {self._wait_limit(d):.1f} s")
                    self.trace('dropped', card=name, turn=d['turn'], offset=d['offset'], wait=d.get('wait'), decided=d['since'], frame_tick=int(frame['game_tick']))
            deferred = [d for d in deferred if time.time() - d['since'] <= self._wait_limit(d) and (not latch.over)]
            for move in list(deferred):
                _f, view_me, reserved = self._input_view(runner, frame, me, in_flight, self._holding(deferred, move))
                if self._try_play(move, view_me, deck, reserved, in_flight, accounts, side, frame):
                    deferred.remove(move)
            view_frame, view_me, reserved = self._input_view(runner, frame, me, in_flight, self._holding(deferred))
            turn = runner.turn_tick(frame['game_tick'])
            if turn <= last_turn:
                time.sleep(0.02)
                continue
            skipped = (turn - last_turn) // runner.decision_ticks - 1 if last_turn > 0 else 0
            last_turn = turn
            turn_began = time.time()
            turn_wait_ms = (frame['game_tick'] - turn) * 50.0
            try:
                revealed_cards = {index: [V.card_identity(c)[0] for c in cards if V.card_identity(c)[2] == 'card'] for index, cards in enumerate(revealed or [[], []])}
                intel = self.opponent_intel
                if intel and runner.api_deck_state == 'none' and intel.get('deck'):
                    note = runner.adopt_api_deck([c['card_id'] for c in intel['deck']])
                    if note:
                        self.note(note)
                for owner, card_id, reason in runner.register_plays(executed, revealed_cards):
                    who = 'opponent' if owner != side else 'own'
                    self.note(f"{who} {V.CARDS.get(card_id, {}).get('name', card_id)} NOT registered: {reason}")
                opponent_player = next((p for p in frame['players'] if p.get('side') == 1 - side), None)
                for line in runner.attribute_opponent_abilities(executed, opponent_player):
                    self.note(line)
                for line in runner.messages:
                    self.note(line)
                runner.messages.clear()
                self._report_queue_oddities(executed, handled_queue)
                seen = {side: revealed_cards.get(side, []), 1 - side: [c for c in revealed_cards.get(1 - side, []) if c in runner.opponent_seen]}
                delay = self.target_delay
                if self.timing == 'certain':
                    import turn_clock as TC
                    delay = TC.certain_land(turn) - turn
                if runner.clashai_inputs:
                    runner.elixir_lead = elixir_lead(delay)
                if delay != self.told_delay and self.timing != 'certain' and (not hasattr(runner, 'timing_note')):
                    self.told_delay = delay
                    self.note(f'plays land {delay} ticks after their moment (held to it; tap lag {self._tap_lag()} ticks)' + (f'; elixir lead {runner.elixir_lead}' if runner.clashai_inputs else ''))
                delayed = runner.observation_options(me, in_flight, deferred, abilities_in_flight, frame['game_tick']) if hasattr(runner, 'observation_options') else {}
                observation, fl_battle = FLO.build(view_frame, health, episode_id=str(battle), battle=fl_battle, revealed=seen, reserved=reserved + sum((a['cost'] for a in abilities_in_flight)) + delayed.pop('reserved_add', 0.0), plays=executed, decks=runner.tracked_decks(), hand_forms=runner.hand_forms(deck, me.get('deck_form_flags'), me.get('evo_progress'), self.evo_required), pending_ability_sources=tuple((a['source'] for a in abilities_in_flight)), evo_required=self.evo_required, elixir_lead_ticks=runner.elixir_lead, **delayed)
                self._hand_forms = runner.hand_forms(deck, me.get('deck_form_flags'), me.get('evo_progress'), self.evo_required)
                if runner.has_extras:
                    self._feed_extras(runner, frame, side, in_flight, queue, accounts, self._hand_forms, delay=delay)
                fl_notes = getattr(runner, 'uses_firstlight_observation', True)
                for character in sorted(fl_battle.unresolved_abilities - reported_abilities) if fl_notes else ():
                    reported_abilities.add(character)
                    self.note(f'hero controller character {character} has no single FirstLight ability - not offered to the policy')
                for card_id in sorted(set(fl_battle.unresolved) - reported) if fl_notes else ():
                    reported.add(card_id)
                    base = FLO.base_card(card_id)
                    name = V.CARDS.get(base, {}).get('name', card_id)
                    if V.CARDS.get(base, {}).get('type') == 'spell':
                        self.note(f'{name}: spell effect on the board is not shown to the model (no FirstLight archetype for spell objects yet)')
                    elif base == 26000038:
                        self.note(f'{name} death blast (one frame) not shown to the model - same as in training')
                    else:
                        self.note(f'UNIT {name} ({card_id}) is not shown to the model: FirstLight has no archetype for it (newer card?)')
                for side_card in sorted(fl_battle.untracked_plays - reported_untracked) if fl_notes else ():
                    reported_untracked.add(side_card)
                    who = 'opponent' if side_card[0] != side else 'own'
                    self.note(f"{who} play of {V.CARDS.get(side_card[1], {}).get('name', side_card[1])} not given to the tracker (Mirror, or no FirstLight card spec)")
                for card_id in sorted(fl_battle.form_fallbacks - reported) if fl_notes else ():
                    reported.add(card_id)
                    base = FLO.base_card(card_id)
                    self.note(f"{V.CARDS.get(base, {}).get('name', base)} form {card_id} is unknown to FirstLight - shown to the model as the base unit")
                result = FLO.battle_result(fl_battle, frame['game_tick'])
                event = latch.update(result, time.time())
                if event == 'over':
                    self._record_result(latch.result, side, frame['game_tick'], runner, accounts)
                elif event == 'withdrawn':
                    self.note('battle result withdrawn (a tower read as down is back) - playing on')
                if latch.over:
                    self.status = f'{self.model}: battle over - {self.last_result}'
                    continue
                first_tick = max(runner.first_decision_tick, TV.HOLD_TICKS) if frame.get('two_v_two') else runner.first_decision_tick
                if turn < first_tick:
                    runner.observe(observation)
                    self.status = f'{self.model}: warm-up {turn}/{first_tick}'
                    continue
                started = time.time()
                if hasattr(runner, 'see'):
                    runner.see(frame, executed, pending_commands(queue, accounts, int(frame['game_tick'])))
                if hasattr(runner, 'known_opponent_controllers'):
                    them = next((p for p in frame['players'] if p.get('side') == 1 - side), None) or {}
                    named = [ability_cards().get(int(a.get('character_id') or 0) & 4294967295) for a in them.get('abilities') or ()]
                    runner.known_opponent_controllers([int(n[0]) for n in named if n])
                if hasattr(runner, 'known_opponent_deck'):
                    their_deck = self.prior_deck(battle)
                    if their_deck and their_deck.get('kind') in ('published', 'read'):
                        runner.known_opponent_deck(their_deck['cards'], their_deck.get('forms'))
                moves = runner.decide(observation)
                if hasattr(runner, 'check_line'):
                    self._check_turns = getattr(self, '_check_turns', 0) + 1
                    if self._check_turns % 120 == 1:
                        self.note(runner.check_line(self.plays))
                decided = time.time()
                timing_now = {'prep_ms': (started - turn_began) * 1000.0, 'decide_ms': (decided - started) * 1000.0, 'frame_age_ms': (turn_began - frame_time) * 1000.0}
            except Exception as error:
                self.note(f'decide failed: {error}')
                self.status = f'{self.model}: DECIDE FAILING - {str(error)[:80]}'
                continue
            self.trace('turn', turn=turn, frame_tick=int(frame['game_tick']), frame_us=frame.get('sample_monotonic_us'), received=frame_time, began=turn_began, prep_ms=timing_now['prep_ms'], decide_ms=timing_now['decide_ms'], moves=len(moves), skipped=skipped)
            if skipped > 0:
                prev = getattr(self, '_prev_turn_timing', {}) or {}
                self.note(f"missed {skipped} decision turn(s) at tick {turn} - the policy state is behind the game. previous turn: prep {prev.get('prep_ms', 0):.0f} ms, decide {prev.get('decide_ms', 0):.0f} ms, after {prev.get('after_ms', 0):.0f} ms; away {(turn_began - prev.get('ended', turn_began)) * 1000:.0f} ms; this frame {timing_now['frame_age_ms']:.0f} ms old")
            self.status = f"{self.model} playing ({self.timing} timing, temperature {self.temperature:.2f}) - {me['elixir_raw'] / 10000:.1f} elixir - {self.plays} plays - opponent deck {len(runner.opponent_seen)}/8 seen ({runner.opponent_source})"
            live_buttons = {int(a.get('controller_slot', 0)): int(a.get('button', 0)) for a in me.get('abilities') or ()}
            live_charges = {int(a.get('controller_slot', 0)): int(a.get('charges', -1)) for a in me.get('abilities') or ()}
            for a in abilities_in_flight:
                if time.time() - a['time'] >= 2.5 and live_buttons.get(a['slot']) in (2, 4) and (live_charges.get(a['slot']) == a['charges']):
                    self._ability_missed(a)
            abilities_in_flight[:] = [a for a in abilities_in_flight if time.time() - a['time'] < 2.5 and live_buttons.get(a['slot']) in (2, 4)]
            for move in moves:
                if str(getattr(move[0], 'value', move[0])) == 'activate_ability':
                    self._try_ability(move, observation, me, abilities_in_flight, accounts, side, frame)
                elif move[0] == 'press_ability':
                    self._press_ability(int(move[1]), f'ability (controller {int(move[1])})', None, 0.0, me, abilities_in_flight, accounts, side, frame)
            for kind, _hand_slot, card_id, target_grid, offset in moves:
                if str(getattr(kind, 'value', kind)) != 'play_card' or target_grid is None:
                    continue
                column, row = (int(target_grid[0]), int(target_grid[1]))
                if not (0 <= column < X_TILES and 0 <= row < Y_TILES):
                    continue
                move = {'card': int(card_id), 'row': row, 'column': column, 'since': decided, 'turn': turn, 'offset': int(offset or 0), 'elixir_wait_s': POLICY_ELIXIR_WAIT_SECONDS if JA.is_policy(self.model) else DEFER_SECONDS, 'not_before': turn + int(offset or 0) + self.target_delay - COMMAND_AGE_TICKS + 1 - self._tap_lag(), 'timing': {'decided': decided, 'inference_ms': (decided - started) * 1000.0, 'frame_age_ms': (started - frame_time) * 1000.0, 'turn_wait_ms': turn_wait_ms, 'frame_tick': int(frame['game_tick']), 'frame_us': frame.get('sample_monotonic_us'), 'received': frame_time, 'began': turn_began, 'started': started}}
                if self.timing == 'certain':
                    import turn_clock as TC
                    move['land'] = TC.certain_land(turn + int(offset or 0))
                    move['not_before'] = 0
                waiting = next((d for d in deferred if d['card'] == move['card'] and d.get('deal_wait')), None)
                if waiting is not None:
                    move['not_before'] = min(move['not_before'], waiting['not_before'])
                _f, view_me, reserved = self._input_view(runner, frame, me, in_flight, self._holding(deferred, move))
                if not self._try_play(move, view_me, deck, reserved, in_flight, accounts, side, frame):
                    deferred = [d for d in deferred if d['card'] != move['card']] + [move]
                view_frame, view_me, reserved = self._input_view(runner, frame, me, in_flight, self._holding(deferred))
            self._maybe_hover(moves, deferred, in_flight, abilities_in_flight, me, frame, frame_time, turn, runner.decision_ticks, latch.over, accounts, side)
            if self.tapper is not None and self.tapper.delayed_by_hover:
                for waited in self.tapper.delayed_by_hover:
                    self.note(f'HUMAN TOUCH COST: a play waited {waited:.0f} ms behind a hover')
                self.tapper.delayed_by_hover.clear()
            ended = time.time()
            self._prev_turn_timing = {**timing_now, 'after_ms': (ended - decided) * 1000.0, 'ended': ended}
        if self.replaced():
            return
        runner.end_battle()
        self.status = 'off'

    def _screen_sizes(self) -> list:
        import re
        while True:
            try:
                sizes = re.findall('(\\d+)x(\\d+)', adb_run(ADB, SERIAL, 'shell', 'wm size'))
                if sizes:
                    return sizes
                problem = 'no screen size yet'
            except Exception as error:
                problem = str(error)
            self.status = f'{self.model}: waiting for the device ({problem})'
            if not self.running:
                raise RuntimeError(problem)
            time.sleep(3.0)

    def _run(self) -> None:
        if self.model in FLB.CHECKPOINTS or JA.is_policy(self.model) or EV.is_everlight(self.model) or (self.model == 'test:clutch'):
            self._run_firstlight()
            return
        try:
            engine, adapter, calibrated = MA.build(self.model)
        except Exception as error:
            self.status = f'load failed: {error}'
            self.running = False
            return
        import re
        sizes = self._screen_sizes()
        self.layout = ScreenLayout.from_size(*map(int, sizes[-1]))
        self.note(f"{self.model} loaded, threshold {adapter.threshold:.4f}{('' if calibrated else ' (uncalibrated)')}; {('ARMED - will tap' if self.armed else 'dry run - no taps')}")
        battle = None
        last_tick = -10 ** 9
        in_flight = None
        while self.running:
            with V.LOCK:
                frame, health = (V.STATE['frame'], V.STATE['health'])
                reader_error = V.STATE['error']
                queue = list(V.STATE['queue'])
                accounts = V.STATE['accounts']
                revealed = V.STATE['revealed']
            if not frame or not health or (not frame.get('battle_active')):
                self.status = f'{self.model}: reader not attached - {reader_error}' if reader_error else f'{self.model}: waiting for a battle'
                time.sleep(0.3)
                continue
            side = health.get('local_side')
            if side not in (0, 1) or not health.get('can_control'):
                self.status = f"{self.model}: {health.get('status')}"
                time.sleep(0.2)
                continue
            if frame['chain']['battle'] != battle:
                battle = frame['chain']['battle']
                adapter.events, adapter._prev_units = ([], {})
                last_tick, in_flight = (-10 ** 9, None)
                self.plays = 0
                self.tracker, self.opp_deck, self.seen_plays = (None, None, 0)
                self.deduced = ''
                self.note(f'new battle, you are side {side}')
            local_account_early = next((a['lo'] for a in accounts or [] if a and a.get('side') == side), None)
            for entry in queue:
                key = (entry['account_lo'], entry['seq'])
                if entry['card_id'] > 0 and key not in getattr(self, '_seen', set()):
                    self._seen = getattr(self, '_seen', set())
                    self._seen.add(key)
                    who = side if entry['account_lo'] == local_account_early else 1 - side
                    adapter.note_play(entry['issue_tick'] / 20.0, who, entry['card_id'], entry['x'] / 1000.0, entry['y'] / 1000.0)
            local_account = next((a['lo'] for a in accounts or [] if a and a.get('side') == side), None)

            def is_ours(entry):
                return entry['account_lo'] == local_account if local_account is not None else entry['account_lo'] >= 0
            if any((is_ours(e) and e['card_id'] > 0 for e in queue)):
                time.sleep(0.05)
                continue
            me = next((p for p in frame['players'] if p['side'] == side), None)
            if not me:
                time.sleep(0.1)
                continue
            hand = me['hand_deck_indices']
            if len(hand) != 4 or any((h < 0 for h in hand)) or me['next_deck_index'] < 0:
                time.sleep(0.05)
                continue
            if in_flight:
                slot, since = in_flight
                if slot not in hand or time.time() - since > 2.5:
                    in_flight = None
                else:
                    time.sleep(0.05)
                    continue
            if frame['game_tick'] - last_tick < engine.STEP_TICKS:
                time.sleep(0.03)
                continue
            last_tick = frame['game_tick']
            deduced = None
            opp_revealed = (revealed or [[], []])[1 - side]
            scan_due = (len(opp_revealed),) != getattr(self, '_scan_seen', None) or time.time() - getattr(self, '_scan_at', 0) > 5
            if self.tracker is None and opp_revealed and scan_due:
                self._scan_seen, self._scan_at = ((len(opp_revealed),), time.time())
                deck = opponent_deck(str(frame['pid']), opp_revealed)
                if deck:
                    self.opp_deck = deck
                    self.tracker = Tracker(deck)
                    self.seen_plays = 0
                    self.note('opponent deck: ' + ', '.join((V.CARDS.get(c, {}).get('name', str(c)) for c in deck)))
            if self.tracker is not None:
                for card in opp_revealed[self.seen_plays:]:
                    self.tracker.observe(card)
                    self.seen_plays += 1
                hand, certain = self.tracker.hand()
                if certain:
                    slots = sorted(next(iter({tuple(sorted(o[:4])) for o in self.tracker.states})))
                    deduced = {1 - side: (list(slots), self.tracker.states[0][4])}
                self.deduced = ('certain: ' if certain else 'likely: ') + ', '.join(map(str, hand))
            state = MA.to_state(frame, side, deduced=deduced)
            MA.decks(adapter, engine, state, frame, side, opponent_deck=self.opp_deck)
            try:
                move = adapter.decide(state, side)
            except Exception as error:
                self.note(f'decide failed: {error}')
                time.sleep(0.2)
                continue
            self.status = f"{self.model} playing · {me['elixir_raw'] / 10000:.1f} elixir · {self.plays} plays"
            if move is None:
                time.sleep(0.05)
                continue
            deck_slot, card_id, ex, ey, urge = move
            name = V.CARDS.get(card_id, {}).get('name', str(card_id))
            position = self._hand_position(hand, deck_slot)
            if position is None:
                time.sleep(0.05)
                continue
            cell = int(ey) * X_TILES + int(ex)
            if not 0 <= cell < 576:
                continue
            allowed, reason = scope_gate.check(accounts, side)
            if reason != self.gate:
                self.gate, self.gate_ok = (reason, allowed)
                self.note(('scope: ' if allowed else 'SCOPE BLOCK: ') + reason)
            if not self.armed or not allowed:
                why = '' if self.armed else ' [dry run]'
                if self.armed and (not allowed):
                    why = ' [BLOCKED by scope gate]'
                self.note(f"t={frame['game_tick'] / 20:5.1f}s  would play {name} at ({ex:.1f},{ey:.1f}) urge {urge:.2f}{why}")
                time.sleep(0.2)
                continue
            try:
                send_card_taps(ADB, SERIAL, self.layout, position, cell, side=side)
            except Exception as error:
                self.note(f'tap failed: {error}')
                time.sleep(0.2)
                continue
            in_flight = (deck_slot, time.time())
            self.plays += 1
            self.last_play = f'{name} at ({ex:.1f}, {ey:.1f})'
            self.note(f"t={frame['game_tick'] / 20:5.1f}s  {name:<14} tile ({ex:4.1f},{ey:4.1f})  urge {urge:.2f}")
            time.sleep(0.15)
        self.status = 'off'
BOT = Bot()
import autoplay as AP

def _autoplay_report(where: str, text: str) -> None:
    if not PLAY_ONLY:
        return
    import model_server as MS
    try:
        MS._request('/report', json.dumps({'where': f'console: {where}', 'error': text, 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
    except Exception:
        pass
AUTOPLAY = AP.AutoPlay(SERIAL, BOT.note, _autoplay_blocked, _autoplay_report)

class Vision:
    OUT = Path(__file__).resolve().parent.parent / 'build' / f'vision_{PORT}.json'

    def __init__(self):
        import atexit
        self.proc = None
        atexit.register(self.stop)

    def on(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.on():
            return 'already on'
        import subprocess
        self.OUT.parent.mkdir(parents=True, exist_ok=True)
        for leftover in (self.OUT, self.OUT.with_name(self.OUT.name + '.save'), self.OUT.with_name(self.OUT.name + '.reset')):
            if leftover.exists():
                leftover.unlink()
        log = open(self.OUT.with_suffix('.log'), 'w')
        self.proc = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve().parent / 'vision_worker.py'), '--serial', SERIAL, '--out', str(self.OUT), '--fps', '8'], stdout=log, stderr=subprocess.STDOUT)
        return 'started'

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.proc = None
        return 'stopped'

    def ask(self, what):
        if not self.on():
            return 'vision is off'
        self.OUT.with_name(self.OUT.name + '.' + what).write_text('1')
        return 'asked'

    def state(self):
        if not self.on():
            exited = self.proc is not None
            return {'on': False, 'error': 'the vision worker stopped (build/vision_%d.log)' % PORT if exited else None}
        try:
            v = json.loads(self.OUT.read_text())
        except (OSError, ValueError):
            return {'on': True, 'error': 'starting: the screen stream and the model'}
        if time.time() - v.get('at', 0) > 5 and (not v.get('error')):
            v['error'] = f"no new result for {time.time() - v['at']:.0f} s"
        return v
VISION = Vision()

class Handler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        pass

    def _send(self, payload: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        route = urlparse(self.path)
        if route.path == '/api/bot':
            query = parse_qs(route.query)
            action = (query.get('action') or [''])[0]
            if action == 'start':
                result = BOT.start((query.get('model') or ['100k'])[0], (query.get('armed') or ['0'])[0] == '1')
            elif action == 'stop':
                result = BOT.stop()
            else:
                result = 'unknown action'
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path in ('/api/temperature', '/api/decoding'):
            value = (parse_qs(route.query).get('value') or [''])[0]
            try:
                t = OLD_DECODING_TEMPERATURE[value] if value in OLD_DECODING_TEMPERATURE else float(value)
                if not 0 <= t <= 1:
                    raise ValueError
                BOT.temperature = round(t, 2)
                save_settings(temperature=BOT.temperature)
                runner = getattr(BOT, 'runner', None)
                if BOT.running and runner is not None:
                    runner.set_action_temperature(BOT.action_temperature())
                    BOT.decoding_used = f'temperature {BOT.temperature:.2f}'
                BOT.note(f'card-and-tile temperature -> {BOT.temperature:.2f}' + (' (applied now)' if BOT.running else ' (applies when the bot starts)'))
                result = 'ok'
            except ValueError:
                result = f'not a temperature: {value}'
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/human':
            on = (parse_qs(route.query).get('on') or [''])[0]
            if on in ('0', '1'):
                BOT.human_touch = on == '1'
                save_settings(human_touch=BOT.human_touch)
                BOT._apply_human_touch()
                if getattr(BOT, 'tapper', None) is None:
                    BOT.note(f"human touches {('on' if BOT.human_touch else 'off')} (applies when the bot plays)")
                result = 'ok'
            else:
                result = f'on must be 0 or 1, not {on!r}'
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/quit':
            BOT.stop()
            VISION.stop()
            V.kill_device_readers()
            self._send(b'{"result": "quitting"}', 'application/json')

            def leave():
                try:
                    import model_server as MS
                    if PLAY_ONLY and MS.HELLO.ok_at:
                        MS._request('/hello', json.dumps({'port': PORT, 'version': MS.VERSION, 'bye': True}).encode(), {'Content-Type': 'application/json'}, timeout=1.5)
                except Exception:
                    pass
                os._exit(0)
            threading.Timer(0.3, leave).start()
            return
        if route.path == '/api/vision':
            query = parse_qs(route.query)
            on, ask = ((query.get('on') or [''])[0], (query.get('ask') or [''])[0])
            result = VISION.start() if on == '1' else VISION.stop() if on == '0' else VISION.ask(ask) if ask in ('save', 'reset') else 'unknown'
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/fast_reaction':
            result = BOT.set_fast_reaction((parse_qs(route.query).get('on') or ['1'])[0] == '1')
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/autoplay':
            query = parse_qs(route.query)
            if query.get('gemsonly'):
                told = query['gemsonly'][0]
                if told.isdigit():
                    AUTOPLAY.gems_spent = max(int(getattr(AUTOPLAY, 'gems_spent', 0) or 0), int(told))
                result = 'ok' if told.isdigit() else 'not a number'
            else:
                result = AUTOPLAY.set((query.get('mode') or ['off'])[0], int((query.get('target') or ['0'])[0] or 0), (query.get('gems') or ['0'])[0] == '1', int((query.get('gemtotal') or ['0'])[0] or 0), int((query.get('gemspent') or ['0'])[0] or 0))
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/activate':
            import model_server as MS
            try:
                result = {'ok': True, **MS.activate((parse_qs(route.query).get('code') or [''])[0])}
            except RuntimeError as error:
                result = {'ok': False, 'error': str(error)}
            self._send(json.dumps(result).encode(), 'application/json')
            return
        if route.path == '/api/hold':
            on = (parse_qs(route.query).get('on') or ['0'])[0] == '1'
            was = held()
            HOLD['until'] = time.time() + HOLD_KEEP_S if on else 0.0
            if was and (not on):
                import model_server as MS
                threading.Thread(target=MS.HELLO.check_now, daemon=True).start()
            self._send(json.dumps({'result': 'ok', 'held': held()}).encode(), 'application/json')
            return
        if route.path == '/api/switch':
            query, now = (parse_qs(route.query), time.time())
            if 'auto' in query:
                SWITCH.auto(now)
            if 'on' in query:
                SWITCH.want(query['on'][0] == '1', now)
            if ('on' in query or 'auto' in query) and SWITCH.wanted(now) and (MS_kind() == 'account'):
                V.SUSPENDED.clear()
            if 'tag' in query and 'yes' in query:
                SWITCH.answer(query['tag'][0], query['yes'][0] == '1')
            self._send(json.dumps({'wanted': SWITCH.wanted(now), 'ask': SWITCH.waiting(now), 'error': SWITCH.error}).encode(), 'application/json')
            return
        if route.path == '/api/link':
            query = parse_qs(route.query)
            tag = (query.get('tag') or [''])[0]
            if tag and tag == LINK_ASK.tag:
                LINK_ASK.answer(tag, (query.get('yes') or ['0'])[0] == '1')
                LINK['ask'] = LINK_ASK.waiting()
            self._send(json.dumps({'result': 'ok' if tag and tag == LINK_ASK.tag else 'no such player waiting'}).encode(), 'application/json')
            return
        if route.path == '/api/mode':
            query = parse_qs(route.query)
            result = BOT.set_mode((query.get('mode') or [''])[0], (query.get('model') or [None])[0])
            self._send(json.dumps({'result': result}).encode(), 'application/json')
            return
        if route.path == '/api/report_log':
            ap = AUTOPLAY.status()
            with V.LOCK:
                health = dict(V.STATE['health'] or {})
                reader_error = V.STATE['error']
            payload = {'lines': [str(x)[:300] for x in BOT.log[-30:]], 'status': (BOT.status or '')[:200], 'mode': 'off' if not BOT.running else 'play' if BOT.armed else 'watch', 'health': {k: health.get(k) for k in ('status', 'local_side', 'can_control', 'tick')}, 'reader_error': str(reader_error or '')[:300], 'autoplay': {'mode': ap.get('mode'), 'state': str(ap.get('state') or '')[:200]}}
            return self._send(json.dumps(payload, default=str).encode(), 'application/json')
        if route.path == '/state':
            with V.LOCK:
                frame, health = (V.STATE['frame'], V.STATE['health'])
                reader_error = V.STATE['error']
                age = time.time() - V.STATE['updated'] if V.STATE['updated'] else None
                queue, gap = (list(V.STATE['queue']), V.STATE['gap'])
                accounts = V.STATE['accounts']
                plays = list(V.STATE['plays'])
            bot = {'running': BOT.running, 'armed': BOT.armed, 'model': BOT.model, 'status': BOT.status, 'plays': BOT.plays, 'last_play': BOT.last_play, 'log': BOT.log[-int((parse_qs(route.query).get('log') or ['14'])[0]):], 'models': model_menu()[0], 'archived_models': model_menu()[1], 'model_notes': {EV.NAME: EV.NOTES}, 'mode': 'off' if not BOT.running else 'play' if BOT.armed else 'watch', 'serial': SERIAL, 'port': PORT, 'play_only': PLAY_ONLY, 'folder': str(Path(__file__).resolve().parents[1]), 'temperature': BOT.temperature, 'human_touch': BOT.human_touch, 'decoding_used': BOT.decoding_used, 'timing': BOT.timing, 'latest_model': latest_model(), 'deck_warning': ' '.join(filter(None, (BOT.model_warning(), BOT.deck_warning))), 'code_changed': code_changed(), 'gate': BOT.gate, 'gate_ok': BOT.gate_ok, 'deduced': BOT.deduced, 'model_servers': model_servers(), 'reader_error': reader_error}
            if PLAY_ONLY:
                servers = bot.get('model_servers') or {}
                bot = {'mode': bot.get('mode'), 'model': bot.get('model'), 'models': bot.get('models'), 'play_only': True, 'folder': bot.get('folder'), 'fast_reaction': BOT.fast_reaction, 'play_note': play_note(), 'speed': play_speed(), 'playing_as': str(getattr(getattr(getattr(BOT, 'runner', None), 'agent', None), 'playing_as', '') or ''), 'autoplay': {'mode': AUTOPLAY.status().get('mode', 'off'), 'server_wait': AUTOPLAY.state == f'no new battle: {SERVER_WAIT}', **autoplay_health()}, 'warnings': play_warnings(reader_error, age), 'model_servers': {k: servers.get(k) for k in ('subscription', 'confirmed', 'refusal', 'refusal_code', 'refusal_number', 'link_error', 'link_ask', 'switch_ask', 'switch_wanted', 'switch_error', 'switch_done', 'messages', 'checked_in', 'checkin_error')}}
                body = {'ok': bool(frame and health and frame.get('battle_active')), 'bot': bot}
            elif frame and health and frame.get('battle_active'):
                pending = [{'x': e['x'], 'y': e['y'], 'card_id': e['card_id'], 'name': V.CARDS.get(e['card_id'], {}).get('name', str(e['card_id'])), 'issue_tick': e['issue_tick'], 'seq': e['seq']} for e in queue if V.mine(e)]
                revealed = {}
                for player in frame['players']:
                    revealed[player['side']] = []
                body = {'ok': True, 'age': age, 'pending': pending, 'lag_ticks': gap, 'pending_commands': pending_commands(queue, accounts, frame.get('game_tick') or 0, health.get('local_side'), BOT.layout) + landings_for_overlay(frame, health, plays, BOT.layout), 'session': V.SESSION.name, 'bot': bot, 'revealed': revealed, 'opponent': opponent_view(frame, health, plays, queue, accounts, BOT.prior_deck(frame['chain']['battle'])), 'own_cycle': own_cycle(frame, health, plays), 'vision_boxes': vision_boxes(frame, health.get('local_side'), screen_layout()), 'vision': VISION.state(), **V.to_state(frame, health)}
            else:
                body = {'ok': False, 'age': age, 'bot': bot, 'vision': VISION.state(), 'status': (health or {}).get('status', 'no_battle')}
            self._send(json.dumps(body).encode(), 'application/json')
            return
        self._send(PAGE.encode(), 'text/html; charset=utf-8')
PAGE = V.PAGE.replace('</div>\n</div>\n<script>', '</div>\n  <div class="panel" style="min-width:300px"><h2>bot</h2>\n    <div id="botPick"></div>\n    <label style="display:flex;gap:8px;align-items:center;margin:10px 0">\n      <input type="checkbox" id="armed"><span>arm taps (Training Camp / own account only)</span>\n    </label>\n\n    <div style="display:flex;gap:8px">\n      <button id="botStart" style="flex:1;padding:8px;border-radius:8px;border:1px solid var(--line);\n        background:#2b3446;color:var(--ink);cursor:pointer">start</button>\n      <button id="botStop" style="flex:1;padding:8px;border-radius:8px;border:1px solid var(--line);\n        background:#2b3446;color:var(--ink);cursor:pointer">stop</button>\n    </div>\n    <div class="row" style="margin-top:10px"><span>status</span><span id="botStatus">off</span></div>\n    <div class="row"><span>last play</span><span id="botLast">—</span></div>\n    <div class="row"><span>scope</span><span id="botGate">unchecked</span></div>\n    <div class="row"><span>their hand</span><span id="botDeduced">—</span></div>\n    <pre id="botLog" style="margin-top:10px;max-height:220px;overflow:auto;font-size:11px;\n      background:#151922;border:1px solid var(--line);border-radius:8px;padding:8px;\n      white-space:pre-wrap"></pre>\n  </div>\n</div>\n<script>\nlet botModel = \'100k\';\nfunction renderBot(b) {\n  const pick = document.getElementById(\'botPick\');\n  if (!pick.dataset.done && b.models) {\n    pick.innerHTML = b.models.map(m =>\n      `<label style="display:inline-flex;gap:6px;margin-right:12px;align-items:center">\n         <input type="radio" name="bm" value="${m}" ${m===botModel?\'checked\':\'\'}><span>${m}</span></label>`).join(\'\');\n    pick.dataset.done = \'1\';\n    pick.querySelectorAll(\'input\').forEach(i => i.onchange = () => botModel = i.value);\n  }\n  document.getElementById(\'botStatus\').textContent = b.status + (b.armed ? \' · armed\' : \' · dry run\');\n  document.getElementById(\'botLast\').textContent = b.last_play || \'—\';\n  document.getElementById(\'botLog\').textContent = (b.log || []).join(\'\\n\');\n}\ndocument.getElementById(\'botStart\').onclick = () =>\n  fetch(`/api/bot?action=start&model=${botModel}&armed=${document.getElementById(\'armed\').checked?1:0}`);\ndocument.getElementById(\'botStop\').onclick = () => fetch(\'/api/bot?action=stop\');\n').replace('setInterval(tick, 150); tick();', 'setInterval(tick, 150); tick();').replace("  draw(s);\n  const body = document.getElementById('statusBody');", "  draw(s);\n  if (s.bot) renderBot(s.bot);\n  const body = document.getElementById('statusBody');").replace('    body.innerHTML = `<span class="bad">${s.status || \'waiting\'}</span>`', '    if (s.bot) renderBot(s.bot);\n    body.innerHTML = `<span class="bad">${s.status || \'waiting\'}</span>`')

def _exit_with_parent() -> None:
    parent = int(os.environ.get('CLASHAI_PARENT_PID') or os.environ.get('CLASHAI_PARENT_PID') or 0)
    if not parent:
        return

    def alive(pid: int) -> bool:
        if sys.platform == 'win32':
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(4096, False, pid)
            if not handle:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return code.value == 259
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def watch() -> None:
        while True:
            time.sleep(2)
            if not alive(parent):
                try:
                    BOT.stop()
                    V.kill_device_readers()
                finally:
                    os._exit(0)
    threading.Thread(target=watch, daemon=True).start()

LICENSED_KEYS = ('7db3b32d1b506b07',)


def _licensed_build() -> bool:
    """A core carries the licence of the build it was signed with. Ours: always True."""
    try:
        import base64
        import hashlib
        from clashai_loader import CONFIG as _cfg                    # the loader registers itself under this name
        key = _cfg.get('release_key', '')
        if not key:                                                  # no key at all: never refuse (a partner/blank build)
            return True
        kid = hashlib.sha256(base64.b64decode(key)).hexdigest()[:16]
        return kid in LICENSED_KEYS
    except Exception:  # noqa: BLE001
        return True


def main() -> int:
    import signal
    if not _licensed_build():
        print('console: this core was not issued with a licence for this build (Error 155)', file=sys.stderr)
        return 155                         # (12-01) its own number: the app shows it once and stops (never 199 = retry)
    warm_ability_cards()

    def goodbye(*_args) -> None:
        try:
            BOT.stop()
            V.kill_device_readers()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, goodbye)
    _exit_with_parent()
    threading.Thread(target=V.pump, daemon=True).start()
    threading.Thread(target=V.pump_queue, daemon=True).start()
    import model_server as MS
    MS.HELLO.start(hello_report, hello_command)
    if PLAY_ONLY:
        threading.Thread(target=binding_watch, daemon=True).start()
        threading.Thread(target=checkin_retry, daemon=True).start()
        threading.Thread(target=deadline_watch, daemon=True).start()
        threading.Thread(target=stall_watch, daemon=True).start()
        threading.Thread(target=startup_report, daemon=True).start()
        threading.Thread(target=tools_selftest, daemon=True).start()
        threading.excepthook = report_crash
    if PLAY_ONLY:
        threading.Thread(target=device_guard, daemon=True).start()
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    print(f'console on http://127.0.0.1:{PORT}  (bot taps require arming; ctrl-c to stop)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        BOT.stop()
        V.kill_device_readers()
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
